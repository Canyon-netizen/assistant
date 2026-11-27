"""tests/a10/test_i18n.py - A10 国际化功能测试。

包含 12 个测试用例，覆盖：
- 语言检测
- 翻译加载
- Fallback 链
- 日期/数字/货币格式化
- 复数形式处理
- API 错误翻译
- UI 翻译
"""

import pytest
import sys
import json
from pathlib import Path

# 添加项目根到 path
APP_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP_ROOT))


class TestLocaleManager:
    """语言检测测试。"""

    def test_locale_manager_config(self):
        """测试语言管理器配置。"""
        from app.i18n.locale_manager import LocaleManager, LocaleConfig

        config = LocaleConfig()
        assert "zh-CN" in config.supported
        assert "en-US" in config.supported

    def test_locale_manager_init(self):
        """测试语言管理器初始化。"""
        from app.i18n.locale_manager import LocaleManager

        lm = LocaleManager()
        assert lm.get_supported() == ["zh-CN", "en-US", "ja-JP", "es-ES"]

    def test_is_supported(self):
        """测试语言支持检查。"""
        from app.i18n.locale_manager import LocaleManager

        lm = LocaleManager()
        assert lm.is_supported("zh-CN") is True
        assert lm.is_supported("en-US") is True
        assert lm.is_supported("fr-FR") is False

    def test_resolve_locale(self):
        """测试语言解析。"""
        from app.i18n.locale_manager import LocaleManager

        lm = LocaleManager()
        # 用户未选择，跟随系统
        result = lm.resolve_locale(None, True)
        assert result in ["zh-CN", "en-US"]

        # 用户已选择，不跟随系统
        result = lm.resolve_locale("en-US", False)
        assert result == "en-US"


class TestTranslationLoader:
    """翻译加载测试。"""

    def test_loader_init(self):
        """测试翻译加载器初始化。"""
        from app.i18n.translation_loader import TranslationLoader

        loader = TranslationLoader()
        assert loader.get_config() is not None

    def test_get_nested(self):
        """测试嵌套键获取。"""
        from app.i18n.translation_loader import TranslationLoader

        loader = TranslationLoader()
        data = {"a": {"b": "value"}}
        assert loader._get_nested(data, "a.b") == "value"
        assert loader._get_nested(data, "a.c") is None

    def test_flatten_keys(self):
        """测试键扁平化。"""
        from app.i18n.translation_loader import TranslationLoader

        loader = TranslationLoader()
        data = {"a": "1", "b": {"c": "2"}}
        keys = loader._flatten_keys(data)
        assert "a" in keys
        assert "b.c" in keys


class TestFallback:
    """Fallback 测试。"""

    def test_fallback_chain(self):
        """测试 fallback 链。"""
        from app.i18n.fallback import FallbackChain

        fb = FallbackChain()
        chain = fb.get_fallback_chain()
        assert "en-US" in chain

    def test_resolve(self):
        """测试翻译解析。"""
        from app.i18n.fallback import FallbackChain

        fb = FallbackChain()

        def get_trans(locale, key):
            translations = {
                "zh-CN": {"hello": "你好"},
                "en-US": {"hello": "Hello"}
            }
            return translations.get(locale, {}).get(key)

        # 当前语言有翻译
        result = fb.resolve("hello", "zh-CN", get_trans)
        assert result == "你好"

        # 当前语言无翻译，fallback 到 en-US
        result = fb.resolve("hello", "ja-JP", get_trans)
        assert result == "Hello"


