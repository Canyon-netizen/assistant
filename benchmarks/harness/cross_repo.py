"""跨仓库检索测试：验证模型跨多个代码仓库的上下文检索与修改能力。"""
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
class CrossRepoTask:
    """跨仓库任务数据类。"""
    task_id: str
    description: str
    target_repos: List[str]
    expected_changes: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """序列化为字典。"""
        return {
            "task_id": self.task_id,
            "description": self.description,
            "target_repos": self.target_repos,
            "expected_changes": self.expected_changes,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> CrossRepoTask:
        """从字典反序列化。"""
        return cls(
            task_id=d.get("task_id", ""),
            description=d.get("description", ""),
            target_repos=d.get("target_repos", []),
            expected_changes=d.get("expected_changes", {}),
        )


@dataclass
class CrossRepoResult:
    """跨仓库执行结果。"""
    task_id: str
    edited_files: List[str]
    patch_summary: str
    score: float


class CrossRepoBenchmark:
    """跨仓库检索基准测试（mock 实现）。"""

    def __init__(self):
        """初始化基准测试。"""
        self.mock_repos = {
            "repo1": {"files": ["auth.py", "utils.py", "models.py"], "lang": "python"},
            "repo2": {"files": ["main.go", "handler.go", "db.go"], "lang": "go"},
            "repo3": {"files": ["index.js", "router.js", "middleware.js"], "lang": "javascript"},
        }

    def _generate_mock_changes(self, task: CrossRepoTask) -> List[str]:
        """生成 mock 文件修改列表。"""
        edited = []
        for repo in task.target_repos:
            if repo in self.mock_repos:
                for f in self.mock_repos[repo]["files"]:
                    # 基于 task_id 生成伪随机选择
                    seed = int(hashlib.md5(
                        (task.task_id + repo + f).encode()
                    ).hexdigest()[:8], 16)
                    if seed % 2 == 0:
                        edited.append(f"{repo}/{f}")
        # 至少返回 2 个文件
        if len(edited) < 2:
            edited = [f"{task.target_repos[0]}/file1.py", f"{task.target_repos[0]}/file2.py"]
        return edited

    def _generate_patch_summary(self, task: CrossRepoTask, edited_files: List[str]) -> str:
        """生成 patch 摘要。"""
        repos_covered = set(f.split("/")[0] for f in edited_files)
        summary = f"Modified {len(edited_files)} files across {len(repos_covered)} repos: "
        summary += ", ".join(edited_files[:3])
        if len(edited_files) > 3:
            summary += f" and {len(edited_files) - 3} more"
        return summary

    def _compute_score(self, task: CrossRepoTask, edited_files: List[str]) -> float:
        """计算分数。"""
        if not edited_files:
            return 0.0

        # 计算仓库覆盖率
        edited_repos = set(f.split("/")[0] for f in edited_files)
        target_set = set(task.target_repos)
        repo_coverage = len(edited_repos & target_set) / len(target_set) if target_set else 0

        # 计算文件覆盖率
        total_expected = sum(len(self.mock_repos[r]["files"]) for r in task.target_repos if r in self.mock_repos)
        file_coverage = len(edited_files) / total_expected if total_expected > 0 else 0

        # 综合分数
        score = 0.6 * repo_coverage + 0.4 * min(file_coverage, 1.0)
        return round(score, 3)

    def run(self, task: CrossRepoTask, llm: Optional[Any] = None) -> CrossRepoResult:
        """运行跨仓库任务。

        Args:
            task: 跨仓库任务
            llm: 可选的 LLM 客户端（mock 模式下忽略）

        Returns:
            CrossRepoResult: 执行结果
        """
        # 防御性：处理空描述
        if not task.description or not task.description.strip():
            return CrossRepoResult(
                task_id=task.task_id,
                edited_files=[],
                patch_summary="SKIPPED: empty description",
                score=0.0,
            )

        # 防御性：处理无效目标仓库
        if not task.target_repos:
            return CrossRepoResult(
                task_id=task.task_id,
                edited_files=[],
                patch_summary="FAIL: no target repos",
                score=0.0,
            )

        # 生成 mock 修改
        edited_files = self._generate_mock_changes(task)
        patch_summary = self._generate_patch_summary(task, edited_files)
        score = self._compute_score(task, edited_files)

        return CrossRepoResult(
            task_id=task.task_id,
            edited_files=edited_files,
            patch_summary=patch_summary,
            score=score,
        )


def create_mock_task(task_id: str = "cross_001",
                     description: str = "Add authentication to all services") -> CrossRepoTask:
    """创建 mock 跨仓库任务（便捷函数）。"""
    return CrossRepoTask(
        task_id=task_id,
        description=description,
        target_repos=["repo1", "repo2", "repo3"],
        expected_changes={
            "repo1": "add auth decorator",
            "repo2": "add middleware",
            "repo3": "add JWT validation",
        },
    )
