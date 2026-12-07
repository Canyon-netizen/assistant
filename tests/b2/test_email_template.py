"""Tests for email_template skill."""
import pytest
from skills.office.email_template import (
    EmailTemplateInput,
    EmailTemplateOutput,
    render,
    run,
)


class TestEmailTemplateRender:
    def test_render_meeting_confirm_full(self):
        result = render(
            "meeting-confirm",
            {"recipient": "Ann", "topic": "Q3 review", "when": "Fri 10:00", "sender": "Rui"}
        )
        assert result["template"] == "meeting-confirm"
        assert "Ann" in result["body"]
        assert result["missing"] == []

    def test_render_meeting_confirm_missing_vars(self):
        result = render("meeting-confirm", {"recipient": "Ann"})
        assert result["missing"] == ["topic", "when"]

    def test_render_followup(self):
        result = render("followup", {"recipient": "Bob", "topic": "budget"})
        assert result["template"] == "followup"
        assert "Following up: budget" in result["subject"]

    def test_render_intro(self):
        result = render("intro", {"recipient": "Carol", "topic": "new hire"})
        assert "Introduction: new hire" in result["subject"]

    def test_render_apology(self):
        result = render("apology", {"recipient": "Dave", "topic": "delay", "remedy": "extra resources"})
        assert "Apologies regarding delay" in result["subject"]

    def test_render_unknown_template(self):
        result = render("nonexistent", {})
        assert "error" in result
        assert "未知模板" in result["error"]


class TestEmailTemplateRun:
    def test_run_with_all_vars(self):
        inp = EmailTemplateInput(
            template="meeting-confirm",
            variables={"recipient": "Ann", "topic": "Q3", "when": "Fri 10:00"},
            to="ann@example.com"
        )
        out = run(inp)
        assert out.result is not None
        assert out.result["to"] == "ann@example.com"
        assert "headers" in out.result

    def test_run_missing_vars_include_missing_true(self):
        inp = EmailTemplateInput(
            template="meeting-confirm",
            variables={"recipient": "Ann"},
            include_missing=True
        )
        out = run(inp)
        assert out.result is not None
        assert "{topic}" in out.result["body"]
        assert out.result["missing"] == ["topic", "when"]

    def test_run_missing_vars_include_missing_false(self):
        inp = EmailTemplateInput(
            template="meeting-confirm",
            variables={"recipient": "Ann"},
            include_missing=False
        )
        out = run(inp)
        assert out.result is None
        assert "error" in out.metadata

    def test_run_empty_variables(self):
        inp = EmailTemplateInput(template="meeting-confirm", variables={})
        out = run(inp)
        assert out.result is not None
        assert "{recipient}" in out.result["body"]


class TestEmailTemplateEdgeCases:
    def test_unused_variables_reported(self):
        result = render("meeting-confirm", {"recipient": "A", "topic": "T", "when": "W", "extra": "value"})
        assert "extra" in result["unused_variables"]

    def test_default_variables_used(self):
        result = render("meeting-confirm", {"recipient": "A", "topic": "T", "when": "W"})
        assert "(none)" in result["body"]
