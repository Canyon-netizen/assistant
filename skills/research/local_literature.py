"""local_literature skill — 把本地论文库的全文块变成可引用的证据包。

为什么需要它
------------
workflows/templates/literature_map.yaml 原先只有两路 arXiv 检索（标题+摘要），
不读本地 107 万全文块。用户问「这个方向现在有哪些工作」时，综述依据停留在摘要；
而本地库明明有全文，检索侧（indexer.search.PaperRetriever）也早就支持混合召回。

本 skill 只做一件事：按主题召回本地库证据块，如实报告读到了什么：
- 每条 block 带 paper_id / section / match / source，便于综述回查；
- section=abstract 或 match=abstract_only 的块明确标成「只到摘要」；
- coverage 给出返回论文数/块数/字符数、是否被预算截断；
- 库不存在 / 空库 / 0 命中 / 向量腿没跑 都有独立状态，不静默返回空。

不做什么
--------
- 不下载、不索引、不写库（只读）；
- 不生成综述正文（那是模板 prompt 步骤的职责）；
- 不把摘要说成全文：basis 字段就是为这件事存在的。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_NAME = "local_literature"
SKILL_VERSION = "1.0.0"

DEFAULT_TOP_K = 6
DEFAULT_MAX_BLOCKS = 24
DEFAULT_MAX_CHARS = 12000
DEFAULT_PER_PAPER_BLOCKS = 3
MAX_TOP_K = 30


def _data_db_path() -> str:
    from core.paths import data_path
    return str(data_path("papers.db"))


def _papers_count(db_path: str) -> Optional[int]:
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=3)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _failure(reason: str, hint: str = "") -> Dict[str, Any]:
    """全盘失败：只留说明性键（引擎据此判 failed 而不是 partial）。"""
    out: Dict[str, Any] = {"error": reason}
    if hint:
        out["hint"] = hint
    return out


def run(topic: str, db_path: Optional[str] = None, top_k: int = DEFAULT_TOP_K,
        max_blocks: int = DEFAULT_MAX_BLOCKS, max_chars: int = DEFAULT_MAX_CHARS,
        per_paper_blocks: int = DEFAULT_PER_PAPER_BLOCKS,
        use_vector: Any = "auto") -> Dict[str, Any]:
    """按主题召回本地全文证据块。

    Args:
        topic: 主题/检索式（自然语言可；中文会走 FTS 分词）
        db_path: 论文库路径；默认 core.paths.data_path("papers.db")
        top_k: 最多返回多少篇论文（1..30）
        max_blocks: 最多返回多少块（防止综述 prompt 被撑爆）
        max_chars: 证据正文总字符预算；超出会截断并标 truncated
        per_paper_blocks: 每篇最多几块（保证覆盖面，不被一篇淹没）
        use_vector: auto（默认）| True | False，只影响向量腿
    """
    if not isinstance(topic, str) or not topic.strip():
        return _failure("topic 不能为空：需要一个研究主题或检索式",
                        "例：local_literature(topic='dual encoder retrieval')")
    topic = topic.strip()
    try:
        top_k = max(1, min(int(top_k), MAX_TOP_K))
    except (TypeError, ValueError):
        top_k = DEFAULT_TOP_K
    try:
        max_blocks = max(1, min(int(max_blocks), 200))
    except (TypeError, ValueError):
        max_blocks = DEFAULT_MAX_BLOCKS
    try:
        max_chars = max(50, min(int(max_chars), 200000))
    except (TypeError, ValueError):
        max_chars = DEFAULT_MAX_CHARS
    try:
        per_paper_blocks = max(1, min(int(per_paper_blocks), max_blocks))
    except (TypeError, ValueError):
        per_paper_blocks = DEFAULT_PER_PAPER_BLOCKS
    try:
        path = str(Path(db_path).expanduser()) if db_path else _data_db_path()
    except Exception as exc:  # noqa: BLE001
        return _failure("db_path 无法解析：%s: %s" % (type(exc).__name__, exc))

    if not Path(path).is_file():
        return {
            "status": "no_library", "topic": topic, "papers": [], "blocks": 0,
            "coverage": {"papers_returned": 0, "blocks_returned": 0,
                         "chars_returned": 0, "max_chars": max_chars,
                         "truncated": False, "library_papers": 0},
            "retrieval": {"vector_attempted": False, "vector_error": "",
                          "fts_error": ""},
            "note": "本地论文库不存在（%s）。本次综述没有本地全文证据；"
                    "如需用本地库，请先导入/拉取论文。" % path,
        }

    library_papers = _papers_count(path)
    if library_papers is None:
        return _failure("本地论文库无法作为 SQLite 读取（可能损坏或不是论文库）：%s" % path,
                        "检查文件是否为 papers.db；可先用 paper_indexer(action='stats') 自查。")
    if library_papers == 0:
        return {
            "status": "empty_index", "topic": topic, "papers": [], "blocks": 0,
            "coverage": {"papers_returned": 0, "blocks_returned": 0,
                         "chars_returned": 0, "max_chars": max_chars,
                         "truncated": False, "library_papers": 0},
            "retrieval": {"vector_attempted": False, "vector_error": "",
                          "fts_error": ""},
            "note": "本地论文库是空的。本次综述没有本地全文证据。",
        }

    try:
        from indexer.search import PaperRetriever
        retriever = PaperRetriever(db_path=path)
        if use_vector == "auto":
            hits = retriever.retrieve(topic, top_k=min(MAX_TOP_K, top_k * 4))
        else:
            hits = retriever.retrieve(topic, top_k=min(MAX_TOP_K, top_k * 4),
                                      use_vector=bool(use_vector))
    except Exception as exc:  # noqa: BLE001 —— 库损坏/查询失败一律显式失败
        return _failure("本地库检索失败：%s: %s" % (type(exc).__name__, str(exc)[:300]),
                        "检查论文库是否完整；可先用 paper_indexer(action='stats') 自查。")

    retrieval = {
        "vector_attempted": bool(getattr(retriever, "_vector_attempted", False)),
        "vector_error": str(getattr(retriever, "_vector_error", "") or ""),
        "fts_error": str(getattr(retriever, "_fts_error", "") or ""),
    }
    if retrieval["vector_attempted"] and retrieval["vector_error"]:
        retrieval["note"] = "向量腿失败，已退回关键词/标题腿：%s" % retrieval["vector_error"]
    elif not retrieval["vector_attempted"]:
        retrieval["note"] = "本次没有发起向量检索（只用全文关键词/标题腿）"

    papers: List[Dict[str, Any]] = []
    by_pid: Dict[str, Dict[str, Any]] = {}
    chars = 0
    blocks = 0
    truncated = False
    for hit in hits or []:
        if blocks >= max_blocks:
            truncated = True
            break
        pid = str(hit.get("paper_id") or "")
        if not pid:
            continue
        text = str(hit.get("text") or "")
        if not text:
            continue
        entry = by_pid.get(pid)
        if entry is None:
            if len(papers) >= top_k:
                continue
            entry = {"paper_id": pid, "title": str(hit.get("title") or ""),
                     "source": str(hit.get("source") or ""), "blocks": []}
            by_pid[pid] = entry
            papers.append(entry)
        if len(entry["blocks"]) >= per_paper_blocks:
            continue
        basis = "abstract" if (str(hit.get("section") or "") == "abstract"
                               or hit.get("match") == "abstract_only") else "fulltext"
        remain = max_chars - chars
        if remain <= 0:
            truncated = True
            break
        clipped = text[:remain]
        if len(clipped) < len(text):
            truncated = True
        chars += len(clipped)
        entry["blocks"].append({
            "chunk_id": hit.get("chunk_id"),
            "section": str(hit.get("section") or ""),
            "basis": basis,
            "match": str(hit.get("match") or ""),
            "source": str(hit.get("source") or ""),
            "score": hit.get("score"),
            "text": clipped,
            "text_truncated": len(clipped) < len(text),
        })
        blocks += 1
        if chars >= max_chars:
            truncated = True
            break

    if not papers:
        return {
            "status": "no_hits", "topic": topic, "papers": [], "blocks": 0,
            "coverage": {"papers_returned": 0, "blocks_returned": 0,
                         "chars_returned": 0, "max_chars": max_chars,
                         "truncated": False, "library_papers": library_papers},
            "retrieval": retrieval,
            "note": "本地库有 %s 篇论文，但主题「%s」没有召回任何正文块。"
                    "本次综述没有本地全文证据。" % (library_papers, topic),
        }

    abstract_only = sum(1 for p in papers
                        if all(b["basis"] == "abstract" for b in p["blocks"]))
    return {
        "status": "ok", "topic": topic, "papers": papers, "blocks": blocks,
        "coverage": {"papers_returned": len(papers), "blocks_returned": blocks,
                     "chars_returned": chars, "max_chars": max_chars,
                     "truncated": truncated, "library_papers": library_papers,
                     "papers_only_abstract": abstract_only},
        "retrieval": retrieval,
        "note": "本地全文证据 %d 篇 / %d 块 / %d 字符%s。"
                "basis=abstract 的块只到摘要，不能当全文证据。"
                % (len(papers), blocks, chars,
                   "（已按预算截断）" if truncated else ""),
    }


_RUN_KEYS = ("topic", "db_path", "top_k", "max_blocks", "max_chars",
             "per_paper_blocks", "use_vector")

METADATA = {
    "name": SKILL_NAME,
    "version": SKILL_VERSION,
    "description": "从本地论文库召回全文证据块（只读），报告覆盖/截断/降级状态",
    "inputs": {
        "topic": {"type": "str", "required": True,
                  "description": "研究主题或检索式"},
        "db_path": {"type": "str", "required": False,
                    "description": "论文库路径；默认 data_path('papers.db')"},
        "top_k": {"type": "int", "required": False, "default": DEFAULT_TOP_K},
        "max_blocks": {"type": "int", "required": False, "default": DEFAULT_MAX_BLOCKS},
        "max_chars": {"type": "int", "required": False, "default": DEFAULT_MAX_CHARS},
        "per_paper_blocks": {"type": "int", "required": False,
                             "default": DEFAULT_PER_PAPER_BLOCKS},
        "use_vector": {"type": "bool | str", "required": False, "default": "auto"},
    },
    "outputs": {
        "type": "dict",
        "description": "status=ok/no_hits/no_library/empty_index；papers[{paper_id,title,"
                       "source,blocks[{section,basis,text,...}]}]；coverage；retrieval。"
                       "失败时只返回 {error,hint}。",
    },
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    try:
        args = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
        return run(**args)
    except Exception as exc:  # noqa: BLE001
        return _failure("local_literature 执行失败：%s: %s"
                        % (type(exc).__name__, exc))


def register(router):
    router.register(SKILL_NAME, _dispatch, METADATA)


if __name__ == "__main__":
    import json
    print(json.dumps(run("dense retrieval"), ensure_ascii=False, indent=2))
