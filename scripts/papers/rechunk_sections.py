#!/usr/bin/env python3
"""scripts/papers/rechunk_sections.py —— 把现有「知识卡」按小节重切，让 section 有值。

解决什么
--------
`db/dpr_source.py:506,578` 用的是 `chunk_text`，而另外两条生产链路
（`indexer/pipeline.py:173` 用户导入 PDF、`db/indexer/incremental.py:174`
增量索引）早就换成 `chunk_by_section` 了 —— DPR 这条是**唯一的例外**。

后果实测（2026-10-02，真实库 837 篇）：
    chunk_text       →   837 块，section 非空   0 块（**0%**）
    chunk_by_section → 3,514 块，section 非空 3,511 块（**100%**）
                        小节名只有 4 种：前言 / 方法 / 结果 / 结论

而 `?section=` 过滤本身**没坏**（临时库实测 `app/backend.library` 的
`_fulltext_from_chunks`：section='方法' 精确返回该节、不存在的小节返回空
并置 `section_missing=True`、不传则返回整篇）——
所以「section 过滤失效」只有这一个原因，后面**没有第二个 bug 在等着**。

安全设计（这个工具要动用户的真实论文库，所以默认什么都不做）
------------------------------------------------------------
1. **默认 dry-run**。必须显式 `--apply` 才写。
2. **`--apply` 必须配 `--backup`**。没给备份路径直接拒绝执行 ——
   重切的是索引派生物、可重建，但用户不该在没退路的情况下被我改库。
3. 写之前**再确认一次**：列出将要改的篇数与块数变化。
4. 写完**立刻自检**：section 覆盖率、chunks 与 chunks_fts 数量是否一致。
5. 备份是整库文件拷贝，不是增量 —— 出了事能整体回去。

用法
----
    # 看看会怎样（不写任何东西）
    python3 scripts/papers/rechunk_sections.py

    # 在副本上真跑一遍，验证整条路径
    python3 scripts/papers/rechunk_sections.py --db /tmp/copy.db --apply --backup /tmp/copy.bak.db

    # 真库
    python3 scripts/papers/rechunk_sections.py --apply --backup ~/Desktop/papers.bak.db
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import fts_orphan_count  # noqa: E402
from db.fts_shape import (fts_delete_paper, fts_index_count,  # noqa: E402
                           fts_insert_chunk)
from indexer.chunker import chunk_by_section  # noqa: E402


def open_rw(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def survey(conn, limit=None):
    """先算一遍：会变成什么样。"""
    sql = "SELECT c.paper_id, c.id, c.text FROM chunks c ORDER BY c.paper_id, c.seq"
    rows = conn.execute(sql).fetchall()
    per_paper = {}
    for r in rows:
        per_paper.setdefault(r["paper_id"], []).append(r["text"] or "")
    if limit:
        per_paper = dict(list(per_paper.items())[:limit])

    plan = []
    for pid, texts in per_paper.items():
        # 已经是多块的就**不碰**：那是用户导入的 PDF 或 arXiv 全文，
        # 它们的 section 是有意义的，重切只会把它改坏。
        if len(texts) > 1:
            continue
        pieces = chunk_by_section(texts[0])
        plan.append((pid, texts[0], pieces))
    return plan


def print_report(plan, old_blocks):
    new_blocks = sum(len(p) for _pid, _t, p in plan)
    sec = sum(1 for _p, _t, pieces in plan for x in pieces if x[1])
    print("=" * 68)
    print("  知识卡按小节重切   %s" % ("（DRY RUN，未写任何东西）" if old_blocks is not None else ""))
    print("=" * 68)
    print("  会重切的论文     : %d 篇（1 块 → 多块）" % len(plan))
    print("  跳过多块论文     : 不在本工具范围内（那是 PDF/全文索引，section 有意义）")
    print("  块数             : %d → %d" % (len(plan), new_blocks))
    print("  section 非空     : %d / %d = %.0f%%"
          % (sec, new_blocks, 100.0 * sec / new_blocks if new_blocks else 0))
    names = {}
    for _p, _t, pieces in plan:
        for x in pieces:
            if x[1]:
                names[x[1]] = names.get(x[1], 0) + 1
    if names:
        print("  认出的小节名     : %s"
              % ", ".join("%s(%d)" % (k, v) for k, v in
                          sorted(names.items(), key=lambda kv: -kv[1])[:8]))


def apply_plan(conn, plan):
    done = 0
    for pid, _text, pieces in plan:
        # ⚠⚠ 2026-10-20：**先删索引、再删内容**。
        # external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
        # 先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
        # ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
        fts_delete_paper(conn, pid)
        conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
        for seq, section, ctext in pieces:
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,?,?,?,?)", (pid, seq, ctext, section, len(ctext) // 4))
            # ⚖⚠ 2026-10-20：写入走 `db.fts_shape.fts_insert_chunk` ——
            #   按 `chunks_fts` 的**形状**选语句，并显式给 rowid = chunk_id。
            fts_insert_chunk(conn, cur.lastrowid, ctext, pid)
        done += 1
        if done % 200 == 0:
            conn.commit()
            print("  …已重切 %d 篇" % done, flush=True)
    conn.commit()
    return done


def verify(conn):
    """写完立刻自检 —— 「跑完了」不等于「结果对」。"""
    total, sec = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN section IS NOT NULL AND section<>'' THEN 1 "
        "ELSE 0 END) FROM chunks").fetchone()
    # ⚠⚠ 2026-10-20：这个数是**索引里有几条**，不是「内容表有几行」。
    #   external content 形状下这两件事**不是一回事**
    #   （实测：删掉一行内容 ⇒ COUNT(*) 3→2，而索引条目还在）
    #   ⇒ 拿 COUNT 当「索引行数」会让下面那句 `fts == total` **恒成立**
    #   ⇒ 自检的「不一致」提示永远不响（判据变摆设）。
    fts = fts_index_count(conn)
    # ⚠ 2026-10-02 换掉原来的 LEFT JOIN。`chunks_fts` 是 FTS5 虚表、
    #   `chunk_id` 是 UNINDEXED 列，那个 JOIN 对 chunks 每一行都全扫一遍
    #   FTS 索引 ⇒ O(n²)。全文回填后本库有 51124 块，同一条写法实测
    #   280 秒未完成（`scripts/papers/rechunk_fulltext.py` 就是这么超时的）。
    #   NOT IN / NOT EXISTS 两种替代写法在同一个库上同样挂死，已实测。
    orphan = fts_orphan_count(conn)
    print("\n  自检")
    print("    chunks 块数        : %d" % total)
    print("    chunks_fts 行数   : %d" % fts)
    print("    section 覆盖率     : %.0f%%" % (100.0 * sec / total if total else 0))
    print("    没有 FTS 行的块    : %d %s"
          % (orphan, "✓" if orphan == 0 else "✗ 不一致！"))
    ok = (orphan == 0 and fts == total)
    print("    结论              : %s" % ("一致 ✓" if ok else "**不一致，需要查**"))
    return ok


def main():
    ap = argparse.ArgumentParser(description="把现有知识卡按小节重切（默认 dry-run）")
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--apply", action="store_true",
                    help="真的写入。**不加这个就是 dry-run**")
    ap.add_argument("--backup", default=None, help="写入前的整库备份路径")
    ap.add_argument("--limit", type=int, default=None, help="只处理前 N 篇")
    args = ap.parse_args()

    from core.paths import resource_root
    db_path = Path(args.db) if args.db else resource_root() / "memory_store" / "papers.db"
    if not db_path.is_file():
        print("找不到论文库: %s" % db_path, file=sys.stderr)
        return 2

    conn = open_rw(db_path)
    try:
        plan = survey(conn, args.limit)
        if not plan:
            print("没有需要重切的论文（可能已经全是多块，或库里没有数据）")
            return 0
        print_report(plan, 0)

        if not args.apply:
            print("\n  这是 dry-run。加 --apply 才会真的写入。")
            print("  写入必须同时给 --backup <路径>：")
            print("    python3 scripts/papers/rechunk_sections.py --apply --backup <备份.db>")
            return 0

        if not args.backup:
            print("\n  ✗ 拒绝执行：--apply 必须配 --backup <路径>。", file=sys.stderr)
            print("    重切的是索引派生物、可重建，但不该在没退路的情况下改用户的库。",
                  file=sys.stderr)
            return 3

        bak = Path(args.backup).expanduser()
        if bak.exists():
            print("✗ 备份路径已存在，拒绝覆盖: %s" % bak, file=sys.stderr)
            return 3
        bak.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        # ⚠⚠ 2026-10-23（D62）：原来这里是 `conn.close()` + `shutil.copy2`
        #   ⇒ 「先关连接」只有在**没人还开着这个库**时才能保住 WAL 内容
        #   ⇒ ⇒ 后端跑着的时候，那份「备份」**不含**未 checkpoint 的提交
        #   ⇒ ⇒ 换成 `db.backup.safe_backup`：**在线备份 API** 取一致快照
        #   （**不必**关连接、也不怕别人开着）⇒ 备份不可用 ⇒ **不许**改库
        from db.backup import safe_backup
        if safe_backup(db_path, bak) is None:
            return 3
        conn = open_rw(db_path)
        print("\n  已备份到 %s" % bak)

        done = apply_plan(conn, plan)
        print("  重切完成：%d 篇，%.1f 秒" % (done, time.time() - t0))
        if not verify(conn):
            return 1
        print("\n  备份留在 %s —— 确认没问题之后再删。" % bak)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
