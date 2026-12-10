"""本地 CLI Agent 核心与路由单元测试。"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.cli_agents_api import register_cli_agent_routes
from app.backend.llm_runtime import LLMTarget
from core.academic_prompts import RESEARCH_ASSISTANT_IDENTITY_PROMPT
from core.cli_agents import (
    CLI_AGENT_PROVIDERS,
    CLIAgentClient,
    build_agent_env,
    is_cli_agent_provider,
    probe_agent,
    run_agent_task,
)
from core.usage_analytics import estimate_tokens


def test_is_cli_agent_provider():
    for provider in CLI_AGENT_PROVIDERS:
        assert is_cli_agent_provider(provider)
    assert not is_cli_agent_provider("openai")
    assert not is_cli_agent_provider("ollama")
    assert CLI_AGENT_PROVIDERS == (
        "claude_code", "minimax_code", "codex_cli", "antigravity_cli", "pi_cli", "hermes_cli",
    )


@pytest.mark.parametrize(("stdout", "stderr", "returncode", "version"), [
    ("codex-cli 0.175.0\n", "WARNING: cannot create PATH aliases\n", 0, "codex-cli 0.175.0"),
    ("\n", "codex-cli 0.175.0\n", 0, "codex-cli 0.175.0"),
    ("codex-cli 0.175.0\n", "error\n", 1, ""),
])
def test_probe_version_prefers_stdout(monkeypatch, stdout, stderr, returncode, version):
    binary = "/fixtures/codex"
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: binary)

    def run(args, *, capture_output, check, **kwargs):
        assert args == [binary, "--version"]
        assert capture_output and check
        result = subprocess.CompletedProcess(args, returncode, stdout, stderr)
        result.check_returncode()
        return result

    monkeypatch.setattr("core.cli_agents.subprocess.run", run)
    result = probe_agent("codex_cli")
    assert result["status"] == "ok" and result["installed"]
    assert result["version"] == version
    assert result["message"] == (f"Codex CLI 已就绪（{version}）" if version else "Codex CLI 已就绪")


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


@pytest.mark.parametrize("provider", CLI_AGENT_PROVIDERS)
@pytest.mark.parametrize("system", ["", "逐条核查论文主张。"])
def test_chat_passes_research_identity_as_system_instructions(monkeypatch, provider, system):
    expected = RESEARCH_ASSISTANT_IDENTITY_PROMPT
    if system:
        expected += "\n\n" + system
    user = "你现在有哪些功能呢"

    def fake_run(cmd, *, cwd, prompt, **_kwargs):
        if provider not in ("antigravity_cli", "pi_cli", "hermes_cli"):
            assert prompt == user
        if provider == "claude_code":
            assert cmd[cmd.index("--system-prompt") + 1] == expected
        elif provider == "minimax_code":
            path = Path(cwd) / "system_prompt.txt"
            assert cmd[cmd.index("--system-prompt-file") + 1] == str(path)
            assert path.read_bytes() == expected.encode("utf-8")
        elif provider == "antigravity_cli":
            for filename in ("system_prompt.md", "AGENTS.md"):
                assert (Path(cwd) / filename).read_bytes() == expected.encode("utf-8")
            settings_path = Path(cmd[cmd.index("--settings") + 1])
            assert settings_path == Path(cwd) / "settings.json"
            assert json.loads(settings_path.read_text()) == {
                "agentMode": "",
                "toolPermission": "strict",
                "allowNonWorkspaceAccess": False,
                "disableSlashCommands": True,
                "notifications": False,
            }
            assert prompt.endswith("\n") and len(prompt.splitlines()) == 1
            payload = json.loads(prompt)
            assert payload["event"] == "user"
            content = payload["message"]["content"]
            assert content.startswith(f"[System Instructions]\n{expected}\n\n")
            assert content.endswith(f"[User Request]\n{user}")
        elif provider == "pi_cli":
            assert cmd[cmd.index("--system-prompt") + 1] == expected
            assert cmd[-2:] == ["-p", user]
        elif provider == "hermes_cli":
            assert prompt == f"[System Instructions]\n{expected}\n\n[User Request]\n{user}"
        else:
            path = Path(cwd) / "system_prompt.md"
            assert cmd[cmd.index("-c") + 1] == f"model_instructions_file={json.dumps(str(path))}"
            assert path.read_bytes() == expected.encode("utf-8")
            assert path.with_name("AGENTS.md").read_bytes() == expected.encode("utf-8")
        return 0, "我是科研助手。", "", False

    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/agent")
    monkeypatch.setattr("core.cli_agents._run_subprocess", fake_run)
    result = CLIAgentClient(provider).chat_full(system, user, track_usage=False)
    assert result["text"] == "我是科研助手。"
    assert result["usage"]["input_tokens"] == estimate_tokens(f"{expected}\n{user}")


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
        assert cmd[cmd.index("-C") + 1] == str(tmp_path.resolve())
        assert mock_run.call_args.kwargs["prompt"] == "检查目录"
        assert "-c" not in cmd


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


def test_codex_app_server_stream_and_blocking_tools(monkeypatch):
    from core import codex_app_server as codex

    calls = []
    tools = [{"name": "find_paper", "description": "查论文", "inputSchema": {"type": "object"}}]

    def execute(tool, arguments):
        return True, f"{tool}: {arguments['query']}"

    class Pool:
        def iter_turn(self, binary, **kwargs):
            calls.append((binary, kwargs))
            assert kwargs["tool_executor"]("find_paper", {"query": "论文"}) == (True, "find_paper: 论文")
            yield {"text": "", "thinking": "分析", "done": False}
            yield {"text": "", "thinking": "", "done": False, "tool_event": {"phase": "start"}}
            yield {"text": "结论", "thinking": "", "done": False}
            return {"reported_model": "resolved", "usage": {"output_tokens": 10, "available": True}}

    monkeypatch.delenv("RA_CODEX_TRANSPORT", raising=False)
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/codex")
    monkeypatch.setattr(codex, "get_codex_app_server_pool", Pool)
    client = CLIAgentClient("codex_cli", model="selected")
    assert client.supports_dynamic_tools is True
    assert CLIAgentClient("claude_code").supports_dynamic_tools is False
    options = dict(reasoning_effort="high", dynamic_tools=tools, tool_executor=execute, track_usage=False)
    events = list(client.iter_chat_full(" 附加指令 ", " 论文 ", **options))
    assert events[1]["tool_event"] == {"phase": "start"} and events[-1]["output_tokens"] == 10
    result = client.chat_full(" 附加指令 ", " 论文 ", **options)
    assert result["text"] == "结论" and result["thinking"] == "分析"
    assert result["reported_model"] == "resolved"
    assert len(calls) == 2
    for binary, kwargs in calls:
        assert binary == "/fixtures/codex"
        assert kwargs["system_prompt"] == f"{RESEARCH_ASSISTANT_IDENTITY_PROMPT}\n\n附加指令"
        assert kwargs["user_prompt"] == "论文"
        assert kwargs["model"] == "selected" and kwargs["effort"] == "high"
        assert kwargs["dynamic_tools"] is tools and kwargs["tool_executor"] is execute


@pytest.mark.parametrize("mode", ["exec", "0", "off"])
def test_codex_transport_override(mode, monkeypatch):
    from core import codex_app_server as codex

    monkeypatch.setenv("RA_CODEX_TRANSPORT", mode)
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/codex")
    monkeypatch.setattr(codex, "get_codex_app_server_pool", lambda: pytest.fail("已关闭 app-server"))
    with patch("core.cli_agents._run_subprocess", return_value=(0, "旧传输", "", False)) as run:
        result = CLIAgentClient("codex_cli").chat_full("系统", "用户", track_usage=False, dynamic_tools=[{}])
    assert result["text"] == "旧传输"
    assert run.call_args.args[0][1] == "exec"


@pytest.mark.parametrize("first", [None, {"text": "片段"}, {"thinking": "片段"}, {"tool_event": {"phase": "start"}}])
def test_codex_fallback_only_before_any_chunk(first, monkeypatch):
    from core import codex_app_server as codex

    class Pool:
        def iter_turn(self, *_args, **_kwargs):
            if first is not None:
                yield {"text": "", "thinking": "", "done": False, **first}
            raise codex.CodexAppServerError("连接失败")

    monkeypatch.setenv("RA_CODEX_TRANSPORT", "app_server")
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/codex")
    monkeypatch.setattr(codex, "get_codex_app_server_pool", Pool)
    client = CLIAgentClient("codex_cli")
    with patch("core.cli_agents._run_subprocess", return_value=(0, "回退", "", False)) as run:
        stream = client.iter_chat_full("系统", "用户", track_usage=False)
        if first is None:
            events = list(stream)
            assert events[0]["text"] == "回退" and events[-1]["done"]
            assert run.call_args.args[0][1] == "exec"
        else:
            event = next(stream)
            assert all(event[key] == value for key, value in first.items())
            with pytest.raises(codex.CodexAppServerError, match="连接失败"):
                next(stream)
            run.assert_not_called()


def test_build_agent_env_drops_missing_ca_bundle_and_keeps_existing_file(tmp_path, monkeypatch):
    valid_ca = tmp_path / "valid_ca.pem"
    valid_ca.write_text("-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n", encoding="utf-8")
    missing_ca = tmp_path / "missing_ca.pem"
    monkeypatch.setenv("SSL_CERT_FILE", str(missing_ca))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(valid_ca))

    env = build_agent_env("codex_cli")
    assert "SSL_CERT_FILE" not in env
    assert env["REQUESTS_CA_BUNDLE"] == str(valid_ca)

    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "   ")
    env2 = build_agent_env("codex_cli")
    assert "SSL_CERT_FILE" not in env2
    assert "REQUESTS_CA_BUNDLE" not in env2


def test_codex_exec_classifies_errors_for_relay_without_leaking_secrets(monkeypatch):
    from core.model_relay import classify_relay_error

    monkeypatch.setenv("RA_CODEX_TRANSPORT", "exec")
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/codex")
    client = CLIAgentClient("codex_cli")

    cases = [
        (
            "Failed to read CA certificate file /private/proxy_cert_123.pem: No such file or directory",
            "transient",
            True,
            False,
            "/private/proxy_cert_123.pem",
        ),
        (
            "You hit your usage limit; try again in 20 minutes; token=sk-secret-token",
            "quota_exhausted",
            True,
            True,
            "sk-secret-token",
        ),
        (
            "HTTP 429 too many requests; Bearer secret-bearer-999",
            "rate_limited",
            True,
            False,
            "secret-bearer-999",
        ),
    ]
    for stderr_text, expected_kind, expected_failover, expected_trip, secret in cases:
        with patch("core.cli_agents._run_subprocess", return_value=(1, "", stderr_text, False)):
            with pytest.raises(RuntimeError) as exc_info:
                client.chat_full("系统", "用户", track_usage=False)
        msg = str(exc_info.value)
        assert secret not in msg
        fault = classify_relay_error(msg)
        assert fault["error_kind"] == expected_kind
        assert fault["failover"] is expected_failover
        assert fault["trip_circuit"] is expected_trip
        if expected_kind == "quota_exhausted":
            assert fault.get("reset_source") == "error_message"


def test_three_tier_relay_codex_tls_error_continues_to_antigravity(monkeypatch):
    from core.model_relay import ModelRelayRouter

    monkeypatch.setenv("RA_CODEX_TRANSPORT", "exec")
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda p: f"/fixtures/{p}")
    chain = [
        {"provider": "minimax_code", "model": "minimax/MiniMax-M3.1-Flash"},
        {"provider": "codex_cli", "model": "codex-cli (本地默认)"},
        {"provider": "antigravity_cli", "model": "antigravity-cli (本地默认)"},
    ]
    router = ModelRelayRouter(chain)
    codex_client = CLIAgentClient("codex_cli")

    def call(provider, model, packet):
        if provider == "minimax_code":
            raise RuntimeError("MiniMax Code 调用失败（退出码 1）：quota_exceeded：模型服务额度已用尽")
        if provider == "codex_cli":
            with patch(
                "core.cli_agents._run_subprocess",
                return_value=(1, "", "Failed to read CA certificate file /private/tmp/cert.pem: os error 2", False),
            ):
                return codex_client.chat_full("系统", "用户", track_usage=False)
        return {"text": "由 Antigravity CLI 接力完成"}

    outcome = router.execute_with_relay(call, now_fn=lambda: 1_800_000_000)
    assert outcome["ok"] is True
    assert outcome["active_provider"] == "antigravity_cli"
    assert outcome["result"]["text"] == "由 Antigravity CLI 接力完成"
    assert [(e["from_provider"], e["to_provider"], e["error_kind"]) for e in outcome["handoff_events"]] == [
        ("minimax_code", "codex_cli", "quota_exhausted"),
        ("codex_cli", "antigravity_cli", "transient"),
    ]


def test_codex_app_server_quota_skips_exec_fallback_for_fast_relay(monkeypatch):
    from core import codex_app_server as codex

    class QuotaPool:
        def iter_turn(self, *_args, **_kwargs):
            raise codex.CodexAppServerError("Codex 对话生成失败：quota_exceeded：模型服务额度已用尽")
            yield  # pragma: no cover

    monkeypatch.setenv("RA_CODEX_TRANSPORT", "app_server")
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/codex")
    monkeypatch.setattr(codex, "get_codex_app_server_pool", QuotaPool)
    client = CLIAgentClient("codex_cli")
    with patch("core.cli_agents._run_subprocess") as run:
        with pytest.raises(codex.CodexAppServerError, match="quota_exceeded"):
            list(client.iter_chat_full("系统", "用户", track_usage=False))
        run.assert_not_called()


def _closed_loopback_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_build_agent_env_drops_dead_loopback_proxy_and_keeps_live_or_remote(monkeypatch):
    import socket

    dead_port = _closed_loopback_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as live_sock:
        live_sock.bind(("127.0.0.1", 0))
        live_sock.listen(1)
        live_port = live_sock.getsockname()[1]

        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{dead_port}")
        monkeypatch.setenv("HTTPS_PROXY", f"http://localhost:{live_port}")
        monkeypatch.setenv("http_proxy", "http://proxy.example:8080")
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{dead_port}")

        env = build_agent_env("minimax_code")
        assert "HTTP_PROXY" not in env
        assert "https_proxy" not in env
        assert env["HTTPS_PROXY"] == f"http://localhost:{live_port}"
        assert env["http_proxy"] == "http://proxy.example:8080"


def test_prune_and_sanitize_subprocess_env_cleans_dead_loopback_and_missing_ca(tmp_path, monkeypatch):
    import socket
    from core.cli_agents import prune_stale_proxy_env, sanitize_subprocess_env

    dead_port = _closed_loopback_port()
    valid_ca = tmp_path / "valid.pem"
    valid_ca.write_text("-----BEGIN CERTIFICATE-----\nOK\n-----END CERTIFICATE-----\n", encoding="utf-8")
    missing_ca = tmp_path / "missing.pem"

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as live_sock:
        live_sock.bind(("127.0.0.1", 0))
        live_sock.listen(1)
        live_port = live_sock.getsockname()[1]

        raw = {
            "PATH": "/usr/bin",
            "HTTP_PROXY": f"http://127.0.0.1:{dead_port}",
            "HTTPS_PROXY": f"http://127.0.0.1:{live_port}",
            "CURL_CA_BUNDLE": str(missing_ca),
            "NODE_EXTRA_CA_CERTS": str(missing_ca),
            "SSL_CERT_FILE": str(valid_ca),
        }
        cleaned = sanitize_subprocess_env(raw)
        assert "HTTP_PROXY" not in cleaned
        assert "CURL_CA_BUNDLE" not in cleaned
        assert "NODE_EXTRA_CA_CERTS" not in cleaned
        assert cleaned["HTTPS_PROXY"] == f"http://127.0.0.1:{live_port}"
        assert cleaned["SSL_CERT_FILE"] == str(valid_ca)

        removed = prune_stale_proxy_env(raw)
        assert removed == ["CURL_CA_BUNDLE", "HTTP_PROXY", "NODE_EXTRA_CA_CERTS"]


def test_codex_exec_passes_reasoning_effort(monkeypatch):
    monkeypatch.setenv("RA_CODEX_TRANSPORT", "exec")
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda _: "/fixtures/codex")
    client = CLIAgentClient("codex_cli", model="gpt-6.2-sol")
    with patch("core.cli_agents._run_subprocess", return_value=(0, "OK", "", False)) as run:
        res = client.chat_full("系统", "用户", reasoning_effort="high", track_usage=False)
    assert res["text"] == "OK"
    cmd = run.call_args.args[0]
    assert "-m" in cmd and "gpt-6.2-sol" in cmd
    assert 'model_reasoning_effort="high"' in cmd


def test_scan_installed_cli_agents_only_reports_binary_and_installed(monkeypatch):
    from core.cli_agents import CLI_AGENT_PROVIDERS, scan_installed_cli_agents

    monkeypatch.setattr(
        "core.cli_agents.find_agent_binary",
        lambda p: "/secret/home/bin/mcode" if p in ("minimax_code", "codex_cli") else None,
    )
    items = scan_installed_cli_agents()
    assert [item["provider"] for item in items] == list(CLI_AGENT_PROVIDERS)
    by_provider = {item["provider"]: item for item in items}
    assert by_provider["minimax_code"]["installed"] is True
    assert by_provider["codex_cli"]["installed"] is True
    assert by_provider["claude_code"]["installed"] is False
    assert all("path" not in item and "/secret/" not in str(item) for item in items)
