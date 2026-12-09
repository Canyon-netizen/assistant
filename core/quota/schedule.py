"""配额与错峰时间窗单一真源（仅依赖标准库与 core.io_utils）。

统一提供小时区间校验、全天窗口判断、本地时间归属、等待秒数计算、展示格式化与 Charter 策略读取。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import re

from core.io_utils import read_json_object

HOUR_WINDOW_RE = re.compile(r"(?:[01]?[0-9]|2[0-3])-(?:[01]?[0-9]|2[0-3])")
FULL_DAY_WINDOW = "00-23"
DEFAULT_NIGHTLY_WINDOW = "19-23"
OFF_PEAK_DISCOUNT_WINDOW = "23-8"
OFF_PEAK_DEFAULT_WINDOW = "23-19"
MINIMAX_OFF_PEAK_DISCOUNT_WINDOW = OFF_PEAK_DISCOUNT_WINDOW
MINIMAX_OFF_PEAK_WINDOW = OFF_PEAK_DEFAULT_WINDOW
OFF_PEAK_START_GUARD_S = 600
DEFAULT_CHARTER_STATE_FILE = "quota_command_center.json"


def parse_hour_window(
    spec: str,
    *,
    error_message: str = "夜间专窗时段须为 0-23 小时范围，例如 19-23",
) -> tuple[int, int]:
    """解析并校验 H1-H2 小时区间字符串，返回 (start, end)。"""
    if not isinstance(spec, str) or not HOUR_WINDOW_RE.fullmatch(spec.strip()):
        raise ValueError(error_message)
    start, end = spec.strip().split("-")
    return int(start), int(end)


def validate_hour_window(value: str) -> str:
    """校验并规范化 H1-H2 小时区间字符串。"""
    start, end = parse_hour_window(value)
    return f"{start}-{end}"


validate_nightly_window = validate_hour_window


def is_full_day_window(spec: str) -> bool:
    """判断给定时间窗是否等价于全天不限（off、空串、00-23 或首尾衔接 24 小时）。"""
    if isinstance(spec, str) and spec.strip() in ("", "off"):
        return True
    start, end = parse_hour_window(spec)
    return (start == 0 and end == 23) or start == (end + 1) % 24


def resolve_active_hours(off_peak_only: bool, active_hours: str | None) -> str:
    """根据 off_peak_only 开关与配置时段解析最终传给执行器的 active_hours。"""
    if not off_peak_only:
        return FULL_DAY_WINDOW
    try:
        return validate_hour_window(active_hours or OFF_PEAK_DEFAULT_WINDOW)
    except ValueError:
        return OFF_PEAK_DEFAULT_WINDOW


def hour_in_window(hour: int, start: int, end: int) -> bool:
    """判断本地小时（0–23）是否落入含端点的 [start, end]（支持跨日）。"""
    return start <= hour <= end if start <= end else hour >= start or hour <= end


def is_in_hour_window(window: str, *, now: float | datetime | None = None) -> bool:
    """判断当前或指定时间是否落入小时时间窗；非法格式按全天可用容错返回 True。"""
    try:
        start, end = parse_hour_window(window)
    except ValueError:
        return True
    if (start == 0 and end == 23) or start == (end + 1) % 24:
        return True
    if isinstance(now, datetime):
        hour = now.astimezone().hour if now.tzinfo is not None else now.hour
    elif now is not None:
        hour = datetime.fromtimestamp(now).hour
    else:
        hour = datetime.now().hour
    return hour_in_window(hour, start, end)


def in_nightly_ingest_window(ts: float, spec: str) -> bool:
    """判断时间戳是否落入夜间新论文专窗；spec == 'off' 时返回 False。"""
    if spec == "off":
        return False
    start, end = parse_hour_window(spec)
    return hour_in_window(datetime.fromtimestamp(ts).hour, start, end)


def in_active_hours(ts: float, spec: str) -> bool:
    """判断时间戳是否处于允许运行时间窗内（含全天/off 语义）。"""
    if is_full_day_window(spec):
        return True
    return in_nightly_ingest_window(ts, spec)


def can_open_new_window(
    ts: float,
    spec: str,
    *,
    guard_s: float = OFF_PEAK_START_GUARD_S,
) -> bool:
    """判断是否可在 ts 处新开配额窗口（需在 guard_s 后仍处于允许运行窗口内）。"""
    if is_full_day_window(spec):
        return True
    return in_active_hours(ts, spec) and in_active_hours(ts + guard_s, spec)


def seconds_until_active_hours(ts: float, spec: str, *, guard_s: float = 0.0) -> float:
    """计算从 ts 到下一次可进入运行窗口的等待秒数。"""
    if guard_s > 0:
        if can_open_new_window(ts, spec, guard_s=guard_s):
            return 0.0
    elif in_active_hours(ts, spec):
        return 0.0
    start, _ = parse_hour_window(spec)
    dt = datetime.fromtimestamp(ts)
    candidate = dt.replace(hour=start, minute=0, second=0, microsecond=0)
    if candidate.timestamp() <= ts:
        candidate = (candidate + timedelta(days=1)).replace(hour=start, minute=0, second=0, microsecond=0)
    return max(0.0, candidate.timestamp() - ts)


def format_nightly_window(window: str | None, enabled: bool = True) -> str:
    """格式化夜间新论文专窗的人类可读区间（含端点 :59）。"""
    if not enabled:
        return "已关闭"
    try:
        start, end = parse_hour_window(window or DEFAULT_NIGHTLY_WINDOW)
    except ValueError:
        return "19:00–23:59"
    return f"{start:02d}:00–{end:02d}:59"


def format_active_window(window: str | None, enabled: bool = True) -> str:
    """格式化 MiniMax 错峰运行窗口的人类可读区间（右端点顺延整点）。"""
    if not enabled:
        return "全天不限（含高峰 1×）"
    try:
        start, end = parse_hour_window(window or OFF_PEAK_DEFAULT_WINDOW)
    except ValueError:
        return "23:00–20:00"
    return f"{start:02d}:00–{(end + 1) % 24:02d}:00"


def read_charter_active_policy(
    data_dir: Path,
    *,
    state_file: str = DEFAULT_CHARTER_STATE_FILE,
) -> tuple[str | None, bool]:
    """从配额指挥中心状态文件读取 MiniMax 运行时间窗覆盖策略与 flush 授权状态。"""
    saved = read_json_object(data_dir / state_file)
    if not saved:
        return None, False
    pools = saved.get("pools")
    minimax_pool = pools.get("minimax_5h") if isinstance(pools, dict) else None
    flush_override = isinstance(minimax_pool, dict) and minimax_pool.get("mode") == "flush"
    charter = saved.get("charter")
    if not isinstance(charter, dict):
        return None, flush_override
    off_peak_only = charter.get("minimax_off_peak_only")
    if off_peak_only is False:
        return FULL_DAY_WINDOW, flush_override
    if off_peak_only is True:
        raw = charter.get("minimax_active_hours", OFF_PEAK_DEFAULT_WINDOW)
        if isinstance(raw, str):
            stripped = raw.strip()
            try:
                parse_hour_window(stripped)
                return stripped, flush_override
            except ValueError:
                pass
        return OFF_PEAK_DEFAULT_WINDOW, flush_override
    return None, flush_override


def read_charter_nightly_policy(
    data_dir: Path,
    *,
    state_file: str = DEFAULT_CHARTER_STATE_FILE,
) -> tuple[str | None, int | None]:
    """从配额指挥中心状态文件读取夜间新论文专窗与单晚篇数上限。"""
    saved = read_json_object(data_dir / state_file)
    charter = saved.get("charter") if saved else None
    if not isinstance(charter, dict):
        return None, None
    raw_max = charter.get("nightly_ingest_max_papers")
    max_papers = raw_max if type(raw_max) is int and 1 <= raw_max <= 60 else None
    if charter.get("nightly_ingest_enabled") is False:
        return "off", max_papers
    window = charter.get("nightly_ingest_window")
    if isinstance(window, str):
        stripped = window.strip()
        try:
            parse_hour_window(stripped)
        except ValueError:
            pass
        else:
            return stripped, max_papers
    return None, max_papers
