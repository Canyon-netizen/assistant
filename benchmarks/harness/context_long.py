"""500k 上下文压力测试适配器（mock）。"""
from __future__ import annotations

import hashlib
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


@dataclass
class ContextLongConfig:
    """500k 上下文配置。"""
    max_tokens: int = 512_000  # 500k tokens
    chunk_size: int = 1024  # 每个 chunk 1k tokens
    retrieval_top_k: int = 5  # 检索 top-k
    test_type: str = "recall"  # recall | latency | routing

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "chunk_size": self.chunk_size,
            "retrieval_top_k": self.retrieval_top_k,
            "test_type": self.test_type,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ContextLongConfig:
        return cls(
            max_tokens=d.get("max_tokens", 512_000),
            chunk_size=d.get("chunk_size", 1024),
            retrieval_top_k=d.get("retrieval_top_k", 5),
            test_type=d.get("test_type", "recall"),
        )


@dataclass
class ContextLongResult:
    """500k 上下文测试结果。"""
    context_size: int
    chunks_accessed: int
    relevant_info_recalled: int
    recall_rate: float
    latency_ms: int


class ContextLongBenchmark:
    """500k 上下文压力测试（mock 实现）。"""

    def __init__(self):
        """初始化基准测试。"""
        self._mock_chunks: List[str] = []
        self._generate_mock_chunks()

    def _generate_mock_chunks(self):
        """生成 512k tokens 的 mock 数据（按 chunk_size 分）。"""
        # 512k tokens ≈ 384k chars (约等于 128k words)
        # 每个 chunk 1k tokens ≈ 750 chars
        num_chunks = 512_000 // 1024  # 500 chunks

        topics = [
            "machine learning", "neural networks", "deep learning",
            "natural language processing", "computer vision",
            "reinforcement learning", "data mining", "algorithm",
            "database", "distributed systems", "cloud computing",
            "software engineering", "web development", "API design",
        ]

        for i in range(num_chunks):
            topic = topics[i % len(topics)]
            self._mock_chunks.append(
                f"Chunk {i}: Content about {topic}. "
                f"This is mock data for stress testing large context handling. "
                f"Details: {topic} implementation details and best practices. "
                * 10  # 扩展到约 1k tokens
            )

    def _simulate_retrieval(self, query: str, top_k: int) -> List[int]:
        """模拟检索返回 top-k chunks。"""
        # 基于 query hash 生成伪随机但确定的结果
        seed = int(hashlib.md5(query.encode()).hexdigest()[:8], 16)
        random.seed(seed)

        # 返回 top_k 个伪随机选择的 chunk 索引
        num_chunks = len(self._mock_chunks)
        selected = random.sample(range(num_chunks), min(top_k, num_chunks))
        return sorted(selected)

    def _check_relevance(self, query: str, chunk_idx: int) -> bool:
        """检查 chunk 是否与查询相关。"""
        query_lower = query.lower()
        chunk_lower = self._mock_chunks[chunk_idx].lower()

        # 简单的关键词匹配
        query_words = set(query_lower.split())
        # 提取 chunk 中的主题词
        topics = ["machine learning", "neural networks", "deep learning",
                  "natural language processing", "computer vision",
                  "reinforcement learning", "data mining", "algorithm",
                  "database", "distributed systems", "cloud computing"]

        for topic in topics:
            if topic in query_lower and topic in chunk_lower:
                return True
        return False

    def run(self, config: ContextLongConfig,
            llm: Optional[Any] = None) -> ContextLongResult:
        """运行 500k 上下文测试。

        Args:
            config: 测试配置
            llm: 可选的 LLM 客户端（mock 模式下忽略）

        Returns:
            ContextLongResult: 测试结果
        """
        # 防御性：验证配置
        if config.max_tokens <= 0:
            return ContextLongResult(
                context_size=0,
                chunks_accessed=0,
                relevant_info_recalled=0,
                recall_rate=0.0,
                latency_ms=0,
            )

        start_time = time.time()

        # 计算 chunk 总数
        total_chunks = config.max_tokens // config.chunk_size
        context_size = total_chunks * config.chunk_size

        # 模拟查询
        test_queries = [
            "machine learning neural networks",
            "database distributed systems",
            "deep learning computer vision",
        ]

        # 模拟检索
        all_accessed = set()
        relevant_recalled = 0

        for query in test_queries:
            retrieved = self._simulate_retrieval(query, config.retrieval_top_k)
            all_accessed.update(retrieved)

            for idx in retrieved:
                if self._check_relevance(query, idx):
                    relevant_recalled += 1

        latency = int((time.time() - start_time) * 1000)

        # 计算召回率
        total_retrievals = len(test_queries) * config.retrieval_top_k
        recall_rate = relevant_recalled / total_retrievals if total_retrievals > 0 else 0.0

        return ContextLongResult(
            context_size=context_size,
            chunks_accessed=len(all_accessed),
            relevant_info_recalled=relevant_recalled,
            recall_rate=round(recall_rate, 3),
            latency_ms=latency,
        )


def create_mock_config() -> ContextLongConfig:
    """创建 mock 配置（便捷函数）。"""
    return ContextLongConfig(
        max_tokens=512_000,
        chunk_size=1024,
        retrieval_top_k=5,
        test_type="recall",
    )
