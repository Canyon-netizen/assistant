"""语言检测 + 切换模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

import os
import sys
import subprocess
import locale as pylocale
from dataclasses import dataclass, field
from typing import Optional, List
import logging
logger = logging.getLogger(__name__)


SUPPORTED_LOCALES = ["zh-CN", "en-US", "ja-JP", "es-ES"]
FALLBACK_LOCALE = "en-US"


@dataclass
class LocaleConfig:
    """语言配置。"""
    supported: List[str] = field(default_factory=lambda: SUPPORTED_LOCALES)
    fallback: str = FALLBACK_LOCALE
    follow_system: bool = True


class LocaleManager:
    """语言管理器。

    提供：
    - 操作系统语言检测
    - 用户语言偏好管理
    - 语言切换
    """

    def __init__(self, config: Optional[LocaleConfig] = None):
        self._config = config or LocaleConfig()

    def get_config(self) -> LocaleConfig:
        """获取配置。"""
        return self._config

    def detect_os_locale(self) -> str:
        """检测操作系统语言。

        优先级：
        1. LC_ALL/LC_MESSAGES/LANG 环境变量
        2. macOS: AppleLanguages
        3. Windows: GetUserDefaultUILanguage
        4. 通用兜底
        """
        # 1. 环境变量
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            val = os.environ.get(var, "")
            if val and val not in ("C", "POSIX"):
                return self._normalize_locale(val)

        # 2. macOS
        if sys.platform == "darwin":
            try:
                out = subprocess.run(
                    ["defaults", "read", "-g", "AppleLanguages"],
                    capture_output=True, text=True, timeout=2,
                ).stdout
                for line in out.splitlines():
                    line = line.strip().strip('",')
                    if line and not line.startswith("(") and not line.endswith(")"):
                        return self._normalize_locale(line)
            except Exception as _exc:
                logger.debug("Ignored error in app/i18n/locale_manager.py:71: %s", _exc)

        # 3. Windows
        if sys.platform == "win32":
            try:
                import ctypes
                lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
                return pylocale.windows_locale.get(lang_id, FALLBACK_LOCALE)
            except Exception as _exc:
                logger.debug("Ignored error in app/i18n/locale_manager.py:80: %s", _exc)

        # 4. 通用兜底
        try:
            detected = pylocale.getlocale()[0]
            if detected:
                return self._normalize_locale(detected)
        except Exception as _exc:
            logger.debug("Ignored error in app/i18n/locale_manager.py:88: %s", _exc)

        return FALLBACK_LOCALE

    def _normalize_locale(self, raw: str) -> str:
        """标准化语言标识。"""
        normalized = raw.replace("_", "-").lower()
        # 映射到支持的语言
        if normalized.startswith("zh"):
            return "zh-CN"
        if normalized.startswith("en"):
            return "en-US"
        if normalized.startswith("ja"):
            return "ja-JP"
        if normalized.startswith("es"):
            return "es-ES"
        # 不支持的语言返回 fallback
        return self._config.fallback

    def is_supported(self, locale: str) -> bool:
        """检查语言是否支持。"""
        return locale in self._config.supported

    def resolve_locale(self, user_locale: Optional[str], follow_system: bool) -> str:
        """解析最终语言。

        优先级：用户选择 > 系统检测 > fallback
        """
        # 用户已选择且不跟随系统
        if user_locale and not follow_system:
            return user_locale if self.is_supported(user_locale) else self._config.fallback

        # 跟随系统或无用户选择
        detected = self.detect_os_locale()
        return detected if self.is_supported(detected) else self._config.fallback

    def get_default_locale(self) -> str:
        """获取默认语言。"""
        return self._config.fallback

    def get_supported(self) -> List[str]:
        """获取支持的语言列表。"""
        return list(self._config.supported)
