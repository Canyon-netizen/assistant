"""挂起 / 确认计划：让 needs_confirmation 真的能改变行为。

## 这次修的是什么

上一轮把 `needs_confirmation` 推给了前端，前端也画了「建议确认后再跑」
的提示 —— 但**后端判准一过就立即执行**，中间没有任何环节。

也就是说：提示归提示，动作照做。那是典型的「说了等于没说」，
和之前修的「三步全绿但零产出」是同一类 —— 界面在说一件不会发生的事。

这一层让它真的生效：需要确认时**挂起**，等用户凭 plan_id 确认。

## 锁住的语义

1. 确认前**不执行**（挂起）
2. 确认后返回模板 + 合并后的参数
3. **不能确认两次** —— 点两下按钮是极常见的误操作，而重复执行是真的花钱
4. 过期计划不认（幽灵状态）
5. 超时/容量有界（不能无界增长）
6. 用户改的参数**只覆盖已声明的键**
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.compose import (  # noqa: E402
    PLAN_MAX, Plan, PlanStep, clear_pending, confirm_plan,
    hold_plan, peek_plan, pending_count,
)


@pytest.fixture(autouse=True)
def _clean():
    clear_pending()
    yield
    clear_pending()


def _plan(template="lit_map", **vals):
    items = [PlanStep(key=k, label=k, value=v, source="model")
             for k, v in vals.items()]
    return Plan(template=template, items=items, confidence=0.3,
                template_exists=True, needs_confirmation=True)


# ────────── 挂起 / 确认 ──────────

def test_hold_then_confirm_returns_template_and_params():
    p = _plan(topic="RAG", max_results=6)
    pid = hold_plan(p)
    assert pid
    got = confirm_plan(pid)
    assert got["template"] == "lit_map"
    assert got["params"] == {"topic": "RAG", "max_results": 6}


def test_plans_with_same_template_and_timestamp_keep_separate_approvals(monkeypatch):
    monkeypatch.setattr("workflows.compose._now", lambda: 1000.0)
    first = hold_plan(_plan(topic="RAG"))
    second = hold_plan(_plan(topic="CUDA"))

    assert first != second
    assert confirm_plan(first)["params"] == {"topic": "RAG"}
    assert confirm_plan(second)["params"] == {"topic": "CUDA"}


def test_confirm_consumes_the_plan():
    """**不能确认两次**。点两下按钮是常见误操作，而重复跑一次
    检索 + 一次长总结是真的花钱。"""
    pid = hold_plan(_plan(topic="RAG"))
    assert confirm_plan(pid) is not None
    assert confirm_plan(pid) is None, "同一条计划被确认了两次"


def test_concurrent_confirmation_consumes_the_bound_plan_once():
    pid = hold_plan(_plan(topic="RAG"), run_id="reserved-run")
    barrier = Barrier(8, timeout=3)

    def confirm(_):
        barrier.wait()
        return confirm_plan(pid)

    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(confirm, range(8)))
    assert [result for result in results if result is not None] == [{
        "template": "lit_map", "params": {"topic": "RAG"}, "run_id": "reserved-run",
    }]


def test_peek_does_not_consume():
    pid = hold_plan(_plan(topic="RAG"))
    assert peek_plan(pid) is not None
    assert peek_plan(pid) is not None, "peek 不该消费掉计划"
    assert confirm_plan(pid) is not None


def test_unknown_plan_id_returns_none():
    assert confirm_plan("不存在的id") is None
    assert peek_plan("不存在的id") is None


# ────────── 过期：幽灵状态 ──────────

def test_expired_plan_is_rejected():
    """过期计划不认 —— 否则"三小时前那条消息"还能被确认执行。"""
    pid = hold_plan(_plan(topic="RAG"))
    assert confirm_plan(pid, max_age=-1) is None, \
        "过期计划不该被确认执行"


def test_expired_plan_is_evicted_not_just_rejected():
    pid = hold_plan(_plan(topic="RAG"))
    assert confirm_plan(pid, max_age=-1) is None
    assert peek_plan(pid) is None
    assert pending_count() == 0, "过期计划应该被清掉，不能一直占着"


def test_fresh_plan_survives_normal_ttl():
    pid = hold_plan(_plan(topic="RAG"))
    assert confirm_plan(pid) is not None, "默认 TTL 内不该被判过期"


# ────────── 容量有界 ──────────

def test_pending_is_bounded():
    """挂起数必须有上界，每条消息都可能挂一个。"""
    for i in range(PLAN_MAX + 5):
        hold_plan(_plan(topic="t%d" % i))
    assert pending_count() <= PLAN_MAX, \
        "挂起数 %d 超过上限 %d" % (pending_count(), PLAN_MAX)


def test_capacity_keeps_newest_not_rejects():
    """满了要丢**最老的**，而不是拒绝新计划 ——
    新的通常是用户正在看的那条。"""
    ids = [hold_plan(_plan(topic="t%d" % i)) for i in range(PLAN_MAX + 1)]
    newest = ids[-1]
    assert confirm_plan(newest) is not None, \
        "容量满时不该把新来的计划拒掉"


# ────────── 覆盖参数的收敛 ──────────

def test_overrides_merge_into_params():
    pid = hold_plan(_plan(topic="RAG", max_results=6))
    got = confirm_plan(pid, {"max_results": 3})
    assert got["params"]["max_results"] == 3
    assert got["params"]["topic"] == "RAG", "没传的参数要保持原值"


def test_overrides_reject_unknown_keys():
    """陌生键要丢：前端塞进来的多余键会一路传到 skill 才炸。"""
    pid = hold_plan(_plan(topic="RAG"))
    got = confirm_plan(pid, {"不存在的键": 1, "topic": "X"})
    assert "不存在的键" not in got["params"]
    assert got["params"]["topic"] == "X"


def test_overrides_ignore_empty_values():
    """空值不该覆盖 —— 那是"清空输入框"不是"改成空"。"""
    pid = hold_plan(_plan(topic="RAG"))
    got = confirm_plan(pid, {"topic": ""})
    assert got["params"]["topic"] == "RAG"


def test_no_overrides_uses_planned_params():
    pid = hold_plan(_plan(topic="RAG", max_results=9))
    got = confirm_plan(pid)
    assert got["params"] == {"topic": "RAG", "max_results": 9}


# ────────── 真实模板端到端 ──────────

def test_end_to_end_with_real_template():
    from workflows.auto_route import route
    from workflows.compose import build_plan
    from workflows.library import TemplateLibrary
    import json as _json

    lib = TemplateLibrary()
    lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    tpls = lib.list()

    class _L:
        def __init__(self, r):
            self.r = r

        def chat(self, system=None, user=None, **kw):
            return self.r

    d = route("帮我做一次领域扫描", tpls, _L(_json.dumps({
        "use_workflow": True, "name": "literature_map", "confidence": 0.9,
        "params": {"topic": "RAG", "max_results": 6}})))
    p = build_plan(d, tpls)
    pid = hold_plan(p)
    got = confirm_plan(pid, {"max_results": 2})
    assert got["template"] == "literature_map"
    assert got["params"]["max_results"] == 2
    assert got["params"]["topic"] == "RAG"
    # 没在计划里声明的键不能被塞进去
    assert "hallucinated_name" not in got["params"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))


# ────────── tentative：低置信度也能出计划 ──────────

def test_low_confidence_still_produces_a_plan():
    """**这是挂起机制能否生效的关键。**

    route() 的置信度阈值（0.6）会先把低置信度决策变成「不编排」，
    name 置空。实测 confidence=0.3 时 needs_confirmation 恒为 False ——
    挂起代码成了死代码。现在 route() 把「选对了但拿不准」的模板
    保留在 tentative_name 里，build_plan 据此照样出计划。
    """
    from workflows.auto_route import route
    from workflows.compose import build_plan
    from workflows.library import TemplateLibrary
    import json as _json

    lib = TemplateLibrary()
    lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    tpls = lib.list()

    class _L:
        def __init__(self, r):
            self.r = r

        def chat(self, system=None, user=None, **kw):
            return self.r

    d = route("帮我扫描一个方向", tpls, _L(_json.dumps({
        "use_workflow": True, "name": "literature_map", "confidence": 0.3,
        "params": {"topic": "RAG", "max_results": 8}})))
    # 判准本身不放行（护栏不能被削弱）
    assert d.use_workflow is False
    assert d.tentative_name == "literature_map", \
        "低置信度时选中的模板不该被丢掉"
    assert d.tentative_params.get("topic") == "RAG"

    p = build_plan(d, tpls)
    assert p.template == "literature_map"
    assert p.needs_confirmation is True, \
        "低置信度出计划后必须标记为待确认，否则又是死代码"


def test_high_confidence_never_holds():
    """高置信度路径行为不变 —— 不引入新的等待。"""
    from workflows.auto_route import route
    from workflows.compose import build_plan
    from workflows.library import TemplateLibrary
    import json as _json

    lib = TemplateLibrary()
    lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    tpls = lib.list()

    class _L:
        def __init__(self, r):
            self.r = r

        def chat(self, system=None, user=None, **kw):
            return self.r

    d = route("帮我做一次领域全貌扫描", tpls, _L(_json.dumps({
        "use_workflow": True, "name": "literature_map", "confidence": 0.9,
        "params": {"topic": "RAG"}})))
    p = build_plan(d, tpls)
    assert d.use_workflow is True
    assert p.needs_confirmation is False, "高置信度不该挂起"


def test_tentative_with_hallucinated_name_is_not_offered():
    """tentative 名不在候选里时，不能当成可确认的计划。"""
    from workflows.compose import build_plan
    from workflows.auto_route import RouteDecision
    d = RouteDecision(use_workflow=False, confidence=0.3,
                      tentative_name="我编的模板", tentative_params={})
    p = build_plan(d, TEMPLATES_FOR_TENTATIVE)
    assert p.template is None
    assert not p.usable


TEMPLATES_FOR_TENTATIVE = []
