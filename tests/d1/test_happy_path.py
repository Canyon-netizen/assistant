"""D-001 Happy Path Smoke Test.

Tests core functionality happy paths:
- FastAPI server can start (imports work)
- /health endpoint returns OK
- Orchestrator initializes correctly
- Orchestrator.chat() gracefully degrades without LLM
- Multi-turn conversation context passes correctly
"""
import pytest
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# Setup path
APP_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP_ROOT))


class TestServerImports:
    """Test that core modules can be imported."""

    def test_import_server(self):
        """Test that server.py can be imported."""
        from app.backend import server
        assert server is not None

    def test_import_health(self):
        """Test that health module can be imported."""
        from app.backend import health
        assert health is not None

    def test_import_chat(self):
        """Test that chat module can be imported."""
        from app.backend import chat
        assert chat is not None

    def test_import_orchestrator(self):
        """Test that orchestrator can be imported."""
        from agents import orchestrator
        assert orchestrator is not None


class TestHealthEndpoint:
    """Test /health endpoint functionality."""

    def test_health_checker_init(self):
        """Test HealthChecker initializes correctly."""
        from app.backend.health import HealthChecker
        checker = HealthChecker()
        assert checker is not None
        assert hasattr(checker, 'checks')

    def test_python_version_check(self):
        """Test Python version check."""
        from app.backend.health import HealthChecker
        checker = HealthChecker()
        result = checker.check_python_version()
        assert result is not None
        assert 'status' in result
        assert result['status'] in ['ok', 'error']

    def test_dependencies_check(self):
        """Test dependencies check."""
        from app.backend.health import HealthChecker
        checker = HealthChecker()
        result = checker.check_dependencies()
        assert result is not None
        assert 'status' in result
        assert result['status'] in ['ok', 'warning', 'error']


class TestOrchestrator:
    """Test Orchestrator initialization and basic functionality."""

    @patch('agents.orchestrator.LLMClient')
    def test_orchestrator_init(self, mock_llm):
        """Test Orchestrator initializes correctly."""
        from agents.orchestrator import Orchestrator
        mock_llm_instance = MagicMock()
        orch = Orchestrator(llm_client=mock_llm_instance)
        assert orch is not None
        assert hasattr(orch, 'llm')

    @patch('agents.orchestrator.LLMClient')
    def test_orchestrator_run_without_llm(self, mock_llm):
        """Test Orchestrator.run() gracefully degrades without LLM."""
        from agents.orchestrator import Orchestrator, OrchestratorResult
        mock_llm_instance = MagicMock()
        mock_llm_instance.chat.side_effect = Exception("LLM not available")

        orch = Orchestrator(llm_client=mock_llm_instance)
        # Should not raise, should handle gracefully
        result = orch.run({"user_request": "test"})
        assert result is not None
        assert isinstance(result, (dict, OrchestratorResult))

    @patch('agents.orchestrator.LLMClient')
    def test_orchestrator_empty_request(self, mock_llm):
        """Test Orchestrator handles empty request."""
        from agents.orchestrator import Orchestrator, OrchestratorResult
        mock_llm_instance = MagicMock()
        mock_llm_instance.chat.side_effect = Exception("LLM not available")

        orch = Orchestrator(llm_client=mock_llm_instance)
        result = orch.run({"user_request": ""})
        assert result is not None
        assert isinstance(result, (dict, OrchestratorResult))


class TestChatModule:
    """Test chat module functionality."""

    def test_chat_module_imports(self):
        """Test chat module imports correctly."""
        from app.backend import chat
        assert chat.DEFAULT_SYSTEM_PROMPT is not None
        # ⚠⚠ 2026-10-23 更正：原来断言的是 `chat.DEGRADED_HINT is not None`
        #   ⇒ **判据过期**：产品把它从「一个常量」改成了「一个按当前配置
        #     生成文案的函数」（提交 7d781600「按当前配置展示真实生成观测」）
        #   ⇒ ⇒ 那个常量名**已经不存在**，而这条判据一直红着
        #   ⇒ ⇒ 原来那条红**看起来像「产品少了导出」**，实际是「尺子过期」。
        # ⇒ 现在钉**真正要保证的那件事**：模型失败时，用户能看到的失败说明里
        #   **带上了「当前配置是什么 + 下一步做什么」**。
        # ⚖ 失败说明的唯一收口是 `_friendly_llm_failure`
        #   （三条路径：skill / 阻塞 / 流式；细节见 test_llm_failure_consistency.py）。
        out = chat._friendly_llm_failure(ConnectionError("Connection refused"))
        assert "当前配置" in out, (
            "模型连不上时，失败说明里没有「当前配置」⇒ 用户不知道自己该查哪个服务："
            + out)

    def test_retrieve_sources_empty_query(self):
        """Test retrieve_sources with empty query."""
        from app.backend.chat import retrieve_sources
        result = retrieve_sources("")
        assert result == []

    def test_retrieve_sources_none_query(self):
        """Test retrieve_sources with None query."""
        from app.backend.chat import retrieve_sources
        result = retrieve_sources(None)
        assert result == []

    def test_build_context_text_empty(self):
        """Test build_context_text with empty sources."""
        from app.backend.chat import build_context_text
        result = build_context_text([])
        assert result == ""


class TestMultiTurnContext:
    """Test multi-turn conversation context handling."""

    @patch('agents.orchestrator.LLMClient')
    def test_context_passes_through(self, mock_llm):
        """Test that context passes through orchestrator."""
        from agents.orchestrator import Orchestrator, OrchestratorResult, Proposal

        mock_llm_instance = MagicMock()
        # Return mock proposals
        mock_llm_instance.chat.return_value = '[{"id":"p1","title":"Test","content":"Test content"}]'

        orch = Orchestrator(llm_client=mock_llm_instance)
        result = orch.run({"user_request": "test request", "context": {"prev": "message"}})

        assert result is not None
        assert isinstance(result, (dict, OrchestratorResult))


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
