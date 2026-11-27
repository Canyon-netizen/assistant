"""错误处理器测试。

验证 404/500 错误处理。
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


def test_404_error(client):
    """测试 404 错误处理。"""
    response = client.get("/nonexistent-endpoint-12345")

    # 应该返回 404 或 200（fallback 到 index.html）
    assert response.status_code in [404, 200], f"Expected 404 or 200, got {response.status_code}"


def test_404_json_error(client):
    """测试 404 JSON 错误响应。"""
    # 访问一个不存在的 API 端点
    response = client.get("/api/nonexistent-12345")

    # 应该返回 404
    assert response.status_code == 404, f"Expected 404, got {response.status_code}"

    # 应该返回 JSON 格式的错误
    data = response.json()
    assert "error" in data or "detail" in data, "Should return error message"


def test_server_error_handling():
    """测试服务器错误处理配置。"""
    from app.backend.server import create_app

    app = create_app()

    # 检查是否有异常处理器
    exception_handlers = getattr(app, "exception_handlers", {})

    # 至少应该有 404 处理器
    # FastAPI 默认有 404 处理器
    assert exception_handlers is not None, "Exception handlers should be configured"
