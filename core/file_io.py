"""本机小型 JSON 状态的原子替换；失败保留旧文件，凭证文件仅当前用户可读。"""
import json
import os
import uuid
from pathlib import Path


def atomic_json_write(path, value):
    path = Path(path)
    text = json.dumps(value, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # 不用清理失败掩盖原始写入错误。
