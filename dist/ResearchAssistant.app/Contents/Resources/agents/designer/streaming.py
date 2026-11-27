"""agents.designer.streaming — 流式 LLM 输出 (C-045-1)。"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable, Dict, List, Optional, Union


@dataclass
class StreamChunk:
    content: str
    index: int
    finished: bool = False
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, object]:
        return {"content": self.content, "index": self.index, "finished": self.finished}


class StreamingLLM:
    """包装 LLM 提供流式输出。

    用法:
        stream = StreamingLLM(llm_call)
        async for chunk in stream.stream("什么是 RAG?"):
            print(chunk.content, end="")
    """

    def __init__(
        self,
        llm_call: Callable[[str], Union[str, Awaitable[str]]],
        chunk_size: int = 10,
        chunk_delay_ms: float = 0.0,
    ) -> None:
        self.llm_call = llm_call
        self.chunk_size = max(1, chunk_size)
        self.chunk_delay_ms = max(0.0, chunk_delay_ms)

    async def stream(self, prompt: str) -> AsyncIterator[StreamChunk]:
        result = self.llm_call(prompt)
        if asyncio.iscoroutine(result):
            result = await result
        text = str(result)
        idx = 0
        for i in range(0, len(text), self.chunk_size):
            chunk_text = text[i:i + self.chunk_size]
            idx += 1
            yield StreamChunk(content=chunk_text, index=idx)
            if self.chunk_delay_ms > 0:
                await asyncio.sleep(self.chunk_delay_ms / 1000)
        yield StreamChunk(content="", index=idx + 1, finished=True)

    async def collect(self, prompt: str) -> str:
        chunks: List[str] = []
        async for chunk in self.stream(prompt):
            chunks.append(chunk.content)
        return "".join(chunks)

    async def collect_with_events(self, prompt: str, on_chunk: Optional[Callable[[StreamChunk], Awaitable[None] | None]] = None) -> str:
        chunks: List[str] = []
        async for chunk in self.stream(prompt):
            chunks.append(chunk.content)
            if on_chunk is not None:
                r = on_chunk(chunk)
                if asyncio.iscoroutine(r):
                    await r
        return "".join(chunks)