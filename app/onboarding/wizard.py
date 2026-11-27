"""app.onboarding.wizard — 4 步引导向导。

状态机：welcome → import → indexing → first_question → done

基于已有的 /onboarding/status 端点构建更高级的向导逻辑。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

# 项目根路径
APP_ROOT = Path(__file__).resolve().parents[3]
STATE_FILE = data_root() / "onboarding_enhanced.json"


class Step(str):
    """引导步骤常量。"""
    WELCOME = "welcome"
    IMPORT = "import"
    INDEXING = "indexing"
    FIRST_Q = "first_question"
    DONE = "done"


class OnboardingWizard:
    """4 步引导向导管理器。"""

    def __init__(self) -> None:
        self._state: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        """加载状态（防御性：损坏的 JSON 用默认值）。"""
        try:
            if STATE_FILE.exists():
                data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("step", Step.WELCOME)
                    data.setdefault("pdf_count", 0)
                    data.setdefault("indexed", 0)
                    data.setdefault("progress_percent", 0)
                    return data
        except Exception as e:
            print(f"[wizard] 加载状态失败（用默认值）: {e}")
        return {
            "step": Step.WELCOME,
            "pdf_count": 0,
            "indexed": 0,
            "progress_percent": 0,
            "started_at": None,
            "completed_at": None,
        }

    def _save(self) -> None:
        """保存状态。"""
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(
                json.dumps(self._state, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            print(f"[wizard] 保存状态失败: {e}")

    # ── 状态查询 ──

    @property
    def step(self) -> str:
        return self._state.get("step", Step.WELCOME)

    @property
    def progress_percent(self) -> int:
        return self._state.get("progress_percent", 0)

    @property
    def pdf_count(self) -> int:
        return self._state.get("pdf_count", 0)

    @property
    def indexed_count(self) -> int:
        return self._state.get("indexed", 0)

    @property
    def is_completed(self) -> bool:
        return self._state.get("step") == Step.DONE

    @property
    def started_at(self) -> Optional[float]:
        return self._state.get("started_at")

    @property
    def completed_at(self) -> Optional[float]:
        return self._state.get("completed_at")

    def get_state(self) -> Dict[str, Any]:
        """获取完整状态（用于前端渲染）。"""
        return {
            "step": self.step,
            "progress_percent": self.progress_percent,
            "pdf_count": self.pdf_count,
            "indexed": self.indexed_count,
            "is_completed": self.is_completed,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "next_action": self._next_action(),
            "tips": self._current_tips(),
        }

    # ── 步骤推进 ──

    def start(self) -> Dict[str, Any]:
        """开始引导（从 welcome 进入 import）。"""
        if self._state.get("started_at") is None:
            self._state["started_at"] = time.time()
        self._state["step"] = Step.IMPORT
        self._save()
        return self.get_state()

    def set_imported(self, folder: str, pdf_count: int) -> Dict[str, Any]:
        """记录导入的文件夹信息。"""
        self._state["step"] = Step.INDEXING
        self._state["folder"] = folder
        self._state["pdf_count"] = pdf_count
        self._state["progress_percent"] = 10
        self._save()
        return self.get_state()

    def update_index_progress(self, done: int, total: int) -> Dict[str, Any]:
        """更新索引进度。"""
        self._state["indexed"] = done
        if total > 0:
            percent = int(10 + (done / total) * 60)  # 10% -> 70%
            self._state["progress_percent"] = min(percent, 70)
        self._save()
        return self.get_state()

    def finish_indexing(self) -> Dict[str, Any]:
        """索引完成，进入首问阶段。"""
        self._state["step"] = Step.FIRST_Q
        self._state["progress_percent"] = 70
        self._save()
        return self.get_state()

    def complete(self) -> Dict[str, Any]:
        """完成整个引导流程。"""
        self._state["step"] = Step.DONE
        self._state["progress_percent"] = 100
        self._state["completed_at"] = time.time()
        self._save()
        return self.get_state()

    def reset(self) -> Dict[str, Any]:
        """重置引导（调试/重装用）。"""
        self._state = {
            "step": Step.WELCOME,
            "pdf_count": 0,
            "indexed": 0,
            "progress_percent": 0,
            "started_at": None,
            "completed_at": None,
        }
        self._save()
        return self.get_state()

    # ── 辅助 ──

    def _next_action(self) -> str:
        """计算当前的下一步操作提示。"""
        step = self.step
        if step == Step.WELCOME:
            return "选择「我有论文」开始导入"
        if step == Step.IMPORT:
            return "拖入或选择论文文件夹"
        if step == Step.INDEXING:
            return "等待索引完成..."
        if step == Step.FIRST_Q:
            return "点击示例问题开始提问"
        if step == Step.DONE:
            return "探索你的论文库"
        return "未知状态"

    def _current_tips(self) -> List[str]:
        """当前步骤的提示文案。"""
        step = self.step
        if step == Step.WELCOME:
            return [
                "导入你自己的论文，体验真正的价值",
                "数据全程保存在本地，安全可靠",
            ]
        if step == Step.IMPORT:
            return [
                "支持 PDF 格式文件夹",
                "推荐导入 5-20 篇论文练手",
            ]
        if step == Step.INDEXING:
            return [
                "首次索引需要几分钟",
                "索引完成后即可提问",
            ]
        if step == Step.FIRST_Q:
            return [
                "问题会带上论文出处引用",
                "点击引用可直接查看原文",
            ]
        if step == Step.DONE:
            return [
                "这就是你的本地第二大脑",
                "所有数据从未离开这台电脑",
            ]
        return []


# ────────────────────────── 模块级单例 ──────────────────────────

_WIZARD: Optional[OnboardingWizard] = None


def get_wizard() -> OnboardingWizard:
    """获取向导单例。"""
    global _WIZARD
    if _WIZARD is None:
        _WIZARD = OnboardingWizard()
    return _WIZARD
