"""core.contracts — 各层接口契约（Protocol）。

目的：让"依赖接口而非实现"。新 skill / 新检索器 / 新 LLM 只要满足协议即可接入。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class LLMLike(Protocol):
    """LLM 客户端契约（OpenAI 兼容）。"""
    model: str

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        ...


@runtime_checkable
class RegistryLike(Protocol):
    """Skill 注册表契约。"""
    def get(self, name: str) -> Optional[Any]:
        ...

    def list(self) -> List[Any]:
        ...

    def call(self, name: str, **kwargs: Any) -> Any:
        ...


@runtime_checkable
class RouterLike(Protocol):
    """技能路由契约。"""
    def plan(self, user_query: str) -> Dict[str, Any]:
        ...


@runtime_checkable
class MemoryLike(Protocol):
    """三层记忆契约。"""
    def remember(self, key: str, value: Any) -> None:
        ...

    def recall(self, key: str, default: Any = None) -> Any:
        ...


@runtime_checkable
class RetrieverLike(Protocol):
    """检索器契约：query → 相关块列表。"""
    def retrieve(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        ...
