"""M15.4 守护状态、配置、只读探查与主动推送的离线回归。"""
from __future__ import annotations

import asyncio
import gc
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from queue import Queue
from threading import Event, enumerate as threads
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import gpu_cluster_api as cluster, im_bot_gateway as im
from core.gpu_antiban import summarize_cluster_overview
from core.gpu_watchdog import GpuIdleWatchdogTracker, WATCHDOG_DEFAULTS, format_gpu_status_report, normalize_watchdog_config

GPU = "/api/gpu-cluster"
IM = "/api/im-bot"
UUID = "GPU-00f90021-a8da-2428-6658-000000000001"
FREE_UUID = "GPU-00f90021-a8da-2428-6658-000000000002"
SECRET = "integration-private-app-secret"
BOT_TOKEN = "123:integration-private-bot-token"
TENANT_TOKEN = "integration-private-tenant-token"


def idle_node(*, alias="zju-57", pids=(123,), other=(), own=True, unknown=False, gpu_uuid=UUID,
              utilization=0, used=8192):
    card = {
        "uuid": gpu_uuid, "index": 0, "name": "NVIDIA RTX 6000D", "memory_used_mib": used,
        "memory_total_mib": 85651, "utilization_gpu": utilization, "temperature_gpu": 45,
    }
    free = {**card, "uuid": FREE_UUID, "index": 1, "memory_used_mib": 0}
    return {
        "node_alias": alias, "status": "ok", "gpus": [card, free], "free_gpus": [free],
        "apps": [
            {"pid": pid, "gpu_uuid": gpu_uuid, "process_name": "/private/work/\x1b[31mpython\x1b[0m", "is_own": own}
            for pid in pids
        ] + [{"pid": pid, "gpu_uuid": gpu_uuid, "process_name": "other-user-task", "is_own": False}
             for pid in other],
        "own_pids": list(pids) if own else [], "own_gpu_uuids": [gpu_uuid] if own else [],
        "own_fast_gpu_uuids": [gpu_uuid] if own else [],
        "owner_complete": not unknown, "unknown_owner_pids": list(pids) if unknown else [],
        "zero_util_alerts": [] if utilization != 0 or used != 8192 else [
            {"gpu_uuid": gpu_uuid, "pids": [*pids, *other], "involves_own": own, "owner_unknown": unknown},
        ],
        "host_metrics": {"memory": {"used_percent": 43.2}, "cpu": {"load_1m": 1.25, "cores": 64},
                         "disks": [{"mount": "/data", "used_percent": 100}, {"mount": "/", "used_percent": 89}]},
    }


def snapshot(*nodes):
    return {"status": "ok", "nodes": list(nodes), "summary": summarize_cluster_overview(list(nodes))}


def test_watchdog_normalization_is_fail_closed_for_enable_and_bounds_are_copied():
    assert normalize_watchdog_config(None) == WATCHDOG_DEFAULTS
    config = normalize_watchdog_config({
        "enabled": "true", "notify_recovery": 0, "include_unknown_owner": True, "interval_seconds": 5,
        "consecutive_checks": 30, "cooldown_seconds": 60, "aliases": ["Zju-57", "zju-57", "-bad", False, "lab"],
    })
    assert config == {
        "enabled": False, "notify_recovery": True, "include_unknown_owner": True, "interval_seconds": 30,
        "consecutive_checks": 10, "cooldown_seconds": 60, "aliases": ["Zju-57", "lab"],
    }
    normalize_watchdog_config(None)["aliases"].append("another-node")
    assert WATCHDOG_DEFAULTS["aliases"] == []


def test_tracker_handles_transient_hits_failures_cooldown_and_recovery():
    tracker = GpuIdleWatchdogTracker()
    idle = idle_node(other=(321,))
    recovered = idle_node(other=(321,), utilization=40)
    unreachable = {"node_alias": "zju-57", "status": "failed"}
    assert tracker.evaluate_snapshot(snapshot(idle, {**idle, "node_alias": "alternate"}), now=60) == []
    assert tracker.evaluate_snapshot(snapshot(recovered), now=120) == []
    assert tracker.snapshot_state()["tracked_idle_count"] == 0
    assert tracker.evaluate_snapshot(snapshot(idle), now=180) == []
    assert tracker.evaluate_snapshot(snapshot(unreachable), now=240) == []
    assert tracker.snapshot_state()["tracked_items"][0]["streak"] == 1

    alerts = tracker.evaluate_snapshot(snapshot(idle_node(other=(321,), gpu_uuid=UUID.lower())), now=300)
    assert len(alerts) == 1
    alert = alerts[0]
    assert (alert["kind"], alert["severity"], alert["gpu_uuid"]) == ("alert", "critical", UUID.casefold())
    assert (alert["duration_seconds"], alert["consecutive_hits"], alert["pids"]) == (120, 2, [123])
    for value in ("zju-57", "GPU #0", "RTX 6000D", "8192 MiB", "0%", "45°C", "123 python", "kill <pid>"):
        assert value in alert["body"]
    assert all(value not in alert["body"] for value in ("/private", "\x1b", "321", "other-user-task"))
    assert not tracker.snapshot_state()["active_alert_uuids"]
    tracker.record_delivery(alert, delivered=True, now=300)
    status = tracker.snapshot_state()
    status["tracked_items"][0]["notified"] = False
    assert tracker.snapshot_state()["active_alert_uuids"] == [UUID.casefold()]

    assert tracker.evaluate_snapshot(snapshot(idle), now=1199) == []
    repeat, = tracker.evaluate_snapshot(snapshot(idle), now=1200)
    assert repeat["kind"] == "alert" and repeat["event_id"] != alert["event_id"]
    tracker.record_delivery(repeat, delivered=True, now=1200)
    assert tracker.evaluate_snapshot(snapshot(unreachable), now=1260) == []
    recovery = tracker.evaluate_snapshot(snapshot(recovered), now=1320)
    assert recovery[0]["kind"] == recovery[0]["severity"] == "recovery"
    assert recovery[0]["title"] == "✅ GPU 空转告警已解除 · zju-57"
    assert tracker.evaluate_snapshot(snapshot(recovered), now=1380) == []


