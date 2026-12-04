"""固定本地 Web 服务端口 7860 的回归测试（refs #17）。"""
from __future__ import annotations

import socket
from pathlib import Path
from unittest.mock import Mock

import pytest

from app import app as desktop
from core.background_service import PREFERRED_PORT
import scripts.check_deps as check_deps

REPO_ROOT = Path(__file__).resolve().parents[2]


def _pick_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_preferred_port_is_fixed_7860(monkeypatch):
    monkeypatch.delenv("APP_PORT", raising=False)
    assert PREFERRED_PORT == 7860
    assert desktop._resolve_configured_port() == 7860


def test_resolve_configured_port_validates_env(monkeypatch):
    monkeypatch.setenv("APP_PORT", "7860")
    assert desktop._resolve_configured_port() == 7860

    monkeypatch.setenv("APP_PORT", "not-a-number")
    with pytest.raises(ValueError, match="APP_PORT"):
        desktop._resolve_configured_port()

    monkeypatch.setenv("APP_PORT", "70000")
    with pytest.raises(ValueError, match="1-65535"):
        desktop._resolve_configured_port()


def test_find_free_port_returns_exact_port_and_closes_probe_socket(monkeypatch):
    monkeypatch.delenv("APP_PORT", raising=False)
    free_port = _pick_ephemeral_port()

    resolved = desktop._find_free_port(free_port, retry_seconds=0)
    assert resolved == free_port

    # 确认探测 socket 已关闭，能立刻真正 bind + listen 同一端口
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", resolved))
        s.listen(1)


def test_find_free_port_never_falls_back_to_random_port(monkeypatch):
    monkeypatch.delenv("APP_PORT", raising=False)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = int(occupied.getsockname()[1])

        with pytest.raises(RuntimeError, match=f"固定端口 {busy_port} 已被占用"):
            desktop._find_free_port(busy_port, retry_seconds=0)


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
