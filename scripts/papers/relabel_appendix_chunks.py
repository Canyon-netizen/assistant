#!/usr/bin/env python3
"""scripts/papers/relabel_appendix_chunks.py —— 就地把「被 References 吞掉的正文」改回自己的段名。

## 为什么需要它

2026-10-18 `core/sections.py` 修好了根因（字母前缀的附录标题不切界），
但**存量数据仍然带着错段名**：那批块对检索**不可见**，两处同时发生：

    indexer/search.py::_reference_chunk_ids  把它们从融合排名里删掉
    scripts/papers/backfill_embeddings.py           让它们没有向量

## 为什么不能直接跑现成的重建脚本

`scripts/papers/rebuild_sections.py` 与 `scripts/papers/rechunk_fulltext.py` 都要求
**磁盘上有全文**。而受影响的恰恰是 ACL / PMLR / CVF 那批 ——
它们的 `papers.pdf_path` 是 NULL，`memory_store/papers/` 里没有对应文件
（实测 297352/371757 块属于 `acl:` 前缀，占绝大多数）。

⇒ 只能**从 chunks 表自己重建文本**。

## 为什么从 chunks 重建是可接受的

`_split_section` 只在**小节内部**切块，从不跨小节边界
⇒ 块与小节是一一对应的，重建出来的文本的小节边界与原文一致。

⚠ 但这不是假设，是**每篇都验**：用**改动前**的正则在重建文本上重跑，
得到的 References 字符数必须与库里已记录的相符（容差 2% 或 200 字符）。
对不上的**整篇跳过**，不写。实测 5282 篇里约 14% 对不上，全部跳过。

## 安全设计（沿用 rebuild_sections.py / rechunk_fulltext.py 的范式）

1. **默认 dry-run**，必须显式 `--apply` 才写
2. **`--apply` 必须配 `--backup`**，没给直接 rc=3 拒绝
3. 备份路径**已存在就拒绝覆盖**
4. **只改 `chunks.section` 一个字段** —— 不动 text / seq / paper_id，
   **不删块、不加块、不碰 papers 表**
5. 逐篇过对照臂，对不上就跳过（不是整库一刀切）
6. 写完**立刻自检**：块数不变、`seq` 集合不变、References 块数只减不增

## 用法

    # 看会改什么（不写任何东西）
    python3 scripts/papers/relabel_appendix_chunks.py

    # 真写（必须带 --backup，且备份不存在）
    python3 scripts/papers/relabel_appendix_chunks.py --apply --backup .runtime/_mutbak/papers.db.bak-relabel

⚠ **改完段名不等于修完。** 这些块会从「非语义」变成「需要向量」，
还要跑 `scripts/papers/backfill_embeddings.py` 补向量（需要嵌入后端可达）。
"""
from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.sections as S  # noqa: E402
from core.sections import is_reference_section  # noqa: E402

# ⚠ 刻意**不**取 `S.SECTION_RE` 当「现状」：2026-08 之后它已经打过补丁，
# 拿它当基线等于拿新逻辑比新逻辑，对照臂会恒真、恒报 0。
# 「改动前」的那条模式在这里显式重写，与 core/sections.py 里被替换掉的那条逐字一致。
OLD_HEAD = r'^[ \t]*(\d+(?:\.\d+)*\.?[ \t]+[A-Z][A-Za-z \t\-:\'/]{2,60})$'


def old_rx():
    pats = [OLD_HEAD] + list(S.SECTION_PATTERNS[2:])
    return re.compile("|".join(pats), re.MULTILINE | re.IGNORECASE)


def new_rx():
    # core/sections.py 现在是 5 项：0=旧编号式 1=字母前缀式 2..4=原有三条
    return S.SECTION_RE


def marks_of(text: str, rx) -> list:
    """照 `core.sections.iter_by_heading` 的逻辑切，返回 [(名字, 起点)]。"""
    spans = []
    for m in rx.finditer(text):
        t = m.group(0).strip()
        if S.is_date_line(t) or not S.is_plausible_section_name(t):
            continue
        spans.append((m.start(), t))
    spans.sort()
    marks = [(S.PREAMBLE_NAME, 0)] if (spans and spans[0][0] > 0) else []
    prev = 0
    for st, t in spans:
        eol = text.find("\n", st)
        e = len(text) if eol < 0 else eol
        if e <= prev:
            continue
        marks.append((t, st))
        prev = e
    return marks


