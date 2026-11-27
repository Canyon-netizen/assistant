"""复现指标交换契约：只解析显式结构，不从自然语言日志猜数字。"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal

MARKER = "RESEARCH_METRICS:"
MAX_BYTES = 65536


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复 JSON 字段：{key}")
        result[key] = value
    return result


def strict_json(raw):
    if len(raw if isinstance(raw, bytes) else raw.encode('utf-8')) > MAX_BYTES:
        raise ValueError('指标 JSON 超过 64 KiB')
    try:
        return json.loads(raw, object_pairs_hook=_unique_object)
    except RecursionError as exc:
        raise ValueError('指标 JSON 嵌套过深') from exc


def metric_number(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('数值须为 JSON 数字，不能用布尔或字符串')
    try:
        if not math.isfinite(value):
            raise ValueError('数值须有限，不能是 NaN 或 Infinity')
    except OverflowError as exc:
        raise ValueError('数值超出有限浮点范围') from exc
    return Decimal(str(value))


def validate_document(data, *, reference=False):
    if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data['schema_version'] != 1:
        raise ValueError('指标文档须为对象且 schema_version 为 1')
    conditions = data.get('conditions')
    if not isinstance(conditions, dict) or not 2 <= len(conditions) <= 32:
        raise ValueError('conditions 须包含 dataset 和 split，最多 32 个条件')
    for key, value in conditions.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError('条件名称须为 1 至 80 字符')
        if isinstance(value, str):
            if not value.strip() or len(value) > 300:
                raise ValueError('条件文本须为 1 至 300 字符')
        elif type(value) in (int, float):
            metric_number(value)
        else:
            raise ValueError('条件值须为非空文本或有限数字')
    if any(not isinstance(conditions.get(k), str) or not conditions[k].strip() for k in ('dataset', 'split')):
        raise ValueError('dataset 和 split 须为非空文本')
    metrics = data.get('metrics')
    if not isinstance(metrics, list) or not 1 <= len(metrics) <= 100:
        raise ValueError('metrics 须包含 1 至 100 项')
    names = set()
    for metric in metrics:
        if not isinstance(metric, dict):
            raise ValueError('每项指标须为对象')
        for key, limit in [('name', 100), ('unit', 80)]:
            text = metric.get(key)
            if not isinstance(text, str) or not text.strip() or len(text) > limit:
                raise ValueError(f'指标 {key} 须为 1 至 {limit} 字符')
        if metric['name'] in names:
            raise ValueError(f"重复指标名称：{metric['name']}")
        names.add(metric['name'])
        metric_number(metric.get('value'))
        if reference:
            for key in ('atol', 'rtol'):
                if metric_number(metric.get(key)) < 0:
                    raise ValueError(f'容差 {key} 不能为负')
            source = metric.get('source')
            if not isinstance(source, str) or not source.strip() or len(source) > 2000:
                raise ValueError('参照 source 须为 1 至 2000 字符，写明论文及位置')
    return data


def capture_metrics(stdout):
    matches = []
    for match in re.finditer(r'^RESEARCH_METRICS:[ \t]*(.*)$', stdout or '', re.MULTILINE):
        matches.append(match.group(1).strip())
        if len(matches) == 2:
            break
    if not matches:
        return {'state': 'missing', 'reason': '本次实验命令 stdout 没有结构化指标行'}
    if len(matches) != 1:
        return {'state': 'invalid', 'reason': '本次实验命令输出多个指标行，无法唯一确定测量'}
    try:
        data = validate_document(strict_json(matches[0]))
    except (ValueError, TypeError, UnicodeError) as exc:
        return {'state': 'invalid', 'reason': f'指标行不可读：{exc}'[:300]}
    return {'state': 'captured', 'reason': '', 'data': data}
