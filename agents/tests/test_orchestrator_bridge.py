"""Test Orchestrator bridge integration (C6)."""
import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.orchestrator import Orchestrator, OrchestratorResult
from agents.bridge import MultiBridgeHub, BridgeMessage, MessageType


class TestOrchestratorBridge:
    """Test Orchestrator bridge broadcast functionality."""

    def test_no_bridge_hub_no_broadcast(self):
        """Without bridge_hub, Orchestrator should not broadcast (backward compatible)."""
        orch = Orchestrator()
        # No bridge_hub set, should work normally
        assert orch.bridge_hub is None
        # run() should complete without error
        result = orch.run("test request", skip_llm_agents=True)
        assert isinstance(result, OrchestratorResult)

    def test_with_bridge_hub_broadcast_success(self):
        """With bridge_hub, Orchestrator should broadcast on completion."""
        mock_hub = MagicMock(spec=MultiBridgeHub)
        mock_hub.broadcast = AsyncMock(return_value={"test": True})

        orch = Orchestrator(bridge_hub=mock_hub)
        result = orch.run("test request", skip_llm_agents=True)

        # Verify broadcast was called
        mock_hub.broadcast.assert_called_once()
        call_args = mock_hub.broadcast.call_args
        msg = call_args[0][0]

        assert isinstance(msg, BridgeMessage)
        assert msg.source == "orchestrator"
        assert msg.target == "broadcast"
        assert msg.type == MessageType.NOTIFICATION

    def test_bridge_broadcast_exception_not_crash_run(self):
        """If bridge_hub.broadcast raises, run() should not crash."""
        mock_hub = MagicMock(spec=MultiBridgeHub)
        mock_hub.broadcast = AsyncMock(side_effect=Exception("Network error"))

        orch = Orchestrator(bridge_hub=mock_hub)
        # Should not raise
        result = orch.run("test request", skip_llm_agents=True)
        assert isinstance(result, OrchestratorResult)

    def test_bridge_message_metadata_correct(self):
        """BridgeMessage metadata fields should be correct."""
        mock_hub = MagicMock(spec=MultiBridgeHub)
        mock_hub.broadcast = AsyncMock(return_value={"test": True})

        orch = Orchestrator(bridge_hub=mock_hub)
        result = orch.run("my test task request", skip_llm_agents=True)

        msg = mock_hub.broadcast.call_args[0][0]
        assert msg.metadata["task_id"] == "my test task request"[:50]
        assert msg.metadata["deliverable_count"] == 0  # No deliverables in skip_llm mode
        assert msg.metadata["agent_count"] == 0  # No agents registered

    def test_bridge_message_content_with_deliverables(self):
        """BridgeMessage content should include summary and status."""
        mock_hub = MagicMock(spec=MultiBridgeHub)
        mock_hub.broadcast = AsyncMock(return_value={"test": True})

        # Register designer/feedback to get deliverables
        from agents.orchestrator import DesignerAgent, FeedbackAgent
        from skills.router import LLMClient

        # Use mock LLM to avoid real API calls
        mock_llm = MagicMock(spec=LLMClient)
        mock_llm.chat = MagicMock(return_value='[{"id":"p1","title":"Test","content":"Test content","metadata":{}}]')

        orch = Orchestrator(llm_client=mock_llm, bridge_hub=mock_hub)
        orch.register(DesignerAgent(mock_llm))

        result = orch.run("test request", skip_llm_agents=False)

        # Check broadcast was called
        mock_hub.broadcast.assert_called_once()
        msg = mock_hub.broadcast.call_args[0][0]

        assert "Status:" in msg.content
        # With skip_llm=False and designer, should have some status
        assert "success" in msg.content or "failure" in msg.content


class TestOrchestratorBridgeAsync:
    """Test async broadcast behavior."""

    def test_broadcast_async_compatible(self):
        """Broadcast should work with async hub."""
        # Create real MultiBridgeHub with mock transport
        mock_transport = MagicMock()
        mock_transport.source = "test"
        mock_transport.send = AsyncMock(return_value=True)

        hub = MultiBridgeHub(transports=[mock_transport])

        orch = Orchestrator(bridge_hub=hub)
        result = orch.run("async test", skip_llm_agents=True)

        # Should complete without error
        assert isinstance(result, OrchestratorResult)
