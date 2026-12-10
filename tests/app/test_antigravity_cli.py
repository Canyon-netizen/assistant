"""Antigravity CLI 的探测、流协议与后端入口测试。"""
import json
import sqlite3
import subprocess
import threading
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import cli_agents_api, config
from app.backend.llm_runtime import LLMTarget
from core import cli_agents as cli
from core import superagent, usage_analytics

PROVIDER = "antigravity_cli"
BINARY = "/fixtures/agy"
MODEL = "gemini-4-hydrogen-low"
USAGE = {
    "input_tokens": 15832, "output_tokens": 105, "thinking_tokens": 85,
    "cache_read_tokens": 0, "total_tokens": 15937,
}


def _step(step_type, **fields):
    return json.dumps({"event": "step_update", "step_update": {"step_type": step_type, **fields}})


def _result(**fields):
    return json.dumps({"event": "result", "result": {"status": "SUCCESS", **fields}})


@pytest.fixture
def agy(monkeypatch):
    cli._clear_antigravity_model_cache()
    monkeypatch.setattr(cli, "find_agent_binary", lambda provider: BINARY if provider == PROVIDER else None)
    yield
    cli._clear_antigravity_model_cache()


def test_binary_override(tmp_path, monkeypatch):
    binary = tmp_path / "custom-agy"
    binary.touch(mode=0o700)
    monkeypatch.setenv("RA_AGY_BIN", str(binary))
    assert cli.find_agent_binary(PROVIDER) == str(binary)


def test_provider_credential_isolation(monkeypatch):
    credentials = {
        PROVIDER: {"GEMINI_API_KEY", "GOOGLE_API_KEY"},
        "codex_cli": {"OPENAI_API_KEY", "CODEX_API_KEY"},
        "claude_code": {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"},
        "minimax_code": {"MINIMAX_API_KEY"},
    }
    keys = set().union(*credentials.values())
    for key in keys:
        monkeypatch.setenv(key, "fixture")
    for provider, allowed in (*credentials.items(), ("unknown", set()), ("", keys)):
        assert keys.intersection(cli.build_agent_env(provider)) == allowed


def test_probe_models_and_cache(agy, monkeypatch):
    clock = [0.0]
    calls = []
    monkeypatch.setattr(cli, "time", type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])}))
    monkeypatch.setenv("GOOGLE_API_KEY", "fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "other-provider")

    def run(cmd, *, timeout, env, **kwargs):
        assert cmd == [BINARY, "--version"] and timeout == 5
        assert env["GOOGLE_API_KEY"] == "fixture"
        assert "OPENAI_API_KEY" not in env
        return subprocess.CompletedProcess(cmd, 0, "1.5.22\n", "")

    def check_output(cmd, *, stderr, timeout, env):
        assert stderr == subprocess.STDOUT and timeout == 12.0
        assert env["GOOGLE_API_KEY"] == "fixture"
        assert "OPENAI_API_KEY" not in env
        calls.append(cmd)
        return (
            "Fetching available models...\n"
            "\r⠋ Fetching available models...\r\x1b[2K\x1b[32m"
            f"{MODEL}\x1b[0m   Gemini 4 Hydrogen (Low)\r\n"
            "1.5.22\nclaude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
            f"{MODEL}    duplicate\n"
        ).encode()

    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli.subprocess, "check_output", check_output)
    probe = cli.probe_agent(PROVIDER)
    names = [MODEL, "claude-sonnet-5-5-high"]
    assert probe["status"] == "ok" and probe["version"] == "1.5.22"
    assert probe["model_names"] == names
    clock[0] = 59
    assert cli._antigravity_model_names(BINARY) == (names, "")
    assert calls == [[BINARY, "models"]]
    clock[0] = 60
    assert cli._antigravity_model_names(BINARY) == (names, "")
    assert cli._antigravity_model_names(BINARY, force_refresh=True) == (names, "")
    assert cli._antigravity_model_names("/another/agy") == (names, "")
    assert len(calls) == 4


