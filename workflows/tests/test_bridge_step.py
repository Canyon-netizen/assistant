"""Tests for workflows/engine.py bridge step type (C-058 MultiBridgeHub integration)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from workflows.engine import run_workflow, load_workflow


# ────────── 辅助 ──────────


class FakeLLM:
    def chat(self, system=None, user=None, prompt=None):
        return f"llm: {user or prompt}"


class EchoRegistry:
    def call(self, name, **kw):
        return {"skill": name, "params": kw}


# ────────── 测试用例 ──────────


class TestBridgeStepBasic:
    """单平台广播 basic 场景。"""

    def test_bridge_single_platform(self, tmp_path):
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: bridge_test\n"
            "params:\n"
            "  msg: {default: 'hello world'}\n"
            "steps:\n"
            "  - id: notify\n"
            "    type: bridge\n"
            "    message_type: notification\n"
            "    content: '${msg}'\n"
            "    priority: high\n",
            encoding="utf-8",
        )

        from agents.bridge import BridgeMessage, MessageType, MultiBridgeHub, SlackTransport
        hub = MultiBridgeHub(transports=[SlackTransport()])

        run = run_workflow(str(yaml_file), params={"msg": "hello world"}, hub=hub)
        assert run.status == "ok"
        step = run.step("notify")
        assert step.status == "ok"
        # broadcast 返回 dict {source: bool}
        assert isinstance(step.result, dict)
        assert "slack" in step.result

    def test_bridge_multi_platform(self, tmp_path):
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: multi_bridge\n"
            "steps:\n"
            "  - id: notify_all\n"
            "    type: bridge\n"
            "    message_type: notification\n"
            "    content: 'All platforms'\n",
            encoding="utf-8",
        )

        from agents.bridge import (
            BridgeMessage, MessageType, MultiBridgeHub,
            SlackTransport, DiscordTransport, TelegramTransport,
        )
        hub = MultiBridgeHub(transports=[
            SlackTransport(),
            DiscordTransport(),
            TelegramTransport(),
        ])

        run = run_workflow(str(yaml_file), hub=hub)
        assert run.status == "ok"
        step = run.step("notify_all")
        assert step.result == {"slack": True, "discord": True, "telegram": True}

    def test_bridge_target_platforms_filter(self, tmp_path):
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: filter_test\n"
            "steps:\n"
            "  - id: slack_only\n"
            "    type: bridge\n"
            "    message_type: notification\n"
            "    content: 'Slack only'\n"
            "    target_platforms: [slack]\n",
            encoding="utf-8",
        )

        from agents.bridge import MultiBridgeHub, SlackTransport, DiscordTransport
        hub = MultiBridgeHub(transports=[
            SlackTransport(),
            DiscordTransport(),
        ])

        run = run_workflow(str(yaml_file), hub=hub)
        assert run.status == "ok"
        step = run.step("slack_only")
        # Discord 被过滤，只剩 slack
        assert step.result == {"slack": True}

    def test_bridge_missing_hub_raises(self, tmp_path):
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: no_hub\n"
            "steps:\n"
            "  - id: notify\n"
            "    type: bridge\n"
            "    content: 'No hub'\n",
            encoding="utf-8",
        )

        run = run_workflow(str(yaml_file))
        step = run.step("notify")
        assert step.status == "failed"
        assert "需要 hub" in step.error

    def test_bridge_workflow_with_skill_and_bridge(self, tmp_path):
        """完整场景：skill → bridge，变量注入到 bridge content。"""
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: skill_then_bridge\n"
            "params:\n"
            "  query: {default: 'NLP'}\n"
            "steps:\n"
            "  - id: search\n"
            "    type: skill\n"
            "    skill: arxiv_search\n"
            "    params:\n"
            "      query: '${query}'\n"
            "      max_results: 3\n"
            "  - id: notify\n"
            "    type: bridge\n"
            "    message_type: notification\n"
            "    content: '搜索完成: ${steps.search.result}'\n"
            "    depends_on: [search]\n",
            encoding="utf-8",
        )

        from agents.bridge import MultiBridgeHub, SlackTransport
        hub = MultiBridgeHub(transports=[SlackTransport()])

        run = run_workflow(str(yaml_file), registry=EchoRegistry(), hub=hub)
        assert run.status == "ok"
        search_step = run.step("search")
        assert search_step.status == "ok"
        bridge_step = run.step("notify")
        assert bridge_step.status == "ok"
        # broadcast 返回 {source: bool}
        assert isinstance(bridge_step.result, dict)
        assert "slack" in bridge_step.result
        assert bridge_step.result["slack"] is True

    def test_bridge_error_handling(self, tmp_path):
        """bridge 步骤出错时走 on_error 策略。"""
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: bridge_skip\n"
            "steps:\n"
            "  - id: bad_hub_notify\n"
            "    type: bridge\n"
            "    content: 'test'\n"
            "    on_error: skip\n",
            encoding="utf-8",
        )

        # hub=None 会触发 RuntimeError，但 on_error=skip 应吞掉
        run = run_workflow(str(yaml_file))
        step = run.step("bad_hub_notify")
        assert step.status == "skipped"

    def test_bridge_no_transports_empty_result(self, tmp_path):
        """hub 无 transports 时 broadcast 返回空 dict，且**不得**报 ok。

        2026-10-01 真机实测：literature_map 五步全 ok，而 notify 一条都没
        发出去（用户没配飞书/Slack，_hub() 给了空 hub）——界面全绿是假的。

        这里原先断言 `step.status == "ok"`，与本文件紧邻的
        `test_bridge_error_handling`（hub=None → skipped）自相矛盾：
        hub=None 比空 transports 更不可用，却判 skipped。
        「没发出去」和「这一步失败」确实不同（所以用 skipped 不用 failed），
        但它**不是 ok**。本用例的主题是 broadcast 返回空 dict，
        `result == {}` 那条依然成立且必须保留。
        """
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: no_transports\n"
            "steps:\n"
            "  - id: notify\n"
            "    type: bridge\n"
            "    content: 'No transports'\n",
            encoding="utf-8",
        )

        from agents.bridge import MultiBridgeHub
        hub = MultiBridgeHub(transports=[])

        run = run_workflow(str(yaml_file), hub=hub)
        step = run.step("notify")
        assert step.result == {}
        assert step.status == "skipped"
        # 原因必须能被人读懂，不能是个空的 skipped
        assert "未配置任何可用的通知平台" in (step.error or "")

    def test_bridge_fallback_on_hub_method_missing(self, tmp_path):
        """hub 没有 subscribe 方法时静默跳过，不崩溃。"""
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: no_subscribe\n"
            "steps:\n"
            "  - id: notify\n"
            "    type: bridge\n"
            "    content: 'test'\n",
            encoding="utf-8",
        )

        from agents.bridge import MultiBridgeHub, SlackTransport

        class NoSubscribeHub:
            def __init__(self):
                self.transports = [SlackTransport()]
            async def broadcast(self, msg):
                return {"slack": True}

        run = run_workflow(str(yaml_file), hub=NoSubscribeHub())
        step = run.step("notify")
        assert step.status == "ok"
        assert step.result == {"slack": True}


class TestBridgeStepPriorityOrder:
    """依赖顺序：bridge 等待 skill 结果后再执行。"""

    def test_bridge_waits_for_skill(self, tmp_path):
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text(
            "name: ordered\n"
            "params:\n"
            "  title: {default: 'Paper Title'}\n"
            "steps:\n"
            "  - id: step1\n"
            "    type: skill\n"
            "    skill: echo\n"
            "    params: {x: 1}\n"
            "  - id: step2\n"
            "    type: bridge\n"
            "    content: 'Done: ${steps.step1.result}'\n"
            "    depends_on: [step1]\n",
            encoding="utf-8",
        )

        from agents.bridge import MultiBridgeHub, SlackTransport
        hub = MultiBridgeHub(transports=[SlackTransport()])

        order = []

        class TrackedRegistry:
            def call(self, name, **kw):
                order.append("skill")
                return f"result({kw})"

        run = run_workflow(
            str(yaml_file),
            registry=TrackedRegistry(),
            hub=hub,
        )
        # bridge 在 skill 之后执行
        assert order == ["skill"]
        assert run.step("step2").status == "ok"
