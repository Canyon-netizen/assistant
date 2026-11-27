# -*- coding: utf-8 -*-
"""`scripts/probe_readable_exposure.py` 的**量具契约**（第四十三轮加）。

## 为什么要有这个文件

⚖⚠⚠ **D34 结清要靠它**：账本 §6.29 那一轮开的债是
「§6.11 那些数是在**旧闸门**下测的 ⇒ 已作废 ⇒ 必须重测」
⇒ ⇒ 而重测的收据就是这个探针产的 ⇒ ⇒ **量具坏了 ⇒ 收据就是假的**。

⚖⚠⚠ **本轮实测抓到的量具缺陷（两条，都是「报得像全局、其实不是」）**：

### ① `semantic_status` 只记了**最后一条**查询

    ⚖ 原来的写法：循环里 `legs_seen = {...}` ⇒ 每条查询**覆盖**上一次
    ⇒ ⇒ 收据里写着 `"dropped_unreadable": 2`
    ⇒ ⇒ 而那个 2 **只是最后一条查询**的数
    ⇒ ⇒ 读的人会当成 15 条的合计 ⇒ ⇒ 那是一条**口径撒谎**
    ⇒ ⇒ （三档收据里那个 2 一模一样 ⇒ 那就是证据：它根本没在累加）

### ② 收据**不记查询集**

    ⚖ 原来只记 `db` / `top_k` / `per_query`
    ⇒ ⇒ 但**用的是哪批查询**只存在于源码的一个常量里
    ⇒ ⇒ 收据离开源码就**没法复算** ⇒ ⇒ 账本 §2.0 的「可复核」就断了

⇒ ⇒ 所以本文件盯的是**量具的契约**，不是「检索质量好不好」。

## 本文件盯的五件事

1. 默认跑**唯一那一份**查询集（15 条）⇒ 不许另抄
2. 收据必须**记查询集**（口径随收据走）
3. `semantic_status` 必须**累计**（不许只留最后一条）⇒ **纯函数**可被直接调
4. 判决口径必须用产品的 `is_unquotable`（不许自己写一个「不可读」）
5. **量不到写 `null` 不写 0**（`display_surface_measurable=false` 时）
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PROBE = ROOT / "scripts" / "probe_readable_exposure.py"


def _mod():
    sys.path.insert(0, str(ROOT / "scripts"))
    import probe_readable_exposure as P  # noqa: PLC0415

    return P


def _src() -> str:
    return PROBE.read_text(encoding="utf-8")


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


# ─────────── ① 默认跑唯一那一份 ───────────

def test_默认查询数必须等于唯一那一份() -> None:
    """⚖ D34 的处方写的是「真库 · **15 条** · top_k=10/30/48」。

    ⚖⚠ 原来的默认是 **6 条**（`probe_readable_exposure.py` 自带的一套）
    ⇒ ⇒ 跑出来的数**不是**处方要的那个数 ⇒ ⇒ 处方等于没兑现。
    """
    from scripts.probe_queries import PROBE_QUERIES  # noqa: PLC0415

    P = _mod()
    assert hasattr(P, "DEFAULT_QUERIES"), (
        "探针没有 `DEFAULT_QUERIES` ⇒ ⇒ 默认跑哪几条无从知道")
    assert list(P.DEFAULT_QUERIES) == list(PROBE_QUERIES), (
        "探针的默认查询集不是唯一那一份 ⇒ ⇒ 跑出来的数对不上账本")


# ─────────── ② 收据必须记口径 ───────────

def test_收据必须记查询集() -> None:
    """⚖ 收据离开源码就要能复算 ⇒ ⇒ 得记「用的是哪批查询」。"""
    P = _mod()
    payload = P.build_payload(
        db="memory_store/papers.db", top_k=10, paper_scope="",
        legs={"vector": "ok", "fts": "ok"},
        block_kinds={"body": 3}, display_kinds={"body": 2},
        unreadable_blocks=0, unreadable_display=0, surface_measurable=True,
        per_query=[{"query": "q1"}, {"query": "q2"}],
    )
    assert payload.get("queries") == ["q1", "q2"], payload
    # ⚖ 口径三件套：库、top_k、查询集 —— 缺一件就没法复算
    assert payload.get("db"), payload
    assert payload.get("top_k") == 10, payload


# ─────────── ③ semantic_status 必须累计 ───────────

def test_semantic_status必须累计而不是只留最后一条() -> None:
    """⚖⚠ **本轮抓到的第二个量具缺陷**（见文件头 ①）。

    ⚖ 判法：喂三条**各不相同**的记录 ⇒ ⇒ 累计后的
    `dropped_unreadable_total` 必须等于**三条之和**
    ⇒ ⇒ 只留最后一条的实现 ⇒ 这个数会等于最后一条的值 ⇒ ⇒ 判红。
    """
    P = _mod()
    assert hasattr(P, "aggregate_semantic_status"), (
        "探针没有 `aggregate_semantic_status()` ⇒ ⇒ 没法证明它累计了")
    got = P.aggregate_semantic_status([
        {"query": "a", "state": "used", "dropped_unreadable": 2,
         "gate_relaxed": False, "candidate_chunks": 30},
        {"query": "b", "state": "used", "dropped_unreadable": 5,
         "gate_relaxed": False, "candidate_chunks": 30},
        {"query": "c", "state": "used", "dropped_unreadable": 7,
         "gate_relaxed": True, "candidate_chunks": 12},
    ])
    assert got["dropped_unreadable_total"] == 14, (
        "累计数不是 2+5+7=14 ⇒ ⇒ 只留了最后一条 ⇒ ⇒ 收据在撒谎：%r" % got)
    assert got["queries"] == 3, got
    assert got["gate_relaxed"] is True, (
        "有一条 gate_relaxed=true ⇒ ⇒ 累计必须报 true（闸门被偷偷放宽过）")
    assert got["gate_relaxed_queries"] == ["c"], got
    assert got["states"] == {"used": 3}, got
    assert got["candidate_chunks_min"] == 12, got
    assert got["candidate_chunks_max"] == 30, got


def test_semantic_status累计必须能记空() -> None:
    """⚖ 一条都没量到 ⇒ 累计出来也得是**空**，不是 0 冒充「量到了 0」。"""
    P = _mod()
    got = P.aggregate_semantic_status([])
    assert got["queries"] == 0, got
    assert got["dropped_unreadable_total"] == 0, got
    assert got["gate_relaxed"] is False, got
    assert got["candidate_chunks_min"] is None, (
        "没量到候选数 ⇒ 必须写 None ⇒ 不许写 0")


# ─────────── ④ 判决口径必须是产品那把尺子 ───────────

def test_判决口径必须用_is_unquotable() -> None:
    """⚖ 「能不能直接引用」= `core.chunk_quality.is_unquotable`（唯一一份）。

    ⚖ 探针自己另写一个「不可读」判定 ⇒ ⇒ 抄一份必然漂
    ⇒ ⇒ 而账本里那些数是**按产品的尺子**写的。
    """
    called = _called_names(ast.parse(_src()))
    assert "is_unquotable" in called, (
        "探针没有调用 `is_unquotable` ⇒ ⇒ 它算的「不可读」不是产品那把尺子")


# ─────────── ⑤ 量不到写 null ───────────

def test_量不到必须写null不写0() -> None:
    """⚖⚠ 「0 段不可读」与「没量出来」**长得一样**，处置却相反。

    ⚖ 前者不用改，后者必须回去查 ⇒ ⇒ 所以量不到必须写 `null`。
    """
    P = _mod()
    payload = P.build_payload(
        db="memory_store/papers.db", top_k=10, paper_scope="",
        legs={"vector": "ok", "fts": "ok"},
        block_kinds={"body": 3}, display_kinds={"body": 2},
        unreadable_blocks=0, unreadable_display=0, surface_measurable=False,
        per_query=[{"query": "q1"}],
    )
    assert payload["display_unreadable"] is None, (
        "展示面量不到 ⇒ 必须写 None ⇒ 不许写 0")
    assert payload["display_unreadable_pct"] is None, payload
    # ⚖ 块级量到了就照实写（它没受展示面口径影响）
    assert payload["block_unreadable"] == 0, payload
    assert payload["display_surface_measurable"] is False, payload
