"""前端 HTML 翻译模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, List, Callable


@dataclass
class UITranslatorConfig:
    """UI 翻译配置。"""
    default_locale: str = "zh-CN"


class UITranslator:
    """前端 UI 翻译器。

    提供：
    - t() 翻译函数
    - data-i18n 属性扫描
    - 动态内容翻译
    """

    def __init__(self, config: Optional[UITranslatorConfig] = None):
        self._config = config or UITranslatorConfig()
        self._locale = self._config.default_locale
        self._messages: Dict[str, Dict[str, str]] = {}
        self._get_translation_fn: Optional[Callable[[str, str], Optional[str]]] = None

    def set_locale(self, locale: str) -> None:
        """设置语言。"""
        self._locale = locale

    def get_locale(self) -> str:
        """获取当前语言。"""
        return self._locale

    def set_messages(self, messages: Dict[str, str]) -> None:
        """设置翻译消息。

        Args:
            messages: 翻译字典（支持扁平键如 "chat.send" 或嵌套结构）
        """
        # 检测是扁平还是嵌套结构 - 如果所有值都是字符串，则是扁平的
        is_flat = all(isinstance(v, str) for v in messages.values())
        if is_flat:
            # 扁平结构，转换为嵌套
            self._messages[self._locale] = self._flatten_to_nested(messages)
        else:
            # 嵌套结构，直接存储
            self._messages[self._locale] = messages

    def set_get_translation_fn(self, fn: Callable[[str, str], Optional[str]]) -> None:
        """设置翻译获取函数。

        Args:
            fn: (locale, key) -> Optional[str]
        """
        self._get_translation_fn = fn

    def t(self, key: str, vars: Optional[Dict] = None) -> str:
        """翻译键。

        Args:
            key: 翻译键（如 "chat.send"）
            vars: 变量字典

        Returns:
            翻译后的字符串
        """
        # 优先使用自定义函数
        if self._get_translation_fn:
            result = self._get_translation_fn(self._locale, key)
            if result:
                return self._interpolate(result, vars) if vars else result

        # 使用缓存的消息
        locale_messages = self._messages.get(self._locale, {})
        result = self._get_nested(locale_messages, key)

        if result:
            return self._interpolate(result, vars) if vars else result

        # 返回 key（便于发现缺失）
        return key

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

    def _interpolate(self, template: str, vars: Optional[Dict]) -> str:
        """变量替换。"""
        if not vars:
            return template
        for name, value in vars.items():
            placeholder = f"{{{name}}}"
            template = template.replace(placeholder, str(value))
        return template

    def _flatten_to_nested(self, flat: Dict[str, str]) -> Dict:
        """将扁平键转换为嵌套结构。"""
        result = {}
        for key, value in flat.items():
            keys = key.split(".")
            current = result
            for i, k in enumerate(keys[:-1]):
                if k not in current:
                    current[k] = {}
                current = current[k]
            current[keys[-1]] = value
        return result

    # ⚠⚠ 2026-10-22 修：这里原来写的是 `element: "Element"`
    #   ⇒ 而**本模块没有 `Element` 这个名字** ⇒ `get_type_hints()` 会炸
    #   ⇒ ⇒ 而且这里的 `element` 是**浏览器的 DOM 元素**（见下面 docstring）
    #   ⇒ ⇒ `xml.etree.ElementTree.Element` 也不对 ⇒ 用 `Any`（不编一个假的类型）。
    def apply_to_element(self, element: Any) -> None:
        """翻译 DOM 元素。

        Args:
            element: DOM 元素（如 document.getElementById('xxx')）
        """
        if not element:
            return

        # data-i18n: 文本内容
        for el in element.querySelectorAll("[data-i18n]"):
            key = el.getAttribute("data-i18n")
            if key:
                el.textContent = self.t(key)

        # data-i18n-placeholder: 占位符
        for el in element.querySelectorAll("[data-i18n-placeholder]"):
            key = el.getAttribute("data-i18n-placeholder")
            if key and el.placeholder:
                el.placeholder = self.t(key)

        # data-i18n-title: title 属性
        for el in element.querySelectorAll("[data-i18n-title]"):
            key = el.getAttribute("data-i18n-title")
            if key and el.title:
                el.title = self.t(key)

        # data-i18n-aria-label: aria-label 属性
        for el in element.querySelectorAll("[data-i18n-aria-label]"):
            key = el.getAttribute("data-i18n-aria-label")
            if key and el.getAttribute("aria-label"):
                el.setAttribute("aria-label", self.t(key))

    def generate_js(self) -> str:
        """生成前端 JavaScript 代码。"""
        return f"""
