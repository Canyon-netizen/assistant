"""路由注册测试。

验证 server.py 注册的路由数量 >= 80。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi.testclient import TestClient


def test_routes_registration():
    """测试路由注册数量 >= 80。"""
    from app.backend.server import create_app

    app = create_app()
    assert app is not None, "FastAPI app should be created"

    # 获取所有路由
    routes = []
    for route in app.routes:
        if hasattr(route, "path") and hasattr(route, "methods"):
            routes.append(route)

    # 打印路由统计
    route_count = len(routes)
    print(f"\n注册路由数: {route_count}")

    # 验证路由数量 >= 80
    assert route_count >= 80, f"Expected >= 80 routes, got {route_count}"
