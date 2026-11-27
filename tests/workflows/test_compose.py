"""workflows.compose：一句话 → 可见可改的执行计划。

## 为什么要有这层

`route()` 早就在自动路由里工作了，但它有个隐蔽的缺口：
`decision.params` 算好并随 SSE 推给了前端，而
`renderWorkflowRouting()` 只渲染 name/reason/confidence —— **参数直接消失了**。

后果不是"少个功能"，而是**不可控**：用户看到系统替他决定了检索 8 篇、
选了哪个工作流，却看不见、改不了，跑完才发现参数不对，代价已经付了。

本文件锁住的契约：

1. compose **不新造判准** —— 只包装 route()，两者判准不能漂移
2. 每个参数都要标出**来源**（模型填 / 默认值 / 用户改 / 缺省）
3. 模型编不存在的模板名时，**照实说**而不是当没这回事
4. 陌生参数必须丢弃（模型很爱自己加键）
5. 只提供 plan()，**刻意不提供"一步到位直接跑"** —— 那会把可见性又关掉
"""
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.compose import (  # noqa: E402
    SRC_DEFAULT, SRC_MISSING, SRC_MODEL,
    Plan, PlanStep, apply_overrides, build_plan, plan,
)
from workflows.auto_route import RouteDecision  # noqa: E402
from workflows.library import TemplateLibrary  # noqa: E402


# ────────── 假模板与假 LLM（不依赖网络 / 磁盘模板）──────────

class FakeTemplate:
    def __init__(self, name, description="", params=None, tags=None):
        self.name = name
        self.description = description
        self.tags = tags or []
        self.spec = {"params": params or {}}


def _tpl_params(**kw):
    return {k: {"default": v, "description": d}
            for k, (v, d) in kw.items()}


TEMPLATES = [
    FakeTemplate("lit_map", "领域扫描",
                 _tpl_params(topic=("machine learning", "研究方向"),
                             max_results=(8, "每路取几篇"),
                             bib_out=("out.bib", "输出路径"))),
    FakeTemplate("deep_read", "单篇精读",
                 _tpl_params(arxiv_id=("1706.03762", "论文 arXiv ID"))),
]


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def chat(self, system=None, user=None, **kw):
        self.calls += 1
        return self.reply


def _llm_for(payload):
    return FakeLLM(json.dumps(payload, ensure_ascii=False))


# ────────── 参数来源必须标出来 ──────────

def test_model_filled_value_marked_as_model():
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "controllable diffusion"},
    }))
    item = [i for i in p.items if i.key == "topic"][0]
    assert item.source == SRC_MODEL
    assert item.value == "controllable diffusion"


def test_default_value_marked_as_default_not_model():
    """模型没给 max_results，用了模板默认值 —— 必须标成 default。

    这是本模块的核心价值：默认兜底与模型抽取在结果里长得一模一样，
    用户分不清就无从判断该不该信。
    """
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    item = [i for i in p.items if i.key == "max_results"][0]
    assert item.source == SRC_DEFAULT
    assert item.value == 8


def test_missing_default_marked_as_missing():
    tpls = [FakeTemplate("x", "d", {"weird": {"description": "无默认"}},
                         )]
    p = plan("跑一个足够长的任务描述", tpls, _llm_for({
        "use_workflow": True, "name": "x", "confidence": 0.9, "params": {},
    }))
    item = [i for i in p.items if i.key == "weird"][0]
    assert item.source == SRC_MISSING
    assert item.value is None


def test_value_equal_to_default_is_marked_default():
    """模型填的值恰好等于默认值时，标成 default 更诚实。

    标成 model 会让用户以为模型真的判断过这一项，而它只是碰巧。
    """
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"max_results": 8},          # 恰好等于模板默认值
    }))
    item = [i for i in p.items if i.key == "max_results"][0]
    assert item.source == SRC_DEFAULT


def test_every_declared_param_appears_in_plan():
    """模板声明的参数必须**全部**出现在计划里，缺的也要列出来。"""
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    keys = {i.key for i in p.items}
    assert keys == {"topic", "max_results", "bib_out"}


# ────────── 陌生参数必须丢弃 ──────────

def test_unknown_params_from_model_are_dropped():
    """模型很爱自己加键。不丢会一路传到 skill 才炸。"""
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x", "bogus": 1, "另一个乱加的": "y"},
    }))
    assert "bogus" not in p.params()
    assert "另一个乱加的" not in p.params()


def test_overrides_reject_unknown_keys():
    """用户/前端传了计划里没有的键，同样丢掉。"""
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    p2 = apply_overrides(p, {"topic": "y", "不存在的键": 1})
    assert p2.params()["topic"] == "y"
    assert "不存在的键" not in p2.params()


def test_overrides_ignore_none():
    """传 None 不该把参数清空 —— 那是"没改"而不是"改成空"。"""
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    p2 = apply_overrides(p, {"topic": None})
    assert p2.params()["topic"] == "x"


