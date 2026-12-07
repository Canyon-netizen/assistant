r"""Tests for citation_check 的 explanation 接线（agents.explainer.CheckExplainer）。

这一组盯的是**投递**，不是纯函数：
- 解释必须真的出现在 run() 的返回值里，且带着具体 issue 的信息；
- 喂给 explainer 的每条 dict 必须自带 explainer 认识的 verdict
  （pass/fail/uncertain），绝不会是 citation_check 的 passed/failed
  —— 后者会让「全部有问题」退化成「所有检查都不确定」；
- issues 为空时**不许**出现 explanation（explainer 对空列表会输出
  「共执行 0 项检查（无）。所有检查均通过。」配「置信度: 100.0%」）；
- explainer 抛异常不许带倒 citation_check；
- 加解释不许让原有的任何一个键消失或改值。
"""
from __future__ import annotations

import pytest

import agents.explainer as explainer_mod
from skills.research.citation_check import _explanation_for, run

# 一段同时踩中 warning（引用编号过大）和 error（URL 缺 domain）的文本。
# 实测 FactChecker 对它报 2 条 issue：citation_format/warning +
# url_malformed/error ⇒ verdict=failed, valid=False。
BROKEN_TEXT = (
    "See [99] and a bad link http://x plus arXiv:1706.03762 and [3].")
# 有可核查项、但一条问题都没有（⇒ 走的是「查了、都好」那条路，不是 not_checked）
CLEAN_TEXT = "Attention is all you need [1]."


@pytest.fixture
def fed(monkeypatch):
    """返回 list：explainer 实际收到的每条 dict（真生产路径，不是手工构造的）。"""
    captured: list = []
    real = explainer_mod.CheckExplainer

    class Spy(real):
        def explain_simple(self, check_results):
            captured.extend(check_results)
            return real.explain_simple(self, check_results)

    monkeypatch.setattr(explainer_mod, "CheckExplainer", Spy)
    return captured


class Boom:
    """explainer 崩了 —— 用来验「解释层挂掉不许带倒核查本身」。"""

    RAISE_AT = "__init__"

    def __init__(self, *a, **k):
        if Boom.RAISE_AT == "__init__":
            raise RuntimeError("explainer 构造失败（变异注入）")
        self._real = explainer_mod.CheckExplainer

    def explain_simple(self, check_results):
        raise RuntimeError("explainer 渲染失败（变异注入）")


# ── 1. 有 issues 时产出 explanation，且带着具体信息 ──
def test_explanation_lists_rule_severity_and_message(fed):
    out = run(text=BROKEN_TEXT)

    assert "explanation" in out, "有 issues 却没产出解释 —— 接线没生效"
    md = out["explanation"]
    assert isinstance(md, str) and md.strip()

    # 哪条规则
    assert "`citation_format`" in md
    assert "`url_malformed`" in md
    # 严重度（explainer 自己不渲染 severity 字段，靠调用点带进去）
    assert "[warning]" in md
    assert "[error]" in md
    # message 片段
    assert "引用编号过大" in md
    assert "URL 缺少 domain" in md


def test_explanation_shows_evidence(fed):
    """details / span 也要能进去 —— 只印 message 会丢掉「命中了什么」。"""
    out = run(text=BROKEN_TEXT)
    assert "max_bracket_citation=99" in out["explanation"]


def test_explanation_claim_states_real_verdict(fed):
    """claim 必须带**本次核查真实的** verdict。

    ⚠ 这是对 explainer 已知缺陷的绕行：它的「**判定**: ✅ 通过」是
    `_step_verdict_key()` 拿关键词（矛盾/不符/未找到）在渲染文本里猜的，
    实测真实的 url_malformed error 也会被判成「✅ 通过 / 所有检查均通过」。
    修 explainer 之前，把权威判定放在 claim 里（它少数原样取用的字段之一），
    好让屏幕上至少有一句是真话。explainer 修好后可以撤掉这条。
    """
    out = run(text=BROKEN_TEXT)
    assert out["verdict"] == "failed"
    assert "本次判定：failed" in out["explanation"]


# ── 2. verdict 映射：绝不能是 passed / failed ──
def test_fed_issue_verdicts_are_explainer_vocabulary(fed):
    run(text=BROKEN_TEXT)

    assert fed, "explainer 根本没被调用"
    for d in fed:
        v = d.get("verdict")
        # agents/explainer._result_verdict 只认这三个
        assert v in ("pass", "fail", "uncertain"), "非法 verdict: %r" % (v,)
        # citation_check 的词汇一个都不许漏过去
        assert v not in ("passed", "failed", "not_checked"), (
            "把 citation_check 的 verdict 词直接喂给了 explainer：%r —— "
            "explainer 认不到，会静默退化成 uncertain" % (v,))


