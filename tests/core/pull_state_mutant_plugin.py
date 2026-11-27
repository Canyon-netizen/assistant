#!/usr/bin/env python3
# tests/core/pull_state_mutant_plugin.py
#
# ⚠⚠ **变异台插件**（**不是**测试文件 —— 文件名不以 `test_` 开头 ⇒ pytest 不收集它）。
#
# ## 它干什么
#
# 由 `tests/core/test_pull_state_binding_mutants.py` 用环境变量
# `PULL_STATE_MUTANT=<变异名>` 拉起 pytest 时加载 ⇒
# **在收集之前**把 `core/pull_state` 的某个行为替换成变异体
# ⇒ ⇒ 判据（`tests/core/test_pull_state_binding.py`）必须**当场变红**，
# 否则说明那条判据**没有牙齿**。
#
# ## ⚠⚠ 为什么用「打补丁」而不是「原地改源码」
#
# 仓里既有的变异台（`tests/scripts/test_install_arxiv_pull_mutation_guard.py`）
# 是**原地改生产源码 + .bak 还原**的。
# ⇒ 但那个工作区**有同事在并行改动** ⇒ 原地改源码有两个真实风险：
#   ① 同事在变异窗口内读了源码 ⇒ 看到一份不存在的「产品行为」
#   ② 同事在变异窗口内改了同一个文件 ⇒ 还原时**覆盖掉他的改动**（⚠ 最坏）
# ⇒ ⇒ 这里改成**子进程里替换模块属性**：
#   · **不碰任何文件** ⇒ 风险 ①② 都不存在
#   · 变异态只活在**子进程**里 ⇒ 父进程（同事的会话）完全不受影响
#   · 仍然能证明同一件事：**判据对这个变异会红**
#
# ⚠ 判别式：**变异台要证明的是「判据会红」，不是「源码被改过」**
#   ⇒ 达成同一目的、且不伤人的办法，就用这一种。
#
# ## 加一条变异
#
# 在 `MUTANTS` 里加一项：`名字` + 一个把 `core.pull_state` 改坏的函数。
# ⇒ 记得同步在 `test_pull_state_binding_mutants.py` 的 `EXPECTED` 里写清
#   「这条变异应该让哪条判据变红」—— 台架**只管它红没红**，
#   「红的是不是那条对的判据」由人读台架输出确认。
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict

import pytest

# ⚠ 插件是在**收集之前**加载的 ⇒ 那时仓库根**未必**在 `sys.path` 上
#   （pytest 的 `prepend` 模式只把**本文件所在目录**插进去）
#   ⇒ ⇒ 这里自己把仓库根插上，否则 `from core import ...` 会 ImportError。
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import pull_state as ps  # noqa: E402

#: 变异名 → 把 `core/pull_state` 改坏的函数
MUTANTS: Dict[str, Callable[[], None]] = {}


def _wrap_binding(mutate_verdict: Callable[[Dict[str, Any]], str]) -> None:
    """把 `binding` 换成「判决被改坏」的版本。

    ⚠ 只改**判决**，其余字段（`same` / `exists` / `recorded`）保持原样
      ⇒ 这样「判据为什么红」指向的是判决本身，而不是别的副作用。
    """
    orig = ps.binding

    def mutant(st, current_db):
        b = orig(st, current_db)
        b = dict(b)
        b["verdict"] = mutate_verdict(b)
        return b

    ps.binding = mutant


# ── M1：只比路径，不查「那个库还在不在」 ──────────────────────────
def _m1_missing_db_当ok() -> None:
    """⚖ 变异：`exists` 为假时也说 `ok`
    ⇒ ⇒ 正是**实测那一次**的错法（路径逐字相同 ⇒ 判绿）。
    """

    def v(b: Dict[str, Any]) -> str:
        return ps.BINDING_OK if b.get("exists") is False else b.get("verdict")

    _wrap_binding(v)


# ── M2：「没记是哪个库」说成「另一个库」 ──────────────────────────
def _m2_unknown_当other() -> None:
    """⚖ 变异：**不知道** ⇒ 报成**另一个库**（编造了一个事实）。"""

    def v(b: Dict[str, Any]) -> str:
        if not b.get("recorded"):
            return ps.BINDING_OTHER
        return b.get("verdict")

    _wrap_binding(v)


