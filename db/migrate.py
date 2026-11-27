"""从 DPR JSONL 迁移论文元数据到 SQLite（幂等 upsert）。

用法：
    python3 db/migrate.py --input data/dpr_papers.jsonl
    # --db 省略时落到 core.paths.data_path('papers.db')
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import connect  # noqa: E402


def migrate(dpr_jsonl: str, db_path: str) -> int:
    conn = connect(db_path)
    count = 0
    n_blank = 0      # 空行
    n_bad_json = 0   # 坏 JSON
    n_no_id = 0      # 没有可用 id
    with open(dpr_jsonl, encoding="utf-8") as f:
        for ln in f:
            if not ln.strip():
                n_blank += 1
                continue
            try:
                p = json.loads(ln)
            except json.JSONDecodeError:
                # ⚠ 2026-10-01：原来这里只有一句 `continue`。坏行被静默吞掉，
                # 而 migrate() 的返回值只数成功的那几条 —— 实测 4 行输入
                # （1 行坏 JSON + 1 行无 id）返回 2，不提另外两行去哪儿了。
                # 迁移脚本悄悄少迁一半，比报错难查得多。
                n_bad_json += 1
                continue
            pid = p.get("arxiv_id") or p.get("doi") or p.get("id")
            if not pid:
                n_no_id += 1
                continue
            conn.execute(
                """INSERT INTO papers
                   (id, title, abstract, year, venue, url, pdf_path, citation_count, source, meta_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     -- ⚠ 2026-10-01 修：原来是 `title=excluded.title`，
                     -- 而 excluded.title 来自 `p.get("title", "")`。
                     -- 同一个 id 的第二行若缺 title，就会把**已有的真标题
                     -- 覆盖成空串** —— 这是数据破坏，不是显示问题。
                     -- 讽刺的是紧挨着的 citation_count 用了 MAX(...) 保护，
                     -- 说明作者知道要防这个，只是漏了 title/abstract。
                     title=COALESCE(NULLIF(excluded.title, ''), papers.title),
                     abstract=COALESCE(NULLIF(excluded.abstract, ''), papers.abstract),
                     citation_count=MAX(papers.citation_count, excluded.citation_count)""",
                # ⚠ 2026-10-01 修：原来是 `p.get("title", "")`。
                # `papers.title` 是 **NOT NULL**（paper_schema.py:24），而
                # `dict.get(k, "")` 只在**键不存在**时给默认值 ——
                # 键存在但值是 JSON null 时返回的是 None，
                # 于是 `sqlite3.IntegrityError: NOT NULL constraint failed`
                # 直接冲出 migrate()，**整次迁移崩掉**，而且 migrate()
                # 外面没有 try/except，一行坏数据会毁掉整个导入。
                # 一行 `{"arxiv_id": "x", "title": null}` 就能做到。
                # 用 `or ""` 同时吃掉 None 和空串。
                (str(pid), str(p.get("title") or ""), str(p.get("abstract") or ""),
                 p.get("year"), p.get("venue"), p.get("url"),
                 p.get("pdf_path"), int(p.get("citation_count") or 0),
                 "dpr",
                 json.dumps({k: p[k] for k in ("categories", "published")
                             if k in p}, ensure_ascii=False)))
            for i, name in enumerate(p.get("authors") or []):
                if not name:
                    continue
                conn.execute("INSERT OR IGNORE INTO authors(name) VALUES (?)", (name,))
                row = conn.execute("SELECT id FROM authors WHERE name=?", (name,)).fetchone()
                if row:
                    conn.execute("INSERT OR IGNORE INTO paper_authors VALUES (?,?,?)",
                                 (str(pid), row[0], i))
            count += 1
            if count % 200 == 0:
                conn.commit()
                print(f"  {count} 篇...")
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    print(f"迁移完成: 本次处理 {count} 篇 · 库中总计 {total} 篇 → {db_path}")
    # 跳过的行必须说出来。静默少迁比报错难查。
    skipped = []
    if n_bad_json:
        skipped.append("坏 JSON %d 行" % n_bad_json)
    if n_no_id:
        skipped.append("无可用 id %d 行" % n_no_id)
    if n_blank:
        skipped.append("空行 %d 行" % n_blank)
    if skipped:
        print("  ⚠️ 跳过：" + " · ".join(skipped))
    else:
        print("  （无跳过的行）")
    return count


def main():
    ap = argparse.ArgumentParser(description="DPR JSONL → SQLite 迁移")
    ap.add_argument("--input", required=True, help="DPR JSONL 路径")
    ap.add_argument("--db", default=None,
                    help="目标 SQLite 路径（默认 core.paths.data_path('papers.db')）")
    args = ap.parse_args()
    from core.paths import data_path  # noqa: E402
    migrate(args.input, args.db or str(data_path("papers.db")))


if __name__ == "__main__":
    main()
