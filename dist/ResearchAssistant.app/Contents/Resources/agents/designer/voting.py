"""agents.designer.voting — 多 LLM 投票机制 (C-041-1)。

按 C5-01 规格实现。提供：

- VoteResult dataclass: 投票结果(winner/votes/total/confidence)
- VotingStrategy enum: MAJORITY / WEIGHTED / UNANIMOUS / BordaCount
- MultiLLMVoter: 并发调多个 LLM,聚合结果

设计要点：
- 真接 LLMClient(并发 gather)
- 多种投票策略(简单多数/加权/一致通过/Borda)
- 异常隔离(某个 LLM 失败不挂整体)
- 支持 timeout
- 同步/异步双入口
"""
from __future__ import annotations

import asyncio
import time
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


# ────────────────────────── 类型 ──────────────────────────


class VotingStrategy(str, Enum):
    """投票策略。"""
    MAJORITY = "majority"           # 多数投票(最多票获胜)
    WEIGHTED = "weighted"           # 加权投票(LLM 自报 confidence)
    UNANIMOUS = "unanimous"         # 一致通过(全部相同才接受)
    BORDA = "borda"                 # Borda 计数(排名分)


@dataclass
class VoteResult:
    """投票结果。"""
    winner: Optional[str]
    votes: Dict[str, float]              # response -> vote_count 或 weight
    total_valid: int                     # 有效响应数
    total_attempted: int                 # 尝试响应总数)
    strategy: VotingStrategy
    confidence: float
    latency_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)

    @property
    def passed(self) -> bool:
        return self.winner is not None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "winner": self.winner,
            "votes": self.votes,
            "total_valid": self.total_valid,
            "total_attempted": self.total_attempted,
            "strategy": self.strategy.value,
            "confidence": self.confidence,
            "latency_ms": self.latency_ms,
            "timestamp": self.timestamp,
        }


# LLM 客户端签名(每个 LLM 应有 generate(prompt) 或 chat(messages) 方法)
LLMCallable = Callable[[str], Union[str, Awaitable[str]]]


# ────────────────────────── MultiLLMVoter ──────────────────────────


