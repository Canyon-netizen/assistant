"""Tests for email_draft skill."""
import pytest
from unittest.mock import MagicMock
from skills.office.email_draft import (
    EmailDraftInput,
    EmailDraftOutput,
    _draft_from_points,
    _render_template,
    run,
)


class TestEmailDraftTemplate:
    def test_render_template(self):
        result = _render_template("meeting-confirm", {"recipient": "Ann", "topic": "Q3", "when": "Fri"})
        assert result["template"] == "meeting-confirm"
        assert "Q3" in result["subject"]

    def test_render_unknown_template(self):
        result = _render_template("bad", {})
        assert "error" in result


class TestEmailDraftLLM:
    def test_draft_from_points_empty(self):
        result = _draft_from_points([])
        assert "error" in result
        assert "points 为空" in result["error"]

    def test_draft_from_points_no_client(self):
        result = _draft_from_points(["test point"])
        # Should return error about LLM unavailable
        assert "error" in result or "fallback" in result


class TestEmailDraftRun:
    def test_run_with_template(self):
        inp = EmailDraftInput(template="meeting-confirm", variables={"recipient": "A", "topic": "T", "when": "W"})
        out = run(inp)
        assert out.result is not None
        assert out.result["mode"] == "template"

    def test_run_with_points(self):
        inp = EmailDraftInput(points=["deliver by end of month", "include compensation"])
        out = run(inp)
        # Should fail gracefully without LLM
        assert out.result is None or "mode" in out.result

    def test_run_no_template_no_points(self):
        inp = EmailDraftInput()
        out = run(inp)
        assert out.result is None
        assert "error" in out.metadata


class Test收件人两条路径都要兑现:
    """`to` 原来**只在 template 分支**被兑现（2026-10-02 实测并修复）。

    修复前 `run()` 的 `if input_data.points:` 那一支完全无视 `to`：
    调用方传了收件人地址就静默丢掉，产出一封没有收件人的邮件 ——
    而 points 是 **LLM 主路径**，不是边角情况。
    声明在 Input 上、只在半条路上生效，比不声明更糟：
    调用方会以为邮件是发给谁的。

    `to` 同时在 2026-10-02 补进了 `email_draft.yaml` 的 input_schema
    （它一直能被用，但 LLM 规划参数时看不见 —— router 只把 schema 的
    字段告诉模型）。schema ↔ dataclass 的一致性由
    `tests/repo_hygiene/test_schema_drift.py` 双向守卫。
    """

    @pytest.fixture
    def 假LLM(self, monkeypatch):
        """替掉懒惰构造的 LLMClient，让 points 分支在无网无模型的机器上可跑。"""
        import json as _json
        import skills.router as router

        class _C:
            def chat(self, system, user, temperature=0.0):
                return _json.dumps({
                    "subject": "关于本月交付的确认",
                    "body": "您好，\\n\\n确认如下：\\n- 本月底交付\\n- 含薪酬说明\\n\\n祝好",
                    "subject_alternatives": ["交付确认"],
                })

        monkeypatch.setattr(router, "LLMClient", lambda *a, **k: _C())

    def test_points路径也带上收件人(self, 假LLM):
        out = run(EmailDraftInput(points=["deliver by end of month"],
                                   to="partner@example.org"))
        assert out.result is not None, f"points 路径没跑通：{out.metadata}"
        assert out.result.get("to") == "partner@example.org", \
            f"points 路径静默丢了收件人：{out.result}"
        assert out.result["headers"]["To"] == "partner@example.org"

    def test_points路径的Subject取真实主题(self, 假LLM):
        """负控：headers 里的 Subject 不能是空串。

        只断言「To 对了」的话，一个把 Subject 写死成 "" 的实现照样全绿。
        """
        out = run(EmailDraftInput(points=["x"], to="a@b.c"))
        主题 = out.result["headers"]["Subject"]
        assert 主题 == out.result["subject"] != "", \
            f"headers.Subject 与实际主题不符：{主题!r} vs {out.result.get('subject')!r}"

    def test_template路径没有回归(self):
        out = run(EmailDraftInput(template="meeting-confirm", to="boss@example.org"))
        assert out.result.get("to") == "boss@example.org"
        assert out.result["headers"]["To"] == "boss@example.org"

    def test_没给to时两条路径都不编收件人(self, 假LLM):
        """负控：不给 `to` 就该干净，不该凭空造一个地址。"""
        out = run(EmailDraftInput(points=["x"]))
        assert "to" not in out.result
        assert "headers" not in out.result
        out2 = run(EmailDraftInput(template="meeting-confirm"))
        assert "to" not in out2.result
        assert "headers" not in out2.result
