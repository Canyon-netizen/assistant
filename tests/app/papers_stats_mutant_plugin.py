#!/usr/bin/env python3
# tests/app/papers_stats_mutant_plugin.py
#
# ⚠⚠ **变异台插件**（**不是**测试文件 —— 文件名不以 `test_` 开头 ⇒ pytest 不收集它）。
#
# ## 它干什么
#
# 由 `tests/app/test_papers_panel_truth_mutants.py` 用环境变量
# `PAPERS_STATS_MUTANT=<变异名>` 拉起 pytest 时加载 ⇒
# **在收集之前**把 `app.backend.library` 的某个行为替换成变异体
# ⇒ ⇒ 判据（`tests/app/backend/test_papers_stats_body_grades.py`）必须**当场变红**，
# 否则说明那条判据**没有牙齿**。
#
# ## ⚠⚠ 为什么用「打补丁」而不是「原地改源码」
#
# 仓里既有的变异台（`tests/scripts/test_install_arxiv_pull_mutation_guard.py`）
# 是**原地改生产源码 + .bak 还原**的。
# ⚠⚠ 但这个工作区**有同事在并行改动** ⇒ 原地改源码有两个真实风险：
#   ① 同事在变异窗口内读了源码 ⇒ 看到一份不存在的「产品行为」
#   ② 同事在变异窗口内改了同一个文件 ⇒ 还原时**覆盖掉他的改动**（⚠ 最坏）
# ⇒ ⇒ 这里改成**子进程里替换模块属性**（与 `tests/core/pull_state_mutant_plugin.py`
#   同一思路）⇒ **一个文件都不碰** ⇒ 风险 ①② 都不存在。
#
# ⚠ 判别式：**变异台要证明的是「判据会红」，不是「源码被改过」**
#   ⇒ 达成同一目的、且不伤人的办法，就用这一种。
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable, Dict

import pytest

# ⚠ 插件是在**收集之前**加载的 ⇒ 那时仓库根**未必**在 `sys.path` 上
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import library  # noqa: E402

#: 变异名 → 把 `app.backend.library` 改坏的函数
MUTANTS: Dict[str, Callable[[], None]] = {}


# ── M1：档位篇数恒为 0（把「量到的数」说成「一篇都没有」） ──────────
def _m1_body_grade_counts_恒零() -> None:
    """⚖ 变异：`_body_grade_counts` 永远返回三个 0
    ⇒ ⇒ 统计行说「0 篇读了正文 / 0 篇只有摘要」，
      而卡片徽章明明标着「读了正文」⇒ **同一块屏幕上自相矛盾**。
    """

    def mutant(conn, n_papers: int):
        return {"body": 0, "abstract_only": 0, "none": 0}

    library._body_grade_counts = mutant


# ── M2：量不到时折成 0（把「没算出来」说成「没有」） ────────────────
def _m2_量不到折成零() -> None:
    """⚖ 变异：读不到 chunks 表时返回三个 0，而不是 None
    ⇒ ⇒ 「量不到」被说成「一篇都没有正文」（本项目明令消灭的那族）。
    """
    orig = library._body_grade_counts

    def mutant(conn, n_papers: int):
        got = orig(conn, n_papers)
        if got is None:
            return {"body": 0, "abstract_only": 0, "none": 0}
        return got

    library._body_grade_counts = mutant


# ── M3：档位判定与徽章分家（自己另写一套阈值） ──────────────────────
def _m3_阈值另写一套() -> None:
    """⚖ 变异：统计行用**自己另写的阈值**（≥2 块算读过正文），
    而卡片徽章仍用 `body_grade_of`（≥4 块）
    ⇒ ⇒ 两条路必然对不上 ⇒ 统计行与徽章在同一个库上给出不同的数。
    """
    import sqlite3

    def mutant(conn, n_papers: int):
        try:
            rows = conn.execute(
                "SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id").fetchall()
        except sqlite3.DatabaseError:
            return None
        out = {"body": 0, "abstract_only": 0, "none": 0}
        have = 0
        for r in rows:
            have += 1
            n = int(r[1] or 0)
            if n >= 2:                        # ⚖ 另写一套阈值（产品是 ≥4）
                out["body"] += 1
            elif n > 0:
                out["abstract_only"] += 1
        out["none"] += max(0, n_papers - have)
        return out

    library._body_grade_counts = mutant


MUTANTS.update({
    "M1_body_grade_counts_恒零": _m1_body_grade_counts_恒零,
    "M2_量不到折成零": _m2_量不到折成零,
    "M3_阈值另写一套": _m3_阈值另写一套,
})


def pytest_configure(config) -> None:                    # noqa: D401
    """pytest 插件钩子：按环境变量施加变异。"""
    name = os.environ.get("PAPERS_STATS_MUTANT", "").strip()
    if not name:
        return
    fn = MUTANTS.get(name)
    if fn is None:
        raise pytest.UsageError(
            "未知的变异名 %r（可选：%s）" % (name, "、".join(sorted(MUTANTS))))
    fn()
