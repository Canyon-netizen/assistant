"""本地自定义 CLI 的配置校验、探测和执行。"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import nullcontext
from pathlib import Path

from core.cli_agents import (
    _ANSI_ESCAPE,
    _AntigravityStreamEvents,
    _is_cancelled,
    _json_object,
    _message_content,
    _PiStreamEvents,
    _stream_subprocess,
    build_agent_env,
)

CUSTOM_CLI_INPUT_MODES: tuple[str, ...] = ("stdin", "arg")
CUSTOM_CLI_OUTPUT_MODES: tuple[str, ...] = ("text", "jsonl")
CUSTOM_CLI_PRESETS: list[dict] = [
    {"id": "opencode", "label": "OpenCode", "cli_binary": "opencode",
     "cli_args": ["run", "--model", "{model}"], "cli_input_mode": "stdin", "cli_output_mode": "text",
     "hint": "通过 opencode run 执行，经 stdin 传入提示词"},
    {"id": "gemini_cli", "label": "Gemini CLI", "cli_binary": "gemini",
     "cli_args": ["-m", "{model}", "-p", "{prompt}"], "cli_input_mode": "arg", "cli_output_mode": "text",
     "hint": "调用本机 Google Gemini CLI"},
    {"id": "aider", "label": "Aider", "cli_binary": "aider",
     "cli_args": ["--model", "{model}", "--message", "{prompt}", "--yes-always", "--no-git"],
     "cli_input_mode": "arg", "cli_output_mode": "text", "hint": "调用本机 Aider 非交互执行"},
    {"id": "custom_script", "label": "自定义脚本", "cli_binary": "python3",
     "cli_args": ["agent.py", "--model", "{model}"], "cli_input_mode": "stdin", "cli_output_mode": "text",
     "hint": "调用任意本地 Python/Shell Agent 脚本"},
]
_PLACEHOLDER = re.compile(r"\{(prompt|model|system|workdir)\}")


def validate_custom_cli_config(
    cli_binary: str, cli_args: list[str] | tuple[str, ...] = (),
    cli_input_mode: str = "stdin", cli_output_mode: str = "text",
) -> dict:
    if not isinstance(cli_binary, str) or any(c in cli_binary for c in "\x00\r\n"):
        raise ValueError("自定义命令必须是有效的文件名或路径")
    binary = cli_binary.strip()
    if not binary or len(binary) > 300 or binary.startswith("-") or any(c.isspace() for c in binary):
        raise ValueError("自定义命令须为 1–300 字符的文件名或路径，不能含空白或以 - 开头")
    if not isinstance(cli_args, (list, tuple)) or len(cli_args) > 32 or any(
        not isinstance(arg, str) or len(arg) > 1000 or "\x00" in arg for arg in cli_args
    ):
        raise ValueError("自定义命令参数须为列表，最多 32 个，每个最多 1000 字符且不能含 NUL")
    if cli_input_mode not in CUSTOM_CLI_INPUT_MODES:
        raise ValueError("自定义命令输入模式须为 stdin 或 arg")
    if cli_output_mode not in CUSTOM_CLI_OUTPUT_MODES:
        raise ValueError("自定义命令输出模式须为 text 或 jsonl")
    return {"cli_binary": binary, "cli_args": list(cli_args),
            "cli_input_mode": cli_input_mode, "cli_output_mode": cli_output_mode}


def resolve_custom_cli_binary(cli_binary: str) -> str | None:
    cli_binary = validate_custom_cli_config(cli_binary)["cli_binary"]
    if "~" in cli_binary or os.sep in cli_binary or (os.altsep and os.altsep in cli_binary):
        try:
            path = Path(cli_binary).expanduser().absolute()
            return str(path) if path.is_file() and os.access(path, os.X_OK) else None
        except (OSError, RuntimeError):
            return None
    found = shutil.which(cli_binary, path=build_agent_env("custom_cli")["PATH"])
    return os.path.abspath(found) if found else None


def probe_custom_cli(cli_binary: str, *, timeout: float = 5.0) -> dict:
    from core.runtime_relay_client import redact_relay_secrets

    result = {"installed": False, "binary": cli_binary, "path": "", "version": "", "message": ""}
    try:
        binary = validate_custom_cli_config(cli_binary)["cli_binary"]
    except ValueError as exc:
        return {**result, "message": str(exc)}
    resolved = resolve_custom_cli_binary(binary)
    if not resolved:
        return {**result, "binary": binary, "message": f"未在本机找到自定义命令：{binary}"}
    result.update(installed=True, binary=binary, path=resolved, message="自定义命令已就绪")
    try:
        proc = subprocess.run(
            [resolved, "--version"], shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=build_agent_env("custom_cli"),
            timeout=timeout, check=True,
        )
        version = redact_relay_secrets(_ANSI_ESCAPE.sub("", proc.stdout.decode("utf-8", errors="replace")))
        result["version"] = next((line.strip()[:80] for line in version.splitlines() if line.strip()), "")
    except OSError as exc:
        result.update(installed=False, message=f"无法启动自定义命令：{redact_relay_secrets(str(exc))}")
    except subprocess.SubprocessError:
        result["message"] = "已找到自定义命令，但无法读取版本"
    return result


def build_custom_cli_argv(
    resolved_binary: str, cli_args: list[str] | tuple[str, ...], *, prompt: str, model: str = "",
    system_prompt: str = "", workdir: str = "", input_mode: str = "stdin",
) -> list[str]:
    values = {"prompt": prompt, "model": model, "system": system_prompt, "workdir": workdir}
    args = []
    for arg in cli_args:
        if not model.strip():
            if arg in ("--model={model}", "-m={model}"):
                continue
            if arg == "{model}" and args and args[-1] in ("-m", "--model"):
                args.pop()
                continue
        args.append(_PLACEHOLDER.sub(lambda match: values[match[1]], arg))
    if input_mode == "arg" and not any("{prompt}" in arg for arg in cli_args):
        args.append(prompt)
    return [resolved_binary, *args]


def _jsonl_output(stdout):
    text, thinking = [], []
    model, usage = "", {}
    pi, agy = _PiStreamEvents(), _AntigravityStreamEvents()
    streamed_text = streamed_thinking = False
    for line in stdout.splitlines():
        event = _json_object(line)
        if event is None:
            continue
        if event.get("type") == "stream_event" and isinstance(event.get("event"), dict):
            event = event["event"]
        kind = event.get("type")
        message = event.get("message")
        message = message if isinstance(message, dict) else {}
        payload = message or event
        fragment, thought = "", ""
        if kind in ("message_update", "message_end", "agent_end"):
            chunk = pi.feed(line)
            if chunk:
                fragment, thought = chunk["text"], chunk["thinking"]
            model = pi.receipt.get("reported_model") or model
            usage = pi.receipt.get("normalized_usage") or usage
        elif event.get("event") in ("init", "step_update", "result") or (
            event.get("status") in ("SUCCESS", "ERROR", "CANCELED", "INTERRUPTED") and "response" in event
        ):
            if chunk := agy.feed(line):
                fragment, thought = chunk["text"], chunk["thinking"]
            elif agy.final_text and not text:
                fragment = agy.final_text
            model = agy.receipt.get("reported_model") or model
            usage = agy.finish().get("usage") or usage
        elif kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") in ("agent_message", "reasoning"):
                if item["type"] == "agent_message":
                    fragment = item.get("text")
                else:
                    thought = item.get("text")
        elif kind in ("text_delta", "thinking_delta", "content_block_delta") or "delta" in event:
            delta = event.get("delta")
            if isinstance(delta, dict):
                fragment = delta.get("text") or delta.get("content") or delta.get("output")
                thought = delta.get("thinking")
            elif kind == "thinking_delta":
                thought = delta if isinstance(delta, str) else event.get("thinking")
            else:
                fragment = delta if isinstance(delta, str) else event.get("text")
            if kind == "content_block_delta":
                streamed_text |= bool(fragment)
                streamed_thinking |= bool(thought)
        elif kind not in ("user", "tool", "tool_result") and (kind != "result" or not text):
            fragment = next((payload[field] for field in ("text", "output", "result")
                             if isinstance(payload.get(field), str)), "")
            content, thought = _message_content(payload.get("content"))
            fragment = fragment or content
            if kind == "assistant":
                fragment = "" if streamed_text else fragment
                thought = "" if streamed_thinking else thought
                streamed_text = streamed_thinking = False
        if isinstance(fragment, str) and fragment:
            text.append(fragment)
        if isinstance(thought, str) and thought:
            thinking.append(thought)
        if isinstance(payload.get("model"), str):
            model = payload["model"]
        if not usage or kind not in ("message_update", "message_end", "agent_end"):
            event_usage = payload.get("usage") or event.get("usage")
            if isinstance(event_usage, dict):
                usage = event_usage
    return "".join(text) if text or thinking else stdout, "".join(thinking), model, usage


def run_custom_cli(
    cli_binary: str, cli_args: list[str] | tuple[str, ...] = (), *, prompt: str,
    system_prompt: str = "", model: str = "", workdir: str = "", input_mode: str = "stdin",
    output_mode: str = "text", cancel_event=None, timeout: float = 240.0,
) -> dict:
    from core.runtime_relay_client import redact_relay_secrets

    result = {"ok": False, "status": "error", "text": "", "thinking": "", "model": model,
              "usage": {}, "error": "", "stderr": "", "cancelled": False}
    try:
        config = validate_custom_cli_config(cli_binary, cli_args, input_mode, output_mode)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("自定义命令超时须为有限正数")
        args = config["cli_args"]
        binary = resolve_custom_cli_binary(config["cli_binary"])
        if not binary:
            return {**result, "error": redact_relay_secrets(f"未在本机找到自定义命令：{cli_binary}")}
        if _is_cancelled(cancel_event):
            return {**result, "status": "cancelled", "cancelled": True}
        if system_prompt and not any("{system}" in arg for arg in args):
            prompt = f"[System Instructions]\n{system_prompt}\n\n[User Request]\n{prompt}"
        directory = (nullcontext(str(Path(workdir).expanduser().resolve())) if workdir
                     else tempfile.TemporaryDirectory(prefix="ra_custom_cli_"))
        output = []
        with directory as cwd:
            argv = build_custom_cli_argv(binary, args, prompt=prompt, model=model, system_prompt=system_prompt,
                                         workdir=cwd, input_mode=input_mode)
            events = _stream_subprocess(argv, prompt=prompt, cwd=cwd, timeout=timeout, provider="custom_cli",
                                        cancel_event=cancel_event, input_mode=input_mode, stderr_limit=None)
            try:
                while True:
                    output.append(next(events))
            except StopIteration as done:
                rc, stderr, cancelled = done.value
            finally:
                events.close()
    except (OSError, ValueError, RuntimeError) as exc:
        return {**result, "error": redact_relay_secrets(_ANSI_ESCAPE.sub("", str(exc)))[-500:]}
    stderr = redact_relay_secrets(_ANSI_ESCAPE.sub("", stderr)).strip()[-500:]
    if cancelled:
        return {**result, "status": "cancelled", "cancelled": True, "stderr": stderr}
    stdout = _ANSI_ESCAPE.sub("", "".join(output))
    text, thinking, reported_model, usage = _jsonl_output(stdout) if output_mode == "jsonl" else (stdout, "", "", {})
    error = (stderr or f"自定义命令退出码 {rc}") if rc else ""
    return {**result, "ok": rc == 0, "status": "error" if rc else "ok", "text": text.strip(),
            "thinking": thinking.strip(), "model": reported_model or model, "usage": usage,
            "error": error, "stderr": stderr}
