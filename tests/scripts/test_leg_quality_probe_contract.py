# -*- coding: utf-8 -*-
"""`scripts/probes/probe_leg_quality.py` 的**量具契约**（第四十三轮加）。

## 为什么要有这个文件

⚖⚠⚠⚠ **本轮踩到的坑（2026-10-23 实测）**：

第四十二轮之后，第四十三轮在**真库 + 真向量腿**上重跑那条探针
⇒ ⇒ 输出里有一行

    vector 共 150 块：能直接读（body）122 = 81.3% ｜ … ｜ 残片（debris）25 = 16.7%

⇒ ⇒ **看着像「向量腿又被碎片污染了，修复没生效」**
⇒ ⇒ **而这是错的** ⇒ ⇒ 同一份输出的**逐查询那 4 列**里写着

    向量腿 块/可读/**不可引**/异文  ⇒  **不可引 = 0**

⇒⇒ **根因**：这条探针**算了两把尺子**，却**只汇总了其中一把**：

| 尺子 | 是什么 | 谁在用 |
|---|---|---|
| `classify_chunk` ⇒ `KIND_BODY` | **分类事实**（这段文字属于哪一类） | 探针的「能直接读」 |
| `is_unquotable` | **产品的那把尺子**（能不能直接引用） | 面板那一行 · 聊天腿 |

⚖ **账本自己写过这句话**：「**「分类」≠「能不能被引用」**（这两件事本轮才被分开）」
⇒ ⇒ 所以「81.3% 能直接读」**不能**回答目标那句
⇒ ⇒ 回答目标那句的是**「不可引」** ⇒ ⇒ 而它**恰恰没被汇总**。

⚠⚠ **这不是「假绿灯」**（那族是说「报了好消息其实没量」）
⇒ ⇒ 这是它的**镜像**：**「报了坏消息，其实是另一把尺子」**
⇒ ⇒ 同样害人 ⇒ ⇒ 同样要治。

## 本文件盯的三件事

1. 探针**必须**用产品那把尺子 `is_unquotable`（不许自己另写一个「不可读」判定）
2. 探针**必须**汇总报「不可引」（不许只逐查询印、汇总里没有）
3. 探针**必须**支持 `--json-out`（⇒ 那些数能被机器读、能进账本）

## 为什么第 2 条要单独钉

⚖⚠ **因为它是可以「悄悄退化」的**：把汇总里那一行删掉，
探针**照跑、照出一堆数**、**别的判据全绿** ⇒ ⇒ 下一个读输出的人
（人或会话）**照样会被误导** ⇒ ⇒ 那正是本轮发生的事。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PROBE = ROOT / "scripts" / "probes" / "probe_leg_quality.py"


def _src() -> str:
    return PROBE.read_text(encoding="utf-8")


def _tree() -> ast.Module:
    return ast.parse(_src())


def _called_names(tree: ast.Module) -> set:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                out.add(f.id)
            elif isinstance(f, ast.Attribute):
                out.add(f.attr)
    return out


def test_探针必须用产品那把尺子_is_unquotable() -> None:
    """⚖ 「能不能直接引用」= `core.chunk_quality.is_unquotable`（**全仓唯一一份**）。

    ⚠ 不许探针自己写一个「不可读」判定 ⇒ ⇒ 抄一份必然漂
    ⇒ ⇒ 面板那一行与聊天腿用的就是它 ⇒ ⇒ 探针也必须用同一把。
    """
    called = _called_names(_tree())
    assert "is_unquotable" in called, (
        "探针没有调用 `is_unquotable` ⇒ ⇒ 它算的「不可引」不是产品那把尺子")


def test_探针必须用仓里唯一那份分类器() -> None:
    """⚖ 分类用 `core.chunk_quality.classify_chunk`（**全仓唯一一份**）。"""
    called = _called_names(_tree())
    assert "classify_chunk" in called, "探针没有调用 `classify_chunk`"


def test_探针必须把两把尺子都汇总出来() -> None:
    """⚖⚠ **本轮最贵的一条**：汇总里**必须**有「不可引」。

    ⚠⚠ **只逐查询印、汇总里没有** ⇒ ⇒ 读汇总的人（人或会话）
    **看不到**产品的判决 ⇒ ⇒ **只看到「能直接读 81.3%」**
    ⇒ ⇒ 本轮就是这么被误导的 ⇒ ⇒ 所以这条必须钉死。

    ⚖ 判法：探针必须有一个**纯函数** `summarize(...)`
    ⇒ ⇒ 判据能**直接调它**（不许只搜字符串 ⇒ 注释满足不了）
    ⇒ ⇒ 且它的返回值里**必须**有「不可引」那一项。
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts.probes import probe_leg_quality as P  # noqa: PLC0415

    assert hasattr(P, "summarize"), (
        "探针没有 `summarize()` 这个纯函数 ⇒ ⇒ 汇总没法被机器读 ⇒ "
        "也没法被本判据盯住")
    got = P.summarize({
        "vector": {"blocks": 10, "body": 8, "unquotable": 0, "distinct": 10},
        "fts": {"blocks": 10, "body": 10, "unquotable": 0, "distinct": 10},
    })
    for leg in ("vector", "fts"):
        assert leg in got, got
        assert "unquotable" in got[leg], (
            "汇总里没有「不可引」⇒ ⇒ 读汇总的人看不到产品那把尺子 ⇒ "
            "会被分类口径误导（本轮真的被误导过）：%s" % got)
        assert "body" in got[leg], got


def test_探针必须能落成json() -> None:
    """⚖ 那些数**必须能进账本** ⇒ ⇒ 得能被机器读 ⇒ ⇒ 支持 `--json-out`。

    ⚖ 账本 §2.0 的规矩：「**只写「见探针」等于没写**」
    ⇒ ⇒ 数字要能被别人**重算** ⇒ ⇒ 先得能被机器读出来。
    """
    called = _called_names(_tree())
    assert "json" in called or "json-out" in _src(), (
        "探针不支持 `--json-out` ⇒ ⇒ 那些数只能靠人读输出抄 ⇒ "
        "抄错就没人发现")
    assert "--json-out" in _src(), "探针没有 `--json-out` 选项"


@pytest.mark.parametrize("word", ["不可引", "分类", "判决"])
def test_输出的读法必须讲清两把尺子的区别(word: str) -> None:
    """⚖ 输出的**最后一段**（怎么读）**必须**讲清「分类 ≠ 判决」。

    ⚖ 账本原话：「**「分类」≠「能不能被引用」**（这两件事本轮才被分开）」
    ⇒ ⇒ 探针的 docstring 与结尾提示**必须**带这句 ⇒ ⇒ 否则每个读它的人
    都要重新踩一遍本轮这个坑。
    """
    s = _src()
    assert word in s, "探针的说明里没有「%s」⇒ ⇒ 读的人分不清两把尺子" % word
