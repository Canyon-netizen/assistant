"""四份数据契约：字段与 Schema 对齐、输入防御、旧数据映射和信任边界。

只用内存 SQLite 与手工夹具，不读真库、不调用模型、不访问网络。
运行：python -m pytest tests/core/test_records.py -q
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import MISSING, fields

import pytest

from core.records import (
    APPROVAL_DECISION,
    ARTIFACT_KIND,
    ARTIFACT_SCHEMA,
    ARTIFACT_STATUS,
    MEMORY_ITEM_SCHEMA,
    MEMORY_KIND,
    MEMORY_STATUS,
    MEMORY_TRUST,
    PAPER_SCHEMA,
    RECEIPT_VERDICT,
    RUN_EVENT_KIND,
    RUN_EVENT_SCHEMA,
    RUN_EVENT_STATUS,
    Artifact,
    MemoryItem,
    Paper,
    RunEvent,
    artifact_ref,
    paper_from_row,
    scope_for_layer,
)

TS = "2026-11-22T12:00:00+08:00"
HASH = "0123456789abcdef" * 4
RECORD_CASES = (
    (Paper, PAPER_SCHEMA, {"paper_id": "arxiv:2610.01463v1", "title": "论文"},
     {"paper_id", "title"}),
    (MemoryItem, MEMORY_ITEM_SCHEMA, {
        "id": "memory-1", "scope": "user", "kind": "preference",
        "content": "使用中文", "trust": "user", "created_at": TS,
    }, {"id", "scope", "kind", "content", "trust", "created_at"}),
    (RunEvent, RUN_EVENT_SCHEMA, {
        "event_id": "event-1", "run_id": "run-1", "ts": TS,
        "actor": "mcp:papers_search", "kind": "tool_call",
        "name": "papers_search", "status": "ok",
    }, {"event_id", "run_id", "ts", "actor", "kind", "name", "status"}),
    (Artifact, ARTIFACT_SCHEMA, {
        "artifact_id": "skill:paper_four_part_notes", "kind": "skill",
        "version": 2, "content_hash": HASH,
    }, {"artifact_id", "kind", "version", "content_hash"}),
)


def _memory(**changes) -> dict:
    return {**RECORD_CASES[1][2], **changes}


def _event(**changes) -> dict:
    return {**RECORD_CASES[2][2], **changes}


def _artifact(**changes) -> dict:
    return {**RECORD_CASES[3][2], **changes}


@pytest.mark.parametrize("cls,schema,data,required", RECORD_CASES)
def test_minimal_round_trip(cls, schema, data, required):
    record = cls.from_dict(data)
    encoded = json.dumps(record.to_dict(), ensure_ascii=False, allow_nan=False)
    assert cls.from_dict(json.loads(encoded)) == record
    assert cls(**data) == record


FULL_RECORDS = (
    Paper(
        paper_id="arxiv:2610.01463v1", title="论文", abstract="摘要", year=2026,
        venue="示例会议", url="https://example.org/paper", source="arxiv",
        authors=["张三", "李四"], added_at="2026-11-22 04:00:00", version=1,
        aliases=["doi:10.1000/example", "arxiv:2610.01463"],
        user_state={"saved": TS, "read": None, "hidden": None, "rating": 5},
        meta={"doi": "10.1000/Example", "nested": {"items": [1, True, None, 0.5]}},
    ),
    MemoryItem(
        **_memory(scope="project:示例项目", kind="decision", trust="derived",
                  provenance={"author": "用户", "paper_id": "p", "run_id": "r", "note": "证据"},
                  status="retired", supersedes="memory-0", last_used_at=TS),
    ),
    RunEvent(
        **_event(parent_run_id="run-0", kind="llm_call", status="infra_error",
                 error="上游 529", tokens_in=10, tokens_cached=5, tokens_out=20,
                 tokens_reasoning=8, cost=0.01, latency_ms=100,
                 artifacts=["prompt:review@2"], tags=["机制事件"]),
    ),
    Artifact(
        **_artifact(parent=1, status="approved", receipts=[{
            "run_id": "run-1", "prereg_hash": HASH, "verdict": "pass",
        }], approvals=[{
            "by": "用户", "at": TS, "decision": "accept", "note": "已确认",
        }]),
    ),
)


@pytest.mark.parametrize("record", FULL_RECORDS)
def test_full_round_trip(record):
    encoded = json.dumps(record.to_dict(), ensure_ascii=False, allow_nan=False)
    assert type(record).from_dict(json.loads(encoded)) == record


@pytest.mark.parametrize("cls,schema,data,required", RECORD_CASES)
def test_schema_fields_and_required_match_dataclass(cls, schema, data, required):
    assert set(schema["properties"]) == {item.name for item in fields(cls)}
    actual_required = {
        item.name for item in fields(cls)
        if item.default is MISSING and item.default_factory is MISSING
    }
    assert set(schema["required"]) == actual_required == required
    assert len(schema["required"]) == len(required)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert json.loads(json.dumps(schema))["required"] == schema["required"]


def test_schemas_with_jsonschema():
    """schema 是对外的严格格式（多余键拒收），from_dict 读旧数据和新字段时
    宽松（多余键忽略），两者有意不同。
    """
    jsonschema = pytest.importorskip("jsonschema")
    validator_cls = jsonschema.Draft202012Validator
    assert len(RECORD_CASES) == len(FULL_RECORDS)
    for (cls, schema, data, _), full_record in zip(RECORD_CASES, FULL_RECORDS):
        validator_cls.check_schema(schema)
        validator = validator_cls(schema)
        validator.validate(data)
        validator.validate(cls.from_dict(data).to_dict())
        assert type(full_record) is cls
        validator.validate(full_record.to_dict())
        with pytest.raises(jsonschema.ValidationError, match="future_field"):
            validator.validate({**data, "future_field": "多余字段"})

    rejected = (
        (MEMORY_ITEM_SCHEMA, _memory(trust="external")),
        (MEMORY_ITEM_SCHEMA, _memory(trust="external", status="active")),
        (ARTIFACT_SCHEMA, _artifact(content_hash="a" * 63)),
        (RUN_EVENT_SCHEMA, _event(artifacts=["skill:x"])),
    )
    for schema, data in rejected:
        with pytest.raises(jsonschema.ValidationError):
            validator_cls(schema).validate(data)


@pytest.mark.parametrize("schema,valid", [
    (MEMORY_ITEM_SCHEMA["properties"]["scope"], "project:项目"),
    (RUN_EVENT_SCHEMA["properties"]["artifacts"]["items"], "skill:x@1"),
    (ARTIFACT_SCHEMA["properties"]["artifact_id"], "skill:x"),
    (ARTIFACT_SCHEMA["properties"]["content_hash"], HASH),
])
def test_schema_patterns_do_not_accept_trailing_newlines(schema, valid):
    # Schema 的 pattern 是搜索语义，不会自动调用 fullmatch。
    assert re.search(schema["pattern"], valid) is not None
    assert re.search(schema["pattern"], valid + "\n") is None


@pytest.mark.parametrize("cls,schema,data,required", RECORD_CASES)
def test_missing_required_keys_are_value_errors(cls, schema, data, required):
    for name in required:
        broken = dict(data)
        del broken[name]
        with pytest.raises(ValueError, match=name):
            cls.from_dict(broken)


@pytest.mark.parametrize("cls,schema,data,required", RECORD_CASES)
def test_unknown_top_level_keys_are_ignored(cls, schema, data, required):
    assert cls.from_dict({**data, "future_field": object()}) == cls.from_dict(data)


@pytest.mark.parametrize("cls,schema,data,required", RECORD_CASES)
@pytest.mark.parametrize("bad", [None, [], "记录", 7])
def test_non_dict_input_is_value_error(cls, schema, data, required, bad):
    with pytest.raises(ValueError):
        cls.from_dict(bad)


ENUM_CASES = (
    (MemoryItem, _memory(), MEMORY_ITEM_SCHEMA, "kind", MEMORY_KIND),
    (MemoryItem, _memory(), MEMORY_ITEM_SCHEMA, "trust", MEMORY_TRUST),
    (MemoryItem, _memory(), MEMORY_ITEM_SCHEMA, "status", MEMORY_STATUS),
    (RunEvent, _event(), RUN_EVENT_SCHEMA, "kind", RUN_EVENT_KIND),
    (RunEvent, _event(), RUN_EVENT_SCHEMA, "status", RUN_EVENT_STATUS),
    (Artifact, _artifact(), ARTIFACT_SCHEMA, "kind", ARTIFACT_KIND),
    (Artifact, _artifact(), ARTIFACT_SCHEMA, "status", ARTIFACT_STATUS),
)


@pytest.mark.parametrize("cls,data,schema,name,choices", ENUM_CASES)
@pytest.mark.parametrize("bad", ["非法枚举", None, 42, []])
def test_invalid_enums(cls, data, schema, name, choices, bad):
    assert isinstance(choices, tuple)
    assert schema["properties"][name]["enum"] == list(choices)
    with pytest.raises(ValueError, match=name):
        cls.from_dict({**data, name: bad})
    with pytest.raises(ValueError, match=name):
        cls(**{**data, name: bad})


@pytest.mark.parametrize("cls,data,schema,name,choices", ENUM_CASES)
def test_all_declared_enum_values_are_accepted(cls, data, schema, name, choices):
    for choice in choices:
        values = {**data, name: choice}
        if cls is MemoryItem and name == "trust" and choice == "external":
            values["status"] = "quarantined"
        assert getattr(cls.from_dict(values), name) == choice


@pytest.mark.parametrize("status", ["quarantined", "retired"])
def test_external_memory_must_be_inactive(status):
    assert MemoryItem(**_memory(trust="external", status=status)).status == status
    with pytest.raises(ValueError, match="status.*active"):
        MemoryItem(**_memory(trust="external"))
    with pytest.raises(ValueError, match="status"):
        MemoryItem.from_dict(_memory(trust="external", status="active"))


def test_confirm_external_memory_creates_a_successor():
    old = MemoryItem(**_memory(trust="external", status="quarantined",
                              provenance={"paper_id": "paper-1", "run_id": "run-1"}))
    confirmed = MemoryItem(**_memory(id="memory-2", supersedes=old.id,
                                    provenance=dict(old.provenance)))
    assert old.trust == "external" and old.status == "quarantined"
    assert confirmed.trust == "user" and confirmed.status == "active"
    assert confirmed.supersedes == old.id
    assert confirmed.provenance == old.provenance


@pytest.mark.parametrize("scope", ["user", "project:项目一", "session:session-1"])
def test_valid_memory_scopes(scope):
    assert MemoryItem(**_memory(scope=scope)).scope == scope


@pytest.mark.parametrize("scope", ["", "project:", "session:", "project:   ",
                                       "session:\n", "global", "user:用户", None])
def test_invalid_memory_scopes(scope):
    with pytest.raises(ValueError, match="scope"):
        MemoryItem.from_dict(_memory(scope=scope))


@pytest.mark.parametrize("content", ["", " \n\t", None, 12])
def test_memory_content_must_be_nonempty_string(content):
    with pytest.raises(ValueError, match="content"):
        MemoryItem.from_dict(_memory(content=content))


@pytest.mark.parametrize("layer,kwargs,expected", [
    ("short", {"session_id": "s1"}, "session:s1"),
    ("mid", {"project": "项目"}, "project:项目"),
    ("long", {}, "user"),
])
def test_scope_for_layer(layer, kwargs, expected):
    assert scope_for_layer(layer, **kwargs) == expected


@pytest.mark.parametrize("layer,kwargs", [
    ("short", {}), ("mid", {}), ("short", {"session_id": ""}),
    ("mid", {"project": " "}), ("short", {"session_id": 1}),
    ("mid", {"project": "项目\n"}), ("unknown", {}), (None, {}),
])
def test_scope_for_layer_rejects_missing_or_invalid_parameters(layer, kwargs):
    with pytest.raises(ValueError):
        scope_for_layer(layer, **kwargs)


@pytest.mark.parametrize("ref", ["skill:x@1", "prompt:router.intent_route@12",
                                     "ranker:daily@100", "workflow:评审@2"])
def test_valid_artifact_references(ref):
    assert RunEvent(**_event(artifacts=[ref])).artifacts == [ref]


@pytest.mark.parametrize("ref", ["", "skill:x", "@1", "skill:x@0", "skill:x@-1",
                                     "skill:x@01", "skill:x@1.5", "skill:x@v1",
                                     "skill:x@1\n", "skill:x@１", None, 12])
def test_bad_artifact_references(ref):
    with pytest.raises(ValueError, match="artifacts"):
        RunEvent.from_dict(_event(artifacts=[ref]))


@pytest.mark.parametrize("name", ["tokens_in", "tokens_cached", "tokens_out",
                                       "tokens_reasoning", "latency_ms"])
@pytest.mark.parametrize("bad", [-1, True, 1.5, "1"])
def test_nonnegative_integer_counts(name, bad):
    with pytest.raises(ValueError, match=name):
        RunEvent.from_dict(_event(**{name: bad}))
    assert getattr(RunEvent.from_dict(_event(**{name: 0})), name) == 0
    assert getattr(RunEvent.from_dict(_event(**{name: None})), name) is None


@pytest.mark.parametrize("bad", [-0.01, True, "0", float("nan"),
                                     float("inf"), float("-inf")])
def test_invalid_cost(bad):
    with pytest.raises(ValueError, match="cost"):
        RunEvent.from_dict(_event(cost=bad))


@pytest.mark.parametrize("error", [None, "", "错" * 499, "错" * 500])
def test_error_at_or_below_limit_is_preserved(error):
    assert RunEvent(**_event(error=error)).error == error


def test_long_error_truncates_including_ellipsis():
    event = RunEvent.from_dict(_event(error="错" * 501))
    assert event.error == "错" * 499 + "…"
    assert len(event.error) == 500
    assert RunEvent.from_dict(event.to_dict()) == event


@pytest.mark.parametrize("content_hash", ["", "a" * 63, "a" * 65, "A" * 64,
                                             "g" * 64, "a" * 64 + "\n", None, 10])
def test_invalid_content_hash(content_hash):
    with pytest.raises(ValueError, match="content_hash"):
        Artifact.from_dict(_artifact(content_hash=content_hash))


@pytest.mark.parametrize("version", [0, -1, True, "2", 1.5])
def test_invalid_artifact_version(version):
    with pytest.raises(ValueError, match="version"):
        Artifact.from_dict(_artifact(version=version))


@pytest.mark.parametrize("parent", [2, 3, True, "1", 1.5])
def test_invalid_parent(parent):
    with pytest.raises(ValueError, match="parent"):
        Artifact.from_dict(_artifact(parent=parent))


def test_parent_and_artifact_ref():
    artifact = Artifact(**_artifact(parent=1))
    assert artifact_ref(artifact) == "skill:paper_four_part_notes@2"
    assert RunEvent(**_event(artifacts=[artifact_ref(artifact)])).artifacts == [
        "skill:paper_four_part_notes@2",
    ]
    assert Artifact(**_artifact(version=1)).parent is None


@pytest.mark.parametrize("bad", ["", "x\n", None, 42])
def test_invalid_artifact_id(bad):
    with pytest.raises(ValueError, match="artifact_id"):
        Artifact.from_dict(_artifact(artifact_id=bad))


@pytest.mark.parametrize("name,base,enum_key,choices", [
    ("receipts", {"run_id": "r", "prereg_hash": HASH}, "verdict", RECEIPT_VERDICT),
    ("approvals", {"by": "用户", "at": TS, "note": "说明"},
     "decision", APPROVAL_DECISION),
])
def test_nested_artifact_enums_and_required_keys(name, base, enum_key, choices):
    item_schema = ARTIFACT_SCHEMA["properties"][name]["items"]
    assert item_schema["properties"][enum_key]["enum"] == list(choices)
    assert set(item_schema["required"]) == set(base) | {enum_key}
    for choice in choices:
        item = {**base, enum_key: choice}
        assert getattr(Artifact.from_dict(_artifact(**{name: [item]})), name) == [item]
    for bad in ("非法枚举", None, [], 1):
        with pytest.raises(ValueError, match=enum_key):
            Artifact.from_dict(_artifact(**{name: [{**base, enum_key: bad}]}))
    valid = {**base, enum_key: choices[0]}
    for key in valid:
        incomplete = dict(valid)
        del incomplete[key]
        with pytest.raises(ValueError, match=key):
            Artifact.from_dict(_artifact(**{name: [incomplete]}))
    with pytest.raises(ValueError, match="extra"):
        Artifact.from_dict(_artifact(**{name: [{**valid, "extra": "多余"}]}))


@pytest.mark.parametrize("cls,data,name,bad", [
    (Paper, RECORD_CASES[0][2], "title", 42),
    (Paper, RECORD_CASES[0][2], "abstract", []),
    (Paper, RECORD_CASES[0][2], "year", True),
    (Paper, RECORD_CASES[0][2], "version", "1"),
    (Paper, RECORD_CASES[0][2], "authors", "张三"),
    (Paper, RECORD_CASES[0][2], "aliases", [1]),
    (Paper, RECORD_CASES[0][2], "meta", []),
    (MemoryItem, _memory(), "created_at", 123),
    (MemoryItem, _memory(), "last_used_at", 123),
    (MemoryItem, _memory(), "provenance", {"author": None}),
    (MemoryItem, _memory(), "provenance", {"unknown": "来源"}),
    (RunEvent, _event(), "ts", 123),
    (RunEvent, _event(), "parent_run_id", 123),
    (RunEvent, _event(), "error", 123),
    (RunEvent, _event(), "artifacts", "skill:x@1"),
    (RunEvent, _event(), "tags", [1]),
    (Artifact, _artifact(), "receipts", {}),
    (Artifact, _artifact(), "receipts", [None]),
    (Artifact, _artifact(), "approvals", ["用户"]),
])
def test_obvious_type_errors_identify_field(cls, data, name, bad):
    with pytest.raises(ValueError, match=name):
        cls.from_dict({**data, name: bad})


@pytest.mark.parametrize("bad", [None, {}, {"saved": False, "read": None,
                                              "hidden": None, "rating": None},
                                     {"saved": None, "read": None, "hidden": None,
                                      "rating": 3, "extra": None}])
def test_user_state_has_exactly_four_typed_keys(bad):
    with pytest.raises(ValueError, match="user_state"):
        Paper("p", "论文", user_state=bad)


@pytest.mark.parametrize("rating", [0, 6, True, 1.5, "5"])
def test_user_rating_range(rating):
    state = {"saved": None, "read": None, "hidden": None, "rating": rating}
    with pytest.raises(ValueError, match="rating"):
        Paper("p", "论文", user_state=state)


@pytest.mark.parametrize("meta", [{"key": object()}, {1: "非字符串键"},
                                      {"nested": (1, 2)}, {"number": float("nan")}])
def test_meta_requires_json_values(meta):
    with pytest.raises(ValueError, match="meta"):
        Paper("p", "论文", meta=meta)


def test_circular_meta_is_value_error():
    meta = {}
    meta["self"] = meta
    with pytest.raises(ValueError, match="meta"):
        Paper("p", "论文", meta=meta)


def test_mutable_defaults_and_export_are_independent():
    a, b = Paper("a", "甲"), Paper("b", "乙")
    a.authors.append("作者")
    a.meta["nested"] = {"items": [1]}
    a.user_state["rating"] = 5
    assert b.authors == [] and b.meta == {}
    assert b.user_state == {"saved": None, "read": None, "hidden": None, "rating": None}
    exported = a.to_dict()
    exported["meta"]["nested"]["items"].append(2)
    exported["authors"].append("新作者")
    assert a.meta["nested"]["items"] == [1]
    assert a.authors == ["作者"]
    m1, m2 = MemoryItem(**_memory()), MemoryItem(**_memory())
    m1.provenance["note"] = "独立"
    assert m2.provenance == {}
    e1, e2 = RunEvent(**_event()), RunEvent(**_event())
    e1.artifacts.append("skill:x@1")
    e1.tags.append("独立")
    assert e2.artifacts == [] and e2.tags == []
    x1, x2 = Artifact(**_artifact()), Artifact(**_artifact())
    x1.receipts.append({"run_id": "r", "prereg_hash": HASH, "verdict": "pass"})
    x1.approvals.append({"by": "用户", "at": TS, "decision": "accept", "note": ""})
    assert x2.receipts == [] and x2.approvals == []


@pytest.mark.parametrize("paper_id,version,aliases", [
    ("arxiv:2610.01463v1", 1, ["arxiv:2610.01463"]),
    ("2610.01463v2", 2, ["arxiv:2610.01463"]),
    ("2610.01463", None, ["arxiv:2610.01463"]),
    # 规范别名等于主键时，按设计不重复收录。
    ("arxiv:2610.01463", None, []),
    ("pmlr:v123/example", None, []),
    ("cvf:Example_2026", None, []),
    ("1234567890abcdef", None, []),
    ("10.64898/2026.07.13.738284v1", None, []),
])
def test_paper_id_is_preserved_and_only_arxiv_forms_get_alias(paper_id, version, aliases):
    paper = paper_from_row({"id": paper_id, "title": "论文"})
    assert paper.paper_id == paper_id
    assert paper.version == version
    assert paper.aliases == aliases


def test_paper_doi_alias_is_lowercase_and_sorted():
    paper = paper_from_row({
        "id": "arxiv:2610.01463v1", "title": "论文",
        "meta_json": '{"doi": "10.1000/ExAmPlE", "authors": ["不自动猜作者"]}',
    })
    assert paper.aliases == ["arxiv:2610.01463", "doi:10.1000/example"]
    assert paper.meta["doi"] == "10.1000/ExAmPlE"
    assert paper.authors == []
    same_id = paper_from_row({"id": "doi:10.1000/example", "title": "论文",
                              "meta_json": '{"doi": "10.1000/EXAMPLE"}'})
    assert same_id.aliases == []


@pytest.mark.parametrize("raw", ["{坏 JSON", "[]", "null", "42", '"字符串"',
                                      {"not": "encoded"}, '{"score": NaN}'])
def test_bad_meta_json_degrades_with_reason(raw):
    paper = paper_from_row({"id": "p", "title": "论文", "meta_json": raw})
    assert set(paper.meta) == {"_meta_json_error"}
    assert isinstance(paper.meta["_meta_json_error"], str)
    assert paper.meta["_meta_json_error"]
    json.dumps(paper.to_dict(), allow_nan=False)


def test_null_or_missing_meta_json_is_empty_metadata():
    row = {"id": "p", "title": "论文"}
    assert paper_from_row({**row, "meta_json": None}).meta == {}
    assert paper_from_row(row).meta == {}


def test_aliases_are_unique_sorted_and_exclude_primary_id():
    paper = Paper("primary", "论文", aliases=["z", "a", "a", "primary"])
    assert paper.aliases == ["a", "z"]


def test_sqlite_row_mapping_preserves_columns_and_supplied_state():
    # 不读项目库；这里只验证真实 sqlite3.Row（没有 get 方法）的适配。
    conn = sqlite3.connect(":memory:")
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT ? AS id, ? AS title, ? AS abstract, ? AS year, ? AS venue, "
            "? AS url, ? AS source, ? AS added_at, ? AS meta_json",
            ("arxiv:2610.01463v1", "论文", "摘要", 2026, "会议",
             "https://example.org/paper", "dpr", "2026-11-22 04:00:00", '{"key": 1}'),
        ).fetchone()
        authors = ["作者二", "作者一"]
        state = {"saved": TS, "read": None, "hidden": None, "rating": 4}
        paper = paper_from_row(row, authors=authors, user_state=state)
    finally:
        conn.close()
    assert paper.paper_id == row["id"]
    for name in ("title", "abstract", "year", "venue", "url", "source", "added_at"):
        assert getattr(paper, name) == row[name]
    assert paper.authors == authors
    assert paper.user_state == state
    assert paper.meta == {"key": 1}
    assert paper.version == 1
    assert paper.aliases == ["arxiv:2610.01463"]


@pytest.mark.parametrize("row", [{"title": "无 id"}, {"id": "p"}, None, 12])
def test_invalid_paper_rows_fail_clearly(row):
    with pytest.raises(ValueError):
        paper_from_row(row)


def test_user_state_new_keys_are_optional_and_default_is_unchanged():
    base = {'saved': None, 'read': None, 'hidden': None, 'rating': None}
    assert json.dumps(Paper('p', '论文').user_state) == json.dumps(base)
    extra = {'not_interested': TS, 'not_interested_reason': 'other', 'meeting': None, 'projects': ['a' * 32]}
    values = {**base, **extra}
    assert Paper('p', '论文', user_state=values).user_state == values
    assert Paper.from_dict(Paper('p', '论文', user_state=values).to_dict()).user_state == values
    schema = PAPER_SCHEMA['properties']['user_state']
    assert schema['required'] == list(base)
    assert schema['additionalProperties'] is False
    assert set(schema['properties']) == set(base) | set(extra)
    assert schema['default'] == base
    assert schema['properties']['projects'] == {'type': 'array', 'items': {'type': 'string'}}
    for key in ('not_interested', 'not_interested_reason', 'meeting'):
        assert schema['properties'][key] == {'type': ['string', 'null']}


@pytest.mark.parametrize('extra', [
    {'not_interested': 1}, {'not_interested_reason': False}, {'meeting': []},
    {'projects': None}, {'projects': 'a'}, {'projects': [42]}, {'unknown': None},
])
def test_user_state_new_keys_still_reject_wrong_types_and_unknown_keys(extra):
    base = {'saved': None, 'read': None, 'hidden': None, 'rating': None}
    with pytest.raises(ValueError):
        Paper('p', '论文', user_state={**base, **extra})


def test_user_state_optional_keys_jsonschema():
    jsonschema = pytest.importorskip('jsonschema')
    base = {'saved': None, 'read': None, 'hidden': None, 'rating': None}
    validator = jsonschema.Draft202012Validator(PAPER_SCHEMA)
    validator.validate({'paper_id': 'p', 'title': '论文', 'user_state': base})
    validator.validate({'paper_id': 'p', 'title': '论文', 'user_state': {
        **base, 'not_interested': None, 'not_interested_reason': 'other', 'meeting': TS, 'projects': ['a']}})
    with pytest.raises(jsonschema.ValidationError):
        validator.validate({'paper_id': 'p', 'title': '论文', 'user_state': {**base, 'unknown': None}})


def test_provenance_version_is_optional_string_and_round_trips():
    assert MemoryItem(**_memory()).provenance == {}
    item = MemoryItem(**_memory(provenance={'version': 'four-part@v2', 'note': '原有说明'}))
    assert MemoryItem.from_dict(item.to_dict()).provenance == item.provenance
    schema = MEMORY_ITEM_SCHEMA['properties']['provenance']
    assert schema['properties']['version'] == {'type': 'string'}
    assert schema['additionalProperties'] is False
    assert 'version' not in schema.get('required', [])


@pytest.mark.parametrize('provenance', [{'version': 2}, {'version': None},
                                        {'version': 'v2', 'unknown': '仍然拒绝'}])
def test_provenance_version_keeps_type_and_unknown_key_validation(provenance):
    with pytest.raises(ValueError):
        MemoryItem(**_memory(provenance=provenance))


def test_provenance_version_jsonschema():
    jsonschema = pytest.importorskip('jsonschema')
    validator = jsonschema.Draft202012Validator(MEMORY_ITEM_SCHEMA)
    validator.validate(_memory())
    validator.validate(_memory(provenance={'version': 'deep-dive@v2'}))
    for provenance in ({'version': 2}, {'version': 'v2', 'unknown': '来源'}):
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(_memory(provenance=provenance))
