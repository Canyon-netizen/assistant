"""Lifespan 钩子测试。

验证应用的 lifespan 启动/关闭 hook。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi.testclient import TestClient


def test_lifespan_startup():
    """测试 lifespan 启动钩子。"""
    from app.backend.server import create_app

    app = create_app()
    assert app is not None

    # 检查是否有 lifespan 上下文管理器
    assert hasattr(app, "router"), "App should have router"
    assert hasattr(app.router, "lifespan_context"), "Router should have lifespan_context"

    # lifespan 应该是一个异步上下文管理器
    lifespan = app.router.lifespan_context
    assert lifespan is not None, "Lifespan should be configured"


def test_lifespan_with_client():
    """测试客户端使用时的 lifespan。"""
    # 使用 TestClient 测试 lifespan
    from app.backend.server import create_app

    app = create_app()

    # TestClient 会触发 lifespan
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
