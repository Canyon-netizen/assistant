"""走真实 HTTP/引擎入口，防止论文 ID、开关和路径列表在传参时变形。"""
import json
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import workflows_api as c7
from workflows.engine import run_workflow
from workflows.history import RunHistory


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    templates = tmp_path / "templates"
    templates.mkdir()
    declarations = {
        "arxiv_id": {"default": "0704.0001"},
        "enabled": {"default": True},
        "limit": {"default": 8},
        "weight": {"default": 0.5},
        "pdf_paths": {"default": []},
        "conditions": {"default": {}},
        "explicit": {"type": "string", "default": "008"},
    }
    path = templates / "typed.yaml"
    path.write_text(yaml.safe_dump({"name": "typed", "params": declarations,
        "steps": [{"id": "capture", "skill": "capture",
                   "params": {k: "${" + k + "}" for k in declarations}}]}))
    calls = []
    class Registry:
        def call(self, name, **values):
            calls.append(values)
            return {"markdown": "# 输入已传递\n" + json.dumps(values, ensure_ascii=False)}
    monkeypatch.setattr(c7, "_templates_dir", lambda: templates)
    monkeypatch.setattr(c7, "_registry", lambda: Registry())
    monkeypatch.setattr(c7, "_llm", lambda: None)
    monkeypatch.setattr(c7, "_hub", lambda: None)
    monkeypatch.setattr(c7, "_engine", lambda: run_workflow)
    for k in ("_RUN_PROGRESS", "_RUN_T0", "_RUN_TASK_T0"):
        monkeypatch.setattr(c7, k, {})
    monkeypatch.setattr(c7, "_RUN_ORDER", [])
    app = FastAPI()
    c7.register_workflow_routes(app)
    with TestClient(app) as client:
        yield client, path, calls


def test_metadata_infers_types_from_defaults_and_respects_explicit_type(setup):
    client, _, _ = setup
    items = client.get("/api/workflows").json()["templates"]
    meta = {p["name"]: p for p in items[0]["params"]}
    assert {k: v["type"] for k, v in meta.items()} == {
        "arxiv_id": "string", "enabled": "boolean", "limit": "integer",
        "weight": "number", "pdf_paths": "array", "conditions": "object",
        "explicit": "string"}
    assert meta["arxiv_id"]["default"] == "0704.0001"


def test_http_values_keep_id_and_normalize_only_declared_nontext_types(setup):
    client, _, calls = setup
    values = {"arxiv_id": "0704.0001v2", "enabled": "false", "limit": "12",
              "weight": "1e-2", "pdf_paths": '["/tmp/a,b.pdf","/tmp/中文.pdf"]',
              "conditions": '{"seed": 0}', "explicit": "008"}
    response = client.post("/api/workflows/typed/run", json={"params": values})
    assert response.status_code == 200, response.text
    assert calls == [{**values, "enabled": False, "limit": 12, "weight": 0.01,
                      "pdf_paths": ["/tmp/a,b.pdf", "/tmp/中文.pdf"],
                      "conditions": {"seed": 0}}]
    assert type(calls[0]["limit"]) is int
    report = Path(response.json()["result"]["steps"][0]["output_path"]).read_text()
    assert '"arxiv_id": "0704.0001v2"' in report and '"enabled": false' in report


@pytest.mark.parametrize("values,field", [
    ({"arxiv_id": 704.0001}, "arxiv_id"),
    ({"enabled": "maybe"}, "enabled"),
    ({"limit": ""}, "limit"),
    ({"limit": True}, "limit"),
    ({"limit": 1.5}, "limit"),
    ({"limit": "9007199254740993e0"}, "limit"),
    ({"limit": 2**53}, "limit"),
    ({"limit": "1e999999999999999999999"}, "limit"),
    ({"weight": "NaN"}, "weight"),
    ({"pdf_paths": "/tmp/a.pdf,/tmp/b.pdf"}, "pdf_paths"),
    ({"pdf_paths": '{}'}, "pdf_paths"),
    ({"conditions": '[]'}, "conditions"),
    ([], "params"), (False, "params"),
])
def test_bad_params_rejected_before_async_registration_or_steps(setup, values, field):
    client, _, calls = setup
    response = client.post("/api/workflows/typed/run",
                           json={"async": True, "run_id": "bad", "params": values})
    assert response.status_code == 422, response.text
    assert field in response.json()["detail"]["errors"]
    assert calls == [] and c7._RUN_PROGRESS == {}
    assert RunHistory().list()["total"] == 0


