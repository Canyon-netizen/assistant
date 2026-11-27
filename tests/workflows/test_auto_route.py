"""workflows.auto_route 的护栏测试。

每条护栏都对应一个具体的"编排反而有害"的场景，不是预防性写测试。
"""
from __future__ import annotations

import json

import pytest

from workflows.auto_route import (DEFAULT_MIN_CONFIDENCE, RouteDecision,
                                  _parse_json_object, build_candidates, route)


class FakeLLM:
    """按预设返回内容；记录收到的 system/user 以便断言提示词。"""

    def __init__(self, reply: str):
        self.reply = reply
        self.calls = []

    def chat(self, system: str = "", user: str = "", **kw):
        self.calls.append({"system": system, "user": user})
        return self.reply


class FakeTemplate:
    def __init__(self, name, description="", tags=None, params=None, steps=None):
        self.name = name
        self.description = description
        self.tags = tags or []
        self.spec = {"params": params or {},
                     "steps": steps or [{"id": "a", "skill": "arxiv_search"}]}


TEMPLATES = [
    FakeTemplate("daily_paper_digest", "每日论文摘要（检索 + 总结）",
                 tags=["arxiv", "summary"],
                 params={"topic": {"default": "machine learning",
                                   "description": "检索主题"},
                         "max_results": {"default": 5, "description": "最多取几篇"}}),
    FakeTemplate("paper_ingest", "论文入库（搜索 → 下载 → 索引）",
                 tags=["ingest"],
                 params={"query": {"default": "transformer", "description": "关键词"}}),
]


def _ok(name="daily_paper_digest", conf=0.9, params=None, reason="消息明确要求检索并总结论文"):
    return json.dumps({"use_workflow": True, "name": name, "params": params or {},
                       "confidence": conf, "reason": reason})


# ────────────── 正常路径 ──────────────

def test_routes_when_model_is_confident():
    llm = FakeLLM(_ok(params={"topic": "diffusion", "max_results": 3}))
    d = route("帮我检索扩散模型的最新论文并总结", TEMPLATES, llm)
    assert d.use_workflow is True
    assert d.name == "daily_paper_digest"
    assert d.params["topic"] == "diffusion"
    assert d.params["max_results"] == 3
    assert d.confidence == pytest.approx(0.9)


def test_fills_missing_params_with_defaults():
    llm = FakeLLM(_ok(params={"topic": "diffusion"}))
    d = route("检索并总结扩散模型论文", TEMPLATES, llm)
    assert d.params["max_results"] == 5, "没给的参数应回落到模板默认值"


def test_drops_params_not_declared_by_template():
    """模型很爱自己加参数。模板没声明的一律丢掉。"""
    llm = FakeLLM(_ok(params={"topic": "x", "max_results": 2, "evil": "boom"}))
    d = route("检索并总结论文", TEMPLATES, llm)
    assert "evil" not in d.params


def test_confidence_given_as_percentage_is_normalised():
    llm = FakeLLM(_ok(conf=85))
    d = route("检索并总结论文综述", TEMPLATES, llm)
    assert d.use_workflow is True
    assert d.confidence == pytest.approx(0.85)


# ────────────── 护栏 1：判不准就不编排 ──────────────

def test_low_confidence_does_not_route():
    llm = FakeLLM(_ok(conf=0.4))
    d = route("随便看看扩散模型相关的论文", TEMPLATES, llm)
    assert d.use_workflow is False
    assert "置信度" in d.fallback


def test_confidence_exactly_at_threshold_routes():
    llm = FakeLLM(_ok(conf=DEFAULT_MIN_CONFIDENCE))
    assert route("检索并总结扩散模型论文", TEMPLATES, llm).use_workflow is True


def test_model_says_no_then_no_route():
    llm = FakeLLM(json.dumps({"use_workflow": False, "name": None, "params": {},
                              "confidence": 0.2, "reason": "只是闲聊"}))
    d = route("帮我把这段数据做个统计分析", TEMPLATES, llm)
    assert d.use_workflow is False
    assert d.reason == "只是闲聊"


def test_invented_template_name_is_rejected():
    """模型编一个不存在的模板名 → 当作不编排，不能去跑一个不存在的流程。"""
    llm = FakeLLM(_ok(name="不存在的流程"))
    d = route("检索并总结论文", TEMPLATES, llm)
    assert d.use_workflow is False
    assert "不在候选里" in d.fallback


def test_greeting_never_routes_and_never_calls_llm():
    """寒暄不该为它烧一次 LLM 调用。"""
    llm = FakeLLM(_ok())
    for msg in ("你好", "hi", "在吗", "谢谢！", "test"):
        d = route(msg, TEMPLATES, llm)
        assert d.use_workflow is False, f"{msg} 不该编排"
    assert llm.calls == [], "寒暄不该触发 LLM 调用"


def test_too_short_message_never_routes():
    llm = FakeLLM(_ok())
    assert route("总结", TEMPLATES, llm).use_workflow is False
    assert llm.calls == []


# ────────────── 护栏 2：出问题就退回普通对话 ──────────────

