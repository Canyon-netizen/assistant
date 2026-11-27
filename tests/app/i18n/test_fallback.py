"""Fallback 测试。

验证缺失翻译时回退到默认语言。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from app.i18n.fallback import FallbackChain, FallbackConfig, TranslationResolver


def test_fallback_config():
    """测试 FallbackConfig。"""
    config = FallbackConfig()
    assert config.fallback_chain == ["en-US"]
    assert config.show_key_on_missing is True


def test_fallback_chain_init():
    """测试 FallbackChain 初始化。"""
    chain = FallbackChain()
    assert chain is not None
    assert chain.get_fallback_chain() == ["en-US"]


def test_set_fallback_chain():
    """测试设置 fallback 链。"""
    chain = FallbackChain()
    chain.set_fallback_chain(["zh-CN", "en-US"])
    assert chain.get_fallback_chain() == ["zh-CN", "en-US"]


def test_resolve_direct_hit():
    """测试直接命中翻译。"""
    chain = FallbackChain()

    # 模拟翻译函数
    def get_trans(locale, key):
        translations = {
            "zh-CN": {"greeting": "你好"},
            "en-US": {"greeting": "Hello"},
        }
        return translations.get(locale, {}).get(key)

    # 直接命中
    result = chain.resolve("greeting", "zh-CN", get_trans)
    assert result == "你好"


def test_resolve_with_fallback():
    """测试通过 fallback 命中。"""
    chain = FallbackChain(FallbackConfig(fallback_chain=["en-US"]))

    def get_trans(locale, key):
        translations = {
            "en-US": {"greeting": "Hello"},
        }
        return translations.get(locale, {}).get(key)

    # 中文没有，回退到英文
    result = chain.resolve("greeting", "zh-CN", get_trans)
    assert result == "Hello"


def test_resolve_missing_key():
    """测试缺失键返回 key 本身。"""
    chain = FallbackChain(FallbackConfig(show_key_on_missing=True))

    def get_trans(locale, key):
        return None  # 没有翻译

    result = chain.resolve("missing.key", "zh-CN", get_trans)
    assert result == "missing.key"


def test_resolve_no_show_key():
    """测试不显示 key 时返回空字符串。"""
    chain = FallbackChain(FallbackConfig(show_key_on_missing=False))

    def get_trans(locale, key):
        return None

    result = chain.resolve("missing.key", "zh-CN", get_trans)
    assert result == ""


def test_resolve_with_vars():
    """测试带变量的翻译。"""
    chain = FallbackChain()

    def get_trans(locale, key):
        translations = {
            "zh-CN": {"welcome": "欢迎 {name}"},
            "en-US": {"welcome": "Welcome {name}"},
        }
        return translations.get(locale, {}).get(key)

    result = chain.get_with_vars("welcome", "zh-CN", get_trans, {"name": "张三"})
    assert result == "欢迎 张三"


def test_translation_resolver():
    """测试 TranslationResolver。"""
    resolver = TranslationResolver()

    def get_trans(locale, key):
        translations = {
            "zh-CN": {"hello": "你好"},
            "en-US": {"hello": "Hello"},
        }
        return translations.get(locale, {}).get(key)

    assert resolver.resolve("hello", "zh-CN", get_trans) == "你好"
    assert resolver.resolve("hello", "en-US", get_trans) == "Hello"


def test_resolver_with_vars():
    """测试 TranslationResolver 带变量。"""
    resolver = TranslationResolver()

    def get_trans(locale, key):
        translations = {
            "zh-CN": {"items": "共 {n} 项"},
            "en-US": {"items": "{n} items"},
        }
        return translations.get(locale, {}).get(key)

    result = resolver.resolve_with_vars("items", "zh-CN", get_trans, {"n": 5})
    assert result == "共 5 项"
