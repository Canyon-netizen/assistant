"""用本地数据剖析、审计和绘制论文图。运行时仅使用 Python 标准库。"""

from __future__ import annotations

import json
import math
import re
import statistics as stats
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from html import escape
from itertools import groupby
from pprint import pformat

MAX_INPUT_BYTES = 256 * 1024
MAX_ROWS = 2000
MAX_COLUMNS = 24
_MAX_HEATMAP_CELLS = 4096
_MAX_LEGEND_SERIES = 24
VENUE_SPECS = {
    "neurips": {"single": 5.5, "double": 5.5},
    "icml": {"single": 3.25, "double": 6.75},
    "cvpr": {"single": 3.25, "double": 6.875},
    "ieee": {"single": 3.5, "double": 7.16},
    "nature": {"single": 3.5, "double": 7.2},
    "chinese_core": {"single": 3.15, "double": 6.5, "typography": "宋体正文 + Times New Roman 数字"},
}
OKABE_ITO = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#4B5563")
LINE_STYLES = ((), (4, 2), (4, 2, 1, 2), (1, 2))
MARKERS = ("o", "s", "^", "D")
GOALS = {
    "compare_groups": ("strip_dot", "box_strip", "bar_horizontal"),
    "trend_over_steps": ("line_band", "scatter_reg", "strip_dot"),
    "distribution": ("box_strip", "strip_dot"),
    "correlation": ("scatter_reg", "line_band"),
    "ablation": ("bar_horizontal", "strip_dot", "box_strip"),
    "matrix_heatmap": ("heatmap", "bar_horizontal", "strip_dot"),
}
CHART_REASONS = {
    "strip_dot": "保留每个观测值，并用横线和误差须汇总各组。",
    "box_strip": "同时展示中位数、四分位距、Tukey 箱须和原始观测值。",
    "bar_horizontal": "按数值排序，适合比较预汇总指标或样本量足够的组均值。",
    "line_band": "按实际步数、日期或数值排序，展示趋势与误差区间。",
    "scatter_reg": "保留双变量观测，并展示 Pearson r 与 OLS 线性拟合。",
    "heatmap": "用统一的色阶和单元格标注比较整张矩阵。",
}
_CHART_ALIASES = {"bar": "bar_horizontal", "bar_vertical": "bar_horizontal",
                  "mean_bar": "bar_horizontal", "line": "line_band"}
_ERROR_LABELS = {"none": "实测点（未绘制误差区间）", "sd": "样本标准差（SD）",
                 "sem": "均值标准误（SEM）", "ci95": "95% t 置信区间（95% CI）",
                 "provided": "输入列中的误差半宽（口径由数据提供者定义）"}
_STEP = re.compile(r"(^|[\s_.-])(steps?|time(?:stamp)?|epochs?|iterations?|iters?|rounds?|dates?|"
                   r"globalstep)(?=$|[\s_.-])|^(步数|轮次|时间|日期)$", re.I)
_ERROR = re.compile(r"(^|[\s_.-])(err(?:or)?|sd|std|sem|stderr|se|ci(?:95)?)(?=$|[\s_.-])|误差|标准差", re.I)
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_XML = re.compile(r"[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")
_QUOTED = r'"([^"]*+(?:""[^"]*+)*+)"'
_QUOTED_FIELD = re.compile(_QUOTED)
_HEADER_TOKENS = re.compile(r'(?:^|(?<=[,\t]))' + _QUOTED + r'|[\r\n\t]')


class FigureInputError(ValueError):
    """可返回给调用者的固定提示，消息不含输入原文。"""


def _unique_object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise FigureInputError("JSON 对象包含重复列名。")
    return row


def _finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    except OverflowError:
        raise FigureInputError("数值须有限且绝对值不超过 1e150。") from None
    if not math.isfinite(number) or abs(number) > 1e150:
        raise FigureInputError("数值须有限且绝对值不超过 1e150。")
    return number


def _text(value):
    if not isinstance(value, str):
        raise FigureInputError("文本字段必须是字符串。")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        raise FigureInputError("文本包含无效的 UTF-8 字符。") from None
    return value


def _name(value):
    return re.sub(r"([a-z])([A-Z])", r"\1_\2", value)


def _as_time(value):
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d\d-\d\d", value):
        return None
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        timestamp = date.astimezone(timezone.utc).timestamp()
        # UTC 换算和浮点时间戳舍入都可能超出 datetime 的年份范围。
        datetime.fromtimestamp(timestamp, tz=timezone.utc)
        return timestamp
    except (ValueError, OverflowError, OSError):
        return None


def _delimited_rows(raw, delimiter):
    """读取引号内换行和双引号转义，同时遵守本功能独立的字节上限。"""
    plain = re.compile(rf"[^{re.escape(delimiter)}\r\n]*")
    record = []
    position = 0
    while position < len(raw):
        if raw[position] == '"':
            match = _QUOTED_FIELD.match(raw, position)
            if match is None:
                raise FigureInputError("表格含未闭合的引号。")
            field_value = match[1].replace('""', '"')
        else:
            match = plain.match(raw, position)
            field_value = match[0]
        record.append(field_value)
        position = match.end()
        if position == len(raw):
            break
        after_field = raw[position]
        position += 1
        if after_field == delimiter:
            if position == len(raw):
                record.append("")
            continue
        if after_field not in "\r\n":
            raise FigureInputError("引号字段后须使用分隔符或换行。")
        if after_field == "\r" and raw.startswith("\n", position):
            position += 1
        yield [] if len(record) == 1 and match.start() == match.end() else record
        record = []
    if record:
        yield record


def _read_table(raw):
    if raw.startswith("["):
        values = json.loads(raw, object_pairs_hook=_unique_object)
        if not values or any(not isinstance(row, dict) for row in values):
            raise FigureInputError("JSON 数据须为非空的对象数组。")
        if len(values) > MAX_ROWS:
            raise FigureInputError("数据最多包含 2000 行。")
        headers = {}
        for row in values:
            headers.update(dict.fromkeys(row))
            if len(headers) > MAX_COLUMNS:
                raise FigureInputError("数据最多包含 24 列。")
        return "json", list(headers), values

    marker = next((match[0] for match in _HEADER_TOKENS.finditer(raw) if match[1] is None), None)
    delimiter, kind = ("\t", "tsv") if marker == "\t" else (",", "csv")
    reader = _delimited_rows(raw, delimiter)
    headers = next(reader, [])
    if len(headers) > MAX_COLUMNS:
        raise FigureInputError("数据最多包含 24 列。")
    rows = []
    for values in reader:
        if not values:
            continue
        if len(rows) == MAX_ROWS:
            raise FigureInputError("数据最多包含 2000 行。")
        if len(values) != len(headers):
            raise FigureInputError("每行字段数须与表头一致。")
        rows.append(dict(zip(headers, values)))
    return kind, headers, rows


def _summary(values):
    size = len(values)
    mean = stats.fmean(values)
    sd = stats.stdev(values) if size > 1 else None
    q1, median, q3 = stats.quantiles(values, n=4, method="inclusive") if size > 1 else values * 3
    iqr = q3 - q1
    low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    inside = [v for v in values if low <= v <= high]
    # Fisher-Pearson 样本偏度，经样本量修正。常量列和 n < 3 时无定义。
    skew = (sum(((value - mean) / sd) ** 3 for value in values) * size / ((size - 1) * (size - 2))
            if sd and size > 2 else None)
    return {"n": size, "mean": mean, "std": sd, "median": median, "q1": q1, "q3": q3,
            "iqr": iqr, "min": min(values), "max": max(values), "skewness": skew,
            "outlier_count": size - len(inside), "whisker_low": min(inside, default=median),
            "whisker_high": max(inside, default=median)}


