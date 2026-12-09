"""Tests for app.app --backend-only / --port headless backend mode."""
from __future__ import annotations

import os
from unittest import mock

import app.app as app_entry


def test_main_dev_backend_only_respects_port_flag(monkeypatch):
    fake_proc = mock.MagicMock()
    fake_proc.wait.return_value = 0
    monkeypatch.setattr(app_entry, "is_frozen", lambda: False)
    monkeypatch.setattr(app_entry, "_start_backend", mock.MagicMock(return_value=fake_proc))
    monkeypatch.setattr(app_entry, "_wait_for_port", lambda host, port: True)

    rc = app_entry.main_dev(["--backend-only", "--port", "17865"])
    assert rc == 0
    app_entry._start_backend.assert_called_once_with(17865)


def test_main_dev_backend_only_frozen_mode(monkeypatch):
    import sys
    called = []
    monkeypatch.setattr(app_entry, "is_frozen", lambda: True)
    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.setattr(sys, "argv", ["Nexus", "--backend-only", "--port=17866"])
    import app.backend.server as server_mod
    monkeypatch.setattr(server_mod, "main", lambda: called.append((os.environ.get("APP_PORT"), list(sys.argv))))

    rc = app_entry.main_dev(["--backend-only", "--port=17866"])
    assert rc == 0
    assert called == [("17866", ["Nexus", "--port", "17866"])]


def test_main_mcp_server_forwards_args(monkeypatch):
    captured = []
    import mcp_server.server as mcp_mod
    monkeypatch.setattr(mcp_mod, "serve", lambda argv=None: captured.append(list(argv or [])))

    rc = app_entry.main_mcp_server(["--mcp-server", "--host", "127.0.0.1", "--port", "18765"])
    assert rc == 0
    assert captured == [["--host", "127.0.0.1", "--port", "18765"]]
