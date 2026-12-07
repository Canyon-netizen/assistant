"""B-018-3：审稿阅读范围必须来自实际输入，并进入 prompt 与落盘报告。"""
from __future__ import annotations

import hashlib
import json

import pytest

from skills.research import paper_review as pr


def review_json():
    return json.dumps({
        "summary": "这是一份用于验证审稿输入与报告边界的受控输出，不代表真实科研评价。",
        "strengths": [{"claim": "所提供段落含实验记录", "evidence": "Sec 3"}],
        "weaknesses": [{"claim": "未读段落需要继续核查", "evidence": "阅读范围"}],
        "questions": ["未提供的附录能否补充？"],
        "soundness": 2, "contribution": 2, "presentation": 2,
        "overall": 5, "confidence": 1, "recommendation": "borderline",
        "meta": {"reading_scope": {"partial": False, "source_chars": 1}},
    }, ensure_ascii=False)


@pytest.fixture
def calls(monkeypatch):
    seen = []
    def llm(system, user, temperature=0.0):
        seen.append(user)
        return review_json()
    monkeypatch.setattr(pr, "_default_llm", lambda: llm)
    return seen


def document():
    body = ("1 Introduction\n" + "INTRO " * 1000
            + "\n2 Method\n" + "METHOD " * 1000
            + "\n3 Experiments\nTable 2: BODY_RESULT_73.21\n" + "RESULT " * 1000
            + "\n4 Conclusion\n" + "CONCLUSION " * 100)
    return {"body_text": body, "text": body + "\nReferences\nREF_ONLY_999",
            "pages_total": 15, "pages_parsed": list(range(10)),
            "text_source": "text_only", "body_note": "参考文献已剔除"}


def test_pdf_body_reaches_reviewer_under_budget(calls):
    doc = document()
    result = pr.run(action="generate", text="ABSTRACT_ONLY", document=doc,
                    text_kind="abstract", source_label="arXiv:1706.03762", max_chars=2400)
    assert result["valid"]
    assert "BODY_RESULT_73.21" in calls[0]
    assert "METHOD" in calls[0]
    assert "ABSTRACT_ONLY" not in calls[0] and "REF_ONLY_999" not in calls[0]
    scope = result["reading_scope"]
    assert scope["selected_chars"] <= 2400 < scope["source_chars"]
    assert scope["source_sha256"] == hashlib.sha256(doc["body_text"].encode()).hexdigest()
    for part in scope["ranges"]:
        assert doc["body_text"][part["start"]:part["end"]] in calls[0]
    assert sum(p["end"] - p["start"] for p in scope["ranges"]) == scope["selected_chars"]


def test_report_and_prompt_expose_partial_reading(calls, tmp_path):
    out = tmp_path / "review.md"
    result = pr.run(action="generate", document=document(), max_chars=2400, output=str(out))
    scope = result["reading_scope"]
    assert scope["partial"] and scope["pages_parsed"] == list(range(1, 11))
    assert scope["pages_total"] == 15
    assert result["review"]["meta"]["reading_scope"] == scope
    assert "阅读范围" in calls[0] and "无法判断" in calls[0]
    text = out.read_text()
    assert "阅读范围" in text and "15" in text and "局部" in text
    assert scope["source_sha256"] in text
    assert "无法判断" in result["warning"]


def test_short_text_is_not_claimed_as_whole_paper(calls):
    result = pr.run(action="generate", text="用户只粘贴了一个段落。")
    assert "论文全文" not in result["markdown"] or "不能" in result["markdown"]
    assert "阅读范围" in result["markdown"]
    assert "完整性未证实" in result["markdown"]


def test_missing_pdf_falls_back_to_declared_abstract(calls):
    result = pr.run(action="generate", text="ABSTRACT_AVAILABLE", text_kind="abstract",
                    document="«未解析:steps.fulltext.result»", max_chars=2000)
    assert result["valid"] and "ABSTRACT_AVAILABLE" in calls[0]
    assert "«未解析:" not in calls[0]
    assert result["reading_scope"]["source_kind"] == "abstract"
    assert "仅摘要" in result["markdown"] and "无法判断" in calls[0]


def test_pdf_warning_survives_generated_result(calls, monkeypatch, tmp_path):
    from skills.research import pdf_parser
    doc = document()
    doc["warning"] = "PAGE_OCR_OMITTED"
    monkeypatch.setattr(pdf_parser, "run", lambda **kw: doc)
    result = pr.run(action="generate", path=str(tmp_path / "paper.pdf"), max_chars=2400)
    assert "PAGE_OCR_OMITTED" in result["warning"]
    assert "PAGE_OCR_OMITTED" in result["markdown"] and "PAGE_OCR_OMITTED" in calls[0]