def parse_tabular_data(raw_text: str) -> dict:
    """解析 CSV、TSV 或 JSON 对象数组，并返回列剖析和规范化行。"""
    if len(_text(raw_text).encode("utf-8")) > MAX_INPUT_BYTES:
        raise FigureInputError("数据文本最多为 256 KiB。")
    raw = raw_text.removeprefix("\ufeff").lstrip("\r\n")
    if not raw.strip():
        raise FigureInputError("请粘贴含表头与数据的 CSV、TSV 或 JSON 对象数组。")
    if raw.lstrip().startswith("["):
        raw = raw.lstrip()
    try:
        kind, headers, rows = _read_table(raw)
    except FigureInputError:
        raise
    except (ValueError, RecursionError):
        raise FigureInputError("无法读取表格，请检查引号、分隔符或 JSON 格式。") from None
    names = [_text(header).strip() for header in headers]
    if len(set(names)) != len(names) or not all(names):
        raise FigureInputError("列名须非空且不重复。")
    if not names or not rows:
        raise FigureInputError("表格至少需要一列和一行数据。")
    clean = []
    for row in rows:
        record = {}
        for key, name in zip(headers, names):
            value = row.get(key)
            if isinstance(value, str):
                value = _text(value).strip()
                if not value or (kind != "json" and value.lower() in {"na", "n/a", "null", "nan"}):
                    value = None
            elif value is not None and type(value) not in (bool, int, float):
                raise FigureInputError("单元格仅支持数字、字符串、布尔值或空值。")
            record[name] = value
        clean.append(record)

    columns = {}
    groups = {}
    for name in names:
        valid = [row[name] for row in clean if row[name] is not None]
        numbers = [_finite(v) for v in valid]
        numeric = bool(valid) and all(v is not None for v in numbers)
        dates = bool(valid) and not numeric and all(_as_time(v) is not None for v in valid)
        dtype = ("step_or_time" if dates or (numeric and _STEP.search(_name(name)))
                 else "numeric" if numeric else "categorical")
        info = {"type": dtype, "non_null_count": len(valid), "missing_rate": 1 - len(valid) / len(clean),
                "value_kind": "datetime" if dates else "number" if numeric else "category"}
        if numeric:
            info.update(_summary(numbers))
            for row, number in zip((r for r in clean if r[name] is not None), numbers):
                row[name] = number
        elif dates:
            info.update(_summary([_as_time(v) for v in valid]))
        else:
            groups[name] = dict(Counter(map(str, valid)))
            info["group_sizes"] = groups[name]
            for row in clean:
                if row[name] is not None:
                    row[name] = str(row[name])
        columns[name] = info
    default_group = next((name for name, sizes in groups.items() if sizes), None)
    group_sizes = groups.get(default_group, {})
    return {"format": kind, "row_count": len(clean), "column_count": len(names), "columns": columns,
            "rows": clean, "group_sizes": group_sizes, "group_sizes_by_column": groups,
            "min_group_n": min(group_sizes.values(), default=0)}


def _pick_columns(profile, goal, overrides):
    columns = profile["columns"]
    categories = [name for name, info in columns.items()
                  if info["type"] == "categorical" and info["non_null_count"]]
    categories.sort(key=lambda name: not bool(re.search(
        r"group|method|model|variant|experiment|dataset|condition|组|方法|模型", name, re.I)))
    errors = [name for name, info in columns.items()
              if info["value_kind"] == "number" and _ERROR.search(_name(name))]
    measures = [name for name, info in columns.items()
                if info["value_kind"] == "number" and name not in errors]
    steps = [name for name, info in columns.items() if info["type"] == "step_or_time"]
    metrics = [name for name in measures if name not in steps] or measures
    first = lambda values: next(iter(values), None)
    x = first(categories)
    y = first(metrics)
    group = None
    if goal in {"trend_over_steps", "correlation"}:
        ordered = [*steps, *metrics]
        if goal == "correlation" and len(metrics) >= 2:
            ordered = metrics
        x = first(ordered)
        y = first(name for name in [*metrics, *measures] if name != x)
        if y is None and goal == "trend_over_steps" and x in measures:
            x, y = None, x
        group = first(categories)
    elif goal == "matrix_heatmap":
        x = first(name for name in columns if name in categories)
        group = first(name for name in categories if name != x)
        if steps and x and not group:
            x, group = steps[0], x
        elif steps and not x and y != steps[0]:
            x = steps[0]
    result = {"x_col": x, "y_col": y, "group_col": group, "error_col": first(errors)}
    result.update(overrides or {})
    if any(value is not None and value not in columns for value in result.values()):
        raise FigureInputError("所选列不存在，请重新剖析数据并选择列。")
    return result


def _label(value):
    return None if value is None else _number(value) if isinstance(value, float) else str(value)


def _group_columns(selected):
    x, group = selected["x_col"], selected["group_col"]
    return x, group if group != x else None


def _group_sizes(profile, selected, chart):
    x, y, group = (selected[key] for key in ("x_col", "y_col", "group_col"))
    continuous = chart in {"line_band", "scatter_reg", "heatmap"}
    keys = tuple(key for key in ((None, group) if continuous else _group_columns(selected)) if key)
    required = (*keys, x) if continuous and x else keys
    sizes = Counter(tuple(row[key] for key in keys) for row in profile["rows"]
                    if (not y or isinstance(row[y], float)) and all(row[key] is not None for key in required))
    # 元组键避免含分隔符的类别名把两组样本量合并。
    labels = [_value_labels(values[index] for values in sizes) for index in range(len(keys))]
    counts = [{"group": [names[value] for names, value in zip(labels, values)], "n": n}
              for values, n in sizes.items()]
    return counts, min(sizes.values(), default=0)


def advise_figure(profile: dict, goal: str, requested_chart: str | None = None, palette: str | None = None,
                  y_truncated: bool = False, dual_y: bool = False, *, columns: dict | None = None) -> dict:
    """按目标给出候选图型、选列和用户可直接修正的审计项。"""
    if not isinstance(goal, str) or goal not in GOALS:
        raise FigureInputError("请选择受支持的论证目标。")
    if requested_chart is not None:
        _text(requested_chart)
    chart = _CHART_ALIASES.get(requested_chart, requested_chart)
    if chart is not None and chart not in CHART_REASONS and chart not in {"pie", "3d_pie"}:
        raise FigureInputError("请选择受支持的图型。")
    if palette is not None and _text(palette).lower() not in {
        "okabe-ito", "okabe_ito", "viridis", "rdbu_r", "rainbow", "jet",
    }:
        raise FigureInputError("请选择受支持的配色。")
    selected = _pick_columns(profile, goal, columns)
    preferred = GOALS[goal][0]
    current = chart or preferred
    sizes, minimum = _group_sizes(profile, selected, current)
    y_profile = profile["columns"].get(selected["y_col"], {})
    if chart is None and goal == "compare_groups" and minimum >= 10 and (
        abs(y_profile.get("skewness") or 0) >= 1 or y_profile.get("outlier_count", 0)
    ):
        preferred = "box_strip"
    if chart is None and goal == "distribution" and minimum < 5:
        preferred = "strip_dot"
    findings = []

    def flag(code, severity, message, fix):
        findings.append({"code": code, "severity": severity, "message": message, "fix": fix})

    if current == "bar_horizontal" and minimum < 10:
        preferred = "strip_dot"
        if chart:
            flag("SMALL_N_BAR_FORBIDDEN", "block", "组内有效样本量小于 10，均值柱会掩盖个体差异。",
                 "改用散点条带图，保留实测值和均值标记。")
    if chart in {"pie", "3d_pie"}:
        use_strip = minimum < 10 or y_truncated
        preferred = "strip_dot" if use_strip else "bar_horizontal"
        flag("PIE_CHART_FORBIDDEN", "block", "扇区角度和立体透视会妨碍比较。",
             "改用散点条带图，展示实测值和均值标记。" if use_strip else "改用按值排序的零基线横向柱图。")
    if (palette or "").lower() in {"rainbow", "jet"}:
        flag("RAINBOW_COLORMAP_FORBIDDEN", "block", "彩虹色阶的亮度跳变会制造虚假的视觉边界。",
             "分组使用 Okabe-Ito，连续量使用 Viridis，有意义的零中心使用 RdBu_r。")
    if dual_y:
        flag("DUAL_Y_AXIS_WARN", "warn", "双 Y 轴的独立尺度可能制造或掩盖趋势关系。",
             "将两项指标拆成共享 X 轴的上下子图。")
    if current == "bar_horizontal" and y_truncated:
        preferred = "strip_dot"
        flag("BAR_TRUNCATED_Y_BLOCK", "block", "柱长从非零基线计量会夸大差异。",
             "恢复零基线，或改用散点条带图。")
    x = selected["x_col"]
    if current == "line_band" and x and profile["columns"][x]["type"] == "categorical":
        preferred = "strip_dot"
        flag("CATEGORICAL_LINE_WARN", "warn", "连接无序分类会暗示不存在的顺序或趋势。",
             "改用散点条带图或横向柱图。")
    cardinality = max([len(sizes), *(len(profile["group_sizes_by_column"].get(selected[key], {}))
                                    for key in ("x_col", "group_col"))])
    if cardinality > 12:
        flag("TOO_MANY_GROUPS_WARN", "warn", "分组或类别超过 12 个，图例与数据标记容易拥挤。",
             "按论证目标拆分子图，或聚焦有明确选择依据的 Top-K。")

    alternatives = [candidate for candidate in GOALS[goal] if candidate != preferred
                    and not (candidate == "bar_horizontal" and (minimum < 10 or y_truncated))]
    if not alternatives:
        alternatives = ["strip_dot" if preferred != "strip_dot" else "box_strip"]
    return {"recommended_chart": preferred, "recommendation_reason": CHART_REASONS[preferred],
            "alternatives": [{"chart": candidate, "reason": CHART_REASONS[candidate]} for candidate in alternatives[:2]],
            "recommended_columns": selected, "group_sizes": sizes, "min_group_n": minimum, "pitfalls": findings}


# 双侧 95% Student t 临界值（自由度 1–30）。更大自由度用 Cornish–Fisher 展开。
_T95 = (12.706205, 4.302653, 3.182446, 2.776445, 2.570582, 2.446912, 2.364624, 2.306004,
        2.262157, 2.228139, 2.200985, 2.178813, 2.160369, 2.144787, 2.131450, 2.119905,
        2.109816, 2.100922, 2.093024, 2.085963, 2.079614, 2.073873, 2.068658, 2.063899,
        2.059539, 2.055529, 2.051831, 2.048407, 2.045230, 2.042272)


