"""自定义定时任务的时间语义、动作执行与本机 API。"""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import blog_api, proactive_scheduler, research_reports
from app.backend.scheduled_tasks_api import register_scheduled_tasks_routes
from core import quota_command_center as center
from core import scheduled_tasks as schedules

BASE = "/api/scheduled-tasks"


def local(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).astimezone()


def create(root, **fields):
    request = dict(name="科研任务", schedule_kind="interval", interval_minutes=15,
                   action_kind="generate_report")
    return schedules.create_job(root, **(request | fields))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    app = FastAPI()
    register_scheduled_tasks_routes(app)
    with TestClient(app) as browser:
        yield browser


@pytest.mark.parametrize(("validator", "invalid"), [
    (schedules.validate_time_of_day, ["8:3", "24:00", "07:60", "08:30:00", 830]),
    (schedules.validate_weekdays, [[], [True], [-1], [7], [1.0], (1,)]),
    (schedules.validate_interval_minutes, [True, 14, 10081, 15.0]),
    (schedules.validate_window_hours, ["24-0", "19:30-23:59", None]),
])
def test_invalid_schedule_fields(validator, invalid):
    for value in invalid:
        with pytest.raises(ValueError):
            validator(value)


def test_schedule_normalization():
    assert schedules.validate_time_of_day("8:30") == "08:30"
    assert schedules.validate_time_of_day("00:00") == "00:00"
    assert schedules.validate_time_of_day("23:59") == "23:59"
    assert schedules.validate_weekdays([6, 1, 0, 1]) == [0, 1, 6]
    assert schedules.validate_interval_minutes(10080) == 10080
    assert schedules.validate_window_hours(" 00-09 ") == "0-9"


@pytest.mark.parametrize(("action", "params"), [
    ("nightly_paper_ingest", {"max_new_papers": True}),
    ("nightly_paper_ingest", {"force": 1}),
    ("sync_knowledge_and_audit", {"top": 501}),
    ("generate_report", {"report_kind": "monthly"}),
    ("generate_report", {"extra": 1}),
    ("generate_report", []),
    ("enqueue_quota_task", {"task_title": " "}),
    ("enqueue_quota_task", {"task_title": "任务", "budget_tokens": False}),
    ("enqueue_quota_task", {"task_title": "任务", "assigned_pool": "unknown"}),
    ("scan_blogs", {"min_interval_hours": float("nan")}),
    ("scan_blogs", {"min_interval_hours": True}),
    ("broadcast_reminder", {"message": " "}),
    ("broadcast_reminder", {"message": "x" * 1001}),
])
def test_invalid_action_params(action, params):
    with pytest.raises(ValueError):
        schedules.validate_action_params(action, params)


def test_daily_and_weekly_anchor(tmp_path, monkeypatch):
    # 12 月 4 日为周五，两个任务都建在当天目标时间之后。
    monkeypatch.setattr(schedules, "_now", lambda: local(4, 22))
    daily = create(tmp_path, schedule_kind="daily", time_of_day="8:30")
    weekly = create(tmp_path, schedule_kind="weekly", time_of_day="21:00", weekdays=[4])
    assert daily["schedule_anchor_at"] == daily["created_at"]
    assert schedules.compute_next_run(daily) == local(5, 8, 30)
    assert not schedules.is_job_due(daily, now=local(4, 23))
    assert schedules.is_job_due(daily, now=local(5, 8, 30))
    daily["last_run_at"] = local(5, 8, 35).isoformat()
    assert schedules.compute_next_run(daily, now=local(8, 9)) == local(6, 8, 30)
    assert schedules.is_job_due(daily, now=local(8, 9))
    assert schedules.compute_next_run(weekly) == local(11, 21)
    assert schedules.is_job_due(weekly, now=local(12, 9))
    assert weekly["schedule_summary"] == "每周五 21:00"


def test_interval_uses_latest_anchor(tmp_path, monkeypatch):
    monkeypatch.setattr(schedules, "_now", lambda: local(4, 12))
    job = create(tmp_path)
    assert schedules.compute_next_run(job) == local(4, 12, 15)
    assert not schedules.is_job_due(job, now=local(4, 12, 14))
    job["last_run_at"] = local(4, 12, 30).isoformat()
    assert schedules.compute_next_run(job) == local(4, 12, 45)
    job["schedule_anchor_at"] = local(4, 13).isoformat()
    assert schedules.compute_next_run(job) == local(4, 13, 15)
    assert not schedules.is_job_due(dict(job, enabled=False), now=local(4, 14))


