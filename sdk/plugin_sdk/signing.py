"""插件签名。

插件包签名功能。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from pathlib import Path
from typing import Any, Optional

from plugin_sdk.pki import PKI, PKIKeyPair

logger = logging.getLogger(__name__)


class PluginSigner:
    """插件签名器。"""

    def __init__(self, keypair: Optional[PKIKeyPair] = None):
        self.keypair = keypair
        self.pki = PKI()

    def sign_package(self, package_path: Path) -> str:
        """对插件包进行签名。"""
        if not self.keypair:
            # 生成临时密钥对
            self.keypair = self.pki.generate_keypair()

        # 读取包内容
        content = package_path.read_bytes()

        # 计算哈希
        content_hash = hashlib.sha256(content).hexdigest()

        # 使用 HMAC 签名（简化实现）
        signature = hmac.new(
            self.keypair.private_key.encode(),
            content_hash.encode(),
            hashlib.sha256
        ).hexdigest()

        return signature

    def sign_manifest(self, manifest_content: str) -> str:
        """签名清单文件。"""
        if not self.keypair:
            self.keypair = self.pki.generate_keypair()

        content_hash = hashlib.sha256(manifest_content.encode()).hexdigest()
        signature = hmac.new(
            self.keypair.private_key.encode(),
            content_hash.encode(),
            hashlib.sha256
        ).hexdigest()

        return signature

    def create_signed_package(self, source_dir: Path, output_path: Path) -> Path:
        """创建已签名的插件包。"""
        import shutil
        import zipfile

        # 创建 ZIP 包
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for file in source_dir.rglob("*"):
                if file.is_file():
                    zf.write(file, file.relative_to(source_dir))

        # 对包进行签名
        signature = self.sign_package(output_path)

        # 将签名写入元数据文件
        sig_path = output_path.with_suffix(".sig")
        sig_path.write_text(signature, encoding="utf-8")

        return output_path


# 全局实例
plugin_signer = PluginSigner()
