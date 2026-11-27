"""Tests for agents.designer.voting — Multi-LLM voting (C-041-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.designer.voting import (
    MultiLLMVoter,
    VoteResult,
    VotingStrategy,
)


# ────────────────────────── 类型 ──────────────────────────


class TestTypes:
    def test_strategies(self):
        assert VotingStrategy.MAJORITY.value == "majority"
        assert VotingStrategy.WEIGHTED.value == "weighted"
        assert VotingStrategy.UNANIMOUS.value == "unanimous"
        assert VotingStrategy.BORDA.value == "borda"


class TestVoteResult:
    def test_defaults(self):
        r = VoteResult(
            winner="x", votes={"x": 3.0}, total_valid=3, total_attempted=3,
            strategy=VotingStrategy.MAJORITY, confidence=1.0,
        )
        assert r.latency_ms == 0.0
        assert r.timestamp > 0
        assert r.passed is True

    def test_passed_property(self):
        ok_result = VoteResult(
            winner="x", votes={}, total_valid=1, total_attempted=1,
            strategy=VotingStrategy.MAJORITY, confidence=0.5,
        )
        assert ok_result.passed is True

        none_result = VoteResult(
            winner=None, votes={}, total_valid=0, total_attempted=3,
            strategy=VotingStrategy.MAJORITY, confidence=0.0,
        )
        assert none_result.passed is False

    def test_to_dict(self):
        r = VoteResult(
            winner="x", votes={"x": 3.0}, total_valid=3, total_attempted=3,
            strategy=VotingStrategy.MAJORITY, confidence=1.0,
        )
        d = r.to_dict()
        assert d["winner"] == "x"
        assert d["votes"] == {"x": 3.0}


# ────────────────────────── 构造校验 ──────────────────────────


class TestConstructor:
    def test_empty_llms_raises(self):
        with pytest.raises(ValueError):
            MultiLLMVoter(llms=[])

    def test_negative_timeout_raises(self):
        with pytest.raises(ValueError):
            MultiLLMVoter(llms=[lambda: "x"], timeout=-1.0)


# ────────────────────────── 多数投票 ──────────────────────────


class TestMajorityVote:
    def test_clear_majority(self):
        async def a(prompt):
            return "answer-A"
        async def b(prompt):
            return "answer-B"
        async def c(prompt):
            return "answer-A"

        voter = MultiLLMVoter([a, b, c], strategy=VotingStrategy.MAJORITY)
        result = asyncio.run(voter.vote("test"))
        assert result.winner == "answer-A"
        assert result.confidence == pytest.approx(2/3, abs=1e-6)
        assert result.passed

    def test_sync_llms_supported(self):
        voter = MultiLLMVoter(
            [
                lambda p: "x",
                lambda p: "x",
                lambda p: "y",
            ],
            strategy=VotingStrategy.MAJORITY,
        )
        result = voter.vote_sync("test")
        assert result.winner == "x"
        assert result.confidence == pytest.approx(2/3, abs=1e-6)


# ────────────────────────── 加权投票 ──────────────────────────


class TestWeightedVote:
    def test_weighted_prefers_higher_weight(self):
        async def low(p):
            return "low"

        async def high(p):
            return "high"

        async def medium(p):
            return "high"

        voter = MultiLLMVoter([low, high, medium], strategy=VotingStrategy.WEIGHTED)
        result = asyncio.run(voter.vote("test"))
        assert result.winner == "high"


# ────────────────────────── 一致通过 ──────────────────────────


class TestUnanimousVote:
    def test_all_agree_passes(self):
        voter = MultiLLMVoter(
            [lambda p: "agree", lambda p: "agree", lambda p: "agree"],
            strategy=VotingStrategy.UNANIMOUS,
        )
        result = voter.vote_sync("test")
        assert result.winner == "agree"
        assert result.confidence == 1.0

    def test_disagreement_returns_none(self):
        voter = MultiLLMVoter(
            [lambda p: "a", lambda p: "b"],
            strategy=VotingStrategy.UNANIMOUS,
        )
        result = voter.vote_sync("test")
        assert result.winner is None
        assert result.confidence == 0.0


# ────────────────────────── Borda ──────────────────────────


class TestBordaVote:
    def test_borda_picks_most_common(self):
        voter = MultiLLMVoter(
            [lambda p: "a", lambda p: "a", lambda p: "b", lambda p: "c"],
            strategy=VotingStrategy.BORDA,
        )
        result = voter.vote_sync("test")
        assert result.winner == "a"


# ────────────────────────── 异常处理 ──────────────────────────


class TestErrorHandling:
    def test_all_llms_fail_returns_no_winner(self):
        async def fail(p):
            raise RuntimeError("llm down")

        voter = MultiLLMVoter([fail, fail, fail])
        result = asyncio.run(voter.vote("test"))
        assert result.winner is None
        assert result.total_attempted == 3
        assert result.total_valid == 0

    def test_some_llms_fail_still_gets_result(self):
        async def fail(p):
            raise RuntimeError("down")

        async def ok(p):
            return "ok"

        voter = MultiLLMVoter([fail, ok, ok])
        result = asyncio.run(voter.vote("test"))
        assert result.winner == "ok"
        assert result.total_valid == 2

    def test_timeout_treated_as_invalid(self):
        async def slow(p):
            await asyncio.sleep(5.0)
            return "slow"

        async def fast(p):
            return "fast"

        voter = MultiLLMVoter([slow, fast], timeout=0.1)
        result = asyncio.run(voter.vote("test"))
        # slow timeout, fast ok → winner="fast"
        assert result.winner == "fast"


# ────────────────────────── 集成冒烟 ──────────────────────────


class TestIntegrationSmoke:
    def test_realistic_3_llm_scenario(self):
        """3 个 LLM 给同一 prompt,2 个同意,1 个反对。"""

        async def llm1(prompt):
            await asyncio.sleep(0.01)
            return "推荐: 用 vLLM 部署"

        async def llm2(prompt):
            await asyncio.sleep(0.01)
            return "推荐: 用 vLLM 部署"

        async def llm3(prompt):
            await asyncio.sleep(0.01)
            return "推荐: 用 TGI"

        voter = MultiLLMVoter([llm1, llm2, llm3], strategy=VotingStrategy.MAJORITY)
        result = asyncio.run(voter.vote("怎么部署大模型?"))
        assert result.winner == "推荐: 用 vLLM 部署"
        assert result.confidence == pytest.approx(2/3, abs=1e-6)
        assert result.latency_ms >= 0

    def test_with_context(self):
        voter = MultiLLMVoter(
            [lambda p: "answer"] * 3,
            strategy=VotingStrategy.MAJORITY,
        )
        result = voter.vote_sync("test", context={"language": "zh"})
        assert result.winner == "answer"
        assert result.passed