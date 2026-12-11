#!/usr/bin/env python3
"""scripts/probes/probe_vector_leg.py —— 实测向量腿现在到底贡献多少

    PAPER_EMBED_URL=http://127.0.0.1:11450 \
      python3 scripts/probes/probe_vector_leg.py

## 为什么要有这个工具

「表里有 N 条向量」与「检索时用上了它」是**两件事**，而这两件事
都很难从日志或界面看出来。本项目反复在治的假绿灯正是这一族。

更重要的是：这个答案**会变** —— 回填每跑完一段、换一次模型、
夜间任务每拉一批新论文，它都不一样 ⇒ 必须能**随时重测**，
而不是记一个数字。

## ⚠ 三个必须分开的量（第一版把它们混了，得出过错的结论）

1. **命中块数** —— 引擎给了多少个「块」。`top_k` 是上限不是配额。
2. **去重论文数** —— 用户实际看到几篇**不同**的论文。界面上才是这个数。
3. **增量论文数** —— 开了向量腿之后、多出来多少篇纯 FTS 召不到的。

⚠⚠ `retrieve()` 返回的是**块**不是论文。同一篇论文可能占掉 10 条里的
6 条（实测「activation steering」10 块只来自 **4 篇**）。
⇒ 只看「命中条数两边都是 10」会得出「两边一样」的结论，
   而实际上**体感召回**是 4 篇 vs 8 篇 —— 差距很大。
   混淆这两个数是本工具第一版的实际错误，记在这里以免重犯。

## 读结果时必须一起看的第三个数

`语料里 ≤1 块的论文占 95.6%`（真库 18142 篇实测）。
这些论文只有「标题+摘要」一个块 ⇒ 向量腿在它们身上
**本来就没有多文本可匹配** ⇒
「把向量回填到 100%」对检索质量的提升是**有上限的**，
真正的杠杆是**正文覆盖**（4.4%）。本工具会把这个数一起打出来。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚖⚠ **第四十三轮：查询集收成唯一一份**（`scripts/probes/probe_queries.py`）
#   ⇒ ⇒ 本探针**只许 import**，不许自带抄本
#   ⇒ ⇒ 守卫：`tests/scripts/test_probe_queries_single_source.py`
from scripts.probes.probe_queries import PROBE_QUERIES  # noqa: E402


def _ro(db: str) -> sqlite3.Connection:
    """只读连接 + **等锁**。

    ⚠⚠ 2026-10-11 补 `busy_timeout`。
    `mode=ro` 只保证「本连接不写」，**不保证「不被写事务阻塞」** ——
    后台跑着全量补全时，体检脚本本来会**立刻**抛
    `database is locked`，而它恰恰是那种「任务跑着时最想用」的工具。

    30 秒足够等到写方的下一个提交点
    （`backfill_proceedings.COMMIT_EVERY = 20`）。
    """
    c = sqlite3.connect(Path(db).expanduser().resolve().as_uri() + "?mode=ro", uri=True)
    c.execute("PRAGMA busy_timeout=30000")
    return c


def _corpus(db: str) -> dict:
    with closing(_ro(db)) as conn:
        n_chunk = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_vec = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        n_paper = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        dims = [row[0] for row in conn.execute("SELECT DISTINCT dim FROM embeddings")]
    return {"papers": n_paper, "chunks": n_chunk, "vec": n_vec,
            "dim": dims, "cover": 100.0 * n_vec / max(n_chunk, 1)}


def _thin(db: str) -> dict:
    """≤1 块的论文占比 —— 决定「向量腿还能提升多少」的天花板。"""
    with closing(_ro(db)) as conn:
        row = conn.execute("""SELECT SUM(CASE WHEN k<=1 THEN 1 ELSE 0 END), COUNT(*)
                              FROM (SELECT p.id, COUNT(ch.id) k FROM papers p
                                    LEFT JOIN chunks ch ON ch.paper_id=p.id
                                    GROUP BY p.id)""").fetchone()
    thin, tot = int(row[0] or 0), int(row[1] or 0)
    return {"thin": thin, "tot": tot, "pct": 100.0 * thin / max(tot, 1)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="", help="论文库路径（默认取 PAPERS_DB 或应用数据目录）")
    ap.add_argument("--top-k", type=int, default=10)
    ap.add_argument("--url", default=os.environ.get("PAPER_EMBED_URL", ""),
                    help="embedding 端点（默认取 PAPER_EMBED_URL）")
    ap.add_argument("--json-out", default="",
                    help="把结果落成 JSON（⚠ 第四十三轮加：账本规矩「只写"
                         "『见探针』等于没写」⇒ 那些数必须能被机器读）")
    a = ap.parse_args()

    from core.pull_state import current_db_path
    db = str(Path(a.db or current_db_path()).expanduser().resolve())
    if not Path(db).is_file():
        print("✗ 找不到库：%s" % db, file=sys.stderr)
        return 3
    if not a.url:
        print("✗ 没给 embedding 端点（--url 或 PAPER_EMBED_URL）；未运行探针。", file=sys.stderr)
        return 2

    try:
        info = _corpus(db)
        thin = _thin(db)
    except sqlite3.DatabaseError as exc:
        print("✗ 无法读取论文库 %s：%s" % (db, exc), file=sys.stderr)
        return 3
    print("语料：论文 %d · 块 %d · 向量 %d（覆盖 %.1f%%）· dim=%r"
          % (info["papers"], info["chunks"], info["vec"], info["cover"],
             info["dim"][:3]))
    print("      ≤1 块的论文 %d/%d = %.1f%%（只有标题+摘要，"
          "向量腿在它们身上没有多文本可匹配）"
          % (thin["thin"], thin["tot"], thin["pct"]))
    from indexer.search import PaperRetriever
    r = PaperRetriever(db_path=db, embed_model="bge-m3", ollama_url=a.url)
    st = r.index_status().get("vector") or {}
    print("\nindex_status.vector：%s" % st)
    probe = r._embed_query("probe")
    print("_embed_query：%s" % ("None（**后端不可用**）" if probe is None
                               else "%d 维 ✓" % len(probe)))
    if probe is None:
        return 2

    print("\n%-40s | %7s %7s | %7s %7s | %s"
          % ("查询", "双腿块", "双腿篇", "FTS块", "FTS篇", "增量篇"))
    print("-" * 82)
    tb = tf = pb = pf = inc = 0
    per_query = []
    for q in PROBE_QUERIES:
        both = r.retrieve(q, top_k=a.top_k, use_vector=True)
        fts = r.retrieve(q, top_k=a.top_k, use_vector=False)
        bset = {h.get("paper_id") for h in both}
        fset = {h.get("paper_id") for h in fts}
        d = len(bset - fset)
        tb += len(both); tf += len(fts); pb += len(bset)
        pf += len(fset); inc += d
        per_query.append({
            "query": q,
            "both_blocks": len(both), "both_papers": len(bset),
            "fts_blocks": len(fts), "fts_papers": len(fset),
            "vector_new_papers": d,
        })
        print("%-40s | %7d %7d | %7d %7d | %d"
              % (q[:40], len(both), len(bset), len(fts), len(fset), d))
    print("-" * 82)
    print("命中块数：双腿 %d · 纯FTS %d" % (tb, tf))
    print("去重论文：双腿 %d · 纯FTS %d" % (pb, pf))
    print("向量腿**新增**（FTS 召不到）：%d 篇" % inc)
    print()
    print("怎么读（别把前两个混成一个数）：")
    print("  · 块数两边相同 ⇒ top_k 是上限，不是配额，不是「召回一样」")
    print("  · 论文数 %d vs %d 才是**体感召回**（界面上用户看到几篇不同论文）"
          % (pb, pf))
    print("  · 新增 %d 篇 ⇒ 向量腿确实扩大了召回面" % inc)
    print("  · 天花板：%.1f%% 的论文只有 1 个块 ⇒ "
          "**回填到 100%% 的提升有上限**，真正的杠杆是正文覆盖" % thin["pct"])

    if a.json_out:
        import json
        payload = {
            "db": str(db),
            "embed_url": a.url,
            "top_k": int(a.top_k),
            "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            # ⚖ 口径随收据走（第四十三轮的规矩）
            "queries": list(PROBE_QUERIES),
            "corpus": info,
            "thin_papers": thin,
            "totals": {
                "both_blocks": tb, "fts_blocks": tf,
                "both_papers": pb, "fts_papers": pf,
                "vector_new_papers": inc,
            },
            "per_query": per_query,
        }
        with open(a.json_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("\n✅ 已落成 JSON：%s" % a.json_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())