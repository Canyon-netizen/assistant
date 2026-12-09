#!/usr/bin/env python3
"""scripts/papers/rebuild_sections.py —— 从磁盘全文**重建**每篇的小节切分（默认 dry-run）。

为什么需要它（2026-10-05）
-------------------------
`rechunk_sections.py` 只重切**摘要卡**（2026-10-02 那批 837 块的形态），
`rechunk_fulltext.py` 只**追加**、且只动「当前恰好 1 块」的论文
⇒ 现在这个库（834 篇 / 51955 块）**两个都覆盖不到**。
所以「重建索引」这件事此前**没有一条命令可以执行**。

真库量出来的脏数据（本脚本要清掉的东西）：

    硬垃圾 628 种 / 2810 块
        纯数字百分比  382 种 /  721 块
        纯时间量      142 种 / 1001 块   ← 2026-10-05 补了守卫才拦得住
        超长正文      182 种 / 1445 块   （最长 4326 字的 `System Prompt: …`）
    作者行 81 种 / 92 块
    波及 151/834 篇（18.1%）

⚠ **重建会重跑 `indexer/chunker.py:104` 那道闸**（`is_plausible_section_name`），
  闸是 2026-10-02 之后才有的 ⇒ 这批脏数据是闸之前的遗留，**只有重建能清**。
  量测：`probe_guard_vs_garbage.py` 改完守卫后漏网 0 种 / 0 块。

它做什么 / 不做什么
------------------
做   : 读 `memory_store/papers/<pid>.txt` → `chunk_by_section` → 替换该篇 `seq>=1` 的块
不做 : **不动 `seq=0` 的摘要卡**（它是中文，arXiv 全文是英文 ——
       `rechunk_fulltext.py` 的 docstring 记过一次事故：替换掉它会让
       中文检索整体归零，英文查询照样能回，只测英文根本发现不了）
不做 : 不动 `papers` 表、不删论文、不做版本去重

安全设计（沿用 `rechunk_sections.py` / `rechunk_fulltext.py` 的范式）
------------------------------------------------------------------
1. **默认 dry-run**，必须显式 `--apply` 才写
2. **`--apply` 必须配 `--backup`**，没给直接拒绝
3. 备份路径**已存在就拒绝覆盖**
4. 写之前把「会变什么」打出来（块数、小节名种数、脏名数）
5. 写完**立刻自检**：chunks / chunks_fts 数量一致、FTS 无孤儿、
   摘要卡一篇没丢
6. 备份是**整库文件拷贝**，出了事能整体回去

用法
----
    # 看看会怎样（不写任何东西）
    python3 scripts/papers/rebuild_sections.py

    # 先在副本上真跑一遍，验证整条路径
    python3 scripts/papers/rebuild_sections.py --db .cache/probe/copy.db \\
        --apply --backup .cache/probe/copy.bak.db

    # 真库
    python3 scripts/papers/rebuild_sections.py --apply --backup .cache/probe/papers.bak.db
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.sections import is_plausible_section_name   # noqa: E402
from indexer.chunker import chunk_by_section          # noqa: E402
from db.fts_shape import (fts_delete_paper, fts_index_count,  # noqa: E402
                           fts_insert_chunk)


def _行数(db_path: Path) -> tuple:
    """`(papers, chunks)` 的行数 —— **数据层**的「变没变」。

    ⚖⚠ 为什么不用 md5（2026-10-23 · D62）：
      WAL 模式下数据改动**先落在 `-wal` 里** ⇒ 主库文件的字节**可能没变**
      ⇒ ⇒ 「md5 变了」那种输出会在真改了数据时显示「没变」⇒ ⇒ 那是**撒谎**。
      ⇒ ⇒ 行数是**数据层**的量 ⇒ 不吃 WAL 那套 ⇒ 说真话。
    """
    c = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    try:
        return tuple(int(c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0])
                     for t in ("papers", "chunks"))
    finally:
        c.close()


def md5(p: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def txt_path(papers_dir: Path, pid: str) -> Optional[Path]:
    """`paper_id` → 磁盘上的 `.txt`。

    ⚠ 两种命名（实测 834/834 都命中）：
        arXiv   `2305.16291v1`                    → `2305.16291v1.txt`
        bioRxiv `10.1101/2025.11.14.688412v3`     → `10.1101_2025.11.14.688412v3.05be35d9.txt`
                 （`/` 换成 `_`，后缀是 `sha1(pid)[:8]` —— 两篇都对上，不是猜的）
    """
    direct = papers_dir / ("%s.txt" % pid)
    if direct.exists():
        return direct
    safe = pid.replace("/", "_")
    digest = hashlib.sha1(pid.encode(), usedforsecurity=False).hexdigest()[:8]
    cand = papers_dir / ("%s.%s.txt" % (safe, digest))
    return cand if cand.exists() else None


def snapshot_stats(conn: sqlite3.Connection) -> dict:
    q = lambda s, *a: conn.execute(s, a).fetchone()[0]      # noqa: E731
    secs = [r[0] for r in conn.execute(
        "SELECT DISTINCT section FROM chunks "
        "WHERE section IS NOT NULL AND TRIM(section)<>''")]
    bad = [s for s in secs if not is_plausible_section_name(s)]
    def blocks(names):
        if not names:
            return 0
        out = 0
        for i in range(0, len(names), 400):
            part = names[i:i + 400]
            out += conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE section IN (%s)"
                % ",".join("?" * len(part)), part).fetchone()[0]
        return out
    return {
        "chunks": q("SELECT COUNT(*) FROM chunks"),
        # ⚠⚠ 2026-10-20：「FTS 有几条」问的是**索引自己的账本**
        #   （`chunks_fts_docsize`），不是内容表的行数 ——
        #   external content 形状下两者不是一回事（实测 3→2 而索引条目还在）。
        "fts": fts_index_count(conn),
        "embed": q("SELECT COUNT(*) FROM embeddings"),
        "papers": q("SELECT COUNT(*) FROM papers"),
        "summary_cards": q("SELECT COUNT(*) FROM chunks WHERE seq=0"),
        "sec_kinds": len(secs),
        "junk_kinds": len(bad),
        "junk_blocks": blocks(bad),
    }


def _ro(db_path: Path) -> sqlite3.Connection:
    """只读连接 + **等锁**。

    ⚠⚠ 2026-10-11 补 `busy_timeout`。
    `mode=ro` 只保证「本连接不写」，**不保证「不被写事务阻塞」**。
    本脚本的 `plan()` 是「重切前先看会变成什么」——恰恰是长任务
    （ACL 全量补全等）跑着时最该能用的工具，而它原来会**立刻**抛
    `database is locked`。

    30 秒对应写方的提交节奏（`backfill_proceedings.COMMIT_EVERY = 20`）。
    """
    conn = sqlite3.connect("file:%s?mode=ro" % db_path.resolve().as_uri()
                           .replace("file://", ""), uri=True)
    conn.execute("PRAGMA busy_timeout=30000")   # 毫秒
    return conn


def plan(db_path: Path, papers_dir: Path, limit: Optional[int] = None):
    """只读地算出「每篇重切之后会是什么」，不写库。"""
    conn = _ro(db_path)
    conn.execute("PRAGMA query_only=ON")
    rows = conn.execute(
        "SELECT id FROM papers ORDER BY id").fetchall()
    out = []
    missing = []
    for (pid,) in rows:
        p = txt_path(papers_dir, pid)
        if p is None:
            missing.append(pid)
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        chunks: List[Tuple[int, str, str]] = chunk_by_section(text)
        out.append((pid, p, text, chunks))
        if limit and len(out) >= limit:
            break
    conn.close()
    return out, missing


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--papers-dir", default=None,
                    help="全文目录（默认 <db 同级>/../papers）")
    ap.add_argument("--apply", action="store_true", help="真的写入（默认只预演）")
    ap.add_argument("--backup", default=None, help="写入前的整库备份路径")
    ap.add_argument("--limit", type=int, default=None, help="只处理前 N 篇")
    args = ap.parse_args()

    from core.paths import resource_root
    db_path = Path(args.db) if args.db else resource_root() / "memory_store" / "papers.db"
    papers_dir = (Path(args.papers_dir) if args.papers_dir
                  else db_path.resolve().parent / "papers")
    if not db_path.exists():
        print("✗ 找不到库：%s" % db_path, file=sys.stderr)
        return 3
    if not papers_dir.is_dir():
        print("✗ 找不到全文目录：%s" % papers_dir, file=sys.stderr)
        return 3

    t0 = time.time()
    # ⚠⚠ 2026-10-23（D62）：**原来这里记的是主库文件的 md5** ——
    #   ⇒ ⇒ WAL 模式下数据改动**先落在 `-wal` 里** ⇒ ⇒ 主库字节**可能没变**
    #   ⇒ ⇒ 「md5 变了」这种输出**会在真改了数据时显示「没变」** ⇒ ⇒ 那是**撒谎**
    #   ⇒ ⇒ 改成**行数**（数据层 ⇒ 不吃 WAL 那套 ⇒ 说真话）
    before_rows = _行数(db_path)
    print("库 %s（%d 字节）\n  papers/chunks 行数 %d/%d"
          % (db_path, db_path.stat().st_size, before_rows[0], before_rows[1]))

    ro = _ro(db_path)
    ro.execute("PRAGMA query_only=ON")
    s0 = snapshot_stats(ro)
    # 重建**前**摘要卡在 FTS 里的行数 —— 用来逐篇核对「没被误删」。
    ro_card_fts = ro.execute(
        "SELECT COUNT(*) FROM chunks c JOIN chunks_fts f "
        "ON f.chunk_id = c.id WHERE c.seq = 0").fetchone()[0]
    print("  重建前：块 %d · FTS %d · 嵌入 %d · 摘要卡(seq=0) %d"
          % (s0["chunks"], s0["fts"], s0["embed"], s0["summary_cards"]))
    print("  其中摘要卡在 FTS 里 %d 行（逐篇核对用）" % ro_card_fts)
    print("  小节名 %d 种，其中**闸判脏** %d 种 / %d 块"
          % (s0["sec_kinds"], s0["junk_kinds"], s0["junk_blocks"]))
    ro.close()

    plan_rows, missing = plan(db_path, papers_dir, args.limit)
    if missing:
        print("  ⚠ %d 篇在磁盘上找不到 .txt，本轮不动它们：%s"
              % (len(missing), missing[:5]))
    old_body = s0["chunks"] - s0["summary_cards"]
    new_body = sum(len(c) for _, _, _, c in plan_rows)
    new_kinds: set = set()
    new_junk: set = set()
    for _, _, _, chunks in plan_rows:
        for _seq, sec, _txt in chunks:
            if not sec:
                continue
            new_kinds.add(sec)
            if not is_plausible_section_name(sec):
                new_junk.add(sec)
    print("\n  本轮处理 %d 篇：正文块 %d → %d（摘要卡 %d 一律不动）"
          % (len(plan_rows), old_body, new_body, s0["summary_cards"]))
    print("  小节名种数 %d → %d · 闸判脏 %d 种 → %d 种"
          % (s0["sec_kinds"], len(new_kinds), s0["junk_kinds"], len(new_junk)))
    if new_junk:
        print("  ⚠ 重切后仍判脏 %d 种（闸拦不住的），样例：%s"
              % (len(new_junk), sorted(new_junk)[:3]))

    if not args.apply:
        print("\n  这是 dry-run（全程只读，md5 不会变）。加 --apply 才真的写入：")
        print("    python3 scripts/papers/rebuild_sections.py --apply "
              "--backup <备份.db>")
        print("    建议先在副本上真跑一遍。耗时 %.0f s" % (time.time() - t0))
        return 0

    if not args.backup:
        print("✗ 拒绝执行：--apply 必须配 --backup <路径>。", file=sys.stderr)
        return 3
    bk = Path(args.backup)
    if bk.exists():
        print("✗ 拒绝执行：备份路径已存在，不覆盖 —— %s" % bk, file=sys.stderr)
        return 3
    bk.parent.mkdir(parents=True, exist_ok=True)
    # ⚠⚠ 2026-10-23（D62）：**不许**裸拷主文件 —— WAL 库上那份「备份」
    #   **可能是空壳** ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
    #   ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网）
    from db.backup import safe_backup
    if safe_backup(db_path, bk) is None:
        return 3
    print("\n  已备份 → %s" % bk)
    # ⚠⚠⚠ **原来那条 `md5(备份) != md5(源)` 的守卫被撤掉了** ——
    #   它比的是**主库文件** ⇒ ⇒ WAL 库上「备份少了 WAL 里的提交」它**照样通过**
    #   ⇒ ⇒ **虚假的安全感比没有守卫更坏**
    #   ⇒ ⇒ 换成 `safe_backup` 里的**真**自证：
    #      **与源库比行数**（少一行就判不可信）+ `integrity_check`

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    n_done = 0
    n_cards_restored = 0
    for pid, path, text, chunks in plan_rows:
        # ⚠⚠ 摘要卡要**连它的 FTS 行一起救回来**。
        #   下面那句 `DELETE FROM chunks_fts WHERE paper_id = ?` 删的是该篇
        #   **全部** FTS 行（必须这样，FTS5 虚表没有外键级联），
        #   而 `seq=0` 的摘要卡是**保留**的 —— 于是它会变成「chunks 里有、
        #   FTS 里没有」的孤儿。
        #   后果是**中文检索整体归零而英文照样能回**：
        #   摘要卡是中文（实测 100% 含非 ASCII），arXiv 全文是英文，
        #   `cjk_segment()` 让中文查询去匹配汉字，全文里根本没有那些汉字。
        #   `rechunk_fulltext.py` 的 docstring 记过这一次事故。
        #   ⚠ 我第一版就是漏了这条，写完自检报
        #     `chunks 46881 vs FTS 46095`（差 786 = 论文数）才抓到。
        card = conn.execute(
            "SELECT id, text FROM chunks WHERE paper_id=? AND seq=0",
            (pid,)).fetchone()
        # ⚠ 顺序要紧：embeddings 先删（它引用 chunks.id 且 ON DELETE CASCADE），
        #   再删 chunks，最后删 FTS —— FTS5 虚表**没有**外键级联。
        # ⚠⚠ 2026-10-20：**FTS 的删除必须先于 chunks 的删除**。
        # external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
        # 先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
        # ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
        conn.execute(
            "DELETE FROM embeddings WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE paper_id = ? AND seq >= 1)", (pid,))
        fts_delete_paper(conn, pid)
        conn.execute("DELETE FROM chunks WHERE paper_id = ? AND seq >= 1", (pid,))
        for i, (_seq, section, ctext) in enumerate(chunks, start=1):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?, ?, ?, ?, ?)",
                (pid, i, ctext, section, len(ctext) // 4))
            # ⚠ 必须写 cjk_segment(ctext) —— 裸文本会让中文按字分不了段，
            #   于是搜「扩散模型」命中 0 条而 index_status 还报 ok。
            # ⚖⚠ 2026-10-20：分段挪进 `fts_insert_chunk`（口径只有一处），
            #   它还按 `chunks_fts` 的**形状**选语句，并显式给 rowid = chunk_id。
            fts_insert_chunk(conn, cur.lastrowid, ctext, pid)
        if card is not None:
            fts_insert_chunk(conn, card[0], card[1], pid)
            n_cards_restored += 1
        n_done += 1
        if n_done % 100 == 0:
            conn.commit()
            print("    …%d/%d 篇" % (n_done, len(plan_rows)), flush=True)
    conn.commit()

    s1 = snapshot_stats(conn)
    # ⚠ 摘要卡在 FTS 里必须**逐篇**对得上。
    #   只比「chunks 总数 == FTS 总数」不够 —— 一篇多的另一篇少的
    #   总数照样相等，而中文检索已经废了。
    card_fts = conn.execute(
        "SELECT COUNT(*) FROM chunks c JOIN chunks_fts f "
        "ON f.chunk_id = c.id WHERE c.seq = 0").fetchone()[0]
    card_fts_before = ro_card_fts
    conn.close()
    print("\n  重建后：块 %d · FTS %d · 嵌入 %d · 摘要卡(seq=0) %d"
          % (s1["chunks"], s1["fts"], s1["embed"], s1["summary_cards"]))
    print("  小节名 %d 种，其中**闸判脏** %d 种 / %d 块"
          % (s1["sec_kinds"], s1["junk_kinds"], s1["junk_blocks"]))

    print("\n  自检：")
    ok = True
    for label, cond, detail in (
        ("chunks 与 FTS 数量一致", s1["chunks"] == s1["fts"],
         "%d vs %d" % (s1["chunks"], s1["fts"])),
        ("摘要卡一篇没丢", s1["summary_cards"] == s0["summary_cards"],
         "%d → %d" % (s0["summary_cards"], s1["summary_cards"])),
        ("**摘要卡在 FTS 里逐篇对得上**",
         card_fts == s1["summary_cards"] == card_fts_before,
         "重建前 %d / 重建后 %d / 库里共 %d"
         % (card_fts_before, card_fts, s1["summary_cards"])),
        ("论文数没变", s1["papers"] == s0["papers"],
         "%d → %d" % (s0["papers"], s1["papers"])),
    ):
        print("    [%s] %s（%s）" % ("✓" if cond else "✗", label, detail))
        ok = ok and cond
    if n_cards_restored != s1["summary_cards"]:
        print("    [✗] 本轮救回的摘要卡 %d 篇，库里共 %d 篇"
              % (n_cards_restored, s1["summary_cards"]))
        ok = False
    after_rows = _行数(db_path)
    print("    papers/chunks 行数 %d/%d → %d/%d"
          % (before_rows[0], before_rows[1], after_rows[0], after_rows[1]))
    # ⚠⚠ 回滚命令**不许**再写 `cp 备份 库` —— 那条**退不回去**
    #   （旧 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
    print("\n  耗时 %.0f s · 出问题就整体回退：python3 -m db.backup --restore %s %s"
          % (time.time() - t0, bk, db_path))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
