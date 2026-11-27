"""workflow_routing 事件必须带 items —— 端到端锁。

## 这次踩的坑（真实断链，不是假想）

前端的 `renderWorkflowRouting()` 改成读 `payload.items` 画参数区了，
CSS 也补了，node 测试 11 例全绿 —— **但页面上的参数区永远是空的**。

原因：`chat.py` 发的是 `{"type": "workflow_routing", **decision.to_dict()}`，
而 `RouteDecision.to_dict()` 里**根本没有 items 字段**。前端读一个
永远不存在的 key，拿到的 `undefined` 走 `|| []` 变成空数组，
于是参数区静默不渲染 —— 没有任何报错。

这和 2026-09-30 修的「三步全绿但零产出」是同一类：
**接了、看起来通了、实际上信号从没到过**。

所以这里直接验 SSE payload 的字段，而不是验前端。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.auto_route import RouteDecision  # noqa: E402
from workflows.compose import build_plan  # noqa: E402
from workflows.library import TemplateLibrary  # noqa: E402


def _templates():
    lib = TemplateLibrary()
    lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    return lib.list()


# ── 契约：SSE payload 必须有哪些字段 ──

def test_routing_payload_contains_items():
    """前端要画参数区，事件里就必须真的有 items。"""
    d = RouteDecision(use_workflow=True, name="literature_map",
                      params={"topic": "RAG", "max_results": 6},
                      confidence=0.9, reason="要扫描一个方向")
    plan = build_plan(d, _templates())
    payload = {"type": "workflow_routing", **d.to_dict(),
               "items": [i.to_dict() for i in plan.items],
               "needs_confirmation": plan.needs_confirmation}
    assert "items" in payload, "payload 缺 items -> 前端参数区永远空"
    assert payload["items"], "items 不该是空数组（有参数却没有 items）"
    keys = {i["key"] for i in payload["items"]}
    assert {"topic", "max_results"} <= keys


def test_items_carry_source():
    """每个 item 必须带 source，否则用户分不清模型填的和默认值兜的。"""
    d = RouteDecision(use_workflow=True, name="literature_map",
                      params={"topic": "RAG"}, confidence=0.9)
    plan = build_plan(d, _templates())
    for it in plan.items:
        assert it.source in ("model", "default", "user", "missing"), \
            "未知来源 %r" % it.source
        assert it.label, "每个参数都要有人能看懂的名字"


def test_needs_confirmation_is_present():
    """前端靠这个字段提示「先确认再跑」，缺了就静默不提示。"""
    d = RouteDecision(use_workflow=True, name="literature_map",
                      params={"topic": "RAG"}, confidence=0.9)
    plan = build_plan(d, _templates())
    assert isinstance(plan.needs_confirmation, bool)


def test_no_workflow_yields_empty_items():
    """没走编排时 items 为空是正常的 —— 前端不该画参数区。"""
    d = RouteDecision(use_workflow=False, confidence=0.1,
                      fallback="模型判断不需要编排")
    plan = build_plan(d, _templates())
    assert plan.items == []
    assert not plan.usable


def test_hallucinated_name_survives_to_payload():
    """幻觉模板名必须一路传到 SSE 事件。"""
    d = RouteDecision(use_workflow=False, confidence=0.9,
                      hallucinated_name="citation-verification-v2",
                      fallback="模型指定的模板不在候选里")
    payload = {"type": "workflow_routing", **d.to_dict()}
    assert payload.get("hallucinated_name") == "citation-verification-v2", \
        "幻觉名没到事件里 -> 前端分不清「模型幻觉」与「没匹配上」"


# ── chat.py 真的把 items 拼进去了（防回归）──────────

def test_chat_py_builds_routing_payload_with_items():
    """直接读 chat.py 源码，确认接线没被改掉。

    不跑真实 SSE（要 LLM），改成断言那段代码里确实出现了 items 键。
    这是最省事也最不容易失效的做法：改代码时这一条会红。
    """
    src = (_ROOT / "app" / "backend" / "chat.py").read_text(encoding="utf-8")
    i = src.find('"type": "workflow_routing"')
    assert i > 0, "找不到 workflow_routing 事件"
    # 往前看 900 字符，接线代码就在附近
    window = src[max(0, i - 900):i + 200]
    assert '"items"' in window, (
        "workflow_routing 事件附近没有 items 赋值 —— "
        "前端参数区会静默不渲染")
    assert "needs_confirmation" in window, (
        "缺 needs_confirmation —— 低置信度时不会提示确认")


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
