"""Locale Manager 测试。

验证 locale 检测 + 切换（zh-CN, en-US, ja-JP, es-ES）。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
import os
from app.i18n.locale_manager import LocaleManager, LocaleConfig, SUPPORTED_LOCALES, FALLBACK_LOCALE


def test_supported_locales():
    """测试支持的语言列表。"""
    assert "zh-CN" in SUPPORTED_LOCALES
    assert "en-US" in SUPPORTED_LOCALES
    assert "ja-JP" in SUPPORTED_LOCALES
    assert "es-ES" in SUPPORTED_LOCALES


def test_fallback_locale():
    """测试默认语言。"""
    assert FALLBACK_LOCALE == "en-US"


def test_locale_manager_init():
    """测试 LocaleManager 初始化。"""
    manager = LocaleManager()
    assert manager is not None
    assert manager.get_config() is not None


def test_locale_config():
    """测试 LocaleConfig。"""
    config = LocaleConfig()
    assert "zh-CN" in config.supported
    assert "en-US" in config.supported
    assert config.fallback == "en-US"
    assert config.follow_system is True


def test_is_supported():
    """测试语言支持检查。"""
    manager = LocaleManager()

    assert manager.is_supported("zh-CN") is True
    assert manager.is_supported("en-US") is True
    assert manager.is_supported("ja-JP") is True
    assert manager.is_supported("es-ES") is True
    assert manager.is_supported("fr-FR") is False
    assert manager.is_supported("invalid") is False


def test_normalize_locale():
    """测试语言标准化。"""
    manager = LocaleManager()

    assert manager._normalize_locale("zh_CN") == "zh-CN"
    assert manager._normalize_locale("zh-cn") == "zh-CN"
    assert manager._normalize_locale("en_US") == "en-US"
    assert manager._normalize_locale("en-us") == "en-US"
    assert manager._normalize_locale("ja_JP") == "ja-JP"
    assert manager._normalize_locale("ja-jp") == "ja-JP"


def test_resolve_locale_with_user_choice():
    """测试用户选择语言。"""
    manager = LocaleManager()

    # 用户选择中文，不跟随系统
    result = manager.resolve_locale("zh-CN", follow_system=False)
    assert result == "zh-CN"

    # 用户选择不支持的语言，降级到 fallback
    result = manager.resolve_locale("fr-FR", follow_system=False)
    assert result == "en-US"


def test_resolve_locale_follow_system():
    """测试跟随系统语言。"""
    manager = LocaleManager()

    # 跟随系统（会检测实际系统语言或降级）
    result = manager.resolve_locale(None, follow_system=True)
    assert result in manager.get_supported()


def test_get_default_locale():
    """测试获取默认语言。"""
    manager = LocaleManager()
    assert manager.get_default_locale() == "en-US"


def test_get_supported():
    """测试获取支持的语言列表。"""
    manager = LocaleManager()
    supported = manager.get_supported()
    assert "zh-CN" in supported
    assert "en-US" in supported
    assert "ja-JP" in supported
    assert "es-ES" in supported
