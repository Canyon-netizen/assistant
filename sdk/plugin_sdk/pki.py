"""PKI 密钥对生成。

插件签名所需的密钥对生成。
"""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


class PKIKeyPair:
    """PKI 密钥对。"""

    def __init__(self, private_key: str, public_key: str):
        self.private_key = private_key
        self.public_key = public_key

    def to_dict(self) -> Dict[str, str]:
        return {
            "private_key": self.private_key,
            "public_key": self.public_key,
        }


class PKI:
    """PKI 密钥对生成器。"""

    @staticmethod
    def generate_keypair() -> PKIKeyPair:
        """生成 RSA 密钥对。"""
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.hazmat.backends import default_backend

            # 生成私钥
            private_key = rsa.generate_private_key(
                public_exponent=65537,
                key_size=2048,
                backend=default_backend()
            )

            # 私钥
            private_pem = private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption()
            ).decode()

            # 公钥
            public_key = private_key.public_key()
            public_pem = public_key.public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo
            ).decode()

            return PKIKeyPair(private_pem, public_pem)

        except ImportError:
            # 如果 cryptography 不可用，使用伪随机密钥（仅用于开发）
            return PKIKeyPair(
                private_key=secrets.token_hex(32),
                public_key=secrets.token_hex(32),
            )

    @staticmethod
    def save_keypair(keypair: PKIKeyPair, private_path: Path, public_path: Path) -> None:
        """保存密钥对到文件。"""
        private_path.write_text(keypair.private_key, encoding="utf-8")
        public_path.write_text(keypair.public_key, encoding="utf-8")
        # 设置权限
        private_path.chmod(0o600)

    @staticmethod
    def load_keypair(private_path: Path, public_path: Path) -> Optional[PKIKeyPair]:
        """从文件加载密钥对。"""
        if not private_path.exists() or not public_path.exists():
            return None

        try:
            private_key = private_path.read_text(encoding="utf-8")
            public_key = public_path.read_text(encoding="utf-8")
            return PKIKeyPair(private_key, public_key)
        except OSError:
            return None


# 全局实例
pki = PKI()
