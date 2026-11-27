"""方向来源开关：默认词表保持原样，注入方向时不读课题库。"""
import json
import re
from unittest.mock import Mock

import pytest

from core import directions
from core.research_rank import rank_source, research_focus_labels, research_focus_queries
from db.arxiv_pull import FIELD_RULES


PROFILES = [{"tag": "RL", "project_id": "project-a", "version": 2, "lanes": [
    {"lane_id": "RL/k1", "query_en": 'abs:"Reinforcement Learning" AND ti:AGENT'},
    {"lane_id": "RL/i1", "query_en": "all:Control OR all:Reasoning 2026"},
]}]


@pytest.fixture(autouse=True)
def isolate_source(monkeypatch):
    monkeypatch.delenv("RESEARCH_RANK_SOURCE", raising=False)


def field_labels():
    return list(dict.fromkeys(rule["label"].strip() for rule in FIELD_RULES if rule["label"].strip()))


def field_queries():
    queries = {}
    for rule in FIELD_RULES:
        query = re.sub(r"\b(and|or)\b", " ", rule["query"].lower())
        query = re.sub(r"\b(all|abs|ti):", " ", query)
        words = re.findall(r"[a-z0-9]+", query)
        if words and rule["label"] not in queries:
            queries[rule["label"]] = words
    return queries


@pytest.mark.parametrize("value,expected", [
    (None, "fields"), ("", "fields"), ("fields", "fields"), ("projects", "projects"),
    ("unknown", "fields"), ("PROJECTS", "fields"), (" projects ", "fields"), (" ", "fields"),
])
def test_rank_source_values(monkeypatch, value, expected):
    if value is not None:
        monkeypatch.setenv("RESEARCH_RANK_SOURCE", value)
    assert rank_source() == expected


@pytest.mark.parametrize("value", [None, "fields", "", "invalid"])
def test_fields_match_original_order_and_bytes(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("RESEARCH_RANK_SOURCE", value)
    reader = Mock(side_effect=AssertionError("fields 不应读取课题库"))
    monkeypatch.setattr(directions, "active_profiles", reader)
    assert research_focus_labels() == field_labels()
    assert json.dumps(research_focus_queries()).encode() == json.dumps(field_queries()).encode()
    assert research_focus_labels(profiles=PROFILES) == field_labels()
    assert research_focus_queries(profiles=PROFILES) == field_queries()
    reader.assert_not_called()


def test_projects_without_active_directions_falls_back(monkeypatch):
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    reader = Mock(return_value=[])
    monkeypatch.setattr(directions, "active_profiles", reader)
    assert research_focus_labels() == field_labels()
    assert research_focus_queries() == field_queries()
    assert reader.call_count == 2


def test_projects_use_all_lanes_and_existing_token_rules(monkeypatch):
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    monkeypatch.setattr(directions, "active_profiles", Mock(return_value=PROFILES))
    assert research_focus_labels() == []
    assert research_focus_queries() == {
        "RL/k1": ["reinforcement", "learning", "agent"],
        "RL/i1": ["control", "reasoning", "2026"],
    }


def test_injected_profiles_and_empty_list_never_read_projects(monkeypatch):
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    reader = Mock(side_effect=AssertionError("注入后不应读取课题库"))
    monkeypatch.setattr(directions, "active_profiles", reader)
    assert research_focus_labels(profiles=PROFILES) == []
    assert research_focus_queries(profiles=PROFILES)["RL/k1"] == ["reinforcement", "learning", "agent"]
    assert research_focus_labels(profiles=[]) == field_labels()
    assert research_focus_queries(profiles=[]) == field_queries()
    assert research_focus_queries(profiles=[{"tag": "D", "lanes": [
        {"query_en": "ti:Model AND abs:Safety"}, {"query_en": "agent coordination"},
    ]}]) == {"D/k1": ["model", "safety"], "D/k2": ["agent", "coordination"]}
    reader.assert_not_called()
