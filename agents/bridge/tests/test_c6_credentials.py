"""agents.bridge.tests.test_c6_credentials — C6 凭证与 OAuth 测试。"""
import json
import os
import tempfile
import time

import pytest

from agents.bridge import (
    CredentialStore,
    OAuthFlow,
    PlatformCredentials,
    SignatureVerifier,
    TokenResponse,
)


class TestPlatformCredentials:
    """PlatformCredentials 测试。"""

    def test_validate_valid_feishu(self):
        cred = PlatformCredentials(
            platform="feishu",
            client_id="cli_xxx",
            client_secret="secret_xxx",
        )
        assert cred.validate() is True

    def test_validate_valid_with_optional(self):
        cred = PlatformCredentials(
            platform="slack",
            client_id="cli_xxx",
            client_secret="secret_xxx",
            bot_token="xoxb-xxx",
            webhook_url="https://hooks.slack.com/services/xxx",
            scopes=["chat:write", "channels:read"],
        )
        assert cred.validate() is True

    def test_validate_missing_client_id(self):
        cred = PlatformCredentials(
            platform="feishu",
            client_id="",
            client_secret="secret_xxx",
        )
        assert cred.validate() is False

    def test_validate_invalid_platform(self):
        cred = PlatformCredentials(
            platform="invalid",
            client_id="cli_xxx",
            client_secret="secret_xxx",
        )
        assert cred.validate() is False

    def test_validate_invalid_webhook_url(self):
        cred = PlatformCredentials(
            platform="feishu",
            client_id="cli_xxx",
            client_secret="secret_xxx",
            webhook_url="not-a-url",
        )
        assert cred.validate() is False


class TestOAuthFlow:
    """OAuthFlow 测试。"""

    def test_authorize_url_feishu(self):
        flow = OAuthFlow("feishu", "cli_xxx", "secret_xxx", "https://callback.example.com")
        url = flow.authorize_url(state="random_state")
        assert "open.feishu.cn" in url
        assert "cli_xxx" in url
        assert "random_state" in url

    def test_authorize_url_slack(self):
        flow = OAuthFlow("slack", "cli_xxx", "secret_xxx", "https://callback.example.com")
        url = flow.authorize_url()
        assert "slack.com" in url
        assert "chat:write" in url

    def test_authorize_url_no_redirect_uri(self):
        flow = OAuthFlow("discord", "cli_xxx", "secret_xxx")
        with pytest.raises(ValueError):
            flow.authorize_url()

    def test_exchange_code(self):
        flow = OAuthFlow("feishu", "cli_xxx", "secret_xxx")
        resp = flow.exchange_code("auth_code_123")
        assert isinstance(resp, TokenResponse)
        assert resp.access_token.startswith("mock_access_feishu")
        assert resp.refresh_token is not None
        assert resp.expires_at is not None
        assert resp.expires_at > time.time()

    def test_exchange_code_empty(self):
        flow = OAuthFlow("slack", "cli_xxx", "secret_xxx")
        with pytest.raises(ValueError):
            flow.exchange_code("")

    def test_refresh_token(self):
        flow = OAuthFlow("discord", "cli_xxx", "secret_xxx")
        resp = flow.refresh_token("refresh_token_xyz")
        assert isinstance(resp, TokenResponse)
        assert "refreshed" in resp.access_token
        assert resp.refresh_token == "refresh_token_xyz"

    def test_refresh_token_empty(self):
        flow = OAuthFlow("telegram", "cli_xxx", "secret_xxx")
        with pytest.raises(ValueError):
            flow.refresh_token("")

    def test_unsupported_platform(self):
        with pytest.raises(ValueError):
            OAuthFlow("unknown", "cli_xxx", "secret_xxx")


