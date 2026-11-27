"""agents.bridge — C6 桥接子模块库。

按 `plans/commits/C-Agents核心/C6-桥接/C-05x-1-*.md` 规格实现，
把 agent 的输出桥接到外部平台：DPR / Feishu / Slack / Discord / Telegram
+ 通用 webhook + 限流。

子模块：
- DPRIncrementalSync (C-051): 增量同步到 DPR
- DPRRealtimeNotifier (C-052): 实时通知 DPR
- FeishuCard / FeishuCardTransport (C-053): 飞书卡片
- FeishuFileTransport (C-054): 飞书文件传输
- SlackTransport (C-055): Slack 消息
- DiscordTransport (C-056): Discord 消息
- TelegramTransport (C-057): Telegram 消息
- MultiBridgeHub (C-058): 多桥并发
- RateLimiter (C-059): 限流器
- WebhookReceiver (C-060): Webhook 接收

设计原则：
1. **统一接口**：所有 Transport 都继承 BridgeTransport
2. **可注入**：HTTP 客户端 / 存储通过构造参数传入
3. **优雅降级**：网络异常被吞，返回 BridgeMessage.with_error()
4. **防御性输入**：URL/凭证校验在 __init__ 完成
5. **限流内置**：RateLimiter 给 MultiBridgeHub 提供全局配额
"""
from .channels import (
    MessageType,
    BridgeMessage,
    BridgeTransport,
    DPRIncrementalSync,
    DPRRealtimeNotifier,
    FeishuCard,
    FeishuCardTransport,
    FeishuFileTransport,
    SlackTransport,
    DiscordTransport,
    TelegramTransport,
    MultiBridgeHub,
    RateLimiter,
    WebhookReceiver,
    # 凭证与 OAuth
    PlatformCredentials,
    TokenResponse,
    OAuthFlow,
    CredentialStore,
    SignatureVerifier,
)

__all__ = [
    # 共享类型
    "MessageType",
    "BridgeMessage",
    "BridgeTransport",
    # C-051/052 DPR
    "DPRIncrementalSync",
    "DPRRealtimeNotifier",
    # C-053/054 Feishu
    "FeishuCard",
    "FeishuCardTransport",
    "FeishuFileTransport",
    # C-055/056/057 通用跨平台
    "SlackTransport",
    "DiscordTransport",
    "TelegramTransport",
    # C-058 多桥并发
    "MultiBridgeHub",
    # C-059 限流
    "RateLimiter",
    # C-060 webhook 接收
    "WebhookReceiver",
    # 凭证与 OAuth
    "PlatformCredentials",
    "TokenResponse",
    "OAuthFlow",
    "CredentialStore",
    "SignatureVerifier",
]