@pytest.mark.parametrize("failure", [
    b"authentication required", subprocess.CalledProcessError(1, "agy models"),
    subprocess.TimeoutExpired("agy models", 5), b"1.5.22\n",
])
def test_model_list_failure_recovers(agy, monkeypatch, failure):
    responses = iter([failure, f"{MODEL}  Gemini 4 Hydrogen (Low)".encode()])

    def check_output(cmd, **_kwargs):
        result = next(responses)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(cli.subprocess, "check_output", check_output)
    probe = cli.probe_agent(PROVIDER)
    assert probe["installed"] and probe["model_names"] == [probe["default_model"]]
    if failure == b"authentication required" or isinstance(failure, subprocess.CalledProcessError):
        assert probe["status"] == "warn" and "尚未登录" in probe["message"]
    else:
        assert probe["status"] == "ok"
    assert cli.probe_agent(PROVIDER)["model_names"] == [MODEL]


def test_effort_resolves_without_model_flag_conflicts(agy, monkeypatch):
    high = "gemini-4-hydrogen-high"
    calls = []

    def list_models(cmd, **_kwargs):
        calls.append(cmd)
        return f"{MODEL}  Low\n{high}  High".encode()

    monkeypatch.setattr(cli.subprocess, "check_output", list_models)
    resolve = cli._resolve_antigravity_model_and_effort
    assert resolve(BINARY, MODEL, reasoning_effort="high") == (MODEL, None)
    assert calls == []
    cli._antigravity_model_names(BINARY)
    assert resolve(BINARY, MODEL, reasoning_effort=" HIGH ") == (high, None)
    assert resolve(BINARY, MODEL, reasoning_effort="xhigh") == (MODEL, None)
    assert resolve(BINARY, MODEL, reasoning_effort="low") == (MODEL, None)
    assert resolve(BINARY, "gemini-pro-orchestrator", reasoning_effort="high") == ("gemini-pro-orchestrator", None)
    assert resolve(BINARY, "", reasoning_effort="max") == ("", "max")
    default = cli.CLI_AGENT_SPECS[PROVIDER]["default_model"]
    assert resolve(BINARY, default, thinking=False, reasoning_effort="default") == ("", "low")
    assert resolve(BINARY, "", reasoning_effort="other") == ("", None)
    assert calls == [[BINARY, "models"]]


def test_live_chat_stream_and_exact_usage(agy, monkeypatch):
    read = []
    ledger = []
    lines = [
        json.dumps({"event": "init", "init": {"model": MODEL}}),
        _step("reasoning", text_delta="核查"),
        _step("agent_response", text_delta="我是科研助手"),
        _step("agent_response", text_delta="。\n", usage={**USAGE, "output_tokens": 100}),
        _result(response="我是科研助手。\n", usage=USAGE),
    ]

    def stream(cmd, **kwargs):
        assert cmd == [
            BINARY, "--input-format", "stream-json", "--output-format", "stream-json",
            "--disable-slash-commands", "--settings", str(Path(kwargs["cwd"]) / "settings.json"),
            "--print-timeout", "240s", "--model", MODEL,
        ]
        for line in lines:
            read.append(line)
            yield line
        return 0, "", False

    monkeypatch.setattr(cli, "_stream_subprocess", stream)
    monkeypatch.setattr(cli, "_record_cli_usage", lambda *args: ledger.append(args))
    with closing(cli.CLIAgentClient(PROVIDER, MODEL).iter_chat_full(
        "", "介绍自己", reasoning_effort="high",
    )) as events:
        assert next(events) == {"text": "", "thinking": "核查", "done": False}
        assert len(read) == 2
        assert next(events)["text"] == "我是科研助手"
        assert len(read) == 3
        assert next(events)["text"] == "。\n"
        done = next(events)
        assert done["done"] and done["reported_model"] == MODEL and done["stop_reason"] == "end_turn"
        assert done["output_tokens"] == 105 and done["usage"]["source"] == "exact_cli_json"
        assert all(done["usage"][key] == value for key, value in USAGE.items())
        assert cli.extract_cli_usage(PROVIDER, "\n".join(lines), "", "") == done["usage"]
    assert ledger[0][:4] == (PROVIDER, MODEL, "chat", "chat")
    assert ledger[0][4] == done["usage"] and ledger[0][-1] == "ok"


