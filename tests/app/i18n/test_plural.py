"""Plural 测试。

验证复数处理（zh vs en）。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from app.i18n.plural import PluralHandler, PluralConfig, PluralTranslation


def test_plural_config():
    """测试 PluralConfig。"""
    config = PluralConfig()
    assert config.locale == "zh-CN"


def test_plural_handler_init():
    """测试 PluralHandler 初始化。"""
    handler = PluralHandler()
    assert handler is not None
    assert handler.get_locale() == "zh-CN"


def test_set_locale():
    """测试设置语言。"""
    handler = PluralHandler()
    handler.set_locale("en-US")
    assert handler.get_locale() == "en-US"


def test_zh_no_plural():
    """测试中文无复数形式。"""
    handler = PluralHandler(PluralConfig(locale="zh-CN"))

    # 中文全部返回 "other"（无复数）
    assert handler.get_plural_form(0) == "other"
    assert handler.get_plural_form(1) == "other"
    assert handler.get_plural_form(2) == "other"
    assert handler.get_plural_form(100) == "other"


def test_ja_no_plural():
    """测试日语无复数形式。"""
    handler = PluralHandler(PluralConfig(locale="ja-JP"))

    # 日语全部返回 "other"（无复数）
    assert handler.get_plural_form(1) == "other"
    assert handler.get_plural_form(2) == "other"


def test_en_plural_one():
    """测试英语单数形式。"""
    handler = PluralHandler(PluralConfig(locale="en-US"))

    assert handler.get_plural_form(1) == "one"
    assert handler.get_plural_form(0) == "other"
    assert handler.get_plural_form(2) == "other"


def test_es_plural_one():
    """测试西班牙语单数形式。"""
    handler = PluralHandler(PluralConfig(locale="es-ES"))

    assert handler.get_plural_form(1) == "one"
    assert handler.get_plural_form(0) == "other"
    assert handler.get_plural_form(2) == "other"


def test_select_zh():
    """测试中文复数选择。"""
    handler = PluralHandler(PluralConfig(locale="zh-CN"))

    forms = {"one": "1个文件", "other": "{n}个文件"}

    # 中文无单复数区别
    assert handler.select(1, forms) == "{n}个文件"
    assert handler.select(5, forms) == "{n}个文件"


def test_select_en():
    """测试英语复数选择。"""
    handler = PluralHandler(PluralConfig(locale="en-US"))

    forms = {"one": "1 file", "other": "{n} files"}

    assert handler.select(1, forms) == "1 file"
    assert handler.select(5, forms) == "{n} files"


def test_format():
    """测试格式化。"""
    handler = PluralHandler()

    result = handler.format(5, "{n} files")
    assert result == "5 files"


def test_choose():
    """测试 choose 方法。"""
    handler = PluralHandler(PluralConfig(locale="en-US"))

    result = handler.choose(1, "1 file", "{n} files")
    assert result == "1 file"

    result = handler.choose(5, "1 file", "{n} files")
    assert result == "{n} files"


def test_choose_zh():
    """测试中文 choose。"""
    handler = PluralHandler(PluralConfig(locale="zh-CN"))

    result = handler.choose(1, "1个文件", "{n}个文件")
    assert result == "{n}个文件"  # 中文无单复数


def test_has_plural():
    """测试 has_plural 方法。"""
    zh_handler = PluralHandler(PluralConfig(locale="zh-CN"))
    assert zh_handler.has_plural() is False

    en_handler = PluralHandler(PluralConfig(locale="en-US"))
    assert en_handler.has_plural() is True

    ja_handler = PluralHandler(PluralConfig(locale="ja-JP"))
    assert ja_handler.has_plural() is False


def test_plural_translation():
    """测试 PluralTranslation。"""
    # 使用英文 locale 的 handler 来正确处理复数
    handler = PluralHandler(PluralConfig(locale="en-US"))
    pt = PluralTranslation(handler)

    def get_trans(key):
        translations = {
            "file.one": "1 file",
            "file.other": "{n} files",
            "item.one": "1 item",
            "item.other": "{n} items",
        }
        return translations.get(key)

    # 单数
    result = pt.translate(1, "file.one", "file.other", get_trans)
    assert result == "1 file"

    # 复数
    result = pt.translate(5, "file.one", "file.other", get_trans)
    assert result == "5 files"


def test_plural_translation_no_translation():
    """测试无翻译时的回退。"""
    pt = PluralTranslation()

    def get_trans(key):
        return None

    result = pt.translate(5, "file.one", "file.other", get_trans)
    assert result == "5"  # 返回数量
