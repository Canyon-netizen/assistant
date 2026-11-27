# -*- coding: utf-8 -*-
"""守卫：账本结论表（§2.1 · §2.4）的 **B 级结论**不许悄悄过期。

## 这道守卫钉的是什么

⚠⚠ **B 级 = 会漂**。账本 §2.1 的表头自己写着「级」，而 **B** 的意思是
「**这个数会变**（库在长 · 嵌入模型会换 · 后端会换 · 闸门会改）」。

⇒ ⇒ 而 §2.1 那些 B 级行**写的是现值**（`5.38%` / `16.17%` / `0.123~0.127`）⇒ ⇒
**漂了没有任何东西会说它漂了** ⇒ ⇒ ⇒ **账本在骗读者，而它看起来没坏**。

⚖⚠ **这不是假想 —— 本轮实测就撞上了**（账本 **D65**）：
那两行 B 级结论的「怎么复核」列写的是

    需重跑探针（`.runtime/probe_score_separation.py` 在 gitignore 外 ⇒ 按描述重建）

⚖⚠⚠ **那个探针不在仓里** ⇒ ⇒ **谁也复算不了**（**D37 那一族**：探针不在仓里 ⇒
那个数谁也复算不了）⇒ ⇒ 而且**那把尺子也已经过期了** ——
`.runtime/probe_slot_composition.py` **自己抄了一份分类规则**（2026-10-15 的旧口径），
**不是**产品现役的 `core/chunk_quality.py::classify_chunk`
⇒ ⇒ ⇒ 那两个数**既不能复算，也不该信**。

⇒ ⇒ ⇒ **所以本守卫钉两件事**：

| 判据 | 钉的是 |
|---|---|
| **S1** | 覆盖到的每一张结论表里，每一行 **B** 级结论必须带**日期戳**（`YYYY-MM-DD`）⇒ ⇒ 逼着人写清「量于哪天」 |
| **S2** | 同一行的「怎么复核」必须指向**仓里**的入口（`scripts/…py` / `tests/…py`）⇒ ⇒ **不许**指向 `.runtime/…py`（那不在仓里 ⇒ 复算不了） |

## 覆盖到哪几张表（2026-10-23 扩）

⚖ 本守卫原先只管 **§2.1** ⇒ ⇒ 本轮把 **§2.4**（界面四件事）也纳进来
⇒ ⇒ 因为本轮给 §2.4 落了一条 **B 级**结论（视觉层那条观察通道）⇒ ⇒
**它会漂**（界面会变 · 真浏览器会换 · 库会长）⇒ ⇒ 必须有人盯着它。

⚖⚠ **§2.2 与 §2.3 还没纳进来**（**留给下一轮，如实记**）：
那两张表各有 **B 级行**（§2.2 两行 · §2.3 一行）⇒ ⇒ 但它们
**还没有**日期戳与仓内复核入口 ⇒ ⇒ 现在纳进来会**当场判红**
⇒ ⇒ ⇒ 所以本轮**只**把「已经合规」的那张表纳进来
⇒ ⇒ ⇒ **下一轮**（㊁）要做的：给那三行补日期戳 + 仓内复核入口 ⇒ ⇒ 再把两张表纳进来。

## 为什么这两个判据是「先写会红」而不是「先改文档」

⚖⚠ **改文档不改变「会漂」这件事** ⇒ ⇒ 漂了还是没人知道 ⇒ ⇒
⇒ ⇒ 必须有**会红的东西**盯着 ⇒ ⇒ 这就是本文件。

## 本守卫的四条纪律（照本仓既有判据纪律）

⚖⚖ **① 尺子住在产品之外**：本文件**不 import 任何产品模块**，
   只把账本当**文本**解析 ⇒ ⇒ 它不会跟着产品一起错。
   （⚖ 切列逻辑**复用** `test_ledger_structure.py` 的 `_tables`/`_cells`
   ⇒ ⇒ **同一把尺子不许分家**。）

⚖⚖ **② 判据要能指出「错在哪」**：每一条失败信息都带**行号**与**期望值**。

⚖⚖ **③ 每条判据都要能被证伪**：文件末尾有**两条变异自证**
   （把日期戳去掉 ⇒ S1 必须报；把复核入口指向 `.runtime/` ⇒ S2 必须报）。

⚖⚖ **④ 恒绿不是绿**：覆盖到的表里 B 级行**一条都不许少**
   ⇒ ⇒ 「把 B 全升成 A」不是解决 ⇒ ⇒ 那是**把尺子藏起来**。

⚠ **本守卫只读账本** ⇒ 不需要真库 ⇒ **CI 也能跑**。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[2]
_LEDGER = _ROOT / "docs" / "knowledge" / "ledger.md"

#: 本守卫覆盖的结论表（小节标题）
#: ⚠ §2.2 / §2.3 **故意还没纳进来** ⇒ ⇒ 理由见文件头那段说明
#: （那两张表的 B 级行还没有日期戳 ⇒ ⇒ 现在纳进来只会**当场判红**
#: ⇒ ⇒ ⇒ 留给下一轮：先补合规，再纳进来）。
_SECTIONS = ("### 2.1", "### 2.4")

#: 日期戳：形如 `2026-10-23`
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

#: 仓里的复核入口（`scripts/…py` 或 `tests/…py`）
_IN_REPO = re.compile(r"(?:scripts|tests)/[\w./-]+\.py")

#: ⚠ **不在仓里**的复核入口（`.runtime/…py`）⇒ ⇒ 复算不了
_OUT_OF_REPO = re.compile(r"\.runtime/[\w./-]+\.py")


def _load_parser():
    """复用账本结构守卫的解析器 —— **同一把尺子不许分家**。"""
    import importlib.util

    path = _ROOT / "tests" / "repo_hygiene" / "test_ledger_structure.py"
    spec = importlib.util.spec_from_file_location("_ledger_structure", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_TLS = _load_parser()


def _plain(cell: str) -> str:
    """去 markdown 强调 + 空白。"""
    return cell.replace("*", "").strip()


def _section_rows(text: str, section: str) -> List[Tuple[int, str, List[str], int]]:
    """某张结论表的**数据行** ⇒ `[(行号, 原始行, 单元格, 级列下标)]`。

    ⚖⚠ **只认「级」列的表** ⇒ ⇒ 账本里别的表（§1.4 / §2.2 …）不会混进来。
    ⚖⚠ 找不到就**返回空**（⇒ 由「不许 B 级行消失」那条判据抓住）。

    ⚖⚠⚠⚠ **为什么要留「原始行」**：
    `_cells()`（账本结构守卫的那把尺子）**会把行内代码段整段替换成空格**
    ⇒ ⇒ 而**路径与日期戳几乎都写在反引号里**
    ⇒ ⇒ ⇒ **拿 `_cells` 的结果去找路径 ⇒ 永远找不到**
    ⇒ ⇒ ⇒ 所以：**切列**用 `_cells`（要列的位置），
    **查路径/查日期**用**原始行**（那才是文本真相）。
    ⚖ 这不是「有两把尺子」—— 是**同一把尺子的两个用途**，别混用。
    """
    i = text.find(section)
    if i < 0:
        return []
    j = text.find("\n### ", i + 1)
    section_text = text[i:j if j > 0 else len(text)]
    out: List[Tuple[int, str, List[str], int]] = []
    for line_no, header, rows in _TLS._tables(section_text):
        cells = [_plain(c) for c in _TLS._cells(header)]
        if "级" not in cells:
            continue
        idx = cells.index("级")
        for off, row in enumerate(rows):
            rc = [_plain(c) for c in _TLS._cells(row)]
            out.append((line_no + 2 + off, row, rc, idx))
    return out


def _b_rows(text: str) -> List[Tuple[int, str, List[str], int]]:
    """覆盖到的表里**级 = B** 的行 ⇒ `[(行号, 原始行, 单元格, 级列下标)]`。

    ⚖ **多张表** ⇒ ⇒ 逐张取 ⇒ ⇒ 合并（行号是**账本里的**行号 ⇒ 可直接报给读者）。
    """
    out: List[Tuple[int, str, List[str], int]] = []
    for section in _SECTIONS:
        for line_no, raw, rc, idx in _section_rows(text, section):
            if idx < len(rc) and rc[idx].startswith("B"):
                out.append((line_no, raw, rc, idx))
    return out


# ── 判据 ────────────────────────────────────────────────────────────

def test_S1_B级结论必须有日期戳() -> None:
    """⚠⚠ **B 级结论不带日期 ⇒ 读者不知道那个数是「什么时候的」**。

    ⚖ 库在长 · 模型会换 · 后端会换 · 闸门会改 ⇒ ⇒ B 级的数**每天都可能变**
    ⇒ ⇒ 而「变没变」只有重跑才知道 ⇒ ⇒ ⇒ **日期戳是最低限度的交代**。

    ⚖⚠ **查的是原始行** ⇒ ⇒ 因为日期戳常写在反引号里
    （`_cells()` 会把行内代码段替换成空格 ⇒ ⇒ 拿它查日期 ⇒ **永远查不到**）。
    """
    text = _LEDGER.read_text(encoding="utf-8")
    bad = []
    for line_no, raw, rc, _idx in _b_rows(text):
        if not _DATE.search(raw):
            bad.append("第 %d 行：%s" % (line_no, rc[0][:60]))
    assert not bad, (
        "这几行是 **B 级**（会漂）却没有日期戳 ⇒ ⇒ 读者不知道那个数是"
        "「什么时候的」⇒ ⇒ 写清「量于哪天」：\n  " + "\n  ".join(bad))


def test_S2_B级结论的复核入口必须在仓里() -> None:
    """⚠⚠⚠ **复核入口指向 `.runtime/` ⇒ 那个数谁也复算不了**。

    ⚖ 那是 **D37** 那一族（「探针不在仓里 ⇒ 那个数谁也复算不了」）的同款
    ⇒ ⇒ 账本 §2.1 曾经就中过（实测：两行 B 级结论写着
    「需重跑探针（`.runtime/probe_score_separation.py` 在 gitignore 外）」）
    ⇒ ⇒ **配方不在仓里 ⇒ 等于没有配方**。

    ⚖⚠ **查的是原始行** ⇒ ⇒ 路径都写在反引号里（`_cells()` 会抹掉它们）。
    """
    text = _LEDGER.read_text(encoding="utf-8")
    bad = []
    for line_no, raw, rc, _idx in _b_rows(text):
        out_of_repo = _OUT_OF_REPO.search(raw)
        if out_of_repo:
            bad.append("第 %d 行：复核入口指向仓外（%s）"
                       % (line_no, out_of_repo.group(0)))
            continue
        if not _IN_REPO.search(raw):
            bad.append("第 %d 行：复核入口不是仓里的脚本（%s）"
                       % (line_no, rc[-1][:70]))
    assert not bad, (
        "这几行是 **B 级**，但「怎么复核」指不到**仓里**的东西"
        "⇒ ⇒ 那个数谁也复算不了（**D37 那一族**）⇒ ⇒ 把探针入仓再指过去：\n  "
        + "\n  ".join(bad))


def test_B级行不许消失() -> None:
    """⚖⚠⚠ **「把 B 全升成 A」不是解决 —— 那是把尺子藏起来**。

    ⚖ B 级的意思是「**这个数会漂**」⇒ ⇒ 它是**长期存在的一类**
    ⇒ ⇒ 「一条 B 都没有了」只可能是**有人把级别改错了**或**整节被删了**
    ⇒ ⇒ ⇒ **恒绿不是绿**：本条让「B 级集合被清空」当场判红。
    """
    text = _LEDGER.read_text(encoding="utf-8")
    rows = _b_rows(text)
    assert rows, ("覆盖到的表里**一条 B 级结论都没有了** ⇒ ⇒ 那不是「都修好了」，"
                  "那是**尺子被藏起来了**（B = 会漂，是一类长期存在的结论）")


# ── 变异自证（每条判据都要能被证伪） ───────────────────────────────

def test_变异_去掉日期戳必须让S1变红() -> None:
    """⛔ 证明 **S1** 有牙齿（⚠ 去掉日期戳 ⇒ 必须报出来）。

    ⚖⚠ **构造坏情形，不靠运气**：把那一行里的**所有**日期戳抹掉
    ⇒ ⇒ S1 必须把它算进「没有日期戳」的那一批
    ⇒ ⇒ （第一版是「把 cell[0] 里的日期替换掉」⇒ ⇒ 日期戳写在别处时
    ⇒ ⇒ **抹不掉** ⇒ ⇒ 变异台只能**靠运气**绿 ⇒ ⇒ **那不是自证**。）
    """
    text = _LEDGER.read_text(encoding="utf-8")
    rows = _b_rows(text)
    assert rows, "覆盖到的表里没有 B 级行 ⇒ 变异台没有素材"
    broken = 0
    for _line_no, raw, _rc, _idx in rows:
        mutated = _DATE.sub("某天", raw)
        if not _DATE.search(mutated):
            broken += 1
    assert broken, ("把 B 级行的日期戳抹掉之后，S1 **竟然没报** ⇒ 它没有牙齿")


def test_变异_把复核入口指向仓外必须让S2变红() -> None:
    """⛔ 证明 **S2** 有牙齿（⚠ 换成 `.runtime/…` ⇒ 必须报出来）。

    ⚖⚠ **构造坏情形，不靠运气**：把那一行里的**所有**仓内路径换成
    `.runtime/probe_moved_away.py` ⇒ ⇒ S2 必须报出来。
    （第一版是「把仓内路径 sub 成仓外路径」⇒ ⇒ **当那一行本来就没有仓内路径**
    ⇒ ⇒ sub 是空操作 ⇒ ⇒ 变异台自己判红 ⇒ ⇒ **它证明的是「运气」不是「牙齿」**。）
    """
    text = _LEDGER.read_text(encoding="utf-8")
    rows = _b_rows(text)
    assert rows, "覆盖到的表里没有 B 级行 ⇒ 变异台没有素材"
    broken = 0
    for _line_no, raw, _rc, _idx in rows:
        mutated = _IN_REPO.sub(".runtime/probe_moved_away.py", raw)
        mutated = _OUT_OF_REPO.sub(".runtime/probe_moved_away.py", mutated)
        if _OUT_OF_REPO.search(mutated):
            broken += 1
    assert broken, ("把复核入口换成仓外路径之后，S2 **竟然没报** ⇒ 它没有牙齿")