def test_minimax_window_runs_once_per_window(tmp_path, monkeypatch):
    job = create(tmp_path, schedule_kind="minimax_window", window_hours="19-3",
                 action_kind="enqueue_quota_task", action_params={"task_title": "窗口任务"})
    assert schedules.compute_next_run(job) is None
    live = dict(window_id=1, window_started_at=local(4, 2).isoformat())
    assert not schedules.is_job_due(job, minimax_live=dict(live, window_id=True))
    assert not schedules.is_job_due(job, minimax_live=dict(live, window_started_at=None))
    assert not schedules.is_job_due(job, minimax_live=dict(live, window_started_at=local(4, 4).isoformat()))
    probe = Mock(return_value=live)
    monkeypatch.setattr(center, "probe_minimax_live", probe)
    assert schedules.is_job_due(job)
    assert len(schedules.run_due_jobs(tmp_path)) == 1
    probe.assert_called_with(data_dir=tmp_path)
    assert schedules.run_due_jobs(tmp_path, minimax_live=live) == []
    assert len(schedules.run_due_jobs(tmp_path, minimax_live=dict(live, window_id=2))) == 1
    job = schedules.list_state(tmp_path)["jobs"][0]
    assert (job["last_window_id"], job["run_count"]) == (2, 2)


def test_missing_state_has_no_side_effect(tmp_path):
    missing = tmp_path / "absent"
    assert schedules.run_due_jobs(missing) == []
    assert not missing.exists()


def test_api_crud(client, monkeypatch):
    early = local(4, 12)
    monkeypatch.setattr(schedules, "_now", lambda: early)
    blank = client.get(BASE)
    assert blank.status_code == 200
    assert blank.headers["cache-control"] == "no-store"
    assert blank.json()["jobs"] == []
    actions = blank.json()["action_catalog"]
    catalog = {action["id"]: action for action in actions}
    assert len(actions) == len(catalog)
    assert set(catalog) == {
        "nightly_paper_ingest", "sync_knowledge_and_audit", "generate_report", "enqueue_quota_task",
        "scan_blogs", "broadcast_reminder", "daily_work_briefing", "harvest_provider_quota", "project_task_reminders",
    }
    assert catalog["project_task_reminders"]["default_params"] == {"max_reminders": 20}
    reminder = client.post(BASE, json=dict(name="课题提醒", schedule_kind="daily", time_of_day="09:00",
                                          action_kind="project_task_reminders"))
    assert reminder.status_code == 200
    assert reminder.json()["job"]["action_params"] == {"max_reminders": 20}
    for preset in blank.json()["presets"]:
        fields = {key: val for key, val in preset.items() if key not in {"id", "label"}}
        assert client.post(BASE, json=fields).status_code == 200
    response = client.post(BASE, json=dict(name="定时任务", schedule_kind="daily", time_of_day="8:30",
                                          action_kind="generate_report"))
    assert response.status_code == 200
    job = response.json()["job"]
    assert job["time_of_day"] == "08:30"
    assert job["action_label"] == "生成科研日报 / 周报"
    url = f"{BASE}/{job['id']}"
    later = local(5, 12)
    monkeypatch.setattr(schedules, "_now", lambda: later)
    disabled = client.patch(url, json={"enabled": False}).json()["job"]
    assert disabled["next_run_at"] is None
    assert disabled["schedule_anchor_at"] == job["created_at"]
    enabled = client.patch(url, json={"enabled": True}).json()["job"]
    assert enabled["schedule_anchor_at"] == later.isoformat()
    assert datetime.fromisoformat(enabled["next_run_at"]) == local(6, 8, 30)
    monkeypatch.setattr(schedules, "_now", lambda: local(6, 12))
    edited = client.patch(url, json={"time_of_day": "7:00"}).json()["job"]
    assert datetime.fromisoformat(edited["next_run_at"]) == local(7, 7)
    assert client.delete(url).json()["deleted_id"] == job["id"]
    assert not any(item["id"] == job["id"] for item in client.get(BASE).json()["jobs"])
    assert client.delete(url).status_code == 404
    assert client.patch(url, json={"enabled": True}).status_code == 404
    assert client.post(url + "/run").status_code == 404


