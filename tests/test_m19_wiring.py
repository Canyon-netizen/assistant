from threading import Event, enumerate as threads

from fastapi.testclient import TestClient


def test_production_app_lifespan_starts_and_stops_superagent_watchdog_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    from app.backend import degradation, proactive_scheduler
    from app.backend.server import create_app
    from core import superagent

    started, stopped = Event(), Event()

    def executor(task, workspace, heartbeat, cancel):
        started.set()
        if cancel.wait(5):
            stopped.set()

    monkeypatch.setattr(proactive_scheduler, "_SCHEDULER_ENABLED", False)
    monkeypatch.setattr(degradation, "background_probe", lambda: None)
    monkeypatch.setattr(superagent, "_production_executor", executor)

    with TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        kernel = client.app.state.get_superagent_kernel()
        response = client.get("/api/superagent/overview")
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        response = client.get("/api/superagent/watchdog/status")
        assert response.status_code == 200, response.text
        assert response.json()["running"] is True
        response = client.post("/api/superagent/dispatch", json={"text": "状态"})
        assert response.status_code == 200, response.text
        assert response.json()["decision"] == "direct_reply"
        assert client.app.state.get_superagent_kernel() is kernel

        response = client.get("/")
        assert response.status_code == 200
        assert '<script src="/static/js/superagent-console.js" defer></script>' in response.text
        assert client.get("/static/js/superagent-console.js").status_code == 200

        response = client.post("/api/superagent/dispatch", json={"text": "调研论文", "auto_split": False})
        assert response.status_code == 200, response.text
        assert response.json()["decision"] == "dispatched"
        assert started.wait(3)

    assert kernel.watchdog_status()["running"] is False
    assert stopped.is_set()
    assert not any(thread.name.startswith(("superagent-watchdog", "superagent-worker")) for thread in threads())


def test_im_bot_superagent_command_simulate_and_live_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from app.backend.im_bot_gateway import IMBotGateway
    from app.backend.server import create_app
    from core.superagent import SuperAgentKernel, WorkerRunOutput

    goal = "并行调研推理加速论文"
    title = "推理加速文献"
    started, release = Event(), Event()
    planning, lookups = [], []

    def planner(text):
        planning.append(text)
        return [{"title": title, "brief": text}]

    def executor(task, workspace, heartbeat, cancel):
        started.set()
        assert release.wait(5)
        return WorkerRunOutput("完成", "# 离线文献")

    kernel = SuperAgentKernel(router_planner=planner, worker_executor=executor)

    def get_kernel():
        lookups.append(kernel)
        return kernel

    app = create_app()
    monkeypatch.setattr(app.state, "get_superagent_kernel", get_kernel)
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    gateway = IMBotGateway(superagent_getter=get_kernel)
    try:
        response = client.post("/api/im-bot/test-command", json={
            "channel": "feishu", "sender_id": "researcher", "text": f"/sa {goal}",
        })
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["status"] == "ok"
        assert all(part in preview["text"] for part in ("模拟预览", goal, "feishu", "运行中 0 项，待审批 0 项"))
        assert not lookups and not planning and not started.is_set() and not kernel.list_tasks()

        reply = gateway.dispatch_command(
            "researcher", f"/sa {goal}", channel="feishu", project_id="paper-19",
            simulate=False, target="research-chat",
        )
        assert reply["status"] == "ok"
        assert started.wait(3)
        task, = kernel.list_tasks()
        task_id = task["task_id"]
        assert all(part in reply["text"] for part in ("dispatched", task_id, title))
        assert task["thread_id"] == "im:feishu:research-chat"
        assert task["project_id"] == "paper-19"

        response = client.put("/api/im-bot/config", json={"feishu": {
            "enabled": True, "verification_token": "test-token", "allowed_senders": ["researcher"],
        }})
        assert response.status_code == 200, response.text
        response = client.post("/api/im-bot/webhook/feishu", json={
            "header": {"token": "test-token", "event_type": "im.message.receive_v1"},
            "event": {
                "sender": {"sender_id": {"open_id": "researcher"}},
                "message": {"chat_id": "research-chat", "content": {"text": "/superagent 补充年份"}},
            },
        })
        assert response.status_code == 200, response.text
        routed = response.json()
        assert routed["status"] == "ok"
        assert all(part in routed["text"] for part in ("thread_routed", task_id, title))
        messages = kernel.store.list_messages(task_id)
        assert [(msg["sender_id"], msg["content"]) for msg in messages if msg["role"] == "user"] == [
            ("researcher", "补充年份"),
        ]
        assert planning == [goal] and lookups == [kernel, kernel]
        assert len(kernel.list_tasks()) == 1

        usage = gateway.dispatch_command("researcher", "/sa", channel="feishu")
        assert usage["status"] == "ok"
        assert "用法 /sa <目标>" in usage["text"]
        assert "运行中 1 项，待审批 0 项" in usage["text"]
    finally:
        release.set()
        kernel.close()
        client.close()

    assert not any(thread.name.startswith("superagent-worker") and thread.is_alive() for thread in threads())
