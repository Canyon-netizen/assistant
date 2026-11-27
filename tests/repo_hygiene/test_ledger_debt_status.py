# -*- coding: utf-8 -*-
"""守卫：账本里每笔债的**状态**必须机器可判定。

## 这道守卫钉的是什么

⚠⚠ 第三十四轮那道「登记表的债号不许指向已还的债」
（`tests/repo_hygiene/test_known_red_debt_refs.py`）**只认债表标题格里
`✅ **已还` 这一个写法** ⇒ ⇒ 而「已还」的标记在本仓散在**三个地方**：

| 标记写在哪儿 | 条数 | 例子 |
|---|---:|---|
| 债表**标题格**（第 2 格） | 11 | **D3** · **D4** · **D13** · **D16** · **D26** · **D27** · **D41** · **D42** · **D44** · **D48** · **D50** |
| **别的格子**（量级 / 根因 / 处方…） | 12 | **D1** · **D2** · **D19** · **D20** · **D21** · **D22** · **D25** · **D31** · **D43** · **D44** · **D45** · **D50** |
| **完全没有标记** | 31 | **D5** · **D7** · **D8** · **D10** … |

⚖ **口径**：52 条债 = 21 条有标记 + 31 条没有；21 条有标记的里
   11 条在标题格、12 条在别的格子，而 **D44** 与 **D50** **两处都有** ⇒ ⇒ 11 + 12 − 2 = 21 ✓

⇒ ⇒ **散文扫描不可靠** ⇒ ⇒ 「这条债还了没有」**机器判不了**
⇒ ⇒ 下一个会话只能**人读** ⇒ ⇒ 而人读 52 行长表格必漏。

⚠⚠ **代价已经付过一次**：第三十四轮那道守卫只认**标题格** ⇒
   21 笔「已了结」的债里它**只认出 9 笔** ⇒ ⇒ **漏了 12 笔**
   （含 1 笔**已作废**）⇒ ⇒ 详见账本 §6.22。

## 这道守卫怎么解决

**状态列** = 账本 §3.1 / §3.2 / §3.3 三张债表里，**紧跟「债」列**的那一列
⇒ 它的取值域是**闭集**：`已还` · `已还一半` · `还欠着` · `已作废`
⇒ ⇒ 「还欠着 N 条债」从此**可数**。

## 四条判据

| 判据 | 钉的是 |
|---|---|
| **S1** | 每张债表都有**唯一**的「状态」列，且它在**约定位置**（紧跟「债」列） |
| **S2** | 每条债**都有**状态（**含孤儿行** —— 不在任何表里的债行） |
| **S3** | 状态的取值**在闭集里** |
| **S4** | 散文里的状态**声明**不许跟状态列打架 |

⚖ **S4 是单向的**：散文里**没有**声明的债，S4 不管它
⇒ ⇒ **状态列是唯一的机器可读真相**；散文只做**宽松**的交叉校验。
⚠⚠ **这条判据查不出「谎报已还」** —— 那只有真库 / 真代码能说（账本 §2.0 的老规矩）。

⚖⚖ **四份判据、四个变异台**：每条判据都要有一条对应的变异
⇒ ⇒ 「有一条守卫」与「它有牙齿」是两件事（§2.0）。

## 与既有守卫的关系

⚖ **同一把尺子不许分家**：本文件**复用**账本结构守卫的解析器
（`test_ledger_structure.py` 的 `_cells` / `_tables` / `_debt_rows` /
`_status_map` / `_normalize_status`）⇒ ⇒ 债表的切列逻辑只有**一份**
⇒ ⇒ 不会「账本说 7 列、判据说 6 列」。

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_ledger_debt_status.py -q
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs" / "knowledge" / "ledger.md"


def _load_ledger_parser():
    """复用账本结构守卫的解析器 —— **同一把尺子不许分家**。"""
    path = ROOT / "tests" / "repo_hygiene" / "test_ledger_structure.py"
    spec = importlib.util.spec_from_file_location("_ledger_structure", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TLS = _load_ledger_parser()

_STATUS_VALUES = TLS._STATUS_VALUES
_STATUS_COLUMN_INDEX = TLS._STATUS_COLUMN_INDEX

#: 散文里**表示状态**的规范写法 —— **必须是加粗的**（`**已还`）。
#:
#: ⚖ **为什么要求加粗**：账本正文里到处是「已作废」「已还清」这类**普通词**
#:    （例如 **D34** 那行说「旧数**已作废**」⇒ 指的是**那些数**，不是那笔债）
#:    ⇒ ⇒ 只有**加粗**的才算**状态声明** ⇒ ⇒ 散文里的普通词不会误伤。
#:
#: ⚖ **为什么排除「已还 2/3」这种**：**D20** 那行写着 `⚖✅ **已还 2/3**`
#:    ⇒ 那是**子项**的进度，不是**整笔债**的状态 ⇒ ⇒ 后面跟数字/汉字/空格的一律不算。
_STATUS_CLAIM = re.compile(r"\*\*(已还一半|已还|还欠着|已作废)(?![0-9A-Za-z一-鿿\s])")


# ── 装置 ────────────────────────────────────────────────────────────

def _ledger_text() -> str:
    return LEDGER.read_text(encoding="utf-8")


def _row_text(text: str, num: str) -> str:
    """债号 → 它那一行的原文（找不到 ⇒ 空串）。"""
    ln = TLS._debt_rows(text).get(num)
    if ln is None:
        return ""
    return text.splitlines()[ln - 1]


# ── 四条检查（写成纯函数，好让变异台直接调用）────────────────────────

def _check_status_column(text: str) -> List[str]:
    """S1：每张债表都有**唯一**的「状态」列，且位置是紧跟「债」列。"""
    bad = []
    tables = TLS._debt_tables(text)
    if not tables:
        return ["账本里**一张债表都没找到** ⇒ 这道判据自己空过了"]
    for line_no, header_cells, _rows in tables:
        idx = TLS._status_index(header_cells)
        if idx is None:
            bad.append("第 %d 行那张债表**没有「状态」列**（表头是：%s）"
                       % (line_no, " | ".join(header_cells)))
        elif idx != _STATUS_COLUMN_INDEX:
            bad.append("第 %d 行那张债表的「状态」列在第 %d 格，约定是第 %d 格（紧跟「债」列）"
                       % (line_no, idx + 1, _STATUS_COLUMN_INDEX + 1))
    return bad


def _check_every_debt_has_status(text: str) -> List[str]:
    """S2：每条债都有状态 —— **孤儿行也算**。"""
    bad = []
    status_map = TLS._status_map(text)
    if not status_map:
        return ["账本里**一条债行都没找到** ⇒ 这道判据自己空过了"]
    for num in sorted(status_map, key=int):
        table_line, raw = status_map[num]
        if raw is not None and raw.strip():
            continue
        if table_line is None:
            bad.append("D%s 是**孤儿行** —— 它不在任何一张债表里 ⇒ 连状态列都够不着"
                       % num)
        else:
            bad.append("D%s 的状态是**空的**（它所在的是第 %d 行那张债表）"
                       % (num, table_line))
    return bad


def _check_status_values(text: str) -> List[str]:
    """S3：状态的取值都在闭集里。"""
    bad = []
    for num, (_table_line, raw) in sorted(
            TLS._status_map(text).items(), key=lambda kv: int(kv[0])):
        if raw is None or not raw.strip():
            continue            # 「没有状态」由 S2 管
        if TLS._normalize_status(raw) is None:
            bad.append("D%s 的状态 %r **不在闭集**里（合法值：%s）"
                       % (num, raw, " · ".join(_STATUS_VALUES)))
    return bad


def _check_prose_agrees(text: str) -> List[str]:
    """S4：散文里的状态**声明**不许跟状态列打架。"""
    bad = []
    for num, (_table_line, raw) in sorted(
            TLS._status_map(text).items(), key=lambda kv: int(kv[0])):
        want = TLS._normalize_status(raw)
        if want is None:
            continue            # 没有状态可比 ⇒ 由 S2 / S3 管
        claims: Set[str] = set(_STATUS_CLAIM.findall(_row_text(text, num)))
        wrong = claims - {want}
        if wrong:
            bad.append("D%s 状态列写的是「%s」，而散文里声明的是「%s」"
                       % (num, want, " · ".join(sorted(wrong))))
    return bad


# ── 判据 ────────────────────────────────────────────────────────────

def test_每张债表都要有状态列():
    bad = _check_status_column(_ledger_text())
    assert not bad, (
        "债表没有「状态」列 ⇒ ⇒ 「这条债还了没有」机器判不了 ⇒ ⇒ "
        "下一个会话只能人读 52 行长表格（必漏）：\n"
        + "\n".join("  · " + b for b in bad)
    )


def test_每条债都要有状态():
    bad = _check_every_debt_has_status(_ledger_text())
    assert not bad, (
        "这些债**没有状态**（要么格子空着，要么它压根不在表里）：\n"
        + "\n".join("  · " + b for b in bad)
    )


def test_状态的取值必须在闭集里():
    bad = _check_status_values(_ledger_text())
    assert not bad, (
        "状态列的取值不在闭集里 ⇒ ⇒ 「还欠着 N 条」这个数不可信：\n"
        + "\n".join("  · " + b for b in bad)
    )


def test_散文里的状态声明不许跟状态列打架():
    bad = _check_prose_agrees(_ledger_text())
    assert not bad, (
        "散文里的状态声明跟状态列不一致 ⇒ ⇒ 两处真相源 ⇒ "
        "读者按散文读、按列数，会得到两个答案：\n"
        + "\n".join("  · " + b for b in bad)
    )


# ── 变异自证：每条判据都要能被证伪 ──────────────────────────────────

#: 变异台用的**合成账本**（不是真账本）。
#:
#: ⚠⚠ **为什么不用真账本做变异台**：真账本在状态列落地**之前**没有那一列
#: ⇒ ⇒ 拿它做变异（「把状态列删掉」）会**什么也没变**
#: ⇒ ⇒ 变异台会**空过自己**（看起来绿，其实什么都没证明）。
#: ⇒ ⇒ 所以这里用一份**最小合成账本** ⇒ 变异永远有东西可改。
_SYNTH_LEDGER = """| # | 债 | 状态 | 量级 |
|---|---|---|---|
| **D1** | 某笔债 | ✅ 已还 | 3 |
| **D2** | 另一笔债 | ⚠ 还欠着 | 5 |
"""


def test_变异自证_状态列被删掉必须判红():
    """把状态列整列删掉 ⇒ S1 必须报。"""
    broken = "\n".join(
        ln for ln in _SYNTH_LEDGER.splitlines() if "状态" not in ln) + "\n"
    assert broken != _SYNTH_LEDGER, "没改成 ⇒ 变异没生效"
    bad = _check_status_column(broken)
    assert bad, "⚠⚠ 状态列被删了，S1 却没抓住 ⇒ 它没有牙齿"


def test_变异自证_某条债的状态空着必须判红():
    """把一条债的状态格清空 ⇒ S2 必须报。"""
    broken = _SYNTH_LEDGER.replace("| ⚠ 还欠着 |", "|  |")
    assert broken != _SYNTH_LEDGER, "没改成 ⇒ 变异没生效"
    bad = _check_every_debt_has_status(broken)
    assert bad, "⚠⚠ 状态格空了，S2 却没抓住 ⇒ 它没有牙齿"


def test_变异自证_状态写成闭集外的词必须判红():
    """状态写成「已还啦」这种 ⇒ S3 必须报。"""
    broken = _SYNTH_LEDGER.replace("| ⚠ 还欠着 |", "| 已还啦 |")
    assert broken != _SYNTH_LEDGER, "没改成 ⇒ 变异没生效"
    bad = _check_status_values(broken)
    assert bad, "⚠⚠ 状态写成闭集外的词，S3 却没抓住 ⇒ 它没有牙齿"


def test_变异自证_散文跟状态列打架必须判红():
    """散文声明「已还」、状态列写「还欠着」⇒ S4 必须报。"""
    broken = _SYNTH_LEDGER.replace(
        "| **D2** | 另一笔债 | ⚠ 还欠着 | 5 |",
        "| **D2** | 另一笔债 ✅ **已还** | ⚠ 还欠着 | 5 |")
    assert broken != _SYNTH_LEDGER, "没改成 ⇒ 变异没生效"
    bad = _check_prose_agrees(broken)
    assert bad, "⚠⚠ 散文与状态列打架，S4 却没抓住 ⇒ 它没有牙齿"


def test_变异自证_孤儿债行必须被抓出来():
    """一条**不在表里**的债行（被空行切出表格）⇒ S2 必须报。"""
    broken = _SYNTH_LEDGER + "\n| **D3** | 孤儿债 | 已还 | 7 |\n"
    bad = _check_every_debt_has_status(broken)
    assert bad, "⚠⚠ 孤儿债行没被抓出来，S2 却没报 ⇒ 它没有牙齿"
    assert any("孤儿" in b for b in bad), (
        "报出来的不是「孤儿行」⇒ 变异台自己空过了：%r" % bad)
