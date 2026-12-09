"""Test benchmark_runner skill — config validation, matrix expansion, and result collection."""
import pytest
import json
from pathlib import Path
from skills.research.benchmark_runner import (
    load_config, validate_config, expand_matrix,
    collect_results, to_markdown, _fmt, _fmt_delta,
)


class TestValidateConfig:
    def test_valid_config(self):
        cfg = {
            "name": "test-benchmark",
            "models": [{"id": "gpt-4", "provider": "openai"}],
            "tasks": [{"id": "mmlu", "dataset": "cais/mmlu", "split": "test"}],
            "metrics": ["accuracy"],
            "baseline": "gpt-4",
        }
        result = validate_config(cfg)
        assert result["valid"] is True
        assert result["errors"] == []

    def test_missing_models(self):
        cfg = {
            "tasks": [{"id": "mmlu"}],
            "metrics": ["accuracy"],
        }
        result = validate_config(cfg)
        assert result["valid"] is False
        assert "缺少 models" in result["errors"]

    def test_missing_tasks(self):
        cfg = {
            "models": [{"id": "gpt-4"}],
            "metrics": ["accuracy"],
        }
        result = validate_config(cfg)
        assert result["valid"] is False
        assert "缺少 tasks" in result["errors"]

    def test_unknown_metric(self):
        cfg = {
            "models": [{"id": "gpt-4"}],
            "tasks": [{"id": "mmlu"}],
            "metrics": ["unknown_metric"],
        }
        result = validate_config(cfg)
        assert result["valid"] is False
        assert any("未知 metrics" in e for e in result["errors"])

    def test_duplicate_model_id(self):
        cfg = {
            "models": [{"id": "gpt-4"}, {"id": "gpt-4"}],
            "tasks": [{"id": "mmlu"}],
            "metrics": ["accuracy"],
        }
        result = validate_config(cfg)
        assert result["valid"] is False
        assert any("重复" in e for e in result["errors"])

    def test_invalid_provider(self):
        cfg = {
            "models": [{"id": "gpt-4", "provider": "invalid"}],
            "tasks": [{"id": "mmlu"}],
            "metrics": ["accuracy"],
        }
        result = validate_config(cfg)
        assert result["valid"] is False
        assert any("provider" in e for e in result["errors"])

    def test_baseline_not_in_models(self):
        cfg = {
            "models": [{"id": "gpt-4"}],
            "tasks": [{"id": "mmlu"}],
            "metrics": ["accuracy"],
            "baseline": "claude-3",
        }
        result = validate_config(cfg)
        assert result["valid"] is False
        assert any("baseline" in e for e in result["errors"])


class TestExpandMatrix:
    def test_basic_expansion(self):
        cfg = {
            "models": [{"id": "gpt-4"}, {"id": "claude-3"}],
            "tasks": [{"id": "mmlu"}, {"id": "gsm8k"}],
            "metrics": ["accuracy", "latency_ms"],
        }
        matrix = expand_matrix(cfg)
        assert len(matrix) == 4  # 2 models × 2 tasks
        assert all(m["metrics"] == ["accuracy", "latency_ms"] for m in matrix)

    def test_expansion_includes_params(self):
        cfg = {
            "models": [{"id": "gpt-4", "params": {"temperature": 0.7}}],
            "tasks": [{"id": "mmlu"}],
            "metrics": ["accuracy"],
        }
        matrix = expand_matrix(cfg)
        assert matrix[0]["params"] == {"temperature": 0.7}

    def test_expansion_includes_split_default(self):
        cfg = {
            "models": [{"id": "gpt-4"}],
            "tasks": [{"id": "mmlu"}],
            "metrics": ["accuracy"],
        }
        matrix = expand_matrix(cfg)
        assert matrix[0]["split"] == "test"  # default split

    def test_empty_config(self):
        assert expand_matrix({}) == []
        assert expand_matrix({"models": []}) == []


class TestFmt:
    def test_fmt_float(self):
        assert _fmt(0.123456) == "0.1235"
        assert _fmt(100.0) == "100"
        assert _fmt(0) == "0"

    def test_fmt_int(self):
        assert _fmt(42) == "42"

    def test_fmt_none(self):
        assert _fmt(None) == "-"


