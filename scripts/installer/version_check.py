"""版本检查脚本（E-035）。"""
from __future__ import annotations

import sys
from typing import NamedTuple

PYPI_URL = "https://pypi.org/pypi/research-assistant/json"
LOCAL_VERSION = "1.0.0"


class VersionCheck(NamedTuple):
    current: str
    latest: str
    is_outdated: bool
    is_critical: bool


def fetch_latest() -> str:
    try:
        import requests  # 延迟 import 以容忍离线

        resp = requests.get(PYPI_URL, timeout=5)
        resp.raise_for_status()
        return resp.json()["info"]["version"]
    except Exception:
        return LOCAL_VERSION


def compare_versions(local: str, remote: str) -> VersionCheck:
    def parse(v: str) -> tuple[int, ...]:
        return tuple(int(p) for p in v.split(".") if p.isdigit())

    lp, rp = parse(local), parse(remote)
    outdated = lp < rp
    critical = len(rp) > len(lp) or (lp[0] if lp else 0) < (rp[0] if rp else 0)
    return VersionCheck(current=local, latest=remote, is_outdated=outdated, is_critical=critical)


def main() -> int:
    latest = fetch_latest()
    check = compare_versions(LOCAL_VERSION, latest)
    print(f"current={check.current} latest={check.latest} outdated={check.is_outdated} critical={check.is_critical}")
    return 1 if check.is_critical else 0


if __name__ == "__main__":
    sys.exit(main())