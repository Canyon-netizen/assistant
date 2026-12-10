"""组会和引用核查共用的本机正文与模型调用约束。"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from itertools import islice, repeat
from typing import Any, TypeVar

from reading.llm import BudgetExceeded, Caller
from reading.matrix import MatrixModelError, _decode_model_json, _load_paper, _make_caller, _matrix_quote


_NUMBERS = re.compile(
    r"(?<![A-Za-z0-9_.])[-+−]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][-+]?\d+)?(?:\s*(?:\\?%|％|percent\b))?(?!\d)",
    re.I,
)
_ABSTRACT = re.compile(r"^(?:(?:\d+[.\d]*\s+)?(?:abstract|摘要))\s*[:.]?$", re.I)
_REFERENCES = re.compile(r"^(?:\d+[.\d]*\s+)?(?:references|bibliography|参考文献)\b", re.I)
_Job = TypeVar("_Job")


class ModelUnavailable(MatrixModelError):
    """基础设施重试已用尽，或本次工作流的调用预算已耗尽。"""


def parse_chunk_id(value: Any) -> int | None:
    """解析模型返回的整数块号和带可选编号前缀的数字字符串。"""
    if type(value) is bool:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        prefix = "#" if text.startswith("#") else "chunk:"
        text = text.removeprefix(prefix).strip()
        if text.isdigit():
            try:
                return int(text)
            except ValueError:
                pass
    return None


def extract_numbers(text: str) -> list[str]:
    """提取带小数、千位分隔和百分号的原样数值。"""
    return [match.group().strip() for match in _NUMBERS.finditer(text)]


def number_key(number: str) -> str:
    """规整数值书写，保留百分比单位。"""
    value = re.sub(r"\s+|\\|,", "", number).casefold().replace("−", "-").replace("％", "%")
    value = value.replace("percent", "%").lstrip("+")
    value = re.sub(r"^(-?)\.", r"\g<1>0.", value)
    return re.sub(r"\.(\d+)(?=%?$|e)",
                  lambda m: ("." + m[1].rstrip("0") if m[1].rstrip("0")[-1:] in "123456789"
                             else m[0]) if m[1].rstrip("0") else "", value)


def load_sources(conn: sqlite3.Connection, paper_id: str) -> tuple[dict, list[dict], dict]:
    """加载论文与可作为正文证据的块，排除摘要索引与参考文献。"""
    with nullcontext() if conn.in_transaction else conn:
        if not conn.in_transaction:
            conn.execute("BEGIN")
        paper, chunks = _load_paper(conn, paper_id)
        raw = conn.execute("SELECT meta_json FROM papers WHERE id=?", (paper_id,)).fetchone()[0]
    try:
        meta = json.loads(raw or "{}")
    except (ValueError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    abstract = paper["abstract"] or "\n\n".join(
        chunk["text"].strip() for chunk in chunks
        if chunk["text"].strip() and _ABSTRACT.fullmatch(chunk["section"].strip("# "))
    )
    paper["abstract"] = abstract
    abstract_blob = " ".join(f'{paper["title"]} {abstract}'.split()).casefold()
    body = [
        chunk for chunk in chunks
        if meta.get("chunk_basis") != "api"
        and chunk["text"].strip()
        and not _ABSTRACT.fullmatch(chunk["section"].strip("# "))
        and not _REFERENCES.match(chunk["section"].lstrip("# "))
        and " ".join(chunk["text"].split()).casefold() not in abstract_blob
    ]
    paper["reading_depth"] = "body" if body else "abstract_only" if abstract else "metadata_only"
    return paper, body, meta


def workflow_caller(
    enabled: bool, caller: Caller | None, state: sqlite3.Connection,
    client_factory: Callable[[], Any] | None, run_id: str, actor: str,
) -> tuple[Caller | None, str]:
    """复用本机模型配置和记账器，配置不可用时返回降级原因。"""
    if not enabled:
        return None, "已关闭模型"
    if caller is not None:
        return caller, ""
    state_path = state.execute("PRAGMA database_list").fetchone()[2]
    if not state_path:
        return None, "模型调用需要文件型状态库"
    try:
        caller = _make_caller(state_path, client_factory)
    except (MatrixModelError, OSError, RuntimeError, ValueError) as exc:
        return None, str(exc)
    caller.actor = actor
    caller.run_id = run_id
    return caller, ""


def ordered_model_results(
    jobs: list[_Job], caller: Caller | None, build: Callable[[_Job, Caller | None], dict],
) -> Iterator[dict]:
    """分批并发并按输入顺序返回，遇到模型不可用时后续批次走降级。"""
    workers = min(4, len(jobs))
    pool = ThreadPoolExecutor(max_workers=workers) if caller is not None and workers > 1 else nullcontext()
    with pool as executor:
        pending = iter(jobs)
        for job in pending:
            if executor is not None and caller is not None:
                batch = [job, *islice(pending, workers - 1)]
                results = list(executor.map(build, batch, repeat(caller)))
            else:
                results = [build(job, caller)]
            for result in results:
                if result.get("model_unavailable"):
                    caller = None
                yield result


def model_object(caller: Caller, name: str, system: str, payload: dict, max_tokens: int,
                 *, retry_invalid_json: bool = True, **call_options) -> dict:
    """调用共享模型并只接受完整的 JSON 对象。"""
    prompt = json.dumps(payload, ensure_ascii=False)
    attempts = 2 if retry_invalid_json else 1
    for attempt in range(attempts):
        try:
            result = caller.call(name, system, prompt, max_tokens=max_tokens,
                                 temperature=0.2 if attempt else 0, **call_options)
        except BudgetExceeded as exc:
            raise ModelUnavailable("模型调用已超过本次预算") from exc
        except Exception as exc:
            error_type = ModelUnavailable if getattr(exc, "infra_error", False) else MatrixModelError
            raise error_type(f"模型调用失败（{type(exc).__name__}）") from exc
        try:
            if not isinstance(result, dict) or result.get("truncated") or not isinstance(result.get("text"), str):
                raise ValueError("模型未返回完整文本")
            value = _decode_model_json(result["text"], "{")
            if not isinstance(value, dict):
                raise ValueError("模型须返回 JSON 对象")
            return value
        except ValueError as exc:
            if attempt == attempts - 1:
                raise
            prompt += f"\n\n上次输出未通过校验：{exc}。请只输出完整、合法的 JSON 对象。"


def original_quote(quote: Any, source: str, *, max_chars: int = 420) -> str:
    """从指定原文取回模型摘录对应的字面文本。"""
    if not isinstance(quote, str) or not 8 <= len(quote.strip()) <= 800:
        return ""
    if len(re.findall(r"\w+", quote)) < 3 and len(re.findall(r"[\u3400-\u9fff]", quote)) < 8:
        return ""
    return _matrix_quote(quote, source, max_chars=max_chars) or ""