class TestCredentialStore:
    """CredentialStore 测试。"""

    def test_save_and_get(self):
        store = CredentialStore()
        cred = PlatformCredentials(
            platform="feishu",
            client_id="cli_xxx",
            client_secret="secret_xxx",
        )
        store.save(cred)
        retrieved = store.get("feishu")
        assert retrieved is not None
        assert retrieved.platform == "feishu"
        assert retrieved.client_id == "cli_xxx"

    def test_get_nonexistent(self):
        store = CredentialStore()
        assert store.get("unknown") is None

    def test_delete(self):
        store = CredentialStore()
        cred = PlatformCredentials(
            platform="slack",
            client_id="cli_xxx",
            client_secret="secret_xxx",
        )
        store.save(cred)
        assert store.delete("slack") is True
        assert store.get("slack") is None

    def test_delete_nonexistent(self):
        store = CredentialStore()
        assert store.delete("unknown") is False

    def test_list_all(self):
        store = CredentialStore()
        store.save(PlatformCredentials("feishu", "c1", "s1"))
        store.save(PlatformCredentials("slack", "c2", "s2"))
        platforms = store.list_all()
        assert "feishu" in platforms
        assert "slack" in platforms

    def test_save_invalid_credentials(self):
        store = CredentialStore()
        cred = PlatformCredentials(platform="", client_id="", client_secret="")
        with pytest.raises(ValueError):
            store.save(cred)

    def test_persistence(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            temp_path = f.name
        try:
            store = CredentialStore(storage_path=temp_path)
            cred = PlatformCredentials(
                platform="discord",
                client_id="cli_xxx",
                client_secret="secret_xxx",
                bot_token="bot_token",
            )
            store.save(cred)

            # 重新创建 store 验证持久化
            store2 = CredentialStore(storage_path=temp_path)
            retrieved = store2.get("discord")
            assert retrieved is not None
            assert retrieved.bot_token == "bot_token"
        finally:
            os.unlink(temp_path)


class TestSignatureVerifier:
    """SignatureVerifier 测试。"""

    def test_verify_feishu(self):
        timestamp = "1234567890"
        nonce = "random_nonce"
        encrypt_key = "test_encrypt_key"
        # 先计算正确签名
        import hmac
        import hashlib
        message = timestamp + nonce + encrypt_key
        expected_sig = hmac.new(
            encrypt_key.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        # 验证
        assert SignatureVerifier.verify_feishu(timestamp, nonce, expected_sig, encrypt_key) is True
        # 错误签名
        assert SignatureVerifier.verify_feishu(timestamp, nonce, "wrong_sig", encrypt_key) is False

    def test_verify_slack(self):
        timestamp = "1234567890"
        body = '{"text": "hello"}'
        signing_secret = "test_secret"
        # 先计算正确签名
        import hmac
        import hashlib
        base_string = f"v0:{timestamp}:{body}"
        expected_hash = hmac.new(
            signing_secret.encode("utf-8"),
            base_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        computed_sig = f"v0={expected_hash}"
        # 验证
        assert SignatureVerifier.verify_slack(computed_sig, timestamp, body, signing_secret) is True
        # 错误签名
        assert SignatureVerifier.verify_slack("v0=wrong", timestamp, body, signing_secret) is False

    def test_verify_routes_correctly(self):
        # feishu 路由
        import hmac
        import hashlib
        timestamp = "1234567890"
        nonce = "random_nonce"
        encrypt_key = "test_key"
        message = timestamp + nonce + encrypt_key
        sig = hmac.new(
            encrypt_key.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        assert SignatureVerifier.verify(
            "feishu",
            timestamp=timestamp,
            nonce=nonce,
            signature=sig,
            encrypt_key=encrypt_key,
        ) is True

        # slack 路由
        body = '{"text": "test"}'
        secret = "secret"
        base = f"v0:{timestamp}:{body}"
        hash_val = hmac.new(secret.encode(), base.encode(), hashlib.sha256).hexdigest()
        slack_sig = f"v0={hash_val}"
        assert SignatureVerifier.verify(
            "slack",
            signature=slack_sig,
            timestamp=timestamp,
            body=body,
            signing_secret=secret,
        ) is True

    def test_verify_unsupported_platform(self):
        with pytest.raises(ValueError):
            SignatureVerifier.verify("unknown", signature="sig", timestamp="123", body="body", signing_secret="secret")
