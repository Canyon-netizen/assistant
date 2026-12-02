"""M28 扫码配置的离线 QR 解码、授权状态机与本机路由测试。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from types import SimpleNamespace
from urllib.parse import parse_qs
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import im_bot_gateway as bot
from core import feishu_qr_onboarding as qr

URL = "https://open.feishu.cn/page/launcher?user_code=M6NN-727Y"
DEVICE = "v1:private-device-code"
SECRET = "private-client-secret"
API = "/api/im-bot/feishu/qr-setup"
FEISHU_URL = "https://accounts.feishu.cn/oauth/v1/app/registration"
LARK_URL = "https://accounts.larksuite.com/oauth/v1/app/registration"

# ISO/IEC 18004 Level M，每块的数据和纠错码字数，按块顺序展开。
RS_BLOCKS = (
    ([16], 10), ([28], 16), ([44], 26), ([32] * 2, 18), ([43] * 2, 24),
    ([27] * 4, 16), ([31] * 4, 18), ([38] * 2 + [39] * 2, 22),
    ([36] * 3 + [37] * 2, 22), ([43] * 4 + [44], 26),
)
FORMAT_M = (0x5412, 0x5125, 0x5E7C, 0x5B4B, 0x45F9, 0x40CE, 0x4F97, 0x4AA0)
VERSION_INFO = (0x07C94, 0x085BC, 0x09A99, 0x0A4D3)
MASK_EXPRESSIONS = (
    lambda y, x: (y + x) % 2, lambda y, x: y % 2,
    lambda y, x: x % 3, lambda y, x: (y + x) % 3,
    lambda y, x: (y // 2 + x // 3) % 2, lambda y, x: y * x % 2 + y * x % 3,
    lambda y, x: (y * x % 2 + y * x % 3) % 2,
    lambda y, x: ((y + x) % 2 + y * x % 3) % 2,
)


def _check_rs(block, ecc_size):
    # 独立于编码器，用对数表在全部生成根上求综合症。
    powers = [1]
    for _ in range(254):
        doubled = powers[-1] * 2
        powers.append(doubled ^ 285 if doubled >= 256 else doubled)
    exponents = {value: index for index, value in enumerate(powers)}
    for root in range(ecc_size):
        syndrome = 0
        for exponent, value in enumerate(reversed(block)):
            if value:
                syndrome ^= powers[(exponents[value] + root * exponent) % 255]
        assert syndrome == 0


def _decode(matrix, version):
    size = 17 + 4 * version
    assert len(matrix) == size
    assert all(len(row) == size and all(type(cell) is bool for cell in row) for row in matrix)
    reserved = set()

    def rectangle(y, x, height, width):
        return list(product(range(y, y + height), range(x, x + width)))

    def read_int(coordinates):
        reserved.update(coordinates)
        return int("".join("1" if matrix[y][x] else "0" for y, x in coordinates), 2)

    finder = ("1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111")
    for row, col in ((0, 0), (size - 7, 0), (0, size - 7)):
        for offset, expected in enumerate(finder):
            assert read_int(rectangle(row + offset, col, 1, 7)) == int(expected, 2)
    assert read_int(rectangle(7, 0, 1, 8) + rectangle(0, 7, 7, 1)) == 0
    assert read_int(rectangle(7, size - 8, 1, 8) + rectangle(0, size - 8, 7, 1)) == 0
    assert read_int(rectangle(size - 8, 0, 1, 8) + rectangle(size - 7, 7, 7, 1)) == 0

    if version > 1:
        centers = [6, size - 7] if version < 7 else [6, (size - 1) // 2, size - 7]
        outer = size - 7
        for y, x in product(centers, repeat=2):
            if (y, x) not in {(6, 6), (6, outer), (outer, 6)}:
                assert read_int(rectangle(y - 2, x - 2, 5, 5)) == int("1111110001101011000111111", 2)
    for i in range(8, size - 8):
        for y, x in ((6, i), (i, 6)):
            if (y, x) not in reserved:
                assert read_int([(y, x)]) == int(i % 2 == 0)

    format_a = (rectangle(8, 0, 1, 6) + [(8, 7), (8, 8), (7, 8)]
                + list(reversed(rectangle(0, 8, 6, 1))))
    format_b = (list(reversed(rectangle(size - 7, 8, 7, 1)))
                + rectangle(8, size - 8, 1, 8))
    format_code = read_int(format_a)
    assert read_int(format_b) == format_code
    mask = MASK_EXPRESSIONS[FORMAT_M.index(format_code)]
    assert read_int([(size - 8, 8)]) == 1
    if version >= 7:
        version_a = list(reversed(rectangle(0, size - 11, 6, 3)))
        assert read_int(version_a) == read_int([(x, y) for y, x in version_a]) == VERSION_INFO[version - 7]

    columns = [col for col in reversed(range(size)) if col != 6]
    bits = []
    for band, (right, left) in enumerate(zip(columns[::2], columns[1::2])):
        for dy in range(size):
            y = dy if band % 2 else size - 1 - dy
            for x in (right, left):
                if (y, x) not in reserved:
                    bits.append("1" if matrix[y][x] ^ (mask(y, x) == 0) else "0")

    sizes, ecc_size = RS_BLOCKS[version - 1]
    word_count = sum(sizes) + ecc_size * len(sizes)
    stream = "".join(bits)
    assert stream[word_count * 8:] == ("0" * 7 if 2 <= version <= 6 else "")
    words = iter(int(stream[pos:pos + 8], 2) for pos in range(0, word_count * 8, 8))
    blocks = [[] for _ in sizes]
    for pos in range(max(sizes)):
        for block, length in zip(blocks, sizes):
            if pos < length:
                block.append(next(words))
    for _, block in product(range(ecc_size), blocks):
        block.append(next(words))
    for block in blocks:
        _check_rs(block, ecc_size)

    data = "".join(f"{word:08b}" for block, length in zip(blocks, sizes) for word in block[:length])
    assert data[:4] == "0100"
    start = 12 if version <= 9 else 20
    end = start + int(data[4:start], 2) * 8
    text = bytes(int(data[pos:pos + 8], 2) for pos in range(start, end, 8)).decode("utf-8")
    pad_start = min(end + 4, len(data))
    pad_start += -pad_start % 8
    assert set(data[end:pad_start]) <= {"0"}
    pad = bytes(int(data[pos:pos + 8], 2) for pos in range(pad_start, len(data), 8))
    assert pad == (b"\xec\x11" * len(pad))[:len(pad)]
    return text


@pytest.mark.parametrize(("text", "version"), [
    ("", 1), ("x" * 14, 1), ("x" * 15, 2), ("x" * 27, 3), (URL, 4),
    ("x" * 63, 5), ("x" * 85, 6), ("x" * 107, 7), ("x" * 123, 8),
    ("x" * 153, 9), ("x" * 181, 10), ("x" * 213, 10),
    ("https://larksuite.com/" + "扫码" * 14, 6),
])
def test_qr_independent_decode(text, version):
    assert _decode(qr.encode_qr_matrix(text), version) == text


def test_feishu_url_matches_reference_matrix():
    # qrcode-terminal 的 QRCode 参考实现，Version 4-M、Byte Mode、Mask 2。
    matrix = qr.encode_qr_matrix(URL)
    modules = "".join("1" if dark else "0" for row in matrix for dark in row)
    assert hashlib.sha256(modules.encode("ascii")).hexdigest() == (
        "6d4541239091a4e201f0e3be81166449fe47fbe97a176ed4aa1c12b9a24270a2"
    )


def test_qr_svg_matches_matrix_with_quiet_zone():
    with pytest.raises(ValueError):
        qr.encode_qr_matrix("x" * 214)
    prefix, payload = qr.qr_svg_data_uri(URL).split(",", 1)
    assert prefix == "data:image/svg+xml;base64"
    svg = ElementTree.fromstring(base64.b64decode(payload, validate=True))
    assert svg.tag == "{http://www.w3.org/2000/svg}svg"
    assert svg.get("viewBox") == "0 0 41 41"
    background, path = list(svg)
    assert background.attrib == {"width": "41", "height": "41", "fill": "#ffffff"}
    assert path.get("fill") == "#111111"
    painted = set()
    commands = re.findall(r"M(\d+) (\d+)h(\d+)v1h-(\d+)z", path.get("d"))
    for x, y, width, reverse in commands:
        assert width == reverse
        painted.update((int(y), col) for col in range(int(x), int(x) + int(width)))
    assert painted == {(y, x) for y, row in enumerate(qr.encode_qr_matrix(URL), start=4)
                       for x, dark in enumerate(row, start=4) if dark}


def _begin(**fields):
    return {"device_code": DEVICE, "user_code": "M6NN-727Y", "verification_uri": URL.split("?")[0],
            "verification_uri_complete": URL, "expires_in": 3600, "interval": 5, **fields}


def _approved(**fields):
    return {"client_id": "cli_scanned", "client_secret": SECRET,
            "user_info": {"open_id": "ou_scanned"}, **fields}


class Upstream:
    def __init__(self, *polls, begin=None, init=None):
        self.polls = iter(polls)
        self.begin = _begin() if begin is None else begin
        self.init = {"supported_auth_methods": ["client_secret"]} if init is None else init
        self.calls = []

    def __call__(self, url, *, data, timeout):
        self.calls.append((url, data, timeout))
        if data["action"] == "init":
            return 200, self.init
        if data["action"] == "begin":
            return 200, self.begin
        return next(self.polls)


def _assert_safe(value):
    text = value if isinstance(value, str) else json.dumps(value)
    assert all(term not in text for term in (DEVICE, SECRET, "device_code", "client_secret", "app_secret"))


def test_manager_poll_backoff_completion_and_idempotence():
    upstream = Upstream((400, {"error": "authorization_pending", "code": 20094}),
                        (400, {"error": "slow_down"}), (200, _approved(open_id="ou_other")))
    now = [100]
    manager = qr.FeishuQROnboardingManager(upstream, clock=lambda: now[0])
    start = manager.start()
    session = start["session_id"]
    assert len(session) == 24 and start["interval"] == 5 and start["expires_in"] == 3600
    assert start["verification_uri_complete"] == URL
    assert start["qr_svg_data_uri"].startswith("data:image/svg+xml;base64,")
    _assert_safe(start)
    assert upstream.calls == [
        (FEISHU_URL, {"action": "init"}, 12),
        (FEISHU_URL, {"action": "begin", "archetype": "PersonalAgent", "auth_method": "client_secret",
                      "request_user_info": "open_id"}, 12),
    ]
    stored = manager._sessions[session]
    assert manager.poll(session)["status"] == "pending"
    assert upstream.calls[-1] == (FEISHU_URL, {"action": "poll", "device_code": DEVICE}, 12)
    now[0] += 1
    assert manager.poll(session)["interval"] == 4 and len(upstream.calls) == 3
    now[0] += 4
    assert manager.poll(session)["interval"] == 10 and len(upstream.calls) == 4
    now[0] += 9
    assert manager.poll(session)["interval"] == 1 and len(upstream.calls) == 4
    now[0] += 1
    callbacks = []

    def complete(**credentials):
        assert stored.device_code == ""
        callbacks.append(credentials)
        return {"whitelist_added": True, "connector": {"state": "running"}, "message": "配置完成"}

    result = manager.poll(session, on_complete=complete)
    assert callbacks == [{"app_id": "cli_scanned", "app_secret": SECRET, "open_id": "ou_scanned",
                          "brand": "feishu", "auto_start": True}]
    assert result == {"status": "completed", "session_id": session, "app_id": "cli_scanned",
                      "open_id": "ou_scanned", "whitelist_added": True, "connector": {"state": "running"},
                      "message": "配置完成"}
    _assert_safe(result)
    assert manager.poll(session, on_complete=complete) == manager.cancel(session) == result
    assert len(upstream.calls) == 5 and len(callbacks) == 1


@pytest.mark.parametrize(("action", "expected", "calls"), [
    ("access_denied", "denied", 3), ("expired_token", "expired", 3),
    ("local_timeout", "expired", 2), ("cancel", "cancelled", 2),
])
def test_terminal_states_clear_device_code(action, expected, calls):
    upstream = Upstream((400, {"error": action, "error_description": DEVICE}))
    now = [100]
    manager = qr.FeishuQROnboardingManager(upstream, clock=lambda: now[0])
    assert manager.poll("unknown")["status"] == manager.cancel("unknown")["status"] == "not_found"
    session = manager.start()["session_id"]
    stored = manager._sessions[session]
    if action == "cancel":
        result = manager.cancel(session)
    else:
        if action == "local_timeout":
            now[0] += 3600
        result = manager.poll(session)
    assert result["status"] == expected and stored.device_code == ""
    _assert_safe(result)
    assert manager.poll(session) == manager.cancel(session) == result
    assert len(upstream.calls) == calls


@pytest.mark.parametrize(("field", "invalid"), [
    ("verification_uri_complete", "https://feishu.cn.evil.example/page"),
    ("verification_uri_complete", "https://fakefeishu.cn/page"),
    ("verification_uri_complete", "https://evil.example\\@open.feishu.cn/page"),
    ("verification_uri_complete", "https://open.feishu.cn:wrong/page"),
    ("verification_uri_complete", "https://evil.example/"),
    ("verification_uri", "http://open.feishu.cn/page"),
    ("verification_uri", "https://name:pass@open.feishu.cn/page"),
    ("verification_uri", "https://open.feishu.cn\n/page"),
    ("verification_uri", f"https://open.feishu.cn/{DEVICE}"),
    ("verification_uri_complete", "https://open.feishu.cn/v1%3Aprivate-device-code"),
    ("interval", True), ("expires_in", 0),
])
def test_reject_invalid_begin_payload(field, invalid):
    manager = qr.FeishuQROnboardingManager(Upstream(begin=_begin(**{field: invalid})))
    with pytest.raises(qr.FeishuQRStartError) as raised:
        manager.start()
    _assert_safe(str(raised.value))


def test_upstream_transport_sends_form_and_ignores_redirect(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(307, headers={"Location": "https://evil.example/"})

    def mock_transport(**kwargs):
        assert kwargs == {"trust_env": False}
        return httpx.MockTransport(handler)

    monkeypatch.setattr(qr.httpx, "HTTPTransport", mock_transport)
    assert qr._registration_http(FEISHU_URL, data={"action": "poll", "device_code": DEVICE}, timeout=12) == (307, {})
    (request,) = requests
    assert str(request.url) == FEISHU_URL and request.method == "POST"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {"action": ["poll"], "device_code": [DEVICE]}
    assert set(request.extensions["timeout"].values()) == {12}


def test_manager_lark_fallback_id_and_slow_down_ceiling():
    upstream = Upstream(*[(429, {"error": "slow_down"})] * 6,
                        (200, _approved(user_info={"open_id": None}, open_id="ou_fallback")))
    now = [0]
    manager = qr.FeishuQROnboardingManager(upstream, clock=lambda: now[0])
    session = manager.start("lark", auto_start=False)["session_id"]
    for interval in (10, 15, 20, 25, 30, 30):
        assert manager.poll(session)["interval"] == interval
        now[0] += interval

    def complete(**kwargs):
        assert kwargs["brand"] == "lark" and kwargs["auto_start"] is False
        assert kwargs["open_id"] == "ou_fallback"

    assert manager.poll(session, on_complete=complete)["status"] == "completed"
    assert {url for url, _, _ in upstream.calls} == {LARK_URL}


def test_manager_caps_concurrent_sessions_and_reclaims_expired():
    upstream = Upstream()
    now = [0]
    manager = qr.FeishuQROnboardingManager(upstream, clock=lambda: now[0])
    sessions = {manager.start()["session_id"] for _ in range(8)}
    assert len(sessions) == 8
    with pytest.raises(qr.FeishuQRBusyError):
        manager.start()
    assert len(upstream.calls) == 16
    now[0] += 3600
    assert manager.start()["status"] == "pending"
    assert all(manager.poll(session)["status"] == "expired" for session in sessions)


def test_cancel_during_upstream_poll_does_not_apply_credentials():
    entered, release = threading.Event(), threading.Event()
    upstream = Upstream((200, _approved()))
    callbacks = []

    def http(url, *, data, timeout):
        if data["action"] == "poll":
            entered.set()
            assert release.wait(3)
        return upstream(url, data=data, timeout=timeout)

    manager = qr.FeishuQROnboardingManager(http)
    session = manager.start()["session_id"]
    with ThreadPoolExecutor() as pool:
        polling = pool.submit(manager.poll, session, on_complete=lambda **values: callbacks.append(values))
        try:
            assert entered.wait(3)
            assert manager.poll(session)["status"] == "pending"
            result = manager.cancel(session)
            assert result["status"] == "cancelled"
        finally:
            release.set()
        assert polling.result(timeout=3) == result
    assert not callbacks and len(upstream.calls) == 3


def test_manager_does_not_log_failed_callback(caplog):
    def complete(**kwargs):
        raise RuntimeError(kwargs["app_secret"])

    manager = qr.FeishuQROnboardingManager(Upstream((200, _approved())))
    session = manager.start()["session_id"]
    result = manager.poll(session, on_complete=complete)
    assert result["status"] == "error" and manager.poll(session) == result
    _assert_safe(result)
    _assert_safe(caplog.text)


def test_manager_filters_completion_summary():
    def complete(**values):
        return {"message": values["app_secret"], "connector": {
            "state": "running", "last_error": DEVICE, "app_secret": SECRET, "device_code": DEVICE,
        }}

    manager = qr.FeishuQROnboardingManager(Upstream((200, _approved())))
    session = manager.start()["session_id"]
    result = manager.poll(session, on_complete=complete)
    assert result["status"] == "completed" and result["connector"] == {"state": "running"}
    _assert_safe(result)


@pytest.fixture
def offline_app(tmp_path, monkeypatch):
    upstream = Upstream((200, _approved()), (200, _approved(tenant_brand="lark")))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(qr, "_registration_http", upstream)
    started = []

    def start(self, channel):
        started.append(channel)
        return {"state": "running", "active": True, "connecting": False}

    monkeypatch.setattr(bot.IMConnectorManager, "start", start)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    with TestClient(app, headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}) as client:
        yield client, upstream, started, tmp_path / "im_bot_config.json"


def test_routes_save_and_merge_config(offline_app):
    client, upstream, started, path = offline_app
    original = {"allowed_senders": ["ou_other"], "push_human_gates": False,
                "push_gpu_alerts": False, "alert_chat_id": "oc_old", "verification_token": "existing-token"}
    assert client.put("/api/im-bot/config", json={"channels": {"feishu": original}}).status_code == 200
    start = client.post(f"{API}/start")
    assert start.status_code == 200 and start.json()["status"] == "pending"
    session = start.json()["session_id"]
    poll = client.get(f"{API}/poll/{session}")
    assert poll.status_code == 200
    assert poll.json()["status"] == "completed"
    assert poll.json()["whitelist_added"] is True
    assert poll.json()["connector"]["state"] == "running"
    assert "长连接已启动" in poll.json()["message"]
    assert started == ["feishu"]
    assert json.loads(path.read_text())["feishu"] == {
        **original, "enabled": True, "app_id": "cli_scanned", "app_secret": SECRET, "brand": "feishu",
        "allowed_senders": ["ou_other", "ou_scanned"], "default_project_id": "", "push_failover_alerts": True,
    }
    again = client.get(f"{API}/poll/{session}")
    assert again.json() == poll.json() and len(upstream.calls) == 3
    for response in (start, poll, again):
        assert response.headers["cache-control"] == "no-store"
        _assert_safe(response.text)

    second = client.post(f"{API}/start", json={"brand": "lark", "auto_start": False}).json()
    poll = client.get(f"{API}/poll/{second['session_id']}")
    assert poll.json()["status"] == "completed" and poll.json()["whitelist_added"] is False
    assert started == ["feishu"]
    assert "未请求自动启动" in poll.json()["message"]
    settings = json.loads(path.read_text())["feishu"]
    assert settings["brand"] == "lark" and settings["allowed_senders"] == ["ou_other", "ou_scanned"]
    assert {url for url, _, _ in upstream.calls[3:]} == {LARK_URL}


@pytest.mark.parametrize("mode", ["sdk_missing", "connecting", "start_error"])
def test_routes_keep_credentials_when_long_connection_is_not_ready(offline_app, monkeypatch, caplog, mode):
    client, _, started, path = offline_app

    def start(self, channel):
        started.append(channel)
        if mode == "start_error":
            raise RuntimeError(SECRET)
        return {"state": "sdk_missing" if mode == "sdk_missing" else "stopped",
                "connecting": mode == "connecting"}

    monkeypatch.setattr(bot.IMConnectorManager, "start", start)
    session = client.post(f"{API}/start", json={}).json()["session_id"]
    response = client.get(f"{API}/poll/{session}")
    completed = response.json()
    assert completed["status"] == "completed" and started == ["feishu"]
    assert "凭证已保存" in completed["message"]
    assert {"sdk_missing": "长连接未启动", "connecting": "长连接正在连接",
            "start_error": "启动失败"}[mode] in completed["message"]
    assert json.loads(path.read_text())["feishu"]["app_secret"] == SECRET
    _assert_safe(response.text)
    _assert_safe(caplog.text)


def test_routes_reject_cross_site_and_forwarding_before_poll(offline_app):
    client, upstream, _, path = offline_app
    session = client.post(f"{API}/start", json={}).json()["session_id"]
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"},
                    {"X-Forwarded-For": "127.0.0.1"}):
        for response in (client.post(f"{API}/start", json={}, headers=headers),
                         client.get(f"{API}/poll/{session}", headers=headers),
                         client.post(f"{API}/cancel", json={"session_id": session}, headers=headers)):
            assert response.status_code == 403
            assert response.headers["cache-control"] == "no-store"
    assert len(upstream.calls) == 2 and not path.exists()
    cancelled = client.post(f"{API}/cancel", json={"session_id": session})
    assert cancelled.headers["cache-control"] == "no-store"
    assert cancelled.json()["status"] == "cancelled"
    assert client.get(f"{API}/poll/{session}").json() == cancelled.json()
    assert len(upstream.calls) == 2


def test_routes_reject_invalid_bodies_and_hide_upstream_errors(offline_app, caplog):
    client, upstream, _, _ = offline_app
    for body in ({"brand": []}, {"brand": "unknown"}, {"auto_start": 1}, {"auto_start": None},
                 {"unknown": SECRET}, [SECRET]):
        response = client.post(f"{API}/start", json=body)
        assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
        _assert_safe(response.text)
    for body in ({}, {"session_id": " "}, {"session_id": True}, {"session_id": "x", "extra": SECRET}):
        assert client.post(f"{API}/cancel", json=body).status_code == 422
    assert not upstream.calls
    upstream.init = {"supported_auth_methods": ["unsupported"], "error_description": SECRET}
    response = client.post(f"{API}/start")
    assert response.status_code == 502 and response.headers["cache-control"] == "no-store"
    _assert_safe(response.text)
    _assert_safe(caplog.text)
    assert len(upstream.calls) == 1


def test_lark_connector_uses_lark_discovery_and_message_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    gateway = bot.IMBotGateway()
    gateway.update_config({"feishu": {"enabled": True, "app_id": "cli_scanned", "app_secret": SECRET,
                                      "brand": "lark"}})
    calls = []

    async def http(url, **kwargs):
        calls.append(url)
        if url.endswith("/callback/ws/endpoint"):
            return {"code": 1}
        return {"code": 0, "tenant_access_token": "tenant-token"}

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        async def _receive_message_loop(self):
            pytest.fail("模拟发现失败后不应握手")

        async def _disconnect(self):
            pass

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    ws = SimpleNamespace()
    sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
    checked = threading.Event()

    def worker(_channel, run):
        async def check():
            await manager._feishu_session(run, sdk, ws)
            await manager._feishu_reply(run, {"receive_id_type": "open_id", "receive_id": "ou_scanned"})

        try:
            asyncio.run(check())
        finally:
            checked.set()

    monkeypatch.setattr(bot, "find_spec", lambda _: object())
    monkeypatch.setattr(manager, "_worker", worker)
    manager.start("feishu")
    try:
        assert checked.wait(3)
        assert calls == [
            "https://open.larksuite.com/callback/ws/endpoint",
            "https://open.larksuite.com/open-apis/auth/v3/tenant_access_token/internal",
            "https://open.larksuite.com/open-apis/im/v1/messages?receive_id_type=open_id",
        ]
    finally:
        manager.shutdown()
