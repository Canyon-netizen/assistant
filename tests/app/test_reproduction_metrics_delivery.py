"""面板 HTTP 链验证真实进程的核对表在历史回读后仍可预览与下载。"""
import json
import shlex
import sys
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import workflows_api as c7
from skills.registry import SkillRegistry
from skills.tests.reproduction_fixture import make_project, make_reference
from skills.tests.reproduction_repository_fixture import clone, git, source_repository
from workflows.engine import run_workflow

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("reference_value,expected", [(0.9, "参照指标在显式容差内"), (0.95, "指标超出显式容差")])
def test_process_to_http_history_artifact(tmp_path, monkeypatch, reference_value, expected):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    document = {"schema_version": 1, "conditions": {"dataset": "synthetic", "split": "test"},
                "metrics": [{"name": "accuracy", "unit": "fraction", "value": 0.9}]}
    code = "import json; print('RESEARCH_METRICS: ' + json.dumps(" + repr(document) + "))"
    command = shlex.quote(sys.executable) + " -c " + shlex.quote(code)
    reference = tmp_path / "reference.json"
    document["metrics"][0].update(value=reference_value, atol=0, rtol=0, source="演示参照，非真实论文")
    reference.write_text(json.dumps(document))
    templates = tmp_path / "templates"; templates.mkdir()
    spec = {"name": "metric_probe", "params": {"reference_metrics": {"default": str(reference)}},
        "steps": [{"id": "run_repro", "skill": "code_reproduce", "params": {"action": "run",
             "workdir": str(tmp_path), "venv": False, "dry_run": False, "run_command": command,
             "env": {"kind": "pip", "install_cmd": "true"}}},
            {"id": "metrics_check", "type": "agent", "agent": "reproduction_checker",
             "task": "核对本次指标", "depends_on": ["run_repro"], "accept": {"output_contains": '"status": "verified"'}}]}
    (templates / "metric_probe.yaml").write_text(yaml.safe_dump(spec))
    monkeypatch.setattr(c7, "_templates_dir", lambda: templates)
    monkeypatch.setattr(c7, "_registry", lambda: SkillRegistry.from_dir(ROOT / "skills"))
    monkeypatch.setattr(c7, "_llm", lambda: None)
    monkeypatch.setattr(c7, "_hub", lambda: None)
    monkeypatch.setattr(c7, "_engine", lambda: run_workflow)
    for key in ("_RUN_PROGRESS", "_RUN_T0", "_RUN_TASK_T0"):
        monkeypatch.setattr(c7, key, {})
    monkeypatch.setattr(c7, "_RUN_ORDER", [])
    app = FastAPI(); c7.register_workflow_routes(app)
    with TestClient(app) as client:
        response = client.post("/api/workflows/metric_probe/run", json={"run_id": "metrics_delivery"})
        assert response.status_code == 200
        initial = response.json()["result"]
        c7._RUN_PROGRESS.clear()
        saved = client.get("/api/workflows/runs/metrics_delivery").json()
        assert saved["steps"] == initial["steps"] and saved["acceptance"] == initial["acceptance"]
        check = next(s for s in saved["steps"] if s["id"] == "metrics_check")
        assert check["status"] == "ok"  # 步骤执行完成；达标由验收和告警单独表示。
        assert check["accept"] == ("passed" if reference_value == 0.9 else "failed")
        assert bool(check["warning"]) == (reference_value != 0.9)
        assert saved["status"] == ("ok" if reference_value == 0.9 else "partial")
        artifact = check["output_path"]
        preview = client.get("/api/workflows/output", params={"path": artifact}).json()["content"]
        assert expected in preview and "出处未自动核查" in preview
        download = client.get("/api/workflows/output/download", params={"path": artifact})
        assert download.status_code == 200 and download.content == Path(artifact).read_bytes()
        assert "attachment" in download.headers["content-disposition"]


