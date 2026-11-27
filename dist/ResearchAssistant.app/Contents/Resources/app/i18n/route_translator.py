"""API 错误消息翻译模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Callable


@dataclass
class RouteTranslatorConfig:
    """路由翻译配置。"""
    default_locale: str = "en-US"


class RouteTranslator:
    """API 路由错误消息翻译器。

    提供：
    - 错误消息翻译
    - HTTP 状态码消息
    - 业务错误码翻译
    """

    # 错误消息模板（英文默认）
    DEFAULT_MESSAGES = {
        # HTTP 错误
        "error.400": "Bad request",
        "error.401": "Unauthorized",
        "error.403": "Forbidden",
        "error.404": "Not found",
        "error.500": "Internal server error",
        "error.503": "Service unavailable",
        # 业务错误
        "error.session_not_found": "Session not found",
        "error.model_not_found": "Model not found",
        "error.invalid_input": "Invalid input",
        "error.timeout": "Request timeout",
        "error.rate_limit": "Rate limit exceeded",
        # 设置错误
        "error.settings.save": "Failed to save settings",
        "error.settings.load": "Failed to load settings",
        # LLM 错误
        "error.llm.connection": "Failed to connect to LLM service",
        "error.llm.response": "Invalid response from LLM",
        "error.llm.stream": "Stream error",
    }

    def __init__(self, config: Optional[RouteTranslatorConfig] = None):
        self._config = config or RouteTranslatorConfig()
        self._locale = self._config.default_locale
        self._custom_messages: Dict[str, Dict[str, str]] = {}

    def set_locale(self, locale: str) -> None:
        """设置语言。"""
        self._locale = locale

    def get_locale(self) -> str:
        """获取当前语言。"""
        return self._locale

    def register_messages(self, locale: str, messages: Dict[str, str]) -> None:
        """注册翻译消息。

        Args:
            locale: 语言标识
            messages: 消息字典
        """
        if locale not in self._custom_messages:
            self._custom_messages[locale] = {}
        self._custom_messages[locale].update(messages)

    def translate(self, key: str, **kwargs) -> str:
        """翻译错误消息。

        Args:
            key: 错误键（如 "error.400"）
            **kwargs: 变量替换

        Returns:
            翻译后的消息
        """
        # 尝试当前语言
        message = self._get_message(self._locale, key)
        if message:
            return self._interpolate(message, kwargs)

        # 回退到默认
        message = self._get_message("en-US", key)
        if message:
            return self._interpolate(message, kwargs)

        # 返回 key
        return key

    def _get_message(self, locale: str, key: str) -> Optional[str]:
        """获取指定语言的翻译。"""
        # 先查自定义消息
        if locale in self._custom_messages:
            msg = self._custom_messages[locale].get(key)
            if msg:
                return msg

        # 查默认消息
        return self.DEFAULT_MESSAGES.get(key)

    def _interpolate(self, template: str, vars: Dict) -> str:
        """变量替换。"""
        if not vars:
            return template
        try:
            return template.format(**vars)
        except KeyError:
            return template

    def translate_http_error(self, status_code: int, **kwargs) -> str:
        """翻译 HTTP 错误。

        Args:
            status_code: HTTP 状态码
            **kwargs: 变量

        Returns:
            翻译后的消息
        """
        return self.translate(f"error.{status_code}", **kwargs)

    def translate_error(self, error: Exception, **kwargs) -> str:
        """翻译异常为用户友好的消息。

        Args:
            error: 异常对象
            **kwargs: 变量

        Returns:
            翻译后的消息
        """
        error_type = type(error).__name__
        key = f"error.{error_type.lower()}"
        return self.translate(key, **kwargs)


class ErrorResponse:
    """错误响应生成器。"""

    def __init__(self, translator: Optional[RouteTranslator] = None):
        self._translator = translator or RouteTranslator()

    def bad_request(self, message: str = "error.400", **kwargs) -> Dict:
        """400 错误响应。"""
        return {
            "error": True,
            "code": 400,
            "message": self._translator.translate(message, **kwargs)
        }

    def unauthorized(self, message: str = "error.401", **kwargs) -> Dict:
        """401 错误响应。"""
        return {
            "error": True,
            "code": 401,
            "message": self._translator.translate(message, **kwargs)
        }

    def not_found(self, resource: str, **kwargs) -> Dict:
        """404 错误响应。"""
        return {
            "error": True,
            "code": 404,
            "message": self._translator.translate("error.404", resource=resource, **kwargs)
        }

    def server_error(self, message: str = "error.500", **kwargs) -> Dict:
        """500 错误响应。"""
        return {
            "error": True,
            "code": 500,
            "message": self._translator.translate(message, **kwargs)
        }