def test_api_validation_and_origin(client):
    valid = dict(name="定时任务", schedule_kind="daily", action_kind="generate_report")
    for bad in ({"time_of_day": "25:00"}, {"schedule_kind": "weekly"}, {"enabled": 1},
                {"action_params": {"report_kind": "monthly"}}, {"notes": None}, {"unknown": 1}):
        assert client.post(BASE, json=valid | bad).status_code == 422
    job_id = client.post(BASE, json=valid).json()["job"]["id"]
    assert client.patch(f"{BASE}/{job_id}", json={"interval_minutes": True}).status_code == 422
    assert client.get(BASE, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(BASE + "/tick", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_api_storage_error(client, monkeypatch):
    from sqlite3 import OperationalError

    for exc in (OSError("private path"), OperationalError("private database")):
        monkeypatch.setattr(schedules, "list_state", Mock(side_effect=exc))
        response = client.get(BASE)
        assert response.status_code == 503
        assert "private" not in response.text


def test_api_manual_run_and_tick(client, monkeypatch):
    early = local(4, 12)
    monkeypatch.setattr(schedules, "_now", lambda: early)
    report = Mock()
    monkeypatch.setattr(research_reports, "ReportStore", Mock(return_value=report))
    job = client.post(BASE, json=dict(name="日报", schedule_kind="interval", interval_minutes=15,
                                     action_kind="generate_report")).json()["job"]
    manual = client.post(f"{BASE}/{job['id']}/run").json()
    assert (manual["run"]["status"], manual["run"]["trigger"]) == ("ok", "manual")
    assert manual["job"]["run_count"] == 1
    assert client.post(BASE + "/tick").json()["executed"] == []
    monkeypatch.setattr(schedules, "_now", lambda: early + timedelta(minutes=15))
    runs = client.post(BASE + "/tick").json()["executed"]
    assert len(runs) == 1 and runs[0]["trigger"] == "scheduled"
    assert client.get(BASE).json()["runs"] == [runs[0], manual["run"]]
    assert report.generate.call_count == 2


def test_enqueue_and_duplicate_skip(tmp_path):
    job = create(tmp_path, action_kind="enqueue_quota_task",
                 action_params={"task_title": "整理结果", "project_id": "p1", "budget_tokens": 100})
    assert schedules.execute_job(job["id"], tmp_path)[1]["status"] == "ok"
    updated, run = schedules.execute_job(job["id"], tmp_path)
    assert (run["status"], run["summary"]) == ("skipped", "已有同名未完成任务，跳过重复入队")
    assert updated["run_count"] == 2
    state = json.loads((tmp_path / "quota_command_center.json").read_text())
    assert len(state["tasks"]) == 1
    task = state["tasks"][0]
    assert (task["title"], task["project_id"], task["budget_tokens"], task["source"]) == (
        "整理结果", "p1", 100, "manual",
    )


@pytest.mark.parametrize(("result", "status"), [
    ({"status": "unavailable"}, "unavailable"),
    ({"status": "ok", "already_running": True}, "skipped"),
    ({"status": "ok"}, "ok"),
])
def test_nightly_ingest(tmp_path, monkeypatch, result, status):
    trigger = Mock(return_value=result)
    monkeypatch.setattr(center, "trigger_nightly_ingest", trigger)
    job = create(tmp_path, action_kind="nightly_paper_ingest",
                 action_params={"max_new_papers": 12, "force": False})
    assert schedules.execute_job(job["id"], tmp_path)[1]["status"] == status
    trigger.assert_called_once_with(data_dir=tmp_path, max_new_papers=12, force=False)


def test_sync_knowledge_and_audit(tmp_path, monkeypatch):
    quota_dir = tmp_path / "quota"
    quota_dir.mkdir()
    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(quota_dir))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "other"))
    job = create(tmp_path, action_kind="sync_knowledge_and_audit", action_params={"top": 3})
    _, run = schedules.execute_job(job["id"], tmp_path)
    assert run["status"] == "ok"
    assert (tmp_path / "quota_knowledge.db").is_file()
    report = json.loads((tmp_path / "ACTIONABLE_CODE_AUDIT_REPORT.json").read_text())
    assert report["work_dir"] == str(quota_dir)
    assert not (tmp_path / "other").exists()


