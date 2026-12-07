"""B-018-3：真模板、真审稿技能、真历史与产物保存边界一起验证。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from skills.research import paper_review
from workflows import engine
from workflows.history import RunHistory, artifact_path


TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "paper_deep_read.yaml"


@pytest.fixture
def environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    seen = []
    def model(system, user, temperature=0.0):
        seen.append(user)
        return json.dumps({
            "summary": "受控输出仅用于验证正文审稿的接线、产物范围与历史保存，不代表真实研究评价。",
            "strengths": [{"claim": "传入材料含结果记录", "evidence": "Sec 3"}],
            "weaknesses": [{"claim": "附录尚未完整提供", "evidence": "未读范围"}],
            "soundness": 2, "contribution": 2, "presentation": 2,
            "overall": 5, "confidence": 1, "recommendation": "borderline", "questions": [],
        }, ensure_ascii=False)
    monkeypatch.setattr(paper_review, "_default_llm", lambda: model)
    return tmp_path, seen


class Registry:
    def __init__(self, *, missing_pdf=False):
        self.order = []
        self.missing_pdf = missing_pdf

    def call(self, name, **params):
        self.order.append(name)
        if name == "paper_summarizer":
            return {"title": "真实模板接线夹具", "abstract": "ABSTRACT_SOURCE_ONLY",
                    "authors": ["Fixture"], "pdf_url": "https://example.invalid/p.pdf",
                    "evidence_scope": "仅摘要，不能判断未读实验"}
        if name == "pdf_parser":
            if self.missing_pdf:
                return {"error": "PDF_OFFLINE"}
            assert params["pages"] == "1-10" and params["extract"] == ["text"]
            body = ("1 Introduction\n" + "intro " * 1400
                    + "\n2 Method\n" + "method " * 1400
                    + "\n3 Experiments\nTable 2: BODY_NOT_ABSTRACT\n" + "experiment " * 1400
                    + "\n4 Conclusion\nEnd.")
            return {"body_text": body, "text": body + "REF_ONLY_999",
                    "pages_total": 15, "pages_parsed": list(range(10)),
                    "text_source": "text_only", "body_note": "参考文献已剔除"}
        if name == "paper_review":
            return paper_review.run(**params)
        raise KeyError(name)


class BreakdownLLM:
    def chat(self, *args, **kwargs):
        return "受控拆解输出，阅读范围按结构化审稿记录；未提供的附录无法判断。" * 30


def test_fulltext_precedes_review_and_report_survives_history_reload(environment):
    root, seen = environment
    registry = Registry()
    run = engine.run_workflow(str(TEMPLATE), {"arxiv_id": "1706.03762", "max_chars": 2400},
                              registry=registry, llm=BreakdownLLM())
    assert registry.order == ["paper_summarizer", "pdf_parser", "paper_review"]
    assert "BODY_NOT_ABSTRACT" in seen[0] and "REF_ONLY_999" not in seen[0]
    step = run.step("structured_review")
    assert step.status == "ok" and "无法判断" in step.warning
    assert run.status == "partial"
    path = artifact_path(step.output_path, root)
    text = path.read_text()
    assert "阅读范围" in text and step.result["reading_scope"]["source_sha256"] in text
    # 重建历史读取对象模拟下次进程读取；范围跟随产物，不依赖内存里的 result。
    history = RunHistory(root).get(run.run_id)
    persisted = next(s for s in history["steps"] if s["id"] == "structured_review")
    assert artifact_path(persisted["output_path"], root).read_text() == text
    assert len(seen) == 1


def test_pdf_offline_is_explicit_abstract_fallback(environment):
    root, seen = environment
    run = engine.run_workflow(str(TEMPLATE), {"arxiv_id": "1706.03762"},
                              registry=Registry(missing_pdf=True), llm=BreakdownLLM())
    step = run.step("structured_review")
    assert step.status == "ok" and step.warning
    text = artifact_path(step.output_path, root).read_text()
    assert "仅摘要" in text and "PDF 正文未获取到" in text
    assert "ABSTRACT_SOURCE_ONLY" in seen[0] and "«未解析:" not in seen[0]
    assert run.step("fulltext").status == "skipped" and run.status == "partial"


def test_failed_review_with_scope_does_not_get_artifact(environment, monkeypatch):
    root, seen = environment
    monkeypatch.setattr(paper_review, "_default_llm", lambda: lambda *a, **kw: "{}")
    run = engine.run_workflow(str(TEMPLATE), {"arxiv_id": "1706.03762"},
                              registry=Registry(), llm=BreakdownLLM())
    step = run.step("structured_review")
    assert step.status == "skipped" and step.result is None and not step.output_path
    assert not list((root / "workflow_runs").rglob("structured_review.md"))


def test_skill_artifact_save_failure_is_visible(environment, monkeypatch):
    def failed(*args, **kwargs):
        return "", "DISK_WRITE_DENIED"
    monkeypatch.setattr(engine, "_save_step_output", failed)
    run = engine.run_workflow(str(TEMPLATE), {"arxiv_id": "1706.03762"},
                              registry=Registry(), llm=BreakdownLLM())
    step = run.step("structured_review")
    assert step.result["valid"] and not step.output_path
    assert "DISK_WRITE_DENIED" in step.warning and "无法判断" in step.warning
    assert run.status == "partial"


def test_dictionary_without_explicit_markdown_is_not_exported(environment, tmp_path):
    spec = tmp_path / "metadata.yaml"
    spec.write_text("name: metadata\nsteps:\n  - id: meta\n    skill: paper_summarizer\n")
    run = engine.run_workflow(str(spec), registry=Registry())
    assert run.step("meta").status == "ok" and not run.step("meta").output_path