def test_non_json_output_falls_back():
    llm = FakeLLM("我觉得应该先检索一下再总结。")
    d = route("帮我看看扩散模型的论文", TEMPLATES, llm)
    assert d.use_workflow is False
    assert "JSON" in d.fallback


def test_json_wrapped_in_code_fence_is_accepted():
    llm = FakeLLM("```json\n" + _ok() + "\n```")
    assert route("检索并总结扩散模型论文", TEMPLATES, llm).use_workflow is True


def test_json_with_leading_prose_is_accepted():
    llm = FakeLLM("好的，我的判断是：" + _ok())
    assert route("检索并总结扩散模型论文", TEMPLATES, llm).use_workflow is True


def test_llm_raising_does_not_propagate():
    class Boom:
        def chat(self, *a, **k):
            raise RuntimeError("网络炸了")

    d = route("帮我检索并总结论文", TEMPLATES, Boom())
    assert d.use_workflow is False
    assert "路由判断异常" in d.fallback


def test_no_llm_does_not_route():
    d = route("帮我检索并总结论文", TEMPLATES, None)
    assert d.use_workflow is False
    assert "LLM" in d.fallback


def test_no_templates_does_not_route():
    llm = FakeLLM(_ok())
    d = route("帮我检索并总结论文", [], llm)
    assert d.use_workflow is False
    assert llm.calls == []


def test_empty_message_does_not_route():
    llm = FakeLLM(_ok())
    for m in ("", "   ", None):
        assert route(m, TEMPLATES, llm).use_workflow is False


def test_client_with_single_arg_chat_signature_still_works():
    class OneArg:
        def __init__(self):
            self.got = None

        def chat(self, user):
            self.got = user
            return _ok()

    c = OneArg()
    d = route("检索并总结扩散模型论文", TEMPLATES, c)
    assert d.use_workflow is True
    assert c.got


# ────────────── 提示词本身 ──────────────

def test_router_prompt_lists_real_template_names():
    llm = FakeLLM(_ok())
    route("检索并总结扩散模型论文", TEMPLATES, llm)
    user = llm.calls[0]["user"]
    assert "daily_paper_digest" in user and "paper_ingest" in user
    assert "diffusion" in user or "扩散" in user
    sysmsg = llm.calls[0]["system"]
    assert "宁可" in sysmsg, "提示词里要写明宁可回答不编排"


def test_candidates_carry_param_schema():
    c = build_candidates(TEMPLATES)
    by_name = {c["name"]: c for c in c}
    assert by_name["daily_paper_digest"]["params"]["max_results"]["default"] == 5
    assert "skill" in by_name["daily_paper_digest"]["step_types"]


# ────────────── 解析器 ──────────────

@pytest.mark.parametrize("text,expect_ok", [
    ('{"a":1}', True),
    ('```json\n{"a":1}\n```', True),
    ('前缀 {"a":1} 后缀', True),
    ('{"a":1', False),
    ('[1,2,3]', False),
    ('no json here', False),
    ('', False),
])
def test_parse_json_object(text, expect_ok):
    got = _parse_json_object(text)
    assert (got is not None) is expect_ok


# ────────────── 回归：签名降级（2026-09-30 浏览器端到端时踩到） ──────────────

def test_two_arg_client_receives_prompt_as_user_not_system():
    """回归：降级调用曾写成 `llm.chat(user)` —— 那会把提示词当成
    **system** 位置参数（chat(system, user) 的第一个位置是 system）传过去。

    后果不是"结果不准"，而是整轮路由判断抛 TypeError → 无条件退回普通对话，
    一次都没成功过，而且错误被 except 吞掉、外部只看到"未编排"。
    """
    seen = {}

    class TwoArg:
        def chat(self, system="", user=""):
            seen["system"] = system
            seen["user"] = user
            return _ok()

    d = route("帮我检索并总结扩散模型论文", TEMPLATES, TwoArg())
    assert d.use_workflow is True
    assert seen["user"].startswith("可选工作流："), "提示词必须落在 user 上"
    assert "工作流路由器" in seen["system"], "系统提示词必须落在 system 上"


def test_client_rejecting_keyword_args_falls_back_to_positional():
    """只认位置参数的客户端也要能用。"""
    class PositionalOnly:
        def chat(self, a, b):
            return _ok() if "可选工作流" in b else "nope"

    d = route("帮我检索并总结扩散模型论文", TEMPLATES, PositionalOnly())
    assert d.use_workflow is True


def test_all_signatures_failing_raises_typeerror_not_silent():
    """三种签名都不匹配时抛 TypeError，由 route() 的兜底转成"不编排"。

    这里断言的是 _call_llm 本身会抛，而不是静默返回空串 ——
    静默返回空串会被当成"抠不出 JSON"，把签名 bug 伪装成模型输出问题。
    """
    from workflows.auto_route import _call_llm

    class Nope:
        def chat(self, a, b, c, d):
            return "x"

    with pytest.raises(TypeError):
        _call_llm(Nope(), "sys", "usr")