def test_tracker_does_not_combine_disjoint_own_pids_and_expires_old_samples():
    tracker = GpuIdleWatchdogTracker({"notify_recovery": False})
    assert tracker.evaluate_snapshot(snapshot(idle_node(pids=(1, 2))), now=60) == []
    assert tracker.evaluate_snapshot(snapshot(idle_node(pids=(3, 4), other=(2,))), now=120) == []
    assert tracker.snapshot_state()["tracked_items"][0]["first_seen_at"] == 120
    assert tracker.evaluate_snapshot(snapshot(idle_node(pids=(4, 5))), now=180)[0]["pids"] == [4, 5]
    assert tracker.evaluate_snapshot(snapshot(idle_node(pids=(6,))), now=240) == []
    assert tracker.snapshot_state()["active_alert_uuids"] == []
    assert tracker.evaluate_snapshot(snapshot(idle_node(pids=(6,))), now=300)[0]["duration_seconds"] == 60
    assert tracker.evaluate_snapshot(snapshot({"node_alias": "zju-57", "status": "failed"}), now=3901) == []
    assert tracker.snapshot_state()["tracked_idle_count"] == 0
    assert tracker.evaluate_snapshot(snapshot(idle_node()), now=3961) == []
    alert, = tracker.evaluate_snapshot(snapshot(idle_node()), now=4021)
    tracker.record_delivery(alert, delivered=True, now=4021)
    assert tracker.evaluate_snapshot(snapshot(idle_node(utilization=40)), now=4081) == []
    assert tracker.snapshot_state()["tracked_idle_count"] == 0


def test_unknown_owner_requires_opt_in_and_never_suggests_killing_unknown_pids():
    unknown = idle_node(own=False, unknown=True)
    other = idle_node(own=False)
    strict = GpuIdleWatchdogTracker({"consecutive_checks": 1})
    opted_in = GpuIdleWatchdogTracker({"consecutive_checks": 1, "include_unknown_owner": True})
    assert strict.evaluate_snapshot(snapshot(other, unknown), now=1) == []
    assert opted_in.evaluate_snapshot(snapshot(other), now=1) == []
    alert, = opted_in.evaluate_snapshot(snapshot(unknown), now=2)
    assert alert["pids"] == []
    assert "先确认进程归属" in alert["body"]
    assert "kill" not in alert["body"]


def test_gpu_report_preserves_mobile_summary_and_single_node_metrics():
    idle = idle_node()
    overview = snapshot(idle, {"status": "failed", "node_alias": "timeout"})
    report = format_gpu_status_report(overview)
    assert "已探查 1/2 台 · 空闲卡 1/2 · 我占快卡 1/" in report
    assert "zju-57 #0 · 利用率 0%" in report and "空转风险" in report
    assert "zju-57 1 张（RTX 6000D）" in report and "zju-57 /data 100%" in report
    assert " / 89%" not in report
    report = format_gpu_status_report(overview, requested_alias="ZJU-57")
    assert "内存 43.2% · CPU 负载 1.25 / 64 核" in report
    assert "磁盘 /data 100% · / 89%" in report
    assert "GPU #0" in report and "GPU #1" in report and "空闲" in report
    assert "未登记" in format_gpu_status_report({"status": "unregistered"}, requested_alias="missing")
    assert "封禁" in format_gpu_status_report({"status": "banned"}, requested_alias="locked")
    assert "暂无可探查" in format_gpu_status_report(snapshot())
    many = snapshot(*(idle_node(alias=f"node-{i:03d}") for i in range(200)))
    report = format_gpu_status_report(many)
    assert len(report) <= 700 and "磁盘高占用\nnode-000 /data 100%" in report
    assert len(format_gpu_status_report(snapshot({**idle, "gpus": idle["gpus"] * 200}), requested_alias="zju-57")) <= 700


@pytest.fixture
def app_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(im, "runtime_footer", lambda: "ResearchAssistant · 测试模型")
    return tmp_path / "data"


