"""真实短进程验证当前 stdout 的来源，防止旧日志或失败输出形成假通过。"""
import json
import shlex
import sys
from pathlib import Path

import pytest

from skills.research.code_reproduce import build_steps, run_reproduce, run_steps


PAYLOAD = {"schema_version": 1, "conditions": {"dataset": "fixture", "split": "test"},
           "metrics": [{"name": "score", "unit": "fraction", "value": 0.9}]}
LINE = "RESEARCH_METRICS: " + json.dumps(PAYLOAD)


def command(code):
    return shlex.quote(sys.executable) + " -c " + shlex.quote(code)


def execute(tmp_path, code, *, role="experiment", dry_run=False):
    return run_steps([{"cmd": command(code), "role": role}], workdir=str(tmp_path), dry_run=dry_run)


def test_successful_stdout_captured_before_log_truncation(tmp_path):
    result = execute(tmp_path, f"print({LINE!r}); print('tail' * 2000)")
    capture = result["metrics_capture"]
    assert capture["state"] == "captured" and capture["data"] == PAYLOAD
    assert capture["producer"] == {"step_index": 1, "command": result["steps"][0]["cmd"], "returncode": 0}
    # 日志含命令本身，只检查实际 stdout 尾部不含标记。
    log = Path(result["log_path"]).read_text()
    assert LINE not in log.split("\n", 3)[-1]


@pytest.mark.parametrize("kind", ["stderr", "failed", "install", "dry_run", "no_marker", "multiple"])
def test_non_measurement_never_captured(tmp_path, kind):
    code = f"print({LINE!r})"
    if kind == "stderr": code = f"import sys; print({LINE!r}, file=sys.stderr)"
    if kind == "failed": code += "; raise SystemExit(7)"
    if kind == "no_marker": code = "print('accuracy=0.9')"
    if kind == "multiple": code += f"; print({LINE!r})"
    result = execute(tmp_path, code, role="install" if kind == "install" else "experiment", dry_run=kind == "dry_run")
    assert result["metrics_capture"]["state"] != "captured"
    if kind == "failed": assert result["failed"]["returncode"] == 7
    if kind == "dry_run": assert result["executed"] == 0


def test_old_logs_and_files_are_not_read(tmp_path):
    (tmp_path / "repro.log").write_text(LINE)
    (tmp_path / "metrics.json").write_text(json.dumps(PAYLOAD))
    result = execute(tmp_path, "print('finished without metrics')")
    assert result["metrics_capture"]["state"] == "missing"


def test_multiple_experiment_commands_not_a_unique_producer(tmp_path):
    steps = [{"cmd": command(f"print({LINE!r})"), "role": "experiment"}] * 2
    result = run_steps(steps, workdir=str(tmp_path), dry_run=False)
    assert result["executed"] == 2 and result["metrics_capture"]["state"] == "invalid"


def test_explicit_command_can_use_existing_environment_with_warning(tmp_path):
    (tmp_path / "README.md").write_text("fixture environment")
    result = run_reproduce(workdir=str(tmp_path), env={"kind": "unknown"}, venv="false", dry_run="false",
                           run_command=command(f"print({LINE!r})"))
    assert result["executed"] == 2 and result["metrics_capture"]["state"] == "captured"
    assert not (tmp_path / ".venv").exists()
    assert any("环境一致性未验证" in w for w in result["warnings"])
    no_command = run_reproduce(workdir=str(tmp_path), env={"kind": "unknown"}, venv=False)
    assert "error" in no_command


def test_only_user_command_marked_as_experiment():
    steps = build_steps({"install_cmd": "installation"}, ".", venv="false", run_command="experiment")
    assert steps == [{"cmd": "installation", "why": "安装依赖（来源：None）"},
                     {"cmd": "experiment", "why": "用户指定的复现命令", "role": "experiment"}]