def test_fed_issue_verdict_follows_severity(fed):
    """severity → verdict 的映射：error=规则被违反=fail，其余=拿不准=uncertain。"""
    run(text=BROKEN_TEXT)
    by_sev = {d["severity"]: d["verdict"] for d in fed}
    assert by_sev.get("error") == "fail"
    assert by_sev.get("warning") == "uncertain"


def test_unknown_severity_is_not_guessed_as_pass(fed):
    """认不出来的 severity 一律 uncertain，不许猜成 pass。

    用一个 severity 非法的 issue 直驱**生产调用点** `_explanation_for`
    （不是手工构造一个跟生产无关的 dict 再断言自己的常量）。
    """
    md = _explanation_for({
        "verdict": "failed",
        "issues": [
            {"type": "citation_format", "severity": "critical",
             "message": "未来 FactChecker 新增的严重度", "details": {}},
            {"type": "citation_format", "severity": None,
             "message": "连 severity 都没有", "details": {}},
        ],
    })
    assert md, "非空 issues 应当产出解释"
    assert len(fed) == 2
    for d in fed:
        assert d["verdict"] == "uncertain", (
            "未知 severity 被猜成了 %r" % d["verdict"])


def test_malformed_issue_is_skipped_not_crashed(fed):
    """issues 里混进非 dict 的畸形项：不崩、不产出骗人的解释。"""
    md = _explanation_for({
        "verdict": "failed",
        "issues": ["这不是一个 dict", None],
    })
    assert md is None
    assert fed == []


# ── 3. 空 issues 时不产 explanation ──
def test_no_explanation_when_no_issues(fed):
    """查了、都没问题 ⇒ 不产解释。

    explainer 对空列表会输出「共执行 0 项检查（无）。 所有检查均通过。」
    配「置信度: 100.0%」—— 零项检查报「全部通过 / 100%」，
    是本项目最恨的「故障被渲染成肯定结论」。宁可没有。
    """
    out = run(text=CLEAN_TEXT)
    assert out["issues"] == []
    assert "explanation" not in out, "issues 为空却产出了 explanation"
    assert fed == [], "explainer 不该被调用"


@pytest.mark.parametrize("text", [
    "",                                  # 空文本
    "   ",                               # 纯空白
    "正文里没有任何可核查的东西",          # 零个可核查项
])
def test_no_explanation_on_not_checked_paths(text):
    """_not_checked 那三条提前返回的路也不该被改写。"""
    out = run(text=text)
    assert out["verdict"] == "not_checked"
    assert "explanation" not in out
    # 原有的中文原因必须还在
    assert out.get("error")


# ── 4. explainer 抛异常时 citation_check 仍正常返回 ──
@pytest.mark.parametrize("raise_at", ["__init__", "explain_simple"])
def test_explainer_failure_does_not_break_check(monkeypatch, raise_at):
    class Exploder(Boom):
        RAISE_AT = raise_at

    monkeypatch.setattr(explainer_mod, "CheckExplainer", Exploder)
    out = run(text=BROKEN_TEXT)

    assert "explanation" not in out, "explainer 崩了却还留了个 explanation 键"
    # 核查本身的返回值一个都不能少
    assert out["valid"] is False
    assert out["verdict"] == "failed"
    assert out["items_checked"] == 4
    assert len(out["issues"]) == 2
    assert {i["type"] for i in out["issues"]} == {"citation_format", "url_malformed"}


# ── 5. 反退化守卫 ──
def test_existing_keys_never_lost_and_only_explanation_added(monkeypatch):
    """加解释不许动原有的任何一个键 —— 用「关掉解释层的同一次调用」当基线。

    基线不写死一份键清单（写死的清单会挡住未来的合法新增），
    而是用同一份输入在「explainer 崩掉」时跑一次拿键集合。
    """
    class Exploder(Boom):
        RAISE_AT = "__init__"

    monkeypatch.setattr(explainer_mod, "CheckExplainer", Exploder)
    baseline = run(text=BROKEN_TEXT)
    monkeypatch.undo()                     # 还原成真实 explainer
    out = run(text=BROKEN_TEXT)

    # 一个都没少
    missing = set(baseline) - set(out)
    assert not missing, "原有键消失了: %s" % sorted(missing)
    # 只多出 explanation 这一个
    assert set(out) - set(baseline) == {"explanation"}
    # 原有键的值也一个都没变
    for k in baseline:
        assert out[k] == baseline[k], "原有键 %r 的值被改了" % k


def test_verdict_vocabulary_untouched(monkeypatch):
    """out["verdict"] 的取值不能因为接线而变（24 个测试文件在断言它）。"""
    class Exploder(Boom):
        RAISE_AT = "__init__"

    monkeypatch.setattr(explainer_mod, "CheckExplainer", Exploder)
    baseline = run(text=BROKEN_TEXT)
    monkeypatch.undo()
    out = run(text=BROKEN_TEXT)
    assert out["verdict"] == baseline["verdict"] == "failed"
    assert out["verdict"] in ("passed", "failed", "not_checked")
