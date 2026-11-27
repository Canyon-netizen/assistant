"""code_metrics skill — 代码指标分析。

分析代码行数、圈复杂度、依赖关系等指标，
支持 Python、JavaScript/TypeScript 等语言。
"""
from __future__ import annotations

import ast
import re
import os
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from dataclasses import dataclass
import logging
logger = logging.getLogger(__name__)

SKILL_NAME = "code_metrics"
SKILL_VERSION = "1.0.0"


@dataclass
class FileMetrics:
    """单个文件的指标。"""
    path: str
    lines: int = 0
    code_lines: int = 0
    comment_lines: int = 0
    blank_lines: int = 0
    functions: int = 0
    classes: int = 0
    complexity: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "lines": self.lines,
            "code_lines": self.code_lines,
            "comment_lines": self.comment_lines,
            "blank_lines": self.blank_lines,
            "functions": self.functions,
            "classes": self.classes,
            "complexity": self.complexity,
        }


def _count_python_lines(content: str) -> Dict[str, int]:
    """统计 Python 文件行数。"""
    lines = content.split("\n")
    total = len(lines)
    code_lines = comment_lines = blank_lines = 0
    in_multiline_string = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            blank_lines += 1
        elif stripped.startswith('"""') or stripped.startswith("'''"):
            if in_multiline_string:
                in_multiline_string = False
                comment_lines += 1
            else:
                in_multiline_string = True
                comment_lines += 1
        elif in_multiline_string:
            comment_lines += 1
        elif stripped.startswith("#"):
            comment_lines += 1
        else:
            code_lines += 1

    return {
        "total": total,
        "code": code_lines,
        "comments": comment_lines,
        "blank": blank_lines,
    }


def _calculate_python_complexity(content: str) -> int:
    """计算 Python 代码圈复杂度。"""
    complexity = 1  # 初始复杂度
    # 计算分支点
    patterns = [
        r"\bif\b",
        r"\belif\b",
        r"\belse\b",
        r"\bfor\b",
        r"\bwhile\b",
        r"\band\b",
        r"\bor\b",
        r"\bexcept\b",
        r"\bwith\b",
    ]
    for pattern in patterns:
        complexity += len(re.findall(pattern, content))
    return complexity


def _analyze_python_file(file_path: Path) -> FileMetrics:
    """分析 Python 文件。"""
    content = file_path.read_text(encoding="utf-8", errors="replace")
    line_counts = _count_python_lines(content)
    complexity = _calculate_python_complexity(content)

    functions = classes = 0
    try:
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                functions += 1
            elif isinstance(node, ast.ClassDef):
                classes += 1
    except SyntaxError:
        pass

    return FileMetrics(
        path=str(file_path),
        lines=line_counts["total"],
        code_lines=line_counts["code"],
        comment_lines=line_counts["comments"],
        blank_lines=line_counts["blank"],
        functions=functions,
        classes=classes,
        complexity=complexity,
    )


def _count_js_lines(content: str) -> Dict[str, int]:
    """统计 JS/TS 文件行数。"""
    lines = content.split("\n")
    total = len(lines)
    code_lines = comment_lines = blank_lines = 0
    in_multiline_comment = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            blank_lines += 1
        elif stripped.startswith("//"):
            comment_lines += 1
        elif stripped.startswith("/*"):
            in_multiline_comment = True
            comment_lines += 1
        elif "*/" in stripped and in_multiline_comment:
            in_multiline_comment = False
            comment_lines += 1
        elif in_multiline_comment:
            comment_lines += 1
        else:
            code_lines += 1

    return {
        "total": total,
        "code": code_lines,
        "comments": comment_lines,
        "blank": blank_lines,
    }


def _calculate_js_complexity(content: str) -> int:
    """计算 JS/TS 代码圈复杂度。"""
    complexity = 1
    patterns = [
        r"\bif\b",
        r"\belse\b",
        r"\bfor\b",
        r"\bwhile\b",
        r"\bcase\b",
        r"\bcatch\b",
        r"\?\?",
        r"&&",
        r"\|\|",
    ]
    for pattern in patterns:
        complexity += len(re.findall(pattern, content))
    return complexity


def _analyze_js_file(file_path: Path) -> FileMetrics:
    """分析 JS/TS 文件。"""
    content = file_path.read_text(encoding="utf-8", errors="replace")
    line_counts = _count_js_lines(content)
    complexity = _calculate_js_complexity(content)

    # 简单统计函数和类
    functions = len(re.findall(r"\bfunction\s+\w+", content))
    functions += len(re.findall(r"\bconst\s+\w+\s*=\s*(?:async\s*)?\(", content))
    classes = len(re.findall(r"\bclass\s+\w+", content))

    return FileMetrics(
        path=str(file_path),
        lines=line_counts["total"],
        code_lines=line_counts["code"],
        comment_lines=line_counts["comments"],
        blank_lines=line_counts["blank"],
        functions=functions,
        classes=classes,
        complexity=complexity,
    )


