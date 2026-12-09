"""Codex App Server v2 事件到统一 execution_step / thinking 增量的映射器。"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}")
_SKIP_ITEMS = frozenset({
    "userMessage",
    "agentMessage",
    "dynamicToolCall",
    "functionCallOutput",
    "hookPrompt",
})
_DELTA_THROTTLE_S = 0.25


def _s(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sanitize(text: Any, limit: int) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    raw = _BEARER_RE.sub("Bearer [REDACTED]", raw)
    raw = _SK_RE.sub("sk-[REDACTED]", raw)
    if len(raw) <= limit:
        return raw
    return raw[: max(0, limit - 1)] + "…"


def _step(
    step_id: str,
    kind: str,
    label: str,
    *,
    status: str = "ok",
    detail: str = "",
    summary: str = "",
    duration_ms: Optional[int] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "id": step_id,
        "kind": kind,
        "label": label,
        "status": status,
        "detail": _sanitize(detail, 180),
        "summary": _sanitize(summary, 300),
    }
    if isinstance(duration_ms, (int, float)) and duration_ms >= 0:
        payload["duration_ms"] = int(duration_ms)
    return {"execution_step": payload}


def _extract_reasoning_text(item: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key in ("summary", "content"):
        val = item.get(key)
        if isinstance(val, list):
            joined = "\n".join(str(x).strip() for x in val if isinstance(x, str) and x.strip())
            if joined:
                parts.append(joined)
        elif isinstance(val, str) and val.strip():
            parts.append(val.strip())
    # 去重：summary 与 content 完全相同时只保留一份
    if len(parts) == 2 and parts[0] == parts[1]:
        return parts[0]
    return "\n\n".join(parts)


class CodexTurnTracer:
    """将 Codex App Server 单轮通知流转为前端可展示的结构化步骤。"""

    def __init__(self, *, thread_id: str = "", turn_id: str = "", model: str = "") -> None:
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.model = model
        self._reasoning_items_seen: set[str] = set()
        self._any_reasoning_delta = False
        self._cmd_output: Dict[str, str] = {}
        self._cmd_last_emit: Dict[str, float] = {}
        self._plan_text: Dict[str, str] = {}
        self._plan_last_emit: Dict[str, float] = {}

    def note_reasoning_delta(self, item_id: Any) -> None:
        self._any_reasoning_delta = True
        if isinstance(item_id, str) and item_id:
            self._reasoning_items_seen.add(item_id)

    def extract_turn_reasoning(self, items: Any) -> str:
        if self._any_reasoning_delta or not isinstance(items, list):
            return ""
        chunks: List[str] = []
        for item in items:
            if isinstance(item, dict) and item.get("type") == "reasoning":
                text = _extract_reasoning_text(item)
                if text:
                    chunks.append(text)
        return "\n\n".join(chunks)

    def handle(self, method: Any, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(method, str) or not isinstance(params, dict):
            return None

        if method == "mcpServer/startupStatus/updated":
            name = _s(params.get("name")) or "MCP"
            raw_status = _s(params.get("status")).lower()
            status = "error" if raw_status in ("failed", "error") else ("ok" if raw_status in ("ready", "connected", "ok") else "running")
            summary = _s(params.get("error")) or _s(params.get("status"))
            return _step(f"cli_mcp_start:{name}", "mcp", f"启动 MCP · {name}", status=status, summary=summary)

        if method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            tid = _s(turn.get("id")) or self.turn_id or "current"
            return _step(f"cli_turn:{tid}", "cli_stage", "Codex 开始处理", status="running", detail=self.model)

        if method == "model/safetyBuffering/updated":
            buffering = bool(params.get("showBufferingUi"))
            reasons = [str(r).strip() for r in (params.get("reasons") or []) if str(r).strip()]
            summary = "、".join(reasons[:3]) if reasons else ("安全缓冲排队中" if buffering else "缓冲检查完成")
            return _step(
                "cli_safety_buffering",
                "cli_stage",
                "模型安全缓冲中" if buffering else "模型安全缓冲",
                status="running" if buffering else "ok",
                detail=_s(params.get("model")) or self.model,
                summary=summary,
            )

        if method == "model/rerouted":
            to_model = _s(params.get("toModel"))
            from_model = _s(params.get("fromModel"))
            if to_model:
                self.model = to_model
            detail = f"{from_model} → {to_model}" if (from_model and to_model) else to_model
            return _step("cli_model_reroute", "cli_stage", "模型路由切换", status="ok", detail=detail)

        if method == "modelProvider/authRecoveryStarted":
            return _step("cli_auth_recovery", "cli_stage", "刷新模型鉴权", status="running")

        if method == "modelProvider/authRecoveryCompleted":
            ok = params.get("success") is not False
            return _step("cli_auth_recovery", "cli_stage", "刷新模型鉴权", status="ok" if ok else "error")

        if method in ("hook/started", "hook/completed"):
            run = params.get("run") if isinstance(params.get("run"), dict) else params
            hid = _s(run.get("id")) or _s(run.get("hookName")) or _s(run.get("name")) or "hook"
            name = _s(run.get("hookName")) or _s(run.get("name")) or "Hook"
            if method == "hook/started":
                return _step(f"cli_hook:{hid}", "cli_stage", f"执行 Hook · {name}", status="running")
            ok = run.get("status") not in ("failed", "error")
            return _step(
                f"cli_hook:{hid}",
                "cli_stage",
                f"执行 Hook · {name}",
                status="ok" if ok else "error",
                summary=_s(run.get("error")) or _s(run.get("status")),
            )

        if method == "turn/plan/updated":
            plan_items = params.get("plan") if isinstance(params.get("plan"), list) else []
            lines: List[str] = []
            for entry in plan_items[:6]:
                if isinstance(entry, dict):
                    step_txt = _s(entry.get("step")) or _s(entry.get("title"))
                    st = _s(entry.get("status")).lower()
                    mark = "✓" if st == "completed" else ("▸" if st == "in_progress" else "•")
                    if step_txt:
                        lines.append(f"{mark} {step_txt}")
                elif isinstance(entry, str) and entry.strip():
                    lines.append(f"• {entry.strip()}")
            return _step(
                "cli_plan",
                "plan",
                "更新执行计划",
                status="ok",
                summary="\n".join(lines) or _s(params.get("explanation")),
            )

        if method == "thread/compacted":
            return _step("cli_compact", "cli_stage", "压缩对话上下文", status="ok")

        if method == "item/reasoning/summaryPartAdded":
            if self._any_reasoning_delta:
                return {"thinking": "\n\n"}
            return None

        if method == "item/commandExecution/outputDelta":
            iid = _s(params.get("itemId"))
            delta = params.get("delta") if isinstance(params.get("delta"), str) else ""
            if not iid or not delta:
                return None
            buf = (self._cmd_output.get(iid, "") + delta)[-1200:]
            self._cmd_output[iid] = buf
            now = time.monotonic()
            if now - self._cmd_last_emit.get(iid, 0.0) < _DELTA_THROTTLE_S:
                return None
            self._cmd_last_emit[iid] = now
            return _step(f"cli_item:{iid}", "command", "执行命令", status="running", summary=buf[-260:])

        if method == "item/plan/delta":
            iid = _s(params.get("itemId"))
            delta = params.get("delta") if isinstance(params.get("delta"), str) else ""
            if not iid or not delta:
                return None
            buf = (self._plan_text.get(iid, "") + delta)[-1200:]
            self._plan_text[iid] = buf
            now = time.monotonic()
            if now - self._plan_last_emit.get(iid, 0.0) < _DELTA_THROTTLE_S:
                return None
            self._plan_last_emit[iid] = now
            return _step(f"cli_item:{iid}", "plan", "制定执行计划", status="running", summary=buf)

        if method == "item/mcpToolCall/progress":
            iid = _s(params.get("itemId"))
            msg = _s(params.get("message"))
            if not iid or not msg:
                return None
            return _step(f"cli_item:{iid}", "mcp", "MCP 工具调用", status="running", summary=msg)

        if method in ("item/started", "item/completed"):
            item = params.get("item")
            if not isinstance(item, dict):
                return None
            return self._handle_item(item, completed=(method == "item/completed"))

        return None

    def _handle_item(self, item: Dict[str, Any], *, completed: bool) -> Optional[Dict[str, Any]]:
        itype = _s(item.get("type"))
        if not itype or itype in _SKIP_ITEMS:
            return None
        iid = _s(item.get("id")) or itype

        if itype == "reasoning":
            if completed and iid not in self._reasoning_items_seen and not self._any_reasoning_delta:
                text = _extract_reasoning_text(item)
                if text:
                    self._reasoning_items_seen.add(iid)
                    return {"thinking": text}
            return None

        if itype == "plan":
            text = _s(item.get("text")) or self._plan_text.get(iid, "")
            return _step(
                f"cli_item:{iid}",
                "plan",
                "制定执行计划",
                status="ok" if completed else "running",
                summary=text,
            )

        if itype == "commandExecution":
            cmd = _s(item.get("command"))
            dur = item.get("durationMs") if completed else None
            raw_status = _s(item.get("status")).lower()
            exit_code = item.get("exitCode")
            failed = completed and (
                raw_status in ("failed", "error", "declined")
                or (isinstance(exit_code, int) and exit_code != 0)
            )
            status = "error" if failed else ("ok" if completed else "running")
            out_tail = _s(item.get("aggregatedOutput")) or self._cmd_output.get(iid, "")
            if len(out_tail) > 240:
                out_tail = "…" + out_tail[-240:]
            prefix = f"退出码 {exit_code}\n" if completed and isinstance(exit_code, int) and exit_code != 0 else ""
            return _step(
                f"cli_item:{iid}",
                "command",
                "执行命令",
                status=status,
                detail=cmd,
                summary=(prefix + out_tail).strip(),
                duration_ms=dur,
            )

        if itype == "fileChange":
            changes = item.get("changes") if isinstance(item.get("changes"), list) else []
            paths = [_s(c.get("path")) for c in changes if isinstance(c, dict) and _s(c.get("path"))]
            detail = "、".join(paths[:4]) + (f" 等 {len(paths)} 个文件" if len(paths) > 4 else "")
            raw_status = _s(item.get("status")).lower()
            status = "error" if (completed and raw_status in ("failed", "error", "declined")) else ("ok" if completed else "running")
            return _step(
                f"cli_item:{iid}",
                "file_change",
                "修改文件",
                status=status,
                detail=detail,
                summary=f"变更 {len(paths)} 个文件" if paths else "",
            )

        if itype == "mcpToolCall":
            server = _s(item.get("server"))
            tool = _s(item.get("tool")) or "tool"
            label = f"MCP · {server}/{tool}" if server else f"MCP · {tool}"
            args = item.get("arguments")
            detail = ""
            if isinstance(args, dict) and args:
                detail = ", ".join(f"{k}={v}" for k, v in list(args.items())[:3])
            elif isinstance(args, str):
                detail = args
            raw_status = _s(item.get("status")).lower()
            err = item.get("error")
            failed = completed and (raw_status in ("failed", "error") or bool(err))
            status = "error" if failed else ("ok" if completed else "running")
            summary = ""
            if isinstance(err, dict):
                summary = _s(err.get("message")) or str(err)
            elif err:
                summary = str(err)
            elif completed and item.get("result") is not None:
                res = item.get("result")
                summary = _s(res) if isinstance(res, str) else "已完成调用"
            return _step(
                f"cli_item:{iid}",
                "mcp",
                label,
                status=status,
                detail=detail,
                summary=summary,
                duration_ms=item.get("durationMs") if completed else None,
            )

        if itype == "webSearch":
            query = _s(item.get("query"))
            results = item.get("results")
            summary = f"命中 {len(results)} 条结果" if isinstance(results, list) and results else ""
            return _step(
                f"cli_item:{iid}",
                "web_search",
                "CLI 联网搜索",
                status="ok" if completed else "running",
                detail=query,
                summary=summary,
            )

        if itype in ("collabAgentToolCall", "subAgentActivity"):
            tool = _s(item.get("tool")) or _s(item.get("kind")) or "子代理"
            model = _s(item.get("model"))
            raw_status = _s(item.get("status")).lower()
            status = "error" if (completed and raw_status in ("failed", "error")) else ("ok" if completed else "running")
            return _step(
                f"cli_item:{iid}",
                "subagent",
                f"子代理协作 · {tool}",
                status=status,
                detail=model or _s(item.get("prompt")),
            )

        if itype == "imageView":
            return _step(f"cli_item:{iid}", "tool", "查看图片", status="ok" if completed else "running", detail=_s(item.get("path")))

        if itype == "imageGeneration":
            fail = _s(item.get("failure"))
            status = "error" if fail else ("ok" if completed else "running")
            return _step(f"cli_item:{iid}", "tool", "生成图像", status=status, summary=fail or _s(item.get("savedPath")))

        if itype == "contextCompaction":
            return _step(f"cli_item:{iid}", "cli_stage", "压缩上下文", status="ok" if completed else "running")

        if itype in ("enteredReviewMode", "exitedReviewMode"):
            lbl = "进入代码审查" if itype == "enteredReviewMode" else "退出代码审查"
            return _step(f"cli_item:{iid}", "cli_stage", lbl, status="ok" if completed else "running", detail=_s(item.get("review")))

        return None


def minimax_item_step(item: Dict[str, Any], event_type: str) -> Dict[str, Any]:
    iid = _s(item.get("id")) or _s(item.get("type")) or "step"
    itype = _s(item.get("type"))
    name = _s(item.get("name") or item.get("tool") or item.get("command") or itype) or "CLI 步骤"
    kind = ("command" if itype in ("command_execution", "bash")
            else "mcp" if itype == "mcp_tool_call"
            else "web_search" if itype == "web_search"
            else "file_change" if itype == "file_change"
            else "plan" if itype == "plan"
            else "tool")
    raw_st = _s(item.get("status")).lower()
    st = "error" if (event_type == "item.completed" and raw_st in ("failed", "error")) else ("ok" if event_type == "item.completed" else "running")
    return {"text": "", "thinking": "", "done": False, **_step(
        f"cli_mm:{iid}", kind, f"CLI · {name[:40]}", status=st,
        detail=str(item.get("arguments") or item.get("query") or ""),
        summary=str(item.get("summary") or item.get("output") or item.get("content") or ""),
    )}


def antigravity_tool_step(step: Dict[str, Any], delta: Any = "") -> Dict[str, Any]:
    tool_name = str(step.get("tool_name") or "tool")
    step_id = str(step.get("step_id") or step.get("call_id") or tool_name)
    raw_st = _s(step.get("status")).lower()
    st = "error" if raw_st in ("failed", "error") else ("ok" if raw_st in ("completed", "ok", "success", "done") else "running")
    return {"text": "", "thinking": "", "done": False, **_step(
        f"cli_agy:{step_id}", "tool", f"CLI 工具 · {tool_name[:40]}", status=st,
        detail=str(step.get("arguments_preview") or step.get("input") or ""),
        summary=str(step.get("summary") or step.get("output") or delta or ""),
    )}


def pi_tool_step(event: Dict[str, Any], kind: str) -> Dict[str, Any]:
    tool_name = str(event.get("toolName") or event.get("name") or "tool").strip()
    call_id = str(event.get("toolCallId") or event.get("callId") or tool_name)
    st = "running" if kind != "tool_execution_end" else ("error" if event.get("isError") else "ok")
    return {"text": "", "thinking": "", "done": False, **_step(
        f"cli_pi:{call_id}", "tool", f"CLI 工具 · {tool_name[:40]}", status=st,
        detail=str(event.get("args") or ""),
        summary=str(event.get("partialResult") or event.get("result") or ""),
    )}