def test_report_and_scan(tmp_path, monkeypatch):
    report = Mock()
    store = Mock(return_value=report)
    scan = Mock(return_value={"status": "ok"})
    monkeypatch.setattr(research_reports, "ReportStore", store)
    monkeypatch.setattr(blog_api, "scan_blogs_if_stale", scan)
    job = create(tmp_path, action_params={"report_kind": "weekly"})
    assert schedules.execute_job(job["id"], tmp_path)[1]["status"] == "ok"
    store.assert_called_once_with(root=tmp_path)
    report.generate.assert_called_once_with("weekly")
    job = create(tmp_path, action_kind="scan_blogs", action_params={"min_interval_hours": 1.5})
    assert schedules.execute_job(job["id"], tmp_path)[1]["status"] == "ok"
    scan.assert_called_once_with(min_interval_hours=1.5)


def test_reminder_does_not_wait_for_bridge(tmp_path, monkeypatch):
    called, release = Event(), Event()
    messages = []

    async def broadcast(message):
        messages.append(message)
        called.set()
        release.wait(5)

    monkeypatch.setattr(proactive_scheduler, "_get_bridge_hub", lambda: SimpleNamespace(broadcast=broadcast))
    job = create(tmp_path, action_kind="broadcast_reminder", action_params={"message": "检查数据"})
    try:
        _, run = schedules.execute_job(job["id"], tmp_path)
        assert (run["status"], run["summary"]) == ("ok", "提醒已触发：检查数据")
        assert called.wait(5)
        assert messages[0].metadata["title"] == job["name"]
        assert messages[0].content == "检查数据"
    finally:
        release.set()


def test_error_isolation_and_history(tmp_path, monkeypatch):
    start = local(4, 12)
    monkeypatch.setattr(schedules, "_now", lambda: start)
    monkeypatch.setattr(research_reports, "ReportStore", Mock(side_effect=RuntimeError("secret")))
    report = create(tmp_path)
    queued = create(tmp_path, action_kind="enqueue_quota_task", action_params={"task_title": "继续执行"})
    runs = schedules.run_due_jobs(tmp_path, now=start + timedelta(minutes=15))
    assert [run["status"] for run in runs] == ["error", "ok"]
    assert "secret" not in runs[0]["summary"]
    assert runs[1]["job_id"] == queued["id"]
    for minute in range(16, 117):
        schedules.execute_job(report["id"], tmp_path, now=start + timedelta(minutes=minute))
    state = json.loads((tmp_path / "scheduled_tasks.json").read_text())
    assert len(state["runs"]) == 100
    assert datetime.fromisoformat(state["runs"][0]["started_at"]) == start + timedelta(minutes=116)
    assert datetime.fromisoformat(state["runs"][-1]["started_at"]) == start + timedelta(minutes=17)
    assert schedules.list_state(tmp_path)["runs"] == state["runs"][:50]


def test_in_flight_execution_and_edit(tmp_path, monkeypatch):
    started, release = Event(), Event()

    def generate(_kind):
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(research_reports, "ReportStore", lambda **_: SimpleNamespace(generate=generate))
    job = create(tmp_path)
    job_id = job["id"]
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(schedules.execute_job, job_id, tmp_path)
        try:
            assert started.wait(5)
            view, duplicate = schedules.execute_job(job_id, tmp_path)
            assert (view["run_count"], duplicate["status"]) == (0, "skipped")
            schedules.update_job(tmp_path, job_id, enabled=False, name="已暂停")
        finally:
            release.set()
        view, run = pending.result(timeout=5)
    assert view["name"] == "已暂停"
    assert view["enabled"] is False
    assert (view["run_count"], run["status"]) == (1, "ok")


