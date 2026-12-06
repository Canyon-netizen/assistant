"""运行期护栏与上下文装配：重复调用破环提醒、工具输出动态折叠、工作区指令与时间上下文。"""
from __future__ import annotations

import json
import platform
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


class RepeatToolTracker:
    """检测连续相同工具+规范化参数的死循环，在阈值 3/5/8 注入建议性破环提醒（不阻断合法调用）。"""

    def __init__(
        self,
        *,
        thresholds: Tuple[int, ...] = (3, 5, 8),
        exclude: Iterable[str] = ("todo_write",),
        arguments_preview_chars: int = 300,
    ) -> None:
        self._thresholds = tuple(sorted(set(thresholds)))
        self._exclude = frozenset(exclude)
        self._preview_chars = max(64, int(arguments_preview_chars))
        self._last_key: Optional[Tuple[str, str]] = None
        self._count = 0

    @staticmethod
    def _canonical_args(arguments: Any) -> str:
        if not isinstance(arguments, dict):
            return str(arguments or "")
        return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)

    def reset(self) -> None:
        self._last_key = None
        self._count = 0

    def observe(self, tool_name: str, arguments: Any) -> Optional[str]:
        name = str(tool_name or "").strip()
        if not name or name in self._exclude:
            return None
        canonical = self._canonical_args(arguments)
        key = (name, canonical)
        if key == self._last_key:
            self._count += 1
        else:
            self._last_key = key
            self._count = 1

        if self._count not in self._thresholds:
            return None

        if self._count == self._thresholds[0]:
            return (
                f"你已连续 {self._count} 次以完全相同的参数调用 `{name}`。"
                "请先分析前一次工具返回结果；若已获得足够信息请直接回答，否则请更换参数或切换工具。"
            )
        preview = canonical[: self._preview_chars] + ("…" if len(canonical) > self._preview_chars else "")
        return (
            f"检测到连续 {self._count} 次重复调用 `{name}`（参数：{preview}）。"
            "请勿继续无进展重复尝试，请换用其他检索/读取策略或向用户说明阻塞原因。"
        )


def _prune_text(text: str, *, threshold_chars: int, head_chars: int, tail_chars: int) -> Optional[str]:
    if not isinstance(text, str) or len(text) <= threshold_chars:
        return None
    omitted = len(text) - head_chars - tail_chars
    if omitted <= 0:
        return None
    marker = (
        f"\n\n[... 中间 {omitted} 字符已由上下文裁剪器折叠；"
        "如需完整内容可用 read_file 查阅落盘文件或按行号重新定位 ...]\n\n"
    )
    if head_chars + len(marker) + tail_chars >= len(text):
        return None
    return text[:head_chars] + marker + text[-tail_chars:]


