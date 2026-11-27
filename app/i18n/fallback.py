"""缺失翻译 fallback 模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any


@dataclass
class FallbackConfig:
    """Fallback 配置。"""
    fallback_chain: List[str] = field(default_factory=lambda: ["en-US"])
    show_key_on_missing: bool = True  # 缺词时显示 key


class FallbackChain:
    """翻译 fallback 链管理器。

    提供：
    - 缺失翻译时按链回退
    - 缺词时显示 key（便于发现）
    """

    def __init__(self, config: Optional[FallbackConfig] = None):
        self._config = config or FallbackConfig()

    def get_config(self) -> FallbackConfig:
        """获取配置。"""
        return self._config

    def set_fallback_chain(self, chain: List[str]) -> None:
        """设置 fallback 链。"""
        if chain:
            self._config.fallback_chain = chain

    def get_fallback_chain(self) -> List[str]:
        """获取 fallback 链。"""
        return list(self._config.fallback_chain)

    def resolve(self, key: str, locale: str, get_translation_fn) -> str:
        """解析翻译值。

        按 fallback 链依次尝试，直到找到翻译或用尽。

        Args:
            key: 翻译键
            locale: 当前语言
            get_translation_fn: 获取翻译的函数 (locale, key) -> Optional[str]

        Returns:
            翻译值或 fallback
        """
        # 首先尝试当前语言
        result = get_translation_fn(locale, key)
        if result:
            return result

        # 然后按 fallback 链尝试
        for fallback_locale in self._config.fallback_chain:
            if fallback_locale == locale:
                continue
            result = get_translation_fn(fallback_locale, key)
            if result:
                return result

        # 都找不到时的处理
        if self._config.show_key_on_missing:
            return key  # 显示 key 便于发现缺失
        return ""

    def get_with_vars(self, key: str, locale: str, get_translation_fn, vars: Dict[str, Any]) -> str:
        """获取翻译并替换变量。

        Args:
            key: 翻译键
            locale: 当前语言
            get_translation_fn: 获取翻译的函数
            vars: 变量字典

        Returns:
            替换后的翻译
        """
        template = self.resolve(key, locale, get_translation_fn)
        if not template:
            return ""

        # 替换 {var} 格式的变量
        for name, value in vars.items():
            placeholder = f"{{{name}}}"
            template = template.replace(placeholder, str(value))

        return template


class TranslationResolver:
    """翻译解析器（组合 FallbackChain 和 TranslationLoader）。"""

    def __init__(self, fallback_chain: Optional[FallbackChain] = None):
        self._fallback = fallback_chain or FallbackChain()

    def set_fallback(self, fallback: FallbackChain) -> None:
        """设置 fallback 链。"""
        self._fallback = fallback

    def resolve(self, key: str, locale: str, get_translation_fn) -> str:
        """解析翻译（带 fallback）。"""
        return self._fallback.resolve(key, locale, get_translation_fn)

    def resolve_with_vars(self, key: str, locale: str, get_translation_fn, vars: Dict[str, Any]) -> str:
        """解析翻译并替换变量。"""
        return self._fallback.get_with_vars(key, locale, get_translation_fn, vars)