def test_c8_scheduler_hook(monkeypatch):
    due = Mock(return_value=[])
    monkeypatch.setattr(schedules, "run_due_jobs", due)
    monkeypatch.delenv("CUSTOM_SCHEDULES_ENABLED", raising=False)
    asyncio.run(proactive_scheduler._maybe_run_scheduled_tasks())
    due.assert_called_once_with()
    monkeypatch.setenv("CUSTOM_SCHEDULES_ENABLED", "0")
    asyncio.run(proactive_scheduler._maybe_run_scheduled_tasks())
    due.assert_called_once_with()


@pytest.mark.parametrize('params', [
    {'channels': ['slack']}, {'channels': 'feishu'}, {'channels': [1]},
    {'channels': ['feishu'] * 5}, {'max_tasks': 0}, {'max_tasks': 6},
    {'max_tasks': True}, {'push_im': 1}, {'focus_prompt': None}, {'focus_prompt': 'x' * 501},
])
def test_briefing_invalid_params(params):
    with pytest.raises(ValueError):
        schedules.validate_action_params('daily_work_briefing', params)


def test_briefing_channel_normalization():
    params = schedules.validate_action_params('daily_work_briefing',
        {'channels': ['telegram', 'feishu', 'telegram']})
    assert params['channels'] == ['telegram', 'feishu']


@pytest.mark.parametrize('fail_model', [False, True])
def test_daily_briefing_real_local_context(tmp_path, monkeypatch, fail_model):
    from app.backend import chat
    from app.backend.research_projects import ProjectStore
    from app.backend.tasks import TaskStore

    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path / 'unrelated'))
    ProjectStore(tmp_path / 'research_projects.db').create(
        dict(request_id='a' * 32, title='真实课题', objective='验证实验结果', stage='idea'))
    TaskStore(tmp_path / 'tasks.db').create(dict(title='真实待办', due_at=local(3, 12).timestamp()))
    sessions = tmp_path / 'sessions'
    sessions.mkdir()
    (sessions / 'recent.json').write_text(json.dumps(dict(title='实验讨论', messages=[
        dict(role='user', content='已完成基线实验'), dict(role='assistant', content='下一步核对结果')])))
    (tmp_path / 'daily_papers.json').write_text(json.dumps(dict(papers=[
        dict(title='真实论文', depth='deep', analysis=dict(why='与课题相关'))])))
    (tmp_path / 'personal_memory.json').write_text(json.dumps(dict(facts={'方向': '模型推理'})))
    captured = []

    def reply(messages, **kwargs):
        captured.append((messages, kwargs))
        if fail_model:
            raise RuntimeError('private backend error')
        yield {'text': '# 今日简报\n'}
        yield {'text': '推进真实待办'}

    pushed = []
    def push(title, body, **kwargs):
        pushed.append((title, body, kwargs))
        return dict(sent=1)

    monkeypatch.setattr(chat, 'iter_reply_deltas', reply)
    monkeypatch.setattr(schedules, '_IM_PUSH_HANDLER', push)
    schedules.set_im_push_handler(push)
    job = create(tmp_path, action_kind='daily_work_briefing', action_params={'focus_prompt': '关注实验'})
    _, run = schedules.execute_job(job['id'], tmp_path)
    assert run['status'] == 'ok' and '推送至 IM（1 处）' in run['summary']
    prompt = captured[0][0][0]['content']
    for text in ('真实课题', '真实待办', '已完成基线实验', '真实论文', '模型推理', '关注实验'):
        assert text in prompt
    assert captured[0][1]['enable_tools'] is False
    assert captured[0][1]['thinking'] == 'fast'
    files = list((tmp_path / 'briefings').glob('*.md'))
    assert len(files) == 1
    content = files[0].read_text()
    assert content == pushed[0][1]
    assert pushed[0][2]['research_markdown'] is True
    assert pushed[0][2]['max_chars'] == 3400
    assert pushed[0][2]['channels'] is None
    if fail_model:
        assert '本地结构化汇总' in content and '真实待办' in content
        assert 'private backend error' not in content
    else:
        assert content == '# 今日简报\n推进真实待办'
    assert not (tmp_path / 'unrelated').exists()


