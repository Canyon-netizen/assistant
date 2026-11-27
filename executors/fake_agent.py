"""按标准输入脚本输出 Codex 同形事件；仅供本地集成测试。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import httpx


def _output(value: dict) -> None:
    sys.stdout.buffer.write((json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _item_event(kind: str, item: dict) -> None:
    _output({"type": kind, "item": item})


def _mcp_tool(call: dict) -> dict:
    """无状态 HTTP 的三次握手共用一个客户端，工具错误保留在结果中。"""
    url = os.environ.get("RA_MCP_URL")
    if not url:
        return {"error": {"message": "没有 RA_MCP_URL：请为假执行者配置 MCP 地址"}, "status": "failed"}
    headers = {"Authorization": "Bearer " + os.environ.get("RA_MCP_TOKEN", ""),
               "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
    try:
        with httpx.Client(headers=headers, timeout=10, trust_env=False) as client:
            response = client.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "fake-agent", "version": "1"}}})
            response.raise_for_status()
            initialized = response.json()
            if "error" in initialized:
                return {"error": initialized["error"], "status": "failed"}
            session_id = response.headers.get("mcp-session-id")
            if session_id:
                client.headers["Mcp-Session-Id"] = session_id
            response = client.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            response.raise_for_status()
            response = client.post(url, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": call["tool"], "arguments": call.get("arguments", {})}})
            response.raise_for_status()
            payload = response.json()
            if "error" in payload:
                return {"error": payload["error"], "status": "failed"}
            result = payload["result"]
            return {"result": {"content": result.get("content", []),
                               "structured_content": result.get("structuredContent")},
                    "status": "failed" if result.get("isError") else "completed"}
    except (httpx.HTTPError, ValueError, KeyError):
        # 不输出请求头或异常里的请求详情，避免把访问令牌带进原始日志。
        return {"error": {"message": "MCP 调用失败：请检查地址、凭证和服务状态"}, "status": "failed"}


def _execute_step(step: dict, index: int) -> None:
    item = {"id": f"item_{index}"}
    if "message" in step:
        _item_event("item.completed", {**item, "type": "agent_message", "text": step["message"]})
    elif "command" in step:
        item.update(type="command_execution", command=" ".join(step["command"]),
                    aggregated_output="", exit_code=None, status="in_progress")
        _item_event("item.started", item)
        completed = subprocess.run(step["command"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        item.update(aggregated_output=completed.stdout.decode("utf-8", errors="backslashreplace"),
                    exit_code=completed.returncode, status="completed" if completed.returncode == 0 else "failed")
        _item_event("item.completed", item)
    elif "mcp_call" in step:
        call = step["mcp_call"]
        item.update(type="mcp_tool_call", server="research_assistant", tool=call["tool"],
                    arguments=call.get("arguments", {}), result=None, error=None, status="in_progress")
        _item_event("item.started", item)
        item.update(_mcp_tool(call))
        _item_event("item.completed", item)
    elif "write" in step:
        change = step["write"]
        path = Path(change["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(change["text"], encoding="utf-8", newline="\n")
        _item_event("item.completed", {**item, "type": "file_change", "status": "completed",
                                       "changes": [{"path": change["path"], "kind": "add"}]})
    elif "show_env" in step:
        present = {name: name in os.environ for name in step["show_env"]}
        _item_event("item.completed", {**item, "type": "agent_message", "text": json.dumps(present)})


def fake_agent_cli() -> None:
    """读完 UTF-8 脚本后才开始写事件，所有行立即刷新。"""
    script = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    _output({"type": "thread.started", "thread_id": str(uuid.uuid4())})
    _output({"type": "turn.started"})
    for index, step in enumerate(script.get("steps", [])):
        _execute_step(step, index)
    failure = script.get("fail")
    if failure:
        _output({"type": "error", "message": failure})
        _output({"type": "turn.failed", "error": {"message": failure}})
        raise SystemExit(1)
    _output({"type": "turn.completed", "usage": script.get("usage", {})})


if __name__ == "__main__":
    fake_agent_cli()
