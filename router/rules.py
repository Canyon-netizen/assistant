"""版本化规则内容的校验、顺序匹配与模板填充。"""
from __future__ import annotations

import json
import math

from router.records import SANDBOXES, TICKET_KINDS, TRIGGER_SOURCES


def _exact(value, keys, name):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"{name} 必须恰好包含：{', '.join(keys)}，请修正规则")


def check_rules(content: str) -> dict:
    """只接受已知字段和 JSON 标量；规则顺序就是优先级。"""
    try:
        rules = json.loads(content)
    except (ValueError, TypeError) as exc:
        raise ValueError("规则必须是有效 JSON，请检查规则文件") from exc
    _exact(rules, ("rules",), "规则顶层")
    if not isinstance(rules["rules"], list):
        raise ValueError("rules 必须是列表")
    seen = set()
    for index, rule in enumerate(rules["rules"], 1):
        name = f"第 {index} 条规则"
        if not isinstance(rule, dict):
            raise ValueError(f"{name} 必须是对象")
        keys = ("id", "source", "match", "action")
        _exact(rule, (*keys, "ticket") if rule.get("action") == "accept" else keys, name)
        rule_id = rule["id"]
        if not isinstance(rule_id, str) or not rule_id.strip() or rule_id in seen:
            raise ValueError(f"{name}.id 必须非空且不重复")
        seen.add(rule_id)
        if rule["source"] not in TRIGGER_SOURCES:
            raise ValueError(f"{name}.source 未知")
        if rule["action"] not in ("accept", "ignore"):
            raise ValueError(f"{name}.action 必须是 accept 或 ignore")
        if not isinstance(rule["match"], dict):
            raise ValueError(f"{name}.match 必须是对象")
        for value in rule["match"].values():
            if (value is not None and type(value) not in (str, bool, int, float)
                    or type(value) is float and not math.isfinite(value)):
                raise ValueError(f"{name}.match 的值必须是 JSON 标量")
        if rule["action"] == "ignore":
            continue
        ticket = rule["ticket"]
        _exact(ticket, ("kind", "flow", "title", "scope", "sandbox_max"), f"{name}.ticket")
        for field, choices in (("kind", TICKET_KINDS), ("flow", ("log_summary", None)),
                               ("sandbox_max", SANDBOXES)):
            if ticket[field] not in choices:
                raise ValueError(f"{name}.ticket.{field} 未知")
        for field in ("title", "scope"):
            if not isinstance(ticket[field], str) or not ticket[field].strip():
                raise ValueError(f"{name}.ticket.{field} 必须是非空模板字符串")
    return rules


def match_rule(rules: dict, trigger) -> dict | None:
    for rule in rules["rules"]:
        if rule["source"] == trigger.source and all(
                name in trigger.meta and type(trigger.meta[name]) is type(value) and trigger.meta[name] == value
                for name, value in rule["match"].items()):
            return rule
    return None


def fill(template, trigger) -> str:
    values = {**trigger.meta, "text": trigger.text, "text_short": trigger.text[:40]}
    try:
        return template.format_map(values)
    except (KeyError, ValueError, IndexError, AttributeError, TypeError) as exc:
        raise ValueError(f"规则模板占位符无法填充：{exc}，请修正规则并批准新版本") from exc