@pytest.mark.parametrize("case", ["offline_venv", "missing_python"])
def test_original_template_uses_selected_python_and_keeps_artifact(tmp_path, monkeypatch, case):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    source = make_project(tmp_path / "local repository", git=True)
    reference = make_reference(tmp_path / "reference.json")
    workdir = tmp_path / "clone with spaces"
    monkeypatch.setattr(c7, "_templates_dir", lambda: ROOT / "workflows/templates")
    monkeypatch.setattr(c7, "_registry", lambda: SkillRegistry.from_dir(ROOT / "skills"))
    monkeypatch.setattr(c7, "_llm", lambda: None)
    monkeypatch.setattr(c7, "_hub", lambda: None)
    monkeypatch.setattr(c7, "_engine", lambda: run_workflow)
    for key in ("_RUN_PROGRESS", "_RUN_T0", "_RUN_TASK_T0"):
        monkeypatch.setattr(c7, key, {})
    monkeypatch.setattr(c7, "_RUN_ORDER", [])
    app = FastAPI(); c7.register_workflow_routes(app)
    with TestClient(app) as client:
        params = {"repo_url": str(source), "workdir": str(workdir), "run_command": "python experiment.py",
                  "dry_run": "false", "repro_venv": "true", "reference_metrics": str(reference),
                  "repro_python": sys.executable if case == "offline_venv" else "/missing/python"}
        response = client.post("/api/workflows/repro_bench/run", json={"run_id": "original_environment", "params": params})
        assert response.status_code == 200
        initial = response.json()["result"]
        c7._RUN_PROGRESS.clear()
        saved = client.get("/api/workflows/runs/original_environment").json()
        assert saved["steps"] == initial["steps"] and saved["status"] == "partial"
        check = next(s for s in saved["steps"] if s["id"] == "metrics_check")
        execution = next(s for s in saved["steps"] if s["id"] == "run_repro")
        if case == "offline_venv":
            evidence = json.loads((workdir / "execution.json").read_text())
            assert evidence["prefix"] == str(workdir / ".venv")
            assert Path(evidence["dependency"]).is_relative_to(workdir / ".venv")
            assert evidence["count"] == 1 and check["accept"] == "passed"
            assert execution["status"] == "ok" and not execution["warning"]
        else:
            assert not (workdir / "execution.json").exists() and not (workdir / ".venv").exists()
            # 返回中含环境诊断，步骤保留结果；执行未发生由告警与核对验收说明。
            assert execution["status"] == "ok" and "不可执行" in execution["warning"]
            assert check["accept"] == "failed"
        preview = client.get("/api/workflows/output", params={"path": check["output_path"]}).json()["content"]
        assert ("参照指标在显式容差内" if case == "offline_venv" else "尚不能核对") in preview
        download = client.get("/api/workflows/output/download", params={"path": check["output_path"]})
        assert download.content == Path(check["output_path"]).read_bytes()


@pytest.mark.parametrize("case", ["new_sha", "reuse", "other_source", "wrong_version", "dirty", "missing_ref", "no_url"])
def test_original_template_binds_source_and_head_before_experiment(tmp_path, monkeypatch, case):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    source, commits = source_repository(tmp_path / "source")
    target = tmp_path / "clone with spaces"
    reference = make_reference(tmp_path / "reference.json")
    ref = commits[0] if case in ("new_sha", "wrong_version") else "main"
    if case != "new_sha": clone(source, target)
    if case == "other_source":
        other, _ = source_repository(tmp_path / "other")
        git(target, "remote", "set-url", "origin", str(other))
    if case == "dirty": (target / "settings.txt").write_text("keep my local edits")
    if case == "missing_ref": ref = "does-not-exist"
    monkeypatch.setattr(c7, "_templates_dir", lambda: ROOT / "workflows/templates")
    monkeypatch.setattr(c7, "_registry", lambda: SkillRegistry.from_dir(ROOT / "skills"))
    monkeypatch.setattr(c7, "_llm", lambda: None)
    monkeypatch.setattr(c7, "_hub", lambda: None)
    monkeypatch.setattr(c7, "_engine", lambda: run_workflow)
    for key in ("_RUN_PROGRESS", "_RUN_T0", "_RUN_TASK_T0"):
        monkeypatch.setattr(c7, key, {})
    monkeypatch.setattr(c7, "_RUN_ORDER", [])
    app=FastAPI(); c7.register_workflow_routes(app)
    with TestClient(app) as client:
        params={"repo_url": "" if case == "no_url" else source.as_uri(), "workdir": str(target),
                "ref":ref,"run_command":shlex.quote(sys.executable)+" experiment.py",
                "dry_run":"false","repro_venv":"false","reference_metrics":str(reference)}
        response=client.post("/api/workflows/repro_bench/run",json={"run_id":"bound_repository","params":params})
        assert response.status_code==200
        initial=response.json()["result"];c7._RUN_PROGRESS.clear()
        saved=client.get("/api/workflows/runs/bound_repository").json()
        assert saved["steps"]==initial["steps"] and saved["status"]=="partial"
        step=next(s for s in saved["steps"] if s["id"]=="metrics_check")
        preview=client.get("/api/workflows/output",params={"path":step["output_path"]}).json()["content"]
        assert "仓库与版本证据" in preview
        if case in ("new_sha","reuse"):
            expected=commits[0] if case=="new_sha" else commits[1]
            assert step["accept"]=="passed" and expected in preview
            assert json.loads((target/'execution.json').read_text())["count"]==1
            assert "官方仓库尚未核查" in preview and "未跟踪文件" in preview
        else:
            assert step["accept"]=="failed" and "仓库来源未绑定" in preview
            assert not (target/'execution.json').exists()
            execution=next(s for s in saved["steps"] if s["id"]=="run_repro")
            assert execution["warning"] or execution["error"]
        raw=client.get("/api/workflows/output/download",params={"path":step["output_path"]}).content
        assert raw==Path(step["output_path"]).read_bytes()