# ── M3：全文腿「没跑」折成 0 ─────────────────────────────────────
def _m3_fulltext_leg_空dict折成零() -> None:
    """⚖ 变异：`last_fulltext` 是空 dict（= 那条腿压根没跑）⇒ 报成四个 0
    ⇒ ⇒ 「没跑过」被说成「跑了但一篇都没成」。"""
    orig = ps.fulltext_leg

    def mutant(st):
        ft = (st or {}).get("last_fulltext")
        if not isinstance(ft, dict) or not ft:
            return {k: 0 for k in ps.FULLTEXT_KEYS}
        return orig(st)

    ps.fulltext_leg = mutant


# ── M4：缺分母（入库篇数）也照样给拆分 ────────────────────────────
def _m4_body_split_缺分母也给() -> None:
    """⚖ 变异：`last_new` 缺失时把它当 0 ⇒ 报出「只有摘要 0 篇」（编数）。"""
    orig = ps.body_split

    def mutant(st):
        st = st or {}
        split = st.get("last_body_split")
        if isinstance(split, dict) and ("with_fulltext" in split
                                        or "abstract_only" in split):
            return orig(st)
        ft = ps.fulltext_leg(st)
        if ft is None:
            return None
        with_ft = ft["downloaded"] + ft["cached"]
        total = int(st.get("last_new") or 0)          # ⚠ 缺分母时也当 0
        return (with_ft, max(0, total - with_ft))

    ps.body_split = mutant


# ── M5：调度层的「身份闸」失效（谁都算同一个库） ──────────────────
def _m5_same_db_恒真() -> None:
    """⚖ 变异：`same_db` **恒真** ⇒ 调度层认谁都是「同一个库」
    ⇒ ⇒ 2026-10-07 踩死过的那条（拿副本库跑一次却压住真夜间任务）复发。

    ⚠ 它同时会带红 `binding` 的几条（`same_db` 是两处共用的那把尺子）
      ⇒ 这**是这条变异的性质**，不是台架写歪了
      ⇒ 台架只要求「期望的那条用例出现在 FAILED 名单里」。
    """

    def mutant(a: str, b: str) -> bool:
        return True

    ps.same_db = mutant


# ── M6：「另一个库」也说成 ok ─────────────────────────────────────
def _m6_other_db_当ok() -> None:
    """⚖ 变异：**另一个库**也判 `ok`
    ⇒ ⇒ 体检会拿别的库的记录判当前库的漏跑（张冠李戴）。"""

    def v(b: Dict[str, Any]) -> str:
        return ps.BINDING_OK if b.get("same") is False else b.get("verdict")

    _wrap_binding(v)


# ── M7：内容核对永远不给结论 ─────────────────────────────────────
def _m7_content_check_恒None() -> None:
    """⚖ 变异：内容核对**永远说「给不出结论」**
    ⇒ ⇒ 实测那一次（说入库 59 篇、库里 0 篇）就查不出来
    ⇒ ⇒ 体检会印「✓ 日更正常」—— 本轮要治的那个假绿灯。"""

    def mutant(st, paper_count):
        return None

    ps.content_check = mutant


MUTANTS.update({
    "M1_missing_db_当ok": _m1_missing_db_当ok,
    "M2_unknown_当other": _m2_unknown_当other,
    "M3_fulltext_leg_空dict折成零": _m3_fulltext_leg_空dict折成零,
    "M4_body_split_缺分母也给": _m4_body_split_缺分母也给,
    "M5_same_db_恒真": _m5_same_db_恒真,
    "M6_other_db_当ok": _m6_other_db_当ok,
    "M7_content_check_恒None": _m7_content_check_恒None,
})


def pytest_configure(config) -> None:                    # noqa: D401
    """pytest 插件钩子：按环境变量施加变异。"""
    name = os.environ.get("PULL_STATE_MUTANT", "").strip()
    if not name:
        return
    fn = MUTANTS.get(name)
    if fn is None:
        raise pytest.UsageError(
            "未知的变异名 %r（可选：%s）" % (name, "、".join(sorted(MUTANTS))))
    fn()