def test_chat_final_text_and_step_usage_fallback(agy, monkeypatch):
    def run(cmd, **_kwargs):
        assert cmd[-2:] == ["--effort", "low"]
        return 0, "\n".join([_step("agent_response", usage=USAGE), _result(response="完成")]), "", False

    monkeypatch.setattr(cli, "_run_subprocess", run)
    result = cli.CLIAgentClient(PROVIDER).chat_full("", "核查", thinking=False, track_usage=False)
    assert result["text"] == "完成" and result["usage"]["cache_read_tokens"] == 0


@pytest.mark.parametrize(("stdout", "stderr", "rc", "message"), [
    (_result(response="", denied_actions=[{"action": "command", "display_name": "Bash"}]), "", 0, "受限工具"),
    (_result(status="ERROR", error="authentication required fixture-secret"), "", 0, "尚未登录"),
    ("", "429 rate limit fixture-secret", 1, "额度不足或请求频率受限"),
    (json.dumps({"status": "ERROR", "error": "invalid model selection fixture-secret"}), "", 1, "所选模型不可用"),
])
def test_chat_errors_are_classified(agy, monkeypatch, stdout, stderr, rc, message):
    monkeypatch.setattr(cli, "_run_subprocess", lambda *args, **kwargs: (rc, stdout, stderr, False))
    with pytest.raises(RuntimeError, match=message) as exc:
        list(cli.CLIAgentClient(PROVIDER).iter_chat_full("", "核查", track_usage=False))
    assert "fixture-secret" not in str(exc.value)


def test_chat_cancellation(agy, monkeypatch):
    cancel_event = threading.Event()

    def stream(_cmd, *, cancel_event, **_kwargs):
        yield _step("agent_response", text_delta="部分")
        assert cancel_event.is_set()
        return -1, "", True

    monkeypatch.setattr(cli, "_stream_subprocess", stream)
    events = cli.CLIAgentClient(PROVIDER).iter_chat_full("", "核查", cancel_event=cancel_event, track_usage=False)
    assert next(events)["text"] == "部分"
    cancel_event.set()
    done, = events
    assert done["done"] and done["stop_reason"] == "cancelled"


@pytest.mark.parametrize("status", ["CANCELED", "INTERRUPTED"])
def test_chat_cli_cancellation_receipt(agy, monkeypatch, status):
    monkeypatch.setattr(
        cli, "_run_subprocess", lambda *args, **kwargs: (1, _result(status=status, response=""), "", False),
    )
    done, = cli.CLIAgentClient(PROVIDER).iter_chat_full("", "核查", track_usage=False)
    assert done["done"] and done["stop_reason"] == "cancelled"


