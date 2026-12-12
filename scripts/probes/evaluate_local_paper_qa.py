#!/usr/bin/env python3
"""用真实单篇聊天管线实测论文理解，原库只读，结果不自动判分。

每题独立会话，避免前题答案或金标泄漏。cases 的 expected 字段只供事后审核，
不会送给模型。mode=fulltext 是诊断对照，不能计入正常检索链路成绩。
使用已配置的模型，可能是云模型；必须在报告中说明。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[2]


def fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_cases(path: Path) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("题集必须是非空数组")
    ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("题目必须是对象")
        cid = case.get("id", "")
        if not isinstance(cid, str) or not cid or not cid.replace("-", "").replace("_", "").isalnum() or cid in ids:
            raise ValueError("题目 ID 必须唯一且无路径字符")
        ids.add(cid)
        if not case.get("paper_id") or not isinstance(case.get("question"), str) or not case["question"].strip():
            raise ValueError("缺少论文 ID 或问题")
        if case.get("mode", "scoped") not in ("scoped", "fulltext"):
            raise ValueError("未知模式")
        source = Path(case["source_path"])
        if len(source.read_text(encoding="utf-8").strip()) < 1000:
            raise ValueError("正文文件过短")
        if fingerprint(source) != case.get("source_sha256"):
            raise ValueError("正文指纹已改变")
    return cases


def snapshot_db(source: Path, destination: Path) -> None:
    """sqlite backup 取得一致快照；源连接严格 mode=ro。"""
    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


async def collect_stream(stream, timeout: float | None = None) -> dict:
    """完成事件不等于有效答案；超时/中断保留已实际接收的文字与状态。"""
    events, deltas, done = [], [], None
    provenance = None
    failure = None

    async def _consume() -> None:
        nonlocal done, provenance
        async for frame in stream:
            for line in frame.decode("utf-8").splitlines():
                if not line.startswith("data: "):
                    continue
                event = json.loads(line[6:])
                if not isinstance(event, dict):
                    raise ValueError("bad_event")
                if event.get("type") == "delta":
                    if not isinstance(event.get("text"), str):
                        raise ValueError("bad_delta")
                    deltas.append(event["text"])
                elif event.get("type") == "generation_provenance":
                    provenance = event.get("generation_provenance")
                    events.append(event)
                elif event.get("type") == "done":
                    if done is not None:
                        raise ValueError("duplicate_done")
                    # 会话不复制；只记录实际保存消息的生成状态。
                    session = event.get("session") or {}
                    messages = session.get("messages") or []
                    saved = messages[-1] if messages and messages[-1].get("role") == "assistant" else {}
                    saved_trace = saved.get("generation_provenance")
                    emitted_trace = event.get("generation_provenance")
                    if saved_trace is not None and emitted_trace is not None and saved_trace != emitted_trace:
                        raise ValueError("model_provenance_mismatch")
                    provenance = saved_trace if saved_trace is not None else emitted_trace
                    saved_status = messages[-1].get("generation_status") if messages else None
                    done = {k: v for k, v in event.items() if k != "session"}
                    if saved_status:
                        done["generation_status"] = saved_status
                else:
                    events.append(event)

    try:
        if timeout is None:
            await _consume()
        else:
            await asyncio.wait_for(_consume(), timeout=timeout)
    except (asyncio.TimeoutError, TimeoutError):
        failure = "TimeoutError"
    except Exception as exc:
        # 原始异常可能包含 URL/凭证；记录类型及已有片段，不伪造完成。
        failure = type(exc).__name__
    partial = "".join(deltas)
    if failure or done is None:
        return {"reply": partial, "model_partial_reply": partial, "generation_provenance": provenance,
                "error": failure or "missing_done", "events": events,
                "sources": (done or {}).get("sources") or next((e.get("sources", []) for e in reversed(events) if e.get("type") == "sources"), []),
                "generation_status": "interrupted" if partial else "failed"}
    done["generation_provenance"] = provenance
    done["events"] = events
    done["model_partial_reply"] = partial if done.get("error") else ""
    if done.get("generation_status") in {"failed", "interrupted", "stopped", "truncated"} and not done.get("error"):
        done["error"] = "incomplete_generation"
    if not done.get("error") and (not isinstance(done.get("reply"), str) or not done["reply"].strip()):
        done["error"] = "empty_reply"
    if done.get("error"):
        if done.get("generation_status") != "truncated":
            done["generation_status"] = "interrupted" if partial or done.get("generation_status") in {"interrupted", "stopped"} else "failed"
    else:
        done["generation_status"] = "complete"
    return done


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def run(cases, out: Path, timeout: float) -> list[dict]:
    from app.backend import chat
    from app.backend.session import get_store
    results = []
    for case in cases:
        start = time.monotonic()
        base = {k: case[k] for k in ("id", "paper_id", "question", "source_path", "source_sha256")}
        base["mode"] = case.get("mode", "scoped")
        provenance = None
        try:
            if base["mode"] == "fulltext":
                text = Path(case["source_path"]).read_text(encoding="utf-8")
                context = "下面是用户指定论文的完整本地文本。仅根据原文回答；没有依据时直说。\n\n" + text
                from core.generation_provenance import GenerationTrace
                provenance = GenerationTrace()
                reply, error, thinking = await asyncio.wait_for(asyncio.to_thread(
                    chat.generate_reply_full, [{"role": "user", "content": case["question"]}],
                    context_text=context, provenance=provenance), timeout)
                result = {"reply": reply, "error": str(error) if error else None,
                          "thinking": thinking, "context_chars": len(context), "sources": [],
                          "generation_provenance": provenance.snapshot()}
            else:
                session = get_store().create("论文理解实测 " + case["id"])
                if session is None:
                    raise RuntimeError("隔离会话创建失败")
                result = await collect_stream(chat.stream_chat_response(
                    session["id"], case["question"], web_search=False,
                    paper_id=case["paper_id"]), timeout=timeout)
                result["session_id"] = session["id"]
        except Exception as exc:
            # 不输出供应商原始异常，可能携带 URL 或凭证。
            result = {"reply": "", "error": type(exc).__name__,
                      "generation_provenance": provenance.snapshot() if provenance is not None else None}
        from benchmarks.paper_qa_review import generation_state
        result["generation_status"] = generation_state(result)
        if result["generation_status"] != "complete" and not result.get("error"):
            result["error"] = "empty_reply"
        result = {**base, **result, "elapsed_seconds": round(time.monotonic() - start, 3)}
        write_json(out / (case["id"] + ".json"), result)
        results.append(result)
        print(json.dumps({"id": case["id"], "mode": base["mode"],
                          "seconds": result["elapsed_seconds"], "error": result.get("error"),
                          "reply_chars": len(result.get("reply", "")),
                          "sources": len(result.get("sources", []))}, ensure_ascii=False), flush=True)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="必须是尚不存在的新目录")
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout 必须为正")
    cases = read_cases(args.cases)
    if not args.db.is_file() or not args.config.is_file():
        parser.error("论文库或配置不存在")
    args.out.mkdir(parents=True, exist_ok=False)
    args.out.chmod(0o700)
    runtime = args.out / "runtime"
    runtime.mkdir()
    config_data = args.config.read_bytes()
    (runtime / "config.json").write_bytes(config_data)
    (runtime / "config.json").chmod(0o600)
    before = fingerprint(args.db)
    snapshot_db(args.db, runtime / "papers.db")
    os.environ["ASSISTANT_DATA_DIR"] = str(runtime.resolve())
    os.environ["PAPERS_DB"] = str((runtime / "papers.db").resolve())
    os.environ["C8_SCHEDULER_ENABLED"] = "0"
    sys.path.insert(0, str(ROOT))
    from app.backend import chat, config
    from app.backend.llm_runtime import LLMTarget
    target = LLMTarget.from_settings(config.config.llm)
    metadata = {"database": str(args.db.resolve()), "database_sha256_before": before,
                "cases_sha256": fingerprint(args.cases),
                "provider": target.provider, "model": target.model,
                "base_url": target.public_base_url,
                "max_tokens": config.config.llm.max_tokens,
                "reasoning_mode": config.config.llm.reasoning_mode,
                "temperature": config.config.llm.temperature,
                "case_count": len(cases), "web_search": False,
                "source_code_sha256": {str(p.relative_to(ROOT)): fingerprint(p) for p in
                    (Path(chat.__file__), Path(__file__).resolve(), ROOT / "benchmarks/paper_qa_review.py",
                     ROOT / "app/backend/llm_runtime.py", ROOT / "indexer/search.py",
                     ROOT / "indexer/question_coverage.py", ROOT / "indexer/overview_evidence.py",
                     ROOT / "indexer/method_evidence.py", ROOT / "core/sections.py",
                     ROOT / "indexer/parameter_evidence.py",
                     ROOT / "indexer/named_parameters.py", ROOT / "indexer/simulation_parameters.py",
                     ROOT / "indexer/formula_evidence.py",
                     ROOT / "core/papertext.py", ROOT / "core/scientific_text.py",
                     ROOT / "core/generation_provenance.py", ROOT / "skills/router.py")}}
    metadata["snapshot_sha256"] = fingerprint(runtime / "papers.db")
    write_json(args.out / "metadata.json", metadata)
    try:
        results = asyncio.run(run(cases, args.out, args.timeout))
    finally:
        metadata["database_sha256_after"] = fingerprint(args.db)
        metadata["original_database_unchanged"] = metadata["database_sha256_after"] == before
        write_json(args.out / "metadata.json", metadata)
    write_json(args.out / "results.json", results)
    from benchmarks.paper_qa_review import build_review_template, build_review_report, write_review_package
    template = build_review_template(cases, results, metadata)
    write_review_package(args.out, template, build_review_report(cases, results, metadata, template))
    return 0 if metadata["original_database_unchanged"] and not any(r.get("error") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
