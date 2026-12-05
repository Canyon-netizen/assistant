"""真实本地记录→报告→归档闭环；数值判据不依赖 demo builder。"""
import asyncio
import json
import sqlite3
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_reports as reports, session, tasks
from workflows import history

BASE = "/api/proactive"
NOW = datetime.fromisoformat("2026-10-09T12:00:00+08:00").timestamp()


@pytest.fixture(autouse=True)
def local_timezone(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    time.tzset()
    # 本组聚合判据模拟已在九月启用运行账本的安装，不让历史起点盖住其他来源判据。
    monkeypatch.setattr(history, "time", SimpleNamespace(time=lambda: NOW - 40 * 86400))
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(session, "_store", session.SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(session, "_now", lambda: "2026-10-09T11:00:00+08:00")
    monkeypatch.setattr(tasks, "time", SimpleNamespace(time=lambda: NOW - 3600))
    monkeypatch.setattr(reports, "time", SimpleNamespace(time=lambda: NOW))
    app = FastAPI()
    session.register_session_routes(app)
    from app.backend.proactive_api import register_proactive_routes
    register_proactive_routes(app)
    with TestClient(app) as client:
        yield client


def saved_session(root, sid, messages, title="精读 Transformer"):
    folder = root / "sessions"
    folder.mkdir(exist_ok=True)
    (folder / f"{sid}.json").write_text(json.dumps({"id": sid, "title": title,
        "messages": [{"role": role, "content": "报告不复制这段全文", "ts": stamp} for role, stamp in messages]}), encoding="utf-8")


def test_real_session_task_api_generate_restart_and_download(client, tmp_path):
    sid = client.post("/api/chat/sessions", json={"title": "复现消融实验"}).json()["session"]["id"]
    assert client.post(f"/api/chat/sessions/{sid}/messages", json={"role": "user", "content": "报告不复制消息全文"}).status_code == 200
    client.post(f"/api/chat/sessions/{sid}/messages", json={"role": "assistant", "content": "对照方案"})
    tid = client.post(BASE + "/task-reminders", json={"title": "验证实验", "due_at": NOW}).json()["task"]["id"]
    assert client.post(f"{BASE}/task-reminders/{tid}/ack").status_code == 200
    assert client.get(BASE + "/daily-report").json()["metrics"]["tasks_completed"] == 0
    client.patch(f"{BASE}/task-reminders/{tid}", json={"status": "completed"})
    report = client.post(BASE + "/daily-report/generate").json()
    assert report["status"] == "ok"
    assert report["metrics"] == {"conversations": 1, "user_messages": 1, "assistant_messages": 1, "tasks_created": 1, "tasks_completed": 1,
        "workflow_runs": 0, "workflow_ok": 0, "workflow_partial": 0, "workflow_failed": 0, "workflow_interrupted": 0}
    assert report["total_items"] == 3
    assert reports.ReportStore(tmp_path).get(report["id"]) == report
    assert client.get(BASE + "/reports?kind=daily").json()["reports"][0]["id"] == report["id"]
    download = client.get(f"{BASE}/reports/{report['id']}/download")
    assert download.status_code == 200
    assert "验证实验" in download.text and "复现消融实验" in download.text
    assert "报告不复制消息全文" not in download.text
    assert download.headers["content-disposition"].endswith('daily-2026-10-09.md"')


def test_refresh_and_repeated_completion_do_not_invent_activity(client):
    tid = client.post(BASE + "/task-reminders", json={"title": "真实任务", "due_at": NOW + 1}).json()["task"]["id"]
    for _ in range(2):
        client.patch(f"{BASE}/task-reminders/{tid}", json={"status": "completed"})
    first = client.post(BASE + "/daily-report/generate").json()
    second = client.post(BASE + "/daily-report/generate").json()
    assert first["events"] == second["events"]
    assert second["total_items"] == 2 and second["metrics"]["tasks_completed"] == 1
    assert "daily_report" not in second["by_type"]


def test_reopened_and_deleted_task_keep_completion_evidence(client):
    tid = client.post(BASE + "/task-reminders", json={"title": "先完成再重开", "due_at": NOW + 1}).json()["task"]["id"]
    for status in ("completed", "pending", "completed"):
        client.patch(f"{BASE}/task-reminders/{tid}", json={"status": status})
    client.delete(f"{BASE}/task-reminders/{tid}")
    report = client.get(BASE + "/daily-report").json()
    assert report["metrics"]["tasks_completed"] == 1  # 不同任务数，非完成操作数
    assert report["by_type"]["task_completed"] == 2
    assert report["by_type"]["task_reopened"] == 1
    assert report["by_type"]["task_deleted"] == 1


def test_task_event_failure_rolls_back_task_mutation(tmp_path, monkeypatch):
    # 本用例不使用 client 夹具；固定事件时间，避免真实日期越过查询窗口后恒红。
    monkeypatch.setattr(tasks, "time", SimpleNamespace(time=lambda: NOW))
    store = tasks.TaskStore(tmp_path / "tasks.db")
    task = store.create({"title": "事务测试", "due_at": NOW})
    def fail(*args):
        raise sqlite3.OperationalError("history disk full")
    monkeypatch.setattr(store, "_event", fail)
    with pytest.raises(sqlite3.OperationalError):
        store.update(task["id"], {"status": "completed"})
    assert store.list(include_completed=True)[0]["task_status"] == "pending"
    with pytest.raises(sqlite3.OperationalError):
        store.create({"title": "不应写入", "due_at": NOW})
    with pytest.raises(sqlite3.OperationalError):
        store.delete(task["id"])
    assert len(store.list()) == 1
    assert len(store.activity(0, NOW + 86400)[0]) == 1


def test_local_midnight_and_explicit_offsets(tmp_path):
    saved_session(tmp_path, "s", [("user", "2026-10-08T15:59:59Z"),
        ("assistant", "2026-10-08T16:00:00Z"), ("user", "2026-10-09T00:00:00+08:00"),
        ("user", "2026-10-10T00:00:00+08:00")])
    report = reports.ReportStore(tmp_path).generate("daily", "2026-10-09", now=NOW + 86400)
    assert report["metrics"]["user_messages"] == 1
    assert report["metrics"]["assistant_messages"] == 1
    assert report["finalized"]


def test_old_naive_message_times_use_device_local_time(tmp_path):
    saved_session(tmp_path, "old", [("user", "2026-10-09T00:01:00")])
    report = reports.ReportStore(tmp_path).generate(now=NOW)
    assert report["metrics"]["user_messages"] == 1


def test_weekly_real_previous_week_and_no_comparison_for_unfinished_week(tmp_path):
    saved_session(tmp_path, "s", [("user", "2026-09-22T10:00:00+08:00"),
        ("user", "2026-09-28T10:00:00+08:00"), ("user", "2026-10-04T23:59:59+08:00"),
        ("assistant", "2026-10-05T00:00:00+08:00")])
    store = reports.ReportStore(tmp_path)
    report = store.generate("weekly", "2026-10-04", now=NOW)
    assert report["week_start"] == "2026-09-28" and report["period_end"] == "2026-10-04"
    assert report["metrics"]["user_messages"] == 2
    assert report["metrics"]["assistant_messages"] == 0
    assert report["comparison"]["period_start"] == "2026-09-21"
    assert report["comparison"]["delta"]["user_messages"] == 1
    current = store.generate("weekly", now=NOW)
    assert current["comparison"]["status"] == "unavailable"
    assert "尚未结束" in current["comparison"]["reason"]


def test_old_tasks_are_not_guessed_from_updated_at(tmp_path):
    # 模拟 C-074-2 升级前存在的表，无 task_events 与历史起点。
    with sqlite3.connect(tmp_path / "tasks.db") as conn:
        conn.execute("CREATE TABLE research_tasks (id TEXT, title TEXT, status TEXT, updated_at REAL)")
        conn.execute("INSERT INTO research_tasks VALUES ('legacy','旧任务','completed',?)", (NOW - 100,))
    report = reports.ReportStore(tmp_path).generate(now=NOW)
    assert report["status"] == "partial"
    assert report["metrics"]["tasks_completed"] == 0
    assert report["sources"]["tasks"]["state"] == "partial"
    assert "旧任务" in " ".join(report["warnings"])
    week = reports.ReportStore(tmp_path).generate("weekly", "2026-09-28", now=NOW)
    assert week["comparison"]["delta"] is None


@pytest.mark.parametrize("bad", ["{invalid", '{"messages":null}', '{"messages":[{"role":"user","ts":"oops"}]}'])
def test_corrupt_sources_only_show_known_records_not_true_zero(client, tmp_path, bad):
    saved_session(tmp_path, "valid", [("user", "2026-10-09T10:00:00+08:00")])
    (tmp_path / "sessions" / "bad.json").write_text(bad)
    report = client.get(BASE + "/daily-report").json()
    assert report["status"] == "partial"
    assert report["metrics"]["user_messages"] == 1
    assert report["sources"]["sessions"]["state"] == "partial"
    assert "bad" in " ".join(report["warnings"])


def test_failed_task_source_stays_unknown_and_does_not_block_sessions(client, tmp_path):
    saved_session(tmp_path, "s", [("user", "2026-10-09T10:00:00+08:00")])
    (tmp_path / "tasks.db").write_bytes(b"bad sqlite")
    report = client.get(BASE + "/daily-report").json()
    assert report["status"] == "partial" and report["metrics"]["user_messages"] == 1
    assert report["sources"]["tasks"]["state"] == "unavailable"
    assert report["metrics"]["tasks_completed"] is None
    assert "完成任务 未知" in report["summary"]
    assert "任务历史读取失败" in " ".join(report["warnings"])
    assert "DatabaseError" not in " ".join(report["warnings"])


def test_empty_real_records_have_zero_without_demo(client):
    report = client.get(BASE + "/daily-report").json()
    assert report["status"] == "ok" and report["total_items"] == 0
    assert report["events"] == [] and all(v == 0 for v in report["metrics"].values())
    assert "DPR" not in json.dumps(report)


def test_whole_session_source_unavailable_has_unknown_message_counts(client, tmp_path):
    (tmp_path / "sessions").rmdir()
    (tmp_path / "sessions").write_text("not a directory")
    report = client.get(BASE + "/daily-report").json()
    assert report["status"] == "partial"
    assert report["sources"]["sessions"]["state"] == "unavailable"
    assert report["metrics"]["user_messages"] is None
    assert "消息 未知" in report["summary"]


@pytest.mark.parametrize("value", ["20261009", "bad", "2026-02-30", "2026-10-10", "1900-01-01"])
def test_bad_dates_are_rejected(client, value):
    assert client.get(BASE + "/daily-report", params={"date": value}).status_code == 422


def test_failed_archive_write_never_reports_generation_success(client, tmp_path):
    (tmp_path / "research_reports.db").mkdir()
    result = client.post(BASE + "/daily-report/generate")
    assert result.status_code == 503 and "报告存储不可用" in result.json()["detail"]


def test_completed_archive_survives_source_deletion(client, tmp_path):
    saved_session(tmp_path, "s", [("user", "2026-10-08T10:00:00+08:00")])
    first = client.get(BASE + "/daily-report?date=2026-10-08").json()
    (tmp_path / "sessions" / "s.json").unlink()
    second = client.get(BASE + "/daily-report?date=2026-10-08").json()
    assert first == second and second["metrics"]["user_messages"] == 1
    # 用户主动重算历史，才重新读取现有来源。
    third = client.post(BASE + "/daily-report/generate?date=2026-10-08").json()
    assert third["metrics"]["user_messages"] == 0


def test_catchup_restart_idempotence_and_next_day(tmp_path):
    first = reports.ReportStore(tmp_path).catch_up(now=NOW)
    assert [r["id"] for r in first] == ["daily:2026-10-08", "weekly:2026-09-28"]
    assert reports.ReportStore(tmp_path).catch_up(now=NOW + 60) == []
    assert [r["id"] for r in reports.ReportStore(tmp_path).catch_up(now=NOW + 86400)] == ["daily:2026-10-09"]


def test_catchup_retries_source_read_failure_and_premature_snapshot(tmp_path):
    store = reports.ReportStore(tmp_path)
    (tmp_path / "tasks.db").write_bytes(b"broken")
    assert all(r["status"] == "partial" for r in store.catch_up(now=NOW))
    (tmp_path / "tasks.db").unlink()
    assert all(r["status"] == "ok" for r in store.catch_up(now=NOW + 60))
    store.generate("daily", "2026-10-09", now=NOW)
    result = store.catch_up(now=NOW + 86400)
    assert result[0]["id"] == "daily:2026-10-09" and result[0]["finalized"]


def test_scheduler_runs_real_store_and_stops_when_cancelled(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "1")
    original_sleep = asyncio.sleep
    entered = asyncio.Event()
    async def pause(seconds):
        assert seconds == 60
        entered.set()
        await original_sleep(3600)
    monkeypatch.setattr(reports.asyncio, "sleep", pause)
    async def run():
        task = asyncio.create_task(reports.run_report_scheduler())
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert len(reports.ReportStore(tmp_path).history("daily")) == 1
    assert len(reports.ReportStore(tmp_path).history("weekly")) == 1


def test_scheduler_disabled_makes_no_store(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    asyncio.run(reports.run_report_scheduler())
    assert not (tmp_path / "research_reports.db").exists()


def test_scheduler_shutdown_waits_for_inflight_archive_transaction(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "1")
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def blocked_store(self):
        entered.set()
        assert release.wait(5)
        finished.set()
    monkeypatch.setattr(reports.ReportStore, "catch_up", blocked_store)
    async def run():
        task = asyncio.create_task(reports.run_report_scheduler())
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        try:
            await asyncio.sleep(0.01)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
    asyncio.run(run())


def test_history_validation_and_missing_download(client):
    assert client.get(BASE + "/reports?kind=oops").status_code == 422
    assert client.get(BASE + "/reports/no-such-report/download").status_code == 404


@pytest.mark.parametrize("payload", ["broken json", "{}"])
def test_corrupt_archive_is_storage_failure_not_bad_user_request(client, tmp_path, payload):
    report = client.get(BASE + "/daily-report").json()
    with sqlite3.connect(tmp_path / "research_reports.db") as conn:
        conn.execute("UPDATE research_reports SET payload=?", (payload,))
    for url in (BASE + "/reports", f"{BASE}/reports/{report['id']}/download"):
        result = client.get(url)
        assert result.status_code == 503
        assert "归档内容损坏" in result.json()["detail"]


def test_workflow_terminal_states_count_once_and_pending_is_excluded(client, tmp_path, monkeypatch):
    from workflows.engine import WorkflowRun
    store = history.RunHistory(tmp_path)
    records = [store.start("跨日科研运行", run_id="state-" + state) for state in ("ok", "partial", "failed", "interrupted")]
    store.start("仍在执行", run_id="still-running").begin()
    monkeypatch.setattr(history, "time", SimpleNamespace(time=lambda: NOW - 60))
    for record, state in zip(records, ("ok", "partial", "failed", "interrupted")):
        record.update(WorkflowRun("跨日科研运行", {}, status=state))
        record.update(WorkflowRun("跨日科研运行", {}, status=state))  # 重复最终发布不重复统计。
    report = client.post(BASE + "/daily-report/generate").json()
    assert report["metrics"]["workflow_runs"] == 4
    assert [report["metrics"]["workflow_" + state] for state in ("ok", "partial", "failed", "interrupted")] == [1, 1, 1, 1]
    assert {e["ref"] for e in report["events"]} == {r.id for r in records}
    assert all(e["ts"] == NOW - 60 for e in report["events"])
    assert "still-running" not in str(report)
    assert client.get(BASE + "/weekly-report").json()["metrics"]["workflow_runs"] == 4


def test_real_engine_artifact_is_referenced_by_daily_report(client, tmp_path, monkeypatch):
    from workflows.engine import run_workflow
    path = tmp_path / "local.yaml"
    path.write_text("name: 本地精读\nsteps:\n  - id: draft\n    prompt: '精读'\n", encoding="utf-8")
    history.RunHistory(tmp_path).list()  # 九月启用账本，终态在今天。
    monkeypatch.setattr(history, "time", SimpleNamespace(time=lambda: NOW - 120))
    llm = SimpleNamespace(chat=lambda **kwargs: "测试产物中未直接复制到日报的正文")
    run = run_workflow(str(path), llm=llm)
    assert run.status == "ok"
    report = client.get(BASE + "/daily-report").json()
    event = next(e for e in report["events"] if e["type"] == "workflow_ok")
    assert event["ref"] == run.run_id and event["title"] == "本地精读"
    assert "测试产物中未直接复制到日报的正文" not in str(report)
    assert history.RunHistory(tmp_path).get(event["ref"])["steps"][0]["output_path"] == run.steps[0].output_path


def test_unavailable_workflow_history_is_unknown_not_zero(client, monkeypatch):
    def broken(*args):
        raise sqlite3.OperationalError("账本不可读")
    monkeypatch.setattr(history.RunHistory, "activity", broken)
    report = client.get(BASE + "/daily-report").json()
    assert report["sources"]["workflows"]["state"] == "unavailable"
    assert report["metrics"]["workflow_runs"] is None and report["metrics"]["workflow_ok"] is None
    assert "工作流历史读取失败" in str(report["warnings"])
    assert "账本不可读" not in str(report["warnings"])
    assert "科研运行 未知 次" in report["summary"]


def test_first_day_history_has_coverage_gap_and_legacy_is_not_activity(client, tmp_path, monkeypatch):
    monkeypatch.setattr(history, "time", SimpleNamespace(time=lambda: NOW))
    folder = tmp_path / "workflow_runs" / "early"
    folder.mkdir(parents=True)
    (folder / "result.md").write_text("文件无法自证执行完成", encoding="utf-8")
    report = client.get(BASE + "/daily-report").json()
    assert report["sources"]["workflows"]["state"] == "partial"
    assert report["metrics"]["workflow_runs"] == 0
    assert "早期产物不推断为成功运行" in str(report["warnings"])
