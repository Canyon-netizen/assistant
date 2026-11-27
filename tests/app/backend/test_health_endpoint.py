"""健康检查端点测试。

验证 /health 端点返回 200 + JSON。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    """创建测试客户端。"""
    from app.backend.server import create_app

    app = create_app()
    return TestClient(app)


def test_health_endpoint(client):
    """测试 /health 端点返回 200 + JSON。"""
    response = client.get("/health")

    assert response.status_code == 200, f"Expected 200, got {response.status_code}"

    data = response.json()
    assert "status" in data, "Response should contain 'status'"
    assert data["status"] == "ok", f"Expected status 'ok', got {data['status']}"
    assert "uptime_s" in data, "Response should contain 'uptime_s'"
    assert "version" in data, "Response should contain 'version'"
    assert "modules" in data, "Response should contain 'modules'"
    assert isinstance(data["modules"], list), "modules should be a list"


def test_api_health_endpoint(client):
    """测试 /api/health 端点。"""
    response = client.get("/api/health")

    assert response.status_code == 200, f"Expected 200, got {response.status_code}"

    data = response.json()
    assert "checks" in data, "Response should contain 'checks'"
    assert "summary" in data, "Response should contain 'summary'"
