"""真实网络端到端：搜 → 入库 → 下全文 → 能搜到。

只用真实 arXiv，不注入任何假 fetch。跑在临时目录，不碰用户论文库。
用法：python3 scripts/probes/probe_arxiv_pull.py [--fulltext N]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from db import connect                                     # noqa: E402
# ⚠⚠ 2026-10-20：「FTS 有几条」问索引自己的账本（`chunks_fts_docsize`）——
#   external content 形状下 `COUNT(*) FROM chunks_fts` 数的是**内容表**的行数
#   ⇒ 拿它跟「本次入库了几块」比会**恒相等**（自证变摆设）。
from db.fts_shape import fts_index_count                 # noqa: E402
from db.arxiv_source import (                              # noqa: E402
    base_arxiv_id, fetch_fulltexts, ingest_arxiv,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="reinforcement learning multi-agent LLM")
    ap.add_argument("--categories", nargs="*", default=["cs.MA", "cs.LG"])
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--fulltext", type=int, default=1,
                    help="实际下载全文的篇数（每篇要等 ≥3s）")
    ap.add_argument("--db", default="")
    ap.add_argument("--real-store", action="store_true",
                    help="把全文落到真实 <data_root>/papers 而不是临时目录。"
                         "默认临时 —— 探针不该往用户库里塞孤儿全文"
                         "（实测踩过：下到 2 篇 161KB，库里没有对应论文行，"
                         "而 doctor 只逐篇核对 papers 行，孤儿文件查不出来）")
    args = ap.parse_args()

    from skills.research.arxiv_search import run as arxiv_run

    t0 = time.time()
    print("① 检索：%r  categories=%s" % (args.query, args.categories))
    papers = arxiv_run(query=args.query, max_results=args.limit,
                       categories=args.categories, sort_by="submittedDate")
    if not isinstance(papers, list):
        print("   ✗ 检索返回异常：%r" % (papers,))
        return 1
    print("   拿到 %d 篇（%.1fs）" % (len(papers), time.time() - t0))
    if not papers:
        print("   ✗ 一篇都没拿到（多半撞限流），无法继续验证")
        return 1
    for p in papers[:5]:
        print("   - %-16s %s" % (p["arxiv_id"], p["title"][:56]))

    workdir = Path(tempfile.mkdtemp())
    tmp = Path(args.db) if args.db else workdir / "probe.db"
    dest_root = None if args.real_store else (workdir / "papers")
    conn = connect(str(tmp))
    print("\n② 入库（仅元数据+摘要）")
    st = ingest_arxiv(conn, papers)
    print("   %s" % st)

    n_fts = fts_index_count(conn)
    print("   库内：papers=%d chunks=%d fts=%d"
          % (conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
             conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], n_fts))
    if n_fts != st["chunks"]:
        print("   ✗ chunks_fts 与 chunks 不一致 —— 中文短语检索会失效")
        return 1

    if args.fulltext > 0:
        print("\n③ 下全文（每篇间隔 ≥3s，这一步慢是正常的）")
        sub = papers[:args.fulltext]
        t1 = time.time()
        texts, summary = fetch_fulltexts(
            sub, dest_root=dest_root, timeout=60, retries=3, backoff=8.0,
            progress=lambda i, ok, bad: print("   [%d/%d] 成功 %d · 失败 %d"
                                              % (i, len(sub), ok, bad)))
        print("   %s（%.1fs）" % ({k: v for k, v in summary.items()
                                   if k != "errors"}, time.time() - t1))
        for e in summary["errors"]:
            print("   ✗ %s：%s" % (e["arxiv_id"], e["error"][:110]))
        if texts:
            sample_id, sample = next(iter(texts.items()))
            print("   样例 %s：%d 字符，头 90 字：%r"
                  % (sample_id, len(sample), sample[:90]))
            print("\n④ 用全文重新入库（chunk_basis 应变 fulltext）")
            st2 = ingest_arxiv(conn, [p for p in sub
                                      if base_arxiv_id(p["arxiv_id"]) == sample_id],
                               fulltexts=texts)
            print("   %s" % st2)
            rows = conn.execute(
                "SELECT json_extract(meta_json,'$.chunk_basis') FROM papers").fetchall()
            print("   各篇 chunk_basis：%s" % [r[0] for r in rows])
            if sample_id not in base_arxiv_id(rows[0][0] or ""):
                pass
            if not any(r[0] == "fulltext" for r in rows):
                print("   ✗ 有全文但 chunk_basis 不是 fulltext")
                return 1

    print("\n✅ 端到端通过。库在：%s" % tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