def test_feishu_telegram_push_formats_targets_colors_and_audit(app_environment, caplog):
    gateway = im.IMBotGateway()
    gateway.update_config({
        "feishu": {"enabled": True, "app_id": "cli_test", "app_secret": SECRET,
                   "allowed_senders": ["ou_user", "oc_group", "plain_user", "ou_user"]},
        "telegram": {"enabled": True, "bot_token": BOT_TOKEN, "alert_chat_id": "-100200",
                     "allowed_senders": ["42", "abc"], "push_gpu_alerts": False},
    })
    calls = []

    async def http(url, *, payload, headers=None, **_):
        calls.append((url, payload, headers))
        if url.endswith("/tenant_access_token/internal"):
            return {"code": 0, "tenant_access_token": TENANT_TOKEN}
        if "open.feishu.cn" in url:
            return {"code": 0}
        return {"ok": True}

    manager = im.IMConnectorManager(gateway, http_fn=http)
    assert manager.ready_push_channels() == ["feishu"]
    assert set(manager.ready_push_channels(False)) == {"feishu", "telegram"}
    result = manager.push_alert("GPU 空转", "检查 <日志> [内容]", severity="critical", require_gpu_flag=True)
    assert (result["status"], result["sent"], result["failed"]) == ("ok", 3, 0)
    assert calls[0][1] == {"app_id": "cli_test", "app_secret": SECRET}
    assert {url.split("=")[-1]: payload["receive_id"] for url, payload, _ in calls[1:]} == {
        "open_id": "ou_user", "chat_id": "oc_group", "user_id": "plain_user",
    }
    for _, payload, headers in calls[1:]:
        assert headers == {"Authorization": f"Bearer {TENANT_TOKEN}"}
        assert payload["msg_type"] == "interactive"
        card = json.loads(payload["content"])
        assert card["schema"] == "2.0" and "header" not in card
        heading, body, divider, footer = card["body"]["elements"]
        assert heading == {"tag": "markdown", "content": "**🔴 GPU 空转**", "text_size": "heading-4"}
        assert body == {"tag": "markdown", "content": r"检查 &lt;日志&gt; \[内容\]"}
        assert divider["tag"] == "hr"
        assert footer["content"] == "<font color='grey'>测试模型</font>"

    gateway.update_config({"feishu": {"alert_chat_id": "oc_override"}})
    calls.clear()
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(manager.push_alert, "解除", "恢复", severity="recovery").result()
    assert result["sent"] == 2
    assert gateway.events()[0]["direction"] == "push"
    assert all(event["status"] == "ok" for event in gateway.events())
    assert len(gateway.events()) == 3
    feishu = next(payload for _, payload, _ in calls if "receive_id" in payload)
    assert feishu["receive_id"] == "oc_override"
    recovery = json.loads(feishu["content"])
    assert recovery["schema"] == "2.0"
    assert recovery["body"]["elements"][0]["content"] == "**🟢 解除**"
    assert recovery["body"]["elements"][1]["content"] == "恢复"
    telegram = next(payload for _, payload, _ in calls if "chat_id" in payload)
    assert telegram == {"chat_id": "-100200", "text": "解除\n恢复\n\n" + im.runtime_footer()}
    assert all(secret not in str((result, gateway.events(), caplog.text)) for secret in (SECRET, TENANT_TOKEN, BOT_TOKEN))


def test_push_limits_recipients_and_redacts_transport_failures(app_environment, caplog):
    gateway = im.IMBotGateway()
    gateway.update_config({
        "telegram": {"enabled": True, "bot_token": BOT_TOKEN,
                     "allowed_senders": ["invalid", "1", "1", *(str(i) for i in range(2, 35))]},
    })
    attempted = []

    def failing(url, *, payload, **_):
        attempted.append(payload["chat_id"])
        raise RuntimeError(f"failed to reach private URL {url}")

    manager = im.IMConnectorManager(gateway, http_fn=failing)
    result = manager.push_alert("测试", "正文", channels=["feishu", "telegram", "wecom"])
    assert (result["status"], result["sent"], result["failed"]) == ("failed", 0, 22)
    assert attempted == [str(i) for i in range(1, 21)]
    assert "启用飞书" in result["detail"] and "不支持" in result["detail"]
    assert BOT_TOKEN not in str((result, gateway.events(), caplog.text))
    assert "https://" not in str(result)
    assert {(entry["channel"], entry["status"]) for entry in gateway.events()} == {
        ("feishu", "failed"), ("telegram", "failed"),
    }


def test_push_test_endpoint_validates_and_uses_saved_configuration(app_environment, monkeypatch):
    calls = []

    async def http(url, *, payload, **_):
        calls.append((url, payload))
        return {"code": 0, "tenant_access_token": TENANT_TOKEN}

    original = im.IMConnectorManager
    monkeypatch.setattr(im, "IMConnectorManager", lambda gateway: original(gateway, http_fn=http))
    app = FastAPI()
    im.register_im_bot_routes(app)
    with TestClient(app) as client:
        path = IM + "/push-test"
        payload = {"channel": "feishu"}
        response = client.post(path, json=payload)
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["status"] == "failed" and "启用飞书" in response.json()["detail"]
        for invalid in ({"channel": []}, {"channel": "wecom"}, {**payload, "title": None},
                        {**payload, "title": "x" * 121}, {**payload, "body": "x" * 701},
                        {**payload, "body": "  "}, {**payload, "extra": SECRET}):
            response = client.post(path, json=invalid)
            assert response.status_code == 422 and SECRET not in response.text
            assert response.headers["Cache-Control"] == "no-store"
        assert client.post(path, json=payload, headers={"Origin": "https://remote.example"}).status_code == 403
        assert not calls

        assert client.put(IM + "/config", json={"feishu": {"enabled": True}}).status_code == 200
        assert "App ID / App Secret" in client.post(path, json=payload).json()["detail"]
        config = client.put(IM + "/config", json={"feishu": {"app_id": "cli_test", "app_secret": SECRET}})
        assert config.json()["channels"]["feishu"]["push_gpu_alerts"] is True
        assert config.json()["channels"]["feishu"]["alert_chat_id"] == ""
        assert "接收人" in client.post(path, json=payload).json()["detail"]
        assert not calls
        assert client.put(IM + "/config", json={"feishu": {
            "alert_chat_id": "ou_override", "push_gpu_alerts": False,
        }}).status_code == 200
        response = client.post(path, json={**payload, "title": "自定义标题", "body": "给手机的测试正文"})
        result = response.json()
        assert set(result) == {"status", "channel", "sent", "failed", "detail"}
        assert result["status"] == "ok" and result["channel"] == "feishu" and result["sent"] == 1
        assert result["detail"] == "消息平台已接受发送请求。请在接收端确认收件。"
        sent = calls[-1][1]
        assert sent["receive_id"] == "ou_override" and sent["msg_type"] == "interactive"
        card = json.loads(sent["content"])
        assert card["schema"] == "2.0"
        heading, body, *_ = card["body"]["elements"]
        assert heading["content"] == "**自定义标题**"
        assert body["content"] == "给手机的测试正文"
        assert not app.state.im_bot_ready_push_channels()
        assert app.state.im_bot_ready_push_channels(False) == ["feishu"]
        assert "alert_chat_id" not in client.get("/api/im-bots/config").json()["channels"]["feishu"]
        assert "push_gpu_alerts" not in client.get("/api/im-bots/config").json()["channels"]["feishu"]


