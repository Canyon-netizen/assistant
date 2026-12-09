"""真进程与离线依赖证明命令使用目标环境，防止「只建不用」的假绿灯。"""
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from skills.research import code_reproduce as reproduce
from skills.tests.reproduction_fixture import make_project


def test_relative_spaced_directory_installs_and_runs_in_venv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = make_project(tmp_path / "实验 space")
    # 验证基解释器路径也可以带空格，且父进程的环境不被改动。
    base = tmp_path / "Python interpreter"; base.symlink_to(sys.executable)
    interference = {"PYTHONHOME": "/missing-python-home", "PYTHONPATH": "/wrong-module-path",
        "PIP_TARGET": str(tmp_path / "global-target"), "PIP_PREFIX": str(tmp_path / "global-prefix"), "PIP_USER": "1"}
    for key, value in interference.items(): monkeypatch.setenv(key, value)
    result = reproduce.run(action="run", workdir="实验 space", dry_run="false", venv="true",
        run_command="python experiment.py", python_executable=str(base))
    assert "error" not in result, result
    assert result["executed"] == 3 and result["metrics_capture"]["state"] == "captured"
    assert result["metrics_capture"]["data"]["metrics"][0]["value"] == 0.9
    evidence = json.loads((root / "execution.json").read_text())
    target = root / ".venv"
    assert evidence["prefix"] == str(target) and evidence["base_prefix"] != str(target)
    assert evidence["virtual_env"] == str(target)
    assert evidence["python3_prefix"] == str(target) and str(target) in evidence["pip_version"]
    assert evidence["executable"] == str(target / "bin/python")
    assert Path(evidence["dependency"]).is_relative_to(target)
    assert evidence["count"] == 1
    assert not (root / "实验 space").exists()  # 原缺陷把相对路径重复嵌套。
    assert not (tmp_path / "global-target").exists() and not (tmp_path / "global-prefix").exists()
    assert {key: os.environ[key] for key in interference} == interference
    assert result["execution_environment"]["state"] == "configured"
    assert result["execution_environment"]["scope"] == "command_context"
    assert result["execution_environment"]["base_python"] == str(base)
    assert all("install -U pip" not in step["cmd"] for step in result["steps"])
    assert "目标 venv" in Path(result["log_path"]).read_text()


@pytest.mark.parametrize("shape", ["missing", "cfg_only", "python_only", "not_executable", "relative", "bad_type"])
def test_unusable_target_stops_without_global_fallback(tmp_path, shape):
    target = tmp_path / ".venv"; (target / "bin").mkdir(parents=True)
    if shape in ("cfg_only", "not_executable"): (target / "pyvenv.cfg").write_text("home = /somewhere")
    if shape in ("python_only", "not_executable"):
        (target / "bin/python").write_text("unusable")
        if shape == "python_only": (target / "bin/python").chmod(0o755)
    value = "relative/.venv" if shape == "relative" else (42 if shape == "bad_type" else str(target))
    result = reproduce.run_steps([{"cmd": "touch leaked", "venv_dir": value}, {"cmd": "touch later"}],
        workdir=str(tmp_path), dry_run=False)
    assert result["failed"]["index"] == 1 and result["executed"] == 0 and "error" in result
    assert not (tmp_path / "leaked").exists() and not (tmp_path / "later").exists()


def test_non_python_creator_cannot_report_configured(tmp_path):
    result = reproduce.run_reproduce(str(tmp_path), env={"kind": "pip", "install_cmd": "touch leaked"},
        dry_run=False, python_executable="/usr/bin/true", run_command="touch later")
    assert result["execution_environment"]["state"] == "unavailable"
    assert result["failed"]["index"] == 2 and "不回退" in result["error"]
    assert not (tmp_path / "leaked").exists() and not (tmp_path / "later").exists()


def test_failed_install_stops_experiment(tmp_path):
    result = reproduce.run_reproduce(str(tmp_path), env={"kind": "pip", "install_cmd": "exit 7"},
        dry_run=False, run_command="touch experiment-ran")
    assert result["failed"]["index"] == 2 and result["failed"]["returncode"] == 7
    assert result["metrics_capture"]["state"] == "not_executed"
    assert not (tmp_path / "experiment-ran").exists()


def test_dry_run_only_saves_plan(tmp_path, monkeypatch):
    def unexpected(*a, **k): pytest.fail("干跑不应启动任何子进程")
    monkeypatch.setattr(reproduce.subprocess, "run", unexpected)
    result = reproduce.run_reproduce(str(tmp_path), env={"kind": "pip", "install_cmd": "touch install-ran"},
        dry_run="true", run_command="touch experiment-ran")
    assert result["execution_environment"]["state"] == "planned"
    assert result["executed"] == 0 and not (tmp_path / ".venv").exists()
    assert set(p.name for p in tmp_path.iterdir()) == {"repro.log"}
    assert "仅保存清单日志" in result["warnings"][0]


@pytest.mark.parametrize("requested", ["/missing/python", "missing-python-command", 42])
def test_invalid_base_is_actionable(tmp_path, requested):
    result = reproduce.run_reproduce(str(tmp_path), env={"kind": "pip", "install_cmd": "true"},
        python_executable=requested)
    assert "error" in result and result["execution_environment"]["state"] == "unavailable"
    assert not (tmp_path / "repro.log").exists()


def test_frozen_uses_external_python_and_rejects_gui(tmp_path, monkeypatch):
    monkeypatch.setattr(reproduce.sys, "frozen", True, raising=False)
    monkeypatch.setattr(reproduce.shutil, "which", lambda name: str(tmp_path / "python3"))
    external = tmp_path / "python3"; external.write_text("fixture"); external.chmod(0o755)
    assert reproduce._base_python() == str(external)
    with pytest.raises(ValueError, match="GUI"):
        reproduce._base_python(sys.executable)
    monkeypatch.setattr(reproduce.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="外部 Python"):
        reproduce._base_python()


def test_conda_cannot_silently_mix_with_python_venv(tmp_path):
    env = {"kind": "conda", "install_cmd": "conda env update -f environment.yml --prune"}
    result = reproduce.run_reproduce(str(tmp_path), env=env)
    assert "conda 声明不能装入" in result["error"]
    steps = reproduce.build_steps(env, str(tmp_path), venv="false", python_executable="/ignored")
    assert len(steps) == 1 and steps[0]["cmd"] == env["install_cmd"]
    assert "venv_dir" not in steps[0]


def test_current_context_and_explicit_commands_remain_explicit(tmp_path):
    command = shlex.quote(sys.executable) + " -c " + shlex.quote("import pathlib; pathlib.Path('ran').touch()")
    result = reproduce.run_reproduce(str(tmp_path), env={"kind": "pip", "install_cmd": "true"},
        venv="false", dry_run=False, run_command=command, python_executable="/unused")
    assert "error" not in result and (tmp_path / "ran").exists()
    assert result["steps"][-1]["cmd"] == command
    assert result["execution_environment"]["mode"] == "current"
    assert result["execution_environment"]["venv_dir"] is None
    assert "尚未核对" in result["execution_environment"]["notice"]


def test_cli_passes_selected_interpreter(tmp_path):
    root = make_project(tmp_path / "cli project")
    proc = subprocess.run([sys.executable, "-m", "skills.research.code_reproduce", "--action", "run",
        "--workdir", str(root), "--python-executable", sys.executable,
        "--run-command", "python experiment.py", "--no-dry-run"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "已执行 3 步" in proc.stdout, proc.stdout + proc.stderr
    assert json.loads((root / "execution.json").read_text())["prefix"] == str(root / ".venv")