class TestFmtDelta:
    def test_positive(self):
        assert _fmt_delta(0.85, 0.80) == "+0.05 +"

    def test_negative(self):
        assert _fmt_delta(0.75, 0.80) == "-0.05 -"

    def test_zero(self):
        assert _fmt_delta(0.80, 0.80) == "0"

    def test_non_numeric(self):
        assert _fmt_delta("good", "bad") == "-"


class TestCollectResults:
    def test_collect_success(self, tmp_path):
        """⚠⚠ 2026-10-07 契约变更：文件名与内容格式都换了。

        旧：`{model}__{task}.json`，内容是一个含 `metrics` 的对象
            （`{"accuracy": 0.85}`）。
        新：`{task}__{model}__{mode}.jsonl`，内容是**逐题一行**
            （真 runner `run_all()` 写出来的就是 `asdict(BaselineResult)`）。

        ⚠ 三段而不是两段：同一模型同一评测集在 bare/rag 下是两个不同的格，
          少一段 mode ⇒ 后一次覆盖前一次 ⇒ 「带检索」那列显示裸模型成绩。
        ⚠ 这里**不**手写文件名模板 —— 故意让 `collect_results` 自己去找，
          找不到就该判 missing（下一条用例正是钉这个）。
        """
        cfg = {
            "models": [{"id": "gpt-4", "provider": "openai"}],
            "tasks": [{"id": "paper"}],
            "metrics": ["accuracy"],
        }
        (tmp_path / "paper__gpt-4__bare.jsonl").write_text(
            '{"qid": "a", "score": 1.0, "latency_ms": 100}\n'
            '{"qid": "b", "score": 1.0, "latency_ms": 200}\n',
            encoding="utf-8")

        results = collect_results(str(tmp_path), cfg)
        assert len(results) == 1
        assert results[0]["status"] == "ok", results
        # ⚠ 0.85 是**两题的平均**，不是文件里的某个字面量 ——
        #   旧格式下这个文件写的是 {"accuracy": 0.85}，两者恰好相近，
        #   所以只看 accuracy 的值会以为没变。真正变的是**来源**：
        #   现在必须由逐题 score 算出来。
        assert results[0]["metrics"]["accuracy"] == 1.0, results[0]["metrics"]
        assert results[0]["rows"] == 2, results[0]
        # ⚠ 额外两列：多少题真判上分、多少题没判上分。
        #   不给它们，「平均分 1.0」旁边看不出「其实只跑了 2 题」。
        assert results[0]["metrics"]["evaluated_n"] == 2
        assert results[0]["metrics"]["unevaluated_n"] == 0

    def test_collect_missing(self, tmp_path):
        """负控：文件不存在必须是 `missing` 且**不带指标值** ——
        带了就等于宣称「测过、结果是 0」。"""
        cfg = {
            "models": [{"id": "gpt-4", "provider": "openai"}],
            "tasks": [{"id": "paper"}],
            "metrics": ["accuracy"],
        }
        results = collect_results(str(tmp_path), cfg)
        assert results[0]["status"] == "missing"
        assert not results[0]["metrics"], results[0]


class TestToMarkdown:
    def test_basic_table(self):
        results = [
            {"model": "gpt-4", "task": "mmlu", "metrics": {"accuracy": 0.85}, "status": "ok"},
            {"model": "claude-3", "task": "mmlu", "metrics": {"accuracy": 0.82}, "status": "ok"},
        ]
        md = to_markdown(results)
        assert "gpt-4" in md
        assert "claude-3" in md
        assert "mmlu" in md

    def test_baseline_comparison(self):
        results = [
            {"model": "gpt-4", "task": "mmlu", "metrics": {"accuracy": 0.85}, "status": "ok"},
            {"model": "claude-3", "task": "mmlu", "metrics": {"accuracy": 0.82}, "status": "ok"},
        ]
        md = to_markdown(results, baseline="claude-3")
        assert "delta_accuracy" in md

    def test_empty_results(self):
        md = to_markdown([])
        assert "model" in md