class TestFormatter:
    """格式化测试。"""

    def test_formatter_init(self):
        """测试格式化器初始化。"""
        from app.i18n.format import Formatter

        f = Formatter()
        assert f.get_locale() == "zh-CN"

    def test_format_date_zh(self):
        """测试中文日期格式。"""
        from app.i18n.format import Formatter
        from datetime import datetime

        f = Formatter()
        f.set_locale("zh-CN")
        dt = datetime(2026, 9, 25, 10, 30)
        result = f.format_date(dt)
        assert "2026" in result
        assert "9" in result or "09" in result

    def test_format_date_en(self):
        """测试英文日期格式。"""
        from app.i18n.format import Formatter
        from datetime import datetime

        f = Formatter()
        f.set_locale("en-US")
        dt = datetime(2026, 9, 25, 10, 30)
        result = f.format_date(dt)
        assert "2026" in result

    def test_format_number(self):
        """测试数字格式化。"""
        from app.i18n.format import Formatter

        f = Formatter()
        f.set_locale("en-US")
        assert f.format_number(1234567) == "1,234,567"

    def test_format_currency(self):
        """测试货币格式化。"""
        from app.i18n.format import Formatter

        f = Formatter()
        f.set_locale("zh-CN")
        result = f.format_currency(99.9, "CNY")
        assert "¥" in result

    def test_format_percent(self):
        """测试百分比格式化。"""
        from app.i18n.format import Formatter

        f = Formatter()
        result = f.format_percent(0.5)
        assert "50" in result


class TestPlural:
    """复数测试。"""

    def test_plural_handler_init(self):
        """测试复数处理器初始化。"""
        from app.i18n.plural import PluralHandler

        p = PluralHandler()
        assert p.get_locale() == "zh-CN"

    def test_chinese_no_plural(self):
        """测试中文无复数。"""
        from app.i18n.plural import PluralHandler

        p = PluralHandler()
        p.set_locale("zh-CN")
        assert p.get_plural_form(1) == "other"
        assert p.get_plural_form(100) == "other"

    def test_english_plural(self):
        """测试英语复数。"""
        from app.i18n.plural import PluralHandler

        p = PluralHandler()
        p.set_locale("en-US")
        assert p.get_plural_form(1) == "one"
        assert p.get_plural_form(2) == "other"

    def test_choose(self):
        """测试单复数选择。"""
        from app.i18n.plural import PluralHandler

        p = PluralHandler()
        p.set_locale("en-US")
        assert p.choose(1, "1 file", "n files") == "1 file"
        assert p.choose(5, "1 file", "n files") == "n files"


class TestRouteTranslator:
    """API 路由翻译测试。"""

    def test_route_translator_init(self):
        """测试路由翻译器初始化。"""
        from app.i18n.route_translator import RouteTranslator

        rt = RouteTranslator()
        assert rt.get_locale() == "en-US"

    def test_translate_error(self):
        """测试错误翻译。"""
        from app.i18n.route_translator import RouteTranslator

        rt = RouteTranslator()
        rt.set_locale("zh-CN")
        result = rt.translate("error.400")
        assert result is not None

    def test_translate_with_vars(self):
        """测试带变量的翻译。"""
        from app.i18n.route_translator import RouteTranslator

        rt = RouteTranslator()
        # 注册一个带变量的翻译
        rt.register_messages("en-US", {
            "error.404": "Resource {resource} not found"
        })
        result = rt.translate("error.404", resource="session")
        assert "session" in result


class TestUITranslator:
    """UI 翻译测试。"""

    def test_ui_translator_init(self):
        """测试 UI 翻译器初始化。"""
        from app.i18n.ui_translator import UITranslator

        ui = UITranslator()
        assert ui.get_locale() == "zh-CN"

    def test_t_function(self):
        """测试 t() 函数。"""
        from app.i18n.ui_translator import UITranslator

        ui = UITranslator()
        ui.set_messages({
            "chat.send": "发送",
            "chat.placeholder": "输入消息"
        })

        assert ui.t("chat.send") == "发送"
        assert ui.t("chat.placeholder") == "输入消息"
        assert ui.t("missing.key") == "missing.key"  # 返回 key

    def test_t_with_vars(self):
        """测试带变量的 t()。"""
        from app.i18n.ui_translator import UITranslator

        ui = UITranslator()
        ui.set_messages({
            "welcome": "欢迎 {name}"
        })

        result = ui.t("welcome", {"name": "Rui"})
        assert result == "欢迎 Rui"

    def test_generate_js(self):
        """测试 JS 生成。"""
        from app.i18n.ui_translator import UITranslator

        ui = UITranslator()
        js = ui.generate_js()
        assert "I18N" in js
        assert "t(" in js
        assert "setLocale" in js
