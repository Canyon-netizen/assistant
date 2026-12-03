import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import config, llm_runtime
from app.backend.subagent_squads_api import register_subagent_squads_routes
from core import cli_agents
from core import subagent_squads as squads


@pytest.fixture
def service(tmp_path):
    store = squads.SubagentSquadService(tmp_path / "subagent_squads.db")
    try:
        yield store
    finally:
        store.close()


def agent(store, name, role=None, **options):
    return store.create_agent(name, role or name, system_prompt=f"指令 {name}", **options)


def result(text, status="ok"):
    return {"text": text, "status": status, "error": "测试不可用" if status == "error" else "",
            "provider": "ollama", "model": "mock", "usage": {"output_tokens": 5},
            "elapsed_ms": 7, "thinking": "分析"}


def test_agent_crud_and_storage(service):
    created = agent(service, "Straße", provider="antigravity_cli", model="custom/typed-slug",
                    api_key="local-credential", tags=["literature", "literature"])
    key = created["agent_id"]
    assert created["model"] == "custom/typed-slug"
    assert created["tags"] == ["literature"]
    assert created["api_key"] == "***" and created["has_api_key"]
    assert service.get_agent(key) == created
    assert service.list_agents() == [created]
    with pytest.raises(ValueError):
        agent(service, "STRASSE")
    assert service.update_agent(key, name="New", api_key="***")["has_api_key"]
    assert service.update_agent(key, model="user typed model")["model"] == "user typed model"
    assert not service.update_agent(key, api_key="")["has_api_key"]
    with service._db() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert service.db_path.stat().st_mode & 0o777 == 0o600
    assert service.delete_agent(key) == key
    with pytest.raises(KeyError):
        service.get_agent(key)


def test_provider_resolution_and_secret_isolation(service, monkeypatch):
    settings = SimpleNamespace(provider="openai", llm_base_url="https://saved.example/v1",
                               llm_api_key="saved-credential", llm_model="global", ollama_model="local")
    monkeypatch.setattr(config, "config", SimpleNamespace(llm=settings))
    captured = []

    def build(target):
        captured.append(target)

        class Client:
            def chat_full(self, system, user, *, reasoning_effort, cancel_event):
                assert (system, user, reasoning_effort) == ("指令 Writer", "task", "high")
                assert not cancel_event.is_set()
                raise RuntimeError("provider returned saved-credential and personal-credential")
        return Client(), ""

    monkeypatch.setattr(llm_runtime.LLMTarget, "build_client", build)
    created = agent(service, "Writer", model="user typed model", reasoning_effort="high",
                    base_url="https://other.example/v1", api_key="personal-credential")
    key = created["agent_id"]
    assert created["api_key"] == "***"
    calls = [
        ("https://other.example/v1", "personal-credential", "personal-credential"),
        ("https://other.example/v1", "", ""),
        ("", "", "saved-credential"),
        ("https://saved.example/v1", "personal-credential", "personal-credential"),
    ]
    for url, override, expected in calls:
        service.update_agent(key, base_url=url, api_key=override)
        run = service.run_agent_sync(key, "task")
        assert run["status"] == "failed"
        assert (captured[-1].api_key, captured[-1].model, captured[-1].provider) == (
            expected, "user typed model", "openai",
        )
        serialized = json.dumps(service.get_run(run["run_id"]))
        assert "saved-credential" not in serialized
        if expected == "personal-credential":
            assert "personal-credential" not in serialized
        assert "personal-credential" not in json.dumps(service.get_agent(key))

    settings.provider = "ollama"
    service.update_agent(key, base_url="")
    service.run_agent_sync(key, "task")
    assert (captured[-1].provider, captured[-1].model) == ("ollama", "user typed model")


