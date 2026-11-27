# -*- coding: utf-8 -*-
"""两处「`docs/knowledge/retrieval.md` 有多大」的手写数，**不许**悄悄过期。

## 为什么要有这条（2026-10-20 实测）

⚠⚠ 那两个数**早就过期了，而且是本轮之前就过期**：

| 位置 | 它写的 | 实际（2026-10-20 修之前） |
|---|---|---|
| `CLAUDE.md` 可见窗口 | **723 行 / 41,876 B** | 2,158 行 / 125,060 B |
| `docs/knowledge/INDEX.md` 表格 | **802 行 / 45,627 B** | 2,158 行 / 125,060 B |

⇒ 两处**互相还不一样**（723 vs 802）⇒ 至少有一处从来就没对过。

⚠⚠ **为什么「过期了没人知道」特别值得治**：这两个数是**指针的大小**，
  读者靠它判断「要读多大一片」⇒ 它一过期，读者对**自己要不要读这段**的判断就错了
  ⇒ 而这正是本仓反复治的那族（「现状数字静默过期」）。

⚖ **本轮怎么修的**：两个数都改成**真值**（`2,281 行 / 128 KB`），
  **可见窗口那个必须等长**（注入预算 32,768 B，余 2 B ⇒ 改一个字都不行）
  ⇒ 用 `KB` 形式（`128 KB` 与 `41,876 B` 恰好同长）⇒ 字节数不变。

## 口径

⚖ **行数** = `text.count("\\n")`（= `wc -l` 的口径）。
⚖ **大小** = `int(len(text.encode("utf-8")) / 1024)`（**向下取整**）
  ⇒ 与 `docs/knowledge/INDEX.md` 头部那句「文件约 **N KB**」同口径。
⚖ **为什么用 KB 而不是精确字节**：可见窗口的字节预算只剩 2 B
  ⇒ 精确字节数（`131,615 B`）比 `41,876 B` 长 3 字节 ⇒ 放不下
  ⇒ KB 形式**恰好同长** ⇒ 等长且不失真（向下取整 ⇒ 断言是**整数相等**，不是模糊比较）。
  ⚖ 顺带：KB 向下取整 ⇒ **每次编辑都会改变这个数** ⇒ 过期必被发现。

## 判据两侧来自**不同来源**（否则是自证）

⚖ 左端 = 两处**手写散文**（`CLAUDE.md` 可见窗口 + `INDEX.md` 表格）
⚖ 右端 = `docs/knowledge/retrieval.md` **现算**（行数 / 字节）
"""
from __future__ import annotations

import io
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLAUDE_MD = os.path.join(ROOT, "CLAUDE.md")
INDEX_MD = os.path.join(ROOT, "docs", "knowledge", "INDEX.md")
RETRIEVAL_MD = os.path.join(ROOT, "docs", "knowledge", "retrieval.md")

#: 披露区分界：第 513 行之后（与 `test_index_header_numbers.py` 同口径）
BOUNDARY = 513
VISIBLE_LINES = 525

#: 「N 行 / M KB」这种手写体量数
_CLAIM = re.compile(r"\*\*(\d[\d,]*) 行 / (\d+) (B|KB)\*\*")
#: INDEX 表格里 `retrieval.md` 那一行
_ROW = re.compile(r"^\|\s*`retrieval\.md`\s*\|\s*(\d[\d,]*) 行 / (\d+) (B|KB)\s*\|")


def _read(path: str) -> str:
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def _actual() -> tuple:
    text = _read(RETRIEVAL_MD)
    lines = text.count("\n")
    kb = int(len(text.encode("utf-8")) / 1024)
    return lines, kb


def _claimed(value: str, unit: str) -> int:
    n = int(value.replace(",", ""))
    if unit == "KB":
        return n
    # 写成精确字节时换算成 KB（向下取整），与实际口径对齐
    return int(n / 1024)


def test_可见窗口里的体量数与实际一致():
    """⚠ `CLAUDE.md` 可见窗口里那个手写数必须是真的。"""
    lines = _read(CLAUDE_MD).split("\n")
    window = lines[:VISIBLE_LINES]
    hits = [(i + 1, m) for i, ln in enumerate(window)
            for m in [_CLAIM.search(ln)] if m]
    assert len(hits) == 1, (
        "可见窗口里「N 行 / M KB」应当**恰好一处**（现在 %d 处）⇒ "
        "判据的锚点变了，或有人又加了一个体量数" % len(hits))
    lineno, m = hits[0]
    want_lines, want_kb = _actual()
    got_lines = int(m.group(1).replace(",", ""))
    got_kb = _claimed(m.group(2), m.group(3))
    assert got_lines == want_lines, (
        "CLAUDE.md:%d 说 `retrieval.md` 有 %s 行，实际 %d 行 ⇒ "
        "这个数过期了（改 `retrieval.md` 后要回来改它）"
        % (lineno, m.group(1), want_lines))
    assert got_kb == want_kb, (
        "CLAUDE.md:%d 说 `retrieval.md` 有 %s %s，实际 %d KB ⇒ 这个数过期了"
        % (lineno, m.group(2), m.group(3), want_kb))


def test_INDEX表格里的体量数与实际一致():
    """⚠ `docs/knowledge/INDEX.md` 表格里那个手写数必须是真的。"""
    rows = []
    for ln in _read(INDEX_MD).split("\n"):
        m = _ROW.match(ln)
        if m:
            rows.append(m)
    assert len(rows) == 1, (
        "INDEX 里 `retrieval.md` 那一行应当**恰好一行**（现在 %d 行）" % len(rows))
    m = rows[0]
    want_lines, want_kb = _actual()
    got_lines = int(m.group(1).replace(",", ""))
    got_kb = _claimed(m.group(2), m.group(3))
    assert got_lines == want_lines, (
        "INDEX 说 `retrieval.md` 有 %s 行，实际 %d 行 ⇒ 这个数过期了"
        % (m.group(1), want_lines))
    assert got_kb == want_kb, (
        "INDEX 说 `retrieval.md` 有 %s %s，实际 %d KB ⇒ 这个数过期了"
        % (m.group(2), m.group(3), want_kb))


def test_两处体量数彼此一致():
    """⚠⚠ 两处写的必须是**同一个数**。

    ⚖ 起因：修之前它们**互相不一样**（723 行 vs 802 行）
    ⇒ 至少有一处从来就没对过 ⇒ 而没有任何东西会发现。
    """
    window = _read(CLAUDE_MD).split("\n")[:VISIBLE_LINES]
    a = [_CLAIM.search(ln) for ln in window]
    a = [m for m in a if m][0]
    b = [_ROW.match(ln) for ln in _read(INDEX_MD).split("\n")]
    b = [m for m in b if m][0]
    assert (a.group(1), a.group(2), a.group(3)) == \
           (b.group(1), b.group(2), b.group(3)), (
        "CLAUDE.md 写 %s %s %s，INDEX 写 %s %s %s ⇒ 两处对不上"
        % (a.group(1), a.group(2), a.group(3),
           b.group(1), b.group(2), b.group(3)))
