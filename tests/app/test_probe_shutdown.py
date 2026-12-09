"""取消探测不能发布迟到结果，也不能在停止期间另起旧线程的替身。"""
import threading
import time
import urllib.error

import pytest

from app.backend import degradation as D
from core import embed_limits as E
from indexer import search as S


class Response:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    assert D.stop_background_probe(timeout=5)
    monkeypatch.setattr(D, "STATE_DEG", D.DegradationState())
    monkeypatch.setattr(S, "_embed_url_resolved_cache", None)
    monkeypatch.delenv(S.EMBED_URL_ENV, raising=False)
    yield
    assert D.stop_background_probe(timeout=5)


def test_cycle_resolves_each_target_once(monkeypatch):
    import urllib.request
    targets, requests = [], []

    def target(name):
        targets.append(name)
        return "http://127.0.0.1:1"

    monkeypatch.setattr(D, "llm_probe_target", lambda: target("llm"))
    monkeypatch.setattr(D, "embed_probe_target", lambda **kw: target("embedding"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, **kw: (requests.append(url), Response())[1])
    monkeypatch.setattr(E, "open_embed_request", lambda req, **kw: (requests.append(req.full_url), Response())[1])
    D.probe_once()
    assert targets == ["llm", "embedding"]
    assert len(requests) == 2
    assert D.STATE_DEG.snapshot()["llm"] is True
    assert D.STATE_DEG.snapshot()["embedding"] is True


@pytest.mark.parametrize("success", [True, False])
def test_stop_discards_late_request_result(monkeypatch, success):
    import urllib.request
    entered, release = threading.Event(), threading.Event()
    later = []

    def request(*args, **kw):
        entered.set()
        assert release.wait(3)
        if not success:
            raise OSError("迟到的故障")
        return Response()

    monkeypatch.setattr(D, "llm_probe_target", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(D, "embed_probe_target", lambda **kw: later.append("embedding"))
    monkeypatch.setattr(urllib.request, "urlopen", request)
    thread = D.background_probe(interval=60)
    try:
        assert entered.wait(2)
        assert D.stop_background_probe(timeout=0.01) is False
    finally:
        release.set()
    assert D.stop_background_probe(timeout=2)
    assert not thread.is_alive()
    assert later == []
    assert D.STATE_DEG.snapshot() == D.DegradationState().snapshot()


def test_stop_keeps_old_thread_registered_until_it_exits(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def cycle(*args, **kw):
        entered.set()
        assert release.wait(3)

    monkeypatch.setattr(D, "probe_once", cycle)
    original = D.background_probe(interval=60)
    assert entered.wait(2)
    stop_event = D._PROBE_STOP
    stop_result = []
    waiter = threading.Thread(target=lambda: stop_result.append(D.stop_background_probe(timeout=2)))
    waiter.start()
    try:
        deadline = time.monotonic() + 1
        while not stop_event.is_set() and time.monotonic() < deadline:
            time.sleep(0.001)
        assert stop_event.is_set()
        assert D.background_probe(interval=60) is original
        assert sum(t.name == "degradation-probe" for t in threading.enumerate()) == 1
    finally:
        release.set()
        waiter.join(3)
    assert stop_result == [True]
    new = D.background_probe(interval=60)
    assert new is not original
    assert D.stop_background_probe(timeout=2)


def test_cancel_during_discovery_stops_candidates_and_cache(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    seen = []

    def alive(url, **kw):
        seen.append(url)
        entered.set()
        assert release.wait(3)
        return False

    monkeypatch.setattr(D, "llm_probe_target", lambda: None)
    monkeypatch.setattr(S, "_embed_endpoint_alive", alive)
    thread = D.background_probe(interval=60)
    try:
        assert entered.wait(2)
        assert not D.stop_background_probe(timeout=0.01)
        snapshot = D.STATE_DEG.snapshot()
    finally:
        release.set()
    assert D.stop_background_probe(timeout=2)
    assert not thread.is_alive()
    assert seen == [S._DEFAULT_EMBED_URL]
    assert S._embed_url_resolved_cache is None
    assert D.STATE_DEG.snapshot() == snapshot


def test_llama_server_health_is_not_an_ollama_failure(monkeypatch):
    seen = []

    def request(req, **kw):
        url = req.full_url
        seen.append(url)
        if url.endswith("/api/tags"):
            raise urllib.error.HTTPError(url, 404, "llama-server 没有此端点", None, None)
        return Response()

    monkeypatch.setattr(D, "embed_probe_target", lambda **kw: "http://127.0.0.1:1")
    monkeypatch.setattr(E, "open_embed_request", request)
    assert D.probe_embedding()
    assert seen == ["http://127.0.0.1:1/api/tags", "http://127.0.0.1:1/health"]
    assert D.STATE_DEG.snapshot()["embedding"] is True


@pytest.mark.parametrize("status", [401, 503])
def test_embedding_error_is_measured_not_masked(monkeypatch, status):
    seen = []

    def request(req, **kw):
        url = req.full_url
        seen.append(url)
        raise urllib.error.HTTPError(url, status, "不可用", None, None)

    monkeypatch.setattr(D, "embed_probe_target", lambda **kw: "http://127.0.0.1:1")
    monkeypatch.setattr(E, "open_embed_request", request)
    assert not D.probe_embedding()
    assert seen == ["http://127.0.0.1:1/api/tags"]
    assert D.STATE_DEG.snapshot()["embedding"] is False


def test_canceled_cycle_does_not_request_or_measure(monkeypatch):
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(D, "llm_probe_target", lambda: pytest.fail("取消后还读配置"))
    D.probe_once(stop_event=stop)
    assert D.STATE_DEG.snapshot() == D.DegradationState().snapshot()


def test_cancel_between_backend_paths_does_not_probe_health(monkeypatch):
    stop = threading.Event()
    seen = []

    def request(req, **kw):
        url = req.full_url
        seen.append(url)
        stop.set()
        raise urllib.error.HTTPError(url, 404, "取消时到达的 404", None, None)

    monkeypatch.setattr(E, "open_embed_request", request)
    assert not D.probe_embedding(base_url="http://127.0.0.1:1", stop_event=stop)
    assert seen == ["http://127.0.0.1:1/api/tags"]
    assert D.STATE_DEG.snapshot() == D.DegradationState().snapshot()


def test_remote_embedding_is_not_actively_probed(monkeypatch):
    import urllib.request
    monkeypatch.setenv(S.EMBED_URL_ENV, "https://embed.example.invalid")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("不得主动刷远端服务"))
    monkeypatch.setattr(E, "open_embed_request", lambda *a, **kw: pytest.fail("不得主动刷远端服务"))
    assert D.embed_probe_target() is None
    assert not D.probe_embedding()
    assert not D.probe_embedding(base_url="https://embed.example.invalid")
    assert D.STATE_DEG.snapshot()["embedding"] is None


def test_stalled_local_peer_stops_within_shutdown_budget(monkeypatch):
    """真实 socket 接受请求但不返回，验证生产 HTTP 超时和停止检查配套。"""
    import socket
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(3)
    entered, release = threading.Event(), threading.Event()

    def stall():
        with listener:
            connection, _ = listener.accept()
            with connection:
                entered.set()
                release.wait(6)

    peer = threading.Thread(target=stall)
    peer.start()
    later = []
    monkeypatch.setattr(D, "llm_probe_target", lambda: "http://127.0.0.1:%d" % listener.getsockname()[1])
    monkeypatch.setattr(D, "embed_probe_target", lambda **kw: later.append("embedding"))
    thread = D.background_probe(interval=60)
    try:
        assert entered.wait(2)
        start = time.monotonic()
        assert D.stop_background_probe(timeout=5)
        assert time.monotonic() - start < 4
        assert not thread.is_alive()
        assert later == []
        assert D.STATE_DEG.snapshot() == D.DegradationState().snapshot()
    finally:
        release.set()
        peer.join(3)