@pytest.mark.parametrize("cli_provider", ["antigravity_cli", "pi_cli", "hermes_cli"])
def test_cli_chat_and_workspace(service, monkeypatch, tmp_path, cli_provider):
    captured = []

    class Client:
        def __init__(self, provider, *, model, timeout):
            captured.append((provider, model, timeout))

        def chat_full(self, system, user, *, reasoning_effort, cancel_event):
            captured.append((system, user, reasoning_effort, cancel_event))
            return {"text": "chat", "thinking": "thought", "reported_model": "resolved-slug",
                    "usage": {"available": True, "details": {"thinking_tokens": 3}}}

    def workspace(provider, task, **kwargs):
        captured.append((provider, task, kwargs))
        return {"ok": True, "output": "workspace"}

    monkeypatch.setattr(cli_agents, "CLIAgentClient", Client)
    monkeypatch.setattr(cli_agents, "run_agent_task", workspace)
    if cli_provider not in cli_agents.CLI_AGENT_SPECS:
        monkeypatch.setitem(cli_agents.CLI_AGENT_SPECS, cli_provider, {"default_model": "测试模型"})
    key = agent(service, "Coder", provider=cli_provider, model="my-slug",
                reasoning_effort="xhigh")["agent_id"]
    event = threading.Event()
    run = service.run_agent_sync(key, "task", timeout=7, cancel_event=event)
    assert run["final_output"] == "chat"
    output = service.get_run(run["run_id"])["messages"][1]
    assert output["model"] == "resolved-slug"
    assert output["usage"] == {"available": True, "details": {"thinking_tokens": 3}}
    assert captured == [(cli_provider, "my-slug", 7), ("指令 Coder", "task", "xhigh", event)]
    for mode, writable in (("workspace_ro", False), ("workspace_rw", True)):
        service.update_agent(key, execution_mode=mode)
        run = service.run_agent_sync(key, "task", workdir=str(tmp_path), timeout=7)
        assert run["final_output"] == "workspace"
        provider, prompt, options = captured[-1]
        assert (provider, prompt) == (cli_provider, "指令 Coder\n\ntask")
        assert options["allow_write"] is writable and options["workdir"] == str(tmp_path)
        assert options["model"] == "my-slug" and options["timeout"] == 7
    for invalid in ("", "/", "~", str(tmp_path / "missing")):
        run = service.run_agent_sync(key, "task", workdir=invalid)
        assert run["status"] == "failed" and run["error"] == "工作目录无效，请选择具体项目目录"


def test_cli_columns_migrate_legacy_store(service):
    original = agent(service, "Reader", provider="claude_code", model="saved", tags=["paper"],
                     api_key="old-key")
    other = agent(service, "Reviewer")
    team = service.create_squad("Team", member_agent_ids=[original["agent_id"], other["agent_id"]])
    with service._db(write=True) as db:
        for column in ("cli_binary", "cli_args_json", "cli_input_mode", "cli_output_mode"):
            db.execute(f"ALTER TABLE subagents DROP COLUMN {column}")

    for _ in range(2):
        reopened = squads.SubagentSquadService(service.db_path)
        try:
            assert reopened.get_agent(original["agent_id"]) == original
            assert reopened.list_agents() == [original, other]
            assert reopened.get_squad(team["squad_id"]) == team
            with reopened._db() as db:
                row = db.execute(
                    "SELECT api_key, cli_binary, cli_args_json, cli_input_mode, cli_output_mode "
                    "FROM subagents WHERE agent_id = ?", (original["agent_id"],),
                ).fetchone()
                assert tuple(row) == ("old-key", "", "[]", "stdin", "text")
        finally:
            reopened.close()


