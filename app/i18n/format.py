"""日期/数字/货币格式化模块。

A10 国际化规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Union
from datetime import datetime, date


@dataclass
class FormatterConfig:
    """格式化配置。"""
    default_locale: str = "zh-CN"


class Formatter:
    """国际化格式化器。

    提供：
    - 日期格式化
    - 数字格式化
    - 货币格式化
    """

    def __init__(self, config: Optional[FormatterConfig] = None):
        self._config = config or FormatterConfig()
        self._locale = self._config.default_locale

    def set_locale(self, locale: str) -> None:
        """设置语言。"""
        self._locale = locale

    def get_locale(self) -> str:
        """获取当前语言。"""
        return self._locale

    def format_date(
        self,
        dt: Union[datetime, date, int, float, str],
        date_style: str = "medium",
        time_style: str = "short"
    ) -> str:
        """格式化日期时间。

        Args:
            dt: 日期时间（datetime/date/timestamp/ISO string）
            date_style: 日期样式 full/long/medium/short
            time_style: 时间样式 full/long/medium/short

        Returns:
            格式化后的字符串
        """
        # 转换输入为 datetime
        if isinstance(dt, (int, float)):
            dt = datetime.fromtimestamp(dt)
        elif isinstance(dt, str):
            try:
                dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
            except ValueError:
                return str(dt)
        elif isinstance(dt, date) and not isinstance(dt, datetime):
            dt = datetime.combine(dt, datetime.min.time())

        try:
            return dt.strftime("%Y年%m月%d日") if self._locale.startswith("zh") else \
                dt.strftime("%b %d, %Y")
        except Exception:
            return str(dt)

    def format_number(self, n: Union[int, float], decimals: int = 0) -> str:
        """格式化数字。

        Args:
            n: 数字
            decimals: 小数位数

        Returns:
            格式化后的字符串
        """
        try:
            if self._locale.startswith("zh"):
                return f"{n:,.{decimals}f}".replace(",", "，")
            else:
                return f"{n:,.{decimals}f}"
        except (ValueError, TypeError):
            return str(n)

    def format_currency(
        self,
        amount: Union[int, float],
        currency: str = "CNY",
        symbol: Optional[str] = None
    ) -> str:
        """格式化货币。

        Args:
            amount: 金额
            currency: 货币代码（CNY/USD/EUR/JPY）
            symbol: 自定义符号（可选）

        Returns:
            格式化后的货币字符串
        """
        symbols = {
            "CNY": "¥",
            "USD": "$",
            "EUR": "€",
            "JPY": "¥",
            "GBP": "£",
        }
        sym = symbol or symbols.get(currency, currency)
        try:
            amount_float = float(amount)
            if self._locale.startswith("zh"):
                return f"{sym}{amount_float:,.2f}"
            else:
                return f"{sym}{amount_float:,.2f}"
        except (ValueError, TypeError):
            return f"{sym}{amount}"

    def format_percent(self, value: Union[int, float], decimals: int = 0) -> str:
        """格式化百分比。

        Args:
            value: 数值（0.5 = 50%）
            decimals: 小数位数

        Returns:
            格式化后的百分比字符串
        """
        try:
            percent = float(value) * 100
            if self._locale.startswith("zh"):
                return f"{percent:.{decimals}f}%"
            else:
                return f"{percent:.{decimals}f}%"
        except (ValueError, TypeError):
            return f"{value}%"

    def format_relative_time(self, timestamp: Union[int, float, datetime]) -> str:
        """格式化相对时间。

        Args:
            timestamp: 时间戳或 datetime

        Returns:
            相对时间字符串（如"3分钟前" / "3 minutes ago"）
        """
        if isinstance(timestamp, (int, float)):
            dt = datetime.fromtimestamp(timestamp)
        else:
            dt = timestamp

        now = datetime.now()
        diff = now - dt
        seconds = diff.total_seconds()

        if self._locale.startswith("zh"):
            if seconds < 60:
                return "刚刚"
            elif seconds < 3600:
                return f"{int(seconds / 60)}分钟前"
            elif seconds < 86400:
                return f"{int(seconds / 3600)}小时前"
            elif seconds < 604800:
                return f"{int(seconds / 86400)}天前"
            else:
                return self.format_date(dt)
        else:
            if seconds < 60:
                return "just now"
            elif seconds < 3600:
                return f"{int(seconds / 60)} minutes ago"
            elif seconds < 86400:
                return f"{int(seconds / 3600)} hours ago"
            elif seconds < 604800:
                return f"{int(seconds / 86400)} days ago"
            else:
                return self.format_date(dt)
