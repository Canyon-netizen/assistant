"""指标契约的正负控：日志文字不能充当本次测量。"""
import copy
import json

import pytest

from core.reproduction_metrics import capture_metrics, strict_json, validate_document


def document():
    return {"schema_version": 1, "conditions": {"dataset": "fixture-v1", "split": "test"},
            "metrics": [{"name": "accuracy", "unit": "fraction", "value": 0.9}]}


def line(data=None):
    return "RESEARCH_METRICS: " + json.dumps(document() if data is None else data)


def test_only_explicit_unique_line_is_measurement():
    assert capture_metrics("accuracy=0.9\n" + line() + "\nfinished")["data"] == document()
    for text in ("accuracy=0.9", "log: " + line(), "  " + line()):
        assert capture_metrics(text)["state"] == "missing"
    assert capture_metrics(line() + "\n" + line())["state"] == "invalid"


@pytest.mark.parametrize("value", [True, "0.9", None, float("nan"), float("inf"), -float("inf"), 10**400])
def test_non_finite_and_non_numeric_measurement_rejected(value):
    data = document(); data["metrics"][0]["value"] = value
    assert capture_metrics(line(data))["state"] == "invalid"


@pytest.mark.parametrize("field,value", [("schema_version", True), ("schema_version", 2),
    ("conditions", {}), ("conditions", {"dataset": "d", "split": ""}),
    ("conditions", {"dataset": "d", "split": "s", "seed": True}),
    ("conditions", {"dataset": "d", "split": "s", "config": {"nested": 1}}),
    ("metrics", []), ("metrics", ["accuracy"]), ("metrics", [{"name": "a", "unit": "", "value": 1}])])
def test_invalid_structure_is_not_captured(field, value):
    data = document(); data[field] = value
    assert capture_metrics(line(data))["state"] == "invalid"


def test_duplicate_keys_names_and_bounds_rejected():
    assert capture_metrics('RESEARCH_METRICS: {"schema_version":1,"schema_version":1}')["state"] == "invalid"
    data = document(); data["metrics"] *= 2
    assert capture_metrics(line(data))["state"] == "invalid"
    for count, expected in [(100, "captured"), (101, "invalid")]:
        data["metrics"] = [{"name": str(i), "unit": "count", "value": i} for i in range(count)]
        assert capture_metrics(line(data))["state"] == expected
    assert capture_metrics("RESEARCH_METRICS: " + '"' + "x" * 65536 + '"')["state"] == "invalid"
    assert capture_metrics("RESEARCH_METRICS: " + "["*1500 + "0" + "]"*1500)["state"] == "invalid"


def test_reference_requires_explicit_source_and_tolerances():
    reference = document(); metric = reference["metrics"][0]
    metric.update(source="演示表 1", atol=0.01, rtol=0)
    assert validate_document(reference, reference=True) is reference
    for key in ("source", "atol", "rtol"):
        data = copy.deepcopy(reference); del data["metrics"][0][key]
        with pytest.raises(ValueError):
            validate_document(data, reference=True)
    for key in ("atol", "rtol"):
        data = copy.deepcopy(reference); data["metrics"][0][key] = -0.01
        with pytest.raises(ValueError):
            validate_document(data, reference=True)
    with pytest.raises(ValueError, match="重复"):
        strict_json('{"nested":{"x":1,"x":2}}')
