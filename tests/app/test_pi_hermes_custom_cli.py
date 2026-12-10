"""Pi、Hermes 和自定义 CLI 的离线回归。"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import Mock

import pytest

from core import cli_agents as agents, custom_cli as custom


PI_MESSAGE = {
    "role": "assistant", "stopReason": "stop", "model": "claude-sonnet-4",
    "content": [{"type": "thinking", "thinking": "推理"}, {"type": "text", "text": "答案"}],
    "usage": {"input": 11, "output": 7, "totalTokens": 20},
}
PI_EVENTS = [
    {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "推理"}},
    {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "答案"}},
    {"type": "message_end", "message": PI_MESSAGE},
    {"type": "agent_end", "messages": [PI_MESSAGE]},
]


def jsonl(events):
    return "\n".join(json.dumps(event, ensure_ascii=False) for event in events)


@pytest.fixture
def fake_cli(monkeypatch):
    monkeypatch.setattr(agents, "find_agent_binary", lambda provider: f"/fixture/{provider}")
    run = Mock()
    monkeypatch.setattr(agents, "_run_subprocess", run)
    return run


def test_pi_probe_caches_models_and_falls_back(monkeypatch):
    monkeypatch.setattr(agents, "find_agent_binary", lambda _: "/fixture/pi-probe")
    monkeypatch.setattr(agents, "_PI_MODEL_CACHE", {})
    monkeypatch.setenv("PI_CODING_AGENT_DIR", "/fixture/pi-config")
    monkeypatch.setenv("NOUS_API_KEY", "fixture-nous")
    monkeypatch.setattr(agents.time, "monotonic", Mock(side_effect=[0, 30, 61]))
    listing = (
        "\x1b[31mprovider  model    context\x1b[0m\n"
        "------------\nAvailable models:\n"
        "anthropic claude-sonnet-4 200k\nanthropic claude-sonnet-4 200k\n"
        "openrouter google/gemini-pro extra\nstandalone-model\n"
    )
    check = Mock(side_effect=[listing.encode(), TimeoutExpired("pi", 8)])
    monkeypatch.setattr(agents.subprocess, "run", Mock(return_value=CompletedProcess([], 0, "1.0", "")))
    monkeypatch.setattr(agents.subprocess, "check_output", check)
    expected = ["anthropic/claude-sonnet-4", "google/gemini-pro", "standalone-model"]
    assert agents.probe_agent("pi_cli")["model_names"] == expected
    assert agents.probe_agent("pi_cli")["model_names"] == expected
    fallback = agents.probe_agent("pi_cli")
    assert fallback["model_names"] == [fallback["default_model"]]
    model_calls = [call for call in check.call_args_list if "--list-models" in call.args[0]]
    assert len(model_calls) == 2
    env = model_calls[0].kwargs["env"]
    assert env["PI_CODING_AGENT_DIR"] == "/fixture/pi-config"
    assert "NOUS_API_KEY" not in env


@pytest.mark.parametrize(("contents", "models"), [
    ("model:\n  default: nous/hermes-4\n", ["nous/hermes-4"]),
    ("model: openai/gpt-5\n", ["openai/gpt-5"]),
    ("model: [oops]\n", ["hermes (本地默认)"]),
    ("model: [\n", ["hermes (本地默认)"]),
    ("model: !!python/object:unsafe {}\n", ["hermes (本地默认)"]),
    (None, ["hermes (本地默认)"]),
])
def test_hermes_probe_reads_config_only(monkeypatch, tmp_path, contents, models):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(agents, "find_agent_binary", lambda _: "/fixture/hermes")
    run = Mock(return_value=CompletedProcess([], 0, "1.2.3\n", ""))
    monkeypatch.setattr(agents.subprocess, "run", run)
    if contents is not None:
        (tmp_path / "config.yaml").write_text(contents)
    result = agents.probe_agent("hermes_cli")
    assert result["model_names"] == models
    assert result["version"] == "1.2.3"
    assert run.call_args.args == (["/fixture/hermes", "--version"],)


@pytest.mark.parametrize(("thinking", "effort", "expected"), [
    (False, None, "off"), (None, "none", "off"), (None, "minimal", "minimal"),
    (True, "xhigh", "xhigh"), (None, "max", "max"), (None, "default", None),
])
def test_pi_chat_stream(fake_cli, thinking, effort, expected):
    def run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        assert cwd.name.startswith("ra_pi_cli_") and not list(cwd.iterdir())
        assert "--no-tools" in cmd and "--no-session" in cmd
        assert cmd[cmd.index("--model") + 1] == "anthropic/custom"
        assert cmd[-2:] == ["-p", "[User Request]\n--help"]
        assert kwargs["prompt"] == ""
        if expected is None:
            assert "--thinking" not in cmd
        else:
            assert cmd[cmd.index("--thinking") + 1] == expected
        return 0, jsonl(PI_EVENTS), "", False

    fake_cli.side_effect = run
    client = agents.CLIAgentClient("pi_cli", "anthropic/custom")
    events = list(client.iter_chat_full("规则", "--help", thinking=thinking, reasoning_effort=effort,
                                       track_usage=False))
    assert [event["text"] for event in events] == ["", "答案", ""]
    assert events[0]["thinking"] == "推理"
    final = events[-1]
    assert final["done"] and final["reported_model"] == "claude-sonnet-4"
    assert final["usage"]["total_tokens"] == 20
    assert final["usage"]["source"] == "exact_cli_json"


@pytest.mark.parametrize("output", [
    jsonl([{"type": "agent_end", "messages": [PI_MESSAGE]}]),
    "\x1b[31m答案\x1b[0m",
])
def test_pi_chat_final_message_and_plain_text_fallback(fake_cli, output):
    fake_cli.return_value = (0, output, "", False)
    assert agents.CLIAgentClient("pi_cli").chat_full("", "问题", track_usage=False)["text"] == "答案"
    assert "--model" not in fake_cli.call_args.args[0]


@pytest.mark.parametrize("allow_write", [False, True])
def test_pi_workspace_task(fake_cli, tmp_path, allow_write):
    chunks = []

    def run(cmd, **kwargs):
        assert kwargs["cwd"] == str(tmp_path.resolve())
        assert cmd[cmd.index("--tools") + 1] == (
            "read,write,edit,bash,grep,find,ls" if allow_write else "read,grep,find,ls"
        )
        assert cmd[-4:] == ["--model", "anthropic/custom", "-p", "任务"]
        for line in jsonl(PI_EVENTS).splitlines(keepends=True):
            kwargs["on_chunk"]("stdout", line)
        return 0, jsonl(PI_EVENTS), "", False

    fake_cli.side_effect = run
    result = agents.run_agent_task("pi_cli", "任务", workdir=tmp_path, allow_write=allow_write,
                                   model="anthropic/custom", track_usage=False,
                                   on_chunk=lambda *args: chunks.append(args))
    assert result["ok"] and result["output"] == "答案" and result["thinking"] == "推理"
    assert result["usage"]["input_tokens"] == 11
    assert chunks == [("stdout", "答案")]


def test_hermes_chat_uses_stdin_and_strips_ansi(fake_cli):
    def run(cmd, **kwargs):
        assert cmd == ["/fixture/hermes_cli", "chat", "--query-file", "-", "--quiet",
                       "--toolsets", "none", "--model", "nous/hermes-4"]
        cwd = Path(kwargs["cwd"])
        assert cwd.name.startswith("ra_hermes_cli_") and not list(cwd.iterdir())
        assert kwargs["prompt"].startswith("[System Instructions]\n")
        assert kwargs["prompt"].endswith("规则\n\n[User Request]\n--yolo")
        return 0, "\x1b[32m答案\x1b[0m\n第二行\n", "", False

    fake_cli.side_effect = run
    result = agents.CLIAgentClient("hermes_cli", "nous/hermes-4").chat_full("规则", "--yolo", track_usage=False)
    assert result["text"] == "答案\n第二行"


@pytest.mark.parametrize("allow_write", [False, True])
def test_hermes_workspace_task(fake_cli, tmp_path, allow_write):
    chunks = []
    temp_paths = []

    def run(cmd, **kwargs):
        assert cmd[:7] == ["/fixture/hermes_cli", "chat", "--query-file", "-", "--quiet", "--toolsets",
                           "file,terminal" if allow_write else "file"]
        assert ("--yolo" in cmd) == allow_write
        assert cmd[-2:] == ["--model", "nous/custom"]
        assert kwargs["cwd"] == str(tmp_path.resolve())
        assert kwargs["prompt"] == "任务"
        if not allow_write:
            root = Path(kwargs["env_overrides"]["HERMES_WRITE_SAFE_ROOT"])
            assert root.is_dir() and root != tmp_path
            temp_paths.append(root)
        kwargs["on_chunk"]("stdout", "\x1b[32m结果\x1b[0m\n")
        return 0, "\x1b[32m结果\x1b[0m\n", "", False

    fake_cli.side_effect = run
    result = agents.run_agent_task("hermes_cli", "任务", workdir=tmp_path, allow_write=allow_write,
                                   model="nous/custom", track_usage=False,
                                   on_chunk=lambda *args: chunks.append(args))
    assert result["ok"] and result["output"] == "结果"
    assert chunks == [("stdout", "结果\n")]
    assert all(not path.exists() for path in temp_paths)


@pytest.mark.parametrize(("provider", "stdout", "rc", "stderr"), [
    ("pi_cli", jsonl([{"type": "error", "error": "出错"}]), 0, ""),
    ("pi_cli", jsonl([{"type": "message_end", "message": {"stopReason": "error", "errorMessage": "出错"}}]), 0, ""),
    ("hermes_cli", "", 1, "出错"),
])
def test_native_chat_reports_errors(fake_cli, provider, stdout, rc, stderr):
    fake_cli.return_value = (rc, stdout, stderr, False)
    with pytest.raises(RuntimeError, match="Agent：出错"):
        agents.CLIAgentClient(provider).chat_full("", "问题", track_usage=False)


@pytest.mark.parametrize("provider", ["pi_cli", "hermes_cli"])
def test_native_live_stream_and_cancel(monkeypatch, provider):
    monkeypatch.setattr(agents, "find_agent_binary", lambda _: "/fixture/agent")
    stop = threading.Event()
    closed = threading.Event()
    control = Mock(is_cancelled=stop.is_set)

    def stream(cmd, *, stream_control, **kwargs):
        assert stream_control is control
        try:
            if kwargs["provider"] == "pi_cli":
                yield jsonl(PI_EVENTS[1:2]) + "\n"
            else:
                yield "\x1b[32m答案\x1b[0m\n"
            return -1, "", stream_control.is_cancelled()
        finally:
            closed.set()

    monkeypatch.setattr(agents, "_stream_subprocess", stream)
    client = agents.CLIAgentClient(provider)
    events = client.iter_chat_full("", "问题", stream_control=control, track_usage=False)
    assert next(events)["text"].strip() == "答案"
    stop.set()
    assert next(events)["stop_reason"] == "cancelled"
    assert closed.is_set()

    cancelled = client.chat_full("", "问题", cancel_event=stop, track_usage=False)
    assert cancelled["stop_reason"] == "cancelled"


@pytest.mark.parametrize("binary", ["", "python -m module", "-x", "a\x00b", "a\r", "a\n", "x" * 301])
def test_custom_cli_rejects_invalid_binary(binary):
    with pytest.raises(ValueError):
        custom.validate_custom_cli_config(binary)


@pytest.mark.parametrize("args", ["--flag", [42], ["a"] * 33, ["a" * 1001], ["a\x00b"]])
def test_custom_cli_rejects_invalid_args(args):
    with pytest.raises(ValueError):
        custom.validate_custom_cli_config("python3", args)


@pytest.mark.parametrize("modes", [("pipe", "text"), ("stdin", "yaml")])
def test_custom_cli_rejects_invalid_modes(modes):
    with pytest.raises(ValueError):
        custom.validate_custom_cli_config("python3", (), *modes)


def test_custom_probe_runs_only_version(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-openai")
    run = Mock(return_value=Mock(stdout=b"\x1b[32m1.2.3\x1b[0m\n"))
    monkeypatch.setattr(custom.subprocess, "run", run)
    assert not custom.probe_custom_cli("python -m module")["installed"]
    run.assert_not_called()
    result = custom.probe_custom_cli(sys.executable)
    assert result["installed"] and result["version"] == "1.2.3"
    assert run.call_args.args == ([sys.executable, "--version"],)
    assert run.call_args.kwargs["shell"] is False
    assert "OPENAI_API_KEY" not in run.call_args.kwargs["env"]


def test_custom_cli_argv_replaces_once_and_omits_empty_model():
    args = ["--model", "{model}", "-m={model}", "--model={model}", "-m", "{model}",
            "--message={prompt}", "{system}:{workdir}"]
    assert custom.build_custom_cli_argv("agent", args, prompt="{workdir} $(echo nope)", model=" ",
                                        system_prompt="{model}", workdir="/work", input_mode="arg") == [
        "agent", "--message={workdir} $(echo nope)", "{model}:/work",
    ]
    assert custom.build_custom_cli_argv("agent", ("--model", "{model}"), prompt="some text",
                                        model="model-id", input_mode="arg") == [
        "agent", "--model", "model-id", "some text",
    ]


@pytest.mark.parametrize(("input_mode", "output_mode"), [
    ("stdin", "text"), ("arg", "text"), ("stdin", "jsonl"), ("arg", "jsonl"),
])
def test_custom_real_execution(tmp_path, input_mode, output_mode):
    script = tmp_path / "agent.py"
    script.write_text(
        "import json, os, sys\n"
        "mode, output, *args = sys.argv[1:]\n"
        "assert not os.listdir()\n"
        "assert not os.isatty(0)\n"
        "if mode == 'arg':\n"
        "    assert sys.stdin.read() == ''\n"
        "prompt = sys.stdin.read() if mode == 'stdin' else args[0]\n"
        "if output == 'text':\n"
        "    print('\\x1b[31m' + prompt + '\\x1b[0m')\n"
        "else:\n"
        "    print(json.dumps({'type': 'message_update', 'assistantMessageEvent':"
        " {'type': 'thinking_delta', 'delta': 'plan'}}))\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': prompt}}))\n"
        "    print(json.dumps({'type': 'turn.completed', 'model': 'test-model', 'usage': {'input_tokens': 3}}))\n"
    )
    prompt = '逐字保留 {workdir} "$HOME"; &'
    args = [str(script), input_mode, output_mode]
    result = custom.run_custom_cli(sys.executable, args, prompt=prompt, system_prompt="规则",
                                   input_mode=input_mode, output_mode=output_mode)
    assert result["ok"] and result["status"] == "ok"
    assert result["text"] == f"[System Instructions]\n规则\n\n[User Request]\n{prompt}"
    if output_mode == "jsonl":
        assert result["thinking"] == "plan"
        assert result["model"] == "test-model" and result["usage"] == {"input_tokens": 3}


@pytest.mark.parametrize(("events", "expected"), [
    (PI_EVENTS, "答案"),
    ([{"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "text_delta", "text": "答案"},
    }},
      {"type": "assistant", "message": {"content": [{"type": "text", "text": "答案"}]}},
      {"type": "result", "result": "答案"}], "答案"),
    ([{"event": "result", "result": {"response": "答案"}}], "答案"),
    ([{"output": "答案"}], "答案"),
    ([{"event": "text_delta", "delta": "答案"}], "答案"),
    ([{"type": "assistant", "message": {"content": [{"type": "text", "text": "前文"}]}},
      {"type": "assistant", "message": {"content": [{"type": "text", "text": "答案"}]}}], "前文答案"),
])
def test_custom_jsonl_protocols(events, expected):
    assert custom._jsonl_output(jsonl(events))[0] == expected


def test_custom_jsonl_falls_back_and_errors_are_redacted():
    result = custom.run_custom_cli(sys.executable, ["-c", "print('plain')"], prompt="", output_mode="jsonl")
    assert result["ok"] and result["text"] == "plain"
    result = custom.run_custom_cli(sys.executable, ["-c", "raise SystemExit('token=secret')"], prompt="")
    assert not result["ok"] and result["status"] == "error"
    assert result["error"] == result["stderr"] == "[REDACTED]"


@pytest.mark.skipif(os.name == "nt", reason="POSIX 进程组清理")
@pytest.mark.parametrize("cancel", [False, True])
def test_custom_terminates_process_group(tmp_path, cancel):
    ready = tmp_path / "child-ready"
    survived = tmp_path / "child-survived"
    child = (
        "import pathlib, signal, time;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"pathlib.Path({str(ready)!r}).touch();"
        "time.sleep(1.3);"
        f"pathlib.Path({str(survived)!r}).touch()"
    )
    parent = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', sys.argv[1]])"
    stop = threading.Event()
    cancelled_ready = []

    def cancel_on_ready():
        deadline = time.monotonic() + 2
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        cancelled_ready.append(ready.exists())
        stop.set()

    thread = threading.Thread(target=cancel_on_ready) if cancel else None
    if thread:
        thread.start()
    result = custom.run_custom_cli(sys.executable, ["-c", parent, child], prompt="",
                                   timeout=3 if cancel else 0.7, cancel_event=stop)
    if thread:
        thread.join()
        assert cancelled_ready == [True]
        assert result["status"] == "cancelled" and result["cancelled"]
    else:
        assert result["status"] == "error" and "超时" in result["error"]
    assert not result["ok"] and ready.exists()
    time.sleep(1.35)
    assert not survived.exists()
