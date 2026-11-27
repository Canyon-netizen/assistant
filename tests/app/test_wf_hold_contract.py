"""挂起链路端到端：事件、上下文、UI 三处必须一致。

## 这次补的两个真缺口

1. **workflow_hold 事件前端根本没处理**。上一轮 UI 全靠
   `workflow_routing` 里的 `awaiting_confirm` 顺带渲染 —— 那是隐式的
   顺序依赖：SSE 断在两个事件中间、「待确认」UI 就凭空消失，
   而用户以为工作流已经在跑了。

2. **挂起后 message_for_llm 没被设置**。它原本只在工作流跑完后才赋值。
   不设的话 LLM 拿到空上下文，照着用户的原始问题凭空编答案 ——
   界面上一张"待确认"卡，下面却是一份言之凿凿的回答，
   而实际上什么都没查。

第 2 条和之前修的「三步全绿但零产出」是同一类：系统状态没传达到
该知道的那一层。
"""
import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

CHAT_PY = _ROOT / "app" / "backend" / "chat.py"
CHAT_JS = _ROOT / "app" / "frontend" / "js" / "chat.js"


@pytest.fixture(scope="module")
def chat_src():
    return CHAT_PY.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def js_src():
    return CHAT_JS.read_text(encoding="utf-8")


# ────────── 1. 挂起后 LLM 必须知道没跑 ──────────

def test_hold_sets_message_for_llm(chat_src):
    """挂起分支里必须给 message_for_llm 赋值。

    缺了它 LLM 拿到空上下文，会照着原始问题编造检索结果。
    """
    i = chat_src.find('"type": "workflow_hold"')
    assert i > 0, "找不到 workflow_hold 事件"
    seg = chat_src[i:i + 2200]
    assert "message_for_llm" in seg, \
        "挂起后没设置 message_for_llm —— LLM 会凭空编答案"
    assert "context_text" in seg, "挂起后没往 context_text 里写说明"


def test_hold_prompt_forbids_fabrication(chat_src):
    """给 LLM 的指令必须明确禁止编造。"""
    i = chat_src.find('"type": "workflow_hold"')
    seg = chat_src[i:i + 2200]
    assert "不要编造" in seg or "绝对不要编造" in seg, \
        "提示词里没禁止编造，模型会自行发挥"


def test_hold_context_says_not_executed(chat_src):
    """注入的上下文必须说清「还没执行」。"""
    i = chat_src.find('"type": "workflow_hold"')
    seg = chat_src[i:i + 2200]
    assert "尚未执行" in seg or "还没有执行" in seg, \
        "上下文里没说明「尚未执行」"


def test_hold_lists_params_for_llm(chat_src):
    """参数也要带给 LLM —— 它要告诉用户计划用什么参数。"""
    i = chat_src.find('"type": "workflow_hold"')
    seg = chat_src[i:i + 2200]
    assert "items" in seg and "value" in seg, \
        "挂起的参数没进上下文，LLM 无法告知用户计划内容"


# ────────── 2. 前端必须处理 workflow_hold ──────────

def test_frontend_handles_workflow_hold_event(js_src):
    """SSE 分发器里必须有 workflow_hold 分支。"""
    assert "msg.type === 'workflow_hold'" in js_src, \
        "workflow_hold 事件无人处理 —— 靠隐式顺序依赖太脆"
    assert "renderWorkflowHold" in js_src


def test_render_workflow_hold_exists(js_src):
    assert "function renderWorkflowHold" in js_src


def test_hold_render_does_not_duplicate_card(js_src):
    """已有编排卡时只补标记，不重画 —— 否则出现两张卡。"""
    i = js_src.find("function renderWorkflowHold")
    assert i > 0
    seg = js_src[i:i + 1500]
    assert "data-plan-id" in seg, "没有 plan_id 去重逻辑"
    assert "if (existing)" in seg, "已有卡时不该重画"