def test_briefing_timeout_and_empty_model(monkeypatch):
    from app.backend import chat
    started, release = Event(), Event()
    controls = []
    def reply(*args, **kwargs):
        controls.append(kwargs['stream_control'])
        started.set()
        release.wait(5)
        yield {'text': '过迟的输出'}
    monkeypatch.setattr(chat, 'iter_reply_deltas', reply)
    try:
        text, mode, reason = schedules._generate_briefing_with_llm({}, max_tasks=3, focus_prompt='',
                                                                today_str='2026-12-04', timeout_s=.05)
        assert started.is_set() and controls[0].stopped.is_set()
        assert mode == 'fallback' and '过迟' not in text and reason
    finally:
        release.set()
    monkeypatch.setattr(chat, 'iter_reply_deltas', lambda *a, **k: iter([]))
    assert schedules._generate_briefing_with_llm({}, max_tasks=1, focus_prompt='', today_str='today')[1] == 'fallback'


def test_im_fallback_and_simple_handler(monkeypatch):
    from app.backend import im_bot_gateway as gateway
    pushed = Mock(return_value={'sent': 1})
    manager = SimpleNamespace(push_alert=pushed, ready_push_channels=lambda **_: ['feishu'])
    monkeypatch.setattr(gateway, 'IMConnectorManager', lambda _: manager)
    monkeypatch.setattr(schedules, '_IM_PUSH_HANDLER', None)
    assert schedules.im_push_readiness()['channels'] == ['feishu']
    assert schedules._push_to_im('标题', '正文', channels=[])['sent'] == 1
    assert pushed.call_args.kwargs['channels'] is None
    schedules.set_im_push_handler(lambda title, body: {'sent': 2})
    assert schedules._push_to_im('标题', '正文')['sent'] == 2
    schedules.set_im_push_handler(Mock(side_effect=RuntimeError('secret')))
    assert schedules._push_to_im('标题', '正文')['detail'] == 'IM 推送失败'


def test_briefing_delivery_failure_and_archive_only(tmp_path, monkeypatch):
    monkeypatch.setattr(schedules, '_generate_briefing_with_llm', lambda *a, **k: ('简报', 'llm'))
    push = Mock(return_value=dict(sent=0, detail='未配置接收人'))
    monkeypatch.setattr(schedules, '_push_to_im', push)
    job = create(tmp_path, action_kind='daily_work_briefing')
    _, run = schedules.execute_job(job['id'], tmp_path)
    assert run['status'] == 'ok' and 'IM 未送达：未配置接收人' in run['summary']
    schedules.update_job(tmp_path, job['id'], action_params={'push_im': False})
    _, run = schedules.execute_job(job['id'], tmp_path)
    assert '归档' in run['summary']
    assert push.call_count == 1
    assert len(list((tmp_path / 'briefings').glob('*.md'))) == 2


def test_reminder_im_is_independent_of_bridge(tmp_path, monkeypatch):
    release, pushed = Event(), Event()
    async def notify(*args):
        release.wait(5)
    def push(title, body):
        pushed.set()
        return {'sent': 1}
    monkeypatch.setattr(schedules, '_notify_reminder', notify)
    monkeypatch.setattr(schedules, '_IM_PUSH_HANDLER', push)
    try:
        assert schedules._broadcast_reminder('提醒', '检查结果')[0] == 'ok'
        assert pushed.wait(2)
    finally:
        release.set()


def test_isolated_data_dir_does_not_reuse_global_im_connector(tmp_path, monkeypatch):
    from app.backend import im_bot_gateway as gateway

    global_dir = tmp_path / 'global'
    isolated_dir = tmp_path / 'isolated'
    global_dir.mkdir()
    isolated_dir.mkdir()
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(global_dir))
    global_gw = gateway.IMBotGateway()
    global_mgr = gateway.IMConnectorManager(global_gw)
    read_global = Mock(side_effect=AssertionError('不应读取全局 IM 配置'))
    monkeypatch.setattr(global_gw, '_read_config', read_global)
    monkeypatch.setattr(schedules, '_IM_PUSH_HANDLER', global_mgr.push_alert)

    result = schedules._push_to_im('标题', '隔离内容', data_dir=isolated_dir)
    assert result['sent'] == 0 and '尚未配置' in result['detail']
    read_global.assert_not_called()
