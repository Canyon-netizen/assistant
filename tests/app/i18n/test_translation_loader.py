"""Translation Loader 测试。

验证从 JSON 加载翻译。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
import json
import tempfile
from pathlib import Path
from app.i18n.translation_loader import TranslationLoader, LoaderConfig


@pytest.fixture
def temp_locale_dir():
    """创建临时 locale 目录。"""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield tmpdir


@pytest.fixture
def sample_locale_files(temp_locale_dir):
    """创建示例 locale 文件。"""
    # zh-CN
    zh_data = {
        "app": {"name": "科研助手", "version": "版本"},
        "chat": {"send": "发送", "placeholder": "输入消息..."}
    }
    # en-US
    en_data = {
        "app": {"name": "Research Assistant", "version": "Version"},
        "chat": {"send": "Send", "placeholder": "Type a message..."}
    }

    zh_file = Path(temp_locale_dir) / "zh-CN.json"
    en_file = Path(temp_locale_dir) / "en-US.json"

    with open(zh_file, "w", encoding="utf-8") as f:
        json.dump(zh_data, f, ensure_ascii=False)
    with open(en_file, "w", encoding="utf-8") as f:
        json.dump(en_data, f, ensure_ascii=False)

    return temp_locale_dir


def test_loader_init():
    """测试 TranslationLoader 初始化。"""
    loader = TranslationLoader()
    assert loader is not None
    assert loader.get_config() is not None


def test_loader_config():
    """测试 LoaderConfig。"""
    config = LoaderConfig()
    assert config.locale_dir == "app/frontend/locales"
    assert config.default_locale == "zh-CN"


def test_load_translation(sample_locale_files):
    """测试加载翻译文件。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    zh_data = loader.load("zh-CN")
    assert zh_data is not None
    assert "app" in zh_data
    assert zh_data["app"]["name"] == "科研助手"

    en_data = loader.load("en-US")
    assert en_data is not None
    assert en_data["app"]["name"] == "Research Assistant"


def test_load_nonexistent_locale(temp_locale_dir):
    """测试加载不存在的语言。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=temp_locale_dir))

    # 不存在的语言应返回空字典
    data = loader.load("fr-FR")
    assert data == {}


def test_get_translation(sample_locale_files):
    """测试获取翻译值。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    # 嵌套键
    assert loader.get("zh-CN", "app.name") == "科研助手"
    assert loader.get("en-US", "app.name") == "Research Assistant"

    # 不存在的键
    assert loader.get("zh-CN", "nonexistent.key") is None


def test_get_with_default(sample_locale_files):
    """测试带默认值的获取。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    # 有值时返回翻译
    assert loader.get("zh-CN", "app.name", "默认") == "科研助手"

    # 无值时返回默认值
    assert loader.get("zh-CN", "nonexistent", "默认") == "默认"


def test_has_key(sample_locale_files):
    """测试键存在检查。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    assert loader.has_key("zh-CN", "app.name") is True
    assert loader.has_key("zh-CN", "app.version") is True
    assert loader.has_key("zh-CN", "nonexistent") is False


def test_get_all_keys(sample_locale_files):
    """测试获取所有键。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    keys = loader.get_all_keys("zh-CN")
    assert "app.name" in keys
    assert "app.version" in keys
    assert "chat.send" in keys


def test_cache(sample_locale_files):
    """测试缓存机制。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    # 第一次加载
    data1 = loader.load("zh-CN")

    # 第二次应从缓存返回
    data2 = loader.load("zh-CN")
    assert data1 is data2, "Should return cached data"


def test_clear_cache(sample_locale_files):
    """测试清空缓存。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    loader.load("zh-CN")
    assert len(loader._cache) > 0

    loader.clear_cache()
    assert len(loader._cache) == 0


def test_validate_locale_files(sample_locale_files):
    """测试验证语言文件。"""
    loader = TranslationLoader(LoaderConfig(locale_dir=sample_locale_files))

    locale_files = {
        "zh-CN": Path(sample_locale_files) / "zh-CN.json",
        "en-US": Path(sample_locale_files) / "en-US.json",
    }

    assert loader.validate_locale_files(locale_files) is True