class MultiLLMVoter:
    """多 LLM 投票器。

    用法：
        voter = MultiLLMVoter(
            llms=[llm1, llm2, llm3],
            strategy=VotingStrategy.MAJORITY,
            timeout=10.0,
        )
        result = await voter.vote("什么是 RAG?")
        print(result.winner, result.confidence)

    参数：
        llms: LLM 实例列表(每个应有 generate(prompt))
        strategy: 投票策略
        timeout: 单个 LLM 调用超时(秒)
    """

    def __init__(
        self,
        llms: List[LLMCallable],
        strategy: VotingStrategy = VotingStrategy.MAJORITY,
        timeout: float = 30.0,
        min_valid_responses: int = 1,
    ) -> None:
        if not llms:
            raise ValueError("llms list must not be empty")
        if timeout <= 0:
            raise ValueError(f"timeout must be > 0, got {timeout}")
        self.llms = llms
        self.strategy = strategy
        self.timeout = timeout
        self.min_valid_responses = min_valid_responses

    # ── 主入口 ──

    async def vote(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> VoteResult:
        """并发调所有 LLM,按策略投票。"""
        t0 = time.time()
        # 1. 并发调所有 LLM
        tasks = [self._call_llm(llm, prompt, context or {}) for llm in self.llms]
        responses = await asyncio.gather(*tasks, return_exceptions=True)

        # 2. 过滤有效响应(str 就算)
        valid = []
        for r in responses:
            if isinstance(r, str) and r.strip():
                valid.append(r)
        attempted = len(responses)

        latency = (time.time() - t0) * 1000

        if len(valid) < self.min_valid_responses:
            return VoteResult(
                winner=None,
                votes={},
                total_valid=len(valid),
                total_attempted=attempted,
                strategy=self.strategy,
                confidence=0.0,
                latency_ms=latency,
            )

        # 3. 按策略聚合
        if self.strategy == VotingStrategy.MAJORITY:
            result = self._majority_vote(valid)
        elif self.strategy == VotingStrategy.WEIGHTED:
            # 加权需要 LLM 返回 confidence,这里用 dict 形式 {"response", "weight"}
            # 简化:如果 valid 是 list of strings 当作(同等权重)
            result = self._weighted_vote([(r, 1.0) for r in valid])
        elif self.strategy == VotingStrategy.UNANIMOUS:
            result = self._unanimous_vote(valid)
        elif self.strategy == VotingStrategy.BORDA:
            result = self._borda_vote(valid)
        else:
            result = self._majority_vote(valid)

        result.latency_ms = latency
        result.total_valid = len(valid)
        result.total_attempted = attempted
        return result

    def vote_sync(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> VoteResult:
        return asyncio.run(self.vote(prompt, context))

    # ── 内部 ──

    async def _call_llm(self, llm: LLMCallable, prompt: str, context: Dict[str, Any]) -> str:
        try:
            result = await asyncio.wait_for(
                self._maybe_await(llm(prompt)),
                timeout=self.timeout,
            )
            return str(result) if result is not None else ""
        except asyncio.TimeoutError:
            return ""  # 超时 → 空字符串(过滤掉)
        except Exception:
            return ""  # 异常 → 空字符串(过滤掉)

    @staticmethod
    async def _maybe_await(result: Any) -> Any:
        if asyncio.iscoroutine(result):
            return await result
        return result

    # ── 投票算法 ──

    def _majority_vote(self, responses: List[str]) -> VoteResult:
        counter = Counter(responses)
        winner, count = counter.most_common(1)[0]
        return VoteResult(
            winner=winner,
            votes={k: float(v) for k, v in counter.items()},
            total_valid=len(responses),
            total_attempted=len(responses),
            strategy=VotingStrategy.MAJORITY,
            confidence=count / len(responses),
        )

    def _weighted_vote(self, weighted_responses: List[tuple]) -> VoteResult:
        weights: Dict[str, float] = {}
        for resp, w in weighted_responses:
            if isinstance(resp, str) and resp.strip():
                weights[resp] = weights.get(resp, 0.0) + w
        if not weights:
            return VoteResult(
                winner=None, votes={}, total_valid=0, total_attempted=0,
                strategy=VotingStrategy.WEIGHTED, confidence=0.0,
            )
        winner = max(weights, key=weights.get)
        total_weight = sum(weights.values())
        return VoteResult(
            winner=winner,
            votes=weights,
            total_valid=len(weighted_responses),
            total_attempted=len(weighted_responses),
            strategy=VotingStrategy.WEIGHTED,
            confidence=weights[winner] / total_weight if total_weight > 0 else 0.0,
        )

    def _unanimous_vote(self, responses: List[str]) -> VoteResult:
        """全部一致才接受,否则返回 None。"""
        unique = set(responses)
        if len(unique) == 1:
            winner = next(iter(unique))
            return VoteResult(
                winner=winner,
                votes={winner: float(len(responses))},
                total_valid=len(responses),
                total_attempted=len(responses),
                strategy=VotingStrategy.UNANIMOUS,
                confidence=1.0,
            )
        return VoteResult(
            winner=None,
            votes={k: float(v) for k, v in Counter(responses).items()},
            total_valid=len(responses),
            total_attempted=len(responses),
            strategy=VotingStrategy.UNANIMOUS,
            confidence=0.0,
        )

    def _borda_vote(self, responses: List[str]) -> VoteResult:
        """Borda 计数:每个 LLM 给所有不同响应排名,得票按排名累加。"""
        unique = list(set(responses))
        if not unique:
            return VoteResult(
                winner=None, votes={}, total_valid=len(responses), total_attempted=len(responses),
                strategy=VotingStrategy.BORDA, confidence=0.0,
            )
        # 简化:每个 LLM 投票里出现次数多的得分高
        scores: Dict[str, float] = {r: 0.0 for r in unique}
        for resp in responses:
            scores[resp] = scores.get(resp, 0.0) + 1.0
        # 归一化为 Borda-like
        n = len(unique)
        max_possible = n * len(responses)
        winner = max(scores, key=scores.get)
        return VoteResult(
            winner=winner,
            votes=scores,
            total_valid=len(responses),
            total_attempted=len(responses),
            strategy=VotingStrategy.BORDA,
            confidence=scores[winner] / max_possible if max_possible > 0 else 0.0,
        )