def _halfwidth(summary, mode, supplied):
    n, sd = summary["n"], summary["std"]
    if mode == "provided":
        # 多条观测与直接提供的误差无法无假设地合成为均值的误差。
        if n != 1:
            raise FigureInputError("输入误差列要求每个绘制位置只有一个汇总值。重复观测请选择 SD、SEM 或 95% CI。")
        return supplied[0]
    if sd is None or mode == "none":
        return None
    if mode == "sd":
        return sd
    if mode == "sem":
        return sd / math.sqrt(n)
    df = n - 1
    z = 1.959963984540054
    critical = (_T95[df - 1] if df <= len(_T95) else
                z + (z**3 + z) / (4 * df) + (5*z**5 + 16*z**3 + 3*z) / (96 * df**2)
                + (3*z**7 + 19*z**5 + 17*z**3 - 15*z) / (384 * df**3))
    return critical * sd / math.sqrt(n)


def _group_summary(points, mode):
    values = [point[0] for point in points]
    result = _summary(values)
    halfwidth = _halfwidth(result, mode, [point[1] for point in points])
    result["error_halfwidth"] = halfwidth
    center = result["mean"]
    result["interval"] = None if halfwidth is None else [center - halfwidth, center + halfwidth]
    return result


def _number(value, precision=4):
    return f"{0 if value == 0 else value:.{precision}g}"


def _number_labels(values, precision=4):
    distinct = list(dict.fromkeys(values))
    for digits in range(precision, 18):
        labels = {value: _number(value, digits) for value in distinct}
        if len(set(labels.values())) == len(distinct):
            return labels
    return labels


def _value_labels(keys):
    keys = tuple(dict.fromkeys(keys))
    numbers = _number_labels(value for value in keys if isinstance(value, float))
    return {value: numbers[value] if isinstance(value, float) else _label(value) for value in keys}


def _xy_rows(profile, selected, mode, *, ordered):
    x, y, group, error = (selected[key] for key in ("x_col", "y_col", "group_col", "error_col"))
    columns = profile["columns"]
    if not y or columns[y]["value_kind"] != "number":
        raise FigureInputError("请选择含数值的 Y 列。")
    if mode == "provided" and (not error or columns[error]["value_kind"] != "number"):
        raise FigureInputError("请选择含非负误差半宽的数值列。")
    rows = []
    for index, row in enumerate(profile["rows"], 1):
        value = row[y]
        xv = row[x] if x else index
        gv = row[group] if group else ""
        if value is None or xv is None or gv is None:
            continue
        if ordered and x and columns[x]["value_kind"] == "datetime":
            xv = _as_time(xv)
        err = row[error] if mode == "provided" else None
        if err is not None and err < 0:
            raise FigureInputError("误差半宽不能为负数。")
        rows.append((xv, value, gv, err))
    if not rows:
        raise FigureInputError("所选列没有可共同绘制的观测值。")
    return rows


def _numeric_axis(values, *, zero=False, pad=.045):
    low, high = min(values), max(values)
    if zero:
        low, high = min(0.0, low), max(0.0, high)
    span = high - low
    if not span:
        span = abs(low) * .2 or 1
        low, high = (0, span) if zero else (low - span / 2, high + span / 2)
    low = low - pad*span if not zero or low < 0 else low
    high = high + pad*span if not zero or high > 0 else high
    if not high > low:
        return math.nextafter(low, -math.inf), math.nextafter(high, math.inf)
    return low, high


def _scaled(value, bounds):
    return (value - bounds[0]) / (bounds[1] - bounds[0])


def _ticks(bounds):
    low, high = bounds
    ideal = (high - low) / 4
    if ideal <= 1e-300:
        return list(_number_labels((low + (high-low)*(i/4) for i in range(5)), 5).items())
    power = 10 ** math.floor(math.log10(ideal))
    step = next(power * scale for scale in (1, 2, 2.5, 5, 10) if power * scale >= ideal)
    first, last = math.ceil(low / step - 1e-9), math.floor(high / step + 1e-9)
    return list(_number_labels((k * step for k in range(first, last + 1)), 5).items())


def _width(text, size):
    def advance(char):
        if unicodedata.combining(char):
            return 0
        if unicodedata.east_asian_width(char) in {"W", "F"}:
            return 1
        if char in "ilI.,:;!|' ":
            return .28
        if char in "mwMW@%":
            return .85
        return .56
    return size * sum(map(advance, text))


def _display(value):
    return " ".join(_XML.sub("", str(value)).split())


def _fit_text(text, room, size):
    _validate_pdf_text(str(text))
    text = _display(text)
    if _width(text, size) <= room:
        return text
    end = 0
    used = _width("…", size)
    for char in text:
        used += _width(char, size)
        if used > room:
            break
        end += 1
    return text[:end] + "…"


_INK = "#222B36"
_AXIS = "#647183"
_GRID = "#DDE3EA"
_WHITE = "#FFFFFF"
_VIRIDIS = ("#440154", "#482878", "#3E4989", "#31688E", "#26828E", "#1F9E89",
            "#35B779", "#6DCD59", "#B4DE2C", "#FDE725")
_DIVERGING = ("#2166AC", "#67A9CF", "#D1E5F0", "#F7F7F7", "#FDDBC7", "#EF8A62", "#B2182B")


def _rgb(color):
    return tuple(int(color[index:index+2], 16) for index in (1, 3, 5))


def _hex(rgb):
    return "#" + "".join(f"{round(channel):02X}" for channel in rgb)


def _mix(a, b, weight):
    return _hex([(1 - weight) * v + weight * w for v, w in zip(_rgb(a), _rgb(b))])


def _luminance(color):
    def linear(channel):
        value = channel / 255
        return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4

    return sum(weight * linear(channel) for weight, channel in zip((.2126, .7152, .0722), _rgb(color)))


def _gray(color):
    value = _luminance(color)
    gray = 12.92 * value if value <= .0031308 else 1.055 * value ** (1/2.4) - .055
    return _hex([gray * 255] * 3)


def _scale_color(palette, t):
    anchors = _DIVERGING if palette == "rdbu_r" else _VIRIDIS
    t = max(0.0, min(1.0, t)) * (len(anchors) - 1)
    index = min(int(t), len(anchors) - 2)
    return _mix(anchors[index], anchors[index+1], t - index)


