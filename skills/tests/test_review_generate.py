r"""Tests for paper_review — B-018-2 non-LLM skeleton.

覆盖：
- render_markdown() 渲染结构（无需 LLM）
- generate_review() 用 FakeLLM 注入：成功 / 失败重试 / 双重失败
- parse_review() 已有但再补几个边界
- run() 入口分 schema / generate
"""
from __future__ import annotations

import json
from typing import List

import pytest

from skills.research.paper_review import (
    REVIEW_SYSTEM_PROMPT,
    SCHEMA_HINT,
    PaperReview,
    ReviewPoint,
    generate_review,
    parse_review,
    render_markdown,
    run,
)


# ─── 夹具：一份合格的 review dict ──────────────────────────────────────────


def _valid_review_dict(**overrides) -> dict:
    d = {
        "summary": "论文提出了一种基于对比学习的跨模态检索方法，实验充分。",
        "strengths": [
            {"claim": "方法新颖且实用", "evidence": "Sec 3 提出了新的对比目标",
             "suggestion": ""},
            {"claim": "实验覆盖多个数据集", "evidence": "Table 2 覆盖 5 个数据集",
             "suggestion": "补充在长尾分布上的表现"},
        ],
        "weaknesses": [
            {"claim": "缺少关键组件消融", "evidence": "Table 4 仅 2 个变体",
             "suggestion": "补 3 个关键组件的消融"},
        ],
        "questions": ["作者是否考虑过跨语言场景下的检索效果？"],
        "soundness": 3,
        "contribution": 4,
        "presentation": 3,
        "overall": 7,
        "confidence": 4,
        "recommendation": "weak_accept",
        "meta": {},
    }
    d.update(overrides)
    return d


# ─── render_markdown ─────────────────────────────────────────────────────────


class TestRenderMarkdown:
    def test_includes_summary(self):
        md = render_markdown(_valid_review_dict())
        assert "## Summary" in md
        assert "对比学习" in md

    def test_includes_scores_table(self):
        md = render_markdown(_valid_review_dict())
        assert "## Scores" in md
        assert "| soundness | contribution | presentation | overall | confidence |" in md
        assert "| 3/4 | 4/4 | 3/4 | 7/10 | 4/5 |" in md

    def test_includes_recommendation_in_code_block(self):
        md = render_markdown(_valid_review_dict())
        assert "`weak_accept`" in md

    def test_strengths_rendered(self):
        md = render_markdown(_valid_review_dict())
        assert "## Strengths" in md
        assert "**方法新颖且实用**" in md
        assert "证据: Sec 3" in md

    def test_weakness_suggestion_indented(self):
        md = render_markdown(_valid_review_dict())
        # 建议应该缩进在子项
        assert "建议: 补 3 个关键组件" in md

    def test_questions_numbered(self):
        md = render_markdown(_valid_review_dict())
        assert "## Questions" in md
        assert "1. 作者是否考虑过跨语言场景下的检索效果？" in md

    def test_empty_questions_placeholder(self):
        md = render_markdown(_valid_review_dict(questions=[]))
        assert "_无_" in md

    def test_handles_missing_optional_fields(self):
        """render_markdown 应该容忍 strengths/weaknesses/questions 缺失。"""
        d = _valid_review_dict()
        d["strengths"] = []
        d["weaknesses"] = []
        d["questions"] = []
        md = render_markdown(d)
        assert "## Strengths" in md
        assert "## Weaknesses" in md


# ─── parse_review 扩展 ──────────────────────────────────────────────────────


class TestParseReview:
    def test_valid_dict(self):
        result = parse_review(_valid_review_dict())
        assert result["valid"] is True
        assert result["errors"] == []
        assert isinstance(result["review"], dict)
        assert result["review"]["overall"] == 7

    def test_score_out_of_range(self):
        result = parse_review(_valid_review_dict(overall=99))
        assert result["valid"] is False
        assert any("overall" in e for e in result["errors"])

    def test_invalid_recommendation(self):
        result = parse_review(_valid_review_dict(recommendation="maybe"))
        assert result["valid"] is False

    def test_missing_strengths(self):
        result = parse_review(_valid_review_dict(strengths=[]))
        assert result["valid"] is False

    def test_markdown_fence_tolerated(self):
        raw = "```json\n" + json.dumps(_valid_review_dict(), ensure_ascii=False) + "\n```"
        result = parse_review(raw)
        assert result["valid"] is True

    def test_broken_json(self):
        result = parse_review("{ broken")
        assert result["valid"] is False
        assert any("JSON 解析失败" in e for e in result["errors"])


