import json
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from threading import Barrier
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.multi_option_api import register_multi_option_routes
from core import multi_option as studio

API = "/api/proposals"
QUESTION = "怎样验证这个模块的性能收益？"
CONTEXT = "仅有一张 GPU，可复用现有基线。"


def candidate(angle):
    return {"title": "对照设计 · " + angle, "angle": angle, "summary": "用固定预算比较差异",
            "steps": ["固定数据划分", "重复三次"], "pros": ["容易复现"], "cons": ["预算受限"],
            "effort_level": "low", "best_for": "前期筛选", "draft_content": "记录每次运行的预算和指标。"}


def make_reply(payload):
    if "instruction" in payload:
        return {"title": "分阶段验证", "summary": "先筛选再扩展", "merged_content": "先全量复用基线，再按需求补充消融。",
                "rationale": "先控制成本，再补齐因果证据。", "source_option_ids": ["model_supplied_id"]}
    return {"options": [candidate(angle) for angle in payload["angles"]]}


class Model:
    def __init__(self, provider="ollama", model="mock-local", gate=None, *, fail=False):
        self.provider = provider
        self.model = model
        self.gate = gate
        self.fail = fail
        self.calls = []

    def chat_full(self, system, user, *, max_tokens, track_usage):
        payload = json.loads(user)
        self.calls.append((system, payload, max_tokens, track_usage))
        if self.gate is not None:
            self.gate.wait(timeout=5)
        if self.fail:
            raise TimeoutError("隐私信息不应出现在失败卡片上")
        return {"text": "```json\n" + json.dumps(make_reply(payload), ensure_ascii=False) + "\n```",
                "reported_model": self.model + "-served",
                "usage": {"prompt_tokens": 50, "completion_tokens": 51,
                          "completion_tokens_details": {"reasoning_tokens": 7}}}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    usage = []
    monkeypatch.setattr(studio.usage_analytics, "record_usage", lambda **event: usage.append(event))

    def create(factory):
        engine = studio.MultiOptionEngine(client_factory=factory)
        app = FastAPI()
        register_multi_option_routes(app, engine=engine)
        return engine, TestClient(app)

    return SimpleNamespace(create=create, usage=usage, db=tmp_path / "multi_options.db")


@pytest.fixture
def model_client(workspace):
    model = Model()
    engine, client = workspace.create(lambda: model)
    return model, engine, client


def generate(client, **overrides):
    response = client.post(API + "/generate", json={"prompt": QUESTION, "context": CONTEXT, **overrides})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("wrap", [lambda rows: f"说明文字\n```json\n{json.dumps({'options': rows})}\n```\n结束",
                                  lambda rows: json.dumps(rows),
                                  lambda rows: "以下是备选正文 " + json.dumps({"options": rows}) + " 已生成"])
def test_parse_json_fences_bare_array_and_prose(wrap):
    rows = [candidate("甲"), candidate("乙")]
    assert studio._parse_options_json(wrap(rows)) == rows


def test_parse_plain_text_by_heading_or_as_one_candidate():
    options = studio._parse_options_json("### 快速验证\n正文甲\n#### 细节\n第一步\n### 全量设计\n正文乙")
    assert [(item["title"], item["draft_content"]) for item in options] == [
        ("快速验证", "正文甲\n#### 细节\n第一步"), ("全量设计", "正文乙"),
    ]
    assert all(item["fallback_parsed"] for item in options)
    assert studio._parse_options_json("只能先做基线。") == [
        {"draft_content": "只能先做基线。", "fallback_parsed": True},
    ]
    wrapped = studio._parse_options_json("# 建议\n先看两种设计。\n## 方案一：低成本\n甲。\n## 方案二：全量\n乙。")
    assert [item["title"] for item in wrapped] == ["低成本", "全量"]


