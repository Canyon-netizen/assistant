"""本地 CLI Agent（Claude Code / MiniMax Code / Codex CLI）核心与路由单元测试。"""
from __future__ import annotations

import os
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.cli_agents_api import register_cli_agent_routes
from app.backend.llm_runtime import LLMTarget
from core.cli_agents import (
    CLI_AGENT_PROVIDERS,
    CLIAgentClient,
    build_agent_env,
    is_cli_agent_provider,
    run_agent_task,
)


def test_is_cli_agent_provider():
    for provider in ("claude_code", "minimax_code", "codex_cli"):
        assert is_cli_agent_provider(provider)
    assert not is_cli_agent_provider("openai")
    assert not is_cli_agent_provider("ollama")
    assert CLI_AGENT_PROVIDERS == ("claude_code", "minimax_code", "codex_cli")


def test_llm_target_builds_cli_client_without_api_key():
    with patch("core.cli_agents.find_agent_binary", return_value="/opt/homebrew/bin/claude"):
        target = LLMTarget.from_settings({"provider": "claude_code"})
        assert target.reason == ""
        assert target.base_url == "cli://claude_code"
        client, err = target.build_client()
        assert err == ""
        assert isinstance(client, CLIAgentClient)
        assert client.provider == "claude_code"
        assert client.custom_model == ""


def test_llm_target_reports_missing_binary():
    with patch("core.cli_agents.find_agent_binary", return_value=None):
        target = LLMTarget.from_settings({"provider": "minimax_code"})
        assert "MiniMax Code" in target.reason
        client, err = target.build_client()
        assert client is None and "MiniMax Code" in err


def test_cli_agent_client_chat_and_stream():
    with (
        patch("core.cli_agents.find_agent_binary", return_value="/opt/homebrew/bin/mcode"),
        patch(
            "core.cli_agents._run_subprocess",
            return_value=(0, "<think>plan</think>最终结论", "", False),
        ),
    ):
        client = CLIAgentClient("minimax_code")
        assert client.chat("sys", "usr") == "最终结论"
        events = list(client.iter_chat_full("sys", "usr"))
        assert events[0]["text"] == "最终结论"
        assert events[0]["thinking"] == "plan"
        assert events[-1]["done"] is True


def test_run_agent_task_executes_with_bounded_workdir(tmp_path):
    with (
        patch("core.cli_agents.find_agent_binary", return_value="/opt/homebrew/bin/codex"),
        patch("core.cli_agents._run_subprocess", return_value=(0, "分析完成", "", False)) as mock_run,
    ):
        res = run_agent_task("codex_cli", "检查目录", workdir=tmp_path, allow_write=False)
        assert res["ok"] is True
        assert res["output"] == "分析完成"
        cmd = mock_run.call_args.args[0]
        assert cmd[0] == "/opt/homebrew/bin/codex"
        assert "-s" in cmd and "read-only" in cmd


def test_build_agent_env_preserves_path():
    env = build_agent_env()
    assert "PATH" in env and len(env["PATH"]) > 0
    assert env["NO_COLOR"] == "1"


def test_cli_agents_api_routes(tmp_path):
    app = FastAPI()
    register_cli_agent_routes(app)
    client = TestClient(app)

    fake_probe = {
        "provider": "claude_code",
        "label": "Claude Code",
        "binary": "/opt/homebrew/bin/claude",
        "installed": True,
        "status": "ok",
        "version": "2.1.314",
        "default_model": "claude-code (本地默认)",
        "models": 1,
        "model_names": ["claude-code (本地默认)"],
        "message": "Claude Code 已就绪",
        "suggestion": None,
    }
    with patch("app.backend.cli_agents_api.detect_local_agents", return_value=[fake_probe]):
        resp = client.get("/api/cli-agents/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert len(body["agents"]) == 1

    with patch(
        "app.backend.cli_agents_api.run_agent_task",
        return_value={
            "provider": "claude_code",
            "label": "Claude Code",
            "binary": "/opt/homebrew/bin/claude",
            "ok": True,
            "returncode": 0,
            "elapsed_s": 1.2,
            "workdir": str(tmp_path),
            "allow_write": False,
            "output": "OK",
            "thinking": "",
            "stderr": "",
        },
    ):
        resp = client.post(
            "/api/cli-agents/run",
            json={"agent": "claude_code", "task": "hello", "workdir": str(tmp_path)},
        )
        assert resp.status_code == 200
        assert resp.json()["output"] == "OK"
    assert os.path.isdir(tmp_path)