def _encoding(labels, palette):
    labels = list(dict.fromkeys(labels))
    neutral = {label for label in labels if str(label).strip().casefold() in {"baseline", "基线", "对照"}}
    ours = {label for label in labels if str(label).strip().casefold() in {"ours", "本方法", "我们的方法"}}
    emphasis = 0
    encodings = {}
    for index, label in enumerate(labels):
        if palette == "viridis":
            color = _scale_color(palette, index / max(1, len(labels) - 1))
        else:
            color_index = 0 if label in ours else 6 if label in neutral else None
            if color_index is None:
                offset = int(bool(ours))
                color_index = (emphasis % (6 - offset) + offset)
                emphasis += 1
            color = OKABE_ITO[color_index]
        encodings[label] = (color, LINE_STYLES[(index + index // len(MARKERS)) % len(LINE_STYLES)],
                            MARKERS[index % len(MARKERS)], index % 16 < 8)
    return encodings


@dataclass
class _Scene:
    width: float
    height: float
    layers: list = field(default_factory=list)

    def path(self, points, *, fill=None, stroke=None, lw=.8, dash=(), closed=False, opacity=1):
        self.layers.append(("path", points, fill, stroke, lw, dash, closed, opacity))

    def line(self, points, color=_AXIS, lw=.8, dash=()):
        if len(points) > 1:
            self.path(points, stroke=color, lw=lw, dash=dash)

    def rect(self, x, y, width, height, *, fill, stroke=None):
        self.path([(x, y), (x+width, y), (x+width, y+height), (x, y+height)],
                  fill=fill, stroke=stroke, lw=.65, closed=True)

    def mark(self, x, y, size, shape, color, filled=True, edge=None):
        self.layers.append(("marker", x, y, size, shape, color, filled, edge))

    def text(self, x, y, value, size=8, anchor="middle", color=_INK, rotate=0):
        self.layers.append(("text", x, y, _display(value), size, anchor, color, rotate))


@dataclass
class _Plot:
    scene: _Scene
    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    def x(self, fraction):
        return self.left + fraction * self.width

    def y(self, fraction):
        return self.bottom - fraction * self.height

    def axes(self, xticks, yticks, xlabel, ylabel, *, xgrid=False):
        s = self.scene
        for position, label in yticks:
            y = self.y(position)
            s.line([(self.left, y), (self.right, y)], _GRID, .45)
            s.text(self.left - 5, y + 2.6, label, 7.3, "end")
        for position, label in xticks:
            x = self.x(position)
            if xgrid:
                s.line([(x, self.top), (x, self.bottom)], _GRID, .45)
            s.line([(x, self.bottom), (x, self.bottom + 3)], _AXIS, .55)
            s.text(x, self.bottom + 12, label, 7.3)
        s.line([(self.left, self.top), (self.left, self.bottom), (self.right, self.bottom)], _AXIS, .7)
        if xlabel:
            s.text(self.x(.5), self.bottom + 25, _fit_text(xlabel, self.width, 8.5), 8.5)
        if ylabel:
            s.text(13, self.y(.5), _fit_text(ylabel, self.height, 8.5), 8.5, rotate=-90)


def _plot(width, title, *, left=54, right=17, height=None, footer=40, legend=None):
    title = _display(title)
    top = 32 if title else 17
    plot_height = height if height is not None else max(118, width * .52)
    entries, legend_rows = [], 0
    if legend:
        if len(legend) > _MAX_LEGEND_SERIES:
            raise FigureInputError(f"图例最多容纳 {_MAX_LEGEND_SERIES} 个系列，请分成子图或减少分组。")
        inset = 12
        x, row = inset, 0
        for key, name in _value_labels(legend).items():
            _validate_pdf_text(name)
            name = _display(name)
            item_width = _width(name, 7.4) * 1.08 + 34
            if item_width > width - 2*inset:
                raise FigureInputError("系列名称无法在当前栏宽完整显示，请缩短名称或改用双栏。")
            if x + item_width > width - inset:
                x, row = inset, row + 1
            entries.append((x, row, name, legend[key]))
            x += item_width
        legend_rows = entries[-1][1] + 1
    scene = _Scene(width, top + plot_height + footer + legend_rows * 13)
    scene.rect(0, 0, scene.width, scene.height, fill=_WHITE)
    if title:
        scene.text(width / 2, 17, _fit_text(title, width - 19, 10.5), 10.5)
    plot = _Plot(scene, left, top, width - right, top + plot_height)
    for x, row, label, encoding in entries:
        y = plot.bottom + footer - 4 + row * 13
        color, dash, shape, filled = encoding
        scene.line([(x, y), (x+17, y)], color, 1.2, dash)
        scene.mark(x+8.5, y, 2.5, shape, color, filled)
        scene.text(x+22, y+2.5, label, 7.4, "start")
    return plot


def _axis_ticks(bounds):
    return [(_scaled(value, bounds), label) for value, label in _ticks(bounds)]


def _category_ticks(labels, space, *, minimum=31):
    stride = max(1, math.ceil(len(labels) / max(1, int(space // minimum))))
    room = space / len(labels) * stride - 4
    return [((index + .5) / len(labels), _fit_text(label, room, 7.3))
            for index, label in enumerate(labels) if index % stride == 0]


def _vertical_category_ticks(labels, plot):
    stride = max(1, math.ceil(len(labels) * 10 / plot.height))
    return [(1 - (i+.5) / len(labels), _fit_text(labels[i], plot.left-9, 7.3))
            for i in range(0, len(labels), stride)]


def _group_plot(chart, width, title, xlabel, ylabel, rows, mode, palette, *, by_x, by_group):
    groups = defaultdict(list)
    for x, y, group, error in rows:
        groups[(x if by_x else "", group if by_group else "")].append((y, error))
    summaries = {key: _group_summary(points, mode) for key, points in groups.items()}
    keys = list(groups)
    if chart == "bar_horizontal":
        keys.sort(key=lambda key: summaries[key]["mean"], reverse=True)
    value_labels = _value_labels(value for key in keys for value in key)
    label = lambda key: " / ".join(value_labels[v] for v in key if v != "") or "All"
    labels = [label(key) for key in keys]
    for name in value_labels.values():
        _validate_pdf_text(name)
    encoding_keys = [group if by_group else x for x, group in keys]
    encodings = _encoding(encoding_keys, palette)
    legend = encodings if by_group else None
    if not by_x and not by_group:
        xlabel = None
    if chart == "bar_horizontal":
        all_values = [value for summary in summaries.values() for value in (summary["interval"] or [summary["mean"]])]
        left = min(width * .39, max(36, 10 + max(_width(_display(name), 7.3) for name in labels)))
        plot = _plot(width, title, left=left, right=17,
                     height=min(650, max(42, 17 * len(keys))), footer=35, legend=legend)
        # 在绘图区内给数值留白，负值标注不会压到类别标签上。
        low, high = _numeric_axis(all_values, zero=True, pad=0)
        annotation = max(_width(_number(summary["mean"]), 7.3) for summary in summaries.values())
        margin = (annotation+9) / plot.width if len(keys) <= 40 else .03
        left_pad = margin if low < 0 else 0
        right_pad = margin if high > 0 else 0
        span = (high - low) / (1 - left_pad - right_pad)
        bounds = low - span * left_pad, high + span * right_pad
        s = plot.scene
        to_x = lambda value: plot.x(_scaled(value, bounds))
        plot.axes(_axis_ticks(bounds), _vertical_category_ticks(labels, plot), ylabel, None, xgrid=True)
        zero = to_x(0)
        s.line([(zero, plot.top), (zero, plot.bottom)], _AXIS, .85)
        thickness = plot.height / len(keys) * .60
        for index, key in enumerate(keys):
            summary = summaries[key]
            color = encodings[encoding_keys[index]][0]
            y = plot.top + (index + .5) * plot.height / len(keys)
            end = to_x(summary["mean"])
            s.rect(min(zero, end), y-thickness/2, abs(end-zero), thickness, fill=color)
            if summary["interval"]:
                lo, hi = map(to_x, summary["interval"])
                s.line([(lo, y), (hi, y)], _INK, .65)
                for x in (lo, hi):
                    s.line([(x, y-2), (x, y+2)], _INK, .65)
            if len(keys) <= 40:
                # 数值沿着误差端点向外放置。
                sign = 1 if summary["mean"] >= 0 else -1
                interval = summary["interval"]
                endpoint = to_x(max(interval) if sign > 0 else min(interval)) if interval else end
                s.text(endpoint + sign * 4, y + 2.6, _number(summary["mean"]), 7.3,
                       "start" if sign > 0 else "end")
        return s, keys, summaries

    all_values = [point[0] for points in groups.values() for point in points]
    all_values.extend(value for summary in summaries.values() for value in (summary["interval"] or []))
    bounds = _numeric_axis(all_values)
    plot = _plot(width, title, left=_numeric_margin(bounds), legend=legend)
    s = plot.scene
    plot.axes(_category_ticks(labels, plot.width), _axis_ticks(bounds), xlabel, ylabel)
    to_y = lambda value: plot.y(_scaled(value, bounds))
    slot = plot.width / len(keys)
    for index, key in enumerate(keys):
        center = plot.x((index + .5) / len(keys))
        summary = summaries[key]
        color, _, shape, filled = encodings[encoding_keys[index]]
        half = min(12, slot * .30)
        if chart == "box_strip":
            q1, q3 = to_y(summary["q1"]), to_y(summary["q3"])
            s.line([(center, to_y(summary["whisker_high"])), (center, to_y(summary["whisker_low"]))], color)
            for whisker in ("whisker_low", "whisker_high"):
                y = to_y(summary[whisker])
                s.line([(center-half/2, y), (center+half/2, y)], color)
            s.rect(center-half, q3, half*2, q1-q3, fill=_mix(color, _WHITE, .84), stroke=color)
        for i, (value, _) in enumerate(groups[key]):
            jitter = 0 if len(groups[key]) == 1 else ((i * .6180339887498949 + .5) % 1 - .5) * 2
            s.mark(center + jitter*half, to_y(value), max(.75, min(2.2, slot*.12)), shape, color, filled)
        if summary["interval"]:
            lo, hi = map(to_y, summary["interval"])
            s.line([(center, lo), (center, hi)], _INK, .75)
            for y in (lo, hi):
                s.line([(center-half/2, y), (center+half/2, y)], _INK, .75)
        y = to_y(summary["median" if chart == "box_strip" else "mean"])
        s.line([(center-half, y), (center+half, y)], _INK, 1.2)
    return s, keys, summaries


def _numeric_margin(bounds):
    return max(44, 33 + max((_width(label, 7.3) for _, label in _ticks(bounds)), default=0))


def _line_plot(width, title, xlabel, ylabel, rows, mode, palette, x_kind):
    labels = list(dict.fromkeys(x for x, *_ in rows))
    category = {value: index for index, value in enumerate(labels)} if x_kind == "category" else {}
    series = defaultdict(lambda: defaultdict(list))
    for x, value, group, error in rows:
        series[group][category[x] if category else x].append((value, error))
    summaries = {group: [(x, _group_summary(points, mode)) for x, points in sorted(samples.items())]
                 for group, samples in series.items()}
    all_y = [y for _, y, _, _ in rows]
    all_y.extend(value for points in summaries.values() for _, item in points for value in item["interval"] or [])
    xb = _numeric_axis([category[x] if category else x for x in labels], pad=.035)
    yb = _numeric_axis(all_y)
    encodings = _encoding(series, palette)
    plot = _plot(width, title, left=_numeric_margin(yb), legend=encodings if encodings.keys() != {""} else None)
    to_x = lambda x: plot.x(_scaled(x, xb))
    to_y = lambda y: plot.y(_scaled(y, yb))
    if category:
        shown = _category_ticks([_label(x) for x in labels], plot.width)
        xticks = [(_scaled(round(pos*len(labels) - .5), xb), label) for pos, label in shown]
    elif x_kind == "datetime":
        span = xb[1] - xb[0]
        pattern = "%H:%M:%S" if span < 3600 else "%m-%d %H:%M" if span < 86400 * 2 else "%Y-%m-%d"
        picks = [min(labels), max(labels)]
        if plot.width > 255 and max(labels) != min(labels):
            picks.insert(1, (picks[0] + picks[-1]) / 2)
        xticks = [(_scaled(x, xb), datetime.fromtimestamp(x, timezone.utc).strftime(pattern))
                  for x in dict.fromkeys(picks)]
    else:
        xticks = _axis_ticks(xb)
    plot.axes(xticks, _axis_ticks(yb), xlabel, ylabel)
    s = plot.scene
    for group, groups in summaries.items():
        color = encodings[group][0]
        for has_interval, chunk in groupby(groups, key=lambda pair: pair[1]["interval"] is not None):
            if not has_interval:
                continue
            chunk = list(chunk)
            lower = [(to_x(x), to_y(item["interval"][0])) for x, item in chunk]
            upper = [(to_x(x), to_y(item["interval"][1])) for x, item in chunk]
            if len(chunk) > 1:
                s.path(lower + upper[::-1], fill=color, closed=True, opacity=.20)
            else:
                s.line([lower[0], upper[0]], color, 1)
    for group, groups in summaries.items():
        color, dash, shape, filled = encodings[group]
        points = [(to_x(x), to_y(item["mean"])) for x, item in groups]
        s.line(points, color, 1.25, dash)
        for x, y in points:
            s.mark(x, y, 2.05, shape, color, filled, edge=_mix(color, _INK, .30))
    group_labels = _value_labels(series)
    flat = [{"group": group_labels[group], "x": labels[x] if category else x, **summary}
            for group, groups in summaries.items() for x, summary in groups]
    return s, flat


def _scatter_plot(width, title, xlabel, ylabel, rows, palette):
    xs = [x for x, *_ in rows]
    ys = [y for _, y, *_ in rows]
    if any(not isinstance(x, (int, float)) for x in xs):
        raise FigureInputError("相关性图需要数值或日期 X 列。")
    fit = []
    computed = {"pearson_r": None, "r_squared": None, "takeaway": "常量列无法计算相关系数，已省略线性拟合。"}
    annotation = "Pearson r and R² undefined (constant column)"
    if len(set(xs)) > 1 and len(set(ys)) > 1:
        # 先平移到首个观测，再中心化和缩放，避免大偏移或极小方差污染回归。
        x0, y0 = xs[0], ys[0]
        shifted_x, shifted_y = [x - x0 for x in xs], [y - y0 for y in ys]
        xc, yc = stats.fmean(shifted_x), stats.fmean(shifted_y)
        dx, dy = [x - xc for x in shifted_x], [y - yc for y in shifted_y]
        sx, sy = max(map(abs, dx)), max(map(abs, dy))
        nx, ny = [x / sx for x in dx], [y / sy for y in dy]
        xx, yy = math.fsum(x*x for x in nx), math.fsum(y*y for y in ny)
        xy = math.fsum(x*y for x, y in zip(nx, ny))
        r = max(-1.0, min(1.0, xy / math.sqrt(xx * yy)))
        normalized_slope = xy / xx
        fit = [(x, y0 + (yc + ((x-x0-xc) / sx) * normalized_slope * sy)) for x in (min(xs), max(xs))]
        slope = normalized_slope * sy / sx
        intercept = y0 + yc - slope * (x0 + xc)
        annotation = f"Pearson r = {_number(r)}, R² = {_number(r*r)}"
        computed = {"pearson_r": r, "r_squared": r*r, "takeaway": annotation,
                    "slope": slope if math.isfinite(slope) else None,
                    "intercept": intercept if math.isfinite(intercept) else None}
    xb, yb = _numeric_axis(xs), _numeric_axis(ys + [value for _, value in fit])
    encodings = _encoding([group for _, _, group, _ in rows], palette)
    plot = _plot(width, title, left=_numeric_margin(yb), legend=encodings if encodings.keys() != {""} else None)
    to_x = lambda x: plot.x(_scaled(x, xb))
    to_y = lambda y: plot.y(_scaled(y, yb))
    plot.axes(_axis_ticks(xb), _axis_ticks(yb), xlabel, ylabel)
    s = plot.scene
    s.line([(to_x(x), to_y(y)) for x, y in fit], _INK, .9, (4, 2))
    for x, y, group, _ in rows:
        color, _, shape, filled = encodings[group]
        s.mark(to_x(x), to_y(y), 2.25, shape, color, filled)
    annotation = f"{annotation} (n = {len(rows)})"
    size = min(7.6, (plot.width-6) / _width(annotation, 1))
    s.rect(plot.left+3, plot.top+3, _width(annotation, size)+4, 11, fill=_WHITE)
    s.text(plot.left+5, plot.top+11, annotation, size, "start")
    return s, computed


def _validate_grid_size(row_labels, col_labels):
    if len(row_labels) * len(col_labels) > _MAX_HEATMAP_CELLS:
        raise FigureInputError(f"热力图网格最多包含 {_MAX_HEATMAP_CELLS} 个单元格（含空格），请减少行列或分图。")


def _heatmap(profile, selected, width, title, palette):
    x, y, group = (selected[key] for key in ("x_col", "y_col", "group_col"))
    columns = profile["columns"]
    cells = defaultdict(list)
    row_labels, col_labels = {}, {}
    if group and x and y and len({group, x, y}) == 3:
        if columns[y]["value_kind"] != "number":
            raise FigureInputError("长格式热力图需要数值 Y 列作为单元格数值。")
        for row in profile["rows"]:
            if any(row[key] is None for key in (x, y, group)):
                continue
            row_labels[row[group]] = None
            col_labels[row[x]] = None
            cells[row[group], row[x]].append(row[y])
        _validate_grid_size(row_labels, col_labels)
        horizontal, vertical = x, group
    else:
        measures = [name for name, info in columns.items() if info["value_kind"] == "number"
                    and name not in {x, selected["error_col"]}]
        if not measures:
            raise FigureInputError("热力图至少需要一列数值。")
        col_labels = dict.fromkeys(measures)
        wide_rows = [(row[x] if x else index, row) for index, row in enumerate(profile["rows"], 1)
                     if not x or row[x] is not None]
        row_labels = dict.fromkeys(key for key, _ in wide_rows)
        _validate_grid_size(row_labels, col_labels)
        for key, row in wide_rows:
            for name in measures:
                if row[name] is not None:
                    cells[key, name].append(row[name])
        horizontal, vertical = "Metrics", x or "Row"
    if not cells:
        raise FigureInputError("热力图没有有效单元格。")
    for labels in (row_labels, col_labels):
        if all(isinstance(label, (int, float)) for label in labels):
            keys = sorted(labels)
            labels.clear()
            labels.update(dict.fromkeys(keys))
    displayed = {key: stats.fmean(values) for key, values in cells.items()}
    lo, hi = min(displayed.values()), max(displayed.values())
    if palette == "rdbu_r":
        halfspan = max(abs(lo), abs(hi))
        lo, hi = -halfspan, halfspan
    middle = lo + (hi-lo)/2
    ticks = {lo: 0, hi: 1} if lo != hi else {lo: .5}
    if lo < middle < hi:
        ticks[middle] = .5
    value_labels = _number_labels([*displayed.values(), *ticks], precision=3)
    scale_ticks = [(fraction, value_labels[value]) for value, fraction in sorted(ticks.items())]
    row_names = list(_value_labels(row_labels).values())
    col_names = list(_value_labels(col_labels).values())
    for label in (*row_names, *col_names):
        _validate_pdf_text(label)
    left = min(width*.35, max(46, 11 + max(_width(_display(label), 7.3) for label in row_names)))
    right = max(42, 23 + max(_width(label, 6.8) for _, label in scale_ticks))
    plot = _plot(width, title, left=left, right=right, footer=34,
                 height=min(560, max(50, len(row_labels) * 19)))
    s = plot.scene
    cw, ch = plot.width / len(col_labels), plot.height / len(row_labels)
    indexed = []
    # 缺失单元格共享背景。只遍历有数据的坐标，稀疏矩阵开销随观测数增长。
    s.rect(plot.left, plot.top, plot.width, plot.height, fill="#EBEEF2")
    row_order = {label: i for i, label in enumerate(row_labels)}
    col_order = {label: i for i, label in enumerate(col_labels)}
    keys = sorted(displayed, key=lambda key: (row_order[key[0]], col_order[key[1]]))
    for row, col in keys:
        i, j = row_order[row], col_order[col]
        value = displayed[row, col]
        xpos, ypos = plot.left + j*cw, plot.top + i*ch
        color = _scale_color(palette, (value-lo)/(hi-lo) if hi != lo else .5)
        label = value_labels[value]
        indexed.append({"row": i, "col": j, "value": value, "count": len(cells[row, col])})
        s.rect(xpos, ypos, cw, ch, fill=color, stroke=_WHITE if cw >= 3 and ch >= 3 else None)
        if min(cw, ch) >= 7 and _width(label, 5) <= cw-2:
            size = min(7.4, ch*.65, (cw-2) / _width(label, 1))
            ink = _INK if _luminance(color) > .30 else _WHITE
            s.text(xpos+cw/2, ypos+ch/2 + size*.32, label, size, color=ink)
    for pos, label in _vertical_category_ticks(row_names, plot):
        s.text(left-5, plot.y(pos)+2.5, label, 7.3, "end")
    for pos, label in _category_ticks(col_names, plot.width):
        s.text(plot.x(pos), plot.bottom+12, label, 7.3)
    s.text(plot.x(.5), plot.bottom+25, _fit_text(horizontal, plot.width, 8.5), 8.5)
    s.text(10, plot.y(.5), _fit_text(vertical, plot.height, 8.5), 8.5, rotate=-90)
    strips = 64 if lo != hi else 1
    for index in range(strips):
        color = _scale_color(palette, 1-index/(strips-1) if strips > 1 else .5)
        s.rect(plot.right+6, plot.top+plot.height*index/strips, 7, plot.height/strips+.03, fill=color)
    for fraction, label in scale_ticks:
        s.text(plot.right+16, plot.y(fraction)+2.5, label, 6.8, "start")
    return s, {"row_labels": row_names, "col_labels": col_names, "cells": indexed}, sum(map(len, cells.values()))


def _marker_points(x, y, r, shape):
    if shape == "s":
        return [(x-r, y-r), (x+r, y-r), (x+r, y+r), (x-r, y+r)]
    if shape == "^":
        return [(x, y-r*1.22), (x+r, y+r*.8), (x-r, y+r*.8)]
    return [(x, y-r*1.18), (x+r, y), (x, y+r*1.18), (x-r, y)]


def _svg_text(text):
    # 保留显示文本，同时使文档源码中的标记和 URI 模式始终惰性。
    escaped = escape(_display(text)).replace("=", "&#61;")
    return re.sub(r"(?i)javascript:", lambda match: match[0][:-1] + "&#58;", escaped)


def _svg(scene, grayscale, title, typography):
    paint = _gray if grayscale else lambda color: color
    font = ("Times New Roman, Songti SC, SimSun, Noto Serif CJK SC, serif" if typography
            else "Helvetica, Arial, PingFang SC, Noto Sans CJK SC, sans-serif")
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="{scene.width/72:g}in" '
           f'height="{scene.height/72:.8g}in" viewBox="0 0 {scene.width:g} {scene.height:g}">',
           f"<title>{_svg_text(title)}</title>",
           f'<g font-family="{font}" stroke-linecap="round" stroke-linejoin="round">']
    for kind, *layer in scene.layers:
        if kind == "text":
            x, y, text, size, anchor, color, rotate = layer
            transform = f' transform="rotate({rotate} {x:.3f} {y:.3f})"' if rotate else ""
            svg.append(f'<text x="{x:.3f}" y="{y:.3f}" font-size="{size:.3f}" text-anchor="{anchor}" '
                       f'fill="{paint(color)}"{transform}>{_svg_text(text)}</text>')
            continue
        if kind == "marker":
            x, y, size, shape, color, filled, edge = layer
            fill, stroke = color if filled else _WHITE, edge or color
            if shape == "o":
                svg.append(f'<circle cx="{x:.3f}" cy="{y:.3f}" r="{size:.3f}" '
                           f'fill="{paint(fill)}" stroke="{paint(stroke)}" stroke-width=".65"/>')
                continue
            points, lw, dash, closed, opacity = _marker_points(x, y, size, shape), .65, (), True, 1
        else:
            points, fill, stroke, lw, dash, closed, opacity = layer
        path = "M" + " L".join(f"{x:.3f} {y:.3f}" for x, y in points) + (" Z" if closed else "")
        dash_attr = f' stroke-dasharray="{" ".join(map(str, dash))}"' if dash else ""
        opacity_attr = f' fill-opacity="{opacity:g}"' if opacity < 1 else ""
        svg.append(f'<path d="{path}" fill="{paint(fill) if fill else "none"}" '
                   f'stroke="{paint(stroke) if stroke else "none"}" stroke-width="{lw}"{dash_attr}{opacity_attr}/>')
    return "\n".join([*svg, "</g>", "</svg>"])


_PDF_CJK = {
    "SC": ("STSong-Light", "UniGB-UCS2-H", "GB1", 2),
    "JP": ("HeiseiMin-W3", "UniJIS-UCS2-H", "Japan1", 2),
    "KR": ("HYSMyeongJo-Medium", "UniKS-UCS2-H", "Korea1", 1),
}
# 使用 Adobe-GB1-2、Adobe-Japan1-2 和 Adobe-Korea1-1 的可验证子集。
# GBK / CP949 中以下字符没有对应增补版本的水平 CID。EUC-JP 只取双字节平面。
_PDF_CJK_CODECS = {
    "SC": ("gbk", frozenset("·ńňɑɡ凉秊裏隣兀︱︳︴︵︶︷︸︹︺︻︼︽︾︿﹀﹁﹂﹃﹄")),
    "JP": ("euc_jp", frozenset()),
    "KR": ("cp949", frozenset("\u00ad®·ː―€∼≪≫⊙")),
}
_PDF_TEXT_ERROR = "内置 PDF 字体无法无损写入部分字符。请将其改为 ASCII 或受支持的 BMP 字符后重试。"


def _pdf_string(text):
    data = text.encode("cp1252")
    literal = "".join(chr(b) if 32 <= b <= 126 and b not in (40, 41, 92) else f"\\{b:03o}" for b in data)
    return f"({literal})"


def _preferred_pdf_font(text):
    if re.search(r"[\u3040-\u30ff]", text):
        return "JP"
    if re.search(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]", text):
        return "KR"
    return "SC"


@lru_cache(maxsize=4096)
def _pdf_font(char, cjk):
    code = ord(char)
    if code > 0xFFFF or code < 0x20 or code == 0x7F:
        raise FigureInputError(_PDF_TEXT_ERROR)
    try:
        char.encode("cp1252")
    except UnicodeEncodeError:
        pass
    else:
        return "F1"
    for font in (cjk, *(font for font in _PDF_CJK if font != cjk)):
        codec, excluded = _PDF_CJK_CODECS[font]
        if char in excluded:
            continue
        try:
            encoded = char.encode(codec)
        except UnicodeEncodeError:
            continue
        if len(encoded) == 2:
            return font
    raise FigureInputError(_PDF_TEXT_ERROR)


def _validate_pdf_text(text):
    cjk = _preferred_pdf_font(text)
    for char in set(text):
        if not char.isspace():
            _pdf_font(char, cjk)


def _pdf_to_unicode(chars):
    lines = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
             "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
             "/CMapName /FigureUnicode def", "/CMapType 2 def",
             "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
    codes = sorted(f"{ord(char):04X}" for char in chars)
    for start in range(0, len(codes), 100):
        chunk = codes[start:start+100]
        lines.extend([f"{len(chunk)} beginbfchar", *(f"<{code}> <{code}>" for code in chunk), "endbfchar"])
    lines.extend(("endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"))
    return "\n".join(lines).encode("ascii")


def _pdf_stream(content):
    return f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream"


def _pdf(scene, grayscale, typography):
    # 屏幕坐标向下，PDF 用户坐标向上。颜色、路径和文本分别以绘图运算符写入。
    def paint(color, stroke=False):
        rgb = _rgb(_gray(color) if grayscale else color)
        return " ".join(f"{value/255:.5f}" for value in rgb) + (" RG" if stroke else " rg")

    def path_point(x, y):
        return f"{x:.3f} {scene.height-y:.3f}"

    def path_style(fill, stroke, lw, dash):
        commands = []
        if fill:
            commands.append(paint(fill))
        if stroke:
            commands.extend((paint(stroke, True), f"{lw} w", f"[{' '.join(map(str, dash))}] 0 d"))
        return commands

    def operator(fill, stroke):
        return "B" if fill and stroke else "f" if fill else "S"

    used_fonts = defaultdict(set)
    alphas = {}
    content = ["1 J 1 j"]
    for kind, *layer in scene.layers:
        if kind == "text":
            x, y, label, size, anchor, color, rotate = layer
            width = _width(label, size)
            distance = {"start": 0, "middle": -width/2, "end": -width}[anchor]
            cosine, sine = (0, 1) if rotate == -90 else (1, 0)
            cjk = _preferred_pdf_font(label)
            content.append(paint(color))
            for font, chars in groupby(label, key=lambda char: _pdf_font(char, cjk)):
                run = "".join(chars)
                if font == "F1":
                    payload = _pdf_string(run)
                else:
                    used_fonts[font].update(run)
                    payload = "<" + run.encode("utf-16-be").hex().upper() + ">"
                start = f"{x+distance*cosine:.3f} {scene.height-y+distance*sine:.3f}"
                content.append(f"BT /{font} {size:.3f} Tf {cosine} {sine} {-sine} {cosine} {start} Tm {payload} Tj ET")
                distance += _width(run, size)
            continue
        if kind == "marker":
            x, y, radius, shape, color, filled, edge = layer
            fill, stroke = color if filled else _WHITE, edge or color
            lw, dash, closed, opacity = .65, (), True, 1
            if shape == "o":
                delta = radius * .5522847498307936
                content.extend(path_style(fill, stroke, lw, dash))
                content.append(path_point(x+radius, y) + " m")
                curves = (
                    ((x+radius, y+delta), (x+delta, y+radius), (x, y+radius)),
                    ((x-delta, y+radius), (x-radius, y+delta), (x-radius, y)),
                    ((x-radius, y-delta), (x-delta, y-radius), (x, y-radius)),
                    ((x+delta, y-radius), (x+radius, y-delta), (x+radius, y)),
                )
                content.extend(" ".join(path_point(*point) for point in curve) + " c" for curve in curves)
                content.append("h B")
                continue
            points = _marker_points(x, y, radius, shape)
        else:
            points, fill, stroke, lw, dash, closed, opacity = layer
        if opacity < 1:
            name = alphas.setdefault(opacity, f"A{len(alphas)}")
            content.append(f"q /{name} gs")
        content.extend(path_style(fill, stroke, lw, dash))
        start, *remaining = points
        content.append(path_point(*start) + " m")
        content.extend(path_point(*point) + " l" for point in remaining)
        if closed:
            content.append("h")
        content.append(operator(fill, stroke))
        if opacity < 1:
            content.append("Q")

    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"", _pdf_stream(("\n".join(content) + "\n").encode("ascii"))]
    base = "Times-Roman" if typography else "Helvetica"
    objects.append(f"<< /Type /Font /Subtype /Type1 /BaseFont /{base} /Encoding /WinAnsiEncoding >>".encode("ascii"))
    resources = ["/F1 5 0 R"]
    for key, chars in used_fonts.items():
        name, cmap, collection, supplement = _PDF_CJK[key]
        type0, cid, descriptor, unicode_map = range(len(objects)+1, len(objects)+5)
        resources.append(f"/{key} {type0} 0 R")
        objects.extend([
            (f"<< /Type /Font /Subtype /Type0 /BaseFont /{name}-{cmap} /Encoding /{cmap} "
             f"/DescendantFonts [{cid} 0 R] /ToUnicode {unicode_map} 0 R >>").encode("ascii"),
            (f"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /{name} /CIDSystemInfo "
             f"<< /Registry (Adobe) /Ordering ({collection}) /Supplement {supplement} >> "
             f"/DW 1000 /FontDescriptor {descriptor} 0 R >>").encode("ascii"),
            (f"<< /Type /FontDescriptor /FontName /{name} /Flags 4 /FontBBox [-250 -250 1250 1100] "
             "/ItalicAngle 0 /Ascent 880 /Descent -120 /CapHeight 720 /StemV 80 >>").encode("ascii"),
            _pdf_stream(_pdf_to_unicode(chars)),
        ])
    graphics = " ".join(f"/{name} << /Type /ExtGState /ca {alpha:g} >>" for alpha, name in alphas.items())
    objects[2] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {scene.width:.4f} {scene.height:.4f}] "
                  f"/Resources << /Font << {' '.join(resources)} >> /ExtGState << {graphics} >> >> "
                  "/Contents 4 0 R >>").encode("ascii")

    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        result.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    result.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(result)


_MATPLOTLIB_PROGRAM = r'''
def luminance_gray(color):
    """线性化 sRGB 后计算相对亮度，再编码回 sRGB。"""
    rgb = [int(color[i:i+2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb]
    level = sum(weight * c for weight, c in zip((.2126, .7152, .0722), lin))
    value = 12.92 * level if level <= .0031308 else 1.055 * level ** (1/2.4) - .055
    return (value, value, value)


def draw(grayscale=False):
    # 图层按点坐标保存，字体、线宽、标记和图层可直接调整。
    matplotlib.rcParams.update({
        "font.family": FONTS, "pdf.fonttype": 42, "svg.fonttype": "none",
        "axes.unicode_minus": False, "text.usetex": False,
    })
    fig, ax = plt.subplots(figsize=(WIDTH_IN, HEIGHT_IN), layout="none")
    ax.set_position([0, 0, 1, 1])
    ax.set_xlim(0, WIDTH_IN * 72)
    ax.set_ylim(HEIGHT_IN * 72, 0)
    ax.set_axis_off()

    def paint(color):
        if isinstance(color, int):
            color = OKABE_ITO[color]
        return "none" if color is None else luminance_gray(color) if grayscale else color

    for zorder, (kind, *layer) in enumerate(LAYERS, 1):
        if kind == "text":
            x, y, label, size, anchor, color, rotate = layer
            ax.text(x, y, label, fontsize=size, color=paint(color), rotation=-rotate,
                    ha={"start": "left", "middle": "center", "end": "right"}[anchor],
                    va="baseline", parse_math=False, zorder=zorder)
        elif kind == "marker":
            x, y, size, shape, color, filled, edge = layer
            ax.plot([x], [y], linestyle="none", marker=MARKERS[shape], markersize=size*2,
                    markerfacecolor=paint(color if filled else "#FFFFFF"),
                    markeredgecolor=paint(edge or color), markeredgewidth=.65, zorder=zorder)
        else:
            points, fill, stroke, width, line_style, closed, opacity = layer
            dash = LINE_STYLES[line_style] if isinstance(line_style, int) else line_style
            vertices = [*points, points[0]] if closed else points
            codes = [VectorPath.MOVETO] + [VectorPath.LINETO] * (len(points)-1)
            if closed:
                codes.append(VectorPath.CLOSEPOLY)
            face = matplotlib.colors.to_rgba(paint(fill), alpha=opacity) if opacity < 1 else paint(fill)
            ax.add_patch(PathPatch(VectorPath(vertices, codes), facecolor=face,
                                   edgecolor=paint(stroke), linewidth=width,
                                   linestyle=(0, dash) if dash else "-", capstyle="round",
                                   joinstyle="round", zorder=zorder))
    return fig


def main():
    out = FilePath(__file__).with_suffix("")
    fig = draw(GRAYSCALE_PREVIEW)
    for extension in ("svg", "pdf"):
        fig.savefig(out.with_name(out.name + "-mpl." + extension))
    plt.close(fig)
    # 同时输出灰度自检页，检查线型和标记是否仍能独立区分数据。
    proof = draw(True)
    proof.savefig(out.with_name(out.name + "-mpl-gray.pdf"))
    plt.close(proof)


if __name__ == "__main__":
    main()
'''


def _matplotlib(scene, grayscale, venue, column):
    preferred = (["Times New Roman", "Songti SC", "SimSun", "Noto Serif CJK SC"] if venue == "chinese_core"
                 else ["Helvetica", "Arial", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC"])
    fonts = preferred + ["Hiragino Sans", "Apple SD Gothic Neo", "Noto Sans CJK JP",
                         "Noto Sans CJK KR", "WenQuanYi Zen Hei", "DejaVu Sans"]

    def color_ref(color):
        return OKABE_ITO.index(color) if color in OKABE_ITO else color

    layers = []
    for kind, *layer in scene.layers:
        if kind == "text":
            x, y, label, size, anchor, color, rotate = layer
            layers.append((kind, x, y, label, size, anchor, color_ref(color), rotate))
        elif kind == "marker":
            x, y, size, shape, color, filled, edge = layer
            layers.append((kind, x, y, size, MARKERS.index(shape), color_ref(color), filled, color_ref(edge)))
        else:
            points, fill, stroke, lw, dash, closed, opacity = layer
            style = LINE_STYLES.index(dash) if dash in LINE_STYLES else dash
            layers.append((kind, points, color_ref(fill), color_ref(stroke), lw, style, closed, opacity))
    source = (
        "#!/usr/bin/env python3\n"
        '"""论文图矢量复现脚本。安装 matplotlib（3.8+）后直接运行。"""\n'
        "from pathlib import Path as FilePath\n\n"
        "import matplotlib\n"
        "matplotlib.use('Agg')\n"
        "from matplotlib import pyplot as plt\n"
        "from matplotlib.path import Path as VectorPath\n"
        "from matplotlib.patches import PathPatch\n\n"
        f"VENUE = {venue!r}\nCOLUMN = {column!r}\nVENUE_WIDTHS_IN = {pformat(VENUE_SPECS)}\n"
        "WIDTH_IN = VENUE_WIDTHS_IN[VENUE][COLUMN]\n"
        f"HEIGHT_IN = {scene.height/72!r}\nGRAYSCALE_PREVIEW = {grayscale!r}\n"
        f"OKABE_ITO = {OKABE_ITO!r}\nLINE_STYLES = {LINE_STYLES!r}\nMARKERS = {MARKERS!r}\n"
        f"FONTS = {fonts!r}\n\n"
        "# 图层保存计算后的点坐标。颜色、线型与标记中的整数引用上面的样式表。\n"
        f"LAYERS = {pformat(layers, width=110, compact=True)}\n"
    )
    return source + _MATPLOTLIB_PROGRAM


def _latex_escape(text):
    special = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "#": r"\#", "$": r"\$",
               "%": r"\%", "&": r"\&", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(special.get(char, char) for char in _display(text))


def _caption(chart, n, mode, defined, expected, takeaway, *, chinese, correlation_defined):
    # 英文模板使用 ASCII 字符，常见 pdfLaTeX 模板可直接编译。
    detail = {
        "none": "Points are observed values. No error interval is shown.",
        "sd": "Error intervals show sample standard deviation (SD).",
        "sem": "Error intervals show the standard error of the mean (SEM).",
        "ci95": "Error intervals show two-sided 95 percent Student t confidence intervals for the mean.",
        "provided": "Error intervals show the supplied half-widths. The data source defines their interpretation.",
    }
    if chart == "box_strip":
        error = ("点为原始观测。箱体为四分位距，箱须为 1.5 倍 IQR 内的极端观测。" if chinese else
                 "Points are observed values. Boxes show the IQR and whiskers extend to observations within 1.5 IQR.")
    elif chart == "heatmap":
        error = ("单元格显示有效数值的均值。空白单元格表示无观测。" if chinese else
                 "Cells show means of observed values. Empty cells have no observations.")
    elif chart == "scatter_reg":
        if correlation_defined:
            error = ("点为实测值，虚线代表 OLS 线性拟合。" if chinese else
                     "Points are observed values. The dashed line shows the OLS fit.")
            error += f" {takeaway.replace('R²', 'R-squared')}."
        else:
            error = ("点为实测值。常量列无法计算相关系数，图中未绘制拟合线。" if chinese else
                     "Points are observed values. A constant column makes correlation undefined. The plot omits the OLS fit.")
    else:
        if mode == "none" and chart != "strip_dot":
            error = "各绘制位置显示均值，未绘制误差区间。" if chinese else "Means are shown without error intervals."
        elif mode != "none" and not defined:
            error = "误差区间不可估计或数据未提供。" if chinese else "No error interval could be estimated or was supplied."
        else:
            error = f"{_ERROR_LABELS[mode]}。" if chinese else detail[mode]
        if 0 < defined < expected:
            error += (" 仅在可估计或已提供的位置绘制。" if chinese else
                      " Intervals appear only where estimable or supplied.")
    n_description = f"绘制的数值观测共 n = {n}。" if chinese else f"Plotted numeric observations: n = {n}."
    return f"{n_description} {error}"


def render_publication_figure(spec: dict) -> dict:
    """审计后使用单一矢量场景生成 SVG、PDF、Matplotlib 和 LaTeX。"""
    if not isinstance(spec, dict):
        raise FigureInputError("配图规格须为对象。")
    profile = parse_tabular_data(spec.get("raw_text", ""))
    goal = spec.get("goal", "compare_groups")
    venue, column = spec.get("venue", "neurips"), spec.get("column", "single")
    if _text(venue) not in VENUE_SPECS or _text(column) not in {"single", "double"}:
        raise FigureInputError("请选择支持的投稿目标和栏宽。")
    title = _text(spec.get("title", ""))
    if len(title) > 300:
        raise FigureInputError("图表标题最多为 300 字符。")
    _validate_pdf_text(title)
    figure_id = spec.get("figure_id", "paper_figure")
    if not isinstance(figure_id, str) or not _ID.fullmatch(figure_id):
        raise FigureInputError("图 ID 格式无效。")
    mode = spec.get("error_mode", "sd")
    if _text(mode) not in _ERROR_LABELS:
        raise FigureInputError("请选择受支持的误差口径。")
    selected = {key: _text(spec[key]) if spec[key] is not None else None
                for key in ("x_col", "y_col", "group_col", "error_col") if key in spec}
    chart_request = spec.get("chart", spec.get("requested_chart"))
    for name in ("grayscale_preview", "allow_override", "y_truncated", "dual_y"):
        if name in spec and type(spec[name]) is not bool:
            raise FigureInputError("开关选项须为布尔值。")
    audit = advise_figure(profile, goal, chart_request, spec.get("palette"),
                         spec.get("y_truncated", False), spec.get("dual_y", False), columns=selected)
    pitfalls = audit["pitfalls"]
    if any(item["severity"] == "block" for item in pitfalls) and not spec.get("allow_override", False):
        return {"error": "发现阻断项。请依据修正建议调整选项后再出图。",
                "pitfalls": pitfalls, "recommended_chart": audit["recommended_chart"]}
    selected = audit["recommended_columns"]
    chart = _CHART_ALIASES.get(chart_request, chart_request)
    if chart not in CHART_REASONS:
        chart = audit["recommended_chart"]
    palette = (spec.get("palette") or "").lower()
    if chart == "heatmap":
        palette = "rdbu_r" if palette == "rdbu_r" else "viridis"
    else:
        palette = "viridis" if palette == "viridis" else "okabe-ito"
    width_in = VENUE_SPECS[venue][column]
    width = width_in * 72
    x, y, group = (selected[key] for key in ("x_col", "y_col", "group_col"))
    x_kind = profile["columns"][x]["value_kind"] if x else "number"
    ylabel, xlabel = y, x or group
    if chart == "line_band":
        xlabel = x or "Observation"
    if x_kind == "datetime" and chart in {"line_band", "scatter_reg"}:
        xlabel += " (UTC)" if chart == "line_band" else " (UTC seconds)"
    computed = {}
    if chart == "heatmap":
        scene, computed, n = _heatmap(profile, selected, width, title, palette)
        computed["takeaway"] = f"{len(computed['cells'])} 个单元格有有效数值。"
        summaries = []
    else:
        if chart in {"box_strip", "scatter_reg"}:
            mode = "none"
        if chart == "scatter_reg" and (x is None or x == y):
            raise FigureInputError("相关性图需要两列不同的数值或日期变量。")
        ordered = chart in {"line_band", "scatter_reg"}
        used = selected if ordered else dict(zip(("x_col", "group_col"), _group_columns(selected))) | {
            "y_col": selected["y_col"], "error_col": selected["error_col"]}
        rows = _xy_rows(profile, used, mode, ordered=ordered)
        n = len(rows)
        if chart == "line_band":
            scene, summaries = _line_plot(width, title, xlabel, ylabel, rows, mode, palette, x_kind)
            computed["takeaway"] = f"{n} 条有效观测，汇总为 {len(summaries)} 个趋势点。"
        elif chart == "scatter_reg":
            scene, computed = _scatter_plot(width, title, xlabel, ylabel, rows, palette)
            summaries = []
        else:
            xlabel = used["x_col"] or used["group_col"]
            scene, keys, grouped = _group_plot(chart, width, title, xlabel, ylabel, rows, mode, palette,
                                                by_x=bool(used["x_col"]), by_group=bool(used["group_col"]))
            x_labels = _value_labels(key[0] for key in keys)
            group_labels = _value_labels(key[1] for key in keys)
            summaries = [{"x": x_labels[key[0]] or None, "group": group_labels[key[1]] or None, **grouped[key]}
                         for key in keys]
            highest = max(summaries, key=lambda item: item["mean"])
            label = " / ".join(item for item in (highest["x"], highest["group"]) if item)
            value = _number(highest["mean"])
            computed["takeaway"] = f"{label}的观测均值最高（{value}）。" if label and len(keys) > 1 else f"观测均值为 {value}。"
        if summaries:
            computed["groups"] = summaries
    if chart == "heatmap":
        mode = "none"
    count = sum(item["interval"] is not None for item in summaries)
    typography = VENUE_SPECS[venue].get("typography")
    caption = _caption(chart, n, mode, count, len(summaries), computed["takeaway"],
                       chinese=bool(typography), correlation_defined=computed.get("pearson_r") is not None)
    caption_text = f"{title}. {caption}" if title else caption
    _validate_pdf_text(caption_text)
    escaped_caption = _latex_escape(caption_text)
    requires_xelatex = not escaped_caption.isascii()
    computed.update(n=n, chart=chart, error_mode=mode, interval_count=count, caption=caption,
                    width_in=width_in, height_in=scene.height/72, palette=palette,
                    typography=typography, grayscale_preview=spec.get("grayscale_preview", False),
                    requires_xelatex=requires_xelatex)
    if summaries:
        computed["min_group_n"] = min(item["n"] for item in summaries)
    if column == "double" and venue != "neurips":
        environment = "figure*"
    else:
        environment = "figure"
    latex = (f"\\begin{{{environment}}}[t]\n"
             f"  \\centering\n  \\includegraphics[width=\\linewidth]{{{figure_id}.pdf}}\n"
             f"  \\caption{{{escaped_caption}}}\n  \\label{{fig:{figure_id}}}\n"
             f"\\end{{{environment}}}")
    if requires_xelatex:
        latex = ("% Unicode/CJK caption: compile with XeLaTeX + ctex, "
                 "or replace the caption with ASCII for pdfLaTeX.\n" + latex)
    grayscale = computed["grayscale_preview"]
    return {"svg": _svg(scene, grayscale, title or chart, typography), "pdf_bytes": _pdf(scene, grayscale, typography),
            "matplotlib_script": _matplotlib(scene, grayscale, venue, column), "latex_snippet": latex,
            "computed_stats": computed, "pitfalls": pitfalls}