def test_transport_failure_is_not_saved_as_success(calls, monkeypatch):
    from workflows.engine import _classify_result
    def broken(*args, **kwargs):
        raise ConnectionError("offline")
    monkeypatch.setattr(pr, "_default_llm", lambda: broken)
    result = pr.run(action="generate", document=document(), max_chars=2400)
    assert result["valid"] is False and result["attempts"] == 1
    assert result["reading_scope"]["source_chars"] > 0
    assert _classify_result(result)[0] == "failed"


@pytest.mark.parametrize("budget", [0, -1, True, "8000", None])
def test_bad_budget_does_not_call_model(calls, budget):
    result = pr.run(action="generate", text="body", max_chars=budget)
    assert result.get("error") or result.get("errors")
    assert calls == []


@pytest.mark.parametrize("n_sections", [1, 4, 35])
def test_excerpt_offsets_are_exact_nonoverlapping_and_bounded(calls, n_sections):
    body = "".join(f"\n{i + 1} Method\n" + (f"UNIQUE_{i}_DATA ") * 400
                   for i in range(n_sections))
    doc = {"body_text": body, "pages_total": 1, "pages_parsed": [0]}
    result = pr.run(action="generate", document=doc, max_chars=1200)
    scope = result["reading_scope"]
    assert scope["selected_chars"] == 1200
    assert scope["selected_ratio"] == round(1200 / len(body), 6)
    assert len(scope["ranges"]) <= 24
    end = 0
    for part in scope["ranges"]:
        assert end <= part["start"] < part["end"] <= len(body)
        assert body[part["start"]:part["end"]] in calls[0]
        end = part["end"]
    assert scope["ranges"][-1]["end"] == len(body)


def test_unrecognized_headings_still_sample_middle_and_end(calls):
    body = "HEAD_MARKER " * 1000 + "MIDDLE_MARKER " * 1000 + "END_MARKER " * 1000
    result = pr.run(action="generate", document={"body_text": body}, max_chars=1200)
    assert all(t in calls[0] for t in ["HEAD_MARKER", "MIDDLE_MARKER", "END_MARKER"])
    assert "章节未识别" in result["markdown"]
    assert "总页数：未知" in result["markdown"]


def test_schema_retry_preserves_same_reading_scope(calls, monkeypatch):
    prompts = []
    def llm(system, user, temperature=0.0):
        prompts.append(user)
        return "{}" if len(prompts) == 1 else review_json()
    monkeypatch.setattr(pr, "_default_llm", lambda: llm)
    result = pr.run(action="generate", document=document(), max_chars=2400)
    assert result["attempts"] == 2 and prompts[1].startswith(prompts[0])
    assert "阅读范围" in prompts[1] and "BODY_RESULT_73.21" in prompts[1]


def test_declared_abstract_is_partial_even_when_no_characters_are_cut(calls):
    result = pr.run(action="generate", text="SHORT_ABSTRACT", text_kind="abstract")
    assert result["truncated"] is False and result["truncated_ratio"] == 1.0
    assert result["reading_scope"]["partial"] and "仅摘要" in result["warning"]


def test_document_without_body_or_fallback_never_calls_model(calls):
    result = pr.run(action="generate", document={"error": "PDF_OFFLINE"})
    assert "error" in result and not calls


def test_page_scope_filters_invalid_and_duplicate_indices(calls):
    doc = document()
    doc.update(pages_total=3, pages_parsed=[0, 0, 1, 2, -1, 3, True, "2"])
    result = pr.run(action="generate", document=doc, max_chars=50000)
    assert result["reading_scope"]["pages_parsed"] == [1, 2, 3]
    assert result["pages_read"] == 3 and result["reading_scope"]["partial"] is False


def test_references_only_document_uses_abstract_instead_of_raw_references(calls):
    result = pr.run(action="generate", document={"body_text": "", "text": "REF_ONLY_999"},
                    text="ABSTRACT_ONLY", text_kind="abstract")
    assert result["valid"] and "ABSTRACT_ONLY" in calls[0] and "REF_ONLY_999" not in calls[0]
    assert "仅摘要" in result["markdown"]


def test_unresolved_abstract_and_document_never_call_model(calls):
    result = pr.run(action="generate", document="«未解析:steps.fulltext.result»",
                    text="«未解析:steps.extract.result.abstract»", text_kind="abstract")
    assert "error" in result and calls == []
