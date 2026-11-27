"""SWE-bench 任务适配器（mock，无真实数据集）。

功能：
- SWETask: 单个软件工程任务（repo + issue + patch）
- SWEBenchAdapter: 将任务转换为 prompt，执行，提取 patch，验证 patch
"""
from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


@dataclass
class SWETask:
    """SWE-bench 任务数据类。"""
    instance_id: str
    repo: str
    version: str
    problem_statement: str
    hints_text: str
    test_patch: str
    repo_directory: str
    patch: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """序列化为字典。"""
        return {
            "instance_id": self.instance_id,
            "repo": self.repo,
            "version": self.version,
            "problem_statement": self.problem_statement,
            "hints_text": self.hints_text,
            "test_patch": self.test_patch,
            "repo_directory": self.repo_directory,
            "patch": self.patch,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> SWETask:
        """从字典反序列化。"""
        return cls(
            instance_id=d.get("instance_id", ""),
            repo=d.get("repo", ""),
            version=d.get("version", ""),
            problem_statement=d.get("problem_statement", ""),
            hints_text=d.get("hints_text", ""),
            test_patch=d.get("test_patch", ""),
            repo_directory=d.get("repo_directory", ""),
            patch=d.get("patch", ""),
        )


@dataclass
class SWEResult:
    """SWE-bench 执行结果。"""
    instance_id: str
    model_patch: str
    test_result: str
    resolved: bool


class SWEBenchAdapter:
    """SWE-bench 适配器（mock 实现）。"""

    def __init__(self, sandbox_exec: bool = True):
        """初始化适配器。

        Args:
            sandbox_exec: 是否使用沙箱执行（默认 True，生产建议 False）
        """
        self.sandbox_exec = sandbox_exec

    def build_prompt(self, task: SWETask) -> str:
        """将任务转换为 prompt。"""
        prompt = f"""你是一个软件工程师。请根据以下问题描述生成修复补丁。

仓库：{task.repo}
版本：{task.version}

问题描述：
{task.problem_statement}

提示：
{task.hints_text}

请生成修复补丁（diff 格式），只输出 diff 内容，不要其他内容。"""
        return prompt

    def _generate_mock_patch(self, problem_statement: str) -> str:
        """从问题描述生成 mock patch。"""
        # 防御性：处理空问题描述
        if not problem_statement or not problem_statement.strip():
            return ""

        # 基于问题描述生成稳定的 hash，用作伪随机种子
        hash_input = problem_statement.encode("utf-8")
        seed = int(hashlib.md5(hash_input).hexdigest()[:8], 16)
        # 用 seed 初始化伪随机
        pseudo_random = ((seed * 1103515245 + 12345) & 0x7FFFFFFF) % 1000

        # 生成 plausible-looking patch
        lines = problem_statement.split("\n")
        func_name = "fix_bug"
        if "function" in problem_statement.lower():
            # 尝试提取函数名
            m = re.search(r"function\s+(\w+)", problem_statement, re.IGNORECASE)
            if m:
                func_name = m.group(1)

        patch_lines = [
            f"--- a/src/{func_name}.py",
            f"+++ b/src/{func_name}.py",
            f"@@ -{pseudo_random % 10 + 1},{pseudo_random % 20 + 1} +1,{pseudo_random % 20 + 1} @@",
            f" def {func_name}(input_data):",
        ]

        # 基于 seed 添加合理的修复代码
        if "null" in problem_statement.lower() or "none" in problem_statement.lower():
            patch_lines.append(f"     if input_data is None:")
            patch_lines.append(f"         return None")
        if "error" in problem_statement.lower() or "fail" in problem_statement.lower():
            patch_lines.append(f"     try:")
            patch_lines.append(f"         pass  # original code")
            patch_lines.append(f"     except Exception as e:")
            patch_lines.append(f"         return None")
        # 默认添加 return 语句
        patch_lines.append(f"     return input_data")

        return "\n".join(patch_lines)

    def run(self, task: SWETask, llm: Optional[Any] = None) -> SWEResult:
        """运行任务。

        Args:
            task: SWE 任务
            llm: 可选的 LLM 客户端（mock 模式下忽略）

        Returns:
            SWEResult: 执行结果
        """
        # 防御性：处理空问题描述
        if not task.problem_statement or not task.problem_statement.strip():
            return SWEResult(
                instance_id=task.instance_id,
                model_patch="",
                test_result="SKIPPED: empty problem statement",
                resolved=False,
            )

        # 生成 mock patch
        model_patch = self._generate_mock_patch(task.problem_statement)

        # 验证 patch 格式
        test_result = self._validate_patch(model_patch, task.test_patch)

        return SWEResult(
            instance_id=task.instance_id,
            model_patch=model_patch,
            test_result=test_result,
            resolved=test_result.startswith("PASS"),
        )

    def _validate_patch(self, model_patch: str, test_patch: str) -> str:
        """验证 patch。

        防御性处理：
        - 空 patch
        - 无效 patch 语法
        - 沙箱保护
        """
        # 空 patch 检查
        if not model_patch or not model_patch.strip():
            return "FAIL: empty patch"

        # 基础格式检查
        if "---" not in model_patch or "+++" not in model_patch:
            return "FAIL: invalid patch format (missing ---/+++)"

        # 防御性：检查是否有危险操作
        dangerous_patterns = ["rm -rf", "del /", "format:", "shutdown"]
        for pattern in dangerous_patterns:
            if pattern in model_patch.lower():
                return "FAIL: dangerous pattern detected"

        # 如果有 test_patch，尝试简单匹配
        if test_patch:
            # 简单关键词匹配
            model_keywords = set(re.findall(r"\b\w+\b", model_patch.lower()))
            test_keywords = set(re.findall(r"\b\w+\b", test_patch.lower()))
            overlap = len(model_keywords & test_keywords)
            if overlap >= 3:
                return "PASS: patch keywords match"

        # 无 test_patch 时，基于 patch 格式完整性判断
        if "@@" in model_patch and ("+" in model_patch or "-" in model_patch):
            return "PASS: patch format valid"

        return "FAIL: patch validation failed"


def create_mock_task(instance_id: str = "test_001",
                     problem_statement: str = "Fix null pointer exception in data processor") -> SWETask:
    """创建 mock SWE 任务（便捷函数）。"""
    return SWETask(
        instance_id=instance_id,
        repo="example/repo",
        version="v1.0.0",
        problem_statement=problem_statement,
        hints_text="Check for None values before accessing",
        test_patch="""--- a/src/processor.py
+++ b/src/processor.py
@@ -10,5 +10,7 @@ class Processor:
     def process(self, data):
         if data is None:
             return None
+        # original code
         return data""",
        repo_directory="/tmp/mock_repo",
    )