# ────────── 用户改动的来源要标出来 ──────────

def test_user_override_marked_as_user():
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    p2 = apply_overrides(p, {"max_results": 3})
    item = [i for i in p2.items if i.key == "max_results"][0]
    assert item.source == "user"
    assert item.value == 3


def test_apply_overrides_does_not_mutate_original():
    """原计划不能被就地改掉 —— 用户可能「改主意」回退。"""
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    before = p.params()["max_results"]
    apply_overrides(p, {"max_results": 3})
    assert p.params()["max_results"] == before


# ────────── 幻觉模板名要照实说 ──────────

def test_hallucinated_template_is_reported_not_executed():
    p = plan("随便分析点东西", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "我编的模板", "confidence": 0.95,
    }))
    assert p.usable is False
    assert p.template_exists is False
    # 幻觉出来的名字必须留着 —— 丢掉就分不清「模型幻觉」与「没匹配上」
    assert p.hallucinated_name == "我编的模板"
    assert "我编的模板" in (p.fallback or "")
    assert "我编的模板" in p.render()


def test_low_confidence_plan_needs_confirmation():
    """低置信度仍出计划（用户还能手动用），但标出需要确认。"""
    p = plan("帮我扫描一下这个方向吧", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.3,
        "params": {"topic": "x"},
    }))
    # route() 阈值会先拦下，这里验证 build_plan 层面的标记
    assert p.template is None or p.needs_confirmation


def test_build_plan_marks_low_confidence_directly():
    """直接给一个低置信 decision，绕开 route() 的阈值。"""
    d = RouteDecision(use_workflow=True, name="lit_map", confidence=0.3,
                      params={"topic": "x"})
    p = build_plan(d, TEMPLATES, low_confidence=0.6)
    assert p.needs_confirmation is True
    assert p.usable is True, "模板真实存在就该能用，只是要确认"


def test_no_workflow_decision_yields_empty_plan():
    p = plan("解释一下注意力机制", TEMPLATES, _llm_for({
        "use_workflow": False, "confidence": 0.1, "reason": "只是概念解释",
    }))
    assert p.usable is False
    assert p.items == []
    assert p.fallback


# ────────── 可见性：render 必须把来源和风险说清楚 ──────────

def test_render_shows_param_sources():
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    }))
    text = p.render()
    assert "模型填写" in text
    assert "默认值" in text
    assert "lit_map" in text


def test_render_warns_when_confirmation_needed():
    d = RouteDecision(use_workflow=True, name="lit_map", confidence=0.3,
                      params={"topic": "x"})
    text = build_plan(d, TEMPLATES, low_confidence=0.6).render()
    assert "确认" in text


def test_plan_does_not_execute_anything():
    """plan() 只出计划，绝不能顺手把工作流跑了。

    这是刻意的 API 约束：没有 plan_and_run 之类的便捷封装，
    想跑必须显式两步。可见性一被关掉就白做了。
    """
    llm = _llm_for({
        "use_workflow": True, "name": "lit_map", "confidence": 0.9,
        "params": {"topic": "x"},
    })
    p = plan("帮我扫描可控扩散生成方向", TEMPLATES, llm)
    assert p.usable
    # plan 只调 LLM 判型那一次，不该有第二次调用（那是执行）
    assert llm.calls == 1, "plan() 调了 %d 次 LLM" % llm.calls


# ────────── 真实模板目录 ──────────

def test_real_templates_all_have_descriptions():
    """6 个模板都得有 description —— 没描述就没法选型。"""
    lib = TemplateLibrary()
    n = lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    assert n >= 6, "模板数量异常: %d" % n
    missing = [t.name for t in lib.list() if not (t.description or "").strip()]
    assert not missing, "缺 description 的模板: %s" % missing


def test_real_templates_all_declare_params():
    lib = TemplateLibrary()
    lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    bad = []
    for t in lib.list():
        spec = t.spec or {}
        params = spec.get("params") or {}
        if not params:
            bad.append(t.name)
    assert not bad, "没有声明 params 的模板: %s" % bad


def test_real_template_plan_end_to_end():
    """用真实模板跑一遍 plan —— 确认 build_candidates 吃得下真 spec。"""
    lib = TemplateLibrary()
    lib.load_from_directory(str(_ROOT / "workflows" / "templates"))
    tpls = lib.list()
    target = [t.name for t in tpls if t.name == "literature_map"]
    if not target:
        pytest.skip("literature_map 模板不存在")
    p = plan("帮我做一次领域全貌扫描", tpls, _llm_for({
        "use_workflow": True, "name": "literature_map", "confidence": 0.9,
        "params": {"topic": "RAG", "max_results": 6},
    }))
    assert p.usable
    assert p.params()["topic"] == "RAG"
    assert p.params()["max_results"] == 6
    assert {i.key for i in p.items} >= {"topic", "max_results"}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
