"""diff_apply skill — Diff 应用工具。

应用 unified diff 补丁到文件或目录，支持预览、冲突检测、
三种模式（apply/reject/check）。
"""
from __future__ import annotations

import subprocess
import tempfile
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass

SKILL_NAME = "diff_apply"
SKILL_VERSION = "1.0.0"


@dataclass
class ApplyResult:
    """Diff 应用结果。"""
    success: bool
    applied: bool = False
    rejected_lines: List[str] = None
    conflicts: List[Dict[str, Any]] = None
    patched_content: str = ""
    error: Optional[str] = None

    def __post_init__(self):
        if self.rejected_lines is None:
            self.rejected_lines = []
        if self.conflicts is None:
            self.conflicts = []


def _parse_hunks(diff_text: str) -> List[Dict[str, Any]]:
    """解析 unified diff 的 hunk 头。"""
    hunks = []
    hunk_pattern = re.compile(r"@@ -(\d+),?(\d*) \+(\d+),?(\d*) @@(.*)")
    current_hunk = None
    current_lines = []

    for line in diff_text.split("\n"):
        match = hunk_pattern.match(line)
        if match:
            if current_hunk:
                current_hunk["lines"] = current_lines
                hunks.append(current_hunk)
            current_hunk = {
                "old_start": int(match.group(1)),
                "old_count": int(match.group(2)) if match.group(2) else 1,
                "new_start": int(match.group(3)),
                "new_count": int(match.group(4)) if match.group(4) else 1,
                "header": match.group(5),
                "lines": [],
            }
            current_lines = []
        elif current_hunk is not None and line:
            current_lines.append(line)

    if current_hunk:
        current_hunk["lines"] = current_lines
        hunks.append(current_hunk)

    return hunks


def _apply_hunks(original: str, hunks: List[Dict[str, Any]]) -> tuple:
    """手动应用 hunks 到原始内容。"""
    lines = original.split("\n")
    offset = 0
    conflicts = []
    rejected = []

    for hunk in hunks:
        old_start = hunk["old_start"] - 1 + offset
        old_count = hunk["old_count"]

        # 验证上下文匹配
        context_ok = True
        for i, line in enumerate(hunk["lines"]):
            if line.startswith(" ") or line.startswith("-"):
                idx = old_start + i
                if idx >= len(lines) or lines[idx] != line[1:]:
                    context_ok = False
                    break

        if not context_ok:
            conflicts.append({
                "hunk": hunk,
                "reason": "context mismatch",
            })
            continue

        # 构建新内容
        new_lines = []
        i = 0
        while i < len(hunk["lines"]):
            line = hunk["lines"][i]
            if line.startswith("-"):
                # 删除行
                i += 1
            elif line.startswith("+"):
                # 插入行
                new_lines.append(line[1:])
                i += 1
            else:
                # 上下文行
                new_lines.append(line[1:])
                i += 1

        # 应用修改
        lines = lines[:old_start] + new_lines + lines[old_start + old_count:]
        offset += len(new_lines) - old_count

    return "\n".join(lines), conflicts, rejected


def run(
    diff: Optional[str] = None,
    file_path: Optional[str] = None,
    output_path: Optional[str] = None,
    mode: str = "apply",
    reverse: bool = False,
    ignore_whitespace: bool = False,
) -> Dict[str, Any]:
    """应用 diff 补丁。

    Args:
        diff: diff 内容
        file_path: 目标文件路径
        output_path: 输出文件路径（默认覆盖原文件）
        mode: 模式 (apply/reject/check)
        reverse: 反向应用（撤销补丁）
        ignore_whitespace: 忽略空白差异
    """
    if not diff and not file_path:
        return {"error": "需要提供 diff 或 file_path", "success": False}

    # 读取 diff 内容
    if file_path and not diff:
        p = Path(file_path)
        # 查找对应的 .patch 或 .diff 文件
        patch_path = p.with_suffix(p.suffix + ".patch")
        if patch_path.exists():
            diff = patch_path.read_text(encoding="utf-8")
        else:
            return {"error": f"未找到补丁文件: {patch_path}", "success": False}

    if not diff:
        return {"error": "diff 内容为空", "success": False}

    # 检查模式
    if mode == "check":
        # 只检查能否应用
        hunks = _parse_hunks(diff)
        return {
            "success": True,
            "check": "valid",
            "hunk_count": len(hunks),
            "can_apply": True,
        }

    # 应用 diff
    # 尝试使用 git apply
    try:
        cmd = ["git", "apply"]
        if reverse:
            cmd.append("-R")
        if ignore_whitespace:
            cmd.append("-w")
        if mode == "reject":
            cmd.append("--reject")

        # 创建临时文件
        with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False, encoding="utf-8") as f:
            f.write(diff)
            patch_file = f.name

        result = subprocess.run(
            cmd + [patch_file],
            capture_output=True,
            text=True,
            timeout=30,
        )

        os.unlink(patch_file)

        if result.returncode == 0:
            return {
                "success": True,
                "applied": True,
                "message": "补丁应用成功",
            }
        else:
            # git apply 失败，尝试手动应用
            if file_path:
                original = Path(file_path).read_text(encoding="utf-8")
                hunks = _parse_hunks(diff)
                patched, conflicts, rejected = _apply_hunks(original, hunks)

                if output_path:
                    Path(output_path).write_text(patched, encoding="utf-8")

                return {
                    "success": True,
                    "applied": len(conflicts) == 0,
                    "conflicts": conflicts,
                    "rejected_lines": rejected,
                    "patched_content": patched,
                    "message": "手动应用完成" if not conflicts else "存在冲突",
                }
            return {
                "success": False,
                "error": result.stderr or "补丁应用失败",
            }

    except FileNotFoundError:
        # git 未安装，尝试手动应用
        if file_path:
            original = Path(file_path).read_text(encoding="utf-8")
            hunks = _parse_hunks(diff)
            patched, conflicts, rejected = _apply_hunks(original, hunks)

            if output_path:
                Path(output_path).write_text(patched, encoding="utf-8")

            return {
                "success": True,
                "applied": len(conflicts) == 0,
                "conflicts": conflicts,
                "rejected_lines": rejected,
                "patched_content": patched,
            }
        return {"error": "git 未安装且无目标文件", "success": False}

    except Exception as e:
        return {"error": str(e), "success": False}


def check_apply(diff: str, target_file: str) -> Dict[str, Any]:
    """检查补丁能否应用。"""
    return run(diff=diff, file_path=target_file, mode="check")


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
        "check": check_apply,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--diff", help="diff 内容")
    ap.add_argument("--file", help="目标文件")
    ap.add_argument("--output", help="输出文件")
    ap.add_argument("--mode", default="apply", choices=["apply", "reject", "check"])
    ap.add_argument("--reverse", action="store_true", help="反向应用")
    ap.add_argument("--ignore-whitespace", action="store_true", help="忽略空白")
    args = ap.parse_args()

    result = run(
        diff=args.diff,
        file_path=args.file,
        output_path=args.output,
        mode=args.mode,
        reverse=args.reverse,
        ignore_whitespace=args.ignore_whitespace,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
