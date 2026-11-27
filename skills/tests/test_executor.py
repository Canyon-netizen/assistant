r"""Tests for skills.executor — C-032 multi-skill chain execution."""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from skills.executor import (
    ChainExecutor,
    ChainResult,
    ChainStep,
    _expand_template,
)


# ─── Fake registry ───────────────────────────────────────────────────────


class FakeRegistry:
    """简单可注入的 registry：dict[skill_name] → callable。"""

    def __init__(self, skills: Dict[str, Any] = None):
        self.skills = skills or {}
        self.calls: List[Dict[str, Any]] = []

    def call(self, skill: str, **params: Any) -> Any:
        self.calls.append({"skill": skill, "params": params})
        if skill not in self.skills:
            raise KeyError(f"unknown skill: {skill}")
        handler = self.skills[skill]
        if isinstance(handler, Exception):
            raise handler
        if callable(handler):
            return handler(**params)
        return handler


# ─── 占位符展开 ──────────────────────────────────────────────────────────


class TestExpandTemplate:
    def test_no_placeholder(self):
        assert _expand_template("hello world", None, {}) == "hello world"

    def test_prev_placeholder(self):
        assert _expand_template("prev is {{prev}}", "RESULT", {}) == "prev is RESULT"

    def test_prev_none(self):
        assert _expand_template("prev is {{prev}}", None, {}) == "prev is "

    def test_ctx_placeholder(self):
        assert _expand_template("user={{ctx.user}}", None,
                                {"user": "alice"}) == "user=alice"

    def test_ctx_missing_key(self):
        """缺 key 时返回空字符串而非抛错。"""
        assert _expand_template("{{ctx.ghost}}", None, {}) == ""

    def test_multiple_placeholders(self):
        out = _expand_template(
            "{{prev}} :: {{ctx.role}}",
            {"name": "x"}, {"role": "r"},
        )
        assert out == "{'name': 'x'} :: r"

    def test_non_string_template_passthrough(self):
        assert _expand_template(42, "x", {}) == 42
        assert _expand_template(None, "x", {}) is None
        assert _expand_template({"a": 1}, "x", {}) == {"a": 1}

    def test_ctx_key_with_dots(self):
        """ctx key 可以含点（用于嵌套命名空间）。"""
        assert _expand_template(
            "{{ctx.user.name}}", None, {"user.name": "alice"}
        ) == "alice"

    def test_nested_braces_not_expanded(self):
        """单独的 {x} 不被当作占位符。"""
        assert _expand_template("{x} not placeholder", "p", {}) == "{x} not placeholder"


# ─── ChainStep / ChainResult ─────────────────────────────────────────────


class TestChainStep:
    def test_to_dict(self):
        s = ChainStep(skill="a", params_template={"k": "v"})
        assert s.to_dict() == {"skill": "a", "params_template": {"k": "v"}}


class TestChainResult:
    def test_empty(self):
        r = ChainResult()
        assert r.final_result is None
        assert r.has_error is False
        assert r.error_step is None

    def test_final_result_returns_last_step_result(self):
        r = ChainResult()
        r.steps.append({"result": "first"})
        r.steps.append({"result": "second"})
        assert r.final_result == "second"

    def test_has_error_with_error_step(self):
        r = ChainResult()
        r.steps.append({"result": "ok"})
        r.steps.append({"error": "boom"})
        assert r.has_error is True
        assert r.error_step == {"error": "boom"}

    def test_to_dict(self):
        r = ChainResult()
        r.steps.append({"result": "x"})
        r.steps.append({"error": "y"})
        d = r.to_dict()
        assert d["step_count"] == 2
        assert d["has_error"] is True
        assert d["error_step_index"] == 1


# ─── execute_chain ────────────────────────────────────────────────────────


