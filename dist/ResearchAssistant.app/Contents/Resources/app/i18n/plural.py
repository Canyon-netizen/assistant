"""复数形式处理模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class PluralConfig:
    """复数配置。"""
    locale: str = "zh-CN"


class PluralHandler:
    """复数形式处理器。

    提供：
    - 中文复数处理（无复数）
    - 英语复数处理（one/other）
    - 日语复数处理
    - 西班牙语复数处理
    """

    # 复数规则定义
    PLURAL_RULES = {
        "zh": lambda n: "other",  # 中文无复数
        "ja": lambda n: "other",  # 日语无复数
        "en": lambda n: "one" if n == 1 else "other",  # 英语
        "es": lambda n: "one" if n == 1 else "other",  # 西班牙语
    }

    def __init__(self, config: Optional[PluralConfig] = None):
        self._config = config or PluralConfig()
        self._locale = self._config.locale

    def set_locale(self, locale: str) -> None:
        """设置语言。"""
        self._locale = locale

    def get_locale(self) -> str:
        """获取当前语言。"""
        return self._locale

    def get_plural_form(self, n: int) -> str:
        """获取复数形式。

        Args:
            n: 数量

        Returns:
            复数形式标识（one/other）
        """
        # 获取语言前缀
        prefix = self._locale.split("-")[0].split("_")[0]

        # 获取复数规则
        rule = self.PLURAL_RULES.get(prefix, self.PLURAL_RULES["en"])
        return rule(n)

    def select(self, n: int, forms: Dict[str, str]) -> str:
        """选择复数形式。

        Args:
            n: 数量
            forms: 复数字典，如 {"one": "1 file", "other": "{n} files"}

        Returns:
            选中的形式
        """
        form = self.get_plural_form(n)
        return forms.get(form, forms.get("other", str(n)))

    def format(self, n: int, template: str) -> str:
        """格式化带复数的字符串。

        Args:
            n: 数量
            template: 模板，使用 {n} 占位数量

        Returns:
            格式化后的字符串
        """
        return template.replace("{n}", str(n))

    def choose(self, n: int, one: str, other: str) -> str:
        """选择单数或复数形式。

        Args:
            n: 数量
            one: 单数形式
            other: 复数形式

        Returns:
            选中的形式
        """
        form = self.get_plural_form(n)
        return one if form == "one" else other

    def has_plural(self) -> bool:
        """检查当前语言是否有复数形式。"""
        prefix = self._locale.split("-")[0].split("_")[0]
        return prefix not in ("zh", "ja", "ko")


class PluralTranslation:
    """复数翻译助手。

    用于处理需要复数形式的翻译键。
    """

    def __init__(self, handler: Optional[PluralHandler] = None):
        self._handler = handler or PluralHandler()

    def translate(
        self,
        n: int,
        key_one: str,
        key_other: str,
        get_translation_fn
    ) -> str:
        """翻译复数形式。

        Args:
            n: 数量
            key_one: 单数翻译键
            key_other: 复数翻译键
            get_translation_fn: 获取翻译的函数 (key) -> str

        Returns:
            翻译后的字符串
        """
        form = self._handler.get_plural_form(n)
        key = key_one if form == "one" else key_other
        template = get_translation_fn(key)

        if not template:
            # 回退到 key_other
            template = get_translation_fn(key_other)

        if template:
            return self._handler.format(n, template)

        # 无翻译时返回数量
        return str(n)
