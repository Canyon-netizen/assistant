"""本机小型 JSON 状态的原子替换；向后兼容导出 core.io_utils.atomic_json_write。"""
import os  # 保留 os 引用以兼容 tests 中对 core.file_io.os.replace 的 monkeypatch。

from core.io_utils import atomic_json_write

__all__ = ["atomic_json_write", "os"]
