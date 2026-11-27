"""工作流触发器 - Webhook 触发。

支持基于 Webhook 的外部触发。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from aiohttp import web


@dataclass
class WebhookTriggerConfig:
    """Webhook 触发器配置。"""
    path: str = "/webhook"  # Webhook 路径
    secret: Optional[str] = None  # 签名密钥
    method: str = "POST"  # 支持的 HTTP 方法
    verify_ssl: bool = True


class WebhookTrigger:
    """Webhook 触发器。"""

    def __init__(self, config: Optional[WebhookTriggerConfig] = None,
                 on_trigger: Optional[Callable] = None):
        self.config = config or WebhookTriggerConfig()
        self.on_trigger = on_trigger
        self._app: Optional[web.Application] = None
        self._runner: Optional[web.AppRunner] = None

    def generate_secret(self) -> str:
        """生成新的签名密钥。"""
        return secrets.token_hex(32)

    def verify_signature(self, payload: bytes, signature: str) -> bool:
        """验证请求签名。"""
        if not self.config.secret:
            return True  # 没有配置密钥时跳过验证
        expected = hmac.new(
            self.config.secret.encode(),
            payload,
            hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def handle_request(self, request: web.Request) -> web.Response:
        """处理 Webhook 请求。"""
        # 验证方法
        if request.method != self.config.method:
            return web.json_response(
                {"error": f"Method not allowed, expected {self.config.method}"},
                status=405
            )

        # 读取负载
        try:
            payload = await request.read()
        except Exception:
            payload = b""

        # 验证签名
        signature = request.headers.get("X-Hub-Signature-256", "")
        if signature:
            signature = signature.replace("sha256=", "")
            if not self.verify_signature(payload, signature):
                return web.json_response(
                    {"error": "Invalid signature"},
                    status=401
                )

        # 解析 JSON
        try:
            data = await request.json() if payload else {}
        except Exception:
            data = {"raw": payload.decode("utf-8", errors="ignore")}

        # 触发回调
        if self.on_trigger:
            try:
                if asyncio.iscoroutinefunction(self.on_trigger):
                    result = await self.on_trigger(data, request)
                else:
                    result = self.on_trigger(data, request)
            except Exception as e:
                return web.json_response(
                    {"error": f"Trigger error: {str(e)}"},
                    status=500
                )
        else:
            result = {"received": True}

        return web.json_response(result)

    def create_app(self) -> web.Application:
        """创建 aiohttp 应用。"""
        self._app = web.Application()
        self._app.router.add_route(
            self.config.method,
            self.config.path,
            self.handle_request
        )
        return self._app

    async def start_server(self, host: str = "0.0.0.0", port: int = 8080) -> None:
        """启动 Webhook 服务器。"""
        if not self._app:
            self.create_app()

        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host, port)
        await site.start()

    async def stop_server(self) -> None:
        """停止 Webhook 服务器。"""
        if self._runner:
            await self._runner.cleanup()

    def get_url(self, base_url: str) -> str:
        """获取 Webhook URL。"""
        return f"{base_url.rstrip('/')}{self.config.path}"

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "path": self.config.path,
            "method": self.config.method,
            "has_secret": bool(self.config.secret),
            "verify_ssl": self.config.verify_ssl,
        }