def test_routing_card_carries_plan_id_marker(js_src):
    """编排卡要打 data-plan-id，供 workflow_hold 去重。"""
    i = js_src.find("function renderWorkflowRouting")
    seg = js_src[i:i + 2500]
    assert "data-plan-id" in seg, "编排卡没打 plan_id 标记"


def test_hold_render_rejects_missing_plan_id(js_src):
    """没有 plan_id 就别渲染 —— 无法去重，画出来必然重复。"""
    i = js_src.find("function renderWorkflowHold")
    seg = js_src[i:i + 1200]
    assert "if (!planId) return" in seg, "缺 plan_id 时应直接返回"


# ────────── 3. 挂起与直跑的互斥 ──────────

def test_hold_and_execute_are_mutually_exclusive(chat_src):
    """挂起与执行必须互斥，且**两个分支都必须在顶层**。

    2026-10-01 实测踩过：挂起代码原本写在 `if decision.use_workflow and
    decision.name:` 内部。而低置信度时 route() 判准恰恰是
    use_workflow=False / name=None —— 挂起分支永远进不去，
    实测 workflow_hold 一条都没发，工作流没跑（对）但也没挂起（错），
    用户意图被静默丢弃。

    所以这里锁两件事：
      1. 挂起的判据里**不能**出现 use_workflow
      2. 执行分支必须显式检查 not awaiting_confirm
    """
    # 1) 挂起判据不得依赖 use_workflow
    #    判据在 workflow_hold 事件**之前**（事件是分支体的一部分），
    #    所以要从事件位置往前找。从往后找会抓到执行分支的 if ——
    #    那样断言就成了「执行分支不许提 use_workflow」，语义完全错了。
    #
    #    判据可能是多行反斜杠续行，逐行扫描会在第一行就断掉，所以直接取
    #    「最后一个 if 起点」到「try:」之间的原文。
    i = chat_src.find('"type": "workflow_hold"')
    # 往回找**顶层**的挂起判据：以 12 空格缩进的 if 为界
    # （12 = 三层 try/if 的缩进）。窗口要给够：事件前有若干注释与 yield。
    before = chat_src[max(0, i - 2500):i]
    hits = [m.start() for m in re.finditer(r"\n            if ", before)]
    assert hits, "找不到顶层挂起判据（12 空格缩进的 if）"
    guard_src = before[hits[-1]:]
    assert "use_workflow" not in guard_src, \
        "挂起判据不能依赖 use_workflow —— 低置信度时它是 False，挂起会进不去"
    assert "needs_confirmation" in guard_src
    assert "try:" in guard_src, "判据后面应该跟着 try"

    # 2) 执行分支（在 workflow_hold 之后）必须显式排除挂起态
    seg = chat_src[i:i + 3000]
    m2 = re.search(r'if (decision\.use_workflow and decision\.name[^\n]*'
                   r'\\\n[^\n]*awaiting_confirm[^\n]*):', seg)
    assert m2, "执行分支必须检查 not awaiting_confirm，否则挂起后仍会跑一遍"
    assert "not payload.get(\"awaiting_confirm\")" in m2.group(1)


def test_execution_branch_is_top_level_not_nested_under_hold(chat_src):
    """执行分支不能挂在挂起分支内部。

    挂起失败时要能照旧跑（不能因为确认机制坏了就不干活），
    所以两者必须是并列关系而不是嵌套。
    """
    i = chat_src.find('"type": "workflow_hold"')
    seg = chat_src[i:i + 3200]
    # 挂起块结束（except 处理失败）之后，执行分支应以更浅的缩进出现
    hold_end = seg.find("hold_error")
    assert hold_end > 0, "找不到挂起失败的 except"
    after = seg[hold_end:]
    m = re.search(r'\n(\s*)if decision\.use_workflow', after)
    assert m, "挂起块之后找不到执行分支"
    hold_indent = len(re.search(r'\n(\s*)except Exception as e:',
                                seg[:hold_end + 200]).group(1))
    assert len(m.group(1)) <= hold_indent, (
        "执行分支缩进（%d）比挂起 except（%d）还深 —— 两者被嵌套了"
        % (len(m.group(1)), hold_indent))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