def prune_tool_results_in_messages(
    messages: List[Dict[str, Any]],
    *,
    anthropic: bool = False,
    pressure_chars: int = 32000,
    threshold_chars: int = 8192,
    head_chars: int = 4096,
    tail_chars: int = 1024,
) -> int:
    """当历史工具输出累计超过压力阈值时，折叠较早的大块输出，始终保留最近一轮工具结果完整。"""
    if not messages:
        return 0

    if anthropic:
        tool_indices = [
            idx for idx, msg in enumerate(messages)
            if msg.get("role") == "user" and isinstance(msg.get("content"), list)
            and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in msg["content"])
        ]
        if len(tool_indices) <= 1:
            return 0
        total_chars = sum(
            len(b.get("content") or "")
            for idx in tool_indices
            for b in messages[idx]["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), str)
        )
        if total_chars <= pressure_chars:
            return 0
        pruned = 0
        for idx in tool_indices[:-1]:
            for block in messages[idx]["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_result" and isinstance(block.get("content"), str):
                    trimmed = _prune_text(
                        block["content"],
                        threshold_chars=threshold_chars,
                        head_chars=head_chars,
                        tail_chars=tail_chars,
                    )
                    if trimmed is not None:
                        block["content"] = trimmed
                        pruned += 1
        return pruned

    # OpenAI tool messages: preserve the contiguous trailing batch of tool messages
    tool_indices = [idx for idx, msg in enumerate(messages) if msg.get("role") == "tool"]
    if len(tool_indices) <= 1:
        return 0
    last_group_start = tool_indices[-1]
    while last_group_start > 0 and messages[last_group_start - 1].get("role") == "tool":
        last_group_start -= 1
    eligible = [idx for idx in tool_indices if idx < last_group_start]
    if not eligible:
        return 0
    total_chars = sum(
        len(messages[idx].get("content") or "")
        for idx in tool_indices
        if isinstance(messages[idx].get("content"), str)
    )
    if total_chars <= pressure_chars:
        return 0
    pruned = 0
    for idx in eligible:
        content = messages[idx].get("content")
        if isinstance(content, str):
            trimmed = _prune_text(
                content,
                threshold_chars=threshold_chars,
                head_chars=head_chars,
                tail_chars=tail_chars,
            )
            if trimmed is not None:
                messages[idx]["content"] = trimmed
                pruned += 1
    return pruned


def _discover_instruction_files(workspace_dir: str, *, max_source_bytes: int = 524288) -> List[Tuple[Path, str]]:
    ws = str(workspace_dir or "").strip()
    if not ws:
        return []
    start = Path(ws).resolve()
    if not start.is_dir():
        return []

    chain_dirs: List[Path] = [start]
    cursor = start
    while not (cursor / ".git").exists() and cursor.parent != cursor:
        cursor = cursor.parent
        chain_dirs.append(cursor)
        if len(chain_dirs) >= 8:
            break
    chain_dirs.reverse()  # broad -> specific

    candidates = ("AGENTS.md", "CLAUDE.md", "AGENTS.local.md", "CLAUDE.local.md")
    seen_texts: set[str] = set()
    loaded: List[Tuple[Path, str]] = []
    for folder in chain_dirs:
        for name in candidates:
            file_path = folder / name
            if not file_path.is_file() or file_path.is_symlink():
                continue
            try:
                if file_path.stat().st_size > max_source_bytes:
                    continue
                content = file_path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if not content or content in seen_texts:
                continue
            seen_texts.add(content)
            loaded.append((file_path, content))
    return loaded


def build_workspace_context_prompt(
    *,
    workspace_dir: str = "",
    permission_mode: str = "",
    max_bytes: int = 16384,
) -> str:
    """构建运行期工作区、时间/时区、权限档位与 AGENTS.md/CLAUDE.md 指令上下文。"""
    now = datetime.now().astimezone()
    tz_label = now.tzname() or "local"
    ws = str(workspace_dir or "").strip()
    perm = str(permission_mode or "smart").strip() or "smart"

    lines = [
        "<workspace_context>",
        f"- 当前本地时间: {now.strftime('%Y-%m-%d %H:%M:%S')} ({tz_label})",
        f"- 运行平台: {platform.system()} ({platform.machine()})",
        f"- 权限档位: {perm}",
        f"- 绑定工作区: {ws if ws else '未绑定（仅可使用绝对路径或先绑定项目文件夹）'}",
    ]

    instruction_files = _discover_instruction_files(ws)
    if instruction_files:
        used_bytes = sum(len(line.encode("utf-8")) for line in lines)
        budget = max(1024, int(max_bytes))
        omitted: List[str] = []
        # 优先保留最贴近当前工作区的文件（逆序挑拣后按原顺序输出）
        selected: List[Tuple[Path, str]] = []
        for path, text in reversed(instruction_files):
            block = f"\n### 工作区指令 ({path.name}: {path})\n{text}"
            size = len(block.encode("utf-8"))
            if used_bytes + size <= budget:
                selected.append((path, text))
                used_bytes += size
            elif not selected:
                # 至少保留最近一份指令的头部
                allowed = max(256, budget - used_bytes - 128)
                truncated = text.encode("utf-8")[:allowed].decode("utf-8", errors="ignore")
                selected.append((path, truncated + "\n... [工作区指令已按预算截断]"))
                used_bytes = budget
            else:
                omitted.append(str(path))
        selected.reverse()
        for path, text in selected:
            lines.append(f"\n### 工作区指令 ({path.name}: {path})\n{text}")
        if omitted:
            lines.append(f"\n[提示：因上下文预算上限，已省略更上层指令文件：{', '.join(omitted)}]")

    lines.append("</workspace_context>")
    return "\n".join(lines)


__all__ = [
    "RepeatToolTracker",
    "build_workspace_context_prompt",
    "prune_tool_results_in_messages",
]