def test_direct_engine_uses_same_validation_before_skill_calls(setup):
    _, path, calls = setup
    with pytest.raises(ValueError, match="arxiv_id"):
        run_workflow(str(path), {"arxiv_id": 704.0001}, registry=object())
    assert calls == []


def test_defaults_are_not_mutated_between_runs(setup):
    client, _, calls = setup
    assert client.post("/api/workflows/typed/run", json={}).status_code == 200
    calls[0]["pdf_paths"].append("/tmp/first.pdf")
    assert client.post("/api/workflows/typed/run", json={}).status_code == 200
    assert calls[1]["pdf_paths"] == [] and calls[1]["enabled"] is True


def test_explicit_type_aliases_and_optional_values_share_metadata_contract():
    from workflows.parameters import parameter_metadata, resolve_parameters
    declarations = {"paths": {"type": "list", "default": []},
                    "n": {"type": "int", "default": 1},
                    "text": {"type": "string"}, "switch": {"type": "bool", "default": False}}
    assert [p["type"] for p in parameter_metadata(declarations)] == ["array", "integer", "string", "boolean"]
    assert resolve_parameters(declarations, {"n": "1e3", "switch": "否", "extra": "008"}) == {
        "paths": [], "n": 1000, "text": None, "switch": False, "extra": "008"}


@pytest.mark.parametrize("bad_type", ["date", [], {}])
def test_invalid_declaration_type_has_field_error(bad_type):
    from workflows.parameters import ParameterError, parameter_metadata
    with pytest.raises(ParameterError) as error:
        parameter_metadata({"bad": {"type": bad_type}})
    assert "bad" in error.value.errors


def test_container_nonfinite_values_and_string_null_are_rejected():
    from workflows.parameters import ParameterError, resolve_parameters
    with pytest.raises(ParameterError) as error:
        resolve_parameters({"text": {"default": "id"}, "data": {"default": {}}},
                           {"text": None, "data": '{"loss": NaN}'})
    assert set(error.value.errors) == {"text", "data"}


def test_resolver_does_not_alias_defaults_or_supplied_containers():
    from workflows.parameters import resolve_parameters
    declared = {"paths": {"default": ["baseline.pdf"]}, "options": {"default": {}}}
    supplied = {"options": {"seed": 0}}
    result = resolve_parameters(declared, supplied)
    result["paths"].append("new.pdf")
    result["options"]["seed"] = 9
    assert declared["paths"]["default"] == ["baseline.pdf"]
    assert supplied == {"options": {"seed": 0}}


def test_untyped_legacy_declaration_keeps_runtime_values_but_explicit_text_rejects_numbers():
    from workflows.parameters import ParameterError, resolve_parameters
    assert resolve_parameters({"candidates": {}}, {"candidates": [{"id": "008"}]}) == {
        "candidates": [{"id": "008"}]}
    with pytest.raises(ParameterError):
        resolve_parameters({"id": {"type": "string"}}, {"id": 704.0001})


def test_invalid_input_does_not_construct_model_or_skill_dependencies(setup, monkeypatch):
    client, _, _ = setup
    def unexpected():
        pytest.fail("无效参数仍组装执行依赖")
    for key in ("_registry", "_llm", "_hub"):
        monkeypatch.setattr(c7, key, unexpected)
    response = client.post("/api/workflows/typed/run", json={"params": {"arxiv_id": 704.0001}})
    assert response.status_code == 422


@pytest.mark.parametrize('value',[None,'','   ',[],{}])
def test_explicit_required_parameter_cannot_execute_with_empty_content(value):
    from workflows.parameters import ParameterError, resolve_parameters
    with pytest.raises(ParameterError,match='必填'):
        resolve_parameters({'result_root':{'type':'string','required':True}}, {'result_root':value})


def test_required_preserves_real_false_zero_and_optional_none():
    from workflows.parameters import resolve_parameters
    assert resolve_parameters({'enabled':{'type':'boolean','required':True},'count':{'type':'integer','required':True},'optional':{'type':'string'}}, {'enabled':False,'count':0})=={'enabled':False,'count':0,'optional':None}
