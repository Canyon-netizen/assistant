"""验证前端离线构建不依赖外部 CDN，且后端保持 api-only（旧版 /static/vendor 已下线）。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
WEB_APP_DIR = ROOT / "harness" / "apps" / "web"

EXTERNAL_CDN_DOMAINS = (
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
    "fonts.googleapis.com",
)

RETIRED_VENDOR_ASSETS = (
    "/static/vendor/highlight/highlight.min.js",
    "/static/vendor/katex/katex.min.js",
    "/static/vendor/mermaid/mermaid.min.js",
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


def test_nexus_web_entry_uses_local_bundled_assets_without_external_cdn():
    index_html = (WEB_APP_DIR / "index.html").read_text(encoding="utf-8")
    assert '<script type="module" src="/src/main.ts"></script>' in index_html
    assert 'href="/manifest.webmanifest"' in index_html
    for domain in EXTERNAL_CDN_DOMAINS:
        assert domain not in index_html

    katex_plugin = (WEB_APP_DIR / "katex-fonts.ts").read_text(encoding="utf-8")
    vite_config = (WEB_APP_DIR / "vite.config.ts").read_text(encoding="utf-8")
    assert "katexWoff2Fonts" in katex_plugin
    assert "woff2" in katex_plugin
    assert "katexWoff2Fonts()" in vite_config


def test_production_api_root_is_api_only_without_cdn_links(production_client):
    response = production_client.get("/")
    assert response.status_code == 200
    payload = response.json()
    assert payload["service"] == "Nexus Research API"
    assert payload["mode"] == "api-only"
    for domain in EXTERNAL_CDN_DOMAINS:
        assert domain not in response.text


@pytest.mark.parametrize("path", RETIRED_VENDOR_ASSETS)
def test_retired_legacy_vendor_asset_returns_not_found(production_client, path):
    response = production_client.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
