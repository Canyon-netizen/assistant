"""app.i18n - 国际化功能模块。

提供：
- 语言检测 + 切换（locale_manager.py）
- 翻译资源加载（translation_loader.py）
- 缺失翻译 fallback（fallback.py）
- 日期/数字/货币格式化（format.py）
- 复数形式处理（plural.py）
- API 错误消息翻译（route_translator.py）
- 前端 HTML 翻译（ui_translator.py）

所有模块遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from app.i18n.locale_manager import LocaleManager
from app.i18n.translation_loader import TranslationLoader
from app.i18n.fallback import FallbackChain
from app.i18n.format import Formatter
from app.i18n.plural import PluralHandler
from app.i18n.route_translator import RouteTranslator
from app.i18n.ui_translator import UITranslator

__all__ = [
    "LocaleManager",
    "TranslationLoader",
    "FallbackChain",
    "Formatter",
    "PluralHandler",
    "RouteTranslator",
    "UITranslator",
]
