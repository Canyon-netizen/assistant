"""翻译资源加载模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Any


@dataclass
class LoaderConfig:
    """翻译加载配置。"""
    locale_dir: str = "app/frontend/locales"
    default_locale: str = "zh-CN"


class TranslationLoader:
    """翻译资源加载器。

    提供：
    - 动态加载 JSON 翻译文件
    - 缓存已加载的翻译
    """

    def __init__(self, config: Optional[LoaderConfig] = None):
        self._config = config or LoaderConfig()
        self._cache: Dict[str, Dict[str, Any]] = {}

    def get_config(self) -> LoaderConfig:
        """获取配置。"""
        return self._config

    def set_locale_dir(self, locale_dir: str) -> None:
        """设置翻译文件目录。"""
        self._config.locale_dir = locale_dir

    def load(self, locale: str) -> Dict[str, Any]:
        """加载翻译文件。

        Args:
            locale: 语言标识，如 "zh-CN"

        Returns:
            翻译字典
        """
        if locale in self._cache:
            return self._cache[locale]

        locale_file = Path(self._config.locale_dir) / f"{locale}.json"

        try:
            if locale_file.exists():
                with open(locale_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._cache[locale] = data
                    return data
        except (IOError, json.JSONDecodeError) as e:
            print(f"[i18n] Failed to load {locale}: {e}")

        # 返回空字典作为降级
        return {}

    def get(self, locale: str, key: str, default: Optional[str] = None) -> Optional[str]:
        """获取翻译值。

        Args:
            locale: 语言标识
            key: 翻译键（支持点号分隔，如 "chat.send"）
            default: 默认值

        Returns:
            翻译值或默认值
        """
        messages = self.load(locale)
        return self._get_nested(messages, key) or default

    def _get_nested(self, data: dict, key: str) -> Optional[str]:
        """获取嵌套键值。"""
        keys = key.split(".")
        value = data
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
            else:
                return None
        return value if isinstance(value, str) else None

    def has_key(self, locale: str, key: str) -> bool:
        """检查翻译键是否存在。"""
        messages = self.load(locale)
        return self._get_nested(messages, key) is not None

    def get_all_keys(self, locale: str) -> set:
        """获取所有翻译键。"""
        messages = self.load(locale)
        return self._flatten_keys(messages)

    def _flatten_keys(self, data: dict, prefix: str = "") -> set:
        """扁平化所有键。"""
        keys = set()
        for k, v in data.items():
            full_key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                keys.update(self._flatten_keys(v, full_key))
            else:
                keys.add(full_key)
        return keys

    def clear_cache(self) -> None:
        """清空缓存。"""
        self._cache.clear()

    @staticmethod
    def validate_locale_files(locale_files: Dict[str, Path]) -> bool:
        """验证语言文件的键集合一致。

        Args:
            locale_files: {locale: file_path} 字典

        Returns:
            所有文件的键是否一致
        """
        all_keys = None
        for locale, path in locale_files.items():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    keys = set()
                    # 简单扁平化
                    def flatten(d, prefix=""):
                        for k, v in d.items():
                            full = f"{prefix}.{k}" if prefix else k
                            if isinstance(v, dict):
                                flatten(v, full)
                            else:
                                keys.add(full)
                    flatten(data)
                    if all_keys is None:
                        all_keys = keys
                    elif keys != all_keys:
                        return False
            except Exception:
                return False
        return True
