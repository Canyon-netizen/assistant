"""统一 Harness 的纯数据校验、安全差异与隔离 Hook。"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import math
import multiprocessing
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from core.domain_evolution import ALLOWED_ACTIONS, ALLOWED_WIDGET_TYPES, WorkspaceHarnessSpec, sanitize_harness_spec

HARNESS_SCHEMA_VERSION = 1
ISOLATION_RANK = {"none": 0, "cli_flags": 1, "in_process_tools": 2, "os_sandbox": 3}
ALLOWED_HOOK_ACTIONS = ("append_reminder", "redact_patterns", "tag_metadata", "checkpoint_reminder")
EXTENDED_WIDGET_TYPES = (*ALLOWED_WIDGET_TYPES, "cli_task_board", "asset_quick_dock", "custom_markdown")
ALLOWED_COMPOSER_TOOLBAR_IDS = (
    "btn-attach", "btn-mention", "btn-mode-designer", "btn-multi-option",
    "web-search-toggle", "ccf-only-toggle", "btn-ultra",
)


class HarnessError(ValueError):
    pass


class HarnessValidationError(HarnessError):
    pass


class HarnessSecurityError(HarnessError):
    pass


class PermissionApprovalRequired(HarnessError):
    def __init__(self, challenge: dict):
        self.challenge = copy.deepcopy(challenge)
        super().__init__("权限扩大需要一次性审批令牌")


@dataclass
class ExecutionHarnessConfig:
    identity_prompt: str = ""
    tool_instructions: str = ""
    write_tool_instructions: str = ""
    custom_rules: list[str] = field(default_factory=list)
    tool_policies: dict[str, dict] = field(default_factory=dict)
    safe_skills: list[str] = field(default_factory=list)
    network_skills: list[str] = field(default_factory=list)
    authorized_user_skills: list[str] = field(default_factory=list)
    enabled_executors: list[str] = field(default_factory=lambda: ["direct_llm", "codex_cli", "claude_code"])
    preferred_executor: str = "auto"
    fallback_chain: list[str] = field(default_factory=lambda: ["direct_llm"])
    allow_cli_delegation: bool = False
    allowed_delegate_executors: list[str] = field(default_factory=lambda: ["codex_cli", "claude_code"])
    require_isolation_level: Literal["none", "cli_flags", "in_process_tools", "os_sandbox"] = "cli_flags"
    max_steps: int = 6
    max_tool_calls_per_step: int = 5
    context_output_cap: int = 4000
    preserve_full_output_artifact: bool = True
    token_budget_limit: int = 0
    hooks: list[dict] = field(default_factory=list)


@dataclass
class WorkspaceUIConfig(WorkspaceHarnessSpec):
    overview_position: Literal["right", "left", "hidden"] = "right"
    overview_default_open: bool = True
    radius_scale: Literal["sharp", "default", "rounded"] = "default"
    font_scale: float = 1.0
    color_style: str = "default"
    toolbar_items: list[dict] = field(default_factory=list)


def _fail(message):
    raise HarnessValidationError(message)


def _unfreeze(value):
    if isinstance(value, dict):
        return {k: _unfreeze(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unfreeze(v) for v in value]
    return copy.deepcopy(value)


def _mapping(raw):
    if not isinstance(raw, dict) or any(not isinstance(k, str) for k in raw):
        _fail("必须是字符串键对象")
    return _unfreeze(raw)


def _integer(value, low, high):
    if type(value) is not int:
        _fail("必须是整数")
    return max(low, min(high, value))


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise HarnessValidationError("不是有效 JSON 数据") from exc


def sanitize_execution_config(raw: Any) -> ExecutionHarnessConfig:
    src = _mapping(asdict(raw) if isinstance(raw, ExecutionHarnessConfig) else raw)
    defaults = asdict(ExecutionHarnessConfig())
    if src.keys() - defaults.keys():
        _fail("未知 execution 字段")
    defaults.update(src)
    for key, value in defaults.items():
        base = getattr(ExecutionHarnessConfig(), key)
        if type(value) is not type(base):
            _fail(f"{key} 类型错误")
        if isinstance(base, list) and key != "hooks":
            if any(not isinstance(x, str) or not x.strip() for x in value):
                _fail(f"{key} 必须是字符串列表")
            defaults[key] = list(dict.fromkeys(value))
    for key, bounds in {"max_steps": (1, 20), "max_tool_calls_per_step": (1, 12),
                        "context_output_cap": (256, 32000), "token_budget_limit": (0, 2_000_000)}.items():
        defaults[key] = _integer(defaults[key], *bounds)
    if defaults["require_isolation_level"] not in ISOLATION_RANK:
        _fail("未知隔离级别")
    if defaults["preferred_executor"] != "auto" and defaults["preferred_executor"] not in defaults["enabled_executors"]:
        _fail("首选执行器未启用")
    if set(defaults["fallback_chain"]) - set(defaults["enabled_executors"]):
        _fail("回退执行器未启用")
    policies = {}
    for name, raw_policy in defaults["tool_policies"].items():
        if not isinstance(name, str) or not name:
            _fail("工具名无效")
        policy = {"enabled": False, "allow_write": False, "require_approval": True,
                  "max_output_chars": 4000, "timeout_s": 60}
        item = _mapping(raw_policy)
        if item.keys() - policy.keys():
            _fail("未知工具策略字段")
        policy.update(item)
        for key in ("enabled", "allow_write", "require_approval"):
            if type(policy[key]) is not bool:
                _fail("工具策略必须使用布尔值")
        policy["max_output_chars"] = _integer(policy["max_output_chars"], 256, 2_000_000)
        policy["timeout_s"] = _integer(policy["timeout_s"], 1, 3600)
        policies[name] = policy
    defaults["tool_policies"] = policies
    ids = set()
    for index, hook in enumerate(defaults["hooks"]):
        hook = _mapping(hook)
        if hook.keys() - {"id", "stage", "action", "enabled", "timeout_ms", "config"}:
            _fail("未知 Hook 字段")
        if not isinstance(hook.get("id"), str) or not hook["id"] or hook["id"] in ids:
            _fail("Hook id 无效或重复")
        ids.add(hook["id"])
        if hook.get("stage") not in ("pre_prompt", "post_tool", "pre_migration") or hook.get("action") not in ALLOWED_HOOK_ACTIONS:
            _fail("Hook 动作或阶段不在白名单")
        if type(hook.get("enabled")) is not bool:
            _fail("Hook enabled 必须是布尔值")
        hook["timeout_ms"] = _integer(hook.get("timeout_ms", 1000), 50, 5000)
        hook["config"] = _mapping(hook.get("config", {}))
        defaults["hooks"][index] = hook
    _json(defaults)
    return ExecutionHarnessConfig(**defaults)


def _safe_tree(value):
    if isinstance(value, str):
        decoded = value
        for _ in range(8):
            decoded = html.unescape(decoded)
        compact = re.sub(r"[\s\x00-\x20\x7f]", "", decoded)
        if re.search(r"<|>|(?:javascript|vbscript|data):", compact, re.I):
            _fail("工作台禁止 HTML 或可执行 URL")
    elif isinstance(value, dict):
        for k, v in value.items():
            _safe_tree(k)
            _safe_tree(v)
    elif isinstance(value, list):
        for item in value:
            _safe_tree(item)


def sanitize_workspace_config(raw: Any) -> dict:
    src = _mapping(raw.to_dict() if hasattr(raw, "to_dict") else raw)
    extra = {"overview_position": "right", "overview_default_open": True, "radius_scale": "default",
             "font_scale": 1.0, "color_style": "default", "toolbar_items": []}
    if src.keys() - (set(sanitize_harness_spec({}).to_dict()) | set(extra)):
        _fail("未知 workspace 字段或跨命名空间修改")
    _json(src)
    _safe_tree(src)
    for key in ("visual", "composer"):
        if key in src:
            _mapping(src[key])
    for key in ("widgets", "nav_overrides", "toolbar_items"):
        if key in src and (not isinstance(src[key], list) or any(not isinstance(x, dict) for x in src[key])):
            _fail(f"{key} 必须是对象列表")
    if "inject_redlines_into_chat" in src and type(src["inject_redlines_into_chat"]) is not bool:
        _fail("inject_redlines_into_chat 必须为布尔值")
    for section in ("visual", "composer"):
        template = sanitize_harness_spec({}).to_dict()[section]
        for key, value in src.get(section, {}).items():
            if key not in template or type(value) is not type(template[key]):
                _fail(f"{section}.{key} 类型错误或未知字段")
    for widget in src.get("widgets", []):
        if widget.keys() - {"id", "type", "title", "span", "config"}:
            _fail("未知组件字段")
        for key in ("id", "type", "title"):
            if key in widget and not isinstance(widget[key], str):
                _fail("组件文本字段类型错误")
        if "span" in widget:
            _integer(widget["span"], 1, 3)
        _mapping(widget.get("config", {}))
    raw_widgets = src.get("widgets", [])
    for widget in raw_widgets:
        if widget.get("type") not in EXTENDED_WIDGET_TYPES:
            _fail("未知组件")
    std_raw = [w for w in raw_widgets if w.get("type") in ALLOWED_WIDGET_TYPES]
    result = sanitize_harness_spec({**src, "widgets": std_raw}).to_dict()
    extra.update({k: src[k] for k in extra if k in src})
    for key, choices in {"overview_position": ("right", "left", "hidden"), "radius_scale": ("sharp", "default", "rounded")}.items():
        if extra[key] not in choices:
            _fail(f"{key} 无效")
    if type(extra["overview_default_open"]) is not bool or not isinstance(extra["color_style"], str):
        _fail("布局字段类型错误")
    if type(extra["font_scale"]) not in (int, float) or not math.isfinite(extra["font_scale"]):
        _fail("font_scale 无效")
    extra["font_scale"] = max(0.5, min(2.0, extra["font_scale"]))
    for item in extra["toolbar_items"]:
        has_action = item.get("action") in ALLOWED_ACTIONS
        has_toolbar_id = item.get("id") in ALLOWED_COMPOSER_TOOLBAR_IDS
        if not has_action and not has_toolbar_id:
            _fail("工具栏动作或控件 ID 不在白名单")
    std_queue = list(result["widgets"])
    std_by_id = {w["id"]: w for w in std_queue}
    ordered_widgets: list[dict] = []
    seen_ids: set[str] = set()
    std_cursor = 0
    for idx, widget in enumerate(raw_widgets, 1):
        wtype = widget["type"]
        if wtype in ALLOWED_WIDGET_TYPES:
            raw_id = str(widget.get("id") or "").strip()
            entry = std_by_id.get(raw_id) if raw_id in std_by_id else (
                std_queue[std_cursor] if std_cursor < len(std_queue) else None
            )
            std_cursor += 1
            if entry is None:
                continue
        else:
            _mapping(widget.get("config", {}))
            entry = copy.deepcopy(widget)
            raw_id = str(entry.get("id") or "").strip()
            entry["id"] = raw_id or f"{wtype}-{idx}"
            entry.setdefault("title", "")
            entry["span"] = _integer(entry.get("span", 1), 1, 3)
            entry.setdefault("config", {})
        if entry["id"] in seen_ids:
            continue
        seen_ids.add(entry["id"])
        ordered_widgets.append(entry)
        if len(ordered_widgets) >= 16:
            break
    result["widgets"] = ordered_widgets
    result.update(extra)
    return result


def compute_harness_hash(execution: dict, workspace: dict) -> str:
    return hashlib.sha256(_json({"execution": execution, "workspace": workspace}).encode()).hexdigest()


def compute_unified_diff(old_exec: dict, old_ws: dict, new_exec: dict, new_ws: dict) -> dict:
    return {ns: {k: {"before": old.get(k), "after": new.get(k)} for k in sorted(old.keys() | new.keys())
                 if old.get(k) != new.get(k)}
            for ns, old, new in (("execution", old_exec, new_exec), ("workspace", old_ws, new_ws))}


def detect_permission_escalations(old_exec: dict, new_exec: dict) -> list[dict]:
    old, new = asdict(sanitize_execution_config(old_exec)), asdict(sanitize_execution_config(new_exec))
    results = []

    def add(key, before, after):
        results.append(dict(field=key, severity="high", summary=f"扩大 {key}", before=before, after=after))

    for key in ("network_skills", "authorized_user_skills", "enabled_executors", "allowed_delegate_executors"):
        if set(new[key]) - set(old[key]):
            add(key, old[key], new[key])
    # safe_skills 从非空受限集合放宽为空（放行全部）或新增条目均属于权限扩大
    if old["safe_skills"] and (not new["safe_skills"] or (set(new["safe_skills"]) - set(old["safe_skills"]))):
        add("safe_skills", old["safe_skills"], new["safe_skills"])
    if new["allow_cli_delegation"] and not old["allow_cli_delegation"]:
        add("allow_cli_delegation", False, True)
    key = "require_isolation_level"
    if ISOLATION_RANK[new[key]] < ISOLATION_RANK[old[key]]:
        add(key, old[key], new[key])
    for key in ("max_steps", "max_tool_calls_per_step", "context_output_cap", "token_budget_limit"):
        if (new[key] > old[key] and not (key == "token_budget_limit" and old[key] == 0)) or (key == "token_budget_limit" and old[key] > 0 and new[key] == 0):
            add(key, old[key], new[key])
    for name, policy in new["tool_policies"].items():
        before = old["tool_policies"].get(name, {})
        if ((policy["enabled"] and not before.get("enabled", False))
                or (policy["allow_write"] and not before.get("allow_write", False))
                or (not policy["require_approval"] and before.get("require_approval", True))
                or policy["max_output_chars"] > before.get("max_output_chars", 4000)
                or policy["timeout_s"] > before.get("timeout_s", 60)):
            add(f"tool_policies.{name}", before, policy)
    # 删除既有限制性工具策略（如禁用、禁止写入、要求审批、低输出上限/低超时）等同于放宽权限，必须触发审批
    for name in sorted(set(old["tool_policies"]) - set(new["tool_policies"])):
        before = old["tool_policies"][name]
        if (before.get("enabled") is False
                or before.get("allow_write") is False
                or before.get("require_approval") is True
                or before.get("max_output_chars", 4000) < 4000
                or before.get("timeout_s", 60) < 60):
            add(f"tool_policies.{name}", before, None)
    previous = {h["id"]: h for h in old["hooks"]}
    for hook in new["hooks"]:
        if hook["id"] not in previous or (hook["enabled"] and hook != previous[hook["id"]]):
            add(f"hooks.{hook['id']}", previous.get(hook["id"]), hook)
    return results


def _hook_worker(conn, hook, payload):
    try:
        config, action = hook["config"], hook["action"]
        if action in ("append_reminder", "checkpoint_reminder"):
            payload.setdefault("reminders", []).append(str(config.get("text", "请检查执行边界")))
        elif action == "tag_metadata":
            payload.setdefault("metadata", {}).update(_mapping(config.get("tags", {})))
        else:
            patterns = config.get("patterns", [])
            if not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
                _fail("patterns 必须是字符串列表")
            def redact(value):
                if isinstance(value, str):
                    for pattern in patterns:
                        value = re.sub(pattern, "[REDACTED]", value)
                elif isinstance(value, dict):
                    value = {k: redact(v) for k, v in value.items()}
                elif isinstance(value, list):
                    value = [redact(v) for v in value]
                return value
            payload = redact(payload)
        conn.send((payload, None))
    except Exception as exc:
        conn.send((None, str(exc)))
    finally:
        conn.close()


def run_safe_hooks(hooks: list[dict], stage: str, payload: dict) -> tuple[dict, list[dict]]:
    updated, traces = _unfreeze(payload), []
    for raw in hooks:
        raw_plain = _unfreeze(raw) if isinstance(raw, dict) else raw
        trace = {"id": raw_plain.get("id") if isinstance(raw_plain, dict) else None, "status": "error"}
        process = None
        try:
            hook = sanitize_execution_config({"hooks": [raw_plain]}).hooks[0]
            if not hook["enabled"] or hook["stage"] != stage:
                continue
            ctx = multiprocessing.get_context("spawn")
            reader, writer = ctx.Pipe(duplex=False)
            process = ctx.Process(target=_hook_worker, args=(writer, hook, updated), daemon=True)
            process.start()
            writer.close()
            try:
                if reader.poll(hook["timeout_ms"] / 1000):
                    result, error = reader.recv()
                    if error:
                        trace["error"] = error
                    else:
                        updated, trace["status"] = result, "ok"
                else:
                    trace["status"] = "timeout"
            finally:
                reader.close()
        except Exception as exc:
            trace["error"] = str(exc)
        finally:
            if process is not None and process.pid:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=0.1)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=0.1)
        traces.append(trace)
    return updated, traces
