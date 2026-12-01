"""验证生产应用可以从本机提供离线前端依赖。"""

import pytest
from fastapi.testclient import TestClient


VENDOR_SCRIPTS = (
    "/static/vendor/highlight/highlight.min.js",
    "/static/vendor/katex/katex.min.js",
    "/static/vendor/mermaid/mermaid.min.js",
)
VENDOR_ASSETS = (
    *VENDOR_SCRIPTS,
    "/static/vendor/highlight/github-dark.min.css",
    "/static/vendor/katex/katex.min.css",
    "/static/vendor/katex/fonts/KaTeX_Main-Regular.woff2",
)


@pytest.fixture
def production_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from app.backend.server import create_app

    return TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
    )


def test_index_loads_local_vendor_scripts(production_client):
    response = production_client.get("/")
    assert response.status_code == 200
    for path in VENDOR_SCRIPTS:
        assert path in response.text
    for domain in ("cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com", "fonts.googleapis.com"):
        assert domain not in response.text


@pytest.mark.parametrize("path", VENDOR_ASSETS)
def test_production_app_serves_vendor_asset(production_client, path):
    response = production_client.get(path)
    assert response.status_code == 200
    assert response.content
