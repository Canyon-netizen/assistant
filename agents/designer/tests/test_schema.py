"""Tests for agents.designer.schema — JSON Schema validation (C-044-1)."""
from __future__ import annotations

import pytest

from agents.designer.schema import Schema, SchemaField, SchemaValidator


def make_schema() -> Schema:
    return Schema({
        "name": SchemaField(type="string", description="person name"),
        "age": SchemaField(type="integer", min_value=0, max_value=150),
        "score": SchemaField(type="number", required=False, min_value=0.0, max_value=1.0),
        "tags": SchemaField(type="array", items_type="string", required=False),
        "role": SchemaField(type="string", enum=["admin", "user", "guest"]),
        "active": SchemaField(type="boolean"),
    })


class TestSchemaField:
    def test_defaults(self):
        f = SchemaField(type="string")
        assert f.required is True
        assert f.description == ""


class TestSchema:
    def test_to_json_schema(self):
        s = make_schema()
        js = s.to_json_schema()
        assert js["type"] == "object"
        assert "name" in js["properties"]
        assert "age" in js["properties"]
        # score 是非必填
        assert "score" not in js["required"]
        assert "name" in js["required"]

    def test_to_prompt_contains_keywords(self):
        s = make_schema()
        prompt = s.to_prompt()
        assert "JSON Schema" in prompt
        assert "string" in prompt
        assert "integer" in prompt

    def test_array_items(self):
        s = Schema({"tags": SchemaField(type="array", items_type="string")})
        js = s.to_json_schema()
        assert js["properties"]["tags"]["items"] == {"type": "string"}


class TestExtractJson:
    def test_plain_json(self):
        v = SchemaValidator(make_schema())
        assert v.extract_json('{"name": "x"}') is not None

    def test_json_in_fence(self):
        v = SchemaValidator(make_schema())
        result = v.extract_json('```json\n{"name": "x"}\n```')
        assert result is not None

    def test_json_embedded_in_text(self):
        v = SchemaValidator(make_schema())
        result = v.extract_json('好的,以下是结果: {"name": "x"} 完毕')
        assert result is not None

    def test_no_json(self):
        v = SchemaValidator(make_schema())
        assert v.extract_json("no json here") is None


class TestValidation:
    def test_valid_full(self):
        v = SchemaValidator(make_schema())
        raw = '{"name": "alice", "age": 30, "score": 0.9, "role": "admin", "active": true}'
        result = v.validate(raw)
        assert result.valid
        assert result.data["name"] == "alice"

    def test_missing_required(self):
        v = SchemaValidator(make_schema())
        raw = '{"age": 30}'  # name 缺失
        result = v.validate(raw)
        assert not result.valid
        assert any("name" in e for e in result.errors)

    def test_type_mismatch(self):
        v = SchemaValidator(make_schema())
        raw = '{"name": 123, "age": 30, "role": "admin", "active": true}'
        result = v.validate(raw)
        assert not result.valid
        assert any("type mismatch" in e for e in result.errors)

    def test_enum_violation(self):
        v = SchemaValidator(make_schema())
        raw = '{"name": "x", "age": 30, "role": "superuser", "active": true}'
        result = v.validate(raw)
        assert not result.valid
        assert any("enum" in e for e in result.errors)

    def test_min_max_violation(self):
        v = SchemaValidator(make_schema())
        raw = '{"name": "x", "age": 200, "role": "user", "active": true}'  # age > 150
        result = v.validate(raw)
        assert not result.valid
        assert any("max" in e for e in result.errors)

    def test_invalid_json(self):
        v = SchemaValidator(make_schema())
        result = v.validate("{not valid json")
        assert not result.valid

    def test_array_items_validation(self):
        v = SchemaValidator(make_schema())
        raw = '{"name": "x", "age": 30, "role": "user", "active": true, "tags": ["a", "b"]}'
        result = v.validate(raw)
        assert result.valid

    def test_array_items_invalid(self):
        v = SchemaValidator(make_schema())
        raw = '{"name": "x", "age": 30, "role": "user", "active": true, "tags": ["a", 123]}'
        result = v.validate(raw)
        assert not result.valid

    def test_root_not_object(self):
        v = SchemaValidator(make_schema())
        result = v.validate('"just a string"')
        assert not result.valid


class TestIntegrationSmoke:
    def test_end_to_end_with_llm_like_response(self):
        """模拟 LLM 输出:含 markdown 围栏和说明文字。"""
        v = SchemaValidator(make_schema())
        llm_response = """好的,这是结果:
```json
{
  "name": "alice",
  "age": 28,
  "role": "admin",
  "active": true,
  "tags": ["python", "rust"]
}
```
希望对您有帮助!"""
        result = v.validate(llm_response)
        assert result.valid
        assert result.data["name"] == "alice"
        assert "python" in result.data["tags"]