def test_custom_cli_dispatch(service, monkeypatch, tmp_path):
    validated = []
    captured = []

    def validate(cli_binary, cli_args, cli_input_mode, cli_output_mode):
        validated.append((cli_binary, cli_args, cli_input_mode, cli_output_mode))
        return dict(cli_binary=cli_binary, cli_args=list(cli_args), cli_input_mode=cli_input_mode,
                    cli_output_mode=cli_output_mode)

    def run(cli_binary, cli_args, **kwargs):
        captured.append((cli_binary, cli_args, kwargs))
        return {"ok": True, "status": "ok", "text": "answer dispatch-secret", "thinking": "thought",
                "model": "", "usage": {"output_tokens": 2}}

    module = SimpleNamespace(validate_custom_cli_config=validate, run_custom_cli=run)
    monkeypatch.setitem(sys.modules, "core.custom_cli", module)
    key = agent(service, "Custom", provider="custom_cli", cli_binary="custom-agent",
                cli_args=("--once", "--once"), cli_input_mode="arg", cli_output_mode="jsonl",
                api_key="dispatch-secret")["agent_id"]
    assert validated == [("custom-agent", ("--once", "--once"), "arg", "jsonl")]
    event = threading.Event()
    for mode, model, workdir in (("chat", "", ""), ("workspace_ro", "typed", str(tmp_path.resolve()))):
        service.update_agent(key, execution_mode=mode, model=model)
        run_result = service.run_agent_sync(key, "task", workdir=str(tmp_path), timeout=7, cancel_event=event)
        assert run_result["status"] == "completed"
        message = service.get_run(run_result["run_id"])["messages"][1]
        assert message["model"] == (model or "custom-agent") and message["provider"] == "custom_cli"
        assert message["thinking"] == "thought" and message["usage"] == {"output_tokens": 2}
        assert "dispatch-secret" not in run_result["final_output"]
        assert captured[-1] == ("custom-agent", ["--once", "--once"], {
            "prompt": "task", "system_prompt": "指令 Custom", "model": model,
            "workdir": workdir, "input_mode": "arg", "output_mode": "jsonl",
            "cancel_event": event, "timeout": 7,
        })
    assert service.run_agent_sync(key, "task", workdir="/")["status"] == "failed"
    assert len(captured) == 2

    module.run_custom_cli = lambda *args, **kwargs: {"status": "cancelled", "text": "partial"}
    cancelled = service.run_agent_sync(key, "task", workdir=str(tmp_path))
    assert cancelled["status"] == "cancelled" and cancelled["final_output"] == ""
    monkeypatch.setitem(sys.modules, "core.custom_cli", None)
    failed = service.run_agent_sync(key, "task", workdir=str(tmp_path))
    assert failed["status"] == "failed" and "自定义 CLI 运行模块暂不可用" in failed["error"]


@pytest.mark.parametrize("mode", squads.COORDINATION_MODES)
def test_squad_crud(service, mode):
    first, second = (agent(service, name)["agent_id"] for name in ("first", "second"))
    team = service.create_squad("Team", coordination_mode=mode, member_agent_ids=[second, first],
                                leader_agent_id=first, max_rounds=3)
    key = team["squad_id"]
    assert service.list_squads() == [team]
    assert service.get_squad(key)["member_agent_ids"] == [second, first]
    assert service.update_squad(key, description="new")["coordination_mode"] == mode
    for changes in ({"max_rounds": 4}, {"coordination_mode": "other"}, {"member_agent_ids": [first, first]},
                    {"member_agent_ids": [first, "missing"]}):
        with pytest.raises(ValueError):
            service.update_squad(key, **changes)
    with pytest.raises(ValueError):
        service.delete_agent(first)
    assert service.delete_squad(key) == key
    assert not service.list_squads()


