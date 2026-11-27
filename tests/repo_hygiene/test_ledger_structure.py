# -*- coding: utf-8 -*-
"""账本（`docs/knowledge/ledger.md`）的**结构守卫** —— 让「欠着的是什么 / 下一步是什么」不漂。

## 为什么要有这一层（2026-10-21 实测）

⚠⚠ 账本 `docs/knowledge/ledger.md` §5.1 自己写着：

| 改什么 | 谁看着 |
|---|---|
| **结论台账的等级**（§2） | ⚠ **没有守卫** ⇒ 每轮人工复核 B 级 |
| **欠账与下一步**（§3 / §4） | ⚠ 没有守卫 ⇒ 每轮人工更新 |

⇒ 而**「人工更新」正是账本自己反复栽跟头的地方**：
§3.1 的 D1~D18 每一行都带着「已还 / 还欠着 / 要拍板」三种状态之一，
§4 的「第 N 步」清单是**下一任接手的人唯一看得到的东西**
⇒ 两张表一旦对不上，接手的人就会**按着已经还掉的债去干活**（或反过来，漏掉还欠着的）。

⚖ **本守卫不引入第二个真相源** —— 它**不判断**某笔债到底还了没有
（那只有真库/真代码能说）⇒ 它只守**能判定的结构性质**：
**表格没被改坏 · 编号没重复 · 点了名的债真的有那条 · 做完了的步留下了指针**。

## 本守卫的四条纪律（照本仓既有的判据纪律）

⚖⚖ **① 尺子住在产品之外**：本文件**不 import 任何产品模块**、
   只把账本当**文本**解析 ⇒ 它不会跟着产品一起错。
   （⚠ 对照：`test_ledger_snapshot.py` 比的是**两行已被各自核对过的文本**；
   本文件守的是**结构**，两者不重叠。）

⚖⚖ **② 判据要能指出「错在哪」**：每一条失败信息都带**行号**与**期望值**
   ⇒ 不是一个「账本坏了」。

⚖⚖ **③ 不变量不许随账本长大而失效**：
   「债表的每行列数与表头一致」「D 编号不重复」「点名的债必须存在」
   「标了 ✅ 的步必须留下『做完回来改』」「**§7 的轮次编号不重复**」
   —— 这些**永远**成立
   ⇒ 账本加债、加步都不会让它们变红。
   ⚖⚠ **2026-10-23 补最后一条**：轮次编号原先**没有守卫** ⇒
   第 26 轮把编号写成 `㉞`（`㉖` 当时空缺）⇒ 第 28 轮又用 `㉞`
   ⇒ ⇒ **撞号一路溜进提交** ⇒ ⇒ 详见账本 §6.15.6。

⚖⚖ **④ 每条判据都要能被证伪**：文件末尾有一条**变异自证**
   （把账本改坏 ⇒ 必须变红）⇒ 「有一条守卫」与「它有牙齿」是两件事。

⚠ **本守卫只读账本** ⇒ 不需要真库 ⇒ **CI 也能跑**（与
   `test_papers_debts_real_library.py` 那类「只在本机跑」的守卫互补）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parents[2]
LEDGER = _ROOT / "docs" / "knowledge" / "ledger.md"

#: 债表里的债行：`| **D1** |` 或 `| ~~**D3**~~ |`（还了的会加删除线）
#:
#: ⚠⚠⚠ **2026-10-22 收紧**（本轮实测的**假红**）：
#: 原来只要**行首**是 `| **D<n>**` 就被当成债行 ⇒ ⇒ §6.10 里那张
#: 「**这四笔债还了**」的表（行首 `| **D1**（向量缺口） |`）**被当成了债表行**
#: ⇒ ⇒ 守卫报「D1 出现两行」⇒ **假红**（那张表根本不是债表）。
#:
#: ⚖ **判别式**：债编号后面**紧跟列分隔符**，才是债行；
#:   编号后面还跟着说明文字（`（向量缺口）`）⇒ 那是**正文里引用**某个编号，不是债行。
#: ⚖ **收紧后仍要能抓真重复** ⇒ 由 `test_变异_造一条真重复的债必须变红` 自证。
_DEBT_ROW = re.compile(r"^\|\s*(?:~~)?\*\*D(\d+)\*\*\s*(?:~~)?\s*\|")

#: 「第 N 步」小节
_STEP_HEAD = re.compile(r"^### 第 \d+ 步.*$", re.M)

#: 账本里任何地方出现的债编号
_DEBT_MENTION = re.compile(r"\bD(\d+)\b")

#: 一行 markdown 表格（以 `|` 开头）
_TABLE_LINE = re.compile(r"^\|")


# ── 文本工具 ────────────────────────────────────────────────────────

def _cells(line: str) -> list:
    """切一行的单元格。

    ⚠⚠ **先摘掉行内代码段再切**：账本里出现过 `` `| and |𝑜 & − 𝐵 &` ``
    这种写法（§3.1 的 **D16** 那一行，引的是「表格残骸」的真实样本）
    ⇒ 不摘的话会把它当成列分隔符 ⇒ **列数算错 ⇒ 假红**。

    ⚖⚠ **这不是假想**：本轮实测（2026-10-21）——用 `sed 's/[^|]//g'` 数竖线
    给出「**有且只有一行**是 8 个竖线」⇒ 差一步就要把 D16 那行**改坏**
    ⇒ 真正的缺陷是**另一行**（§3.2 的 **D7** 少了一个 `|` ⇒「代价」列被吞了）
    ⇒ ⚗ **判别式**：**尺子错了不只报错，它会让你去"修"一个没坏的东西。**
    ⇒ 同族：本仓那条「尺子要从被测对象之外来」。

    ⚠ 摘的是**成对**的反引号；落单的引号原样留下。
    """
    body = re.sub(r"`[^`]*`", lambda m: " " * len(m.group(0)), line)
    body = body.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return body.split("|")


def _tables(text: str) -> list:
    """找出所有 markdown 表格 ⇒ 每张表返回 `[(起始行号, 表头行, 各数据行)]`。

    ⚖ **表格块** = 连续的、以 `|` 开头的行；
    其中第 2 行是**分隔行**（`---`）⇒ 表头是第 1 行、数据行是第 3 行起。

    ⚖⚠⚠ **2026-10-23 修一个真缺陷（本轮实测撞上的）**：分隔行的判别式原来写的是
    `r":?-{2,}:?"` ⇒ ⇒ **要求每格至少两个横线** ⇒ ⇒ 而 markdown 允许
    **居中对齐**的 `:-:`（**一个**横线 + 两端冒号）⇒ ⇒ ⇒
    **§2.1 / §2.2 那两张「结论表」的分隔行正是 `|---|:-:|---|---|`**
    ⇒ ⇒ ⇒ **整张表被判成「不是表」⇒ ⇒ 对所有守卫隐形** ——
    连「债表每行的列数与表头一致」这条都没看见它 ⇒ ⇒
    ⇒ ⇒ **结论表里的行写坏了格子数，没有任何东西会变红**。

    ⚖ **判别式**：分隔行的格子只允许「横线 + 可选的两端冒号」⇒ ⇒
    `r":?-+:?"` 才是 markdown 的真实规则 ⇒ ⇒ **一个横线也算**。
    ⚠ **别把它写成 `r":?-+:?"` 之外的宽松形态**（例如允许空格）⇒ ⇒
    那会让「看起来像表的两行普通文本」被当成表。
    """
    lines = text.splitlines()
    out = []
    i = 0
    while i < len(lines):
        if not _TABLE_LINE.match(lines[i]):
            i += 1
            continue
        start = i
        block = []
        while i < len(lines) and _TABLE_LINE.match(lines[i]):
            block.append(lines[i])
            i += 1
        if len(block) < 2:
            continue
        sep = _cells(block[1])
        if not sep or not all(re.fullmatch(r":?-+:?", c.strip()) for c in sep):
            continue          # ⚠ 不是表（缺分隔行）⇒ 跳过
        out.append((start + 1, block[0], block[2:]))
    return out


def _debt_rows(text: str) -> dict:
    """账本里**作为行**出现的债 ⇒ `{编号: 行号}`。"""
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        m = _DEBT_ROW.match(line)
        if m:
            out[m.group(1)] = n
    return out


def _dup_debt_ids(text: str) -> list:
    """**同一个债编号出现两行** ⇒ 读者不知道哪一行是真的。

    ⚖⚠ **判据与变异台共用这一个实现**（2026-10-22 加）⇒
    变异台证明的才是**判据真的会红**，而不是「另写一遍同样的逻辑」。
    """
    seen = {}
    dupes = []
    for n, line in enumerate(text.splitlines(), 1):
        m = _DEBT_ROW.match(line)
        if not m:
            continue
        pid = m.group(1)
        if pid in seen:
            dupes.append("D%s 出现在第 %d 行与第 %d 行" % (pid, seen[pid], n))
        seen[pid] = n
    return dupes


# ── 债的「状态」列（第三十五轮加）─────────────────────────────────────

#: 债表里「状态」列的表头文字。
_STATUS_HEADER = "状态"

#: 债的状态取值域 —— **闭集**，就这四个（不多不少）。
#:
#: ⚖⚠ **为什么必须是闭集**：状态词一旦可以自由发挥
#:    （「已解决」「已答」「已做」「搞定了」「已还清」……）
#:    ⇒ ⇒ 「这条债到底还了没有」就**又变回散文题**
#:    ⇒ ⇒ 机器判不了 ⇒ ⇒ 「还欠着 N 条债」永远是**猜的**。
#:
#: ⚖ **闭集之外的话怎么办**：写进散文（那是给人读的），
#:    **不许**塞进状态列 ⇒ ⇒ 守卫会当场报出来。
_STATUS_VALUES = ("已还", "已还一半", "还欠着", "已作废")

#: 状态词 ⇒ 它的标记（本仓自第三十五轮起的写法）。
_STATUS_MARKS = {
    "已还": "✅",
    "已还一半": "🟡",
    "还欠着": "⚠",
    "已作废": "⛔",
}

#: 状态列的**位置**：紧跟「债」列（表头下标 2）。
#:
#: ⚖ 钉住位置 ⇒ ① 读者一眼能看到 ② 判据不用猜「哪个才是状态列」。
_STATUS_COLUMN_INDEX = 2


def _status_index(header_cells: list) -> Optional[int]:
    """状态列在表头里的下标。

    ⇒ **没有**或**不止一个** ⇒ 返回 `None`
    （「不止一个」也算没有 ⇒ 调用方会报「列不唯一」，而不是随便挑一个）。
    """
    hits = [i for i, c in enumerate(header_cells) if c.strip() == _STATUS_HEADER]
    return hits[0] if len(hits) == 1 else None


def _debt_tables(text: str) -> list:
    """**含债行的**表格块 ⇒ `[(表头行号, 表头单元格, 数据行)]`。

    ⚠ 只认**表格里的**债行 ⇒ 账本里若有一条**孤儿行**（被空行切出了表格）
    ⇒ 它**不在**这里 ⇒ ⇒ 「每条债都有状态」那条判据得跟 `_debt_rows()` 对账
    ⇒ ⇒ 孤儿行会被抓出来（第三十五轮实测：**D52 就是这种孤儿行**）。
    """
    out = []
    for line_no, header, rows in _tables(text):
        if any(_DEBT_ROW.match(r) for r in rows):
            out.append((line_no, _cells(header), rows))
    return out


def _status_map(text: str) -> dict:
    """{债号: (所在债表的表头行号 or None, 状态原文 or None)}。

    ⚖ **两个 None 不一样**：
    ⇒ 表头行号是 `None` ⇒ 那条债**不在任何表里**（孤儿行）
    ⇒ 状态原文是 `None` ⇒ 它**在表里，但所在那张表没有状态列**
    ⇒ ⇒ 「没有状态」与「状态不明」必须长得不一样。
    """
    out: dict = {}
    for num in _debt_rows(text):
        out[num] = (None, None)
    for line_no, header_cells, rows in _debt_tables(text):
        idx = _status_index(header_cells)
        for row in rows:
            m = _DEBT_ROW.match(row)
            if not m:
                continue
            num = m.group(1)
            cells = _cells(row)
            raw = cells[idx] if (idx is not None and idx < len(cells)) else None
            out[num] = (line_no, raw)
    return out


def _normalize_status(raw: Optional[str]) -> Optional[str]:
    """状态单元格原文 ⇒ 规范词；不是合法状态 ⇒ `None`。

    ⚖ 允许的写法：`已还` · `**已还**` · `✅ 已还` · `✅ **已还**`
    ⇒ 剥掉 markdown 强调与**标记前缀**，再跟闭集对。
    ⚖⚠ **标记必须与词相符**（`⚠ 已还` 不算合法）⇒ ⇒ 否则标记就是装饰。
    """
    if raw is None:
        return None
    s = raw.strip().strip("*").strip()
    for word, mark in _STATUS_MARKS.items():
        if s.startswith(mark):
            rest = s[len(mark):].strip().strip("*").strip()
            return rest if rest == word else None
    return s if s in _STATUS_VALUES else None


def _step_sections(text: str) -> list:
    """每个「第 N 步」小节 ⇒ `(标题, 正文, 正文首行的行号)`。

    ⚖⚠ **正文首行的行号**（2026-10-22 加）：变异台要**在正确的小节里**动刀
    ⇒ 光有正文文本不够 ⇒ 还得知道它从哪一行开始。

    ⚖⚠ **小节正文在下一个 `##` 开头处截断**（`###` 也算）⇒
    「📌 做完回来改」指针必须写在**本小节内**（下一个 `###` 之前）⇒
    这条守卫顺带钉住了「指针不许被下一节吞掉」。
    """
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if not _STEP_HEAD.match(line):
            continue
        j = i + 1
        body = []
        while j < len(lines) and not lines[j].startswith("##"):
            body.append(lines[j])
            j += 1
        out.append((line, "\n".join(body), i + 1))
    return out


#: §7 轮次账的编号标签（行首）：`⑳-1` / `㉞-4` / `㊱-1`
#:
#: ⚖ **圈码字符分两段**：U+2460–U+24FF（①–㉿）与 U+3251–U+32BF（㉑–㊿）
#: ⇒ 范围中间有个空档（U+2500–U+3250 是「方块/几何图形/杂项符号/箭头」等）
#: ⇒ 只写一段会漏掉 ㉑–㊿（而那正是最近几轮在用的）。
_ROUND_LABEL = re.compile(r"^\|\s*([\u2460-\u24ff\u3251-\u32bf]+)-(\d+)\s*\|")

#: §7 轮次账小节的标题行
_ROUND_SECTION = re.compile(r"^## 7\..*$", re.M)


def _round_rows(text: str) -> list:
    """§7 轮次账里的编号标签 ⇒ `[(标签, 行号)]`。

    ⚖⚠ **只看 §7**：账本别处也可能出现形如 `| ㉞-1 |` 的表格行
    ⇒ 不限定小节就会把别的表也扫进来 ⇒ ⇒ 假红。
    """
    m = _ROUND_SECTION.search(text)
    if not m:
        return []
    body = text[m.end():]
    nxt = re.search(r"^## ", body, re.M)      # §7 之后的下一个 `##` ⇒ 到那里为止
    if nxt:
        body = body[:nxt.start()]
    offset = text[:m.end()].count("\n")        # 表头行号（body 第 1 行 = 表头行号 + 1）
    out = []
    for n, line in enumerate(body.splitlines(), 1):
        mm = _ROUND_LABEL.match(line)
        if mm:
            out.append(("%s-%s" % (mm.group(1), mm.group(2)), offset + n))
    return out


def _dup_round_labels(text: str) -> list:
    """**同一个轮次编号出现两行** ⇒ 读者不知道哪一行是真的。

    ⚖⚠ 2026-10-23 加：**这不是假想** —— 第 26 轮那 7 行把编号写成了 `㉞`
    （应为 `㉖`，㉖ 当时**整个空缺**）⇒ 而第 28 轮又用了 `㉞`
    ⇒ ⇒ **`㉞-1`…`㉞-4` 各出现两次** ⇒ 账本自己撞了号。

    ⚖ **债编号有守卫，轮次编号却没有** ⇒ 这类错会一直溜过去 ⇒ 本条补上。
    """
    seen = {}
    dupes = []
    for label, n in _round_rows(text):
        if label in seen:
            dupes.append("轮次编号 %s 出现在第 %d 行与第 %d 行" % (label, seen[label], n))
        seen[label] = n
    return dupes


# ── 判据 ────────────────────────────────────────────────────────────

def test_债表每行的列数与表头一致() -> None:
    """⚠⚠ **markdown 表格的列数不齐会静默渲染错位**。

    ⚖ 加一列/删一格/复制一行时少写一个 `|`，markdown 渲染器**不会报错**
    ⇒ 那一行会少显示一格或多显示一格 ⇒ **读者看到的是另一张表**。
    ⇒ 这是「改表格」这件事最常见的坏法 ⇒ 交给机器守。

    ⚖ 遍历**账本里所有**表格（不止债表）⇒ §1.4 / §2 那些表也一起守。
    """
    text = LEDGER.read_text(encoding="utf-8")
    bad = []
    for line_no, header, rows in _tables(text):
        want = len(_cells(header))
        for off, row in enumerate(rows):
            got = len(_cells(row))
            if got != want:
                # ⚖⚠ **行号要指对**（2026-10-22 修）：`line_no` 是**表头**那一行，
                #   数据行从表头后**第 3 行**起（表头 + 分隔行）⇒ 首行是 `line_no + 2`。
                #   ⚠ 原来写成 `line_no + 1` ⇒ **指到了分隔行** ⇒ 读者跑去看分隔行，
                #   什么都看不出来 ⇒ 报错信息本身在骗人。
                bad.append("表头在第 %d 行；数据行在第 %d 行：%d 格，表头是 %d 格"
                           % (line_no, line_no + 2 + off, got, want))
    assert not bad, "账本里有表格的行与表头列数不一致（markdown 会静默错位）：\n  " \
        + "\n  ".join(bad)


def test_债编号不重复() -> None:
    """⚠ 同一个 D 编号出现两行 ⇒ 读者不知道哪一行是真的。

    ⚖ 「还了的」会被写成 `~~**D3**~~`（加删除线）⇒ **行首仍然是 D3**
    ⇒ 这条守卫**照样**能抓到「两行都还在」的真重复。
    """
    text = LEDGER.read_text(encoding="utf-8")
    dupes = _dup_debt_ids(text)
    assert not dupes, "账本里有重复的债编号：\n  " + "\n  ".join(dupes)


def test_被点名的债必须真的存在() -> None:
    """⚠⚠ **点名了却没有那条债** ⇒ 账本自相矛盾 ⇒ 接手的人会去找一条不存在的债。

    ⚖ 反向不查（债表里有、别处没提）—— 那是**正常**的：
    一笔债可以只在债表里出现一次。
    """
    text = LEDGER.read_text(encoding="utf-8")
    defined = set(_debt_rows(text))
    mentioned = set(_DEBT_MENTION.findall(text))
    missing = sorted(mentioned - defined, key=int)
    assert not missing, ("账本里点名了 D%s，但债表里没有这一行\n"
                         "⇒ 要么补上那条债，要么别点名它"
                         % ", D".join(missing))


def test_做完了的步必须留下做完回来改的指针() -> None:
    """⚠⚠ **这一步为什么重要**：账本的记账纪律是「每一步都写：做完要回来改哪一节」。

    ⚖ 缺了它 ⇒ 下一次做同类改动的人**不知道账本该跟着改哪儿**
    ⇒ 于是 §1.4 的现状 / §2 的结论等级 / §3 的债状态**三处开始各说各话**。

    ⚖ **只管标了 ✅ 的步**：还没做的步（尤其是「要拍板」的）本来就还没有「回来改」。

    ⚖ 2026-10-21 实测：11 个「第 N 步」里**只有 6 处**留了指针
    ⇒ 第 8/9/10 步**已经做完了**却没留 ⇒ 这条守卫当场把它们点出来。
    """
    text = LEDGER.read_text(encoding="utf-8")
    bad = []
    for title, body, _ in _step_sections(text):
        if "✅" not in title:
            continue
        if "做完回来改" in body:
            continue
        bad.append(title.strip())
    assert not bad, ("这些步已经标了 ✅，却没留下「📌 做完回来改」的指针\n"
                     "⇒ 接手的人不知道账本该跟着改哪一节：\n  " + "\n  ".join(bad))


def test_轮次账的编号不许重复() -> None:
    """⚠⚠ **§7 的轮次编号撞了 ⇒ 读者不知道哪一行是真的**。

    ⚖ 实测（2026-10-23）：第 26 轮那 7 行把编号写成 `㉞`（**`㉖` 当时整个空缺**）
    ⇒ 第 28 轮又用了 `㉞` ⇒ ⇒ **`㉞-1`…`㉞-4` 各出现两次**
    ⇒ 而**债编号有守卫、轮次编号没有** ⇒ 撞号能一路溜进提交。

    ⚖⚠ **为什么值得单列一条**：§7 的用途是「不用查 git 也能知道走过什么」
    ⇒ 编号是读者**定位某一轮**的锚 ⇒ 撞号 ⇒ 这条锚指到两行 ⇒ 等于没有。
    """
    text = LEDGER.read_text(encoding="utf-8")
    dupes = _dup_round_labels(text)
    assert not dupes, ("账本 §7 的轮次编号有重复（读者不知道哪一行是真的）：\n  "
                        + "\n  ".join(dupes))


# ── 变异自证（每条判据都要能被证伪） ───────────────────────────────

def test_变异_把债表的一格删掉必须变红() -> None:
    """⚗ 证明「列数」这条判据有牙齿（⚠ 删一个 `|` ⇒ 少一格 ⇒ 必须红）。"""
    text = LEDGER.read_text(encoding="utf-8")
    rows = _debt_rows(text)
    assert rows, "债表里一行都没找到 ⇒ 判据的空过自己"
    pid, line_no = sorted(rows.items(), key=lambda kv: int(kv[0]))[0]
    lines = text.splitlines()
    victim = lines[line_no - 1]
    broken_text = "\n".join(
        lines[:line_no - 1] + [victim.replace(" | ", " ", 1)] + lines[line_no:])
    broken = []
    for ln, header, rws in _tables(broken_text):
        want = len(_cells(header))
        for off, row in enumerate(rws):
            if len(_cells(row)) != want:
                broken.append(ln)
    assert broken, ("把 D%s 那行删掉一格之后，列数检查**竟然没报** ⇒ 它没有牙齿"
                    % pid)


def test_变异_造一条真重复的债必须变红() -> None:
    """⚗ 证明「债编号不重复」这条判据**有牙齿**。

    ⚖⚠ **2026-10-22 加**：这条判据原先**没有变异台** ⇒
    「它会不会其实是个恒真的摆设」没人知道 ⇒ ⇒ 本轮**收紧**它的正则时
    **必须**补上它，否则收紧可能顺手把它变成了摆设（那正是本轮最该防的事）。

    ⚖⚠ **判据与变异台共用 `_dup_debt_ids`** ⇒ 变异台证明的是**判据真的会红**。
    """
    text = LEDGER.read_text(encoding="utf-8")
    rows = _debt_rows(text)
    assert rows, "债表里一行都没找到 ⇒ 判据的空过自己"
    pid, line_no = sorted(rows.items(), key=lambda kv: int(kv[0]))[0]
    lines = text.splitlines()
    victim = lines[line_no - 1]
    # ⚖ 把那一行**原样再插一遍**（紧跟其后）⇒ 于是同一个编号出现两次
    broken_text = "\n".join(lines[:line_no] + [victim] + lines[line_no:])
    dupes = _dup_debt_ids(broken_text)
    assert dupes, ("造了一条真重复的债（D%s）却没被抓 ⇒ 这条判据没有牙齿" % pid)
    assert any(d.startswith("D%s " % pid) for d in dupes), (
        "抓到的重复不是 D%s ⇒ 变异台自己空过了：%r" % (pid, dupes))


def test_变异_造一条不存在的债必须变红() -> None:
    """⚗ 证明「点名了必须有那条债」这条判据有牙齿。"""
    text = LEDGER.read_text(encoding="utf-8")
    broken_text = text + "\n\n⚠ 临时补一句：D999 这笔债也要记得还。\n"
    defined = set(_debt_rows(broken_text))
    mentioned = set(_DEBT_MENTION.findall(broken_text))
    missing = mentioned - defined
    assert "999" in missing, "造了一条 D999 却没被抓 ⇒ 它没有牙齿"


def test_变异_拿掉做完回来改必须变红() -> None:
    """⚗ 证明「做完了的步必须留指针」这条判据有牙齿。

    ⚖⚠ **变异必须在正确的小节里动刀**（2026-10-22 修）：
    原来这条例子里改的是**账本里第一处**「做完回来改」⇒ 而那一处在
    §2.5 的**表格单元格里**（讲「谁在守着它」的那张表）⇒
    把它换成「回头再说」**动不到任何「第 N 步」小节** ⇒
    判据当然不报 ⇒ **变异台自己空过了**（它证明不了判据有牙齿）。
    ⇒ 现在改成：**先找一个标了 ✅ 且留了指针的小节** ⇒ **在那个小节里**删掉指针
    ⇒ 判据必须把**那个小节**点出来。
    """
    text = LEDGER.read_text(encoding="utf-8")
    lines = text.splitlines()
    target = None
    for title, body, start in _step_sections(text):
        if "✅" in title and "做完回来改" in body:
            target = (title.strip(), start)
            break
    assert target is not None, (
        "账本里没有一处「标了 ✅ 的步 + 留了『做完回来改』指针」⇒ 变异台的前提不成立")
    title, start = target
    hit = None
    for i in range(start, len(lines)):
        if lines[i].startswith("##"):
            break
        if "做完回来改" in lines[i]:
            hit = i
            break
    assert hit is not None, "那一小节里找不到指针行 ⇒ 变异台的前提不成立"
    lines[hit] = lines[hit].replace("做完回来改", "回头再说")
    broken_text = "\n".join(lines)
    bad = []
    for t, body, _ in _step_sections(broken_text):
        if "✅" in t and "做完回来改" not in body:
            bad.append(t.strip())
    assert bad, "拿掉一处指针之后竟然没报 ⇒ 它没有牙齿"
    assert title in bad, (
        "判据报出来的是 %r，**不是**被变异的那一节（%r）⇒ 变异台改错了地方"
        % (bad, title))


def test_变异_造一条重复的轮次编号必须变红() -> None:
    """⚗ 证明「轮次编号不重复」这条判据**有牙齿**。

    ⚖⚠ **判据与变异台共用 `_dup_round_labels`** ⇒ 变异台证明的是**判据真的会红**。
    ⇒ ⚠ 若这条判据没有变异台，它就可能只是个恒真的摆设（那正是本仓反复防的事）。
    """
    text = LEDGER.read_text(encoding="utf-8")
    rows = _round_rows(text)
    assert rows, "§7 一行轮次记录都没找到 ⇒ 变异台的前提不成立"
    label, line_no = rows[0]
    lines = text.splitlines()
    victim = lines[line_no - 1]
    # ⚖ 把那一行**原样再插一遍**（紧跟其后）⇒ 于是同一个轮次编号出现两次
    broken_text = "\n".join(lines[:line_no] + [victim] + lines[line_no:])
    dupes = _dup_round_labels(broken_text)
    assert dupes, ("造了一条重复的轮次编号（%s）却没被抓 ⇒ 这条判据没有牙齿" % label)
    assert any(label in d for d in dupes), (
        "抓到的重复不是 %s ⇒ 变异台自己空过了：%r" % (label, dupes))
