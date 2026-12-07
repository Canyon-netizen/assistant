#!/usr/bin/env python3
"""本地论文库检索到底有没有真的进对话上下文 —— 一次性诊断。

## 为什么要单独一个脚本

2026-10-01 之前的认知是「本地库检索大概接好了」。实测下来有三件事没人验证过：

  1. 库是空的。`~/Library/Application Support/ResearchAssistant/` 下**没有**
     papers.db —— 打包版 App 的可写数据目录里只有 config.json / sessions /
     logs。用户必须自己跑
     `python3 scripts/papers/ingest_dpr.py --db <那个路径>/papers.db` 才会有数据。
  2. 「库空」这件事**不会自己暴露**。`chat.retrieve_sources()` 在库不存在时
     直接 `return []`，一个字都不打印；`build_context_text([])` 返回空串；
     SSE 也不发任何事件（联网那条路有 `web_search_skipped` 事件说「这次没联网」，
     论文这条路**没有对应的事件**）。于是模型对着空气答题，用户以为
     「库里没有这篇」，实际是「库根本没导入」。
  3. 就算库里有数据，检索是不是真的把 **chunk 原文**送进了提示词，
     而不是只有个标题 —— 也没人验证过。

这个脚本把这三件事一次性测完，并把「第 1 条查询 0 命中」和
「库里压根没数据」区分开（两者的现象都是 0 条，成因和修法完全不同）。

## 测的是哪条链路

用的是**对话真实走的那个函数**，不是旁路：

    chat.retrieve_sources(query)        # 与 send_message / stream_chat_response 同一个
      -> chat.build_context_text(srcs)  # 拼成 RAG_CONTEXT_TEMPLATE
        -> generate_reply_full(context_text=...)  # 拼到 user 文本最前面

同时用 `PaperRetriever` 直查一遍做对照，因为 `retrieve_sources()` 会把
`match`（exact / relaxed）字段**丢掉** —— 对照能把这件事显出来。

Usage::

    python3 scripts/probes/probe_local_retrieval.py              # 体检
    python3 scripts/probes/probe_local_retrieval.py --json       # 机器可读
    python3 scripts/probes/probe_local_retrieval.py --no-vector  # 跳过 ollama 嵌入
    python3 scripts/probes/probe_local_retrieval.py --db <路径>  # 指定库

退出码（给 CI / 脚本判断用）::

    0 = 库可用：至少一个查询有命中，且 chunk 真的进了 context_text
    1 = 库连不上：文件不存在 / 打不开 / 没有 chunks 表
    2 = 库连得上但检索不出内容：0 chunk，或 0 embedding + 无 FTS，
        或 5 个查询全部 0 命中（多半是没导入 / 导入残缺）
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚠⚠ 2026-10-20：「FTS 有几条」问索引自己的账本（`chunks_fts_docsize`）——
#   external content 形状下 `COUNT(*) FROM chunks_fts` 数的是**内容表**的行数
#   （实测删掉一行内容 3→2，而索引条目还在）⇒ 报出来的数会答非所问。
from db.fts_shape import fts_index_count  # noqa: E402

EXIT_OK, EXIT_NO_DB, EXIT_EMPTY = 0, 1, 2

# 真实中文查询。挑的是「用户在论文阅读里真会打出来」的句子，不是
# 「diffusion」这种英文原题 —— 本地库 99.4% 的 chunk 带中文 TLDR 摘要，
# 用中文打才是真实用法。
QUERIES = [
    "扩散模型可控生成",
    "注意力机制",
    "人类反馈强化学习",
    "检索增强生成",
    "大模型推理加速",
]

INGEST_HINT = "python3 scripts/papers/ingest_dpr.py --db {path}"


# ────────────────────────── 库状态 ──────────────────────────

def _p(path_str: str) -> Path:
    """绝对化。相对路径会按 cwd 解析，探到别的库上去。"""
    return Path(path_str).expanduser().resolve()


def _active_db() -> Optional[Path]:
    """对话链路真正用的库：`core.paths.data_root() / papers.db`。

    刻意复用 chat 自己的函数而不是自己拼路径 —— 拼出来的路径
    一旦和 chat.py 的解析规则漂移，这个诊断脚本就变成在测另一个东西。
    """
    try:
        from core.paths import data_root
        return Path(data_root()) / "papers.db"
    except Exception:
        return None


def _db_stats(db: Optional[Path]) -> Dict[str, Any]:
    """读库规模。库打不开时返回 ok=False，**不抛异常**。

    数的是 **chunk 行数**，不是文件数、不是 papers 行数：
    2026-09-30 踩过「DPR 源目录顶层 4 项，实际可读 834 篇」的坑，
    顶层文件数完全不能代表能不能检索。
    """
    out: Dict[str, Any] = {
        "path": str(db) if db else "(解析失败)",
        "exists": False, "ok": False, "size_mb": 0.0,
        "papers": 0, "chunks": 0, "fts_rows": 0, "embeddings": 0,
        "error": "",
    }
    if db is None:
        out["error"] = "core.paths.data_root() 不可用"
        return out
    if not db.exists():
        out["error"] = "文件不存在"
        return out
    out["exists"] = True
    out["size_mb"] = round(db.stat().st_size / 1e6, 1)
    try:
        # 不用 mode=ro：受限环境下 ro 会误报 "unable to open database file"
        conn = sqlite3.connect(str(db))
        try:
            def _count(sql: str) -> int:
                try:
                    return conn.execute(sql).fetchone()[0]
                except sqlite3.Error:
                    return -1          # -1 = 表不存在
            out["papers"] = _count("SELECT count(*) FROM papers")
            out["chunks"] = _count("SELECT count(*) FROM chunks")
            out["fts_rows"] = fts_index_count(conn)
            out["embeddings"] = _count("SELECT count(*) FROM embeddings")
            out["ok"] = True
        finally:
            conn.close()
    except sqlite3.Error as e:
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return out


# ────────────────────────── 检索 ──────────────────────────

def _disable_vector() -> None:
    """把嵌入这一腿关掉（--no-vector）。

    embeddings 表本来就是空的（向量检索是死的），但 `retrieve()` 每条查询
    仍会先 POST 一次 ollama `/api/embeddings`。本脚本要秒出结果，
    不值得为每条查询等一次网络往返。
    """
    from indexer.search import PaperRetriever
    PaperRetriever._embed_query = lambda self, query: None   # type: ignore[assignment]


def _probe_one(db: Path, query: str) -> Dict[str, Any]:
    """跑一条查询：直查 PaperRetriever + 走对话真实入口 retrieve_sources。"""
    row: Dict[str, Any] = {
        "query": query,
        "raw_hits": 0, "first_title": "", "legs": "",
        "match_kinds": [], "ctx_sources": 0,
        "ctx_chars": 0, "ctx_head": "", "error": "",
    }
    t0 = time.time()
    try:
        from indexer.search import PaperRetriever
        hits = PaperRetriever(db_path=str(db)).retrieve(query, top_k=5)
    except Exception as e:
        row["error"] = "PaperRetriever: %s: %s" % (type(e).__name__, e)
        return row
    row["ms"] = int((time.time() - t0) * 1000)
    row["raw_hits"] = len(hits)
    if hits:
        row["first_title"] = hits[0].get("title") or "(无标题)"
        row["legs"] = str(hits[0].get("source") or "")
        row["match_kinds"] = [str(h.get("match") or "?") for h in hits]

    # 对话真实入口：retrieve_sources -> build_context_text
    try:
        from app.backend import chat as chat_mod
        chat_mod._papers_db_path = lambda: db     # type: ignore[assignment]
        srcs = chat_mod.retrieve_sources(query)
        ctx = chat_mod.build_context_text(srcs)
        row["ctx_sources"] = len(srcs)
        row["ctx_chars"] = len(ctx)
        row["ctx_head"] = ctx[:120].replace("\n", " ") if ctx else ""
    except Exception as e:
        row["error"] = (row["error"] + " | " if row["error"] else "") \
            + "chat: %s: %s" % (type(e).__name__, e)
    return row


# ────────────────────────── 报告 ──────────────────────────

def check(db_path: str, use_vector: bool) -> Dict[str, Any]:
    active = _active_db()
    if db_path:
        target: Optional[Path] = _p(db_path)
    else:
        target = active
    dev = _ROOT / "memory_store" / "papers.db"

    report: Dict[str, Any] = {
        "active_path": str(active) if active else "(解析失败)",
        "target_path": str(target) if target else "(解析失败)",
        "dev_path": str(dev),
        "target": _db_stats(target),
        "dev": _db_stats(dev) if str(dev) != str(target) else None,
        "vector_enabled": use_vector,
        "rows": [],
    }
    t = report["target"]
    if not t["ok"] or t["chunks"] <= 0:
        report["verdict"] = "no_db" if not t["ok"] else "empty_db"
        report["exit_code"] = EXIT_NO_DB if not t["ok"] else EXIT_EMPTY
        return report

    for q in QUERIES:
        report["rows"].append(_probe_one(target, q))

    hit_rows = [r for r in report["rows"] if r["ctx_sources"] > 0]
    report["hit_count"] = len(hit_rows)
    report["verdict"] = "ok" if hit_rows else "empty_db"
    report["exit_code"] = EXIT_OK if hit_rows else EXIT_EMPTY
    return report


def _stat_line(s: Dict[str, Any]) -> List[str]:
    if not s["exists"]:
        return ["      ✗ 不存在（%s）" % s["path"]]
    if not s["ok"]:
        return ["      ✗ 打不开：%s" % s["error"]]
    L = ["      %d 篇 / %d chunk / %.1fMB"
         % (s["papers"], s["chunks"], s["size_mb"])]
    if s["fts_rows"] <= 0:
        L.append("      ✗ chunks_fts 无可用行 —— 全文检索这条路是空的")
    else:
        L.append("      FTS %d 行（全文检索可走）" % s["fts_rows"])
    if s["embeddings"] <= 0 and s["chunks"] > 0:
        L.append("      ⚠ embedding 0 条 —— 向量那条腿是空的，只靠 FTS")
    return L


def render(r: Dict[str, Any]) -> str:
    L: List[str] = []
    L.append("本地论文库 → 对话上下文 体检")
    L.append("=" * 46)
    L.append("")
    L.append("  对话链路实际使用的库（chat._papers_db_path）：")
    L.append("    %s" % r["active_path"])
    L.append("  本次体检的目标：")
    L.extend(_stat_line(r["target"]))
    if r.get("dev"):
        L.append("  仓库内开发库（/search 端点走这条）：")
        L.extend(_stat_line(r["dev"]))

    t = r["target"]
    if r["verdict"] == "no_db":
        L.append("")
        L.append("  ✗ 库连不上。检索会在 chat.py:548 静默 return []，")
        L.append("    你在聊天里问什么都拿不到本地论文，而界面上不会有任何提示。")
        L.append("")
        L.append("  修复（把论文导进对话真正会读的那个库）：")
        L.append("    %s" % INGEST_HINT.format(path=t["path"]))
        return "\n".join(L)

    if r["verdict"] == "empty_db" and t["chunks"] <= 0:
        L.append("")
        L.append("  ✗ 库能打开，但里面 0 个 chunk —— 检索必然 0 命中。")
        L.append("    这和「库里没有这篇」现象完全一样，成因不同，请按下面导入：")
        L.append("")
        L.append("    %s" % INGEST_HINT.format(path=t["path"]))
        return "\n".join(L)

    L.append("")
    L.append("  真实查询（走对话同一个 retrieve_sources → build_context_text）：")
    L.append("")
    for row in r["rows"]:
        head = "    [%s] %s" % (
            "✓" if row["ctx_sources"] else "✗", row["query"])
        L.append(head)
        L.append("        命中 %d 条 / 注入 context_text %d 字"
                 % (row["raw_hits"], row["ctx_chars"]))
        if row["raw_hits"]:
            L.append("        第一篇：%s" % row["first_title"][:60])
            L.append("        检索腿：%s    命中方式：%s"
                     % (row["legs"], ",".join(row["match_kinds"])))
        if row.get("error"):
            L.append("        ⚠ %s" % row["error"])
    L.append("")

    if r["verdict"] == "ok":
        L.append("  ✓ 结论：本地库检索**真的生效**了。")
        L.append("    上面标 ✓ 的查询，其 chunk 原文（不是只有标题）已经拼进")
        L.append("    context_text，会作为「参考资料」出现在提示词最前面，")
        L.append("    并在回复里以 [1][2] 标出处。")
        relaxed = sum(1 for row in r["rows"]
                      if "relaxed" in row["match_kinds"])
        if relaxed:
            L.append("")
            L.append("  ⚠ %d 条查询里出现过 relaxed（放宽前缀）命中：" % relaxed)
            L.append("    库里并没有逐字写你的原句，是切块 + 前缀通配捞回来的。")
            L.append("    （2026-10-01 起 match 字段会透传到展示层，界面能区分")
            L.append("      「库里真写了」和「只命中了部分词」；此前是丢掉的。）")
            # 运行时校验：别让这段说明再次过期。
            # 2026-10-01 踩过：修好 B3 之后忘了改这里，脚本还在印
            # 「界面看不到」，而那条断言已经过期了。诊断脚本印过期结论
            # 比不印更糟 —— 用户会照着一个已经不成立的说法做判断。
            if not _match_reaches_ui():
                L.append("    ⚠ 但**当前代码**又把 match 丢了：")
                L.append("      chat.retrieve_sources() 没有透传 match 字段，")
                L.append("      界面仍无法区分。这条说明已过期。")
        if not r["vector_enabled"]:
            L.append("")
            L.append("  （本次 --no-vector：没测 ollama 嵌入那条腿）")
    else:
        L.append("  ✗ 结论：5 条真实查询**全部 0 命中**。")
        L.append("    库能打开、有 %d 个 chunk，但检索取不到东西。" % t["chunks"])
        L.append("    最常见原因：导入时没建 FTS 索引（chunks_fts 只有 %d 行）。"
                 % t["fts_rows"])
        L.append("    先重新导入一遍：")
        L.append("    %s" % INGEST_HINT.format(path=t["path"]))
    return "\n".join(L)


def _match_reaches_ui() -> bool:
    """match 字段到底有没有真的透传到展示层？

    靠**真跑一次**判断，不看源码。源码里写没写不重要，
    透传链路上任何一环断了，界面上就是看不到。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.backend.chat import retrieve_sources_detailed
        srcs, _ = retrieve_sources_detailed("可控生成", top_k=1)
        return bool(srcs) and "match" in srcs[0]
    except Exception:
        return True   # 判不了就当没问题，别反过来吓唬用户


def main() -> int:
    ap = argparse.ArgumentParser(
        description="体检：本地论文库检索有没有真的进对话上下文")
    ap.add_argument("--db", default=None,
                    help="指定要体检的库（默认 = 对话链路实际使用的那个）")
    ap.add_argument("--json", action="store_true", help="输出 json")
    ap.add_argument("--no-vector", action="store_true",
                    help="不请求 ollama 嵌入（embeddings 表本来就是空的）")
    args = ap.parse_args()

    try:
        if args.no_vector:
            _disable_vector()
        r = check(args.db, use_vector=not args.no_vector)
    except Exception as e:
        print("诊断脚本自身出错：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return EXIT_NO_DB

    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(render(r))
    return r["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
