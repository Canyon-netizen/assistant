"""Format 测试。

验证日期/数字/货币格式化（不同 locale）。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from datetime import datetime, date
from app.i18n.format import Formatter, FormatterConfig


def test_formatter_init():
    """测试 Formatter 初始化。"""
    formatter = Formatter()
    assert formatter is not None
    assert formatter.get_locale() == "zh-CN"


def test_formatter_config():
    """测试 FormatterConfig。"""
    config = FormatterConfig()
    assert config.default_locale == "zh-CN"


def test_set_locale():
    """测试设置语言。"""
    formatter = Formatter()
    formatter.set_locale("en-US")
    assert formatter.get_locale() == "en-US"


def test_format_date_zh():
    """测试中文日期格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="zh-CN"))

    dt = datetime(2024, 12, 25, 10, 30)
    result = formatter.format_date(dt)
    assert "2024" in result
    assert "12" in result
    assert "25" in result


def test_format_date_en():
    """测试英文日期格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="en-US"))

    dt = datetime(2024, 12, 25, 10, 30)
    result = formatter.format_date(dt)
    assert "Dec" in result or "12" in result
    assert "2024" in result


def test_format_date_from_timestamp():
    """测试从时间戳格式化日期。"""
    formatter = Formatter()

    # 2024-01-01 00:00:00 UTC
    timestamp = 1704067200
    result = formatter.format_date(timestamp)
    assert result is not None


def test_format_date_from_string():
    """测试从 ISO 字符串格式化日期。"""
    formatter = Formatter()

    result = formatter.format_date("2024-12-25T10:30:00")
    assert result is not None


def test_format_number_zh():
    """测试中文数字格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="zh-CN"))

    result = formatter.format_number(1234567)
    assert "1" in result


def test_format_number_en():
    """测试英文数字格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="en-US"))

    result = formatter.format_number(1234567)
    assert "1" in result


def test_format_number_with_decimals():
    """测试带小数的数字格式化。"""
    formatter = Formatter()

    result = formatter.format_number(1234.567, decimals=2)
    # 移除逗号后检查数字部分
    normalized = result.replace(",", "").replace("，", "")
    assert "1234.57" in normalized


def test_format_currency_cny():
    """测试人民币格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="zh-CN"))

    result = formatter.format_currency(1234.56, "CNY")
    assert "¥" in result or "CNY" in result
    # 数字部分：1234 或 1,234 或 1，234
    assert "1234" in result.replace(",", "").replace("，", "")


def test_format_currency_usd():
    """测试美元格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="en-US"))

    result = formatter.format_currency(1234.56, "USD")
    assert "$" in result
    # 数字部分：1234 或 1,234
    assert "1234" in result.replace(",", "")


def test_format_currency_eur():
    """测试欧元格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="en-US"))

    result = formatter.format_currency(1234.56, "EUR")
    assert "€" in result


def test_format_currency_custom_symbol():
    """测试自定义货币符号。"""
    formatter = Formatter()

    result = formatter.format_currency(100, "CNY", symbol="RMB")
    assert "RMB" in result


def test_format_percent():
    """测试百分比格式化。"""
    formatter = Formatter()

    # 0.5 = 50%
    result = formatter.format_percent(0.5)
    assert "50" in result


def test_format_percent_zh():
    """测试中文百分比格式化。"""
    formatter = Formatter(FormatterConfig(default_locale="zh-CN"))

    result = formatter.format_percent(0.5)
    assert "50" in result


def test_format_relative_time_zh():
    """测试中文相对时间。"""
    formatter = Formatter(FormatterConfig(default_locale="zh-CN"))

    # 刚刚 (< 60秒)
    now_ts = datetime.now().timestamp()
    result = formatter.format_relative_time(now_ts)
    assert result is not None


def test_format_relative_time_en():
    """测试英文相对时间。"""
    formatter = Formatter(FormatterConfig(default_locale="en-US"))

    # 几分钟前
    import time
    minutes_ago = time.time() - 300  # 5 minutes ago
    result = formatter.format_relative_time(minutes_ago)
    assert result is not None
    assert "minutes" in result or "min" in result


def test_format_relative_time_hours():
    """测试小时级相对时间。"""
    formatter = Formatter(FormatterConfig(default_locale="zh-CN"))

    import time
    hours_ago = time.time() - 7200  # 2 hours ago
    result = formatter.format_relative_time(hours_ago)
    assert result is not None
