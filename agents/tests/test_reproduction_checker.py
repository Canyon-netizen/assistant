"""数值核对是有限范围的确定性结论，不由模型给成功判词。"""
import copy
import hashlib
import json

import pytest

from agents import ReproductionChecker


@pytest.fixture
def inputs(tmp_path):
    measured = {"schema_version": 1, "conditions": {"dataset": "fixture-v1", "split": "test", "seed": 42},
                "metrics": [{"name": "accuracy", "unit": "fraction", "value": 0.89}]}
    execution = {"dry_run": False, "failed": None, "executed": 1,
        "steps": [{"cmd": "explicit-experiment", "role": "experiment"}],
        "metrics_capture": {"state": "captured", "data": measured,
            "producer": {"step_index": 1, "command": "explicit-experiment", "returncode": 0}}}
    reference = copy.deepcopy(measured)
    reference["metrics"][0].update(value=0.9, atol=0.01, rtol=0, source="演示论文表 1，不是真实论文")
    path = tmp_path / "reference.json"
    def check():
        path.write_text(json.dumps(reference), encoding="utf-8")
        return ReproductionChecker(str(path)).check(execution)
    return execution, reference, path, check


def test_exact_decimal_boundary_and_provenance(inputs):
    execution, _, path, check = inputs
    result = check()
    assert result["status"] == "verified"
    assert result["rows"][0]["delta"] == "-0.01"
    assert result["rows"][0]["allowed_delta"] == "0.01"
    assert result["reference"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["reference"]["status"] == "user_provided"
    assert result["scope"] == "numeric_consistency_only"
    assert result["provenance"] == execution["metrics_capture"]["producer"]
    assert "出处未自动核查" in result["markdown"] and "统计显著性未验证" in result["markdown"]
    assert result["repository"]["state"] == "unverified" and "仓库来源未绑定" in result["markdown"]


def test_numeric_report_includes_bound_commit_and_redacted_source(inputs):
    execution, _, _, check = inputs
    execution["repository"] = {"state": "bound", "commit": "a" * 40, "requested_ref": "v1",
        "tracked_clean": True, "scope": "origin_head_and_tracked_files_before_commands",
        "source_url": "https://user:secret@example.org/r.git?token=secret#secret"}
    result = check()
    assert result["status"] == "verified" and result["repository"]["commit"] == "a" * 40
    assert "a" * 40 in result["markdown"] and "https://example.org/r.git" in result["markdown"]
    assert "secret" not in result["markdown"] and "未跟踪文件" in result["markdown"]


def test_blocked_repository_is_visible_even_without_measurement(inputs):
    execution, _, _, check = inputs
    execution.update(error="准备失败", repository={"state": "blocked", "reason": "来源不一致"})
    result = check()
    assert result["status"] == "unverified"
    assert result["repository"]["state"] == "blocked" and "来源不一致" in result["markdown"]


def test_deviation_does_not_pass_and_relative_tolerance_is_explicit(inputs):
    execution, reference, _, check = inputs
    execution["metrics_capture"]["data"]["metrics"][0]["value"] = 0.88
    result = check()
    assert result["status"] == "deviation" and result["counts"]["out_of_tolerance"] == 1
    assert "超出容差" in result["markdown"] and result["warnings"]
    reference["metrics"][0].update(atol=0, rtol=0.03)
    result = check()
    assert result["status"] == "verified" and result["rows"][0]["allowed_delta"] == "0.027"


def test_zero_reference_and_negative_values(inputs):
    execution, reference, _, check = inputs
    reference["metrics"][0].update(value=0, atol=0, rtol=1)
    execution["metrics_capture"]["data"]["metrics"][0]["value"] = 0.001
    assert check()["status"] == "deviation"
    reference["metrics"][0].update(value=-2, atol=0, rtol=0.1)
    execution["metrics_capture"]["data"]["metrics"][0]["value"] = -1.8
    assert check()["status"] == "verified"


@pytest.mark.parametrize("conditions", [{"dataset": "fixture-v2", "split": "test", "seed": 42},
    {"dataset": "fixture-v1", "split": "train", "seed": 42},
    {"dataset": "fixture-v1", "split": "test", "seed": 42.0},
    {"dataset": "fixture-v1", "split": "test"}])
def test_condition_mismatch_prevents_comparison(inputs, conditions):
    execution, _, _, check = inputs
    execution["metrics_capture"]["data"]["conditions"] = conditions
    result = check()
    assert result["status"] == "unverified" and "rows" not in result
    assert "条件与参照不一致" in result["reason"]


def test_units_are_not_guessed_or_converted(inputs):
    execution, _, _, check = inputs
    execution["metrics_capture"]["data"]["metrics"][0].update(value=89, unit="percent")
    result = check()
    assert result["status"] == "unverified"
    assert result["rows"][0]["status"] == "unit_mismatch" and result["rows"][0]["delta"] is None


def test_missing_and_extra_metrics_are_distinct(inputs):
    execution, reference, _, check = inputs
    reference["metrics"].append({"name": "f1", "unit": "fraction", "value": 0.7, "atol": 0, "rtol": 0, "source": "表 2"})
    execution["metrics_capture"]["data"]["metrics"].append({"name": "runtime", "unit": "seconds", "value": 3})
    result = check()
    assert result["status"] == "partial" and result["counts"]["missing_observed"] == 1
    assert result["unchecked_metrics"] == ["runtime"]
    assert "未取得测量" in result["markdown"]
    reference["metrics"].pop()
    assert check()["status"] == "verified"  # 仅限已声明的参照范围。


@pytest.mark.parametrize("overrides", [{"dry_run": True}, {"dry_run": "false"}, {"dry_run": None},
    {"failed": {"returncode": 1}}, {"error": "日志写入失败"}, {"metrics_capture": {"state": "missing"}}])
def test_no_successful_measurement_never_verified(inputs, overrides):
    execution, _, _, check = inputs
    execution.update(overrides)
    assert check()["status"] == "unverified"


@pytest.mark.parametrize("producer", [{}, [], {"step_index": 2, "command": "explicit-experiment", "returncode": 0},
    {"step_index": True, "command": "explicit-experiment", "returncode": 0},
    {"step_index": 1, "command": "different-command", "returncode": 0},
    {"step_index": 1, "command": "explicit-experiment", "returncode": False},
    {"step_index": 1, "command": "explicit-experiment", "returncode": 1}])
def test_producer_must_bind_successful_experiment_step(inputs, producer):
    execution, _, _, check = inputs
    execution["metrics_capture"]["producer"] = producer
    assert check()["status"] == "invalid"


def test_install_step_is_not_experiment(inputs):
    execution, _, _, check = inputs
    execution["steps"][0]["role"] = "install"
    assert check()["status"] == "invalid"


def test_missing_reference_and_bad_file_are_reported(inputs, tmp_path):
    execution, _, path, check = inputs
    assert ReproductionChecker().check(execution)["status"] == "unverified"
    assert ReproductionChecker("reference.json").check(execution)["status"] == "invalid"
    assert ReproductionChecker(str(tmp_path)).check(execution)["status"] == "invalid"
    check(); path.write_text('{"schema_version":1,"schema_version":1}')
    assert ReproductionChecker(str(path)).check(execution)["status"] == "invalid"
    path.write_bytes(b"x" * 65537)
    assert ReproductionChecker(str(path)).check(execution)["status"] == "invalid"


def test_unreadable_reference_does_not_throw(inputs, monkeypatch):
    from pathlib import Path
    execution, _, path, check = inputs
    check()
    def denied(*args, **kwargs):
        raise PermissionError("fixture denied")
    monkeypatch.setattr(Path, "open", denied)
    assert ReproductionChecker(str(path)).check(execution)["status"] == "invalid"