def test_single_agent_transcript(service, monkeypatch):
    monkeypatch.setattr(squads, "_execute_agent_call", lambda *args, **kwargs: result("reply"))
    key = agent(service, "Writer")["agent_id"]
    run = service.run_agent_sync(key, "goal")
    detail = service.get_run(run["run_id"])
    assert detail["run"] == run and run["status"] == "completed" and run["final_output"] == "reply"
    dispatch, output = detail["messages"]
    assert (dispatch["seq"], dispatch["phase"], dispatch["speaker_type"], dispatch["content"]) == (
        1, "dispatch", "user", "goal",
    )
    assert (output["phase"], output["thinking"], output["usage"], output["elapsed_ms"]) == (
        "agent_output", "分析", {"output_tokens": 5}, 7,
    )
    assert detail["by_agent"] == [{
        "agent_id": key, "name": "Writer", "role": "Writer",
        "speaker_name": "Writer", "speaker_role": "Writer",
        "provider": "ollama", "model": "mock", "messages": [output],
    }]


@pytest.mark.parametrize("mode", ["parallel_synthesize", "roundtable_debate"])
def test_parallel_and_debate_record_completion_order(service, monkeypatch, mode):
    first, second = [agent(service, name, f"role {name}")["agent_id"] for name in ("A", "B")]
    key = service.create_squad("Panel", coordination_mode=mode, member_agent_ids=[first, second])["squad_id"]
    both_started = threading.Barrier(2)
    release_a = threading.Event()
    seen = []

    def execute(member, prompt, workdir, event, timeout):
        name = member["name"]
        seen.append((name, prompt))
        if prompt == "goal":
            both_started.wait(0.75)
            if name == "A" and not release_a.wait(0.75):
                raise RuntimeError("未观察到 B 先写入")
            return result(f"initial {name}")
        if name == "协调员":
            return result("synthesis")
        return result(f"review {name}")

    monkeypatch.setattr(squads, "_execute_agent_call", execute)
    run = service.start_squad_run(key, "goal")
    assert run["status"] == "running"
    run_id = run["run_id"]
    partial = wait_for(service, run_id, lambda detail: len(detail["messages"]) > 1)
    assert [message["speaker_name"] for message in partial["messages"]] == ["用户", "B"]
    release_a.set()
    detail = wait_for(service, run_id)
    messages = detail["messages"]
    assert detail["run"]["final_output"] == "synthesis"
    assert [message["seq"] for message in messages] == list(range(1, len(messages) + 1))
    assert [message["speaker_name"] for message in messages[1:3]] == ["B", "A"]
    assert [message["phase"] for message in messages[:3]] == ["dispatch", "agent_output", "agent_output"]
    assert messages[-1]["phase"] == "synthesis" and messages[-1]["speaker_type"] == "coordinator"
    assert messages[-1]["recipient_name"] == "用户"
    assert all("initial A" in prompt and "initial B" in prompt and "role A" in prompt
               for _, prompt in seen if prompt != "goal")
    if mode == "roundtable_debate":
        assert [(m["phase"], m["round_no"]) for m in messages[3:]] == [
            ("peer_review", 2), ("peer_review", 2), ("synthesis", 3),
        ]
        assert all(len(group["messages"]) == 2 for group in detail["by_agent"])
    else:
        assert len(messages) == 4 and messages[1]["recipient_name"] == "队长 / 全员"


@pytest.mark.parametrize("leader_index", [None, 0, 2])
def test_sequential_pipeline(service, monkeypatch, leader_index):
    members = [agent(service, name)["agent_id"] for name in ("A", "B", "C")]
    key = service.create_squad("Pipeline", coordination_mode="sequential_pipeline",
                               member_agent_ids=members,
                               leader_agent_id=members[leader_index] if leader_index is not None else "")["squad_id"]
    seen = []

    def execute(member, prompt, workdir, event, timeout):
        seen.append((member["name"], prompt))
        return result(f"answer {member['name']}")

    monkeypatch.setattr(squads, "_execute_agent_call", execute)
    run = service.run_squad_sync(key, "goal")
    detail = service.get_run(run["run_id"])
    handoffs = detail["messages"][1:4]
    assert [(m["phase"], m["speaker_name"], m["recipient_name"], m["round_no"]) for m in handoffs] == [
        ("handoff", "A", "B", 1), ("handoff", "B", "C", 2), ("handoff", "C", "用户", 3),
    ]
    assert [name for name, _ in seen[:3]] == ["A", "B", "C"]
    assert "goal" in seen[2][1] and "answer A" in seen[2][1] and "answer B" in seen[2][1]
    if leader_index == 0:
        assert detail["messages"][-1]["phase"] == "synthesis"
        assert detail["messages"][-1]["speaker_agent_id"] == members[0]
        assert run["final_output"] == "answer A"
    else:
        assert len(seen) == 3 and run["final_output"] == "answer C"


