#!/usr/bin/env python3
# tests/workflows/test_status_as_failure_signal.py
#
# 为什么钉：2026-10-01 真机跑 experiment_compare（真 PDF，抽不到可比表格），
# skill **自己一点都不含糊**：
#
#   {"status": "no_comparable_tables", "errors": [], "matrix": {},
#    "markdown": "| Metric | |\n|---|---|\n",
#    "hint": "没有抽到可用表格：检查 PDF 是否为扫描件…"}
#
# 但引擎判它 **ok** —— 界面画 ✅，用户以为「实验对比完成」，
# 实际交付物是一张没有行的表。
#
# 根因：_result_error_signals 只看 error/errors/write_error/warning(s)，
# **凡是��� status 表达成败的 skill，在引擎眼里都是隐形的**。
# 全仓库 status 只有 5 种取值，4 种是失败态。
"""用 status 表达「没干成」的 skill，不能被引擎判成 ok。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import _classify_result  # noqa: E402


# ── 失败态 ──

@pytest.mark.parametrize("st", [
    "no_comparable_tables", "missing", "index_unavailable", "error", "failed",
])
def test_非成功status_不能判ok(st):
    state, _ = _classify_result({"status": st})
    assert state != "ok", "status=%r 被判成 ok —— 又是一次假绿灯" % st


def test_带hint的错误要带上hint():
    """hint 是给人看的那句话，不该被丢掉。"""
    _, msg = _classify_result({"status": "no_comparable_tables",
                               "hint": "PDF 是扫描件"})
    assert "no_comparable_tables" in msg and "扫描件" in msg


# ── 反向钉：不能误伤 ──

@pytest.mark.parametrize("st", [
    "ok", "OK", "success", "succeeded", "done", "completed", "passed", "found",
])
def test_成功status_仍然判ok(st):
    assert _classify_result({"status": st, "markdown": "| A | 27.3 |"})[0] == "ok"


def test_没有status字段的老结果不能被误伤():
    """大量既有 skill 不返回 status，契约不能被这次改动收窄。"""
    assert _classify_result({"markdown": "| A | 27.3 |", "best": {"bleu": "A"}})[0] == "ok"


@pytest.mark.parametrize("st", ["", "   ", None])
def test_空status不算信号(st):
    assert _classify_result({"status": st, "x": 1})[0] == "ok"


def test_非字符串status不算信号():
    """status 可能是数字/None，不能拿它当字符串比。"""
    assert _classify_result({"status": 200, "x": 1})[0] == "ok"


# ── 与真实 skill 对接 ──

def test_真实空表场景_判partial并带原因():
    """这是本条判据**真实的触发点**，不是构造出来的。"""
    from skills.research.experiment_compare import run as compare_run
    pdf = ROOT / ".runtime" / "tpl_check" / "article-basic" / "main.pdf"
    if not pdf.exists():
        pytest.skip("没有可用 PDF 样本")
    r = compare_run(papers=[str(pdf)])
    assert r.get("status") == "no_comparable_tables"
    state, msg = _classify_result(r)
    assert state == "partial", "真实空表场景仍被判 ok"
    assert "no_comparable_tables" in msg