class TestExecuteChain:
    def test_single_step(self):
        reg = FakeRegistry({"a": lambda **k: "result_a"})
        ex = ChainExecutor(reg)
        result = ex.execute_chain([ChainStep(skill="a", params_template={"q": "x"})])
        assert result.final_result == "result_a"
        assert reg.calls == [{"skill": "a", "params": {"q": "x"}}]

    def test_chained_steps_pass_prev_result(self):
        reg = FakeRegistry({
            "fetch": lambda **k: f"paper_{k['q']}",
            "parse": lambda **k: f"parsed_{k['q']}",
        })
        ex = ChainExecutor(reg)
        result = ex.execute_chain([
            ChainStep(skill="fetch", params_template={"q": "transformer"}),
            ChainStep(skill="parse", params_template={"q": "{{prev}}"}),
        ])
        # 第一步：fetch("transformer") → "paper_transformer"
        # 第二步：parse("paper_transformer") → "parsed_paper_transformer"
        assert result.final_result == "parsed_paper_transformer"
        assert reg.calls[1]["params"]["q"] == "paper_transformer"

    def test_context_referenced(self):
        reg = FakeRegistry({"a": lambda topic: f"result_{topic}"})
        ex = ChainExecutor(reg)
        result = ex.execute_chain(
            [ChainStep(skill="a", params_template={"topic": "{{ctx.topic}}"})],
            context={"topic": "ML"},
        )
        assert result.final_result == "result_ML"

    def test_error_stops_chain(self):
        """任一步错就停。"""
        reg = FakeRegistry({
            "a": lambda **k: "ok",
            "b": ValueError("bad b"),
            "c": lambda **k: "never",
        })
        ex = ChainExecutor(reg)
        result = ex.execute_chain([
            ChainStep(skill="a"),
            ChainStep(skill="b"),
            ChainStep(skill="c"),
        ])
        assert result.has_error
        assert "bad b" in result.error_step["error"]
        # c 没执行
        skills_called = [s["skill"] for s in reg.calls]
        assert "c" not in skills_called

    def test_on_step_callback(self):
        reg = FakeRegistry({"a": lambda **k: "r1", "b": lambda **k: "r2"})
        ex = ChainExecutor(reg)
        seen: List[Dict[str, Any]] = []
        ex.execute_chain(
            [ChainStep(skill="a"), ChainStep(skill="b")],
            on_step=lambda i, s: seen.append({"i": i, "skill": s["skill"]}),
        )
        assert seen == [{"i": 0, "skill": "a"}, {"i": 1, "skill": "b"}]

    def test_empty_chain(self):
        reg = FakeRegistry()
        ex = ChainExecutor(reg)
        result = ex.execute_chain([])
        assert result.steps == []
        assert result.final_result is None

    def test_unknown_skill_raises_via_registry(self):
        reg = FakeRegistry()  # 不含 'ghost'
        ex = ChainExecutor(reg)
        result = ex.execute_chain([ChainStep(skill="ghost")])
        assert result.has_error
        assert "unknown skill" in result.error_step["error"]


# ─── from_dicts ──────────────────────────────────────────────────────────


class TestFromDicts:
    def test_basic(self):
        reg = FakeRegistry({"a": lambda **k: "result_a"})
        ex = ChainExecutor(reg)
        result = ex.from_dicts([{"skill": "a", "params": {"q": "x"}}])
        assert result.final_result == "result_a"

    def test_missing_params(self):
        reg = FakeRegistry({"a": lambda **k: "ok"})
        ex = ChainExecutor(reg)
        # 没 params 字段也 OK
        result = ex.from_dicts([{"skill": "a"}])
        assert result.final_result == "ok"

    def test_with_context(self):
        reg = FakeRegistry({"a": lambda topic: f"r_{topic}"})
        ex = ChainExecutor(reg)
        result = ex.from_dicts(
            [{"skill": "a", "params": {"topic": "{{ctx.t}}"}}],
            context={"t": "ML"},
        )
        assert result.final_result == "r_ML"


# ─── 集成场景 ────────────────────────────────────────────────────────────


class TestIntegration:
    def test_realistic_pipeline(self):
        """论文搜索 → PDF 解析 → 摘要生成的迷你流水线。"""
        reg = FakeRegistry({
            "arxiv_search": lambda query: {"id": "2401.00001", "title": query},
            "pdf_parser": lambda paper_id: {"text": f"PDF of {paper_id}"},
            "paper_summarizer": lambda text: {"summary": text[:10]},
        })
        ex = ChainExecutor(reg)
        result = ex.execute_chain(
            [
                ChainStep(skill="arxiv_search", params_template={"query": "RLHF"}),
                ChainStep(skill="pdf_parser",
                            params_template={"paper_id": "{{prev.id}}"}),
                ChainStep(skill="paper_summarizer",
                            params_template={"text": "{{prev.text}}"}),
            ],
            on_step=None,
        )
        assert result.final_result == {"summary": "PDF of 240"}