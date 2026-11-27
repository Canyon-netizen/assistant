"""test_runner skill — 测试运行器。

支持 pytest、vitest 等测试框架，统一接口输出结构化结果。
"""
from __future__ import annotations

import subprocess
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass

SKILL_NAME = "test_runner"
SKILL_VERSION = "1.0.0"

#: 子进程标记：用来**掐断自递归**。
#:
#: ⚠⚠ **为什么需要它（2026-10-23 实测）**：本 skill 会**再起一个 pytest**。
#:   而 `tests/b4/test_test_runner.py` 原来拿 `target="."`（**本仓根**）当目标
#:   ⇒ ⇒ 子 pytest 收集到 **16,829 条**判据 ⇒ ⇒ 其中又包含这条用例
#:   ⇒ ⇒ **再起一个子 pytest** ⇒ ⇒ **指数级展开**。
#:   ⇒ ⇒ 机器被拖垮，而症状长得像「这条用例很慢」。
#::
#: ⚖ **它掐的是哪一段**：子进程带上这个标记 ⇒ ⇒ **再深一层就拒绝起**
#: ⇒ ⇒ 递归深度**封顶 1** ⇒ ⇒ 最坏是「跑一遍全仓」而不是「无穷展开」。
#: ⚖⚠ **正常调用不受影响**：只有**嵌套**调用才会看到标记。
CHILD_MARKER = "ASSISTANT_TEST_RUNNER_CHILD"


@dataclass
class TestCase:
    """单条测试用例。"""
    name: str
    status: str  # passed, failed, skipped, error
    duration: float = 0.0
    message: str = ""
    traceback: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "duration": self.duration,
            "message": self.message,
            "traceback": self.traceback,
        }


