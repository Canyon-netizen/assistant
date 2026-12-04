"""飞书课题删除确认及受控写工具的离线回归。"""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, im_bot_gateway, session
from app.backend.research_projects import ProjectConflict, ProjectStore, register_research_project_routes
from core import im_pending_actions as pending
from core.im_research_chat import run_im_research_turn
from core.research_harness import build_default_research_tools

OWNER = {"channel": "feishu", "sender_id": "ou_owner", "chat_id": "oc_research"}
PROJECT_TOOL = "manage_research_project"
MEMORY_TOOL = "manage_personal_memory"


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(im_bot_gateway, "runtime_footer", lambda: "离线测试")


def _project(title="实验设计", *, archived=False):
    store = ProjectStore()
    project = store.create({"request_id": uuid4().hex, "title": title, "objective": "复现基线"})
    if archived:
        project = store.update(project["id"], {"revision": project["revision"], "status": "archived"})
    return project


def _request(*projects, **options):
    return pending.create_pending_delete_projects([project["id"] for project in projects], **OWNER, **options)


def test_project_delete_archived_revision_and_associations():
    store = ProjectStore()
    project = _project()
    pid = project["id"]
    with pytest.raises(ProjectConflict, match="请先归档"):
        store.delete(pid)
    archived = store.update(pid, {"revision": 1, "status": "archived"})
    with pytest.raises(ProjectConflict, match="已被修改"):
        store.delete(pid, expected_revision=1)
    with store.connection() as conn:
        conn.execute("INSERT INTO project_tasks VALUES (?, ?, ?, ?)", (pid, "a" * 32, "复现", 1))
        for table in ("project_directions", "project_papers"):
            conn.execute(f"CREATE TABLE {table} (project_id TEXT)")
            conn.execute(f"INSERT INTO {table} VALUES (?), (?)", (pid, "b" * 32))
    assert store.delete(pid, expected_revision=2) == archived
    with pytest.raises(KeyError):
        store.get(pid)
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM project_tasks").fetchone()[0] == 0
        for table in ("project_directions", "project_papers"):
            assert [row[0] for row in conn.execute(f"SELECT project_id FROM {table}")] == ["b" * 32]


def test_delete_http_route():
    app = FastAPI()
    register_research_project_routes(app)
    client = TestClient(app)
    project = _project()
    url = f"/api/research-projects/{project['id']}"
    assert client.delete(url).status_code == 409
    archived = client.patch(url, json={"status": "archived", "revision": 1}).json()["project"]
    assert client.delete(url, params={"revision": 1}).status_code == 409
    assert client.delete(url, params={"revision": 2}).json() == {"status": "ok", "deleted": archived}
    assert client.delete(url).status_code == 404


def test_pending_ownership_deduplication_and_bare_confirmation():
    active = _project("活跃课题")
    with pytest.raises(ValueError, match="活跃课题"):
        _request(active)
    project = _project(archived=True)
    action = _request(project, project)
    assert pending.ACTION_ID_RE.fullmatch(action["action_id"])
    assert len(action["items"]) == 1
    assert pending.list_pending_actions(**OWNER) == [action]
    for change in ({"sender_id": "ou_other"}, {"chat_id": "oc_other"}, {"channel": "telegram"}):
        identity = dict(OWNER, **change)
        assert not pending.list_pending_actions(**identity)
        assert pending.confirm_pending_action(action["action_id"], **identity)[0] == "not_found"
        assert pending.cancel_pending_action(action["action_id"], **identity)[0] == "not_found"
    status, message, result = pending.confirm_pending_action(**OWNER)
    assert status == "ok" and project["title"] in message
    assert result == {"action_id": action["action_id"], "deleted": action["items"], "skipped": []}
    assert [item["id"] for item in ProjectStore().list(include_archived=True)] == [active["id"]]
    assert pending.confirm_pending_action(action["action_id"], **OWNER)[0] == "not_found"


def test_pending_expiry_ambiguity_cancellation_and_conflicts(monkeypatch):
    monkeypatch.setattr(pending, "time", SimpleNamespace(time=lambda: 100.0))
    project = _project("改过的课题", archived=True)
    expired = _request(project, ttl_s=1)
    monkeypatch.setattr(pending.time, "time", lambda: 102.0)
    assert pending.confirm_pending_action(expired["action_id"], **OWNER)[0] == "not_found"
    assert pending.list_pending_actions(**OWNER) == []
    vanished = _project("已移除的课题", archived=True)
    to_delete = _project("未变更的课题", archived=True)
    first = _request(project)
    second = _request(project, vanished, to_delete)
    status, body, _ = pending.confirm_pending_action(**OWNER)
    assert status == "invalid" and first["action_id"] in body and second["action_id"] in body
    assert pending.cancel_pending_action(**OWNER)[0] == "invalid"
    assert pending.cancel_pending_action(first["action_id"], **OWNER)[0] == "ok"
    assert pending.confirm_pending_action(first["action_id"], **OWNER)[0] == "not_found"
    store = ProjectStore()
    store.update(project["id"], {"revision": project["revision"], "status": "active"})
    store.delete(vanished["id"])
    status, _, result = pending.confirm_pending_action(second["action_id"], **OWNER)
    assert status == "ok"
    assert [item["id"] for item in result["deleted"]] == [to_delete["id"]]
    assert [item["id"] for item in result["skipped"]] == [project["id"], vanished["id"]]
    assert store.get(project["id"])["status"] == "active"