def wait_for(service, run_id, predicate=lambda detail: detail["run"]["status"] != "running"):
    deadline = time.monotonic() + 0.75
    while time.monotonic() < deadline:
        detail = service.get_run(run_id)
        if predicate(detail):
            return detail
        time.sleep(0.002)
    pytest.fail("后台运行未及时到达预期状态")


def test_cancellation_and_close(service, monkeypatch):
    started = threading.Event()
    stopped = threading.Event()

    def execute(member, prompt, workdir, event, timeout):
        started.set()
        assert event.wait(0.75)
        stopped.set()
        return result("late output")

    monkeypatch.setattr(squads, "_execute_agent_call", execute)
    key = agent(service, "Worker")["agent_id"]
    run_id = service.start_agent_run(key, "task")["run_id"]
    assert started.wait(0.75)
    assert service.cancel_run(run_id)["status"] == "cancelled"
    assert stopped.wait(0.75)
    service.close()
    detail = service.get_run(run_id)
    assert detail["run"]["finished_at"] is not None and detail["run"]["final_output"] == ""
    assert [m["phase"] for m in detail["messages"]] == ["dispatch", "system"]
    assert not service._active_runs


def test_cap_and_close_cancel_active_run(tmp_path, monkeypatch):
    started = threading.Event()

    def execute(member, prompt, workdir, event, timeout):
        started.set()
        assert event.wait(0.75)
        return result("late output")

    monkeypatch.setattr(squads, "_execute_agent_call", execute)
    store = squads.SubagentSquadService(tmp_path / "cap.db", max_active_runs=1)
    try:
        key = agent(store, "Worker")["agent_id"]
        run = store.start_agent_run(key, "first")
        assert started.wait(0.75)
        with pytest.raises(ValueError):
            store.run_agent_sync(key, "second")
    finally:
        store.close()
    assert not store._active_runs
    assert store.list_runs() == [store.get_run(run["run_id"])["run"]]
    assert store.list_runs()[0]["status"] == "cancelled"


