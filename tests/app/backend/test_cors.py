"""CORS 配置测试。

验证 CORS 中间件配置存在。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi.testclient import TestClient


def test_cors_configured():
    """测试 CORS 配置存在。"""
    from app.backend.server import create_app

    app = create_app()
    assert app is not None

    # 检查 CORS 中间件
    cors_middleware = None
    for middleware in app.user_middleware:
        if middleware.cls.__name__ == "CORSMiddleware":
            cors_middleware = middleware
            break

    assert cors_middleware is not None, "CORS middleware should be configured"
    # FastAPI/Starlette middleware 不直接暴露 options 属性
    # 只验证 CORS 中间件已添加即可
