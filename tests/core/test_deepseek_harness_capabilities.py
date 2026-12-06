"""DeepSeek Harness 核心直接可用能力回归：文件读写/编辑、检索、终端、网页抓取、执行清单与运行期护栏。"""
from __future__ import annotations

import ast
import io
import json
import socket
import threading
import urllib.error
from pathlib import Path

import pytest

from core import paths
from core.agent_permissions import evaluate_tool_call
from core.harness.agent_tools import (
    FileObservationTracker,
    SessionTodoStore,
    edit_file,
    glob_files,
    grep_search,
    read_file,
    run_command,
    todo_write,
    web_fetch,
    write_file,
)
from core.harness.runtime_guards import (
    RepeatToolTracker,
    build_workspace_context_prompt,
    prune_tool_results_in_messages,
)
from core.research_harness import build_default_research_tools, run_research_harness_stream


def test_pure_core_modules_have_zero_backend_imports():
    for rel in ("core/harness/agent_tools.py", "core/harness/runtime_guards.py"):
        tree = ast.parse((Path(__file__).resolve().parents[2] / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not alias.name.startswith("app.backend") for alias in node.names), rel
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("app.backend") and mod != "app", rel


def test_read_write_edit_and_observation_guard(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    existing = ws / "notes.txt"
    existing.write_text("line1\nline2\nline3\n", encoding="utf-8")

    tracker = FileObservationTracker()
    # 未读取前禁止覆盖或编辑已有文件
    with pytest.raises(PermissionError, match="FS_NOT_OBSERVED"):
        write_file("notes.txt", "overwrite", workspace_dir=str(ws), tracker=tracker)
    with pytest.raises(PermissionError, match="FS_NOT_OBSERVED"):
        edit_file("notes.txt", "line2", "LINE2", workspace_dir=str(ws), tracker=tracker)

    # 读取后带行号返回，并允许编辑
    res = read_file("notes.txt", offset=2, limit=1, workspace_dir=str(ws), tracker=tracker)
    assert res["start_line"] == 2 and res["end_line"] == 2 and res["has_more"] is True
    assert "2: line2" in res["content"]

    edited = edit_file("notes.txt", "line2", "LINE2", workspace_dir=str(ws), tracker=tracker)
    assert edited["replacements"] == 1
    assert "-line2" in edited["diff"] and "+LINE2" in edited["diff"]

    # 外部修改后触发版本陈旧拦截
    existing.write_text("external_change\n", encoding="utf-8")
    with pytest.raises(PermissionError, match="FS_STALE_VERSION"):
        edit_file("notes.txt", "external_change", "other", workspace_dir=str(ws), tracker=tracker)

    # 新建文件可直接原子写入
    created = write_file("sub/new.py", "print('ok')\n", workspace_dir=str(ws), tracker=tracker)
    assert created["created"] is True
    assert (ws / "sub/new.py").read_text(encoding="utf-8") == "print('ok')\n"

    # 二进制与敏感路径拦截
    (ws / "bin.dat").write_bytes(b"\x00\x01\x02")
    with pytest.raises(ValueError, match="二进制"):
        read_file("bin.dat", workspace_dir=str(ws))
    with pytest.raises(PermissionError, match="敏感凭证"):
        read_file("~/.ssh/id_rsa", workspace_dir=str(ws), allow_outside_workspace=True)
    with pytest.raises(PermissionError, match="工作区边界"):
        read_file(str(tmp_path / "outside.txt"), workspace_dir=str(ws))

    # 落盘产物目录可读回
    spill = tmp_path / "artifacts"
    spill.mkdir()
    spilled_file = spill / "tool-output-123.txt"
    spilled_file.write_text("full output line", encoding="utf-8")
    spilled_res = read_file(str(spilled_file), workspace_dir=str(ws), spill_dir=spill)
    assert "1: full output line" in spilled_res["content"]


def test_glob_and_grep_search_including_python_fallback(tmp_path, monkeypatch):
    ws = tmp_path / "proj"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "config").write_text("needle_hidden\n", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "src" / "a.py").write_text("alpha = 1\nneedle_here = 2\n", encoding="utf-8")
    (ws / "src" / "b.md").write_text("needle_here in markdown\n", encoding="utf-8")

    found = glob_files("*.py", workspace_dir=str(ws))
    assert found["matches"] == ["src/a.py"]

    # 强制走纯 Python fallback 验证无 rg 环境
    monkeypatch.setattr("core.harness.agent_tools.shutil.which", lambda _name: None)
    hits = grep_search("needle_here", include="*.py", workspace_dir=str(ws))
    assert hits["match_count"] == 1
    assert "src/a.py:" in hits["formatted"]
    assert "Line 2: needle_here = 2" in hits["formatted"]
    assert "needle_hidden" not in hits["formatted"]


def test_run_command_and_permission_evaluation(tmp_path):
    ws = tmp_path / "cmd_ws"
    ws.mkdir()

    # 白名单安全命令在 smart/plan 模式自动放行
    assert evaluate_tool_call("run_command", {"command": "git status"}, mode="smart", read_only=False, workspace_dir=str(ws))["decision"] == "allow"
    assert evaluate_tool_call("run_command", {"command": "pytest -q"}, mode="plan", read_only=False, workspace_dir=str(ws))["decision"] == "allow"
    # 任意命令在 smart 需审批、在 auto 放行、硬红线永不放行
    assert evaluate_tool_call("run_command", {"command": "echo hi"}, mode="smart", read_only=False, workspace_dir=str(ws))["decision"] == "ask"
    assert evaluate_tool_call("run_command", {"command": "echo hi"}, mode="auto", read_only=False, workspace_dir=str(ws))["decision"] == "allow"
    assert evaluate_tool_call("run_command", {"command": "rm -rf /"}, mode="auto", read_only=False, workspace_dir=str(ws))["decision"] == "deny"

    res = run_command("printf 'hello'; exit 2", workspace_dir=str(ws), timeout_s=5)
    assert res["exit_code"] == 2
    assert "hello" in res["stdout"]
    assert "[exit code: 2]" in res["formatted"]

    # 超时必须终止进程并快速返回
    timed = run_command("sleep 10", workspace_dir=str(ws), timeout_s=1)
    assert timed["timed_out"] is True
    assert "[timed out after 1s]" in timed["formatted"]


def test_web_fetch_ssrf_and_html_extraction(monkeypatch):
    with pytest.raises(PermissionError, match="WEB_BLOCKED_URL"):
        web_fetch("http://127.0.0.1:8080/secret")

    monkeypatch.setattr(
        "core.harness.agent_tools.socket.getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))],
    )
    with pytest.raises(PermissionError, match="非公网 IP"):
        web_fetch("https://metadata.example/latest")

    # 模拟公网 IP 与 HTML -> Markdown 剥离脚本
    monkeypatch.setattr(
        "core.harness.agent_tools.socket.getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    class _FakeResp:
        status = 200
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def __init__(self) -> None:
            self._buf = io.BytesIO(
                b"<html><head><script>alert(1)</script><style>body{}</style></head>"
                b"<body><h1>Title</h1><p>Hello <a href='https://example.org'>World</a></p></body></html>"
            )

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeOpener:
        def open(self, req, timeout=20.0):
            if "redir" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found", {"Location": "http://127.0.0.1/admin"}, io.BytesIO(b"")
                )
            return _FakeResp()

    monkeypatch.setattr("core.harness.agent_tools.urllib.request.build_opener", lambda *a: _FakeOpener())

    with pytest.raises(PermissionError, match="WEB_BLOCKED_URL"):
        web_fetch("https://example.com/redir")

    fetched = web_fetch("https://example.com/doc")
    assert fetched["status_code"] == 200
    assert '<untrusted_evidence source="web_fetch"' in fetched["content"]
    assert "# Title" in fetched["content"]
    assert "[World](https://example.org)" in fetched["content"]
    assert "alert(1)" not in fetched["content"]


def test_todo_write_and_runtime_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_root", lambda: tmp_path / "data")
    events = []
    store = SessionTodoStore()
    out = todo_write(
        [
            {"content": "阅读核心代码", "status": "completed"},
            {"content": "编写单测", "status": "in_progress"},
        ],
        session_id="sess_123",
        store=store,
        emit_event=events.append,
    )
    assert out["counts"] == {"pending": 0, "in_progress": 1, "completed": 1}
    assert len(store.load("sess_123")) == 2
    assert events and events[0]["type"] == "agent_todos"

    tracker = RepeatToolTracker()
    assert tracker.observe("grep_search", {"pattern": "a", "path": "."}) is None
    assert tracker.observe("todo_write", {"todos": []}) is None  # 排除项不打断循环计数
    assert tracker.observe("grep_search", {"path": ".", "pattern": "a"}) is None
    r3 = tracker.observe("grep_search", {"pattern": "a", "path": "."})
    assert r3 is not None and "连续 3 次" in r3

    big = "X" * 12000
    msgs = [
        {"role": "tool", "tool_call_id": "c1", "content": big},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "tool_call_id": "c2", "content": big},
    ]
    pruned = prune_tool_results_in_messages(msgs, pressure_chars=15000, threshold_chars=8192, head_chars=500, tail_chars=200)
    assert pruned == 1
    assert len(msgs[0]["content"]) < len(big) and "上下文裁剪器折叠" in msgs[0]["content"]
    assert msgs[2]["content"] == big  # 最新一轮保持完整

    ws = tmp_path / "repo"
    (ws / ".git").mkdir(parents=True)
    (ws / "AGENTS.md").write_text("Follow repo rules.", encoding="utf-8")
    (ws / "CLAUDE.md").write_text("Follow repo rules.", encoding="utf-8")  # 与 AGENTS.md 相同应去重
    ctx_prompt = build_workspace_context_prompt(workspace_dir=str(ws), permission_mode="smart")
    assert "<workspace_context>" in ctx_prompt
    assert "Follow repo rules." in ctx_prompt
    assert ctx_prompt.count("Follow repo rules.") == 1


