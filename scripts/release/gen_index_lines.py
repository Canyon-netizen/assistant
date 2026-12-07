#!/usr/bin/env python3
"""按 `CLAUDE.md` 的现值**重生成** `docs/knowledge/INDEX.md` 的表（三列 + 行号）。

## 为什么要有这个（2026-10-21 实测，第十六轮）

⚖⚠ `docs/knowledge/INDEX.md` 是 `CLAUDE.md` 那 16,000+ 行**不可见区**的唯一入口
⇒ 它的**行号**必须跟得上 `CLAUDE.md` 的每一次改动。

⚠⚠ **但生成器 `.runtime/gen_index_lines.py` 在 `gitignore` 里**
⇒ **换台机器无法复现**（`docs/knowledge/INDEX.md` 自己写着这条债）
⇒ ⇒ 本脚本把那份逻辑**搬进仓库**（⛔ 但**不删**那份，它还有别的用途）。

⚖⚠⚠ **为什么必须能重生成，而不能靠人手改**：第十六轮只往 `CLAUDE.md` 里
加了一节 ⇒ `INDEX.md` 的 **22 行行号当场漂了** ⇒ 守卫
`tests/repo_hygiene/test_index_header_numbers.py` 的 **D6/D7/D8/D9 立刻变红**
⇒ ⇒ 这就是那条守卫的价值：**漂了会红，不是悄悄烂掉**。

## 三列的口径（与守卫 `test_index_header_numbers.py` **逐字对齐**）

⚖ **正文** = 本节到**下一个任何级**标题为止
⚖ **含子** = 本节连同 `####` 子节，到**同级或更高级**标题为止
⚖ 收录 `##` / `###` / `####` 三级（`#####` 不收录）

## ⚠⚠ 两个必须记住的坑（第十六轮各踩了一次）

⚖⚖ **① 不能按标题认领行** —— 披露区有**同名标题各出现多次**
（实测：「✅ 这一轮做了什么」出现 3 次 ·「判别式」2 次 ·「回归」多次）
⇒ 按标题认领会**串行**（全都认领到第一个）⇒ 其它全变成「缺失」。
⚖ **正确口径**：表里存的**行号**就是旧版标题的行号 ⇒ 用它当锚点，
**同 `(级别, 标题)` 的第 k 个旧行号 ↔ 第 k 个新行号**。

⚖⚖ **② 表块不都有表头** —— 第一块（`## 空间与容量`）**直接接在组标题后面**
⇒ ⛔ **不能靠找表头来切块** ⇒ 按「连续的行」切块。

## 用法

.venv/bin/python scripts/release/gen_index_lines.py            # 重生成（就地改 INDEX.md）
.venv/bin/python scripts/release/gen_index_lines.py --check     # 只查不改（CI 用）
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = ROOT / "CLAUDE.md"
INDEX = ROOT / "docs" / "knowledge" / "ledger.md"      # ← 占位，下面会改
INDEX = ROOT / "docs" / "knowledge" / "INDEX.md"

#: 披露区分界（与守卫一致）
BOUNDARY = 513
#: 可见窗口行数
VISIBLE_LINES = 525

#: `INDEX.md` 里那行的形状（与守卫的 `ROW_RE` 一致）
ROW_RE = re.compile(
    r"^\|\s*(\d+)\s*\|\s*(##|###|####)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(.+?)\s*\|\s*$")


def _heads(lines):
    """`CLAUDE.md` 里 2~5 级的全部标题 ⇒ `[(行号, 级别, 标题)]`。"""
    out = []
    for i, l in enumerate(lines, 1):
        m = re.match(r"^(#{2,5}) +(.*)$", l)
        if m:
            out.append((i, len(m.group(1)), m.group(2).strip()))
    out.sort()
    return out


def _counts(heads, total):
    """每个标题的 `(正文, 含子)` 两列（口径与守卫一致）。"""
    out = {}
    for line, lv, _ in heads:
        body = next((j - line for j, _, _ in heads if j > line), total - line + 1)
        incl = next((j - line for j, l2, _ in heads if j > line and l2 <= lv),
                    total - line + 1)
        out[line] = (body, incl)
    return out


def _blocks(lines):
    """表块 = **连续**的行（⚠ 第一块没有表头 ⇒ 不能靠表头切）。"""
    blocks = []
    cur = None
    for i, l in enumerate(lines):
        m = ROW_RE.match(l)
        if m:
            if cur is None:
                cur = {"rows": []}
                blocks.append(cur)
            cur["rows"].append((i, m))
        else:
            cur = None
    return blocks


def _render(line, lv, body, incl, title):
    """⚖ **级别那一列写的是符号**（`##` / `###` / `####`），⛔ 不是数字。

    ⚠ 第十六轮踩过：写成数字（`4`）⇒ 守卫的 `ROW_RE` 一条都匹配不上
    ⇒ 表看起来「有内容」，而 D6/D8 全红。
    """
    return "| %d | %s | %d | %d | %s |" % (line, "#" * lv, body, incl, title)


def _apply_path_overrides(argv) -> None:
    """⚖ `--claude <路径>` / `--index <路径>` —— 指向别的文件。

    ⚖⚖ **为什么需要**：本生成器**就地改** `CLAUDE.md` 与 `INDEX.md`
    ⇒ ⇒ **判据不能拿仓库里那两份真文件开刀**（会把仓库改脏）
    ⇒ ⇒ 所以给它开两个口子，让判据在**临时副本**上跑。
    ⛔ 默认行为不变（不带参数 ⇒ 改仓库里那两份）。
    """
    global CLAUDE, INDEX
    for flag, name in (("--claude", "CLAUDE"), ("--index", "INDEX")):
        if flag in argv:
            val = argv[argv.index(flag) + 1]
            if name == "CLAUDE":
                CLAUDE = Path(val)
            else:
                INDEX = Path(val)


def main() -> int:
    _apply_path_overrides(sys.argv)
    claude_text = CLAUDE.read_text(encoding="utf-8")
    claude_lines = claude_text.split("\n")
    total = len(claude_lines)
    heads = _heads(claude_lines)
    counts = _counts(heads, total)
    want = [(i, lv, t) for i, lv, t in heads if i > BOUNDARY and lv in (2, 3, 4)]

    index_lines = INDEX.read_text(encoding="utf-8").split("\n")
    blocks = _blocks(index_lines)

    # ── 认领：表里存的**行号**就是旧版标题的行号 ⇒ 用它当锚点 ──
    old_by_key = {}
    for b in blocks:
        for (j, m) in b["rows"]:
            ln, hashes, z, h, title = m.groups()
            old_by_key.setdefault((len(hashes), title), []).append((int(ln), j))
    new_by_key = {}
    for (i, lv, t) in want:
        new_by_key.setdefault((lv, t), []).append(i)

    row_to_new = {}
    for key, olds in old_by_key.items():
        olds = sorted(olds)                       # 按旧行号排
        news = sorted(new_by_key.get(key, []))
        for (_old_ln, j), new_ln in zip(olds, news):
            row_to_new[j] = new_ln

    unmatched = [j for b in blocks for (j, m) in b["rows"] if j not in row_to_new]
    if unmatched:
        print("⛔ 有 %d 行认领不到 CLAUDE.md 里的标题：" % len(unmatched))
        for j in unmatched[:5]:
            print("   INDEX.md:%d  %s" % (j + 1, index_lines[j][:80]))
        return 1

    claimed = set(row_to_new.values())
    missing = [(i, lv, t) for (i, lv, t) in want if i not in claimed]

    # ── 缺失的标题该放进哪个块？⇒ 跟它最近的 `##`/`###` 祖先 ──
    def ancestor_of(line):
        anc = None
        for (i, lv, t) in heads:
            if i >= line:
                break
            if lv in (2, 3):
                anc = i
        return anc

    def block_of_row(j):
        for bi, b in enumerate(blocks):
            for (jj, _m) in b["rows"]:
                if jj == j:
                    return bi
        return len(blocks) - 1

    pending = {}          # 块下标 → [(新行号, 级, 标题)]
    for line, lv, t in missing:
        anc = ancestor_of(line)
        bi = len(blocks) - 1
        if anc is not None:
            for b in blocks:
                for (j, _m) in b["rows"]:
                    if row_to_new.get(j) == anc:
                        bi = block_of_row(j)
                        break
        pending.setdefault(bi, []).append((line, lv, t))

    # ── 逐块重写 + 插入 ────────────────────────────────────────
    out_lines = []
    bi = 0
    i = 0
    n = len(index_lines)
    while i < n:
        if not ROW_RE.match(index_lines[i]):
            out_lines.append(index_lines[i])
            i += 1
            continue
        # 收集这一块（**连续**的行）
        rows = []
        j = i
        while j < n and ROW_RE.match(index_lines[j]):
            rows.append((j, ROW_RE.match(index_lines[j])))
            j += 1
        adds = sorted(pending.get(bi, []))
        add_i = 0
        for (jj, mm) in rows:
            while add_i < len(adds) and adds[add_i][0] < (row_to_new.get(jj) or 0):
                line, lv, t = adds[add_i]
                body, incl = counts[line]
                out_lines.append(_render(line, lv, body, incl, t))
                add_i += 1
            line = row_to_new.get(jj)
            lv = len(mm.group(2))
            body, incl = counts[line]
            out_lines.append(_render(line, lv, body, incl, mm.group(5)))
        while add_i < len(adds):
            line, lv, t = adds[add_i]
            body, incl = counts[line]
            out_lines.append(_render(line, lv, body, incl, t))
            add_i += 1
        i = j
        bi += 1

    out = "\n".join(out_lines)

    # ── 头部那几个体量数 ────────────────────────────────────────
    kb = int(len(claude_text.encode("utf-8")) / 1024)
    out = re.sub(r"文件约 \*\*[\d.]+ KB\*\*", "文件约 **%d KB**" % kb, out, count=1)
    out = re.sub(r"以下 \*\*[\d,]+ 行\*\*",
                 "以下 **%s 行**" % format(total - VISIBLE_LINES, ","), out, count=1)
    out = re.sub(r"分界之后共 [\d,]+ 行",
                 "分界之后共 %s 行" % format(total - BOUNDARY, ","), out, count=1)
    # ⚖ 散文字里还有几处同口径的「不可见区行数」（「N 行的唯一入口」）
    #   ⇒ 它们**不是**守卫盯的那些，但**同口径** ⇒ 一起改，免得两处数不一样
    out = re.sub(r"([\d,]+) 行的唯一入口",
                 "%s 行的唯一入口" % format(total - VISIBLE_LINES, ","), out)
    body = claude_lines[BOUNDARY:]
    h2 = sum(1 for l in body if l.startswith("## "))
    h3 = sum(1 for l in body if l.startswith("### "))
    h4 = sum(1 for l in body if l.startswith("#### "))
    h5 = sum(1 for l in body if l.startswith("##### "))

    # ⚖ `CLAUDE.md` 里「唯一入口」那一行的三个数（守卫 D9 盯着）
    #   ⇒ 它随披露区增长而漂 ⇒ **跟着一起改**（⛔ 改的是 **CLAUDE.md**，⛔ 不是 INDEX.md）
    want_ptr = ("**以下是全部披露内容的唯一入口**（`###` %d · `####` %d · %s 行）"
                % (h3, h4, format(total - VISIBLE_LINES, ",")))
    claude_new = re.sub(
        # ⚠⚠⚠ **右括号是全角「）」** —— 2026-10-21 实测踩出来的：
        #   这一行原来写的是 ASCII `)` ⇒ 正则**永远匹配不上**
        #   ⇒ ⇒ 「唯一入口」那三个数**从来没被自动更新过**
        #   ⇒ ⇒ 它漂到 16,236 行而实算是 16,249 行
        #   ⇒ ⇒ 是守卫 D9（`test_index_header_numbers.py`）把它抓出来的
        #   ⇒ ⇒ **守卫有牙齿的又一个例子**（生成器坏了，守卫当场红，没悄悄烂掉）。
        r"(\*\*以下是全部披露内容的唯一入口\*\*（`###` )\d+( · `####` )\d+( · )[\d,]+( 行）)",
        lambda m: m.group(1) + str(h3) + m.group(2) + str(h4) + m.group(3)
        + format(total - VISIBLE_LINES, ",") + m.group(4),
        claude_text, count=1)

    out = re.sub(r"\*\*结构总览\*\*：不可见区 \*\*[\d,]+ 行\*\* ＝ "
                 r"\d+ 个 `##` 容器 \+ \d+ 个 `###` \+ \d+ 个 `####`",
                 "**结构总览**：不可见区 **%s 行** ＝ "
                 "%d 个 `##` 容器 + %d 个 `###` + %d 个 `####`"
                 % (format(total - VISIBLE_LINES, ","), h2, h3, h4), out, count=1)
    out = re.sub(r"另有 \d+ 个 `#####`", "另有 %d 个 `#####`" % h5, out, count=1)

    if "--check" in sys.argv:
        cur = INDEX.read_text(encoding="utf-8")
        ok = cur == out
        print("✅ 一致" if ok else "⛔ INDEX.md 与 CLAUDE.md 对不上（跑一次不带 --check）")
        return 0 if ok else 1

    INDEX.write_text(out, encoding="utf-8")
    if claude_new != claude_text:
        CLAUDE.write_text(claude_new, encoding="utf-8")
        print("✅ 顺带更新了 CLAUDE.md 的「唯一入口」那一行（%s）" % want_ptr)
    print("✅ 已重生成 INDEX.md（总行数 %d · ##/%d ###/%d ####/%d · %d KB · 补了 %d 行）"
          % (total, h2, h3, h4, kb, len(missing)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
