"""Tests for agents.bridge.channels — C6 桥接 10 个模块。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import pytest

from agents.bridge.channels import (
    BridgeMessage,
    BridgeTransport,
    DiscordTransport,
    DPRIncrementalSync,
    DPRRealtimeNotifier,
    FeishuCard,
    FeishuCardTransport,
    FeishuFileTransport,
    MessageType,
    MultiBridgeHub,
    RateLimiter,
    SlackTransport,
    TelegramTransport,
    WebhookReceiver,
)


def make_msg(source="test", target="user", content="hi", metadata=None):
    return BridgeMessage(
        id="msg-1", source=source, target=target,
        type=MessageType.TEXT, content=content,
        metadata=metadata or {},
    )


# ────────── C-051 DPR Incremental ──────────


class TestDPRIncremental:
    def test_first_message_is_new(self):
        sync = DPRIncrementalSync()
        assert sync.ingest(make_msg()) is True

    def test_duplicate_message_is_ignored(self):
        sync = DPRIncrementalSync()
        msg = make_msg(content="same")
        sync.ingest(msg)
        assert sync.ingest(msg) is False

    def test_drain_returns_buffer(self):
        sync = DPRIncrementalSync()
        sync.ingest(make_msg(content="a"))
        sync.ingest(make_msg(content="b"))
        drained = sync.drain()
        assert len(drained) == 2
        assert sync.drain() == []  # 二次 drain 为空

    def test_get_stats(self):
        sync = DPRIncrementalSync()
        sync.ingest(make_msg(content="x"))
        stats = sync.get_stats()
        assert stats["seen"] >= 1
        assert stats["buffered"] == 1


# ────────── C-052 DPR Realtime ──────────


class TestDPRRealtime:
    def test_subscribe_returns_id(self):
        n = DPRRealtimeNotifier()
        sub_id = n.subscribe("topic", lambda m: None)
        assert len(sub_id) == 8

    def test_notify_invokes_subscribers(self):
        n = DPRRealtimeNotifier()
        received = []
        n.subscribe("t", lambda m: received.append(m))
        count = n.notify(make_msg())
        assert count == 1
        assert len(received) == 1

    def test_unsubscribe(self):
        n = DPRRealtimeNotifier()
        sub_id = n.subscribe("t", lambda m: None)
        assert n.unsubscribe(sub_id) is True
        assert n.unsubscribe(sub_id) is False

    def test_subscriber_exception_isolated(self):
        n = DPRRealtimeNotifier()
        received = []
        n.subscribe("t", lambda m: 1 / 0)
        n.subscribe("t", lambda m: received.append(m))
        n.notify(make_msg())
        assert len(received) == 1


# ────────── C-053 Feishu Card ──────────


class TestFeishuCard:
    def test_card_to_payload(self):
        card = FeishuCard(title="Hello", elements=[{"tag": "div", "text": {"content": "hi"}}])
        payload = card.to_payload()
        assert payload["msg_type"] == "interactive"
        assert payload["card"]["header"]["title"]["content"] == "Hello"


class TestFeishuCardTransport:
    def test_send_stores_message(self):
        t = FeishuCardTransport()
        msg = make_msg(source="feishu_card")
        assert asyncio.run(t.send(msg)) is True
        assert len(t.get_sent()) == 1


# ────────── C-054 Feishu File ──────────


class TestFeishuFileTransport:
    def test_send_stores_file(self):
        t = FeishuFileTransport()
        msg = BridgeMessage(
            id="1", source="feishu_file", target="u1",
            metadata={"file_data": b"hello"},
        )
        assert asyncio.run(t.send(msg)) is True
        assert t.get_file("u1") == b"hello"

    def test_file_too_large_rejected(self):
        t = FeishuFileTransport(max_file_size=10)
        msg = BridgeMessage(
            id="1", source="feishu_file", target="u1",
            metadata={"file_data": b"x" * 20},
        )
        assert asyncio.run(t.send(msg)) is False


# ────────── C-055 Slack ──────────


class TestSlackTransport:
    def test_send_to_channel(self):
        t = SlackTransport()
        msg = make_msg(source="slack", target="#general")
        asyncio.run(t.send(msg))
        history = t.get_channel_history("#general")
        assert len(history) == 1

    def test_multiple_channels_isolated(self):
        t = SlackTransport()
        asyncio.run(t.send(make_msg(target="#a")))
        asyncio.run(t.send(make_msg(target="#b")))
        assert len(t.get_channel_history("#a")) == 1
        assert len(t.get_channel_history("#b")) == 1


# ────────── C-056 Discord ──────────


class TestDiscordTransport:
    def test_webhook_routing(self):
        t = DiscordTransport()
        msg = make_msg(source="discord", target="ch1", metadata={"webhook": "https://discord/abc"})
        asyncio.run(t.send(msg))
        msgs = t.get_messages("https://discord/abc")
        assert len(msgs) == 1


# ────────── C-057 Telegram ──────────


class TestTelegramTransport:
    def test_send_to_chat(self):
        t = TelegramTransport()
        msg = make_msg(source="telegram", target="12345")
        asyncio.run(t.send(msg))
        assert len(t.get_chat_history("12345")) == 1


# ────────── C-058 Multi-Bridge Concurrent ──────────


class TestMultiBridgeHub:
    def test_empty_hub(self):
        hub = MultiBridgeHub()
        result = asyncio.run(hub.broadcast(make_msg()))
        assert result == {}

    def test_broadcast_to_multiple(self):
        slack = SlackTransport()
        telegram = TelegramTransport()
        hub = MultiBridgeHub([slack, telegram])
        result = asyncio.run(hub.broadcast(make_msg(content="hi")))
        assert result == {"slack": True, "telegram": True}
        assert len(slack.get_channel_history("user")) == 1
        assert len(telegram.get_chat_history("user")) == 1

    def test_one_failure_doesnt_block(self):
        class FailingTransport(BridgeTransport):
            def __init__(self):
                super().__init__()
                self.source = "failing"

            async def send(self, msg):
                raise RuntimeError("boom")

        slack = SlackTransport()
        hub = MultiBridgeHub([FailingTransport(), slack])
        result = asyncio.run(hub.broadcast(make_msg()))
        assert result["failing"] is False
        assert result["slack"] is True


# ────────── C-059 Rate Limit ──────────


class TestRateLimiter:
    def test_initial_burst_available(self):
        rl = RateLimiter(rate=1.0, burst=3)
        for _ in range(3):
            assert rl.acquire() is True
        # 第 4 次应失败(桶空)
        assert rl.acquire() is False

    def test_invalid_rate_raises(self):
        with pytest.raises(ValueError):
            RateLimiter(rate=0)

    def test_cost_above_one(self):
        rl = RateLimiter(rate=1.0, burst=5)
        assert rl.acquire(cost=2.0) is True  # 5 → 3
        assert rl.acquire(cost=2.0) is True  # 3 → 1
        assert rl.acquire(cost=2.0) is False  # 1 < 2

    def test_get_tokens_refills(self):
        rl = RateLimiter(rate=100.0, burst=1)
        rl.acquire()
        # 100/s 速率,稍微等一下应恢复
        import time as _t
        _t.sleep(0.05)
        assert rl.get_tokens() > 0


# ────────── C-060 Webhook ──────────


class TestWebhookReceiver:
    def test_receive_valid_payload(self):
        w = WebhookReceiver(secret="test")
        payload = b'{"event": "push"}'
        msg = w.receive(payload)
        assert msg.type == MessageType.WEBHOOK
        assert "push" in msg.content

    def test_signature_verification_passes(self):
        w = WebhookReceiver(secret="test")
        payload = b'{"event": "push"}'
        sig = hmac.new(b"test", payload, hashlib.sha256).hexdigest()
        msg = w.receive(payload, signature=sig)
        assert msg is not None

    def test_signature_verification_fails(self):
        w = WebhookReceiver(secret="test")
        payload = b'{"event": "push"}'
        with pytest.raises(ValueError):
            w.receive(payload, signature="bad-sig")

    def test_get_received(self):
        w = WebhookReceiver()
        w.receive(b'{"a": 1}')
        w.receive(b'{"b": 2}')
        assert len(w.get_received()) == 2

    def test_invalid_json_handled(self):
        w = WebhookReceiver()
        msg = w.receive(b"not json")
        assert msg.content


class TestIntegrationSmoke:
    def test_full_bridge_pipeline(self):
        """C-058 + C-059 + C-060 完整流程。"""
        slack = SlackTransport()
        telegram = TelegramTransport()
        hub = MultiBridgeHub([slack, telegram])

        rl = RateLimiter(rate=10.0, burst=5)
        webhook = WebhookReceiver(secret="secret")

        async def runner():
            # 1. 接收 webhook
            payload = json.dumps({"alert": "new paper"}).encode()
            sig = hmac.new(b"secret", payload, hashlib.sha256).hexdigest()
            webhook.receive(payload, signature=sig)
            # 2. 限速后广播
            if rl.acquire():
                return await hub.broadcast(make_msg(content="alert"))

        result = asyncio.run(runner())
        assert result == {"slack": True, "telegram": True}