def test_advisor_llm_sanitization_and_apply(service, monkeypatch):
    assert service.recommend_organization()["source"] == "rule"
    monkeypatch.setitem(sys.modules, "core.custom_cli", None)
    a = agent(service, "Reader", api_key="advisor-credential", provider="custom_cli",
              cli_binary="reader-cli", cli_args=["private-argument"])["agent_id"]
    b = agent(service, "Reader 2")["agent_id"]
    c = agent(service, "Reviewer")["agent_id"]
    existing = service.create_squad("Existing", member_agent_ids=[a, c, b], leader_agent_id=b)
    pair = service.create_squad("Pair", member_agent_ids=[a, b])
    create_merge = {"source_agent_ids": [a, b, a, 2, "missing"], "suggested_name": "Reader",
                    "suggested_role": "Literature", "suggested_system_prompt": "Read",
                    "suggested_provider": "antigravity_cli", "suggested_model": "custom"}
    create_squad = {"name": "Recommended", "member_agent_ids": [a, c, "missing"],
                    "leader_agent_id": "unknown", "coordination_mode": "roundtable_debate"}

    def execute(member, prompt, workdir, event, timeout):
        assert "advisor-credential" not in prompt and "run_count" in prompt and "Existing" in prompt
        assert '"cli_binary": "reader-cli"' in prompt and "private-argument" not in prompt
        return result("```json\n" + json.dumps({
            "summary": "advisor-credential",
            "merge_suggestions": [
                create_merge,
                {**create_merge, "suggested_provider": "invalid"},
                {**create_merge, "suggested_provider": "custom_cli"},
                {**create_merge, "suggested_provider": "custom_cli", "cli_binary": "invented"},
            ],
            "squad_suggestions": [create_squad, {**create_squad, "coordination_mode": "invalid"},
                                  {**create_squad, "member_agent_ids": [c, "missing"]}],
        }) + "\n```")

    monkeypatch.setattr(squads, "_execute_agent_call", execute)
    recommendation = service.recommend_organization()
    assert recommendation["source"] == "llm" and "advisor-credential" not in recommendation["summary"]
    merge, = recommendation["merge_suggestions"]
    proposed, = recommendation["squad_suggestions"]
    assert merge["source_agent_ids"] == [a, b] and proposed["leader_agent_id"] == ""
    assert proposed["member_agent_ids"] == [a, c]
    with pytest.raises(ValueError):
        service.apply_merge([a, b], name="Reviewer", role="Reader", system_prompt="")
    assert not service.get_agent(a)["archived"]
    applied = service.apply_squad(**{key: value for key, value in proposed.items() if key != "reason"})
    merged = service.apply_merge(merge["source_agent_ids"], name=merge["suggested_name"],
                                 role=merge["suggested_role"], system_prompt=merge["suggested_system_prompt"],
                                 provider=merge["suggested_provider"], model=merge["suggested_model"])
    new = merged["agent"]["agent_id"]
    assert merged["archived_ids"] == [a, b]
    assert all(service.get_agent(key)["merged_into"] == new for key in (a, b))
    assert {item["agent_id"] for item in service.list_agents()} == {new, c}
    for team in (existing, applied["squad"]):
        assert service.get_squad(team["squad_id"])["member_agent_ids"] == [new, c]
    assert service.get_squad(existing["squad_id"])["leader_agent_id"] == new
    assert service.get_squad(pair["squad_id"])["member_agent_ids"] == [new]


@pytest.mark.parametrize("failure", [result("", "error"), result("invalid json")])
def test_advisor_heuristic(service, monkeypatch, failure):
    monkeypatch.setitem(sys.modules, "core.custom_cli", None)
    a = agent(service, "A", tags=["Reading"], provider="custom_cli",
              cli_binary="reader-cli", model="local-model")["agent_id"]
    b = agent(service, "B", tags=["reading"])["agent_id"]
    c = agent(service, "Reviewer", "code review")["agent_id"]
    d = agent(service, "Writer", "writing")["agent_id"]
    monkeypatch.setattr(squads, "_execute_agent_call", lambda *args, **kwargs: failure)
    found = service.recommend_organization()
    assert found == service.recommend_organization() and found["source"] == "heuristic"
    merge = found["merge_suggestions"][0]
    assert merge["source_agent_ids"] == [a, b]
    assert merge["suggested_provider"] == "active" and merge["suggested_model"] == ""
    assert found["squad_suggestions"][0]["member_agent_ids"] == [d, c]
    assert found["squad_suggestions"][0]["coordination_mode"] == "sequential_pipeline"


def test_singleton_root_change(tmp_path, monkeypatch):
    monkeypatch.setattr(squads, "_service", None)
    monkeypatch.setattr(squads, "data_root", lambda: tmp_path / "first")
    first = squads.get_subagent_squad_service()
    assert first is squads.get_subagent_squad_service()
    monkeypatch.setattr(squads, "data_root", lambda: tmp_path / "second")
    second = squads.get_subagent_squad_service()
    try:
        assert second is not first and first._closed
        assert second.db_path.parent.name == "second"
    finally:
        second.close()