def test_write_tools_project_lifecycle_and_memory(monkeypatch):
    for context in ({}, {"allow_write": 1}, {"allow_write": True, "scoped_paper": "paper"}):
        registry = build_default_research_tools(context)
        assert {PROJECT_TOOL, MEMORY_TOOL}.isdisjoint(spec["name"] for spec in registry.dynamic_tool_specs())
        assert registry.execute(PROJECT_TOOL, {"action": "create"})[0] is False

    from app.backend import personal_memory

    monkeypatch.setattr(personal_memory, "MAX_FACTS", 1)
    registry = build_default_research_tools({
        "allow_write": True, "allow_coding_delegate": False,
        "im_channel": OWNER["channel"], "im_sender_id": OWNER["sender_id"], "im_chat_id": OWNER["chat_id"],
    })
    names = {spec["name"] for spec in registry.dynamic_tool_specs()}
    assert {PROJECT_TOOL, MEMORY_TOOL} <= names
    assert "delegate_coding_agent" not in names

    def execute(tool, **arguments):
        ok, output, _ = registry.execute(tool, arguments)
        assert ok, output
        return json.loads(output)

    project = execute(PROJECT_TOOL, action="create", title="测试课题", objective="测试目标")
    pid = project["id"]
    edited = execute(PROJECT_TOOL, action="update", project_id=pid, title="修改后的题目", stage="experiment")
    assert edited["title"] == "修改后的题目" and edited["stage"] == "experiment"
    assert execute(PROJECT_TOOL, action="archive", project_id=pid)["status"] == "archived"
    assert execute(PROJECT_TOOL, action="unarchive", project_id=pid)["status"] == "active"
    assert registry.execute(PROJECT_TOOL, {"action": "request_delete_archived", "project_id": pid})[0] is False
    execute(PROJECT_TOOL, action="archive", project_id=pid)
    receipt = execute(PROJECT_TOOL, action="request_delete_archived", project_ids=[pid])
    assert receipt["status"] == "pending_confirmation"
    assert receipt["titles"] == [edited["title"]] and receipt["action_id"] in receipt["message"]
    assert ProjectStore().get(pid)["status"] == "archived"
    assert pending.list_pending_actions(**OWNER)[0]["action_id"] == receipt["action_id"]

    assert execute(MEMORY_TOOL, action="save", key="研究方向", value="语言模型")["value"] == "语言模型"
    assert not registry.execute(MEMORY_TOOL, {"action": "save", "key": "k", "value": "x" * 801})[0]
    assert not registry.execute(MEMORY_TOOL, {"action": "save", "key": "额外", "value": "研究"})[0]
    execute(MEMORY_TOOL, action="save", key="研究方向", value="语言模型推理")
    assert execute(MEMORY_TOOL, action="list")["items"][0]["value"] == "语言模型推理"
    assert execute(MEMORY_TOOL, action="delete", key="研究方向")["deleted"] == "研究方向"
    assert execute(MEMORY_TOOL, action="list")["items"] == []


def test_feishu_commands_and_natural_questions():
    questions = []

    def runner(question, **kwargs):
        questions.append(question)
        return {"status": "ok", "reply": "科研对话已收到"}

    gateway = im_bot_gateway.IMBotGateway(chat_runner=runner)
    gateway.update_config({"feishu": {"enabled": True, "allowed_senders": [OWNER["sender_id"]]}})

    def send(text, event_id=None):
        payload = {
            "header": {"event_type": "im.message.receive_v1", "event_id": event_id},
            "event": {"sender": {"sender_id": {"open_id": OWNER["sender_id"]}},
                      "message": {"chat_id": OWNER["chat_id"], "message_type": "text",
                                  "content": json.dumps({"text": text})}},
        }
        reply = gateway.handle_polled_update("feishu", payload)
        assert reply["card"]["schema"] == "2.0" and "header" not in reply["card"]
        return reply

    project = _project("待清理课题", archived=True)
    _project("活跃课题")
    listing = send("/projects 归档")["text"]
    assert all(term in listing for term in ("待清理课题", "活跃课题", "literature", "清理归档"))
    for command in ("/projects clean-archived", "/confirm", "/cancel"):
        preview = gateway.dispatch_command(OWNER["sender_id"], command, channel="feishu", simulate=True)
        assert "离线模拟" in preview["text"]
    assert not pending.list_pending_actions(**OWNER)
    request = send("清理归档", "clean-event")["text"]
    assert send("清理归档", "clean-event")["text"] == request
    assert len(pending.list_pending_actions(**OWNER)) == 1
    action_id = pending.list_pending_actions(**OWNER)[0]["action_id"]
    assert action_id in request and "待清理课题" in request
    assert ProjectStore().get(project["id"])
    for question in ("确认 这篇论文结论对吗", "项目 现在有几个"):
        assert "科研对话已收到" in send(question)["text"]
    assert questions == ["确认 这篇论文结论对吗", "项目 现在有几个"]
    confirmed = send("确认", "confirmation-event")
    assert "已永久删除 1 个" in confirmed["text"] and "待清理课题" in confirmed["text"]
    with pytest.raises(KeyError):
        ProjectStore().get(project["id"])
    another = _project("另一归档课题", archived=True)
    next_action = _request(another)
    assert "待清理课题" in send("确认", "confirmation-event")["text"]
    assert ProjectStore().get(another["id"])
    assert "已取消" in send(f"/cancel {next_action['action_id']}")["text"]


def test_im_turn_propagates_write_permission_and_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "_store", session.SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(chat, "resolve_web_search", lambda flag: False)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *args, **kwargs: ([], {"state": "ok"}))
    observed = {}

    def stream(messages, **kwargs):
        observed.update(kwargs["tool_context"])
        yield {"text": "收到。"}

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    result = run_im_research_turn("请记录我的研究方向", **OWNER)
    assert result["status"] == "ok"
    assert observed["allow_write"] is True and observed["allow_coding_delegate"] is False
    assert {key: observed[f"im_{key}"] for key in OWNER} == OWNER