const I18N = {{
  locale: '{self._locale}',
  fallback: 'en-US',
  messages: {{}},
  supported: ['zh-CN', 'en-US', 'ja-JP', 'es-ES'],

  async init() {{
    const saved = localStorage.getItem('locale');
    this.locale = saved || await this.detectLocale();
    await this.load(this.locale);
    this.apply();
  }},

  async detectLocale() {{
    try {{
      const res = await fetch('/api/locales');
      const data = await res.json();
      return data.current || data.detected || this.fallback;
    }} catch (e) {{
      const lang = navigator.language || navigator.userLanguage || '';
      return lang.startsWith('zh') ? 'zh-CN' : this.fallback;
    }}
  }},

  async load(locale) {{
    try {{
      const res = await fetch(`/static/locales/${{locale}}.json`);
      if (res.ok) {{
        this.messages = await res.json();
      }}
    }} catch (e) {{
      console.warn('[i18n] failed to load locale:', locale);
    }}
  }},

  t(key, vars) {{
    const raw = key.split('.').reduce((o, k) => (o ?? {{}})[k], this.messages);
    if (raw === undefined) {{
      console.warn(`[i18n] missing key: ${{key}}`);
      return key;
    }}
    return String(raw).replace(/\\{{(\\w+)\\}}/g,
      (_, name) => (vars?.[name] ?? `${{name}}`));
  }},

  async setLocale(locale) {{
    if (!this.supported.includes(locale)) return;
    this.locale = locale;
    localStorage.setItem('locale', locale);
    await this.load(locale);
    document.documentElement.lang = locale;
    this.apply();
    try {{ await fetch('/api/settings', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{locale}}) }}); }} catch {{}}
  }},

  apply(root = document) {{
    root.querySelectorAll('[data-i18n]').forEach(el => {{
      el.textContent = this.t(el.dataset.i18n);
    }});
    root.querySelectorAll('[data-i18n-placeholder]').forEach(el => {{
      el.placeholder = this.t(el.dataset.i18nPlaceholder);
    }});
    root.querySelectorAll('[data-i18n-title]').forEach(el => {{
      el.title = this.t(el.dataset.i18nTitle);
    }});
    root.querySelectorAll('[data-i18n-aria-label]').forEach(el => {{
      el.setAttribute('aria-label', this.t(el.dataset.i18nAriaLabel));
    }});
  }},

  formatDate(ts) {{
    const d = new Date(ts);
    if (this.locale.startsWith('zh')) {{
      return d.toLocaleDateString('zh-CN', {{dateStyle: 'medium', timeStyle: 'short'}});
    }}
    return d.toLocaleDateString('en-US', {{dateStyle: 'medium', timeStyle: 'short'}});
  }},

  formatNumber(n) {{
    return new Intl.NumberFormat(this.locale).format(n);
  }}
}};

// 自动初始化
if (document.readyState === 'loading') {{
  document.addEventListener('DOMContentLoaded', () => I18N.init());
}} else {{
  I18N.init();
}}
"""

    def generate_static_i18n_json(self) -> Dict[str, str]:
        """生成静态 i18n 数据（供后端使用）。"""
        return {
            "locale": self._locale,
            "fallback": "en-US",
            "supported": ["zh-CN", "en-US", "ja-JP", "es-ES"],
        }
