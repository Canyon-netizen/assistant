"""Issue #40：科研报告 partial 不误复用、对比矩阵空/超限参数拦截与 IM 长连接错误分类退避回归。"""
from __future__ import annotations

import asyncio
import threading
import urllib.error
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import im_bot_gateway as im
from app.backend import paper_matrix_api, research_reports as reports


def test_report_reusable_rejects_partial_status_and_sources():
    ok_report = {
        "finalized": True,
        "status": "ok",
        "sources": {"sessions": {"state": "ok"}, "tasks": {"state": "empty"}, "workflows": {"state": "ok"}},
    }
    assert reports.ReportStore._reusable(ok_report) is True

    partial_source = {
        "finalized": True,
        "status": "ok",
        "sources": {"sessions": {"state": "ok"}, "tasks": {"state": "partial"}, "workflows": {"state": "ok"}},
    }
    assert reports.ReportStore._reusable(partial_source) is False

    partial_top = {
        "finalized": True,
        "status": "partial",
        "sources": {"sessions": {"state": "ok"}, "tasks": {"state": "ok"}, "workflows": {"state": "ok"}},
    }
    assert reports.ReportStore._reusable(partial_top) is False


@pytest.mark.parametrize("bad_ids", [[], [f"p{i}" for i in range(11)]])
@pytest.mark.parametrize("endpoint", [paper_matrix_api._API, paper_matrix_api._JOBS])
def test_paper_matrix_rejects_empty_and_over_limit_paper_ids(bad_ids, endpoint):
    app = FastAPI()
    paper_matrix_api.register_paper_matrix_routes(app)
    client = TestClient(app)
    resp = client.post(endpoint, json={"paper_ids": bad_ids, "use_llm": False})
    assert resp.status_code == 422


def test_connector_error_classification_and_jittered_backoff():
    req = httpx.Request("GET", "https://api.telegram.org/botx/getUpdates")
    assert im._is_permanent_connector_error(
        httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))
    )
    assert im._is_permanent_connector_error(urllib.error.HTTPError(req.url, 403, "Forbidden", {}, None))
    assert im._is_permanent_connector_error(RuntimeError("Unauthorized: invalid token"))
    assert not im._is_permanent_connector_error(TimeoutError("read timed out"))
    assert not im._is_permanent_connector_error(
        httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req))
    )

    assert im._connector_backoff_seconds(0, jitter_fn=lambda lo, hi: 1.0) == 2.0
    assert im._connector_backoff_seconds(3, jitter_fn=lambda lo, hi: 1.1) == pytest.approx(33.0)
    val = im._connector_backoff_seconds(1)
    assert 5.0 * 0.85 <= val <= 5.0 * 1.15


def test_telegram_poll_stops_immediately_on_permanent_auth_error(monkeypatch):
    gateway = SimpleNamespace(_record=lambda *a, **k: None)
    mgr = im.IMConnectorManager(gateway)
    run = SimpleNamespace(stop=threading.Event(), next_offset=0, last_error="", status="running", channel="telegram")
    calls = []
    errors = []

    async def fake_api(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("401 Unauthorized: invalid bot token")

    monkeypatch.setattr(mgr, "_telegram_api", fake_api)
    monkeypatch.setattr(mgr, "_poll_error", lambda r, msg: errors.append(msg))

    asyncio.run(mgr._telegram_poll(run, "https://api.telegram.org/botx", threading.Event(), set()))
    assert len(calls) == 1
    assert errors and "暂停自动重连" in errors[0]


def test_feishu_loop_does_not_reset_backoff_on_short_flapping_sessions(monkeypatch):
    gateway = SimpleNamespace(_record=lambda *a, **k: None)
    mgr = im.IMConnectorManager(gateway)
    run = SimpleNamespace(stop=threading.Event(), last_error="", status="running", channel="feishu")

    sleeps = []
    fake_now = [100.0]

    async def fake_session(r, sdk, ws_mod):
        fake_now[0] += 1.0  # 仅持续 1 秒即断连，不应清零退避计数
        return True

    async def fake_sleep(sec):
        sleeps.append(sec)
        if len(sleeps) >= 3:
            run.stop.set()

    monkeypatch.setattr(im, "import_module", lambda name: SimpleNamespace(loop=None))
    monkeypatch.setattr(im.time, "monotonic", lambda: fake_now[0])
    monkeypatch.setattr(im.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(im.random, "uniform", lambda lo, hi: 1.0)
    monkeypatch.setattr(mgr, "_feishu_session", fake_session)
    monkeypatch.setattr(mgr, "_poll_error", lambda *a, **k: None)

    asyncio.run(mgr._feishu_loop(run, SimpleNamespace()))
    assert sleeps == [2.0, 5.0, 15.0]
