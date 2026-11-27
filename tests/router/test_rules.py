"""规则严格校验、匹配顺序、模板与批准版本选择。"""
import copy
import json
from contextlib import closing
from pathlib import Path

import pytest

from router import state
from router.rules import check_rules, fill, match_rule
from router.sources import manual_trigger

RULES_FILE = Path(__file__).resolve().parents[2] / "router" / "rules_v0.json"


def test_v0_and_first_match(tmp_path):
    rules = check_rules(RULES_FILE.read_text(encoding="utf-8"))
    assert len(rules["rules"]) == 6
    trigger = manual_trigger("正文", new_task="标题")
    assert match_rule(rules, trigger)["id"] == "manual_new_task"
    rules["rules"].reverse()
    assert match_rule(rules, trigger)["id"] == "manual_request"
    assert match_rule({"rules": []}, trigger) is None


@pytest.mark.parametrize("field,value", [
    ("id", ""), ("id", []), ("source", "unknown"), ("action", "merge"),
    ("match", []), ("match", {"x": []}), ("match", {"x": {}}), ("match", {"x": float("nan")}),
    ("ticket.kind", "unknown"), ("ticket.flow", "unknown"), ("ticket.flow", 1),
    ("ticket.sandbox_max", "dangerous"), ("ticket.title", 1), ("ticket.scope", None),
])
def test_bad_rule_fields(tmp_path, field, value):
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    target = rules["rules"][0]
    if field.startswith("ticket."):
        target = target["ticket"]
        field = field.split(".")[1]
    target[field] = value
    with pytest.raises(ValueError, match="第 1 条规则"):
        check_rules(json.dumps(rules))


@pytest.mark.parametrize("mutation", ["missing", "extra", "duplicate", "ticket_missing", "ticket_extra"])
def test_bad_structure(tmp_path, mutation):
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    first = rules["rules"][0]
    if mutation == "missing":
        del first["source"]
    elif mutation == "extra":
        first["extra"] = True
    elif mutation == "duplicate":
        rules["rules"].append(copy.deepcopy(first))
    elif mutation == "ticket_missing":
        del first["ticket"]["scope"]
    else:
        first["ticket"]["extra"] = True
    with pytest.raises(ValueError):
        check_rules(json.dumps(rules))


@pytest.mark.parametrize("content", ["{", "[]", '{"rules": {}}', '{"rules": [], "extra": 1}', '{"rules": [2]}'])
def test_bad_top_level(tmp_path, content):
    with pytest.raises(ValueError):
        check_rules(content)


def test_fill_and_missing_names(tmp_path):
    trigger = manual_trigger("字" * 60, new_task="任务名")
    assert fill("{title}:{text_short}:{text}", trigger) == "任务名:" + "字" * 40 + ":" + "字" * 60
    with pytest.raises(ValueError, match="占位符"):
        fill("{missing}", trigger)


@pytest.mark.parametrize("value, matched", [(True, True), (1, False), (1.0, False), ("true", False)])
def test_match_requires_identical_types(tmp_path, value, matched):
    trigger = manual_trigger("任务")
    trigger.meta["new_task"] = value
    rules = {"rules": [{"id": "new", "source": "manual", "match": {"new_task": True}, "action": "ignore"}]}
    assert (match_rule(rules, trigger) is not None) is matched


def test_only_approved_rules_apply(tmp_path):
    with closing(state.connect_router_state(tmp_path / "state.db")) as conn:
        content = RULES_FILE.read_text(encoding="utf-8")
        first = state.add_artifact_version(conn, "router-rules", "workflow_config", content)
        assert first.status == "candidate" and state.latest_approved(conn, "router-rules") is None
        state.approve_artifact(conn, "router-rules", 1, "用户", "确认")
        state.add_artifact_version(conn, "router-rules", "workflow_config", content)
        assert state.latest_approved(conn, "router-rules")[0].version == 1
        state.approve_artifact(conn, "router-rules", 2, "用户", "第二版")
        assert state.latest_approved(conn, "router-rules")[0].version == 2