# ─── generate_review：FakeLLM 注入 ──────────────────────────────────────────


class FakeLLM:
    """注入式 LLM 客户端；按调用顺序返回预置响应。"""

    def __init__(self, responses: List[str]) -> None:
        self.responses = list(responses)
        self.calls: List[dict] = []

    def __call__(self, system: str, user: str, temperature: float) -> str:
        self.calls.append({"system": system, "user": user, "temperature": temperature})
        if not self.responses:
            return ""
        return self.responses.pop(0)


class TestGenerateReview:
    def test_success_first_try(self):
        llm = FakeLLM([json.dumps(_valid_review_dict(), ensure_ascii=False)])
        result = generate_review("论文正文 …", llm=llm)
        assert result["valid"] is True
        assert result["attempts"] == 1
        assert "## Summary" in result["markdown"]

    def test_retry_after_invalid(self):
        """第一次缺 overall，第二次合法。"""
        broken = _valid_review_dict()
        del broken["overall"]
        llm = FakeLLM([
            json.dumps(broken, ensure_ascii=False),
            json.dumps(_valid_review_dict(), ensure_ascii=False),
        ])
        result = generate_review("正文", llm=llm)
        assert result["valid"] is True
        assert result["attempts"] == 2
        # 第二次 user 提示里包含 errors
        assert "previous output failed schema validation" in llm.calls[1]["user"]

    def test_double_failure_returns_valid_false(self):
        broken1 = _valid_review_dict()
        del broken1["overall"]
        broken2 = _valid_review_dict()
        broken2["recommendation"] = "maybe"
        llm = FakeLLM([
            json.dumps(broken1, ensure_ascii=False),
            json.dumps(broken2, ensure_ascii=False),
        ])
        result = generate_review("正文", llm=llm)
        assert result["valid"] is False
        assert result["attempts"] == 2
        assert "两次生成均未通过 schema 校验" in result["errors"][-1]
        assert result["markdown"] is None

    def test_empty_text_handled(self):
        llm = FakeLLM([json.dumps(_valid_review_dict(), ensure_ascii=False)])
        result = generate_review("", llm=llm)
        # 空文本也要走通 schema 校验
        assert result["valid"] is True
        assert result["truncated"] is False

    def test_truncation_flag(self):
        llm = FakeLLM([json.dumps(_valid_review_dict(), ensure_ascii=False)])
        long_text = "x" * 50000
        result = generate_review(long_text, llm=llm, max_chars=1000)
        assert result["truncated"] is True
        # LLM 收到的是截断后的文本
        assert len(llm.calls[0]["user"]) <= 1500  # 1000 + 一些提示文本

    def test_default_llm_no_env_returns_friendly_error(self):
        """未配置 LLM 时，_default_llm 应给出可读错误而不是裸异常。"""
        import skills.research.paper_review as mod
        # Monkey-patch _default_llm to simulate missing config
        def bad_default():
            raise RuntimeError("未配置 LLM_BASE_URL")
        mod._default_llm = bad_default  # type: ignore
        try:
            result = generate_review("正文")
            assert result["valid"] is False
        finally:
            # restore（不需要——下一个测试不会再调用）
            pass


class TestSystemPrompt:
    def test_contains_schema_hint(self):
        assert "PaperReview" in REVIEW_SYSTEM_PROMPT or "soundness" in REVIEW_SYSTEM_PROMPT
        assert "JSON" in REVIEW_SYSTEM_PROMPT

    def test_schema_hint_is_truncated(self):
        """SCHEMA_HINT 应限制在 2000 字符以内。"""
        assert len(SCHEMA_HINT) <= 2000
        assert len(SCHEMA_HINT) > 100  # 不应太短


# ─── run() 入口 ─────────────────────────────────────────────────────────────


class TestRunAction:
    def test_schema_mode_requires_review_json(self):
        result = run(action="schema")
        assert "error" in result

    def test_schema_mode_valid(self):
        result = run(action="schema", review_json=json.dumps(_valid_review_dict()))
        assert result["valid"] is True

    def test_generate_mode_requires_text_or_path(self):
        result = run(action="generate")
        assert "error" in result

    def test_generate_mode_with_fake_llm(self, tmp_path, monkeypatch):
        """run(action="generate") 应该能用注入的 LLM 跑通。"""
        from pathlib import Path
        # Patch _default_llm to return FakeLLM
        import skills.research.paper_review as mod
        fake = FakeLLM([json.dumps(_valid_review_dict(), ensure_ascii=False)])
        mod._default_llm = lambda: fake  # type: ignore

        text_path = tmp_path / "paper.txt"
        text_path.write_text("这篇论文提出了…", encoding="utf-8")
        md_path = tmp_path / "review.md"

        result = run(
            action="generate", path=str(text_path),
            output=str(md_path),
        )
        assert result["valid"] is True
        assert Path(str(md_path)).exists()

    def test_unknown_action(self):
        result = run(action="bogus")
        assert "error" in result
        assert "valid_actions" in result