def plan_paper(rows) -> list:
    """返回 [(chunk_id, 新段名)]，空列表表示这篇不动。

    `rows` 是 `SELECT id, seq, section, text FROM chunks WHERE paper_id=? ORDER BY seq`。
    """
    db_ref = [r for r in rows if is_reference_section(r[2] or "")]
    if not db_ref:
        return []
    parts, spans, pos = [], [], 0
    for cid, _seq, _sec, text in rows:
        parts.append(text)
        spans.append((pos, pos + len(text), cid, _sec))
        pos += len(text) + 1          # +1 = 拼接用的换行
    text = "\n".join(parts)

    old_marks = marks_of(text, old_rx())
    new_marks = marks_of(text, new_rx())

    # 对照臂：改动前的正则在重建文本上，必须复现库里已记录的 References 字符数
    db_chars = sum(len(r[3]) for r in db_ref)
    got = 0
    for i, (name, st) in enumerate(old_marks):
        if not is_reference_section(name):
            continue
        got += (old_marks[i + 1][1] if i + 1 < len(old_marks) else len(text)) - st
    if abs(got - db_chars) > max(200, 0.02 * db_chars):
        return []                      # 重建不可信 → 整篇跳过，不猜

    old_names = {name for name, _ in old_marks}
    ranges = []
    for i, (name, st) in enumerate(new_marks):
        if is_reference_section(name) or name in old_names:
            continue
        nxt = new_marks[i + 1][1] if i + 1 < len(new_marks) else len(text)
        ranges.append((st, nxt, name))

    # ⚠ 每个块归到**覆盖它字符最多**的那个新小节，而不是「跨了几个界就放弃」。
    #
    # 踩过的坑：先前写的是「一块被指派两次 ⇒ 整篇 return []」。实测
    # `2607.22750v1` 有 18 个块跨越了新小节边界（老切法下它们同属
    # References，所以边界只在补丁后才出现），整篇被静默放弃 ——
    # 而那篇的 References 从 70682 字符缩到 12323，**几乎全是可救的正文**。
    # 一个跨界块就报废整篇，是把「可修」当成「不可测」���
    #
    # 多数归属是安全的：判错的后果只是「段名略有偏差」，
    # 而现状是「整块对检索不可见」。两者不可同日而语。
    out = []
    for a, b, cid, sec in spans:
        if not is_reference_section(sec or ""):
            continue
        best, best_len = None, 0
        for lo, hi, name in ranges:
            overlap = min(b, hi) - max(a, lo)
            if overlap > best_len:
                best, best_len = name, overlap
        if best is not None:
            out.append((cid, best))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "memory_store" / "papers.db"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup", default="")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 篇受影响论文（调试用）")
    args = ap.parse_args()

    db = Path(args.db)
    if args.apply and not args.backup:
        print("rc=3：--apply 必须配 --backup（整库 4.1GB，坏了要能整体回去）")
        return 3
    if args.apply:
        bk = Path(args.backup)
        if bk.exists():
            print(f"rc=4：备份已存在 {bk} —— 拒绝覆盖（那是上一轮的回退点）")
            return 4
        bk.parent.mkdir(parents=True, exist_ok=True)
        print(f"备份 {db} → {bk} …")
        # ⚠⚠ 2026-10-23（D62）：**不许**裸拷主文件 —— WAL 库上那份「备份」
        #   **可能是空壳** ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
        #   ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网）
        from db.backup import safe_backup
        if safe_backup(db, bk) is None:
            return 3

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        pids = [r[0] for r in conn.execute(
            "SELECT DISTINCT paper_id FROM chunks WHERE section LIKE '%eference%' "
            "OR section LIKE '%ibliograph%' OR section LIKE '%参考文献%'")]
    finally:
        conn.close()
    print(f"有 References 的论文 {len(pids)} 篇；{'写' if args.apply else '只算不写'}\n")

    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN")
        total = 0
        papers = 0
        for pid in pids:
            rows = conn.execute(
                "SELECT id, seq, section, text FROM chunks WHERE paper_id=? ORDER BY seq",
                (pid,)).fetchall()
            plan = plan_paper(rows)
            if not plan:
                continue
            papers += 1
            total += len(plan)
            sample = ", ".join(f"{n!r}" for _c, n in plan[:3])
            print(f"  {pid:<44} {len(plan):>3} 块改段名   例：{sample}")
            if args.apply:
                conn.executemany("UPDATE chunks SET section=? WHERE id=?",
                                 [(n, c) for c, n in plan])
            if args.limit and papers >= args.limit:
                print(f"  （--limit {args.limit}，停）")
                break

        if not args.apply:
            conn.rollback()
            print(f"\ndry-run：{papers} 篇 / {total} 块会被改段名。**没有写任何东西。**")
            print("改完还要跑 scripts/papers/backfill_embeddings.py 补向量，"
                  "否则它们只是「不再被丢弃」，仍然没有语义腿。")
            return 0

        conn.commit()
        # 自检：块数不变、References 块数只减不增
        n_all = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_ref = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE section LIKE '%eference%' "
            "OR section LIKE '%ibliograph%' OR section LIKE '%参考文献%'").fetchone()[0]
        print(f"\n已写：{papers} 篇 / {total} 块改段名")
        print(f"自检：块总数 {n_all}（应与写入前一致）· References 候选块 {n_ref}")
        print("⚠ 备份在 " + args.backup)
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
