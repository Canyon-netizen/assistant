"""安装日志工具（E-038）。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any


def _default_log_path() -> Path:
    return Path.home() / ".local" / "share" / "research-assistant" / "install.log"


# 模块级 LOG_FILE 可被测试 monkeypatch
LOG_FILE: Path = _default_log_path()


def _get_log_file() -> Path:
    return LOG_FILE


def append_event(event: str, data: dict[str, Any] | None = None) -> None:
    log_file = _get_log_file()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.time(), "event": event, "data": data or {}}
    with log_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def tail(n: int = 50) -> list[dict[str, Any]]:
    log_file = _get_log_file()
    if not log_file.exists():
        return []
    return [json.loads(line) for line in log_file.read_text().splitlines()[-n:]]


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "tail":
        for entry in tail():
            print(f"[{entry['ts']:.0f}] {entry['event']}: {entry['data']}")
        return 0
    append_event("manual_event", {"by": "cli"})
    print(f"logged to {LOG_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())