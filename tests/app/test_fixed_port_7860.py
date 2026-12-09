"""可配置本地 Web 服务端口（默认 7860）与可选空闲端口探测的回归测试（refs #17, #22）。"""
from __future__ import annotations

import json
import socket
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import app as desktop
from app.backend import config as cfg_mod
from app.backend.server import _resolve_port, _resolve_server_port_options
from core import background_service as bg
from core.background_service import PREFERRED_PORT
import scripts.ops.check_deps as check_deps

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolate_port_env(monkeypatch, tmp_path):
    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.delenv("APP_AUTO_PORT", raising=False)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))


def _pick_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_preferred_port_is_fixed_7860():
    assert PREFERRED_PORT == 7860
    assert desktop._resolve_configured_port() == 7860
    assert desktop._resolve_auto_find_free_port() is False


def test_resolve_configured_port_reads_saved_config_and_env_overrides(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"general": {"server_port": 8123, "auto_find_free_port": True}}),
        encoding="utf-8",
    )
    assert desktop._resolve_configured_port() == 8123
    assert desktop._resolve_auto_find_free_port() is True
    assert _resolve_port([]) == 8123
    assert _resolve_server_port_options([]) == (8123, True)

    monkeypatch.setenv("APP_PORT", "8234")
    monkeypatch.setenv("APP_AUTO_PORT", "0")
    assert desktop._resolve_configured_port() == 8234
    assert desktop._resolve_auto_find_free_port() is False
    assert _resolve_server_port_options([]) == (8234, False)

    assert _resolve_server_port_options(["--port", "8345", "--auto-port"]) == (8345, True)


def test_resolve_configured_port_validates_env(monkeypatch):
    monkeypatch.setenv("APP_PORT", "7860")
    assert desktop._resolve_configured_port() == 7860

    monkeypatch.setenv("APP_PORT", "not-a-number")
    with pytest.raises(ValueError, match="APP_PORT"):
        desktop._resolve_configured_port()

    monkeypatch.setenv("APP_PORT", "70000")
    with pytest.raises(ValueError, match="1-65535"):
        desktop._resolve_configured_port()

    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.setenv("APP_AUTO_PORT", "maybe")
    with pytest.raises(ValueError, match="APP_AUTO_PORT"):
        desktop._resolve_auto_find_free_port()


def test_find_free_port_returns_exact_port_and_closes_probe_socket():
    free_port = _pick_ephemeral_port()

    resolved = desktop._find_free_port(free_port, retry_seconds=0)
    assert resolved == free_port

    # 确认探测 socket 已关闭，能立刻真正 bind + listen 同一端口
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", resolved))
        s.listen(1)


def test_find_free_port_never_falls_back_by_default():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = int(occupied.getsockname()[1])

        with pytest.raises(RuntimeError, match=f"固定端口 {busy_port} 已被占用"):
            desktop._find_free_port(busy_port, retry_seconds=0)


def test_find_free_port_auto_falls_back_when_enabled(monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = int(occupied.getsockname()[1])

        picked = desktop._find_free_port(busy_port, retry_seconds=0, auto_fallback=True)
        assert picked != busy_port
        assert 1 <= picked <= 65535
        assert bg.is_port_available(picked)

        monkeypatch.setenv("APP_AUTO_PORT", "1")
        picked_env = desktop._find_free_port(busy_port, retry_seconds=0)
        assert picked_env != busy_port
        assert bg.is_port_available(picked_env)


def test_settings_routes_persist_port_and_find_free_port(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    original_port = cfg_mod.config.general.server_port
    original_auto = cfg_mod.config.general.auto_find_free_port

    app = FastAPI()
    cfg_mod.register_config_routes(app)
    client = TestClient(app)
    try:
        # 合法端口保存
        res = client.put("/api/settings/general/server_port", json={"value": 8088})
        assert res.status_code == 200
        assert res.json()["value"] == 8088
        assert cfg_mod.config.general.server_port == 8088

        # 非法端口拒绝
        for bad in (0, 70000, "abc", 8080.5, True):
            r_bad = client.put("/api/settings/general/server_port", json={"value": bad})
            assert r_bad.status_code == 400, f"expected 400 for {bad!r}"

        # 自动寻空闲端口开关
        r_auto = client.put("/api/settings/general/auto_find_free_port", json={"value": True})
        assert r_auto.status_code == 200
        assert r_auto.json()["value"] is True
        assert cfg_mod.config.general.auto_find_free_port is True

        # 空闲端口探测接口：占用目标端口时返回不同且可用的空闲端口
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(1)
            busy_port = int(occupied.getsockname()[1])

            r_free = client.get(f"/api/settings/server-port/free?preferred={busy_port}")
            assert r_free.status_code == 200
            payload = r_free.json()
            assert payload["status"] == "ok"
            assert payload["preferred"] == busy_port
            assert payload["preferred_available"] is False
            assert payload["port"] != busy_port
            assert bg.is_port_available(payload["port"])

        # 目标端口空闲时原样返回
        free_port = _pick_ephemeral_port()
        r_same = client.get(f"/api/settings/server-port/free?preferred={free_port}")
        assert r_same.status_code == 200
        assert r_same.json()["preferred_available"] is True
        assert r_same.json()["port"] == free_port

        # 越界 preferred 返回 422
        assert client.get("/api/settings/server-port/free?preferred=99999").status_code == 422
    finally:
        cfg_mod.config.general.server_port = original_port
        cfg_mod.config.general.auto_find_free_port = original_auto


def test_main_dev_exits_nonzero_when_fixed_port_occupied(monkeypatch, capsys):
    monkeypatch.setattr(
        desktop,
        "_find_free_port",
        Mock(side_effect=RuntimeError("固定端口 7860 已被占用")),
    )
    start_backend = Mock()
    monkeypatch.setattr(desktop, "_start_backend", start_backend)

    assert desktop.main_dev() == 1
    start_backend.assert_not_called()
    assert "7860" in capsys.readouterr().err


def test_main_gui_shows_error_when_fixed_port_occupied(monkeypatch):
    lock = Mock()
    lock.acquire.return_value = (True, None)
    dialog = Mock()
    monkeypatch.setattr(desktop, "_setup_runtime_logging", lambda: None)
    monkeypatch.setattr(desktop, "SingleInstanceLock", Mock(return_value=lock))
    monkeypatch.setattr(desktop.threading, "Thread", Mock())
    monkeypatch.setattr(desktop, "read_live_runtime_service", Mock(return_value=None))
    monkeypatch.setattr(
        desktop,
        "_find_free_port",
        Mock(side_effect=RuntimeError("固定端口 7860 已被占用")),
    )
    monkeypatch.setattr(desktop, "_show_simple_dialog", dialog)
    monkeypatch.setattr(desktop, "clear_runtime_service", Mock())
    monkeypatch.setattr(desktop, "kickstart_if_installed", Mock())

    assert desktop.main() == 1
    dialog.assert_called_once()
    assert "7860" in dialog.call_args.kwargs["message"]
    lock.release.assert_called_once()


def test_packaging_and_check_deps_default_to_7860():
    assert check_deps.check_port.__defaults__ == (7860,)
    for rel_path, expected in [
        ("packaging/linux/systemd/assistant.service", "--port 7860"),
        ("packaging/linux/systemd/assistant.user.service", "--port 7860"),
        ("packaging/windows/firewall.ps1", "[int]$Port = 7860"),
    ]:
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        assert expected in text, f"{rel_path} should default to 7860"