@pytest.mark.parametrize("allow_write", [False, True])
def test_task_permissions_and_live_output(agy, monkeypatch, tmp_path, allow_write):
    chunks = []

    def run(cmd, *, prompt, cwd, on_chunk, **_kwargs):
        settings_file = Path(cmd[cmd.index("--settings") + 1])
        settings = json.loads(settings_file.read_text())
        assert settings_file.name == "task_settings.json" and settings_file.parent != tmp_path
        assert cwd == str(tmp_path.resolve())
        assert cmd[:6] == [BINARY, "--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands"]
        assert cmd[cmd.index("--print-timeout") + 1] == "30s"
        assert cmd[-2:] == ["--model", MODEL]
        assert prompt.endswith("\n") and json.loads(prompt) == {"event": "user", "message": {"content": "检查目录"}}
        assert settings["allowNonWorkspaceAccess"] is False
        assert settings["disableSlashCommands"] is True and settings["notifications"] is False
        if allow_write:
            assert cmd[-5:-2] == ["--mode", "auto", "--sandbox"]
            assert settings["agentMode"] == "auto" and settings["toolPermission"] == "proceed-in-sandbox"
            assert settings["enableTerminalSandbox"] is True
        else:
            assert "--mode" not in cmd and "--sandbox" not in cmd
            assert settings["agentMode"] == "" and settings["toolPermission"] == "request-review"
            assert settings["permissions"] == {
                "allow": ["view_file(*)", "list_dir(*)", "find_by_name(*)", "grep_search(*)"],
                "deny": [
                    "write_to_file(*)", "replace_file_content(*)", "multi_replace_file_content(*)",
                    "run_command(*)", "notebook_edit(*)", "notebook_execution(*)", "sed_file(*)", "delete_knowledge(*)",
                ],
            }
        lines = [_step("tool", tool_name="list_dir"), _step("agent_response", text_delta="完成"),
                 _result(response="完成", usage=USAGE)]
        for line in lines:
            on_chunk("stdout", line + "\n")
        on_chunk("stderr", "诊断\n")
        return 0, "\n".join(lines), "诊断", False

    monkeypatch.setattr(cli, "_run_subprocess", run)
    result = cli.run_agent_task(
        PROVIDER, "检查目录", workdir=tmp_path, allow_write=allow_write, timeout=30, model=MODEL,
        track_usage=False, on_chunk=lambda channel, chunk: chunks.append((channel, chunk)),
    )
    assert result["ok"] and result["output"] == "完成" and result["usage"]["source"] == "exact_cli_json"
    assert result["usage"]["cache_read_tokens"] == 0
    assert chunks == [("stdout", "[tool] list_dir\n"), ("stdout", "完成"), ("stderr", "诊断\n")]


def test_task_error_receipt_overrides_zero_exit_code(agy, monkeypatch, tmp_path):
    stdout = "\n".join([
        _step("agent_response", text_delta="部分"),
        _result(status="ERROR", error="invalid model fixture-secret"),
    ])
    monkeypatch.setattr(cli, "_run_subprocess", lambda *args, **kwargs: (0, stdout, "", False))
    result = cli.run_agent_task(PROVIDER, "检查目录", workdir=tmp_path, track_usage=False)
    assert not result["ok"] and result["output"] == "部分"
    assert "所选模型不可用" in result["stderr"] and "fixture-secret" not in result["stderr"]


def test_saved_cloud_key_does_not_block_provider_switch(agy, monkeypatch):
    cfg = config.AppConfig()
    cfg.llm.provider = "openai"
    cfg.llm.llm_api_key = "stored-cloud-key"
    monkeypatch.setattr(config, "config", cfg)
    monkeypatch.setattr(config, "save_config", lambda candidate: candidate.llm.provider == PROVIDER)
    assert config.apply_flat_updates({"provider": PROVIDER}) == 1
    assert cfg.llm.provider == PROVIDER
    target = LLMTarget.from_settings({"provider": PROVIDER})
    client, error = target.build_client()
    assert not error and client.provider == PROVIDER