@pytest.fixture
def gpu_app(app_environment):
    calls, pushes = [], []
    telemetry = {"util": 0}

    def runner(argv, **_):
        alias = argv[8]
        calls.append(alias)
        cards = f"0, {UUID}, NVIDIA RTX 6000D, 85651, 8192, 77459, {telemetry['util']}, 45"
        output = (f"{cards}\n__RA_GPU_COMPUTE_APPS__\n"
                  f"{UUID}, 881, /home/user/private/python, 8192\n"
                  "__RA_GPU_PROC_OWNERS__\n__UID__=1001\n881 1001 owner\n")
        return subprocess.CompletedProcess(argv, 0, output, "")

    def resolve(alias):
        hosts = {"banned": "10.0.0.1", "banned-alt": "10.0.0.1", "zju-57": "10.0.0.2", "another": "10.0.0.3"}
        return hosts[alias], 22

    def push(title, body, **kwargs):
        pushes.append((title, body, kwargs))
        sent = telemetry.get("sent", 1)
        return {"status": "ok" if sent else "failed", "sent": sent, "failed": int(not sent), "detail": SECRET}

    app = FastAPI()
    im.register_im_bot_routes(app)
    cluster.register_gpu_cluster_routes(app, ssh_runner=runner, ssh_target_resolver=resolve)
    # 注入后端钩子，验证两边可以在路由装配完成后互相发现。
    app.state.im_bot_push_alert = push
    app.state.im_bot_ready_push_channels = lambda *, require_gpu_flag: ["feishu"] if require_gpu_flag else []
    return app, calls, pushes, telemetry


