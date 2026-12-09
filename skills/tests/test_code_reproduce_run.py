r"""Tests for code_reproduce skill — run action (B-013-2).

build_steps / run_steps / run_reproduce 的单测都在 tmp_path 内执行真实命令，
避免 mock subprocess（让端到端的退出码和 cwd 行为真实跑通）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from skills.research.code_reproduce import (
    build_steps,
    run_steps,
    run_reproduce,
    run,
)


# ─── build_steps ───────────────────────────────────────────────────────────────


class TestBuildSteps:
    """探测结果 → 步骤列表。"""

    def _fake_env(self, **overrides):
        env = {
            "kind": "pip",
            "file": "requirements.txt",
            "install_cmd": "python -m pip install -r requirements.txt",
        }
        env.update(overrides)
        return env

    def test_with_venv_and_install(self):
        steps = build_steps(
            self._fake_env(), workdir="/tmp/repro",
            venv=True, run_command="python train.py",
        )
        cmds = [s["cmd"] for s in steps]
        # 建环境 + 依赖 + 用户命令；离线复现不先连接包仓库升级 pip。
        assert any("-m venv" in c for c in cmds)
        assert not any("install -U pip" in c for c in cmds)
        assert any("install -r requirements.txt" in c for c in cmds)
        assert "python train.py" in cmds

    def test_without_venv(self):
        steps = build_steps(
            self._fake_env(), workdir="/tmp/repro",
            venv=False, run_command=None,
        )
        cmds = [s["cmd"] for s in steps]
        assert not any("-m venv" in c for c in cmds)
        assert any("install -r requirements.txt" in c for c in cmds)

    def test_no_install_cmd_warns(self):
        """无 install_cmd 时退化为读 README，不伪造训练命令。"""
        env = self._fake_env(install_cmd=None)
        steps = build_steps(env, workdir="/tmp/repro", run_command=None)
        cmds = [s["cmd"] for s in steps]
        assert any("cat README.md" in c for c in cmds)
        # 不该凭空加训练命令
        assert not any("train" in c for c in cmds)

    def test_no_run_command_does_not_invent_steps(self):
        """用户没指定 run_command 时步骤列表只剩环境相关命令。"""
        steps = build_steps(
            self._fake_env(), workdir="/tmp/repro", run_command=None,
        )
        assert len(steps) == 2  # 建 venv + 安装声明依赖

    def test_why_field_provided(self):
        """每步都带 why，用户能一眼看出意图。"""
        steps = build_steps(
            self._fake_env(), workdir="/tmp/repro", run_command="python x.py",
        )
        for step in steps:
            assert step["why"]


# ─── run_steps ─────────────────────────────────────────────────────────────────


class TestRunStepsDryRun:
    """dry_run=True: 不执行任何命令，但要把命令写入日志。"""

    def test_dry_run_writes_log_without_executing(self, tmp_path):
        steps = [{"cmd": "echo hello", "why": "should not actually run"}]
        result = run_steps(steps, workdir=str(tmp_path), dry_run=True)

        assert result["dry_run"] is True
        assert result["executed"] == 0
        assert result["failed"] is None
        # 日志存在
        log = Path(result["log_path"]).read_text(encoding="utf-8")
        assert "$ echo hello" in log
        assert "# code_reproduce log" in log

    def test_dry_run_records_all_steps(self, tmp_path):
        steps = [
            {"cmd": "false", "why": "would fail if executed"},
            {"cmd": "echo done", "why": "marker"},
        ]
        run_steps(steps, workdir=str(tmp_path), dry_run=True)
        log = Path(tmp_path / "repro.log").read_text(encoding="utf-8")
        assert "$ false" in log
        assert "$ echo done" in log


class TestRunStepsExecute:
    """dry_run=False: 真实执行，验证退出码与日志落盘。"""

    def test_success_executes_and_logs(self, tmp_path):
        steps = [
            {"cmd": "echo first", "why": ""},
            {"cmd": "echo second", "why": ""},
        ]
        result = run_steps(steps, workdir=str(tmp_path), dry_run=False)
        assert result["dry_run"] is False
        assert result["executed"] == 2
        assert result["failed"] is None

        log = Path(result["log_path"]).read_text(encoding="utf-8")
        assert "$ echo first" in log
        assert "first" in log  # stdout captured
        assert "$ echo second" in log
        assert "second" in log

    def test_failure_stops_remaining_steps(self, tmp_path):
        steps = [
            {"cmd": "echo before", "why": ""},
            {"cmd": "exit 7", "why": "intentional fail"},
            {"cmd": "echo should-not-run", "why": ""},
        ]
        result = run_steps(steps, workdir=str(tmp_path), dry_run=False)

        assert result["executed"] == 1  # 只跑了第一条
        assert result["failed"] is not None
        assert result["failed"]["index"] == 2
        assert result["failed"]["cmd"] == "exit 7"
        assert result["failed"]["returncode"] == 7

        log = Path(result["log_path"]).read_text(encoding="utf-8")
        assert "before" in log
        assert "[exit 7]" in log
        # 失败后那一步的 stdout 不会进日志
        assert "should-not-run" not in log

    def test_timeout_records_failure(self, tmp_path):
        """subprocess.TimeoutExpired 也要被记录为失败，不抛裸异常。"""
        steps = [{"cmd": "sleep 5", "why": "will be killed"}]
        result = run_steps(steps, workdir=str(tmp_path), dry_run=False,
                           step_timeout=1)

        assert result["failed"] is not None
        assert "超时" in result["failed"]["error"]
        assert "1s" in result["failed"]["error"]

        log = Path(result["log_path"]).read_text(encoding="utf-8")
        assert "[timeout]" in log

    def test_log_path_relative_to_workdir(self, tmp_path):
        steps = [{"cmd": "true", "why": ""}]
        result = run_steps(steps, workdir=str(tmp_path),
                           log_path="custom.log", dry_run=True)
        assert result["log_path"].endswith("custom.log")
        assert (tmp_path / "custom.log").exists()


# ─── run_reproduce ─────────────────────────────────────────────────────────────


class TestRunReproduce:
    """run_reproduce 集成入口。"""

    def test_unknown_env_with_no_install_cmd_returns_error(self, tmp_path):
        """环境未识别且无 install_cmd 时直接返回错误。"""
        # 空目录里什么都没有
        env = {"kind": "unknown", "file": None, "install_cmd": None}
        result = run_reproduce(workdir=str(tmp_path), env=env, dry_run=True)
        assert "error" in result
        assert "未识别" in result["error"]

    def test_reuses_injected_env(self, tmp_path):
        """env 直接传入时不重新 detect_env，避开网络/IO 限制。"""
        env = {
            "kind": "pip",
            "file": "requirements.txt",
            "install_cmd": "echo install-step",
        }
        result = run_reproduce(
            workdir=str(tmp_path), env=env, dry_run=True, venv=False,
        )
        assert "error" not in result
        assert any("install-step" in s["cmd"] for s in result["steps"])

    def test_returns_steps_and_env(self, tmp_path):
        env = {
            "kind": "pip",
            "file": "requirements.txt",
            "install_cmd": "true",
        }
        result = run_reproduce(
            workdir=str(tmp_path), env=env, dry_run=True,
            venv=True, run_command="echo user-cmd",
        )
        assert result["dry_run"] is True
        assert result["env"]["kind"] == "pip"
        assert any("user-cmd" in s["cmd"] for s in result["steps"])


# ─── run() action=run ─────────────────────────────────────────────────────────


class TestRunAction:
    """run() 的 action=run 透传。"""

    def test_run_action_requires_env_or_workdir(self, tmp_path):
        """无 env 且 workdir 是空目录时返回 '环境未识别'。"""
        result = run(action="run", workdir=str(tmp_path), dry_run=True)
        assert "error" in result

    def test_run_action_with_env_dry_run(self, tmp_path):
        env = {
            "kind": "pip",
            "file": "requirements.txt",
            "install_cmd": "true",
        }
        result = run(
            action="run", workdir=str(tmp_path),
            env=env, dry_run=True, venv=False,
        )
        assert "error" not in result
        assert result["dry_run"] is True
        assert isinstance(result["steps"], list)

    def test_unknown_action_returns_error(self):
        result = run(action="bogus")
        assert "error" in result
        assert "valid_actions" in result
