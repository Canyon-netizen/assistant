"""app.onboarding.value_moments — "啊哈时刻"检测。

啊哈时刻定义：
1. 用户首次获得带引用的回答
2. 用户首次点击引用卡片查看原文
3. 用户首次体验到"数据没出门"的安全感

检测这些关键行为，触发庆祝/引导流程。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[3]
STATE_FILE = data_root() / "value_moments.json"


class ValueEvent(str):
    """价值事件类型。"""
    FIRST_ANSWER_WITH_CITATION = "first_answer_with_citation"  # 首次带引用回答
    FIRST_CITATION_CLICK = "first_citation_click"              # 首次点击引用
    FIRST_LOCAL_SECURITY = "first_local_security"               # 首次看到"本地安全"提示
    FIRST_QUESTION_ASKED = "first_question_asked"               # 首次提问
    FIRST_SEARCH_RESULT = "first_search_result"                 # 首次检索成功
    ONBOARDING_COMPLETED = "onboarding_completed"                # 引导完成


class ValueMomentDetector:
    """啊哈时刻检测器。"""

    def __init__(self) -> None:
        self._events: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        """加载已记录的价值事件。"""
        try:
            if STATE_FILE.exists():
                return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return {"events": [], "detected_moments": []}

    def _save(self) -> None:
        """保存事件记录。"""
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(
                json.dumps(self._events, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            print(f"[value_moments] 保存失败: {e}")

    # ── 事件记录 ──

    def record_event(self, event_type: str, metadata: Optional[Dict[str, Any]] = None) -> bool:
        """记录一个价值事件。如果触发了新的啊哈时刻，返回 True。"""
        events = self._events.setdefault("events", [])
        detected = self._events.setdefault("detected_moments", [])

        # 避免重复记录
        for e in events:
            if e.get("type") == event_type:
                return False

        # 记录新事件
        event = {
            "type": event_type,
            "timestamp": time.time(),
            "metadata": metadata or {},
        }
        events.append(event)

        # 检测新的啊哈时刻
        newly_detected = self._check_and_detect(event_type)
        if newly_detected:
            detected.append({
                "moment": newly_detected,
                "timestamp": time.time(),
            })

        self._save()
        return newly_detected is not None

    def _check_and_detect(self, event_type: str) -> Optional[str]:
        """检查是否触发新的啊哈时刻。"""
        events = self._events.get("events", [])
        detected = self._events.get("detected_moments", [])
        detected_types = {d.get("moment") for d in detected}

        # 首次带引用回答
        if event_type == ValueEvent.FIRST_ANSWER_WITH_CITATION:
            if ValueEvent.FIRST_ANSWER_WITH_CITATION not in detected_types:
                return "aha_citation_answer"

        # 首次点击引用
        if event_type == ValueEvent.FIRST_CITATION_CLICK:
            if ValueEvent.FIRST_CITATION_CLICK not in detected_types:
                return "aha_citation_click"

        # 首次提问
        if event_type == ValueEvent.FIRST_QUESTION_ASKED:
            if ValueEvent.FIRST_QUESTION_ASKED not in detected_types:
                # 需要同时有引用才算完整啊哈
                has_citation = any(
                    e.get("type") == ValueEvent.FIRST_ANSWER_WITH_CITATION
                    for e in events
                )
                if has_citation:
                    return "aha_first_question"

        # 引导完成
        if event_type == ValueEvent.ONBOARDING_COMPLETED:
            if ValueEvent.ONBOARDING_COMPLETED not in detected_types:
                return "aha_onboarding_complete"

        return None

    # ── 查询 ──

    def has_aha_moment(self, moment_type: str) -> bool:
        """检查是否已触发指定类型的啊哈时刻。"""
        detected = self._events.get("detected_moments", [])
        return any(d.get("moment") == moment_type for d in detected)

    def get_all_moments(self) -> List[Dict[str, Any]]:
        """获取所有已触发的啊哈时刻。"""
        return list(self._events.get("detected_moments", []))

    def get_aha_progress(self) -> Dict[str, Any]:
        """获取啊哈时刻进度（用于前端进度条）。"""
        moments = [
            ("citation_answer", "获得带引用的回答"),
            ("citation_click", "点击引用查看原文"),
            ("first_question", "完成首次提问"),
            ("onboarding_complete", "完成新手引导"),
        ]

        progress = []
        completed = 0
        for key, label in moments:
            done = self.has_aha_moment(f"aha_{key}")
            if done:
                completed += 1
            progress.append({
                "key": key,
                "label": label,
                "completed": done,
            })

        return {
            "progress": progress,
            "completed_count": completed,
            "total_count": len(moments),
            "percent": int((completed / len(moments)) * 100) if moments else 0,
        }

    # ── 便捷方法 ──

    def check_answer_has_citation(self, answer_text: str) -> bool:
        """检查回答是否包含引用标记 [n]。"""
        import re
        return bool(re.search(r"\[\d+\]", answer_text))

    def record_answer_with_citation(self, answer_text: str, citation_count: int = 0) -> bool:
        """记录一次带引用的回答。"""
        if self.check_answer_has_citation(answer_text) or citation_count > 0:
            return self.record_event(
                ValueEvent.FIRST_ANSWER_WITH_CITATION,
                {"citation_count": citation_count, "text_preview": answer_text[:100]}
            )
        return False

    def reset(self) -> None:
        """重置所有记录（调试用）。"""
        self._events = {"events": [], "detected_moments": []}
        self._save()


# ────────────────────────── 模块级便捷函数 ──────────────────────────

_DETECTOR: Optional[ValueMomentDetector] = None


def get_detector() -> ValueMomentDetector:
    """获取检测器单例。"""
    global _DETECTOR
    if _DETECTOR is None:
        _DETECTOR = ValueMomentDetector()
    return _DETECTOR


def detect_aha_moment(event_type: str, metadata: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """便捷函数：检测啊哈时刻。返回新触发的时刻类型（如果有）。"""
    detector = get_detector()
    detector.record_event(event_type, metadata)

    # 返回刚触发的时刻
    moments = detector.get_all_moments()
    if moments and moments[-1]["timestamp"] >= (metadata.get("timestamp", time.time()) if metadata else time.time()):
        return moments[-1].get("moment")
    return None
