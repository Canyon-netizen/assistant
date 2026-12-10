"""C-074-2：真实任务 API 与持久化提醒闭环，不连接网络、不写用户真库。"""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import tasks

NOW = 1800000000.0
BASE = "/api/proactive/task-reminders"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(tasks, "time", SimpleNamespace(time=lambda: NOW))
    app = FastAPI()
    tasks.register_task_routes(app)
    with TestClient(app) as client:
        yield client


def create(client, **overrides):
    response = client.post(BASE, json={"title": "精读论文", "due_at": NOW + 3600,
                                      "remind_before_minutes": 60, **overrides})
    assert response.status_code == 201, response.text
    return response.json()["task"]


def test_empty_store_has_no_demo_tasks(client):
    assert client.get(BASE).json()["tasks"] == []
    assert client.get(BASE + "/due").json()["tasks"] == []


def test_task_conversations_allow_explicit_history_and_new_independent_sessions(client, tmp_path, monkeypatch):
    from app.backend import session

    store = session.SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(session, "_store", store)
    task = create(client, title="核对实验")
    other = create(client, title="另一任务")
    url = f"{BASE}/{task['id']}/conversations"
    legacy = store.create(title="之前的讨论")
    assert store.append_message(legacy["id"], "user", "先核对哪组实验？")
    assert client.get(url).json()["sessions"] == []

    link = f"{url}/{legacy['id']}"
    assert client.put(link).status_code == 200
    assert client.put(link).status_code == 200
    payload = {"request_id": "a" * 32}
    response = client.post(url, json=payload)
    assert response.status_code == 200
    new = response.json()["session"]
    assert new["research_task_ids"] == [task["id"]]
    assert "research_project" not in new
    assert client.post(url, json=payload).json()["session"]["id"] == new["id"]
    assert client.post(f"{BASE}/{other['id']}/conversations", json=payload).status_code == 409
    assert sorted(row["id"] for row in client.get(url).json()["sessions"]) == sorted([new["id"], legacy["id"]])
    assert client.get(url + "?limit=1").json()["next_offset"] == 1

    assert client.delete(link).status_code == 200
    assert [row["id"] for row in client.get(url).json()["sessions"]] == [new["id"]]
    assert store.load(legacy["id"])["messages"][0]["content"] == "先核对哪组实验？"


def test_full_user_task_lifecycle_survives_recreated_app(client, tmp_path):
    task = create(client, title="  复现注意力实验  ")
    tid = task["id"]
    assert task["title"] == "复现注意力实验"
    assert (tmp_path / "tasks.db").is_file()
    # 新 App/新 Store，不沿用进程中的任务列表。
    new_app = FastAPI()
    tasks.register_task_routes(new_app)
    with TestClient(new_app) as reopened:
        restored = reopened.get(BASE).json()["tasks"]
        assert [t["id"] for t in restored] == [tid]
        assert restored[0]["title"] == "复现注意力实验"
        ack = reopened.post(f"{BASE}/{tid}/ack", json={"stage": "upcoming", "revision": 1})
        assert ack.json()["acknowledged"] is True
        assert reopened.get(BASE + "/due").json()["tasks"] == []
        # 确认提醒只是提醒记账，任务仍然存在且未完成。
        current = reopened.get(BASE).json()["tasks"][0]
        assert current["task_status"] == "pending"
        assert current["reminded"] is True
        complete = reopened.patch(f"{BASE}/{tid}", json={"status": "completed"})
        assert complete.json()["task"]["status"] == "completed"
        assert reopened.get(BASE).json()["tasks"] == []
        assert len(reopened.get(BASE + "?include_completed=true").json()["tasks"]) == 1
        reopened.patch(f"{BASE}/{tid}", json={"status": "pending"})
        assert reopened.get(BASE + "/due").json()["tasks"][0]["id"] == tid
        renamed = reopened.patch(f"{BASE}/{tid}", json={"title": "复现完成后写报告"})
        assert renamed.json()["task"]["title"] == "复现完成后写报告"
        assert reopened.delete(f"{BASE}/{tid}").json()["deleted"] is True
        assert reopened.get(BASE + "?include_completed=true").json()["tasks"] == []


def test_upcoming_ack_does_not_swallow_deadline_notification(client, monkeypatch):
    task = create(client)
    tid = task["id"]
    client.post(f"{BASE}/{tid}/ack", json={"stage": "upcoming"})
    monkeypatch.setattr(tasks, "time", SimpleNamespace(time=lambda: NOW + 3600))
    due = client.get(BASE + "/due").json()["tasks"]
    assert len(due) == 1
    assert due[0]["notification_stage"] == "overdue"
    assert due[0]["reminded"] is False
    assert client.post(f"{BASE}/{tid}/ack", json={"stage": "overdue"}).status_code == 200
    assert client.get(BASE + "/due").json()["tasks"] == []
    # 确认状态也要跨 Store 恢复。
    assert tasks.TaskStore().list(now=NOW + 3601)[0]["reminded"] is True


def test_closed_app_catches_up_on_overdue_tasks(client):
    task = create(client, due_at=NOW - 86400)
    due = tasks.TaskStore().due(now=NOW)
    assert [t["id"] for t in due] == [task["id"]]
    assert due[0]["status"] == "overdue"


def test_done_tasks_never_remind(client):
    task = create(client, due_at=NOW - 1, status="completed")
    assert client.get(BASE + "/due").json()["tasks"] == []
    assert client.post(f"{BASE}/{task['id']}/ack").status_code == 409


