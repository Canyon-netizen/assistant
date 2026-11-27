"""core.config — 统一配置：默认值 + 环境变量 + 运行时覆盖。

优先级：运行时 set() > 环境变量 > 默认值。
"""
from __future__ import annotations

import os
from typing import Any, Dict

DEFAULTS: Dict[str, Any] = {
    # LLM
    "llm_base_url": "",            # 空 = 不启用 LLM（规则模式）
    "llm_api_key": "",
    "llm_model": "",
    "ollama_model": "qwen3:8b",
    # 路径
    # ⚠ papers_db 已**不再有人读**（2026-10-01 全量核对 grep 确认）。
    #   core/app.py 当初用 self.root / config["papers_db"]，
    #   而 self.root 是**只读资源根** —— 打包后指向 .app 包内，
    #   那里没有也不该有论文库，于是 /search 恒为 no_index。
    #   改走 core.paths.data_path("papers.db") 之后这个键就成了孤儿。
    #   保留它只为兼容用户已有的 config.json；
    #   **不要再拿它当论文库路径** —— 它不认 ASSISTANT_DATA_DIR。
    "papers_db": "memory_store/papers.db",   # 遗留值，未被使用
    "papers_dir": "workspace/papers",
    "memory_root": "memory_store",
    # 检索
    "embed_model": "bge-m3",
    "retrieval_top_k": 5,
    # UI / 用户
    "theme": "system",
    "accent_color": "blue",
    "user_id": "default",
    "profile": "default",
}

ENV_MAP = {
    "llm_base_url": "LLM_BASE_URL",
    "llm_api_key": "LLM_API_KEY",
    "llm_model": "LLM_MODEL",
    "theme": "THEME",
    "accent_color": "ACCENT_COLOR",
    # ⚠ 2026-10-04 补：`embed_model` 以前**不在表里**，于是这个键只能靠
    #   `Config(overrides=...)` 在代码里改，环境变量设不了 ——
    #   而它旁边每一个键都能用环境变量设。这是「配了却只有一个入口能改」。
    "embed_model": "EMBED_MODEL",
}


class Config:
    """dict 风格配置（组件间共享同一实例）。"""

    def __init__(self, overrides: Dict[str, Any] | None = None):
        self._data: Dict[str, Any] = dict(DEFAULTS)
        # 环境变量层
        for key, env in ENV_MAP.items():
            val = os.environ.get(env)
            if val:
                self._data[key] = val
        # 运行时覆盖层
        if overrides:
            self._data.update({k: v for k, v in overrides.items() if v is not None})

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value

    def update(self, values: Dict[str, Any]) -> None:
        self._data.update({k: v for k, v in values.items() if v is not None})

    def as_dict(self) -> Dict[str, Any]:
        return dict(self._data)

    def llm_enabled(self) -> bool:
        return bool(self._data.get("llm_base_url"))