def test_analytics_and_routes_accept_provider(agy, monkeypatch):
    assert usage_analytics.SOFTWARE_LABELS[PROVIDER] == "Antigravity CLI (agy)"
    assert usage_analytics.CALLER_LABELS[f"agent_hub:{PROVIDER}"] == "协同台 · Antigravity CLI"
    assert all(usage_analytics._RUNTIME_ALIASES[alias] == PROVIDER for alias in ("agy", "agy_cli"))
    assert PROVIDER in superagent.PROVIDERS

    cfg = config.AppConfig()
    monkeypatch.setattr(config, "config", cfg)
    monkeypatch.setattr(config, "save_config", lambda: True)
    monkeypatch.setattr(cli.subprocess, "check_output", lambda cmd, **kwargs: b"1.5.22")
    monkeypatch.setattr(cli, "_run_subprocess", lambda *args, **kwargs: (0, _result(response="完成"), "", False))
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    app = FastAPI()
    cli_agents_api.register_cli_agent_routes(app)
    with TestClient(app) as client:
        activate = client.post("/api/cli-agents/activate", json={"provider": PROVIDER, "model": MODEL})
        assert activate.status_code == 200 and activate.json()["active_provider"] == PROVIDER
        status = client.get("/api/cli-agents/status").json()
        assert status["using_cli_agent"]
        assert any(item["provider"] == PROVIDER and item["active"] for item in status["agents"])
        run = client.post("/api/cli-agents/run", json={"agent": PROVIDER, "task": "检查目录"})
        assert run.status_code == 200 and run.json()["output"] == "完成"


@pytest.mark.parametrize("legacy_providers", [
    ("minimax_code", "claude_code", "codex_cli", "ollama"),
    ("minimax_code", "claude_code", "codex_cli", "antigravity_cli", "pi_cli", "hermes_cli", "ollama"),
])
def test_superagent_accepts_provider_in_existing_database(tmp_path, legacy_providers):
    path = tmp_path / "superagent.db"
    legacy_schema = superagent._SCHEMA.replace(
        f"CHECK(provider IN {superagent.PROVIDERS})",
        f"CHECK(provider IN {legacy_providers})",
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(legacy_schema)
        db.execute(
            "INSERT INTO router_events (event_id, ts, channel, sender_id, thread_id, text_preview, decision) "
            "VALUES ('event', 1, 'api', 'sender', 'thread', '检查', 'dispatched')"
        )
        db.execute(
            "INSERT INTO worker_tasks (task_id, thread_id, parent_event_id, project_id, title, kind, brief, "
            "needs_write, requires_approval, provider, max_recoveries, timeout_s, stall_timeout_s, created_at, updated_at) "
            "VALUES ('task', 'thread', 'event', '', '检查', 'general', '检查', 0, 0, 'codex_cli', 1, 60, 30, 1, 1)"
        )
        db.execute(
            "INSERT INTO task_messages (task_id, thread_id, role, content, ts) VALUES ('task', 'thread', 'user', '继续', 2)"
        )
        db.execute(
            "INSERT INTO worker_run_receipts"
            " (run_id, task_id, attempt, requested_provider, requested_model, started_ts)"
            " VALUES ('run', 'task', 0, 'codex_cli', 'fixture-model', 1)"
        )
        db.execute(
            "INSERT INTO approval_items"
            " (approval_id, task_id, thread_id, title, risk_level, reason, summary, diff_preview,"
            " artifacts_json, tokens_used, created_at)"
            " VALUES ('approval', 'task', 'thread', '待核对', 'low', '', '', '', '[]', 0, 2)"
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE worker_tasks SET provider = 'openai'")

    store = superagent.SuperAgentStore(path)
    assert store.get_task("task")["provider"] == "codex_cli"
    assert store.list_messages("task")[0]["content"] == "继续"
    assert store.list_approvals()[0]["approval_id"] == "approval"
    with store._write() as db:
        db.execute("UPDATE worker_tasks SET provider = ? WHERE task_id = 'task'", (PROVIDER,))
        db.execute("UPDATE worker_tasks SET provider = 'openai' WHERE task_id = 'task'")
        row = db.execute("SELECT run_id, task_id, requested_provider FROM worker_run_receipts").fetchone()
        assert tuple(row) == ("run", "task", "codex_cli")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert superagent.SuperAgentStore(path).get_task("task")["provider"] == "openai"