def test_default_research_tools_compat_and_agent_tools_stream(tmp_path):
    # 兼容既有契约：空上下文仍只暴露 6 项科研基础工具
    assert len(build_default_research_tools({}).dynamic_tool_specs()) == 6

    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "hello.txt").write_text("nexus harness ok\n", encoding="utf-8")

    reg = build_default_research_tools({
        "enable_agent_tools": True,
        "allow_write": True,
        "permission_mode": "auto",
        "workspace_dir": str(ws),
        "web_search_enabled": False,
    })
    names = {spec["name"] for spec in reg.dynamic_tool_specs()}
    assert {"read_file", "write_file", "edit_file", "glob_files", "grep_search", "run_command", "web_fetch", "todo_write"} <= names

    # 离线开关下 web_fetch 返回友好提示
    ok, msg, _ = reg.execute("web_fetch", {"url": "https://example.com"})
    assert not ok and "未开启联网检索" in msg

    # 多步原生工具循环集成：读取文件 + 注入工作区上下文 + repeat reminder
    seen_systems = []

    class _NativeClient:
        supports_tool_loop = True
        tool_protocol = "openai"

        def __init__(self) -> None:
            self.turn = 0

        def iter_turn_with_tools(self, system, messages, tools, **kwargs):
            seen_systems.append(system)
            self.turn += 1
            if self.turn == 1:
                yield {"text": "", "thinking": "", "done": True, "stop_reason": "tool_calls",
                       "tool_calls": [{"id": "c1", "name": "read_file", "arguments": {"path": "hello.txt"}}],
                       "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
            else:
                assert any("1: nexus harness ok" in str(m.get("content")) for m in messages if m.get("role") == "tool")
                yield {"text": "文件内容确认正常。", "thinking": "", "done": True, "stop_reason": "stop",
                       "usage": {"prompt_tokens": 20, "completion_tokens": 8}}

    events = list(run_research_harness_stream(
        _NativeClient(),
        "BASE",
        "请读取 hello.txt",
        context={"enable_agent_tools": True, "workspace_dir": str(ws), "permission_mode": "smart"},
    ))
    assert any("文件内容确认正常。" in e.get("text", "") for e in events)
    assert "<workspace_context>" in seen_systems[0]
