#!/usr/bin/env python3
"""灰度发布脚本测试。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
import time
from unittest.mock import patch, MagicMock

import pytest

import sys
# ⚠ 2026-10-22（清 F811）：下面原本还有第二份 `from pathlib import Path`
#   （与文件头的第 8 行**完全等价**的重复导入）⇒ 删掉，留头部那份。

# 添加 scripts/release 目录到 path
SCRIPTS_DIR = Path(__file__).parent.parent.parent / "scripts" / "release"
sys.path.insert(0, str(SCRIPTS_DIR))

import gray_release


class TestGrayReleaseStateMachine:
    """测试状态机转换。"""

    def test_initial_state(self, tmp_path, monkeypatch):
        """测试初始状态。"""
        # 使用临时状态文件
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = gray_release.load_state()
        assert state["current_stage"] == -1
        assert state["version"] == "unknown"

    def test_start_new_release(self, tmp_path, monkeypatch):
        """测试开始新发布。"""
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = gray_release.start_new_release("v1.0.0")
        assert state["version"] == "v1.0.0"
        assert state["current_stage"] == 0

    def test_advance_stage(self, tmp_path, monkeypatch):
        """测试推进阶段。"""
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = gray_release.start_new_release("v1.0.0")
        state = gray_release.advance_stage(state)

        assert state["current_stage"] == 1
        assert state["history"][-1]["action"] == "advance"

    def test_cannot_advance_at_full_rollout(self, tmp_path, monkeypatch):
        """测试满额发布后不能推进。"""
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = {"version": "v1.0.0", "current_stage": 3, "history": [], "started_at": None}
        gray_release.save_state(state)

        # 满额后 advance 应该不再推进
        with patch.object(gray_release, "check_health", return_value=True):
            result = gray_release.advance_stage(state)
            # 已经是最后阶段，不会变化
            assert result["current_stage"] == 3


class TestGrayReleaseRollback:
    """测试回滚功能。"""

    def test_rollback_to_previous_stage(self, tmp_path, monkeypatch):
        """测试回滚到上一阶段。"""
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = {"version": "v1.0.0", "current_stage": 2, "history": [], "started_at": None}
        gray_release.save_state(state)

        result = gray_release.rollback_to_previous(state)
        assert result["current_stage"] == 1

    def test_rollback_at_stage_0(self, tmp_path, monkeypatch):
        """测试在第一阶段回滚。"""
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = {"version": "v1.0.0", "current_stage": 0, "history": [], "started_at": None}
        gray_release.save_state(state)

        result = gray_release.rollback_to_previous(state)
        assert result["current_stage"] == 0  # 不能再回滚


class TestGrayReleaseHealthCheck:
    """测试健康检查。"""

    def test_health_check_success(self, monkeypatch):
        """测试健康检查成功。"""
        with patch("gray_release.urlopen") as mock_urlopen:
            mock_response = MagicMock()
            mock_response.status = 200
            mock_urlopen.return_value.__enter__.return_value = mock_response

            result = gray_release.check_health("http://localhost:7860/health")
            assert result is True

    def test_health_check_failure(self, monkeypatch):
        """测试健康检查失败。"""
        from urllib.error import URLError
        with patch("gray_release.urlopen", side_effect=URLError("Connection refused")):
            result = gray_release.check_health("http://localhost:7860/health")
            assert result is False

    def test_health_check_failure_triggers_rollback(self, tmp_path, monkeypatch):
        """测试健康检查失败触发自动回滚。

        ⚠ 2026-10-02 实测：这个用例原本要跑 **30.10 秒**。
        原因不是打桩没生效（`wait_for_health` 内部确实调 `check_health`），
        而是 `advance_stage` 走的是 `wait_for_health(timeout=30)`：
        `check_health` 被打成 False 之后，循环 `time.sleep(2)` 一直转到
        30 秒上限才返回 False。**测试在「真等」而不是「模拟等待结束」。**

        所以打桩要落在 `wait_for_health`（这才是 `advance_stage` 调的那个），
        语义也正好是这条用例想表达的：健康等待失败 → 回滚。
        另加 `time.sleep` 兜底：万一将来调用路径变了，也不会退化成真睡 30 秒。
        """
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)
        slept = []
        monkeypatch.setattr(gray_release.time, "sleep",
                            lambda s: slept.append(s))
        monkeypatch.setattr(gray_release, "wait_for_health",
                            lambda url, timeout=60: False)

        state = {"version": "v1.0.0", "current_stage": 1, "history": [], "started_at": None}
        gray_release.save_state(state)

        t0 = time.time()
        result = gray_release.advance_stage(state, health_url="http://localhost:7860/health")
        assert time.time() - t0 < 2.0, "又变回真等了 30 秒"

        # 应该回滚到 stage 0
        assert result["current_stage"] == 0
        assert not slept, "wait_for_health 被打桩，循环体不该再睡"


class TestGrayReleaseStages:
    """测试阶段配置。"""

    def test_stage_config(self):
        """测试阶段配置正确。"""
        assert len(gray_release.STAGES) == 4
        assert gray_release.STAGES[0]["percentage"] == 5
        assert gray_release.STAGES[1]["percentage"] == 25
        assert gray_release.STAGES[2]["percentage"] == 50
        assert gray_release.STAGES[3]["percentage"] == 100

    def test_stage_names(self):
        """测试阶段名称。"""
        assert gray_release.STAGES[0]["name"] == "canary"
        assert gray_release.STAGES[1]["name"] == "small"
        assert gray_release.STAGES[2]["name"] == "medium"
        assert gray_release.STAGES[3]["name"] == "full"


class TestGrayReleaseDryRun:
    """测试干跑模式（实际上 advance 不需要干跑，但验证状态更新）。"""

    def test_status_display(self, tmp_path, monkeypatch, capsys):
        """测试状态显示。"""
        state_file = tmp_path / "gray_release_state.json"
        monkeypatch.setattr(gray_release, "STATE_FILE", state_file)

        state = {"version": "v1.0.0", "current_stage": 1, "started_at": None, "history": []}
        gray_release.save_state(state)

        gray_release.status(state)
        captured = capsys.readouterr()
        assert "v1.0.0" in captured.out
        assert "1" in captured.out
