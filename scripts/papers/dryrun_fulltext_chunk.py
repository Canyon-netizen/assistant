#!/usr/bin/env python3
"""scripts/papers/dryrun_fulltext_chunk.py —— **只读**预演：把已落地的全文切一遍会怎样。

为什么有这个脚本
----------------
2026-10-02 实测：本地 `memory_store/papers/` 里有 63.3 MB 全文（834 个 .txt），
而 `chunks` 表只有 1.6 MB 的「知识卡」（1 篇 = 1 块）。全仓检索确认
`local_papers_root()` **只作为写入目标**出现；`local_txt` 只被 doctor 与本脚本这两个**只读**工具读，
`scripts/papers/doctor_papers.py` 读来查存在性 —— 没有任何代码把全文读回重建索引。
也就是说这 63.3 MB 目前是死重。

真要回填之前需要知道的四件事，都由本脚本给出：
    1. 会切出多少块（检索行为会怎么变）
    2. `section` 覆盖率（决定小节过滤/前端下拉框能不能用）
    3. 库体积会涨多少
    4. 切出来的块**长什么样**（不看实物没法判断块是不是太大/太碎）

**本脚本保证不写库**：数据库以 `mode=ro` 只读打开，且全程不执行任何 INSERT。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.paths import resource_root  # noqa: E402
from indexer.chunker import chunk_by_section, chunk_text  # noqa: E402


def _ro_conn(db_path: Path) -> sqlite3.Connection:
    """只读打开。mode=ro 让「误写」在驱动层就失败，而不是靠自觉。"""
    uri = "file:%s?mode=ro" % db_path.resolve().as_uri().replace("file://", "")
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def collect_from_chunks(db_path: Path, limit=None, use_section_chunker=True):
    """量「把**现有知识卡**重切一遍」会怎样。

    与 `collect()` 的区别：输入不是磁盘上的 `local_txt` 全文，而是
    `chunks` 表里现在那段「知识卡」。这是另一件事 —— 现有 837 篇
    1 篇 = 1 块、section 全空，换成 `chunk_by_section` 能让 section
    有值（2026-10-02 实测：837 块 → 3514 块，小节名 4 种，覆盖率 0% → 100%）。

    端到端已验证 `?section=` 过滤本身是好的（`app/backend/library.py`
    的 `_fulltext_from_chunks` 在临时库上实测：section='方法' 精确返回该节、
    不存在的小节返回空并置 section_missing=True、不传则返回全文）——
    所以「section 过滤失效」**只有这一个原因**，没有第二个 bug 在后面等着。
    """
    conn = _ro_conn(db_path)
    rows = conn.execute(
        "SELECT p.id, p.title, p.source, c.text FROM papers p "
        "JOIN chunks c ON c.paper_id = p.id ORDER BY p.id").fetchall()
    conn.close()

    chunker = chunk_by_section if use_section_chunker else chunk_text
    out = []
    for i, row in enumerate(rows):
        if limit and i >= limit:
            break
        text = row["text"] or ""
        if not text.strip():
            continue
        pieces = chunker(text)
        secs = [p[1] for p in pieces]
        out.append({
            "id": row["id"],
            "title": (row["title"] or "")[:70],
            "source": row["source"],
            "bytes": len(text),
            "chunks": len(pieces),
            "sectioned": sum(1 for s in secs if s),
            "avg_chars": round(sum(len(p[2]) for p in pieces) / len(pieces), 0) if pieces else 0,
            "max_chars": max((len(p[2]) for p in pieces), default=0),
            "sections": sorted({s for s in secs if s})[:6],
        })
    return out, 0


def collect(db_path: Path, limit=None, use_section_chunker=True):
    """读 papers 表里声明了 local_txt 的行，逐个切分并统计。"""
    conn = _ro_conn(db_path)
    sql = ("SELECT p.id, p.title, p.source, p.meta_json "
           "FROM papers p ORDER BY p.id")
    rows = conn.execute(sql).fetchall()
    conn.close()

    chunker = chunk_by_section if use_section_chunker else chunk_text
    out = []
    missing = 0
    for i, row in enumerate(rows):
        if limit and i >= limit:
            break
        meta = {}
        try:
            meta = json.loads(row["meta_json"] or "{}")
        except (TypeError, ValueError):
            pass
        local = meta.get("local_txt")
        if not local or not Path(local).is_file():
            missing += 1
            continue
        try:
            text = Path(local).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            missing += 1
            continue
        pieces = chunker(text)
        secs = [p[1] for p in pieces]
        out.append({
            "id": row["id"],
            "title": (row["title"] or "")[:70],
            "source": row["source"],
            "bytes": len(text),
            "chunks": len(pieces),
            "sectioned": sum(1 for s in secs if s),
            "avg_chars": round(sum(len(p[2]) for p in pieces) / len(pieces), 0) if pieces else 0,
            "max_chars": max((len(p[2]) for p in pieces), default=0),
            "sections": sorted({s for s in secs if s})[:6],
        })
    return out, missing


def report(items, missing, elapsed, use_section_chunker=True, from_chunks=False):
    name = "chunk_by_section" if use_section_chunker else "chunk_text"
    src = ("现有知识卡（chunks 表）" if from_chunks else "磁盘上的全文（local_txt）")
    total_chunks = sum(i["chunks"] for i in items)
    total_sec = sum(i["sectioned"] for i in items)
    total_bytes = sum(i["bytes"] for i in items)

    print("=" * 68)
    print("  切分预演（只读，未写库）   切分器 = %s" % name)
    print("  输入源 = %s" % src)
    print("=" * 68)
    print("  纳入预演的论文   : %d 篇" % len(items))
    print("  跳过（无全文/文件缺失）: %d 篇" % missing)
    print("  全文总字节       : %.1f MB" % (total_bytes / 1e6))
    print("  预计切出块数     : %d  （现状每篇 1 块，合计 %d 块）"
          % (total_chunks, len(items) or 1))
    print("  section 非空     : %d / %d = %.0f%%"
          % (total_sec, total_chunks, 100.0 * total_sec / total_chunks if total_chunks else 0))
    print("  平均块长         : %.0f 字符   最长 %.0f 字符"
          % (total_bytes / total_chunks if total_chunks else 0,
             max((i["max_chars"] for i in items), default=0)))
    print("  耗时             : %.1f 秒" % elapsed)

    if not items:
        return

    blocks = sorted(i["chunks"] for i in items)
    print("\n  每篇块数分布     : 最小 %d / p25 %d / 中位 %d / p75 %d / 最大 %d"
          % (blocks[0], blocks[len(blocks) // 4], blocks[len(blocks) // 2],
             blocks[len(blocks) * 3 // 4], blocks[-1]))

    by_source = {}
    for i in items:
        by_source.setdefault(i["source"] or "?", []).append(i["chunks"])
    print("  按来源          :")
    for src, cs in sorted(by_source.items()):
        print("      %-10s %4d 篇  平均 %6.1f 块/篇" % (src, len(cs), sum(cs) / len(cs)))

    print("\n  块数最多的 5 篇：")
    for i in sorted(items, key=lambda x: -x["chunks"])[:5]:
        print("      %6d 块  %7.0fKB  %s" % (i["chunks"], i["bytes"] / 1024, i["title"]))
    print("  块数最少的 5 篇：")
    for i in sorted(items, key=lambda x: x["chunks"])[:5]:
        print("      %6d 块  %7.0fKB  %s" % (i["chunks"], i["bytes"] / 1024, i["title"]))

    # 库体积外推：chunks 表现在 1.6MB / 837 块 ≈ 1.9KB 每块
    est_db = total_bytes / 1e6
    print("\n  库体积外推      : chunks 正文约 %.0f MB"
          % est_db)
    print("                     （chunks_fts 还要另存一份同量文本，实际约 ×2）")
    print("  块数外推        : 现有 %d 块 → 约 %d 块（%dx）"
          % (len(items), total_chunks,
             total_chunks // max(1, len(items))))


def main():
    ap = argparse.ArgumentParser(description="全文切分预演（只读）")
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--from-chunks", action="store_true",
                    help="量的是「把现有知识卡重切一遍」，而不是磁盘上的全文")
    ap.add_argument("--limit", type=int, default=None, help="只跑前 N 篇")
    ap.add_argument("--chunker", choices=["section", "text"], default="section",
                    help="用哪个切分器；两者都跑一遍能看出差别有多大")
    ap.add_argument("--show-chunks", type=int, default=0,
                    help="打印前 N 篇切出来的块（最多 5），用来人眼看块的大小")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    db_path = Path(args.db) if args.db else resource_root() / "memory_store" / "papers.db"
    if not db_path.is_file():
        print("找不到论文库: %s" % db_path, file=sys.stderr)
        return 2

    t0 = time.time()
    src_fn = collect_from_chunks if args.from_chunks else collect
    items, missing = src_fn(db_path, args.limit, args.chunker == "section")
    elapsed = time.time() - t0

    if args.show_chunks:
        from indexer.chunker import chunk_by_section
        conn = _ro_conn(db_path)
        shown = 0
        for row in conn.execute("SELECT id, meta_json FROM papers ORDER BY id"):
            try:
                meta = json.loads(row["meta_json"] or "{}")
            except (TypeError, ValueError):
                continue
            local = meta.get("local_txt")
            if not local or not Path(local).is_file():
                continue
            text = Path(local).read_text(encoding="utf-8", errors="ignore")
            pieces = chunk_by_section(text)
            print("\n--- %s  （%d 块）---" % (row["id"], len(pieces)))
            for seq, sec, body in pieces[:3]:
                print("  [seq=%s section=%r len=%d]" % (seq, sec, len(body)))
                print("    " + body[:180].replace("\n", "\n    "))
            shown += 1
            if shown >= min(args.show_chunks, 5):
                break
        conn.close()

    if args.json:
        print(json.dumps({"items": items, "missing": missing,
                          "elapsed": round(elapsed, 2)}, ensure_ascii=False))
    else:
        report(items, missing, elapsed, args.chunker == "section", args.from_chunks)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
