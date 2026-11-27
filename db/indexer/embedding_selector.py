"""Embedding 模型选型（G2）：自动选择 bge-small / m3e-small 等。

根据硬件/语言场景自动选择最优 embedding：
- 英文为主 → nomic-embed-text
- 中英混合 → bge-m3
- 轻量快速 → bge-small
- 中文为主 → m3e-small
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Tuple


class EmbeddingModel(str, Enum):
    BGE_M3 = "bge-m3"
    BGE_SMALL = "bge-small"
    NOMIC_EMBED = "nomic-embed-text"
    M3E_SMALL = "m3e-small"
    QWEN_EMBED = "qwen3-embedding:4b"


@dataclass
class EmbeddingConfig:
    model: str
    dim: int
    max_tokens: int
    description: str


# 模型配置表
EMBEDDING_CONFIGS: Dict[str, EmbeddingConfig] = {
    "bge-m3": EmbeddingConfig(
        model="bge-m3", dim=1024, max_tokens=8192,
        description="多语言最强之一，支持中英混检"
    ),
    "bge-small": EmbeddingConfig(
        model="bge-small", dim=384, max_tokens=512,
        description="轻量快速，适合资源受限场景"
    ),
    "nomic-embed-text": EmbeddingConfig(
        model="nomic-embed-text", dim=768, max_tokens=8192,
        description="轻量，英文强"
    ),
    "m3e-small": EmbeddingConfig(
        model="m3e-small", dim=512, max_tokens=512,
        description="中文为主场景"
    ),
    "qwen3-embedding:4b": EmbeddingConfig(
        model="qwen3-embedding:4b", dim=2560, max_tokens=8192,
        description="Qwen 家族，中文强"
    ),
}


def select_embedding_model(
    language: str = "auto",
    prioritize_speed: bool = False,
    prioritize_accuracy: bool = False,
) -> Tuple[str, EmbeddingConfig]:
    """自动选择最优 embedding 模型。

    Args:
        language: 语言场景（"en"/"zh"/"mixed"/"auto"）
        prioritize_speed: 优先速度
        prioritize_accuracy: 优先准确率

    Returns:
        (model_name, config)
    """
    if language == "auto":
        # 检测系统语言环境或默认混合
        language = os.environ.get("APP_LANGUAGE", "mixed")

    # 速度优先 → 小模型
    if prioritize_speed:
        if language == "en":
            return "nomic-embed-text", EMBEDDING_CONFIGS["nomic-embed-text"]
        return "bge-small", EMBEDDING_CONFIGS["bge-small"]

    # 准确率优先 → 大模型
    if prioritize_accuracy or language == "mixed":
        return "bge-m3", EMBEDDING_CONFIGS["bge-m3"]

    # 中文场景
    if language == "zh":
        return "m3e-small", EMBEDDING_CONFIGS["m3e-small"]

    # 英文场景
    if language == "en":
        return "nomic-embed-text", EMBEDDING_CONFIGS["nomic-embed-text"]

    # 默认返回 bge-m3
    return "bge-m3", EMBEDDING_CONFIGS["bge-m3"]


def get_embedding_config(model: str) -> Optional[EmbeddingConfig]:
    """获取模型配置。"""
    return EMBEDDING_CONFIGS.get(model)


def list_available_models() -> List[str]:
    """列出所有支持的模型。"""
    return list(EMBEDDING_CONFIGS.keys())


def get_default_model() -> str:
    """获取默认模型（环境变量优先）。"""
    return os.environ.get("EMBEDDING_MODEL", "bge-m3")


if __name__ == "__main__":
    print("支持的 embedding 模型:")
    for name, config in EMBEDDING_CONFIGS.items():
        print(f"  {name}: dim={config.dim}, {config.description}")

    print("\n自动选择示例:")
    for lang in ["en", "zh", "mixed"]:
        model, cfg = select_embedding_model(language=lang)
        print(f"  {lang} → {model} (dim={cfg.dim})")