def test_routes(service, monkeypatch):
    app = FastAPI()
    register_subagent_squads_routes(app, service=service)
    monkeypatch.setattr(squads, "_execute_agent_call", lambda *args, **kwargs: result("reply"))
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        prefix = "/api/subagents"
        denied = client.post(prefix + "/agents", headers={"Origin": "https://remote.example"}, content="{")
        assert denied.status_code == 403 and denied.headers["cache-control"] == "no-store"
        for url in ("/runs/missing", "/runs?limit=0"):
            response = client.get(prefix + url)
            assert response.status_code == (404 if "missing" in url else 422)
            assert response.headers["cache-control"] == "no-store"
        invalid = client.post(prefix + "/agents", json={"name": "A", "role": "R", "api_key": ["sensitive"]})
        assert invalid.status_code == 422 and "sensitive" not in invalid.text
        invalid_run = client.post(prefix + "/agents/missing/run", json={"task": " "})
        assert invalid_run.status_code == 422

        def request(method, url, body=None):
            response = client.request(method, prefix + url, json=body)
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            data = response.json()
            assert data["status"] == "ok"
            return data

        a, b, c = [request("POST", "/agents", {"name": name, "role": name})["agent"]["agent_id"]
                   for name in ("Read", "Code", "Review")]
        assert len(request("GET", "/agents")["agents"]) == 3
        assert request("PUT", f"/agents/{a}", {"model": "typed"})["agent"]["model"] == "typed"
        team = request("POST", "/squads", {"name": "Team", "member_agent_ids": [a, b, c]})["squad"]
        key = team["squad_id"]
        assert request("PUT", f"/squads/{key}", {"description": "test"})["squad"]["description"] == "test"
        for url in (f"/agents/{a}/run", f"/squads/{key}/run"):
            run_id = request("POST", url, {"task": "task"})["run"]["run_id"]
            assert wait_for(service, run_id)["run"]["final_output"] == "reply"
            assert request("GET", f"/runs/{run_id}")["messages"][0]["phase"] == "dispatch"
            assert request("POST", f"/runs/{run_id}/cancel")["run"]["status"] == "completed"
        assert len(request("GET", "/runs")["runs"]) == 2
        assert request("POST", "/recommend-organization")["recommendation"]["source"] == "heuristic"
        assert request("POST", "/apply-merge", {
            "name": "Read", "role": "Read/Code", "system_prompt": "Read and code", "source_agent_ids": [a, b],
        })["archived_ids"] == [a, b]
        assert request("POST", "/apply-squad", {"name": "New", "member_agent_ids": [
            agent["agent_id"] for agent in request("GET", "/agents")["agents"]
        ]})["squad"]["name"] == "New"
        overview = request("GET", "/overview")
        assert len(overview["agents"]) == len(overview["squads"]) == len(overview["runs"]) == 2
        assert overview["providers"] == list(squads.SUPPORTED_PROVIDERS)
        assert len(request("GET", "/squads")["squads"]) == 2
        assert request("DELETE", f"/squads/{key}")["deleted"] == key
        assert request("DELETE", f"/agents/{a}")["deleted"] == a


