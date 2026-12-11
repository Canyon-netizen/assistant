"""Protect the boundary between the old DOM probe and the current API server.

Current browser coverage belongs to the built Nexus Workbench in
harness/apps/web/tests/nexus-paper-stats.e2e.ts and nexus-paper-search.e2e.ts.
"""
from email.message import Message
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.backend.server import create_app
from scripts.probes import probe_ui_visual


def test_api_only_backend_is_rejected_before_browser_start(monkeypatch, tmp_path):
    client = TestClient(create_app())
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["mode"] == "api-only"
    requests = []

    def open_root(request, *, timeout):
        requests.append(request.full_url)
        payload = BytesIO(response.content)
        payload.headers = Message()
        payload.headers["Content-Type"] = response.headers["content-type"]
        return payload

    def unexpected_browser(*_args):
        pytest.fail("The visual probe started a browser against the API server")

    monkeypatch.setattr(probe_ui_visual.urllib.request, "urlopen", open_root)
    monkeypatch.setattr(probe_ui_visual, "find_chromium", lambda: (Path("fixture-chromium"), "test"))
    monkeypatch.setattr(probe_ui_visual, "_Browser", unexpected_browser)

    with pytest.raises(SystemExit, match=r"API-only.*nexus-paper-stats[.]e2e[.]ts"):
        probe_ui_visual.main(["--base-url", "http://127.0.0.1:7860", "--out-dir", str(tmp_path / "visual")])

    assert requests == ["http://127.0.0.1:7860/"]
    assert not (tmp_path / "visual").exists()