def test_task_updates_require_the_local_origin(client):
    task = create(client)
    url = f"{BASE}/{task['id']}"
    body = {"status": "completed"}
    assert client.patch(url, json=body, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.get(url).json()["task"]["status"] == "pending"
    assert client.patch(url, json=body, headers={"Origin": "http://testserver"}).status_code == 200
    assert client.get(url).json()["task"]["status"] == "completed"


def test_deadline_change_resets_notifications_and_rejects_old_ack(client):
    task = create(client)
    tid = task["id"]
    client.post(f"{BASE}/{tid}/ack")
    updated = client.patch(f"{BASE}/{tid}", json={"due_at": NOW + 60}).json()["task"]
    assert updated["revision"] == 2
    assert updated["reminded"] is False
    repeated = client.patch(f"{BASE}/{tid}", json={"due_at": NOW + 60}).json()["task"]
    assert repeated["revision"] == updated["revision"]
    old = client.post(f"{BASE}/{tid}/ack", json={"stage": "upcoming", "due_at": task["due_at"]})
    assert old.status_code == 409
    assert len(client.get(BASE + "/due").json()["tasks"]) == 1


def test_old_ack_cannot_ack_reopened_task_even_at_same_deadline(client):
    task = create(client)
    tid = task["id"]
    client.patch(f"{BASE}/{tid}", json={"status": "completed"})
    client.patch(f"{BASE}/{tid}", json={"status": "pending"})
    stale = client.post(f"{BASE}/{tid}/ack", json={"stage": "upcoming", "revision": task["revision"]})
    assert stale.status_code == 409
    assert len(client.get(BASE + "/due").json()["tasks"]) == 1


def test_future_tasks_do_not_remind_early_or_get_acknowledged(client):
    task = create(client, due_at=NOW + 7200)
    assert client.get(BASE + "/due").json()["tasks"] == []
    assert client.post(f"{BASE}/{task['id']}/ack").status_code == 409


def test_only_at_deadline_when_lead_is_zero(client):
    task = create(client, due_at=NOW + 1, remind_before_minutes=0)
    store = tasks.TaskStore()
    assert store.due(now=NOW) == []
    assert store.due(now=NOW + 1)[0]["id"] == task["id"]


def test_deadline_offsets_represent_same_instant(client):
    one = create(client, due_at="2027-01-15T08:00:00+08:00")
    two = create(client, due_at="2027-01-15T00:00:00Z")
    assert one["due_at"] == two["due_at"]


def test_changing_lead_time_can_make_task_due_now(client):
    task = create(client, due_at=NOW + 7200, remind_before_minutes=30)
    assert client.get(BASE + "/due").json()["tasks"] == []
    client.patch(f"{BASE}/{task['id']}", json={"remind_before_minutes": 1440})
    assert client.get(BASE + "/due").json()["tasks"][0]["id"] == task["id"]


def test_no_seven_task_truncation_and_sorted_by_deadline(client):
    created = [create(client, title=f"任务 {i}", due_at=NOW + i * 3600)
               for i in reversed(range(1, 11))]
    result = client.get(BASE).json()["tasks"]
    assert len(result) == 10
    assert [t["id"] for t in result] == [t["id"] for t in reversed(created)]


@pytest.mark.parametrize("bad", [
    {"title": ""}, {"title": "   "}, {"title": 123}, {"title": "长" * 301},
    {"due_at": "2026-10-09T09:00:00"}, {"due_at": "garbage"}, {"due_at": None},
    {"due_at": True}, {"due_at": -1}, {"due_at": 4102444800},
    {"remind_before_minutes": -1}, {"remind_before_minutes": 30.5},
    {"remind_before_minutes": True}, {"status": "overdue"}, {"unknown": "ignored?"},
])
def test_invalid_input_does_not_create_task(client, bad):
    response = client.post(BASE, json={"title": "任务", "due_at": NOW + 3600, **bad})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]
    assert client.get(BASE).json()["tasks"] == []


@pytest.mark.parametrize("value", [float("inf"), float("nan"), 10 ** 1000])
def test_nonfinite_or_huge_deadline_rejected(value):
    with pytest.raises(ValueError):
        tasks._deadline(value)


def test_missing_tasks_are_not_reported_as_acknowledged(client):
    assert client.patch(BASE + "/missing", json={"status": "completed"}).status_code == 404
    assert client.post(BASE + "/missing/ack").status_code == 404
    assert client.delete(BASE + "/missing").status_code == 404


def test_storage_failure_is_unavailable_not_empty(client, tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(blocker))
    for url in (BASE, BASE + "/due"):
        response = client.get(url)
        assert response.status_code == 503
        assert "任务存储不可用" in response.json()["detail"]
        assert "tasks" not in response.json()
    response = client.post(BASE, json={"title": "任务", "due_at": NOW + 1})
    assert response.status_code == 503


def test_data_root_is_resolved_per_request(client, tmp_path, monkeypatch):
    create(client)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "other_user"))
    assert client.get(BASE).json()["tasks"] == []
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    assert len(client.get(BASE).json()["tasks"]) == 1


def test_c8_registration_keeps_tasks_working_when_aggregation_unavailable(client, monkeypatch):
    import builtins
    from app.backend import proactive_api as c8
    original_import = builtins.__import__
    def unavailable(name, *args, **kwargs):
        if name == "agents" or name.startswith("agents."):
            raise ImportError("C8 聚合模块不可用")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", unavailable)
    app = FastAPI()
    c8.register_proactive_routes(app)
    with TestClient(app) as application:
        task = create(application)
        assert application.get(BASE).json()["tasks"][0]["id"] == task["id"]
