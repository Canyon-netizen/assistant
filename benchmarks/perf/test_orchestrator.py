"""性能基准测试：Orchestrator 性能

测试内容：
- 简单 chat 调用延迟（mock LLM）
- 多轮对话状态切换
- skill 链式调用（3-5 个 skill 串行）

Usage:
    pytest benchmarks/perf/test_orchestrator.py --bench -v
"""
from __future__ import annotations

import gc
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

# 确保可以导入项目模块
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from skills.router_registry import SkillRouterRegistry


# Mock LLM Client
@dataclass
class MockLLMResponse:
    content: str
    usage: Dict[str, int] = field(default_factory=lambda: {"input_tokens": 10, "output_tokens": 20})


class MockLLMClient:
    """Mock LLM Client，模拟 LLM 调用延迟。"""

    def __init__(self, latency_ms: float = 10.0):
        self.latency_ms = latency_ms

    def generate(self, prompt: str, **kwargs) -> MockLLMResponse:
        time.sleep(self.latency_ms / 1000)
        return MockLLMResponse(content=f"Mock response to: {prompt[:50]}")

    def chat(self, messages: List[Dict[str, str]], **kwargs) -> MockLLMResponse:
        time.sleep(self.latency_ms / 1000)
        return MockLLMResponse(content=f"Mock chat response")


def create_mock_skill(name: str, delay_ms: float = 1.0):
    """创建一个带延迟的 mock skill。"""
    def mock_skill(**kwargs) -> Dict[str, Any]:
        time.sleep(delay_ms / 1000)
        return {"skill": name, "input": kwargs, "status": "ok"}
    return mock_skill


class SimpleOrchestrator:
    """简化的 Orchestrator 用于基准测试。"""

    def __init__(self, llm_client: Optional[MockLLMClient] = None):
        self.llm_client = llm_client or MockLLMClient(latency_ms=5.0)
        self.router = SkillRouterRegistry()
        self.conversation_history: List[Dict[str, str]] = []
        self._setup_skills()

    def _setup_skills(self):
        """注册 mock skills。"""
        for i in range(10):
            self.router.register(
                f"skill_{i}",
                create_mock_skill(f"skill_{i}", delay_ms=2.0),
                {"category": "test"}
            )

    def chat(self, user_input: str) -> Dict[str, Any]:
        """简单 chat 调用。"""
        self.conversation_history.append({"role": "user", "content": user_input})

        # Mock LLM 调用
        response = self.llm_client.chat(self.conversation_history)

        self.conversation_history.append({"role": "assistant", "content": response.content})

        return {
            "response": response.content,
            "history_len": len(self.conversation_history),
        }

    def switch_context(self, new_session: str) -> Dict[str, Any]:
        """模拟多轮对话状态切换。"""
        # 清理当前会话
        old_history = self.conversation_history.copy()
        self.conversation_history = []

        # 模拟上下文切换延迟
        time.sleep(0.005)  # 5ms

        return {
            "old_session_len": len(old_history),
            "new_session": new_session,
            "status": "switched",
        }

    def chain_skills(self, skill_names: List[str], input_data: Dict[str, Any]) -> Dict[str, Any]:
        """链式调用多个 skills。"""
        results = []
        for name in skill_names:
            result = self.router.dispatch(name, input_data)
            results.append(result)
        return {
            "chain_results": results,
            "skills_called": len(skill_names),
        }


class TestOrchestratorPerf:
    """Orchestrator 性能测试。"""

    def test_simple_chat_latency(self):
        """测试简单 chat 调用延迟。"""
        orch = SimpleOrchestrator(llm_client=MockLLMClient(latency_ms=10.0))

        gc.collect()
        start = time.perf_counter()

        for _ in range(100):
            result = orch.chat("Hello, how are you?")

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[100 chat calls] elapsed: {elapsed:.2f}ms, avg: {elapsed/100:.2f}ms/call")

        assert elapsed < 2000, f"100 次 chat 调用耗时 {elapsed:.2f}ms，超过 2s 限制"
        assert "response" in result

    def test_multi_turn_context_switch(self):
        """测试多轮对话状态切换。"""
        orch = SimpleOrchestrator()

        # 模拟多轮对话
        for i in range(10):
            orch.chat(f"Message {i}")

        gc.collect()
        start = time.perf_counter()

        # 切换 100 次上下文
        for i in range(100):
            orch.switch_context(f"session_{i}")

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[100 context switches] elapsed: {elapsed:.2f}ms, avg: {elapsed/100:.2f}ms/switch")

        assert elapsed < 1000, f"100 次上下文切换耗时 {elapsed:.2f}ms，超过 1s 限制"

    def test_skill_chain_3_skills(self):
        """测试 3 个 skill 串行调用。"""
        orch = SimpleOrchestrator()

        gc.collect()
        start = time.perf_counter()

        for _ in range(100):
            result = orch.chain_skills(
                ["skill_0", "skill_1", "skill_2"],
                {"data": "test"}
            )

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[100 chains of 3 skills] elapsed: {elapsed:.2f}ms, avg: {elapsed/100:.2f}ms/chain")

        assert elapsed < 2000, f"100 次 3-skill 链调用耗时 {elapsed:.2f}ms，超过 2s 限制"
        assert result["skills_called"] == 3

    def test_skill_chain_5_skills(self):
        """测试 5 个 skill 串行调用。"""
        orch = SimpleOrchestrator()

        gc.collect()
        start = time.perf_counter()

        for _ in range(100):
            result = orch.chain_skills(
                ["skill_0", "skill_1", "skill_2", "skill_3", "skill_4"],
                {"data": "test"}
            )

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[100 chains of 5 skills] elapsed: {elapsed:.2f}ms, avg: {elapsed/100:.2f}ms/chain")

        assert elapsed < 3000, f"100 次 5-skill 链调用耗时 {elapsed:.2f}ms，超过 3s 限制"
        assert result["skills_called"] == 5
