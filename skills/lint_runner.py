"""lint_runner skill — 多语言 lint 运行器。

支持 Python (pylint/flake8/ruff)、JavaScript/TypeScript (eslint)、Go (golangci-lint)、
Rust (clippy) 等语言的 lint 工具，统一接口输出结构化结果。
"""
from __future__ import annotations

import subprocess
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass

SKILL_NAME = "lint_runner"
SKILL_VERSION = "1.0.0"


@dataclass
class LintIssue:
    """单条 lint 问题。"""
    line: int
    column: int
    severity: str  # error, warning, info
    message: str
    rule: str = ""
    file: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "line": self.line,
            "column": self.column,
            "severity": self.severity,
            "message": self.message,
            "rule": self.rule,
            "file": self.file,
        }


def _run_pylint(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 pylint。"""
    cmd = ["pylint", "--output-format=json"]
    if options:
        cmd.extend(options)
    cmd.append(target)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        issues = []

        # 解析 JSON 输出
        try:
            data = json.loads(result.stdout) if result.stdout.strip() else []
            if isinstance(data, dict):
                data = [data]
            for item in data:
                issues.append(LintIssue(
                    line=item.get("line", 0),
                    column=item.get("column", 0),
                    severity="error" if item.get("type") == "error" else "warning",
                    message=item.get("message", ""),
                    rule=item.get("message-id", ""),
                    file=item.get("path", ""),
                ).to_dict())
        except json.JSONDecodeError:
            # 解析文本输出
            for line in result.stdout.split("\n"):
                match = re.match(r"(.+?):(\d+):(\d+):\s*(\w+):\s*(.+)", line)
                if match:
                    issues.append(LintIssue(
                        line=int(match.group(2)),
                        column=int(match.group(3)),
                        severity="error" if match.group(4).startswith("E") else "warning",
                        message=match.group(5),
                        rule=match.group(4),
                    ).to_dict())

        return {
            "success": result.returncode == 0,
            "tool": "pylint",
            "issues": issues,
            "error_count": len([i for i in issues if i["severity"] == "error"]),
            "warning_count": len([i for i in issues if i["severity"] == "warning"]),
            "stdout": result.stdout[:5000],
            "stderr": result.stderr[:5000],
        }
    except FileNotFoundError:
        return {"error": "pylint 未安装", "success": False, "issues": []}
    except Exception as e:
        return {"error": str(e), "success": False, "issues": []}


def _run_flake8(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 flake8。"""
    cmd = ["flake8", "--format=json"]
    if options:
        cmd.extend(options)
    cmd.append(target)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        issues = []

        try:
            data = json.loads(result.stdout) if result.stdout.strip() else []
            for item in data:
                issues.append(LintIssue(
                    line=item.get("line", 0),
                    column=item.get("column", 0),
                    severity="warning",
                    message=item.get("text", ""),
                    rule=item.get("code", ""),
                    file=item.get("filename", ""),
                ).to_dict())
        except json.JSONDecodeError:
            pass

        return {
            "success": result.returncode == 0,
            "tool": "flake8",
            "issues": issues,
            "error_count": 0,
            "warning_count": len(issues),
            "stdout": result.stdout[:5000],
            "stderr": result.stderr[:5000],
        }
    except FileNotFoundError:
        return {"error": "flake8 未安装", "success": False, "issues": []}
    except Exception as e:
        return {"error": str(e), "success": False, "issues": []}


def _run_ruff(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 ruff。"""
    cmd = ["ruff", "check", "--output-format=json"]
    if options:
        cmd.extend(options)
    cmd.append(target)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        issues = []

        try:
            data = json.loads(result.stdout) if result.stdout.strip() else []
            for item in data:
                issues.append(LintIssue(
                    line=item.get("location", {}).get("row", 0),
                    column=item.get("location", {}).get("column", 0),
                    severity="error" if item.get("severity", "").startswith("E") else "warning",
                    message=item.get("message", ""),
                    rule=item.get("code", ""),
                    file=item.get("filename", ""),
                ).to_dict())
        except json.JSONDecodeError:
            pass

        return {
            "success": result.returncode == 0,
            "tool": "ruff",
            "issues": issues,
            "error_count": len([i for i in issues if i["severity"] == "error"]),
            "warning_count": len([i for i in issues if i["severity"] == "warning"]),
            "stdout": result.stdout[:5000],
            "stderr": result.stderr[:5000],
        }
    except FileNotFoundError:
        return {"error": "ruff 未安装", "success": False, "issues": []}
    except Exception as e:
        return {"error": str(e), "success": False, "issues": []}


def _run_eslint(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 eslint。"""
    cmd = ["eslint", "--format=json"]
    if options:
        cmd.extend(options)
    cmd.append(target)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        issues = []

        try:
            data = json.loads(result.stdout) if result.stdout.strip() else []
            for item in data:
                for msg in item.get("messages", []):
                    issues.append(LintIssue(
                        line=msg.get("line", 0),
                        column=msg.get("column", 0),
                        severity="error" if msg.get("severity", 1) == 2 else "warning",
                        message=msg.get("message", ""),
                        rule=msg.get("ruleId", ""),
                        file=item.get("filePath", ""),
                    ).to_dict())
        except json.JSONDecodeError:
            pass

        return {
            "success": result.returncode == 0,
            "tool": "eslint",
            "issues": issues,
            "error_count": len([i for i in issues if i["severity"] == "error"]),
            "warning_count": len([i for i in issues if i["severity"] == "warning"]),
            "stdout": result.stdout[:5000],
            "stderr": result.stderr[:5000],
        }
    except FileNotFoundError:
        return {"error": "eslint 未安装", "success": False, "issues": []}
    except Exception as e:
        return {"error": str(e), "success": False, "issues": []}


def _detect_linter(target: str) -> str:
    """检测应该使用的 linter。"""
    path = Path(target)
    if path.is_dir():
        # 检查目录中的文件类型
        for f in path.rglob("*.py"):
            return "ruff"  # 优先用 ruff
        for f in path.rglob("*.js"):
            return "eslint"
        for f in path.rglob("*.ts"):
            return "eslint"
    elif path.is_file():
        suffix = path.suffix
        if suffix == ".py":
            return "ruff"
        elif suffix in (".js", ".jsx", ".ts", ".tsx"):
            return "eslint"
        elif suffix == ".go":
            return "golangci-lint"
        elif suffix == ".rs":
            return "clippy"

    return "ruff"  # 默认


def run(
    target: str,
    tool: Optional[str] = None,
    options: Optional[List[str]] = None,
    auto_detect: bool = True,
) -> Dict[str, Any]:
    """运行 lint 检查。

    Args:
        target: 目标文件或目录
        tool: 指定工具 (pylint/flake8/ruff/eslint/golangci-lint/clippy)
        options: 额外选项
        auto_detect: 自动检测工具
    """
    target_path = Path(target).expanduser().resolve()
    if not target_path.exists():
        return {"error": f"目标不存在: {target}", "success": False}

    # 自动检测工具
    if auto_detect and not tool:
        tool = _detect_linter(target)

    if not tool:
        return {"error": "无法确定 linter 类型", "success": False}

    tool = tool.lower()

    # 运行对应工具
    if tool in ("pylint", "flake8", "ruff"):
        if tool == "pylint":
            return _run_pylint(target, options)
        elif tool == "flake8":
            return _run_flake8(target, options)
        else:
            return _run_ruff(target, options)
    elif tool == "eslint":
        return _run_eslint(target, options)
    elif tool == "golangci-lint":
        return _run_golangci_lint(target, options)
    elif tool == "clippy":
        return _run_clippy(target, options)
    else:
        return {"error": f"不支持的工具: {tool}", "success": False}


def _run_golangci_lint(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 golangci-lint。"""
    cmd = ["golangci-lint", "run", "--out-format=json"]
    if options:
        cmd.extend(options)
    cmd.append(target)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        issues = []

        try:
            data = json.loads(result.stdout) if result.stdout.strip() else []
            for item in data:
                issues.append(LintIssue(
                    line=item.get("line", 0),
                    column=item.get("column", 0),
                    severity="error",
                    message=item.get("text", ""),
                    rule=item.get("from_linter", ""),
                    file=item.get("source", ""),
                ).to_dict())
        except json.JSONDecodeError:
            pass

        return {
            "success": result.returncode == 0,
            "tool": "golangci-lint",
            "issues": issues,
            "error_count": len(issues),
            "warning_count": 0,
        }
    except FileNotFoundError:
        return {"error": "golangci-lint 未安装", "success": False, "issues": []}
    except Exception as e:
        return {"error": str(e), "success": False, "issues": []}


def _run_clippy(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 clippy。"""
    cmd = ["cargo", "clippy", "--", "-D", "warnings"]
    if options:
        cmd.extend(options)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=target)
        issues = []

        # 解析 clippy 输出
        for line in result.stdout.split("\n") + result.stderr.split("\n"):
            match = re.search(r"(.+?):(\d+):(\d+):\s*(warning|error):\s*(.+)", line)
            if match:
                issues.append(LintIssue(
                    line=int(match.group(2)),
                    column=int(match.group(3)),
                    severity=match.group(4),
                    message=match.group(5),
                ).to_dict())

        return {
            "success": result.returncode == 0,
            "tool": "clippy",
            "issues": issues,
            "error_count": len([i for i in issues if i["severity"] == "error"]),
            "warning_count": len([i for i in issues if i["severity"] == "warning"]),
        }
    except FileNotFoundError:
        return {"error": "cargo/clippy 未安装", "success": False, "issues": []}
    except Exception as e:
        return {"error": str(e), "success": False, "issues": []}


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("target", help="目标文件或目录")
    ap.add_argument("--tool", help="工具 (pylint/flake8/ruff/eslint)")
    ap.add_argument("--options", nargs="*", help="额外选项")
    args = ap.parse_args()

    result = run(target=args.target, tool=args.tool, options=args.options)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