def test_presets_and_generate_once_with_exact_usage(model_client, workspace):
    model, _, client = model_client
    response = client.get(API + "/presets")
    assert response.status_code == 200
    assert response.json()["presets"] == studio.PROPOSAL_PRESETS
    assert set(response.json()["presets"]) == {"general", "experiment", "writing", "rebuttal", "architecture"}
    assert all(len(angles) == 4 for angles in response.json()["presets"].values())

    row = generate(client, preset="experiment", project_id="gpu-study", session_id="chat-1")
    assert re.fullmatch(r"[0-9a-f]{16}", row["proposal_id"])
    assert (row["context"], row["project_id"], row["session_id"]) == (CONTEXT, "gpu-study", "chat-1")
    system, request, _, track_usage = model.calls[0]
    angles = studio.PROPOSAL_PRESETS["experiment"][:3]
    assert request == {"prompt": QUESTION, "context": CONTEXT, "angles": angles, "num_options": 3}
    assert len(model.calls) == 1 and "JSON" in system and track_usage is False
    assert row["mode"] == studio.SINGLE_MODE
    assert row["total_tokens"] == 101 and row["total_latency_ms"] >= 0
    for index, option in enumerate(row["options"], 1):
        assert option["option_id"] == f"opt_{index}" and option["index"] == index
        assert option["model_name"] == "mock-local-served" and option["provider"] == "ollama"
        assert option["usage_source"] == "exact_api" and not option["fallback_parsed"]
        assert {key: option[key] for key in candidate(angles[index - 1])} == candidate(angles[index - 1])
    assert [item["tokens_used"] for item in row["options"]] == [34, 34, 33]
    event, = workspace.usage
    assert event["caller_agent"] == "multi_option" and event["project_id"] == "gpu-study"
    assert (event["input_tokens"], event["output_tokens"], event["thinking_tokens"]) == (50, 44, 7)
    with closing(sqlite3.connect(workspace.db)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_text_only_client_estimates_usage_and_preserves_unstructured_output(workspace):
    class TextModel:
        def chat(self, system, user):
            return "建议先复现基线。\n细节见本段。"

    _, client = workspace.create(TextModel)
    row = generate(client, num_options=4)
    first, *missing = row["options"]
    assert len(missing) == 3 and all(option["error"] for option in missing)
    assert first["fallback_parsed"] and first["draft_content"] == "建议先复现基线。\n细节见本段。"
    assert first["effort_level"] == "medium" and first["steps"] == []
    assert first["usage_source"] == "estimated" and first["tokens_used"] == row["total_tokens"] > 0
    assert sum(option["tokens_used"] for option in missing) == 0
    assert workspace.usage[0]["usage_source"] == "estimated"


def test_total_only_usage_keeps_reported_count(workspace):
    class TotalOnlyModel:
        def chat_full(self, system, user):
            return {"text": json.dumps(make_reply(json.loads(user))), "usage": {"total_tokens": 22}}

    _, client = workspace.create(TotalOnlyModel)
    row = generate(client)
    assert row["total_tokens"] == 22 and [option["tokens_used"] for option in row["options"]] == [8, 7, 7]
    event, = workspace.usage
    assert sum(event[key] for key in ("input_tokens", "output_tokens", "thinking_tokens")) == 22


@pytest.mark.parametrize("overrides", [
    {"prompt": ""}, {"prompt": "  "}, {"prompt": "x" * 12001}, {"context": "x" * 20001},
    {"num_options": 1}, {"num_options": 5}, {"num_options": True}, {"preset": "unknown"}, {"mode": "invalid"},
    {"mode": studio.PARALLEL_MODE},
    {"mode": studio.PARALLEL_MODE, "models": [{"provider": "ollama", "model": "one"}]},
    {"mode": studio.PARALLEL_MODE, "models": [{"provider": "ollama", "model": ""}, {"model": "two"}]},
    {"mode": studio.PARALLEL_MODE, "models": [{"provider": "ollama", "model": ""},
                                             {"provider": "codex_cli", "model": "--help"}]},
])
def test_generate_rejects_invalid_parameters(model_client, overrides):
    model, _, client = model_client
    assert client.post(API + "/generate", json={"prompt": QUESTION, **overrides}).status_code == 422
    assert model.calls == []


def test_unavailable_default_model_returns_503(workspace):
    _, client = workspace.create(lambda: (None, "尚未配置模型"))
    response = client.post(API + "/generate", json={"prompt": QUESTION})
    assert response.status_code == 503 and "没有可用模型" in response.json()["detail"]
    assert client.get(API + "/history").json() == []


@pytest.mark.parametrize("failed", [set(), {"claude_code"}, {"ollama", "claude_code", "codex_cli"}])
def test_parallel_models_are_concurrent_and_fail_independently(workspace, failed):
    providers = ("ollama", "claude_code", "codex_cli")
    gate = Barrier(len(providers))
    models = {provider: Model(provider, provider + "-mock", gate, fail=provider in failed) for provider in providers}

    def factory(*, provider, model):
        assert models[provider].model == model
        return models[provider]

    _, client = workspace.create(factory)
    response = client.post(API + "/generate", json={"prompt": QUESTION, "mode": studio.PARALLEL_MODE,
                           "preset": "architecture", "num_options": 2,
                           "models": [{"provider": p, "model": models[p].model} for p in providers]})
    for provider, angle in zip(providers, studio.PROPOSAL_PRESETS["architecture"]):
        assert len(models[provider].calls) == 1
        assert models[provider].calls[0][1]["angles"] == [angle]
    if len(failed) == len(providers):
        assert response.status_code == 503 and "所有模型" in response.json()["detail"]
        assert client.get(API + "/history").json() == []
        return
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["total_tokens"] == (len(providers) - len(failed)) * 101
    assert [item["provider"] for item in row["options"]] == list(providers)
    assert [item["option_id"] for item in row["options"]] == ["opt_1", "opt_2", "opt_3"]
    for option in row["options"]:
        if option["provider"] in failed:
            assert option["error"] == "模型调用超时" and option["tokens_used"] == 0
            url = f"{API}/{row['proposal_id']}/select"
            assert client.post(url, json={"option_id": option["option_id"]}).status_code == 422
        else:
            assert not option["error"] and option["tokens_used"] == 101


def test_select_persists_markdown_receipt_and_optional_feedback(model_client, workspace, monkeypatch):
    _, _, client = model_client
    feedback = []
    integration = ModuleType("core.token_efficiency")
    integration.record_efficiency_feedback = lambda **event: feedback.append(event)
    monkeypatch.setitem(sys.modules, integration.__name__, integration)

    row = generate(client, project_id="gpu-study", session_id="chat-1", preset="experiment")
    url = f"{API}/{row['proposal_id']}"
    response = client.post(url + "/select", json={"option_id": "opt_2", "note": "优先验证"})
    assert response.status_code == 200
    receipt = response.json()
    assert receipt["selected_option"] == row["options"][1]
    assert "### 执行步骤\n1. 固定数据划分" in receipt["adopted_prompt"]
    assert "记录每次运行的预算和指标。" in receipt["adopted_prompt"]
    saved = asdict(studio.MultiOptionStore(workspace.db).get(row["proposal_id"]))
    assert saved == receipt["proposal"] and saved["selected_option_id"] == "opt_2"
    assert saved["selected_at"] and saved["selection_note"] == "优先验证"
    assert feedback == [{"kind": "proposal_selected", "model_name": "mock-local-served", "provider": "ollama",
                         "tokens_used": 34, "option_count": 3, "selected_index": 2,
                         "proposal_id": row["proposal_id"], "option_id": "opt_2",
                         "project_id": "gpu-study", "session_id": "chat-1", "task_type": "experiment"}]
    assert client.post(url + "/select", json={"option_id": "opt_9"}).status_code == 404
    assert client.post(API + "/missing/select", json={"option_id": "opt_1"}).status_code == 404


def test_synthesis_requires_two_usable_ids_persists_result_and_keeps_selection(model_client, workspace, monkeypatch):
    model, _, client = model_client
    monkeypatch.setitem(sys.modules, "core.token_efficiency", None)
    row = generate(client, num_options=2)
    url = f"{API}/{row['proposal_id']}"
    assert client.post(url + "/select", json={"option_id": "opt_2"}).status_code == 200
    for ids in (["opt_1"], ["opt_1", "opt_1"], ["opt_1", "unknown"]):
        assert client.post(url + "/synthesize", json={"option_ids": ids}).status_code == 422
    assert client.post(API + "/missing/synthesize", json={"option_ids": ["opt_1", "opt_2"]}).status_code == 404
    feedback = []
    integration = ModuleType("core.token_efficiency")
    integration.record_efficiency_feedback = lambda **event: feedback.append(event)
    monkeypatch.setitem(sys.modules, integration.__name__, integration)
    response = client.post(url + "/synthesize", json={"option_ids": ["opt_1", "opt_2"], "instruction": "预算优先"})
    assert response.status_code == 200, response.text
    result = response.json()["synthesis"]
    assert result["title"] == "分阶段验证" and result["tokens_used"] == 101
    assert result["source_option_ids"] == ["opt_1", "opt_2"]
    assert result["model_name"] == "mock-local-served" and result["merged_content"].startswith("先全量复用基线")
    assert len(model.calls) == 2 and client.get(url).json()["synthesized_result"] == result
    request = model.calls[1][1]
    assert request["instruction"] == "预算优先" and request["context"] == CONTEXT
    assert [option["option_id"] for option in request["options"]] == ["opt_1", "opt_2"]
    assert client.get(url).json()["selected_option_id"] == "opt_2"
    assert [event["task_type"] for event in workspace.usage] == ["proposal_generation", "proposal_synthesis"]
    assert [(event["kind"], event["option_id"], event["selected_index"]) for event in feedback] == [
        ("proposal_selected", "opt_1", 1), ("proposal_selected", "opt_2", 2),
    ]


def test_history_and_detail_are_project_scoped_and_reject_cross_origin(model_client):
    _, _, client = model_client
    first = generate(client, project_id="local")
    second = generate(client, project_id="other")
    third = generate(client, project_id="local")
    assert client.get(API + "/history", params={"project_id": "local"}).json() == [third, first]
    assert client.get(API + "/history", params={"limit": 2}).json() == [third, second]
    assert client.get(API + "/history", params={"limit": 101}).status_code == 422
    detail = client.get(f"{API}/{second['proposal_id']}")
    assert detail.json() == second and detail.headers["cache-control"] == "no-store"
    assert client.get(API + "/missing").status_code == 404
    assert client.get(API + "/history", headers={"origin": "https://foreign.invalid"}).status_code == 403


def test_default_builder_uses_chat_and_resolves_explicit_targets(workspace, monkeypatch):
    from app.backend import chat, config
    from app.backend.llm_runtime import LLMTarget

    model = Model()
    monkeypatch.setattr(chat, "build_llm_client", lambda: (model, ""))
    monkeypatch.setattr(config, "config", SimpleNamespace(llm=SimpleNamespace(
        provider="openai", llm_model="cloud", llm_base_url="https://provider.invalid/v1", llm_api_key="dummy",
        ollama_model="local-configured", max_tokens=2048,
    )))
    monkeypatch.setattr("core.cli_agents.find_agent_binary", lambda provider: f"/mock/{provider}")
    monkeypatch.setattr(LLMTarget, "build_client", lambda self, max_tokens: (self, ""))

    assert studio._build_client() == (model, "")
    ollama, _ = studio._build_client(provider="ollama", model="")
    assert (ollama.model, ollama.base_url, ollama.api_key) == ("local-configured", "http://localhost:11434/v1", "ollama")
    cli, _ = studio._build_client(provider="codex_cli", model="explicit-model")
    assert (cli.model, cli.base_url) == ("explicit-model", "cli://codex_cli")
