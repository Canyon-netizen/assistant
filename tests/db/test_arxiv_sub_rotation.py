# -*- coding: utf-8 -*-
"""`tests/db/test_arxiv_sub_rotation.py` — 订阅派生**不许饿死**任何方向

## 为什么要有这个文件（2026-10-12 实测抓到）

`queries_from_library` 原来按篇数降序取前 `max_subs` 条：

    derived.sort(key=lambda d: (-d["count"], d["label"]))
    kept = derived[:max_subs]

库里篇数是**静态存量**，排序结果几乎不变 ⇒ **每轮都是同样那 8 条**。
本机 13 条合格规则、上限 8 ⇒ 实测 5 条**每一轮都被跳过**：

    retrieval_augmented 360 · activation_steering 148 · rlhf_finetuning 88
    value_alignment 63 · offline_rl 54

⚠ `activation_steering` 是**用户订阅的方向**（`FIELD_RULES` 里就写着）。
它被一个排序规则静默挤出去了，而且 `skipped` 里只有一行
「超过单订阅上限 8，按篇数排在后面」——没人会读第二遍日志。

更糟的是这个排序**问错了问题**：用「库里哪个方向存量最多」决定
「下一轮拉什么」，于是越读越多的方向越优先，**没读过的永远排后面**。

## 判据强度说明

⚠ 本文件**不联网**、不碰真库，全部用临时库。
⚠ fixture 的标签**直接从 `FIELD_RULES` 生成**（而不是手打词表）：
  `tests/db/test_arxiv_pull.py` 的 docstring 记着上一代判据的教训 ——
  手打的 12 个 label 与真库词表零交集，全绿而生产里 12 条规则全废。
  从 `FIELD_RULES` 生成就**不会**再发生一次「测的是一个不存在的库」。

核心断言是**属性**（反饿死）而不是快照：
「N 轮内每个合格方向都被服务过」——它对篇数分布、规则顺序都稳健，
而「某某标签排第几」这种断言换个数据就假。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List

import pytest

from db.arxiv_pull import FIELD_RULES, queries_from_library


# ── fixture：从真 `FIELD_RULES` 造库，篇数**递减** ────────────────────────

def _fixture_counts() -> Dict[str, int]:
    """给每条规则一个**递减**且**都过阈值**的篇数。

    递减是刻意的：只有存在「篇数差很多」的方向，饿死才会显形。
    递减 + 上限 8 ⇒ 排在第 9 名之后的那几条在旧实现下必然饿死。
    """
    return {r["label"]: 500 - 30 * i for i, r in enumerate(FIELD_RULES)}


@pytest.fixture()
def conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    c = connect(str(tmp_path / "p.db"))
    n = 0
    for rule in FIELD_RULES:
        # ⚠ 按规则**自己声明的 axis** 写入：method 轴的规则若写进 task，
        #   `_tag_counts(conn, "method")` 查不到 ⇒ 它会进 `missing`，
        #   于是本文件根本测不到 method 轴那几条（又是「测了个寂寞」）。
        ax = rule.get("axis", "task")
        for _ in range(_fixture_counts()[rule["label"]]):
            n += 1
            c.execute(
                "INSERT INTO papers (id, title, source, meta_json) "
                "VALUES (?,?,'arxiv',?)",
                ("2600.%05dv1" % n, "T %d" % n,
                 json.dumps({"categories": {ax: [rule["label"]]}})))
    c.commit()
    return c


def _labels(info: Dict[str, Any]) -> List[str]:
    return [d["label"] for d in info["derived"]]


# ── R1 默认行为必须与旧版**逐条相同** ─────────────────────────────────────

def test_R1_不给轮转历史时行为与旧算法逐条相同(conn):
    """`recently_served` 默认 `None` ⇒ 排序必须**完全**退回按篇数降序。

    ⚠ 这条是**兼容性锁**：轮转是加法，不能顺手改掉旧调用方的语义
    （`test_按篇数降序并受上限约束` 等既有判据仍按「篇数降序」断言）。
    期望值用**独立重写的纯 Python 排序**算，不调被测代码 ——
    否则「独立复算的实现本身可能才是坏的东西」。
    """
    want = sorted(FIELD_RULES, key=lambda r: (-_fixture_counts()[r["label"]],
                                             r["label"]))[:8]
    got = _labels(queries_from_library(conn))
    assert got == [r["label"] for r in want], (got, want)

    counts = [d["count"] for d in queries_from_library(conn)["derived"]]
    assert counts == sorted(counts, reverse=True), counts


# ── R2 核心机制：刚服务过的必须让位 ─────────────────────────────────────

def test_R2_刚服务过的方向被排到后面(conn):
    """把上一轮的服务清单喂进去 ⇒ 那一批必须不再排前面。

    ⚠ 期望值同样独立算出：`未被服务过` 的在前（按篇数降序），
      `被服务过` 的在后（**按最近一次服务的次序，越近越靠后**）。
    """
    first = _labels(queries_from_library(conn))
    assert len(first) == 8, first

    info = queries_from_library(conn, recently_served=first)
    got = _labels(info)
    starved = [r["label"] for r in FIELD_RULES if r["label"] not in first]

    # ⚠ 槽位是 8、饿死的是 5 ⇒ 空出来的 3 个槽**本来就该**由上一轮服务过的
    #   方向回填。所以「与上一轮零重叠」是**错的**期望（我第一版就写错了，
    #   被实现正确、断言错误地判红）——真正的性质是：
    #   ① 被挤下去的**全部**上位；
    #   ② 重叠恰好等于回填槽位数，一条不多一条不少。
    assert set(got) >= set(starved), (got, starved)
    overlap = len(set(got) & set(first))
    assert overlap == 8 - len(starved), \
        f"重叠 {overlap} 条，应为 {8 - len(starved)} 条（{got} vs {first}）"


def test_R3_落选理由必须区分让位与篇数不够(conn):
    """两种落选原因的**修法不同**，混成一句话会让人去调错参数。

    「刚服务过」→ 该等下一轮，调大 `max_subs` 只是多占槽位；
    「按篇数排在后面」→ 要么调大上限，要么想办法把那个方向的数据拉起来。
    """
    first = _labels(queries_from_library(conn))
    info = queries_from_library(conn, recently_served=first)
    skipped = {s["label"]: s["reason"] for s in info["skipped"]}
    assert skipped, "没有落选项 ⇒ 上限没起作用"
    for lb, why in skipped.items():
        # ⚠ 两种理由都**必须**带「上限」——既有判据按这个词断言，
        #   而「上限」也确实仍是事实（只是它不再是唯一的病因）。
        assert "上限" in why, (lb, why)
        if lb in first:
            assert "让位" in why, f"{lb} 是刚服务过的，理由却没说让位：{why}"
        else:
            assert "按篇数" in why, f"{lb} 没被服务过，理由却说让位：{why}"


# ── R4 反饿死属性：**有限轮内每个方向都被服务过** ────────────────────────

def test_R4_两轮内每个方向都被服务过一次(conn):
    """⚠ 这是本文件的核心断言，也是那个缺陷的正面对立面。

    模拟真实的多轮：每轮把本轮服务的标签喂回下一轮。
    13 条规则、槽位 8 ⇒ 只要逻辑对，**2 轮**必然覆盖全部。

    旧实现下这条**恒红**：每轮都是同样那 8 条，
    `offline_rl` / `activation_steering` 等 5 条一轮都轮不上。
    """
    served: List[str] = []
    rounds = []
    for _ in range(2):
        info = queries_from_library(conn, recently_served=served or None)
        cur = _labels(info)
        assert len(cur) == 8, cur
        rounds.append(cur)
        served = (served or []) + cur

    union = {x for r in rounds for x in r}
    eligible = {r["label"] for r in FIELD_RULES}
    assert union == eligible, \
        f"两轮覆盖 {len(union)}/{len(eligible)}：漏掉 {sorted(eligible - union)}"


def test_R5_用户订阅的方向必须在两轮内出现(conn):
    """⚠ 钉住那个**具体**症状，而不只是抽象的反饿死性质。

    `activation_steering` 是 `FIELD_RULES` 自己标注的用户订阅方向，
    实测它在旧实现下**永远**排在第 9 名之后（148 篇 vs 前 8 名都 >250）。
    """
    assert "activation_steering" in {r["label"] for r in FIELD_RULES}, \
        "FIELD_RULES 变了，本条判据的前提需要重写"
    served: List[str] = []
    seen = False
    for _ in range(2):
        info = queries_from_library(conn, recently_served=served or None)
        cur = _labels(info)
        seen = seen or ("activation_steering" in cur)
        served = (served or []) + cur
    assert seen, "用户订阅的方向两轮都没被服务过"


# ── R6 轮转状态必须**看得见** ────────────────────────────────────────────

def test_R6_轮转情况必须在返回值里可见(conn):
    """⚠ 修好之前「为什么少了一个方向」只能靠翻状态文件猜 ——
    而那正是当初饿死没人发现的直接原因。静默的修复等于没修。"""
    first = _labels(queries_from_library(conn))
    info = queries_from_library(conn, recently_served=first)
    rot, got = info["rotation"], _labels(info)
    assert rot["history"] == first, rot
    assert set(rot["promoted_by_rotation"]) == set(got) - set(first), (rot, got)
    assert rot["displaced_by_rotation"], \
        "本该有方向被轮转挤下去，却一个都没记：%s" % rot
    assert set(rot["displaced_by_rotation"]) <= set(first), rot


def test_R6b_多轮历史下上位列表不能恒为空(conn):
    """🔴 R6 的构造**看不见**这个缺陷，所以要单独钉一条。

    ⚠⚠ R6 传的是**单轮**历史（`recently_served=first`），此时
    「不在 `first` 里」恰好等价于「上一轮没被服务」⇒
    **「从没被服务过」这个错定义在 R6 里也是对的** ⇒ R6 全绿而生产是坏的。

    ⚠ 而真库的 `served_labels` 是 **29 条、跨 3 轮**的累积历史
    （`.runtime/probe_rotation_blindspot.py:59-62` 抄下了实测：
    「那一轮真的服务过的 8 个」== `served_labels[:8]`）。

    ⚗⇒ 这里按真库的形状造**三轮**历史：每个方向都至少被服务过一次
    ⇒ 任何「从没被服务过」的判据都会返回空
    ⇒ 而此时**确实**有方向上位了（它们上一轮没被选中）。
    """
    served: List[str] = []
    for _ in range(3):                       # 先跑三轮，让所有方向都进过历史
        info = queries_from_library(conn, max_subs=8, recently_served=served or None)
        served = served + _labels(info)
    assert len(served) == 24, served          # 三轮 × 上限 8
    # ⚠ 前提：**每个**合格方向都已至少被服务过一次 —— 这正是稳态，
    #   也是「从没被服务过」那个错定义在此返回空的原因。
    assert set(served) == {r["label"] for r in FIELD_RULES}, \
        "三轮之后仍有方向一次没被服务过，构造不出稳态：%s" % sorted(set(served))
    assert len(set(served)) < len(served), \
        "24 条里只有 %d 个唯一值 ⇒ 构造不出「有重复」的稳态" % len(set(served))

    info = queries_from_library(conn, max_subs=8, recently_served=served)
    rot, got = info["rotation"], _labels(info)
    prev = set(rot["prev_served"])

    # 上一轮选上、这轮没选上的，就是「让位」
    assert rot["displaced_by_rotation"], \
        "有上一轮的历史却一个让位都没记：%s" % rot
    assert set(rot["displaced_by_rotation"]) <= prev, rot
    # ⚠⚠ 关键断言：稳态下「上位」必须**不为空**。
    #   旧定义（「从没被服务过」）在这里返回 [] ⇒ 本条会红。
    assert rot["promoted_by_rotation"], (
        "🔴 三轮之后每个方向都服务过了，「本轮上位」却是空的 —— "
        "而这一轮确实有方向上位（它们上一轮被挤下去了）：%s" % rot)
    assert not (set(rot["promoted_by_rotation"]) & prev), \
        "「上位」里混进了上一轮就选上的，那是「保持」不是「上位」：%s" % rot
    # 两个字段必须是**互为镜像**的一对，否则日志那一行自相矛盾
    assert not (set(rot["promoted_by_rotation"])
                & set(rot["displaced_by_rotation"])), rot


# ── R7 上限仍然真的是上限（防「修轮转时把上限修松了」）──────────────────

@pytest.mark.parametrize("cap", [1, 3, 8, 13])
def test_R7_轮转不放松上限(conn, cap):
    for _ in range(3):
        info = queries_from_library(conn, max_subs=cap)
        assert len(info["derived"]) == cap, (cap, _labels(info))
        assert len(info["subscription"]["keywords"]) == cap, cap