"""D-053-1-context-500k 实现 500k Context Test 的测试用例"""
from __future__ import annotations

import pytest
from benchmarks.harness.context_long import (
    ContextLongConfig,
    ContextLongBenchmark,
    ContextLongResult,
    create_mock_config,
)


class TestContextLong:
    """500k 上下文压力测试。"""

    def test_context_long_config_defaults(self):
        """测试默认配置值。"""
        config = ContextLongConfig()

        assert config.max_tokens == 512_000
        assert config.chunk_size == 1024
        assert config.retrieval_top_k == 5
        assert config.test_type == "recall"

    def test_context_long_config_serialization(self):
        """测试配置序列化。"""
        config = ContextLongConfig(
            max_tokens=256_000,
            chunk_size=512,
            retrieval_top_k=10,
            test_type="latency",
        )

        d = config.to_dict()
        assert d["max_tokens"] == 256_000
        assert d["chunk_size"] == 512

        config2 = ContextLongConfig.from_dict(d)
        assert config2.max_tokens == config.max_tokens
        assert config2.retrieval_top_k == config.retrieval_top_k

    def test_context_long_mock_recall(self):
        """测试 mock 召回。"""
        benchmark = ContextLongBenchmark()
        config = create_mock_config()

        result = benchmark.run(config)

        assert isinstance(result, ContextLongResult)
        assert result.context_size > 0
        assert result.chunks_accessed > 0
        assert result.recall_rate >= 0
        assert result.latency_ms >= 0

    def test_context_long_chunk_routing(self):
        """测试 chunk 路由逻辑。"""
        benchmark = ContextLongBenchmark()

        # 测试检索
        query1 = "machine learning neural networks"
        retrieved1 = benchmark._simulate_retrieval(query1, 5)

        assert len(retrieved1) == 5
        assert all(0 <= i < 512 for i in retrieved1)

        # 相同查询应返回相同结果
        retrieved2 = benchmark._simulate_retrieval(query1, 5)
        assert retrieved1 == retrieved2

    def test_context_long_large_context_handling(self):
        """测试大上下文处理。"""
        benchmark = ContextLongBenchmark()

        config = ContextLongConfig(
            max_tokens=512_000,
            chunk_size=1024,
            retrieval_top_k=5,
            test_type="recall",
        )

        result = benchmark.run(config)

        # 验证处理了约 500 个 chunks
        expected_chunks = 512_000 // 1024
        assert result.context_size // config.chunk_size >= expected_chunks * 0.9

    def test_context_long_invalid_config_graceful(self):
        """测试无效配置的防御性处理。"""
        benchmark = ContextLongBenchmark()

        config = ContextLongConfig(max_tokens=0)

        result = benchmark.run(config)

        assert result.context_size == 0
        assert result.chunks_accessed == 0
        assert result.recall_rate == 0.0