def test_watchdog_api_hot_config_dry_run_and_sanitized_receipts(gpu_app, app_environment):
    app, calls, pushes, telemetry = gpu_app
    path = GPU + "/watchdog"
    with TestClient(app) as client:
        config = client.get(path)
        assert config.headers["Cache-Control"] == "no-store"
        assert config.json()["config"] == WATCHDOG_DEFAULTS
        assert not config.json()["runtime"]["running"] and not calls
        assert not (app_environment / "gpu_watchdog_config.json").exists()
        for invalid in ({"enabled": "true"}, {"interval_seconds": 29}, {"interval_seconds": 30.0},
                        {"consecutive_checks": 11}, {"cooldown_seconds": 59}, {"aliases": ["x;y"]},
                        {"aliases": [1]}, {"extra": True}):
            response = client.put(path, json=invalid)
            assert response.status_code == 422
            assert response.headers["Cache-Control"] == "no-store"
        assert client.post(path + "/check-now", json={"dry_run": "true"}).status_code == 422
        assert client.put(path, json={"enabled": True}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert not calls

        nodes = [{"alias": "zju-57"}, {"alias": "banned", "banned": True},
                 {"alias": "banned-alt"}, {"alias": "another"}]
        saved = client.put(GPU + "/nodes", json={"nodes": nodes})
        assert client.get(GPU + "/nodes").json() == saved.json()
        enabled = client.put(path, json={"enabled": True, "aliases": ["ZJU-57", "banned", "banned-alt", "unknown"]})
        assert enabled.json()["runtime"]["running"] and not calls
        assert enabled.json()["runtime"]["im_push_ready_channels"] == ["feishu"]
        assert json.loads((app_environment / "gpu_watchdog_config.json").read_text()) == enabled.json()["config"]
        first = client.post(path + "/check-now").json()
        assert first["summary"]["probed_nodes"] == 1 and first["summary"]["banned_nodes"] == 1
        assert not first["events"] and calls == ["zju-57"]
        dry = client.post(path + "/check-now", json={"dry_run": True}).json()
        assert dry["dry_run"] and dry["events"][0]["kind"] == "alert"
        assert not dry["notifications"] and not pushes and not dry["runtime"]["active_alert_uuids"]
        assert dry["runtime"] == first["runtime"]
        second = client.post(path + "/check-now", json={}).json()
        assert second["runtime"]["active_alert_uuids"] == [UUID.casefold()]
        assert "881 python" in pushes[0][1] and pushes[0][2] == {"severity": "critical", "require_gpu_flag": True}
        receipt, = second["notifications"]
        assert receipt["kind"] == "alert" and receipt["node_alias"] == "zju-57"
        assert receipt["result"] == {"status": "ok", "sent": 1, "failed": 0}
        assert SECRET not in str(second)
        telemetry["util"] = 60
        recovery = client.post(path + "/check-now").json()
        assert recovery["events"][0]["kind"] == "recovery"
        assert recovery["runtime"]["tracked_idle_count"] == 0
        assert [event["kind"] for event in recovery["runtime"]["recent_notifications"]] == ["alert", "recovery"]
        assert calls == ["zju-57"] * 4
        assert not client.put(path, json={"enabled": False}).json()["runtime"]["running"]
    assert not any(thread.name == "gpu-idle-watchdog" for thread in threads())


def test_gpu_command_only_probes_registered_nonbanned_aliases(gpu_app):
    app, calls, _, _ = gpu_app
    with TestClient(app) as client:
        client.put(GPU + "/nodes", json={"nodes": [
            {"alias": "zju-57"}, {"alias": "banned", "banned": True}, {"alias": "banned-alt"},
        ]})
        token = "local-test-verification"
        client.put(IM + "/config", json={"webhook": {"enabled": True, "bridge_token": token, "allowed_senders": ["owner"]}})
        preview = client.post(IM + "/test-command", json={
            "channel": "feishu", "sender_id": "local", "text": "/gpu zju-57",
        })
        assert preview.json()["status"] == "ok" and "离线模拟" in preview.json()["text"]
        assert "zju-57" in preview.json()["text"] and not calls

        def command(text):
            return client.post(IM + "/webhook/webhook", json={"sender_id": "owner", "token": token, "text": text}).json()

        assert command("/gpu -oProxyCommand=sh")["status"] == "invalid"
        assert "封禁" in command("/gpu BANNED")["text"]
        assert "封禁" in command("/gpu banned-alt")["text"]
        assert "未登记" in command("显卡 missing")["text"]
        assert not calls
        assert "内存" in command("卡态 ZJU-57")["text"]
        assert calls == ["zju-57"]
        assert "我占快卡 1/" in command("/gpu")["text"]
        assert calls == ["zju-57"] * 2
        client.put(GPU + "/nodes", json={"nodes": [{"alias": "banned", "banned": True}]})
        assert "暂无可探查" in command("/gpu")["text"]
        assert calls == ["zju-57"] * 2


def test_persisted_watchdog_wraps_lifespan_and_stops_without_waiting_interval(app_environment):
    app_environment.mkdir()
    path = app_environment / "gpu_watchdog_config.json"
    path.write_text(json.dumps({"enabled": True, "interval_seconds": 3600}), encoding="utf-8")
    lifecycle = []

    @asynccontextmanager
    async def previous(_):
        lifecycle.append("open")
        yield
        lifecycle.append("close")

    def no_ssh(*_, **__):
        pytest.fail("到达配置的首次巡检间隔前不能发起 SSH")

    app = FastAPI(lifespan=previous)
    cluster.register_gpu_cluster_routes(app, ssh_runner=no_ssh)
    with TestClient(app) as client:
        assert client.get(GPU + "/watchdog").json()["runtime"]["running"]
        assert lifecycle == ["open"]
    assert lifecycle == ["open", "close"]
    assert not any(thread.name == "gpu-idle-watchdog" for thread in threads())

    path.write_text('{"enabled":"true"}', encoding="utf-8")
    with TestClient(app) as client:
        result = client.get(GPU + "/watchdog").json()
        assert not result["config"]["enabled"]
        assert not result["runtime"]["running"] and "无法读取" in result["runtime"]["last_error"]


def test_watchdog_shutdown_cancels_in_flight_im_push(app_environment):
    gateway = im.IMBotGateway()
    gateway.update_config({"telegram": {"enabled": True, "bot_token": BOT_TOKEN, "alert_chat_id": "42"}})
    sending, cancelled, next_tick = Event(), Event(), Event()

    async def http(*_, **__):
        sending.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    class Wake(Event):
        def wait(self, timeout=None):
            assert timeout == 60
            assert next_tick.wait(timeout=2)
            return self.is_set()

    manager = im.IMConnectorManager(gateway, http_fn=http)

    def push(title, body, *, severity, cancel):
        token = im._IM_CANCEL_EVENT.set(cancel)
        try:
            return manager.push_alert(title, body, severity=severity, require_gpu_flag=True)
        finally:
            im._IM_CANCEL_EVENT.reset(token)

    service = cluster.GpuWatchdogService(lambda aliases, cancel: snapshot(idle_node()), push, manager.ready_push_channels)
    service._wake = Wake()
    service.save(cluster._WatchdogConfig(enabled=True, consecutive_checks=1))
    try:
        service.start()
        next_tick.set()
        assert sending.wait(timeout=2)
    finally:
        service.stop()
    assert cancelled.is_set()
    assert not any(thread.name == "gpu-idle-watchdog" for thread in threads())


@pytest.mark.parametrize("callback", [False, True], ids=["text", "card"])
def test_feishu_websocket_acknowledges_gpu_command_before_ssh_finishes(app_environment, monkeypatch, callback):
    entered, acknowledged, release, disconnected = (Event() for _ in range(4))
    received = Queue()
    loop_errors = []

    def gpu_overview(*, alias):
        assert alias == "zju-57"
        assert im._IM_CANCEL_EVENT.get() is not None
        entered.set()
        assert release.wait(timeout=5)
        return snapshot(idle_node())

    class Client:
        def __init__(self, *_, event_handler, **__):
            self.handler = event_handler

        async def _connect(self):
            ws.loop.set_exception_handler(lambda _, ctx: loop_errors.append(ctx["message"]))
            ws.loop.create_task(self._receive_message_loop())

        async def _receive_message_loop(self):
            payload = {
                "header": {"event_type": "im.message.receive_v1"},
                "event": {"sender": {"sender_id": {"open_id": "ou_owner"}},
                          "message": {"chat_id": "oc_chat", "content": {"text": "/gpu zju-57"}}},
            }
            if callback:
                payload = {
                    "header": {"event_type": "card.action.trigger"},
                    "event": {"operator": {"open_id": "ou_owner"}, "context": {"open_chat_id": "oc_chat"},
                              "action": {"value": {"command": "卡态 zju-57"}}},
                }
            assert self.handler._do_without_validation(json.dumps(payload).encode()) is None
            acknowledged.set()
            await asyncio.Future()

        async def _ping_loop(self):
            await asyncio.Future()

        async def _disconnect(self):
            disconnected.set()

    sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
    ws = SimpleNamespace(loop=None)
    monkeypatch.setattr(im, "find_spec", lambda _: object())
    monkeypatch.setattr(im, "import_module", {"lark_oapi": sdk, "lark_oapi.ws.client": ws}.__getitem__)

    async def http(url, *, payload, **_):
        if url.endswith("/callback/ws/endpoint"):
            return {"code": 0, "data": {"URL": "wss://example.invalid/ws"}}
        if url.endswith("/tenant_access_token/internal"):
            return {"code": 0, "tenant_access_token": TENANT_TOKEN}
        received.put(payload)
        return {"code": 0}

    gateway = im.IMBotGateway(gpu_overview_getter=gpu_overview)
    gateway.update_config({"feishu": {"enabled": True, "app_id": "cli_test",
                                      "app_secret": SECRET, "allowed_senders": ["ou_owner"]}})
    manager = im.IMConnectorManager(gateway, http_fn=http)
    try:
        manager.start("feishu")
        assert entered.wait(timeout=2)
        assert acknowledged.wait(timeout=2)
        assert received.empty()
        for _ in range(5):
            gc.collect()
        assert not disconnected.is_set() and not loop_errors
        release.set()
        payload = received.get(timeout=2)
        assert payload["receive_id"] == "oc_chat" and payload["msg_type"] == "interactive"
        card = json.loads(payload["content"])
        assert card["schema"] == "2.0"
        heading, body, *_ = card["body"]["elements"]
        assert heading["content"] == "**实验室 GPU 状态**"
        assert "GPU #0" in body["content"]
    finally:
        release.set()
        manager.shutdown()
    assert disconnected.is_set()
    assert not loop_errors


def test_interruptible_ssh_preserves_partial_output_at_timeout_and_stops_in_flight(tmp_path):
    started = tmp_path / "ssh-started"
    command = [sys.executable, "-c", "from pathlib import Path; from threading import Event; "
               "import sys; Path(sys.argv[1]).touch(); print('partial', flush=True); Event().wait(10)", str(started)]
    cancel = Event()
    with pytest.raises(subprocess.TimeoutExpired) as timed_out:
        cluster._interruptible_ssh(command, timeout=0.5, cancel_event=cancel)
    assert timed_out.value.stdout == b"partial\n"
    started.unlink()

    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(cluster._interruptible_ssh, command, timeout=10, cancel_event=cancel)
        try:
            deadline = time.monotonic() + 2
            while not started.exists() and time.monotonic() < deadline:
                cancel.wait(timeout=0.01)
            assert started.exists()
        finally:
            cancel.set()
        with pytest.raises(cluster._ProbeCancelled):
            result.result(timeout=2)


@pytest.mark.parametrize("degraded", [
    {"utilization": None}, {"used": None}, {"own": False, "unknown": True},
], ids=["utilization-missing", "memory-missing", "owner-missing"])
def test_tracker_preserves_alert_on_incomplete_gpu_telemetry(degraded):
    tracker = GpuIdleWatchdogTracker()
    idle = snapshot(idle_node())
    assert tracker.evaluate_snapshot(idle, now=0) == []
    alert, = tracker.evaluate_snapshot(idle, now=60)
    tracker.record_delivery(alert, delivered=True, now=60)
    assert tracker.evaluate_snapshot(snapshot(idle_node(**degraded)), now=120) == []
    state = tracker.snapshot_state()
    assert state["telemetry_degraded"] is True
    assert state["tracked_items"][0]["streak"] == 2
    assert state["active_alert_uuids"] == [UUID.casefold()]

    recovery, = tracker.evaluate_snapshot(snapshot(idle_node(utilization=40)), now=180)
    assert recovery["kind"] == "recovery"
    assert not tracker.snapshot_state()["telemetry_degraded"]


def test_task_cooldown_survives_recovery_between_idle_bursts():
    tracker = GpuIdleWatchdogTracker()
    idle = snapshot(idle_node())
    assert tracker.evaluate_snapshot(idle, now=0) == []
    alert, = tracker.evaluate_snapshot(idle, now=60)
    tracker.record_delivery(alert, delivered=True, now=60)
    recovery, = tracker.evaluate_snapshot(snapshot(idle_node(utilization=40)), now=120)
    tracker.record_delivery(recovery, delivered=False, now=120)
    assert tracker.snapshot_state()["tracked_idle_count"] == 0
    assert tracker.cooldown_by_task[(UUID.casefold(), frozenset({123}))] == 60
    for now in (180, 240, 900):
        assert tracker.evaluate_snapshot(idle, now=now) == []
    assert tracker.evaluate_snapshot(idle, now=960)[0]["kind"] == "alert"


def test_watchdog_failed_delivery_uses_short_retry_and_never_sends_false_recovery(gpu_app, monkeypatch):
    app, _, pushes, telemetry = gpu_app
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(cluster, "time", SimpleNamespace(time=lambda: clock.now))
    with TestClient(app) as client:
        client.put(GPU + "/nodes", json={"nodes": [{"alias": "zju-57"}]})
        client.put(GPU + "/watchdog", json={"consecutive_checks": 1})
        telemetry["sent"] = 0

        def check(at):
            clock.now = at
            return client.post(GPU + "/watchdog/check-now").json()

        failed = check(100)
        assert failed["notifications"][0]["result"]["sent"] == 0
        assert not failed["runtime"]["active_alert_uuids"]
        assert not check(160)["events"]
        telemetry["util"] = 40
        assert not check(170)["events"]
        assert len(pushes) == 1

        telemetry["util"] = 0
        assert check(300)["notifications"][0]["result"]["status"] == "failed"
        telemetry["sent"] = 1
        assert not check(419)["events"]
        recovered_transport = check(420)
        assert recovered_transport["notifications"][0]["result"]["sent"] == 1
        assert recovered_transport["runtime"]["active_alert_uuids"] == [UUID.casefold()]
        telemetry["util"] = 40
        assert check(480)["events"][0]["kind"] == "recovery"


def test_cancelled_push_keeps_confirmed_recipients_and_audit(app_environment):
    gateway = im.IMBotGateway()
    gateway.update_config({"telegram": {"enabled": True, "bot_token": BOT_TOKEN, "allowed_senders": ["1", "2"]}})
    second_started, second_cancelled, stop = Event(), Event(), Event()

    async def http(_url, *, payload, **_):
        if payload["chat_id"] == "1":
            return {"ok": True}
        second_started.set()
        try:
            await asyncio.Future()
        finally:
            second_cancelled.set()

    manager = im.IMConnectorManager(gateway, http_fn=http)

    def push():
        token = im._IM_CANCEL_EVENT.set(stop)
        try:
            return manager.push_alert("告警", "正文")
        finally:
            im._IM_CANCEL_EVENT.reset(token)

    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(push)
        try:
            assert second_started.wait(2)
        finally:
            stop.set()
        result = result.result(timeout=2)
    assert second_cancelled.is_set()
    assert (result["status"], result["sent"], result["failed"], result["cancelled"]) == ("ok", 1, 0, 1)
    assert result["channels"]["telegram"]["cancelled"] == 1
    assert gateway.events()[-1]["status"] == "ok"


def test_telegram_gpu_callback_answers_then_queries_off_loop(app_environment):
    answered, entered, release, replied = (Event() for _ in range(4))
    actions = []
    update = {"update_id": 17, "callback_query": {
        "id": "callback-gpu", "from": {"id": 7}, "message": {"chat": {"id": 9}}, "data": "显卡 zju-57",
    }}

    def gpu_overview(*, alias):
        assert alias == "zju-57" and im._IM_CANCEL_EVENT.get() is not None
        assert answered.is_set()
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        entered.set()
        assert release.wait(3)
        return snapshot(idle_node())

    async def http(url, *, payload, **_):
        action = url.split("?")[0].rsplit("/", 1)[-1]
        actions.append(action)
        if action == "getUpdates":
            if len(actions) == 1:
                return {"ok": True, "result": [update]}
            await asyncio.Future()
        if action == "answerCallbackQuery":
            assert payload == {"callback_query_id": "callback-gpu"}
            answered.set()
        if action == "sendMessage":
            assert payload["chat_id"] == "9" and "GPU #0" in payload["text"]
            replied.set()
        return {"ok": True}

    gateway = im.IMBotGateway(gpu_overview_getter=gpu_overview)
    gateway.update_config({"telegram": {"enabled": True, "bot_token": BOT_TOKEN, "allowed_senders": ["7"]}})
    manager = im.IMConnectorManager(gateway, http_fn=http)
    try:
        manager.start("telegram")
        assert entered.wait(2)
        assert not replied.is_set()
        release.set()
        assert replied.wait(2)
        assert actions[:3] == ["getUpdates", "answerCallbackQuery", "sendMessage"]
        assert actions.count("answerCallbackQuery") == 1
    finally:
        release.set()
        manager.shutdown()


def test_registered_probe_fails_closed_for_dns_and_allows_distinct_ip(app_environment, monkeypatch):
    ticks, sweeps = Event(), Queue()
    queried = []
    hosts = {"banned": ("node054.lab.edu", "8082"), "safe": ("101.37.174.109", "8082")}

    class Wake(Event):
        def wait(self, timeout=None):
            if not ticks.wait(timeout=2):
                return True
            ticks.clear()
            return self.is_set()

        def set(self):
            super().set()
            ticks.set()

    original_init = cluster.GpuWatchdogService.__init__
    original_check = cluster.GpuWatchdogService.check_now

    def init(service, *args):
        original_init(service, *args)
        service._wake = Wake()

    def check(service, **kwargs):
        result = original_check(service, **kwargs)
        if kwargs.get("expected_cancel") is not None:
            sweeps.put(result)
        return result

    monkeypatch.setattr(cluster.GpuWatchdogService, "__init__", init)
    monkeypatch.setattr(cluster.GpuWatchdogService, "check_now", check)

    def ssh(argv, **_):
        queried.append(argv[8])
        return subprocess.CompletedProcess(argv, 0, "No devices were found\n__RA_GPU_COMPUTE_APPS__\n", "")

    app = FastAPI()
    im.register_im_bot_routes(app)
    cluster.register_gpu_cluster_routes(app, ssh_runner=ssh, ssh_target_resolver=hosts.__getitem__)
    setup = TestClient(app)
    setup.put(GPU + "/nodes", json={"nodes": [{"alias": "banned", "banned": True}, {"alias": "safe"}]})
    setup.put(GPU + "/watchdog", json={"enabled": True})
    setup.put(IM + "/config", json={"webhook": {
        "enabled": True, "bridge_token": "local-test-token", "allowed_senders": ["owner"],
    }})
    ticks.clear()

    with TestClient(app) as client:
        def mobile():
            return client.post(IM + "/webhook/webhook", json={
                "sender_id": "owner", "token": "local-test-token", "text": "/gpu safe",
            }).json()

        assert client.post(GPU + "/watchdog/check-now").json()["nodes"] == [
            {"node_alias": "safe", "status": "unverified"},
        ]
        assert mobile()["status"] == "unverified"
        ticks.set()
        assert sweeps.get(timeout=2)["nodes"][0]["status"] == "unverified"
        assert queried == []

        hosts["banned"] = ("10.130.0.1", "8822")
        assert client.post(GPU + "/watchdog/check-now").json()["nodes"][0]["status"] == "ok"
        assert mobile()["status"] == "ok"
        ticks.set()
        assert sweeps.get(timeout=2)["nodes"][0]["status"] == "ok"
        assert queried == ["safe"] * 3


def test_watchdog_put_uses_etag_and_rejects_stale_enable(gpu_app, app_environment):
    app, _, _, _ = gpu_app
    path = GPU + "/watchdog"
    with TestClient(app) as client:
        default = client.get(path).headers["ETag"]
        enable = client.put(path, json={"enabled": True}, headers={"If-Match": default})
        assert enable.status_code == 200
        enabled_tag = enable.headers["ETag"]
        assert enabled_tag != default and client.get(path).headers["ETag"] == enabled_tag
        disable = client.put(path, json={"enabled": False, "interval_seconds": 75}, headers={"If-Match": enabled_tag})
        assert disable.status_code == 200
        disk = (app_environment / "gpu_watchdog_config.json").read_bytes()
        stale = client.put(path, json={"enabled": True, "interval_seconds": 120}, headers={"If-Match": enabled_tag})
        assert stale.status_code == 412 and stale.headers["Cache-Control"] == "no-store"
        current = client.get(path)
        assert current.headers["ETag"] == disable.headers["ETag"]
        assert not current.json()["runtime"]["running"]
        assert current.json()["config"]["interval_seconds"] == 75
        assert (app_environment / "gpu_watchdog_config.json").read_bytes() == disk


@pytest.mark.parametrize("phase", ["ssh", "push"])
def test_watchdog_http_disconnect_cancels_probe_or_push(app_environment, monkeypatch, phase):
    entered, cancelled = Event(), Event()
    attempts = []

    def ssh(argv, *, timeout, cancel_event):
        if phase == "ssh":
            entered.set()
            assert cancel_event.wait(3)
            cancelled.set()
            raise cluster._ProbeCancelled()
        return subprocess.CompletedProcess(argv, 0, (
            f"0, {UUID}, RTX 6000D, 85651, 8192, 77459, 0, 45\n__RA_GPU_COMPUTE_APPS__\n"
            f"{UUID}, 101, python, 8192\n__RA_GPU_PROC_OWNERS__\n__UID__=1001\n101 1001 owner\n"
        ), "")

    def push(*_, **__):
        attempts.append("push")
        entered.set()
        assert im._IM_CANCEL_EVENT.get().wait(3)
        cancelled.set()
        return {"status": "failed", "sent": 0, "failed": 0, "cancelled": 1}

    monkeypatch.setattr(cluster, "_interruptible_ssh", ssh)
    app = FastAPI()
    cluster.register_gpu_cluster_routes(app, push_alert=push)
    client = TestClient(app)
    client.put(GPU + "/nodes", json={"nodes": [{"alias": "safe"}]})
    client.put(GPU + "/watchdog", json={"consecutive_checks": 1})

    async def issue_request():
        disconnect_now = asyncio.Event()
        delivered_body = False

        async def receive():
            nonlocal delivered_body
            if not delivered_body:
                delivered_body = True
                return {"type": "http.request", "body": b"{}", "more_body": False}
            await disconnect_now.wait()
            return {"type": "http.disconnect"}

        async def send(_):
            pass

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
                 "method": "POST", "scheme": "http", "path": GPU + "/watchdog/check-now", "query_string": b"",
                 "root_path": "", "client": ("127.0.0.1", 12345), "server": ("localhost", 80),
                 "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")]}
        task = asyncio.create_task(app(scope, receive, send))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
        finally:
            disconnect_now.set()
            await asyncio.wait_for(task, 4)
        assert cancelled.is_set()

    asyncio.run(issue_request())
    runtime = client.get(GPU + "/watchdog").json()["runtime"]
    assert not runtime["active_alert_uuids"]
    if phase == "ssh":
        assert not attempts and not runtime["recent_notifications"]
    else:
        assert attempts == ["push"]
        assert runtime["recent_notifications"][0]["result"]["cancelled"] == 1
