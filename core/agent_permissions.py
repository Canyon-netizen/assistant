"""Antigravity 风格统一 3 档权限模型、工作区边界守卫、CLI 原生透传与会话内联审批。

3 档执行模式（默认 ``smart``）：
- ``plan``（🔍 规划只读）：仅允许读文件、检索论文 MCP、联网搜索与思维脑图，禁止写文件与有副作用命令；
- ``smart``（🛡️ 智能审批）：读操作与白名单安全命令自动放行；写操作、白名单外命令、工作区外路径、
  外部副作用（删项目/提 Issue/定时任务/委派写代码）触发对话内联审批卡（允许一次 / 本会话允许 / 永久允许 / 拒绝）；
- ``auto``（⚡ 自主推进）：在当前项目 ``workspace_dir``（或隔离 worktree）内自动读写与验证，
  但硬红线（``HARD_DENY_PATTERNS``）永不放行。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from core import paths

PERMISSION_MODES: Tuple[str, ...] = ("plan", "ask", "smart", "auto")
APPROVAL_DECISIONS: Tuple[str, ...] = ("allow_once", "allow_session", "allow_always", "deny")

MODE_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "plan",
        "label": "只读不改",
        "short_label": "只读不改",
        "icon": "📖",
        "description": "只能看资料、查论文、聊思路，绝不改文件也不跑命令。",
        "allow_write": False,
    },
    {
        "id": "ask",
        "label": "每次都问我",
        "short_label": "每次都问我",
        "icon": "✋",
        "description": "任何改文件或跑终端命令前，都先弹窗等你点头。",
        "allow_write": True,
    },
    {
        "id": "smart",
        "label": "自动处理安全的",
        "short_label": "自动处理安全的",
        "icon": "🛡️",
        "description": "只读和常规安全检查自动完成；改文件、高风险或项目外操作先问你（推荐）。",
        "allow_write": True,
    },
    {
        "id": "auto",
        "label": "工作区内全自动",
        "short_label": "工作区内全自动",
        "icon": "⚡",
        "description": "当前项目文件夹内自动改代码和跑测试；危险命令（删库/强推 main）仍会拦住。",
        "allow_write": True,
    },
)

DEFAULT_ALLOW_COMMANDS: Tuple[str, ...] = (
    "git status",
    "git diff",
    "git log",
    "git branch",
    "pytest",
    "python -m pytest",
    ".venv/bin/pytest",
    "ruff check",
    ".venv/bin/ruff check",
    "node --test",
    "make test-frontend",
    "ls",
    "rg",
)

DEFAULT_DENY_COMMANDS: Tuple[str, ...] = (
    "git push",
    "rm -rf",
    "sudo",
    "ssh ",
    "scp ",
)

# 硬红线：任何模式下（包含 auto）均绝对拦截，不允许通过 Allow List 覆盖。
HARD_DENY_PATTERNS: Tuple[Tuple[str, str, re.Pattern[str]], ...] = (
    (
        "destructive_rm",
        "禁止执行破坏性递归删除命令（rm -rf /、~、* 等）",
        re.compile(r"\brm\s+-(?:[a-zA-Z]*r[a-zA-Z]*f|[a-zA-Z]*f[a-zA-Z]*r)[a-zA-Z]*\s+(?:/(?:\s|$|\*)|~|\*|\.\.)", re.I),
    ),
    (
        "disk_format",
        "禁止执行磁盘格式化或底层块设备覆写命令",
        re.compile(r"\b(?:mkfs(?:\.[a-z0-9]+)?|dd\s+if=|diskutil\s+erase)", re.I),
    ),
    (
        "privilege_escalation",
        "禁止在 Agent 会话中提权执行（sudo / su）",
        re.compile(r"(?:^|[;&|]\s*)(?:sudo|su)\s+", re.I),
    ),
    (
        "force_or_main_push",
        "禁止强制推送或直接推送到受保护主分支（main / master）",
        re.compile(
            r"\bgit\s+push\b(?:[^\n;&|]*(?:--force(?:-with-lease)?|\s-f\b)|\s+\S+\s+(?:HEAD:)?(?:main|master)\b)",
            re.I,
        ),
    ),
    (
        "remote_pipe_exec",
        "禁止直接下载远程脚本并管道执行（curl/wget | sh）",
        re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba|z)?sh\b", re.I),
    ),
    (
        "secret_exfiltration",
        "禁止读取或外泄本机私密凭证文件（~/.ssh 私钥、.dvm_env、Keychain）",
        re.compile(r"(?:~/.ssh/id_|/\.ssh/id_|\.dvm_env|security\s+find-(?:generic|internet)-password)", re.I),
    ),
)

# 外部高风险写工具：即使在 smart 模式下也必须二次审批
_ALWAYS_CONFIRM_WRITE_TOOLS = frozenset({
    "report_github_issue",
    "manage_scheduled_tasks",
})

_POLICY_LOCK = threading.Lock()
_AUDIT_LOCK = threading.Lock()
_SCHEMA_VERSION = 1
_MAX_COMMAND_ENTRIES = 80
_MAX_COMMAND_LEN = 160


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def policy_path() -> Path:
    return paths.data_root() / "agent_permissions.json"


def audit_log_path() -> Path:
    return paths.data_root() / "permission_audit.jsonl"


def normalize_permission_mode(mode: Any, *, fallback: str = "smart") -> str:
    cleaned = str(mode or "").strip().lower()
    if cleaned == "readonly":
        return "plan"
    if cleaned in PERMISSION_MODES:
        return cleaned
    return fallback if fallback in PERMISSION_MODES else "smart"


def default_policy() -> Dict[str, Any]:
    return {
        "version": _SCHEMA_VERSION,
        "default_mode": "smart",
        "enforce_workspace_boundary": True,
        "background_readonly": True,
        "allow_commands": list(DEFAULT_ALLOW_COMMANDS),
        "deny_commands": list(DEFAULT_DENY_COMMANDS),
        "always_allowed_tools": [],
        "updated_at": "",
    }


def _clean_string_list(items: Any, *, max_items: int = _MAX_COMMAND_ENTRIES, max_len: int = _MAX_COMMAND_LEN) -> List[str]:
    if not isinstance(items, (list, tuple)):
        return []
    seen = set()
    out: List[str] = []
    for raw in items:
        text = str(raw or "").strip()
        if not text or len(text) > max_len:
            continue
        if text not in seen:
            seen.add(text)
            out.append(text)
        if len(out) >= max_items:
            break
    return out


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".agent_permissions_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_policy(*, path: Optional[Path] = None) -> Dict[str, Any]:
    target = path or policy_path()
    base = default_policy()
    with _POLICY_LOCK:
        if not target.is_file():
            return base
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return base
    if not isinstance(raw, dict):
        return base
    base["default_mode"] = normalize_permission_mode(raw.get("default_mode"), fallback="smart")
    if isinstance(raw.get("enforce_workspace_boundary"), bool):
        base["enforce_workspace_boundary"] = raw["enforce_workspace_boundary"]
    if isinstance(raw.get("background_readonly"), bool):
        base["background_readonly"] = raw["background_readonly"]
    if isinstance(raw.get("allow_commands"), list):
        base["allow_commands"] = _clean_string_list(raw["allow_commands"])
    if isinstance(raw.get("deny_commands"), list):
        base["deny_commands"] = _clean_string_list(raw["deny_commands"])
    if isinstance(raw.get("always_allowed_tools"), list):
        base["always_allowed_tools"] = _clean_string_list(raw["always_allowed_tools"], max_items=64, max_len=80)
    base["updated_at"] = str(raw.get("updated_at") or "")
    return base


def update_policy(patch: Mapping[str, Any], *, path: Optional[Path] = None) -> Dict[str, Any]:
    if not isinstance(patch, Mapping) or not patch:
        raise ValueError("策略更新内容不能为空")
    allowed_fields = {
        "default_mode",
        "enforce_workspace_boundary",
        "background_readonly",
        "allow_commands",
        "deny_commands",
        "always_allowed_tools",
    }
    unknown = set(patch.keys()) - allowed_fields
    if unknown:
        raise ValueError(f"包含不支持的权限策略字段：{', '.join(sorted(unknown))}")

    target = path or policy_path()
    with _POLICY_LOCK:
        current = default_policy()
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current.update(loaded)
            except (OSError, ValueError):
                pass
        if "default_mode" in patch:
            raw_mode = str(patch["default_mode"] or "").strip().lower()
            if raw_mode == "readonly":
                raw_mode = "plan"
            if raw_mode not in PERMISSION_MODES:
                raise ValueError(f"无效的权限档位：{patch['default_mode']}（仅支持 plan / ask / smart / auto）")
            current["default_mode"] = raw_mode
        if "enforce_workspace_boundary" in patch:
            if type(patch["enforce_workspace_boundary"]) is not bool:
                raise ValueError("enforce_workspace_boundary 必须为布尔值")
            current["enforce_workspace_boundary"] = patch["enforce_workspace_boundary"]
        if "background_readonly" in patch:
            if type(patch["background_readonly"]) is not bool:
                raise ValueError("background_readonly 必须为布尔值")
            current["background_readonly"] = patch["background_readonly"]
        if "allow_commands" in patch:
            if not isinstance(patch["allow_commands"], list):
                raise ValueError("allow_commands 必须为字符串列表")
            current["allow_commands"] = _clean_string_list(patch["allow_commands"])
        if "deny_commands" in patch:
            if not isinstance(patch["deny_commands"], list):
                raise ValueError("deny_commands 必须为字符串列表")
            current["deny_commands"] = _clean_string_list(patch["deny_commands"])
        if "always_allowed_tools" in patch:
            if not isinstance(patch["always_allowed_tools"], list):
                raise ValueError("always_allowed_tools 必须为字符串列表")
            current["always_allowed_tools"] = _clean_string_list(patch["always_allowed_tools"], max_items=64, max_len=80)
        current["version"] = _SCHEMA_VERSION
        current["updated_at"] = _now_iso()
        _atomic_write_json(target, current)
    return load_policy(path=target)


def reset_policy(*, path: Optional[Path] = None) -> Dict[str, Any]:
    target = path or policy_path()
    fresh = default_policy()
    fresh["updated_at"] = _now_iso()
    with _POLICY_LOCK:
        _atomic_write_json(target, fresh)
    return load_policy(path=target)


def add_always_allowed_tool(tool_name: str, *, path: Optional[Path] = None) -> Dict[str, Any]:
    name = str(tool_name or "").strip()
    target = path or policy_path()
    if not name or name in _ALWAYS_CONFIRM_WRITE_TOOLS:
        return load_policy(path=target)
    with _POLICY_LOCK:
        current = default_policy()
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current.update(loaded)
            except (OSError, ValueError):
                pass
        tools = _clean_string_list(current.get("always_allowed_tools") or [], max_items=64, max_len=80)
        if name not in tools:
            tools.append(name)
            current["always_allowed_tools"] = _clean_string_list(tools, max_items=64, max_len=80)
            current["version"] = _SCHEMA_VERSION
            current["updated_at"] = _now_iso()
            _atomic_write_json(target, current)
    return load_policy(path=target)


def _expand_str_path(raw: str, *, base: Optional[str] = None) -> str:
    """纯字符串路径展开与规范化（不直接对未校验路径做文件系统解析）。"""
    cleaned = str(raw or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("路径无效")
    if cleaned == "~":
        return os.path.normpath(str(Path.home().resolve()))
    if cleaned.startswith("~/") or cleaned.startswith("~\\"):
        return os.path.normpath(os.path.join(str(Path.home().resolve()), cleaned[2:]))
    if os.path.isabs(cleaned):
        return os.path.normpath(cleaned)
    anchor = base if base is not None else str(Path.cwd().resolve())
    return os.path.normpath(os.path.join(anchor, cleaned))


def _allowed_workspace_roots() -> Tuple[str, ...]:
    """返回允许作为项目工作区根前缀的受信任根目录列表。"""
    roots: List[str] = []
    for getter in (Path.home, Path.cwd, lambda: Path(tempfile.gettempdir()), paths.data_root):
        try:
            base = getter()
            roots.append(os.path.normpath(str(base)))
            roots.append(os.path.normpath(str(base.resolve())))
        except (OSError, RuntimeError):
            continue
    if os.name == "nt":
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            roots.append(f"{ch}:\\")
    else:
        roots.extend((
            "/Users",
            "/home",
            "/tmp",
            "/private/tmp",
            "/var/folders",
            "/private/var/folders",
            "/var/tmp",
            "/private/var/tmp",
            "/Volumes",
            "/mnt",
            "/media",
            "/workspace",
            "/data",
            "/opt",
        ))
    seen: set[str] = set()
    ordered: List[str] = []
    for item in roots:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return tuple(ordered)


def _resolve_under_root(candidate_raw: str, root: str) -> Optional[str]:
    """先做规范化根前缀校验，再通过 realpath 解析验证无符号链接逃逸。"""
    root_norm = os.path.normpath(root)
    prefix = root_norm if root_norm.endswith(os.sep) else root_norm + os.sep
    candidate = os.path.normpath(candidate_raw)
    if candidate != root_norm and not candidate.startswith(prefix):
        return None
    resolved_str = os.path.realpath(candidate)
    real_root = os.path.realpath(root_norm)
    real_prefix = real_root if real_root.endswith(os.sep) else real_root + os.sep
    if resolved_str != real_root and not resolved_str.startswith(real_prefix):
        return None
    return resolved_str


def is_path_within_workspace(target_path: str, workspace_dir: str) -> bool:
    """严格判定目标路径是否在项目工作区内（先做根前缀边界守卫，再解析符号链接防逃逸）。"""
    raw_target = str(target_path or "").strip()
    raw_root = str(workspace_dir or "").strip()
    if not raw_target or not raw_root or "\x00" in raw_target or "\x00" in raw_root:
        return False
    if ".." in raw_root.replace("\\", "/").split("/") or ".." in raw_target.replace("\\", "/").split("/"):
        return False
    try:
        expanded_root = _expand_str_path(raw_root)
        if expanded_root in ("/", "\\") or (len(expanded_root) <= 3 and expanded_root.endswith(":\\")):
            return False
        real_root: Optional[str] = None
        for allowed_root in _allowed_workspace_roots():
            real_root = _resolve_under_root(expanded_root, allowed_root)
            if real_root is not None:
                break
        if real_root is None:
            return False
        expanded_target = _expand_str_path(raw_target, base=real_root)
        for root_candidate in (expanded_root, real_root):
            if _resolve_under_root(expanded_target, root_candidate) is not None:
                return True
        return False
    except (OSError, RuntimeError, ValueError):
        return False


def _match_command_prefix(command: str, pattern: str) -> bool:
    cmd = " ".join(command.strip().split())
    pat = " ".join(pattern.strip().split())
    if not cmd or not pat:
        return False
    cmd_l = cmd.lower()
    pat_l = pat.lower()
    return cmd_l == pat_l or cmd_l.startswith(pat_l + " ") or (pat.endswith(" ") and cmd_l.startswith(pat_l))


def evaluate_command(
    command: str,
    *,
    mode: str = "smart",
    workspace_dir: str = "",
    policy: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """评估终端命令在给定权限档位与黑白名单下的执行决策。"""
    resolved_mode = normalize_permission_mode(mode)
    pol = dict(policy) if policy is not None else load_policy()
    cmd = str(command or "").strip()
    if not cmd:
        return {"decision": "deny", "reason": "空命令无法执行", "matched_rule": "empty", "hard_redline": False}

    # 1. 硬红线绝对拦截（任何模式不可绕过）
    for rule_id, reason, regex in HARD_DENY_PATTERNS:
        if regex.search(cmd):
            return {
                "decision": "deny",
                "reason": reason,
                "matched_rule": f"hard:{rule_id}",
                "hard_redline": True,
            }

    # 2. 用户自定义 Deny List
    for deny_pat in pol.get("deny_commands") or ():
        if deny_pat and deny_pat.lower() in cmd.lower():
            return {
                "decision": "deny",
                "reason": f"命中用户禁止命令规则：{deny_pat}",
                "matched_rule": f"deny:{deny_pat}",
                "hard_redline": False,
            }

    # 3. plan 模式仅放行白名单只读命令，其余禁止
    allow_list = pol.get("allow_commands") or ()
    in_allow = any(_match_command_prefix(cmd, pat) for pat in allow_list)
    has_shell_chain = any(tok in cmd for tok in (";", "&&", "||", "|", "`", "$(", ">", ">>"))

    if resolved_mode == "plan":
        if in_allow and not has_shell_chain:
            return {"decision": "allow", "reason": "只读不改档位：仅放行安全只读命令", "matched_rule": "allow_list", "hard_redline": False}
        return {"decision": "deny", "reason": "当前是「📖 只读不改」档位，已禁止执行该命令", "matched_rule": "mode:plan", "hard_redline": False}

    if resolved_mode == "ask":
        return {"decision": "ask", "reason": "当前是「✋ 每次都问我」档位，执行任何命令前都需要你点头", "matched_rule": "mode:ask", "hard_redline": False}

    if resolved_mode == "auto":
        if workspace_dir:
            return {"decision": "allow", "reason": "工作区内全自动档位：项目目录内自动执行", "matched_rule": "mode:auto", "hard_redline": False}
        return {"decision": "ask", "reason": "未绑定项目文件夹，执行前需你确认", "matched_rule": "workspace_unbound", "hard_redline": False}

    # smart 模式
    if in_allow and not has_shell_chain:
        return {"decision": "allow", "reason": "自动处理安全的档位：命中安全命令列表直接执行", "matched_rule": "allow_list", "hard_redline": False}
    return {"decision": "ask", "reason": "该命令不在安全列表内，执行前先问你", "matched_rule": "mode:smart", "hard_redline": False}


def evaluate_tool_call(
    tool_name: str,
    arguments: Optional[Mapping[str, Any]] = None,
    *,
    mode: str = "smart",
    read_only: bool = True,
    workspace_dir: str = "",
    policy: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """评估科研 Harness / Agent 工具调用是否放行、需审批或直接拦截。"""
    resolved_mode = normalize_permission_mode(mode)
    pol = dict(policy) if policy is not None else load_policy()
    args = dict(arguments) if isinstance(arguments, Mapping) else {}
    name = str(tool_name or "").strip()

    requests_write = (not read_only) or (
        name == "delegate_coding_agent" and args.get("allow_write") is True
    )

    # 命令类参数检查硬红线
    cmd_eval: Optional[Dict[str, Any]] = None
    for cmd_key in ("command", "cmd", "shell", "script"):
        if isinstance(args.get(cmd_key), str) and args[cmd_key].strip():
            cmd_eval = evaluate_command(args[cmd_key], mode=resolved_mode, workspace_dir=workspace_dir, policy=pol)
            if cmd_eval["decision"] == "deny":
                return {**cmd_eval, "risk_level": "high"}
            break

    # 工作区路径越界检查
    enforce_boundary = bool(pol.get("enforce_workspace_boundary", True))
    path_arg = str(args.get("workdir") or args.get("path") or args.get("file_path") or "").strip()
    out_of_bounds = bool(
        enforce_boundary and workspace_dir and path_arg and not is_path_within_workspace(path_arg, workspace_dir)
    )
    if out_of_bounds:
        if resolved_mode == "plan":
            return {
                "decision": "deny",
                "reason": "目标路径超出当前项目工作区边界（规划只读模式已拦截）",
                "risk_level": "high",
            }
        return {
            "decision": "ask",
            "reason": "目标路径超出当前项目工作区边界，需要人工审批",
            "risk_level": "high",
        }

    # 终端命令工具直接沿用 evaluate_command 决策（白名单安全命令在 smart/plan 模式自动放行）
    if name == "run_command" and cmd_eval is not None:
        return {
            **cmd_eval,
            "risk_level": "low" if cmd_eval["decision"] == "allow" else "high",
        }

    # 只读工具默认自动放行
    if not requests_write:
        return {"decision": "allow", "reason": "只读操作自动放行", "risk_level": "low"}

    # 写操作分 4 档处理
    if resolved_mode == "plan":
        return {
            "decision": "deny",
            "reason": f"当前是「📖 只读不改」档位，已拦住写入操作 {name}；请切到其他档位后再试",
            "risk_level": "medium",
        }

    if resolved_mode == "ask":
        return {
            "decision": "ask",
            "reason": f"当前是「✋ 每次都问我」档位，执行 {name} 前需要先由你确认",
            "risk_level": "high" if name in _ALWAYS_CONFIRM_WRITE_TOOLS else "medium",
        }

    if name in _ALWAYS_CONFIRM_WRITE_TOOLS:
        return {
            "decision": "ask",
            "reason": f"操作 {name} 会影响外部系统或长期任务，需要先问你",
            "risk_level": "high",
        }

    if name == "manage_research_project" and args.get("action") == "request_delete_archived":
        return {
            "decision": "ask",
            "reason": "涉及删除项目，需要你先确认",
            "risk_level": "high",
        }

    if resolved_mode == "auto":
        return {"decision": "allow", "reason": "工作区内全自动档位：项目目录内自动放行", "risk_level": "medium"}

    # smart 模式：如在用户永久允许列表内直接放行，否则弹内联审批卡
    if name in set(pol.get("always_allowed_tools") or ()):
        return {"decision": "allow", "reason": f"操作 {name} 已设为始终允许", "risk_level": "low"}

    return {
        "decision": "ask",
        "reason": f"当前是「🛡️ 自动处理安全的」档位，写入操作 {name} 需要你点头",
        "risk_level": "medium",
    }


def cli_permission_flags(
    provider: str,
    mode: str = "smart",
    *,
    workspace_dir: str = "",
    worktree_dir: str = "",
    allow_commands: Sequence[str] = (),
) -> Dict[str, Any]:
    """将统一 3 档权限映射到底层本地 CLI（mcode / codex / claude / agy）原生参数。"""
    key = str(provider or "").strip().lower()
    resolved_mode = normalize_permission_mode(mode)
    effective_cwd = str(worktree_dir or workspace_dir or "").strip()
    allow_write = resolved_mode in ("ask", "smart", "auto")

    if key == "minimax_code":
        perm = {"plan": "off", "ask": "smart", "smart": "smart", "auto": "full"}[resolved_mode]
        flags = ["--permission", perm]
        if effective_cwd:
            flags = ["--cwd", effective_cwd, *flags]
        return {
            "provider": key,
            "mode": resolved_mode,
            "allow_write": allow_write,
            "sandbox": "worktree" if (resolved_mode == "auto" and worktree_dir) else "workspace",
            "flags": flags,
            "summary": (
                "mcode --permission off（只读）" if resolved_mode == "plan"
                else "mcode acp（每次确认）" if resolved_mode == "ask"
                else f"mcode exec --permission {perm}"
            ),
        }

    if key == "codex_cli":
        sandbox = "read-only" if resolved_mode == "plan" else "workspace-write"
        approval = "on-request" if resolved_mode in ("ask", "smart") else "never"
        flags = ["-s", sandbox]
        if effective_cwd:
            flags = ["-C", effective_cwd, *flags]
        return {
            "provider": key,
            "mode": resolved_mode,
            "allow_write": allow_write,
            "sandbox": sandbox,
            "approval_policy": approval,
            "flags": flags,
            "summary": (
                "codex -s read-only" if resolved_mode == "plan"
                else "codex -s workspace-write（每次确认）" if resolved_mode == "ask"
                else f"codex -s {sandbox} (approval={approval})"
            ),
        }

    if key == "claude_code":
        if resolved_mode == "plan":
            flags = ["--permission-mode", "plan", "--tools", "Read,Grep,Glob"]
            summary = "claude --permission-mode plan"
        elif resolved_mode == "ask":
            flags = ["--permission-mode", "default"]
            summary = "claude --permission-mode default（每次确认）"
        elif resolved_mode == "smart":
            flags = ["--permission-mode", "default"]
            if allow_commands:
                allowed = ",".join(f"Bash({c}:*)" for c in list(allow_commands)[:12])
                flags += ["--allowedTools", f"Read,Grep,Glob,{allowed}"]
            summary = "claude --permission-mode default (+ 安全命令)"
        else:
            flags = ["--permission-mode", "acceptEdits"]
            summary = "claude --permission-mode acceptEdits"
        return {
            "provider": key,
            "mode": resolved_mode,
            "allow_write": allow_write,
            "sandbox": "workspace",
            "flags": flags,
            "summary": summary,
        }

    if key == "antigravity_cli":
        if resolved_mode == "plan":
            flags: List[str] = []
            tool_perm = "request-review"
            summary = "agy 只读模式"
        elif resolved_mode == "ask":
            flags = ["--sandbox"]
            tool_perm = "request-review"
            summary = "agy --sandbox（每次确认）"
        elif resolved_mode == "smart":
            flags = ["--sandbox"]
            tool_perm = "request-review"
            summary = "agy --sandbox（安全自动+写入确认）"
        else:
            flags = ["--mode", "auto", "--sandbox"]
            tool_perm = "proceed-in-sandbox"
            summary = "agy --mode auto --sandbox"
        return {
            "provider": key,
            "mode": resolved_mode,
            "allow_write": allow_write,
            "sandbox": "sandbox",
            "tool_permission": tool_perm,
            "flags": flags,
            "summary": summary,
        }

    return {
        "provider": key or "generic",
        "mode": resolved_mode,
        "allow_write": allow_write,
        "sandbox": "read-only" if not allow_write else "workspace",
        "flags": [],
        "summary": f"{key or 'agent'} ({resolved_mode})",
    }


def cli_permission_matrix(policy: Optional[Mapping[str, Any]] = None) -> Dict[str, Dict[str, Dict[str, Any]]]:
    pol = dict(policy) if policy is not None else load_policy()
    allow_cmds = pol.get("allow_commands") or ()
    providers = ("minimax_code", "codex_cli", "claude_code", "antigravity_cli")
    return {
        mode: {
            prov: cli_permission_flags(prov, mode, allow_commands=allow_cmds)
            for prov in providers
        }
        for mode in PERMISSION_MODES
    }


def record_permission_audit(entry: Mapping[str, Any], *, path: Optional[Path] = None) -> Dict[str, Any]:
    record = {
        "ts": _now_iso(),
        **{str(k): v for k, v in entry.items()},
    }
    target = path or audit_log_path()
    with _AUDIT_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass
    return record


def read_recent_audit(limit: int = 40, *, path: Optional[Path] = None) -> List[Dict[str, Any]]:
    target = path or audit_log_path()
    cap = max(1, min(int(limit or 40), 200))
    if not target.is_file():
        return []
    lines: deque[str] = deque(maxlen=cap)
    with _AUDIT_LOCK:
        try:
            with target.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.strip():
                        lines.append(line)
        except OSError:
            return []
    out: List[Dict[str, Any]] = []
    for raw in reversed(lines):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                out.append(parsed)
        except ValueError:
            continue
    return out


class ApprovalBroker:
    """线程安全的会话内联审批管理器：桥接后台工具执行与前端 SSE 审批卡片。"""

    def __init__(self, *, timeout_s: float = 120.0) -> None:
        self._lock = threading.Lock()
        self._timeout_s = max(1.0, float(timeout_s))
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._events: Dict[str, threading.Event] = {}
        self._session_allowed: Dict[str, set[str]] = {}

    def is_session_allowed(self, session_id: str, tool_name: str) -> bool:
        if not session_id or not tool_name:
            return False
        with self._lock:
            return tool_name in self._session_allowed.get(session_id, set())

    def grant_session(self, session_id: str, tool_name: str) -> None:
        if not session_id or not tool_name:
            return
        with self._lock:
            self._session_allowed.setdefault(session_id, set()).add(tool_name)

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._session_allowed.pop(session_id, None)

    def list_pending(self, session_id: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._pending.values())
        if session_id:
            items = [item for item in items if item.get("session_id") == session_id]
        return [dict(item) for item in items]

    def create_request(
        self,
        *,
        session_id: str,
        tool: str,
        label: str = "",
        arguments_preview: str = "",
        reason: str = "",
        risk_level: str = "medium",
        mode: str = "smart",
        workspace_dir: str = "",
    ) -> Dict[str, Any]:
        approval_id = "apr_" + uuid.uuid4().hex[:16]
        record = {
            "approval_id": approval_id,
            "session_id": str(session_id or ""),
            "tool": str(tool or ""),
            "label": str(label or tool or ""),
            "arguments_preview": str(arguments_preview or "")[:300],
            "reason": str(reason or "需要确认后继续执行"),
            "risk_level": str(risk_level or "medium"),
            "mode": normalize_permission_mode(mode),
            "workspace_dir": str(workspace_dir or ""),
            "status": "pending",
            "decision": "",
            "created_at": _now_iso(),
        }
        with self._lock:
            self._pending[approval_id] = record
            self._events[approval_id] = threading.Event()
        return dict(record)

    def resolve(self, approval_id: str, decision: str, *, policy_file: Optional[Path] = None) -> Dict[str, Any]:
        if decision not in APPROVAL_DECISIONS:
            raise ValueError(f"无效的审批决策：{decision}")
        with self._lock:
            rec = self._pending.get(approval_id)
            ev = self._events.get(approval_id)
            if rec is None:
                raise KeyError(f"未找到待审批记录：{approval_id}")
            if rec.get("status") != "pending":
                return dict(rec)
            approved = decision in ("allow_once", "allow_session", "allow_always")
            rec["status"] = "approved" if approved else "denied"
            rec["decision"] = decision
            rec["resolved_at"] = _now_iso()
            session_id = rec.get("session_id") or ""
            tool_name = rec.get("tool") or ""
            if decision == "allow_session" and session_id and tool_name:
                self._session_allowed.setdefault(session_id, set()).add(tool_name)
            snapshot = dict(rec)
            if ev is not None:
                ev.set()

        if decision == "allow_always" and tool_name:
            add_always_allowed_tool(tool_name, path=policy_file)
        record_permission_audit({
            "approval_id": approval_id,
            "session_id": session_id,
            "tool": tool_name,
            "mode": snapshot.get("mode", "smart"),
            "decision": decision,
            "status": snapshot["status"],
            "reason": snapshot.get("reason", ""),
        })
        return snapshot

    def wait_for_decision(
        self,
        *,
        session_id: str,
        tool: str,
        label: str = "",
        arguments_preview: str = "",
        reason: str = "",
        risk_level: str = "medium",
        mode: str = "smart",
        workspace_dir: str = "",
        emit_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_event: Any = None,
        timeout_s: Optional[float] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        if self.is_session_allowed(session_id, tool):
            return True, "allow_session", {"tool": tool, "status": "approved", "decision": "allow_session"}

        rec = self.create_request(
            session_id=session_id,
            tool=tool,
            label=label,
            arguments_preview=arguments_preview,
            reason=reason,
            risk_level=risk_level,
            mode=mode,
            workspace_dir=workspace_dir,
        )
        approval_id = rec["approval_id"]
        if callable(emit_event):
            emit_event({"type": "permission_approval_required", **rec})

        deadline = max(0.5, float(timeout_s if timeout_s is not None else self._timeout_s))
        ev = self._events.get(approval_id)
        waited = 0.0
        step = 0.2
        while ev is not None and not ev.is_set() and waited < deadline:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                break
            ev.wait(timeout=min(step, deadline - waited))
            waited += step

        with self._lock:
            final = dict(self._pending.pop(approval_id, rec))
            self._events.pop(approval_id, None)

        if final.get("status") == "pending":
            final["status"] = "expired"
            final["decision"] = "timeout"
            record_permission_audit({
                "approval_id": approval_id,
                "session_id": session_id,
                "tool": tool,
                "mode": final.get("mode", "smart"),
                "decision": "timeout",
                "status": "expired",
                "reason": "等待审批超时，已安全拒绝",
            })

        if callable(emit_event):
            emit_event({"type": "permission_approval_resolved", **final})
        return final.get("status") == "approved", str(final.get("decision") or "deny"), final


_GLOBAL_BROKER = ApprovalBroker()


def get_approval_broker() -> ApprovalBroker:
    return _GLOBAL_BROKER
