#!/usr/bin/env python3
"""量「图内标签流」在全库有多少 —— **账本 §6.18 那些数的复核入口**。

## 它为什么在仓里

⚖ 账本里写着「真库 1,091,555 块里有 **1,976 块**含图内标签流 · 剥完**完全没剩**的
**2** 块 · 涉及 **478 篇** · 剥后**仍有**标签流 **0**」⇒ ⇒ **那些数必须能被别人重算**
⇒ ⇒ 所以这个探针**入仓**（照 `scripts/probes/probe_leak_blocks.py` 的先例：配方入库）。

⚖ **只读打开库**（`mode=ro`）⇒ ⇒ 库一个字节不动。
⚖ 口径与产品**同源**：判别规则直接用 `core/chunk_quality.py` 里那一份
⇒ ⇒ 探针与产品**不可能各说各话**。

## 用法

    .venv/bin/python scripts/probes/probe_d48_label_flow.py                 # 用真库
    .venv/bin/python scripts/probes/probe_d48_label_flow.py --db <路径>      # 用副本
    .venv/bin/python scripts/probes/probe_d48_label_flow.py --no-sensitivity # 跳过阈值敏感度

⚖⚠ **报出来的每个数都带口径**（量的是哪一份库、多少块）⇒
⚖ **不许把副本的数当真库的现状引用**（账本 §3.1 D19 那条纪律）。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from core.chunk_quality import (  # noqa: E402
    LABEL_RUN_MIN_LINES,
    _LABEL_WORD_RE,
    _MATH_MARK_RE,
    has_label_flow,
    strip_label_flow_lines,
)

#: 账本 §6.18 点名的那一块（真库 chunk 60087 · 图形标签流 + 真图注）
SAMPLE_CHUNK_ID = 60087


def _runs(text: str) -> list:
    """「连续 `>` 开头行」的极大游程 ⇒ `[(起, 止), …]`（0 起，行号闭区间）。"""
    lines = text.split("\n")
    runs = []
    start = None
    for i, line in enumerate(lines):
        if (line or "").lstrip().startswith(">"):
            if start is None:
                start = i
        elif start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, len(lines) - 1))
    return runs


def _is_label_line(line: str) -> bool:
    """**判别规则的那一份**（与 `core.chunk_quality.is_label_line` 同口径）。

    ⚖ 这里复制一份是**故意的**：`is_label_line` 不导出「不用长词」这个开关
    ⇒ ⇒ 阈值敏感度要**改**这个判据 ⇒ ⇒ 就得能单独改它。
    ⚖ ⇒ 所以敏感度那一段**只在这一份副本上改** ⇒ ⇒ 产品那份**一个字不动**。
    """
    s = (line or "").lstrip()
    if not s.startswith(">"):
        return False
    if _MATH_MARK_RE.search(s):
        return False
    return not _LABEL_WORD_RE.search(s)


def _hit(text: str, min_lines: int, need_half: bool) -> bool:
    """这个文本**算不算**「图内标签块」（按给定的阈值口径）。"""
    lines = text.split("\n")
    for start, end in _runs(text):
        if end - start + 1 < min_lines:
            continue
        labels = 0
        for i in range(start, end + 1):
            s = (lines[i] or "").lstrip()
            if not s.startswith(">"):
                continue
            if _MATH_MARK_RE.search(s):
                continue
            if need_half and _LABEL_WORD_RE.search(s):
                continue
            labels += 1
        if labels * 2 >= (end - start + 1):
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="量「图内标签流」在全库有多少")
    ap.add_argument("--db", default=str(_ROOT / "memory_store" / "papers.db"),
                    help="要量的库（默认真库）")
    ap.add_argument("--no-sensitivity", action="store_true",
                    help="跳过阈值敏感度（那一段要扫四遍）")
    args = ap.parse_args(argv)

    db = Path(args.db)
    if not db.exists():
        print("✗ 库不存在：%s" % db)
        return 2

    print("库 = %s（%.2f GB）" % (db, db.stat().st_size / 1024 ** 3))
    uri = db.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA query_only=ON")

    total_blocks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    total_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    print("块数 = %d，篇数 = %d" % (total_blocks, total_papers))

    t0 = time.time()
    with_gt = 0
    with_flow = 0
    changed = 0
    emptied = 0
    papers = set()
    residual = 0
    for cid, pid, text in con.execute(
            "SELECT id, paper_id, text FROM chunks WHERE text LIKE '%>%'"):
        with_gt += 1
        if not has_label_flow(text):
            continue
        with_flow += 1
        after = strip_label_flow_lines(text)
        if after != text:
            changed += 1
            papers.add(pid)
        if text.strip() and not after.strip():
            emptied += 1
        if has_label_flow(after):
            residual += 1

    print("含 `>` 的块            = %d (%.3f%%)" % (with_gt, 100.0 * with_gt / total_blocks))
    print("其中含标签流的块       = %d (%.3f%% of 全库)" % (with_flow, 100.0 * with_flow / total_blocks))
    print("剥后**有变化**的块     = %d (%.3f%% of 全库)" % (changed, 100.0 * changed / total_blocks))
    print("剥完**完全没剩**的块   = %d" % emptied)
    print("涉及论文               = %d 篇" % len(papers))
    print("剥完**仍有**标签流的块 = %d  ⇒ ⇒ %s"
          % (residual, "闭合 ✅" if residual == 0 else "⚠⚠ 不闭合！"))
    print("阈值 LABEL_RUN_MIN_LINES = %d" % LABEL_RUN_MIN_LINES)
    print("耗时 %.1f s" % (time.time() - t0))

    row = con.execute("SELECT id, paper_id, section, text FROM chunks WHERE id=?",
                      (SAMPLE_CHUNK_ID,)).fetchone()
    print("\n--- chunk %d（账本点名的那一块）---" % SAMPLE_CHUNK_ID)
    if row is None:
        print("（这份库里没有 id=%d ⇒ 上面那些数只对这份库成立）" % SAMPLE_CHUNK_ID)
    else:
        cid, pid, sec, text = row
        after = strip_label_flow_lines(text)
        print("paper_id=%s section=%s 长度=%d" % (pid, sec, len(text)))
        print("剥前: %r" % text[:400])
        print("剥后: %r" % after[:400])
        print("剥后仍有标签流？ %s" % has_label_flow(after))

    if not args.no_sensitivity:
        print("\n--- 阈值敏感度（改阈值 ⇒ 命中块数）---")
        texts = [t for (t,) in con.execute(
            "SELECT text FROM chunks WHERE text LIKE '%>%'")]
        for min_lines, need_half in ((3, True), (3, False), (2, True), (5, True)):
            n = sum(1 for t in texts if _hit(t, min_lines, need_half))
            print("  ≥%d 行 且 %s ⇒ 命中 %d 块"
                  % (min_lines, "全是标签" if not need_half else "≥一半是标签", n))

    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
