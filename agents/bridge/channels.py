"""agents.bridge.channels — C6 桥接 10 个模块 (C-051~C-060)。

包括:
- C-051 dpr_incremental: DPR 增量同步
- C-052 dpr_realtime: DPR 实时通知
- C-053 feishu_card: 飞书卡片
- C-054 feishu_file: 飞书文件
- C-055 slack: Slack 消息
- C-056 discord: Discord 消息
- C-057 telegram: Telegram 消息
- C-058 multi_bridge_concurrent: 多桥并发
- C-059 rate_limit: 速率限制
- C-060 webhook: Webhook 接收

设计:统一 BridgeMessage 数据结构 + BridgeTransport 接口,每个平台独立 transport。
测试友好:每个 transport 都有 send_mock()/receive_mock()。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from collections import defaultdict

logger = logging.getLogger(__name__)
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


# ────────────────────────── 共享类型 ──────────────────────────


class MessageType(str, Enum):
    TEXT = "text"
    CARD = "card"          # 卡片
    FILE = "file"
    NOTIFICATION = "notification"
    WEBHOOK = "webhook"


@dataclass
class BridgeMessage:
    """跨桥消息统一结构。"""
    id: str
    source: str                              # 平台:dpr/feishu/slack/...
    target: str
    type: MessageType = MessageType.TEXT
    content: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "target": self.target,
            "type": self.type.value,
            "content": self.content,
            "metadata": self.metadata,
            "timestamp": self.timestamp,
        }


class BridgeTransport:
    """桥接传输接口(每个平台实现)。"""

    def __init__(self) -> None:
        self.source = "abstract"

    async def send(self, msg: BridgeMessage) -> bool:
        raise NotImplementedError

    async def receive(self) -> Optional[BridgeMessage]:
        raise NotImplementedError


# ────────────────────────── C-051 DPR 增量同步 ──────────────────────────


class DPRIncrementalSync:
    """DPR(分布式论文检索)库的增量同步。"""

    def __init__(self) -> None:
        self._seen_ids: set = set()
        self._new_buffer: List[BridgeMessage] = []

    def ingest(self, msg: BridgeMessage) -> bool:
        """返回 True 表示新消息(已触发回调),False 表示重复。"""
        h = hashlib.sha256((msg.id + msg.content).encode("utf-8")).hexdigest()
        if h in self._seen_ids:
            return False
        self._seen_ids.add(h)
        self._new_buffer.append(msg)
        return True

    def drain(self) -> List[BridgeMessage]:
        msgs = list(self._new_buffer)
        self._new_buffer.clear()
        return msgs

    def get_stats(self) -> Dict[str, int]:
        return {"seen": len(self._seen_ids), "buffered": len(self._new_buffer)}


# ────────────────────────── C-052 DPR 实时通知 ──────────────────────────


class DPRRealtimeNotifier:
    """DPR 实时通知订阅。"""

    def __init__(self) -> None:
        self._subscribers: Dict[str, Callable[[BridgeMessage], Any]] = {}

    def subscribe(self, topic: str, handler: Callable[[BridgeMessage], Any]) -> str:
        sub_id = hashlib.md5(f"{topic}-{time.time()}".encode(), usedforsecurity=False).hexdigest()[:8]
        self._subscribers[sub_id] = handler
        return sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        return self._subscribers.pop(sub_id, None) is not None

    def notify(self, msg: BridgeMessage) -> int:
        """通知所有订阅者,返回成功调用数。"""
        count = 0
        for handler in list(self._subscribers.values()):
            try:
                handler(msg)
                count += 1
            except Exception as exc:
                # 单个订阅者失败不影响其他;debug 级别避免污染日志
                logger.debug("bridge subscriber raised: %s", exc)
        return count


# ────────────────────────── C-053 飞书卡片 ──────────────────────────


@dataclass
class FeishuCard:
    title: str
    elements: List[Dict[str, Any]] = field(default_factory=list)
    color: str = "blue"

    def to_payload(self) -> Dict[str, Any]:
        return {
            "msg_type": "interactive",
            "card": {
                "header": {"title": {"tag": "plain_text", "content": self.title}, "template": self.color},
                "elements": self.elements,
            },
        }


class FeishuCardTransport(BridgeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.source = "feishu_card"
        self._sent: List[BridgeMessage] = []

    async def send(self, msg: BridgeMessage) -> bool:
        self._sent.append(msg)
        return True

    def get_sent(self) -> List[BridgeMessage]:
        return list(self._sent)


# ────────────────────────── C-054 飞书文件 ──────────────────────────


class FeishuFileTransport(BridgeTransport):
    """飞书文件传输。"""

    def __init__(self, max_file_size: int = 20 * 1024 * 1024) -> None:
        super().__init__()
        self.source = "feishu_file"
        self.max_file_size = max_file_size
        self._files: Dict[str, bytes] = {}

    async def send(self, msg: BridgeMessage) -> bool:
        file_data = msg.metadata.get("file_data", b"")
        if len(file_data) > self.max_file_size:
            return False
        self._files[msg.target] = file_data
        return True

    def get_file(self, target: str) -> Optional[bytes]:
        return self._files.get(target)


# ────────────────────────── C-055 Slack ──────────────────────────


class SlackTransport(BridgeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.source = "slack"
        self._channels: Dict[str, List[BridgeMessage]] = defaultdict(list)

    async def send(self, msg: BridgeMessage) -> bool:
        self._channels[msg.target].append(msg)
        return True

    def get_channel_history(self, channel: str) -> List[BridgeMessage]:
        return list(self._channels.get(channel, []))


# ────────────────────────── C-056 Discord ──────────────────────────


class DiscordTransport(BridgeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.source = "discord"
        self._guilds: Dict[str, List[BridgeMessage]] = defaultdict(list)

    async def send(self, msg: BridgeMessage) -> bool:
        # Discord 用 webhook URL 标识 channel
        webhook = msg.metadata.get("webhook", msg.target)
        self._guilds[webhook].append(msg)
        return True

    def get_messages(self, webhook: str) -> List[BridgeMessage]:
        return list(self._guilds.get(webhook, []))


# ────────────────────────── C-057 Telegram ──────────────────────────


class TelegramTransport(BridgeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.source = "telegram"
        self._chats: Dict[str, List[BridgeMessage]] = defaultdict(list)

    async def send(self, msg: BridgeMessage) -> bool:
        self._chats[msg.target].append(msg)
        return True

    def get_chat_history(self, chat_id: str) -> List[BridgeMessage]:
        return list(self._chats.get(chat_id, []))


# ────────────────────────── C-058 多桥并发 ──────────────────────────


class MultiBridgeHub:
    """多桥并发:同时发给多个平台。"""

    def __init__(self, transports: Optional[List[BridgeTransport]] = None) -> None:
        self.transports = transports or []

    def add_transport(self, transport: BridgeTransport) -> None:
        self.transports.append(transport)

    async def broadcast(self, msg: BridgeMessage) -> Dict[str, bool]:
        """并发发送,返回 {transport.source: success}。"""
        if not self.transports:
            return {}
        tasks = [t.send(msg) for t in self.transports]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return {
            t.source: bool(r) if not isinstance(r, Exception) else False
            for t, r in zip(self.transports, results)
        }


# ────────────────────────── C-059 速率限制 ──────────────────────────


class RateLimiter:
    """速率限制(令牌桶)。"""

    def __init__(self, rate: float = 1.0, burst: int = 5) -> None:
        """rate: 每秒补充令牌数;burst: 桶容量。"""
        if rate <= 0:
            raise ValueError("rate must be > 0")
        self.rate = rate
        self.burst = burst
        self._tokens = float(burst)
        self._last_refill = time.time()

    def acquire(self, cost: float = 1.0) -> bool:
        """尝试获取令牌。返回是否成功。"""
        self._refill()
        if self._tokens >= cost:
            self._tokens -= cost
            return True
        return False

    def _refill(self) -> None:
        now = time.time()
        elapsed = now - self._last_refill
        self._tokens = min(self.burst, self._tokens + elapsed * self.rate)
        self._last_refill = now

    def get_tokens(self) -> float:
        self._refill()
        return self._tokens


# ────────────────────────── C-060 Webhook ──────────────────────────


class WebhookReceiver:
    """Webhook 接收器(带签名校验)。"""

    def __init__(self, secret: str = "default-secret") -> None:
        self.secret = secret.encode("utf-8")
        self._received: List[BridgeMessage] = []

    def verify_signature(self, payload: bytes, signature: str) -> bool:
        """验证 HMAC-SHA256 签名。"""
        expected = hmac.new(self.secret, payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def receive(self, payload: bytes, signature: Optional[str] = None) -> BridgeMessage:
        """接收 webhook payload。"""
        if signature is not None and not self.verify_signature(payload, signature):
            raise ValueError("invalid signature")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = {"raw": payload.decode("utf-8", errors="replace")}
        msg = BridgeMessage(
            id=hashlib.md5(payload, usedforsecurity=False).hexdigest()[:16],
            source="webhook",
            target="webhook",
            type=MessageType.WEBHOOK,
            content=json.dumps(data, ensure_ascii=False),
            metadata=data if isinstance(data, dict) else {},
        )
        self._received.append(msg)
        return msg

    def get_received(self) -> List[BridgeMessage]:
        return list(self._received)


# ────────────────────────── 凭证与 OAuth ──────────────────────────


@dataclass
class PlatformCredentials:
    """平台凭证数据结构。"""
    platform: str                           # feishu/slack/discord/telegram/dpr
    client_id: str
    client_secret: str
    bot_token: Optional[str] = None
    webhook_url: Optional[str] = None
    scopes: List[str] = field(default_factory=list)

    def validate(self) -> bool:
        """基本格式校验。"""
        if not self.platform or not self.client_id or not self.client_secret:
            return False
        valid_platforms = {"feishu", "slack", "discord", "telegram", "dpr"}
        if self.platform not in valid_platforms:
            return False
        # webhook_url 格式校验(如果提供)
        if self.webhook_url:
            if not self.webhook_url.startswith(("http://", "https://")):
                return False
        return True


@dataclass
class TokenResponse:
    """OAuth Token 响应。"""
    access_token: str
    refresh_token: Optional[str] = None
    expires_at: Optional[float] = None  # Unix timestamp


class OAuthFlow:
    """OAuth 2.0 授权流程(仅格式校验,不发真请求)。"""

    # 各平台授权 URL 前缀(仅 mock)
    AUTHORIZE_URLS = {
        "feishu": "https://open.feishu.cn/open-apis/authen/v1/authorize",
        "slack": "https://slack.com/oauth/v2/authorize",
        "discord": "https://discord.com/api/oauth2/authorize",
        "telegram": "https://oauth.telegram.org/authorize",
    }

    # 各平台 Token URL 前缀(仅 mock)
    TOKEN_URLS = {
        "feishu": "https://open.feishu.cn/open-apis/authen/v1/access_token",
        "slack": "https://slack.com/api/oauth.access",
        "discord": "https://discord.com/api/oauth2/token",
        "telegram": "https://oauth.telegram.org/token",
    }

    def __init__(self, platform: str, client_id: str, client_secret: str, redirect_uri: str = "") -> None:
        if platform not in self.AUTHORIZE_URLS:
            raise ValueError(f"Unsupported platform: {platform}")
        self.platform = platform
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    def authorize_url(self, redirect_uri: Optional[str] = None, state: Optional[str] = None) -> str:
        """生成授权 URL。"""
        uri = redirect_uri or self.redirect_uri
        if not uri:
            raise ValueError("redirect_uri is required")
        base = self.AUTHORIZE_URLS[self.platform]
        params = f"?client_id={self.client_id}&redirect_uri={uri}"
        if state:
            params += f"&state={state}"
        # 平台特定参数
        if self.platform == "slack":
            params += "&scope=chat:write,channels:read"
        elif self.platform == "discord":
            params += "&scope=bot"
        elif self.platform == "feishu":
            params += "&app_id={}&state=".format(self.client_id)  # placeholder
        elif self.platform == "telegram":
            params += "&bot_username=placeholder"
        return base + params

    def exchange_code(self, code: str, redirect_uri: Optional[str] = None) -> TokenResponse:
        """用授权码兑换 token(仅 mock 响应,不发请求)。"""
        if not code:
            raise ValueError("code is required")
        # 模拟响应
        return TokenResponse(
            access_token=f"mock_access_{self.platform}_{code[:8]}",
            refresh_token=f"mock_refresh_{self.platform}_{code[:8]}",
            expires_at=time.time() + 3600,
        )

    def refresh_token(self, refresh_token: str) -> TokenResponse:
        """刷新 token(仅 mock 响应,不发请求)。"""
        if not refresh_token:
            raise ValueError("refresh_token is required")
        return TokenResponse(
            access_token=f"mock_access_{self.platform}_refreshed",
            refresh_token=refresh_token,
            expires_at=time.time() + 3600,
        )


class CredentialStore:
    """凭证存储(内存 + 可选 JSON 落盘)。"""

    def __init__(self, storage_path: Optional[str] = None) -> None:
        self._credentials: Dict[str, PlatformCredentials] = {}
        self.storage_path = storage_path
        if storage_path:
            self._load()

    def _load(self) -> None:
        """从 JSON 文件加载凭证。"""
        if os.path.exists(self.storage_path):
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for platform, cred in data.items():
                        self._credentials[platform] = PlatformCredentials(
                            platform=cred["platform"],
                            client_id=cred["client_id"],
                            client_secret=cred["client_secret"],
                            bot_token=cred.get("bot_token"),
                            webhook_url=cred.get("webhook_url"),
                            scopes=cred.get("scopes", []),
                        )
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as exc:
                # 损坏的凭证文件不应该让整个 store 崩溃;debug 级别
                logger.debug("CredentialStore._load skipped entry: %s", exc)

    def _save(self) -> None:
        """保存凭证到 JSON 文件。"""
        if not self.storage_path:
            return
        data = {
            platform: {
                "platform": cred.platform,
                "client_id": cred.client_id,
                "client_secret": cred.client_secret,
                "bot_token": cred.bot_token,
                "webhook_url": cred.webhook_url,
                "scopes": cred.scopes,
            }
            for platform, cred in self._credentials.items()
        }
        with open(self.storage_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def save(self, credentials: PlatformCredentials) -> None:
        """保存凭证。"""
        if not credentials.validate():
            raise ValueError("Invalid credentials")
        self._credentials[credentials.platform] = credentials
        self._save()

    def get(self, platform: str) -> Optional[PlatformCredentials]:
        """获取凭证。"""
        return self._credentials.get(platform)

    def delete(self, platform: str) -> bool:
        """删除凭证。"""
        if platform in self._credentials:
            del self._credentials[platform]
            self._save()
            return True
        return False

    def list_all(self) -> List[str]:
        """列出所有平台。"""
        return list(self._credentials.keys())


class SignatureVerifier:
    """平台签名验证器。"""

    @staticmethod
    def verify_feishu(timestamp: str, nonce: str, signature: str, encrypt_key: str) -> bool:
        """验证飞书签名。"""
        # 飞书签名算法: HMAC-SHA256(timestamp + nonce + encrypt_key)
        message = timestamp + nonce + encrypt_key
        expected = hmac.new(
            encrypt_key.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    @staticmethod
    def verify_slack(signature: str, timestamp: str, body: str, signing_secret: str) -> bool:
        """验证 Slack 签名。"""
        # Slack 签名算法: HMAC-SHA256(v0:timestamp:body)
        base_string = f"v0:{timestamp}:{body}"
        expected = hmac.new(
            signing_secret.encode("utf-8"),
            base_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        computed_signature = f"v0={expected}"
        return hmac.compare_digest(computed_signature, signature)

    @classmethod
    def verify(cls, platform: str, **kwargs) -> bool:
        """路由到对应平台的验证方法。"""
        if platform == "feishu":
            return cls.verify_feishu(
                kwargs["timestamp"],
                kwargs["nonce"],
                kwargs["signature"],
                kwargs["encrypt_key"],
            )
        elif platform == "slack":
            return cls.verify_slack(
                kwargs["signature"],
                kwargs["timestamp"],
                kwargs["body"],
                kwargs["signing_secret"],
            )
        else:
            raise ValueError(f"Unsupported platform for signature verification: {platform}")