def test_cli_agent_routes(service, monkeypatch):
    monkeypatch.setitem(sys.modules, "core.custom_cli", None)
    app = FastAPI()
    register_subagent_squads_routes(app, service=service)
    with TestClient(app, base_url="http://testserver", headers={"Origin": "http://testserver"}) as client:
        url = "/api/subagents/agents"
        defaults = {"cli_binary": "", "cli_args": [], "cli_input_mode": "stdin", "cli_output_mode": "text"}
        custom = {"cli_binary": "agent-cli", "cli_args": ["-q", "-q"], "cli_input_mode": "arg",
                  "cli_output_mode": "jsonl"}
        created = []
        for provider in ("pi_cli", "hermes_cli", "custom_cli"):
            expected = custom if provider == "custom_cli" else defaults
            body = {"name": provider, "role": "R", "provider": provider}
            response = client.post(url, json={**body, **(custom if provider == "custom_cli" else {})})
            assert response.status_code == 200, response.text
            item = response.json()["agent"]
            assert {field: item[field] for field in expected} == expected
            assert "cli_args_json" not in item
            edit = {"model": "edited"}
            if provider == "custom_cli":
                edit["cli_args"] = ["--quiet"]
                expected = {**expected, "cli_args": ["--quiet"]}
            response = client.put(f"{url}/{item['agent_id']}", json=edit)
            assert response.status_code == 200, response.text
            item = response.json()["agent"]
            assert item["provider"] == provider and item["model"] == "edited"
            assert {field: item[field] for field in expected} == expected
            created.append(item)

        def invalid(provider="custom_cli", **fields):
            response = client.post(url, json={"name": "Bad", "role": "R", "provider": provider,
                                              "cli_binary": "agent-cli", **fields})
            assert response.status_code == 422, response.text

        for binary in ("", "agent cli", "-flag", "agent\0cli", "agent\ncli"):
            invalid(cli_binary=binary)
        for provider in ("custom_cli", "pi_cli"):
            invalid(provider, cli_input_mode="pipe")
            invalid(provider, cli_output_mode="json")
        invalid(cli_args=["-q"] * 33)
        invalid(cli_args=[1])
        assert client.get(url).json()["agents"] == created
        overview = client.get("/api/subagents/overview").json()
        assert {"pi_cli", "hermes_cli", "custom_cli"} <= set(overview["providers"])
        presets = overview["custom_cli_presets"]
        assert len(presets) == 4
        assert all(preset.keys() == {*defaults, "id", "label", "hint"} for preset in presets)

        merge = {"name": "Merged", "role": "R", "system_prompt": "", "provider": "custom_cli",
                 "source_agent_ids": [item["agent_id"] for item in created[:2]]}
        response = client.post("/api/subagents/apply-merge", json=merge)
        assert response.status_code == 422
        assert client.get(url).json()["agents"] == created
        response = client.post("/api/subagents/apply-merge", json={**merge, **custom})
        assert response.status_code == 200, response.text
        merged = response.json()["agent"]
        assert {field: merged[field] for field in custom} == custom


def test_custom_cli_probe_route(service, monkeypatch):
    app = FastAPI()
    register_subagent_squads_routes(app, service=service)
    probe = {"installed": True, "binary": "agent-cli", "path": "/bin/agent-cli",
             "version": "1.0", "message": ""}
    calls = []

    def probe_cli(cli_binary, *, timeout=5.0):
        calls.append((cli_binary, timeout))
        return probe

    presets = [{"id": "worker-preset", "label": "Worker preset", "cli_binary": "agent-cli", "cli_args": [],
                "cli_input_mode": "stdin", "cli_output_mode": "text", "hint": ""}]
    monkeypatch.setitem(sys.modules, "core.custom_cli", SimpleNamespace(
        probe_custom_cli=probe_cli, CUSTOM_CLI_PRESETS=presets,
    ))
    url = "/api/subagents/probe-custom-cli"
    body = {"cli_binary": "agent-cli"}
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        for headers in ({"Origin": "https://remote.example"}, {"Sec-Fetch-Site": "cross-site"},
                        {"X-Forwarded-For": "127.0.0.1"}):
            response = client.post(url, headers=headers, content="{")
            assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
        assert client.post(url, json={**body, "cli_args": []}).status_code == 422
        assert calls == []
        response = client.post(url, json=body)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.json() == {"status": "ok", "probe": probe}
        assert calls == [("agent-cli", 5.0)]
        assert client.get("/api/subagents/overview").json()["custom_cli_presets"] == presets

        monkeypatch.setitem(sys.modules, "core.custom_cli", None)
        response = client.post(url, json=body)
        assert response.status_code == 503 and response.headers["cache-control"] == "no-store"
