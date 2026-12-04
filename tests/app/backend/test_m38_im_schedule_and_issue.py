"""定时简报、问题反馈和 IM 推送的离线接入验证。"""
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, im_bot_gateway as bot, session
from core import github_issues, scheduled_tasks as tasks
from core.research_harness import build_default_research_tools


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(tasks, "_run_action", lambda *a: ("ok", "离线简报"))
    monkeypatch.setattr(tasks, "im_push_readiness", lambda: dict(ready=False, detail="尚未配置飞书", channels=[]))
    monkeypatch.setattr(github_issues, "_token", lambda *a: None)
    monkeypatch.setattr(github_issues.shutil, "which", lambda *a: None)
    previous = tasks.get_im_push_handler()
    yield
    tasks.set_im_push_handler(previous)


def invoke(registry, name, **fields):
    ok, output, _ = registry.execute(name, fields)
    assert ok, output
    return json.loads(output)


def test_permissions_and_lifecycle(monkeypatch):
    names = {"manage_scheduled_tasks", "report_github_issue"}
    for context in ({}, {"allow_write": 1}, {"allow_write": True, "scoped_paper": "paper"}):
        assert not names.intersection(t["name"] for t in build_default_research_tools(context).dynamic_tool_specs())
    registry = build_default_research_tools({"allow_write": True, "source_channel": "desktop"})
    assert names.issubset(t["name"] for t in registry.dynamic_tool_specs())
    job = invoke(registry, "manage_scheduled_tasks", action="create", action_params={"push_im": True, "max_tasks": 3})["job"]
    assert job["time_of_day"] == "09:00"
    assert invoke(registry, "manage_scheduled_tasks", action="list")["jobs"][0]["id"] == job["id"]
    assert not invoke(registry, "manage_scheduled_tasks", action="update", job_id=job["id"][:10], enabled=False)["job"]["enabled"]
    assert invoke(registry, "manage_scheduled_tasks", action="run_now", job_id=job["id"])["run"]["summary"] == "离线简报"
    invoke(registry, "manage_scheduled_tasks", action="delete", job_id=job["id"])
    assert not tasks.list_state()["jobs"]
    captured = {}
    def submit(**kw):
        captured.update(kw)
        return dict(status="created", mode="token", repo="test/repo", title=kw["title"], issue_url="https://example.com/1", issue_number=1, fallback_url="", detail="已创建")
    monkeypatch.setattr(github_issues, "submit_github_issue", submit)
    assert invoke(registry, "report_github_issue", title="错误反馈", description="离线问题描述")["issue_number"] == 1
    assert captured["source"] == "desktop"


def test_schedule_commands():
    assert "暂无" in bot._schedule_command("")[1]
    assert bot._schedule_command("daily 09:00", simulate=True)[0] == "ok"
    assert not tasks.list_state()["jobs"]
    assert bot._schedule_command("daily 25:00")[0] == "invalid"
    assert bot._schedule_command("每日 09:00 测试简报")[0] == "ok"
    job = tasks.list_state()["jobs"][0]
    short = job["id"][:10]
    assert short in bot._schedule_command("list")[1]
    for verb, enabled in (("pause", False), ("resume", True)):
        assert bot._schedule_command(f"{verb} {short}")[0] == "ok"
        assert tasks.list_state()["jobs"][0]["enabled"] is enabled
    assert "离线简报" in bot._schedule_command(f"run {short}")[1]
    bot._schedule_command(f"delete {short}", simulate=True)
    assert tasks.list_state()["jobs"]
    bot._schedule_command(f"delete {short}")
    assert not tasks.list_state()["jobs"]
    for alias in ("定时", "定时任务"):
        assert bot._command_parts(alias)[0] == "/schedule"


@pytest.mark.parametrize("text", ["bug 标题 | 问题描述内容", "FEATURE 标题｜问题描述内容", "单段问题描述自动生成标题"])
def test_issue_commands(text):
    assert bot._issue_command(text, channel="feishu", simulate=True)[0] == "ok"
    assert not github_issues.list_issue_history()
    status, body = bot._issue_command(text, channel="feishu")
    assert status == "ok" and "草稿" in body
    record = github_issues.list_issue_history()[0]
    assert record["source"] == "feishu"
    assert ("问题描述内容" if "标题" in text and "|" in text or "｜" in text else text) in record["body"]
    assert record["title"] in bot._issue_command("list", channel="feishu")[1]
    for alias in ("反馈", "提issue", "提Issue", "报错"):
        assert bot._command_parts(alias)[0] == "/issue"
    assert bot._issue_command("", channel="feishu")[0] == "invalid"


def test_push_long_briefing(monkeypatch):
    gateway = bot.IMBotGateway()
    manager = bot.IMConnectorManager(gateway)
    monkeypatch.setattr(gateway, "_read_config", lambda: {"feishu": dict(enabled=True, push_gpu_alerts=True, brand="feishu", app_id="x", app_secret="x")})
    monkeypatch.setattr(manager, "_push_recipients", lambda *a: (["oc_test"], ""))
    received = []
    async def token(*a, **kw):
        return "offline"
    async def send(*a, **kw):
        received.append((a, kw))
        return {}
    monkeypatch.setattr(manager, "_feishu_token", token)
    monkeypatch.setattr(manager, "_feishu_send", send)
    body = "简报正文" * 400
    manager.push_alert("简报", body, channels=["feishu"], research_markdown=True, max_chars=3400)
    assert body in json.dumps(received, ensure_ascii=False)


def test_lifespan_hook(monkeypatch):
    monkeypatch.setattr(bot.IMConnectorManager, "auto_start_enabled", lambda self: None)
    monkeypatch.setattr(bot.IMConnectorManager, "shutdown", lambda self: None)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    assert tasks.get_im_push_handler() == app.state.im_bot_push_alert
    tasks.set_im_push_handler(None)
    with TestClient(app):
        assert tasks.get_im_push_handler() == app.state.im_bot_push_alert
    assert tasks.get_im_push_handler() is None
    with TestClient(app):
        tasks.set_im_push_handler(print)
    assert tasks.get_im_push_handler() is print


def test_desktop_tool_context(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "_store", session.SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(chat, "resolve_web_search", lambda flag: False)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *a, **kw: ([], {"state": "ok"}))
    observed = {}
    def stream(messages, **kwargs):
        observed.update(kwargs["tool_context"])
        yield {"text": "收到"}
    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    sid = session._store.create()["id"]
    async def run():
        return [part async for part in chat.stream_chat_response(sid, "创建每天的简报", web_search=False)]
    asyncio.run(run())
    assert observed["allow_write"] is True
    assert observed["source_channel"] == "desktop"


def test_invalid_parameters_and_ambiguous_prefix():
    registry = build_default_research_tools({"allow_write": True})
    for fields in (
        dict(action="create", action_params={"unknown": True}),
        dict(action="create", action_kind="broadcast_reminder"),
        dict(action="update"),
        dict(action="delete", job_id="missing"),
        dict(action="create", surprise=True),
    ):
        assert not registry.execute("manage_scheduled_tasks", fields)[0]
    for name in ("简报一", "简报二"):
        tasks.create_job(name=name, schedule_kind="daily", action_kind="daily_work_briefing")
    ok, output, _ = registry.execute("manage_scheduled_tasks", dict(action="delete", job_id="sj_"))
    assert not ok and "匹配到多个任务" in output
    assert len(tasks.list_state()["jobs"]) == 2
