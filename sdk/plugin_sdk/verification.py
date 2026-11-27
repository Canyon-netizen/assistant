"""插件签名验证。

验证插件包的签名。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from pathlib import Path
from typing import Optional

from plugin_sdk.pki import PKI, PKIKeyPair

logger = logging.getLogger(__name__)


class SignatureVerificationError(Exception):
    """签名验证错误。"""
    pass


class SignatureVerifier:
    """签名验证器。"""

    def __init__(self, trusted_public_keys: list = None):
        self.trusted_public_keys = trusted_public_keys or []
        self.pki = PKI()

    def add_trusted_key(self, public_key: str) -> None:
        """添加可信公钥。"""
        if public_key not in self.trusted_public_keys:
            self.trusted_public_keys.append(public_key)

    def verify_package(self, package_path: Path, signature: str) -> bool:
        """验证插件包签名。"""
        if not self.trusted_public_keys:
            logger.warning("没有可信公钥，跳过签名验证")
            return True

        # 读取包内容
        try:
            content = package_path.read_bytes()
        except OSError as e:
            raise SignatureVerificationError(f"无法读取包文件: {e}")

        # 计算哈希
        content_hash = hashlib.sha256(content).hexdigest()

        # 尝试用每个可信公钥验证
        for pub_key in self.trusted_public_keys:
            expected = hmac.new(
                pub_key.encode(),
                content_hash.encode(),
                hashlib.sha256
            ).hexdigest()

            if hmac.compare_digest(expected, signature):
                return True

        return False

    def verify_manifest(self, manifest_content: str, signature: str) -> bool:
        """验证清单签名。"""
        if not self.trusted_public_keys:
            return True

        content_hash = hashlib.sha256(manifest_content.encode()).hexdigest()

        for pub_key in self.trusted_public_keys:
            expected = hmac.new(
                pub_key.encode(),
                content_hash.encode(),
                hashlib.sha256
            ).hexdigest()

            if hmac.compare_digest(expected, signature):
                return True

        return False

    def verify_from_file(self, package_path: Path, sig_path: Path) -> bool:
        """从文件验证签名。"""
        if not sig_path.exists():
            raise SignatureVerificationError("签名文件不存在")

        signature = sig_path.read_text(encoding="utf-8").strip()
        return self.verify_package(package_path, signature)


# 全局实例
signature_verifier = SignatureVerifier()
