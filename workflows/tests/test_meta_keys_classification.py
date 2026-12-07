#!/usr/bin/env python3
# workflows/tests/test_meta_keys_classification.py
#
# 被测对象：workflows/engine.py 的 `_META_KEYS`（配合 `_has_substantive_output`）
#
# 为什么钉：`_META_KEYS` 是「哪些键只是把你传进来的东西抄回去，不算产出」的白名单。
# 白名单漏一个键，后果不是误报成功，而是**把 failed 撑成 partial**：
# 有错误信号（该 failed），但因为有个回显字段非空 → 被判成「有产出」→ partial。
# partial 在 on_error 策略下不触发，下游照样拿着错误文本当结果继续跑。
#
# 实测踩过的两例：
#   ① {"valid": False, "verdict": "not_checked", "checks_run": [], "error": ...}
#      → partial。但它一项引用都没查，语义是 failed。
#   ② {"error": "需要 datasets 包…", "dataset": "squad", "split": "train"}
#      → partial。但数据集压根没装，什么都没拿到。
#
# 白名单是**负向**清单：新增回显字段的人不会想到来改这里，
# 所以要有测试把「这些键不进白名单会怎样」钉住。
"""_META_KEYS 白名单：抄回来的输入不算产出。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import (  # noqa: E402
    _META_KEYS, _classify_result, _has_substantive_output,
)


# ────────── P9：citation_check 的 not_checked ──────────

def test_not_checked必须判failed不是partial():
    """citation_check 一项引用都没查出来时，不能被说成「拿到了部分结果」。

    verdict 是非空字符串、checks_run 是非空列表，两个都不在白名单里 →
    _has_substantive_output 判 True → partial。
    而 partial 会让 on_error 策略失效，下游 prompt 步骤照样拿这段
    「not_checked」当核查结论继续写。
    """
    r = {"valid": False, "verdict": "not_checked", "checks_run": [],
         "issues": [], "error": "上游 truth 步骤被限流跳过，本轮未核查任何一条引用"}
    state, msg = _classify_result(r)
    assert state == "failed", "没查任何一条却被判成 %s（有产出）" % state
    assert "限流" in msg


def test_verdict与checks_run已在白名单里():
    assert "verdict" in _META_KEYS
    assert "checks_run" in _META_KEYS


def test_真查出了问题时仍然是partial():
    """白名单不能反过来把真产出也吃掉 —— 查了 N 条、报了 M 条问题，是有产出的。"""
    r = {"valid": False, "verdict": "issues_found", "checks_run": ["a", "b", "c"],
         "issues": [{"ref": "smith2020", "problem": "页码对不上"}],
         "error": "1/3 条引用页码与原文不符"}
    state, _ = _classify_result(r)
    assert state == "partial"


def test_全查通过时是ok():
    r = {"valid": True, "verdict": "passed", "checks_run": ["a", "b"],
         "issues": []}
    assert _classify_result(r)[0] == "ok"


# ────────── 白名单的通用形状 ──────────

@pytest.mark.parametrize("key", ["verdict", "checks_run"])
def test_白名单键单独出现时不构成产出(key):
    """正向钉住判定：只回显、不产出的键，_has_substantive_output 必须说 False。"""
    assert _has_substantive_output({key: {"a": 1} if key == "checks_run" else "x"}) is False


def test_白名单里有真产出的键时仍然算产出():
    assert _has_substantive_output({"verdict": "x", "markdown": "# 报告"}) is True


def test_空的错误结果仍然判failed():
    """边界：白名单键存在但值为空，不能反过来把 failed 变成 ok。"""
    r = {"verdict": "", "checks_run": [], "error": "失败了"}
    state, _ = _classify_result(r)
    assert state == "failed"


# ────────── 回显输入的键：dataset / split / query / name / date ──────────
#
# 实测后果（2026-10-01）：四个 skill 的硬失败被撑成 partial ——
# 数据集没装、Hub 连不上、arXiv 挂了、一道引用都没查。
# 它们把用户传进来的参数原样抄了回去，于是 _has_substantive_output 判 True。
# partial 不触发 on_error，下游 prompt 步骤照样拿错误文本当论文列表继续写。

@pytest.mark.parametrize("key,value", [
    ("dataset", "squad"), ("split", "train"), ("query", "bert"),
    ("name", "cv"), ("date", "2024-06-01"),
])
def test_回显键单独出现时不构成产出(key, value):
    """正向钉住：这五个键是「你传了什么」，不是「查到了什么」。"""
    assert _has_substantive_output({key: value}) is False
    assert key in _META_KEYS


@pytest.mark.parametrize("result", [
    {"error": "需要 datasets 包…", "hint": "pip install datasets",
     "dataset": "squad", "split": "train"},
    {"total": 0, "data": [], "query": "bert", "error": "请求失败：ConnectionError"},
    {"error": "arXiv 抓取失败: timeout", "name": "cv", "date": "2024-06-01"},
])
def test_硬失败不能因为回显字段变成partial(result):
    """这几条本该 failed。partial 会让 on_error 失效。"""
    state, _ = _classify_result(result)
    assert state == "failed", "硬失败被判成 %s" % state


# ────────── 反向自证：白名单不能把真产出也吃掉 ──────────
#
# 加白名单键最大的风险是误伤：某个 skill 只靠这一个键当唯一产出。
# 2026-10-01 加之前逐键审过全仓库的顶层返回，确认下面这些都还撑得住。

def test_有rows时仍然算产出():
    assert _has_substantive_output(
        {"dataset": "squad", "split": "train", "rows": [{"a": 1}]}) is True


def test_ledger记账成功仍算产出():
    """skills/finance/ledger.py 的 add() 返回里有 date。

    白名单跳过 date 之后，全靠同一行的 category（非空串）撑住判定 ——
    这条用例就是在钉那个 category 不会被顺手改掉。
    """
    r = {"entry_id": 1, "amount_yuan": 12.5, "category": "food",
         "date": "2024-06-01", "error": "已记账，但你对账期有疑问"}
    assert _classify_result(r)[0] == "partial"


def test_白名单只穿透dict_不穿透list():
    """实测出来的边界：_has_substantive_output 会递归 dict，**完全不递归 list**。

    写错过一次，先以为是「每一层都生效」。实测：
        {"meta": {"name": "x"}}   -> False   （内层 dict 的 name 被跳过）
        {"rows": [{}]}            -> True    （非空 list 无条件算产出）
    推论：数据行里恰好叫 name/date 的**列**不受白名单影响
    （duckdb_query 的表有一列就叫 name，一直是安全的）。

    这条同时记下一个已知缺口：`{"results": [{}, {}]}` 这种
    「一格数据都没拿到」会被判成有产出。给 list 补递归是另一件事，
    不在本次改动范围内 —— 但别让它以后被当成不存在。
    """
    assert _has_substantive_output({"meta": {"name": "x"}}) is False
    assert _has_substantive_output({"rows": [{}]}) is True
    # list 里的日期列不会被当成回显键而丢掉整行
    assert _has_substantive_output(
        {"rows": [{"date": "2024-06-01", "title": "DPR"}]}) is True


def test_纯数字计数仍然不算产出():
    assert _has_substantive_output({"query": "bert", "total": 0}) is False


# ────────── 诊断字段：失败时填得最满，却不是交付物 ──────────
#
# 2026-10-01 实测：python_sandbox 崩了 / 被策略拦截 / 超时 / OOM，
# latex_compile 编译失败，引擎全判 partial。撑住 partial 的是
# stderr / source / output_dir / stdout_tail —— 诊断信息与调用方传进来的路径。
#
# ⚠ 刻意**不加** `stdout`：沙箱的 stdout 就是被跑代码的真实产出，
#   「跑了一半才崩」判 partial 是对的。下面两条用例就在钉这个区分。

def test_诊断字段不算产出():
    r = {"error": "ZeroDivisionError", "stderr": "Traceback...",
         "source": "/tmp/a.tex", "output_dir": "/tmp/out",
         "stdout_tail": "! Undefined control sequence."}
    assert _classify_result(r)[0] == "failed"


def test_stdout是真产出不能入白名单():
    """崩之前已经算出了东西 —— partial 是对的。

    把它也加进白名单的话，「跑一半才崩」会被误判成 failed，
    相当于把一个正确的区分抹掉。
    """
    assert "stdout" not in _META_KEYS
    r = {"error": "ZeroDivisionError", "stdout": "已算出 42\n", "stderr": "..."}
    assert _classify_result(r)[0] == "partial"


def test_violations策略拦截报告不算产出():
    """skills/code/python_sandbox.py:249 的 AST 导入守卫报告。

    实测它让「import os 被拦截」判 partial，可那时 stdout 为空、
    什么都没产出，语义上应该是 failed。
    """
    assert "violations" in _META_KEYS
    r = {"error": "Import blocked by python_sandbox policy",
         "stdout": "", "violations": [{"module": "os", "lineno": 1,
                                       "reason": "'os' is not allowed"}]}
    assert _classify_result(r)[0] == "failed"


def test_无产出时判failed_有产出时判partial_成功时判ok():
    """把 python_sandbox 的真实三种结局钉在一起，防止只对一边生效。"""
    from workflows.engine import _classify_result as cc
    assert cc({"success": False, "stdout": "", "error": "1/0"})[0] == "failed"
    assert cc({"success": False, "stdout": "42", "error": "1/0"})[0] == "partial"
    assert cc({"success": True, "stdout": "42"})[0] == "ok"