def _run_pytest(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 pytest。

    ⚠⚠ **两次调用都必须带 target**（2026-10-23 实测修的产品缺陷）：
    原来第二次（取 JSON 报告）**没带 target** ⇒ ⇒ pytest 就按**当前目录**跑
    ⇒ ⇒ `run(target="某个目录")` 也会**顺手把当前目录整跑一遍**。
    ⚖ 在本仓里，当前目录就是仓根 ⇒ ⇒ 一次调用 = **16,829 条**判据。
    ⇒ ⇒ 现在两次都带同一个 target。

    ⚖⚠ **自递归封顶**：已经在子进程里就不许再起（见 `CHILD_MARKER`）。
    """
    if os.environ.get(CHILD_MARKER):
        return {
            "error": "已在 test_runner 的子进程里，拒绝再起一层（自递归）",
            "success": False, "tests": [],
        }
    cmd = ["pytest", "--tb=short", "-v", "--no-header"]
    if options:
        cmd.extend(options)
    cmd.append(target)

    # ⚖ 子进程带上标记 ⇒ ⇒ 递归深度封顶 1
    子环境 = dict(os.environ)
    子环境[CHILD_MARKER] = "1"

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                                env=子环境)
        tests = []
        passed = failed = skipped = errors = 0
        duration = 0.0

        # 解析 pytest JSON 输出
        # ⚠⚠ **这里也必须带 target**（见本函数的 docstring）
        json_cmd = ["pytest", "--json-report", "--json-report-file=/dev/stdout"]
        if options:
            json_cmd.extend(options)
        json_cmd.append(target)
        try:
            json_result = subprocess.run(
                json_cmd,
                capture_output=True,
                text=True,
                timeout=300,
                cwd=os.getcwd(),
                env=子环境,
            )
            try:
                data = json.loads(json_result.stdout)
                for test in data.get("tests", []):
                    status = test.get("outcome", "unknown").lower()
                    tests.append(TestCase(
                        name=test.get("nodeid", ""),
                        status=status,
                        duration=test.get("setup", {}).get("duration", 0) + test.get("call", {}).get("duration", 0),
                        message=test.get("call", {}).get("longrepr", ""),
                    ).to_dict())
                    if status == "passed":
                        passed += 1
                    elif status == "failed":
                        failed += 1
                    elif status == "skipped":
                        skipped += 1
                    else:
                        errors += 1
            except json.JSONDecodeError:
                pass
        except FileNotFoundError:
            pass

        # 如果没有 JSON 输出，解析文本输出
        if not tests:
            for line in result.stdout.split("\n"):
                # 匹配 "test_file.py::test_name PASSED"
                match = re.match(r"(.+?::.+?)\s+(PASSED|FAILED|SKIPPED|ERROR)", line)
                if match:
                    name = match.group(1)
                    status = match.group(2).lower()
                    tests.append(TestCase(name=name, status=status).to_dict())
                    if status == "passed":
                        passed += 1
                    elif status == "failed":
                        failed += 1
                    elif status == "skipped":
                        skipped += 1
                    else:
                        errors += 1

        # 解析总时间
        time_match = re.search(r"(\d+\.?\d*)\s*s", result.stdout)
        if time_match:
            duration = float(time_match.group(1))

        return {
            "success": result.returncode == 0,
            "tool": "pytest",
            "tests": tests,
            "summary": {
                "passed": passed,
                "failed": failed,
                "skipped": skipped,
                "errors": errors,
                "total": passed + failed + skipped + errors,
                "duration": duration,
            },
            "stdout": result.stdout[:10000],
            "stderr": result.stderr[:5000],
        }
    except subprocess.TimeoutExpired:
        return {"error": "pytest 超时", "success": False, "tests": []}
    except FileNotFoundError:
        return {"error": "pytest 未安装", "success": False, "tests": []}
    except Exception as e:
        return {"error": str(e), "success": False, "tests": []}


def _run_vitest(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 vitest。"""
    cmd = ["vitest", "run", "--reporter=verbose"]
    if options:
        cmd.extend(options)
    if target:
        cmd.append(target)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        tests = []
        passed = failed = skipped = errors = 0
        duration = 0.0

        # 解析输出
        for line in result.stdout.split("\n"):
            match = re.match(r"(.+?)\s+(✓|✗|○)\s+\d+ms", line)
            if match:
                name = match.group(1)
                symbol = match.group(2)
                if symbol == "✓":
                    status = "passed"
                    passed += 1
                elif symbol == "✗":
                    status = "failed"
                    failed += 1
                else:
                    status = "skipped"
                    skipped += 1
                tests.append(TestCase(name=name, status=status).to_dict())

        # 解析摘要
        summary_match = re.search(r"Tests:\s+(\d+)\s+passed.*?(\d+)\s+failed", result.stdout)
        if summary_match:
            passed = int(summary_match.group(1))
            failed = int(summary_match.group(2))

        time_match = re.search(r"(\d+\.?\d*)\s*ms", result.stdout)
        if time_match:
            duration = float(time_match.group(1)) / 1000

        return {
            "success": result.returncode == 0,
            "tool": "vitest",
            "tests": tests,
            "summary": {
                "passed": passed,
                "failed": failed,
                "skipped": skipped,
                "errors": errors,
                "total": passed + failed + skipped + errors,
                "duration": duration,
            },
            "stdout": result.stdout[:10000],
            "stderr": result.stderr[:5000],
        }
    except subprocess.TimeoutExpired:
        return {"error": "vitest 超时", "success": False, "tests": []}
    except FileNotFoundError:
        return {"error": "vitest 未安装", "success": False, "tests": []}
    except Exception as e:
        return {"error": str(e), "success": False, "tests": []}


def _run_npm_test(target: str, options: List[str] = None) -> Dict[str, Any]:
    """运行 npm test。"""
    cmd = ["npm", "test"]
    if options:
        cmd.extend(options)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        # npm test 输出格式因项目而异，这里返回原始输出
        return {
            "success": result.returncode == 0,
            "tool": "npm",
            "tests": [],
            "summary": {"passed": 0, "failed": 0, "skipped": 0, "errors": 0, "total": 0, "duration": 0},
            "stdout": result.stdout[:10000],
            "stderr": result.stderr[:5000],
        }
    except FileNotFoundError:
        return {"error": "npm 未安装", "success": False, "tests": []}
    except Exception as e:
        return {"error": str(e), "success": False, "tests": []}


def _detect_test_framework(target: str) -> str:
    """检测测试框架。"""
    path = Path(target)
    if path.is_dir():
        # 检查配置文件
        if (path / "pytest.ini").exists() or (path / "pyproject.toml").exists() or (path / "setup.cfg").exists():
            return "pytest"
        if (path / "vitest.config.ts").exists() or (path / "vitest.config.js").exists():
            return "vitest"
        if (path / "package.json").exists():
            return "npm"
    elif path.is_file():
        suffix = path.suffix
        if suffix == ".py":
            return "pytest"
        elif suffix in (".js", ".ts", ".jsx", ".tsx"):
            return "vitest"

    # 默认检查目录
    p = Path(target)
    if (p / "pytest.ini").exists() or (p / "pyproject.toml").exists():
        return "pytest"
    if (p / "package.json").exists():
        return "npm"

    return "pytest"  # 默认


def run(
    target: str = ".",
    tool: Optional[str] = None,
    options: Optional[List[str]] = None,
    auto_detect: bool = True,
) -> Dict[str, Any]:
    """运行测试。

    Args:
        target: 目标文件/目录/测试名
        tool: 指定工具 (pytest/vitest/npm)
        options: 额外选项
        auto_detect: 自动检测框架
    """
    target_path = Path(target).expanduser()
    if not target_path.exists():
        return {"error": f"目标不存在: {target}", "success": False}

    # 自动检测框架
    if auto_detect and not tool:
        tool = _detect_test_framework(target)

    if not tool:
        return {"error": "无法确定测试框架", "success": False}

    tool = tool.lower()

    if tool == "pytest":
        return _run_pytest(str(target_path), options)
    elif tool == "vitest":
        return _run_vitest(str(target_path), options)
    elif tool == "npm":
        return _run_npm_test(str(target_path), options)
    else:
        return {"error": f"不支持的工具: {tool}", "success": False}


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
    ap.add_argument("target", nargs="?", default=".", help="目标文件或目录")
    ap.add_argument("--tool", help="工具 (pytest/vitest/npm)")
    ap.add_argument("--options", nargs="*", help="额外选项")
    args = ap.parse_args()

    result = run(target=args.target, tool=args.tool, options=args.options)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