def _analyze_file(file_path: Path) -> FileMetrics:
    """分析单个文件。"""
    suffix = file_path.suffix.lower()
    if suffix == ".py":
        return _analyze_python_file(file_path)
    elif suffix in (".js", ".jsx", ".ts", ".tsx", ".mjs"):
        return _analyze_js_file(file_path)
    else:
        # 默认作为文本文件处理
        content = file_path.read_text(encoding="utf-8", errors="replace")
        lines = content.split("\n")
        return FileMetrics(
            path=str(file_path),
            lines=len(lines),
            code_lines=len([l for l in lines if l.strip()]),
            comment_lines=0,
            blank_lines=len([l for l in lines if not l.strip()]),
            functions=0,
            classes=0,
            complexity=0,
        )


def run(
    target: str = ".",
    recursive: bool = True,
    extensions: Optional[List[str]] = None,
    exclude: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """分析代码指标。

    Args:
        target: 目标目录或文件
        recursive: 是否递归
        extensions: 要分析的文件扩展名
        exclude: 排除的目录
    """
    target_path = Path(target).expanduser().resolve()
    if not target_path.exists():
        return {"error": f"目标不存在: {target}", "success": False}

    # 默认扩展名
    if extensions is None:
        extensions = [".py", ".js", ".jsx", ".ts", ".tsx"]

    # 默认排除
    #
    # ⚠ 2026-10-02 实测：本仓目标扩展名文件共 69,064 个，其中 **54,166 个（78%）
    #   在 .cache/ 下**（本仓 gitignore 的暂存目录）。原来的列表没有它，
    #   于是 `code_metrics.run(target=".")` 要把整个暂存目录当源码逐个读、
    #   逐个算复杂度 —— 单次 40 秒起，而且耗时**随本机杂物变化**
    #   （别人的仓库没有 .cache，同一个调用就是 0.2 秒）。
    #   工具统计的是源码，缓存/构建目录不是源码，和已有的 node_modules/.git 同类。
    if exclude is None:
        exclude = ["node_modules", ".git", "__pycache__", "venv", ".venv", "dist", "build",
                   ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox"]

    files: List[Path] = []
    if target_path.is_file():
        files = [target_path]
    else:
        for ext in extensions:
            if recursive:
                files.extend(target_path.rglob(f"*{ext}"))
            else:
                files.extend(target_path.glob(f"*{ext}"))

    # 排除目录
    filtered_files = []
    for f in files:
        if not any(ex in f.parts for ex in exclude):
            filtered_files.append(f)

    # 分析每个文件
    file_metrics = []
    total_lines = total_code = total_comments = total_blank = 0
    total_functions = total_classes = total_complexity = 0

    for f in sorted(filtered_files):
        try:
            metrics = _analyze_file(f)
            file_metrics.append(metrics.to_dict())
            total_lines += metrics.lines
            total_code += metrics.code_lines
            total_comments += metrics.comment_lines
            total_blank += metrics.blank_lines
            total_functions += metrics.functions
            total_classes += metrics.classes
            total_complexity += metrics.complexity
        except Exception as _exc:
            logger.debug("Ignored error in skills/code_metrics.py:290: %s", _exc)

    return {
        "success": True,
        "target": str(target_path),
        "files": file_metrics,
        "summary": {
            "file_count": len(file_metrics),
            "total_lines": total_lines,
            "code_lines": total_code,
            "comment_lines": total_comments,
            "blank_lines": total_blank,
            "functions": total_functions,
            "classes": total_classes,
            "avg_complexity": round(total_complexity / len(file_metrics), 2) if file_metrics else 0,
            "total_complexity": total_complexity,
        },
    }


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import json`（第 11 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    #   （`json` 是同一个模块对象，删了之后 `json.dumps` 照样解析到模块级那份。）
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("target", nargs="?", default=".", help="目标目录或文件")
    ap.add_argument("--no-recursive", action="store_true", help="不递归")
    ap.add_argument("--extensions", help="文件扩展名（逗号分隔）")
    ap.add_argument("--exclude", help="排除目录（逗号分隔）")
    args = ap.parse_args()

    extensions = args.extensions.split(",") if args.extensions else None
    exclude = args.exclude.split(",") if args.exclude else None

    result = run(
        target=args.target,
        recursive=not args.no_recursive,
        extensions=extensions,
        exclude=exclude,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