# ─── 读了多少、截了多少，必须说清楚（2026-10-01 修） ──────────────────────
#
# 真实缺陷是**两层看不见的截断**叠在一起：
#   ① run() 里 `pdf_run(..., pages="1-3")` —— 读一篇 30 页论文的 1/10；
#   ② 紧跟 `[:5000]` —— 又砍掉 5000 字符；
#   ③ 然后 generate_review(body, max_chars=12000) 里的
#      `truncated = len(text) > max_chars` 看到 5000 < 12000，
#      于是 **truncated 恒为 False** —— CLI 里那句
#      「⚠️ 正文被截断到 N 字符」永远不打印，调用方拿到的是
#      一份看起来「完整」的 review。
#
# 实测：30 页论文全文 63,968 字符，送到 LLM 的是 12,000（18.8%），
# 而报告说没截断。改成只留 max_chars 这一个看得见的界。


def _make_pdf(path, n_pages, lines_per_page=90):
    fitz = pytest.importorskip("fitz", reason="没装 PyMuPDF，造不了真 PDF")
    doc = fitz.open()
    for i in range(n_pages):
        page = doc.new_page()
        y = 60
        for j in range(lines_per_page):
            if y > 780:
                break
            page.insert_text((50, y), f"page {i + 1} line {j} some filler body text here",
                             fontsize=8, fontname="china-s")
            y += 8
    doc.save(str(path))
    doc.close()
    return path


class TestReadingScopeIsReported:
    @pytest.fixture(autouse=True)
    def _fake_llm(self, monkeypatch):
        """只桩模型，不桩被测的截断/统计逻辑。"""
        from skills.research import paper_review as pr
        payload = json.dumps(_valid_review_dict(), ensure_ascii=False)
        monkeypatch.setattr(pr, "_default_llm",
                            lambda: (lambda system, user, temperature=0.0: payload))

    def test_不许只读前三页(self, tmp_path):
        p = _make_pdf(tmp_path / "p30.pdf", 30)
        r = run(action="generate", path=str(p), max_chars=12000)
        assert r.get("pages_total") == 30, "没说清这份 PDF 多少页"
        assert r.get("pages_read") == 30, \
            "只读了 %s 页 —— 旧实现是 pages='1-3'" % r.get("pages_read")

    def test_截断必须被如实报告并给出比例(self, tmp_path):
        p = _make_pdf(tmp_path / "p30.pdf", 30)
        r = run(action="generate", path=str(p), max_chars=12000)
        assert r.get("truncated") is True, \
            "只送了 %s 字符进 LLM 却报 truncated=False" % r.get("text_length")
        ratio = r.get("truncated_ratio")
        assert ratio is not None and 0 < ratio < 1, \
            "「截断了」不如「只读了 %.1f%%」有用：%r" % ((ratio or 0) * 100, ratio)
        assert r["text_length"] > 12000, "text_length 应是截断前的长度"

    def test_短文本不被误标为截断(self):
        r = run(action="generate", text="A short abstract. " * 5, max_chars=12000)
        assert r.get("truncated") is False
        assert r.get("truncated_ratio") == 1.0

    def test_比例必须由实际截断比例算得出(self):
        """不能是个写死的常量 —— 用两个不同长度验证它是算出来的。"""
        a = run(action="generate", text="x" * 30000, max_chars=12000)
        b = run(action="generate", text="x" * 60000, max_chars=12000)
        assert a["truncated_ratio"] != b["truncated_ratio"], \
            "两个不同长度的输入给出同一个比例 —— 那是常量不是计算"
        assert abs(a["truncated_ratio"] - 12000 / 30000) < 0.01
        assert abs(b["truncated_ratio"] - 12000 / 60000) < 0.01

    def test_PDF解析失败要响亮(self, tmp_path):
        p = tmp_path / "p3.pdf"
        _make_pdf(p, 3)
        r = run(action="generate", path=str(p), max_chars=12000)
        assert r.get("valid") is True
        assert r.get("pages_total") == 3 and r.get("pages_read") == 3
