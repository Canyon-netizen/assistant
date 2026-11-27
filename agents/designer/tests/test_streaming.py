"""Tests for agents.designer.streaming — Streaming LLM output (C-045-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.designer.streaming import StreamingLLM, StreamChunk


class TestStreamChunk:
    def test_defaults(self):
        c = StreamChunk(content="x", index=1)
        assert c.finished is False
        assert c.timestamp > 0


class TestStreamingLLM:
    def test_collect_full_text(self):
        s = StreamingLLM(lambda p: "Hello World", chunk_size=3)
        result = asyncio.run(s.collect("test"))
        assert result == "Hello World"

    def test_chunk_indices_increment(self):
        s = StreamingLLM(lambda p: "abcdefgh", chunk_size=2)
        indices = []

        async def runner():
            async for chunk in s.stream("test"):
                indices.append(chunk.index)
                if chunk.finished:
                    break

        asyncio.run(runner())
        assert indices == [1, 2, 3, 4, 5]

    def test_finished_chunk_signals_end(self):
        s = StreamingLLM(lambda p: "abc")
        chunks = []

        async def runner():
            async for chunk in s.stream("test"):
                chunks.append(chunk)

        asyncio.run(runner())
        # 最后一块是 finished=True
        assert chunks[-1].finished is True
        assert chunks[-1].content == ""

    def test_async_llm_call_supported(self):
        async def async_llm(prompt):
            return f"async-{prompt}"

        s = StreamingLLM(async_llm)
        result = asyncio.run(s.collect("hello"))
        assert result == "async-hello"

    def test_chunk_delay(self):
        import time as _t
        s = StreamingLLM(lambda p: "abcdef", chunk_size=2, chunk_delay_ms=10)

        async def runner():
            t0 = _t.time()
            async for chunk in s.stream("test"):
                if chunk.finished:
                    break
            return _t.time() - t0

        elapsed = asyncio.run(runner())
        # 3 个 chunk(2+2+2),每个 10ms → ≥ 30ms
        assert elapsed >= 0.03

    def test_collect_with_callback(self):
        seen = []

        async def runner():
            s = StreamingLLM(lambda p: "hello", chunk_size=2)
            await s.collect_with_events("test", on_chunk=lambda c: seen.append(c.content))

        asyncio.run(runner())
        assert seen == ["he", "ll", "o", ""]

    def test_to_dict(self):
        c = StreamChunk(content="x", index=1, finished=False)
        d = c.to_dict()
        assert d["content"] == "x"
        assert d["index"] == 1
        assert d["finished"] is False


class TestIntegrationSmoke:
    def test_realistic_streaming(self):
        """模拟 LLM 逐 token 输出的场景。"""

        async def llm(prompt):
            return "RAG 是检索增强生成"

        async def runner():
            s = StreamingLLM(llm, chunk_size=4)
            full = []
            async for chunk in s.stream(prompt="什么是 RAG?"):
                full.append(chunk.content)
                if chunk.finished:
                    break
            return "".join(full)

        result = asyncio.run(runner())
        assert result == "RAG 是检索增强生成"