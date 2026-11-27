#!/usr/bin/env python3
"""版本检查工具。"""
from __future__ import annotations
import argparse
import re
import sys
from functools import total_ordering
from pathlib import Path
from typing import Dict, Optional, Tuple


@total_ordering
class Version:
    """语义化版本比较，兼容 PEP 440 风格的 pre-release。"""
    _PRE_ORDER = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "rc": 3, "": 4}

    _PATTERN = re.compile(
        r"^v?(\d+)\.(\d+)(?:\.(\d+))?"
        r"(?:[-.]?(dev|alpha|a|beta|b|rc)\.?(\d+)?)?"
    )

    def __init__(self, major: int, minor: int, patch: int, pre: str = "", pre_num: int = 0):
        self.major = major
        self.minor = minor
        self.patch = patch
        self.pre = pre
        self.pre_num = pre_num

    @classmethod
    def parse(cls, text: str) -> "Version":
        m = cls._PATTERN.match(text.strip())
        if not m:
            raise ValueError(f"invalid version: {text!r}")
        major, minor, patch, pre, pre_num = m.groups()
        return cls(int(major), int(minor), int(patch or 0),
                   (pre or "").lower(), int(pre_num or 0))

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{self.pre}{self.pre_num}" if self.pre else base

    def _key(self) -> tuple:
        return (self.major, self.minor, self.patch,
                self._PRE_ORDER.get(self.pre, 0), self.pre_num)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Version) and self._key() == other._key()

    def __lt__(self, other: "Version") -> bool:
        return self._key() < other._key()


def check_update(current: str, timeout: int = 5) -> Optional[Dict]:
    """检查更新。"""
    try:
        import urllib.request
        url = "https://get.assistant.dev/latest.txt"
        req = urllib.request.Request(url, headers={"User-Agent": "Assistant-Version-Check"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            latest = resp.read().decode().strip()
    except Exception:
        return None

    try:
        cur = Version.parse(current)
        new = Version.parse(latest)
    except ValueError:
        return None

    if new <= cur:
        return None

    return {
        "current": str(cur),
        "latest": str(new),
        "notes_url": f"https://assistant.dev/changelog#{new}",
        "download_url": "https://get.assistant.dev",
        "is_major": new.major > cur.major,
    }


def main():
    parser = argparse.ArgumentParser(description="版本检查工具")
    parser.add_argument("--current", required=True, help="当前版本")
    parser.add_argument("--check", action="store_true", help="检查更新")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--timeout", type=int, default=5, help="网络超时秒数")

    args = parser.parse_args()

    try:
        v = Version.parse(args.current)
        if args.json:
            import json
            print(json.dumps({"version": str(v), "major": v.major, "minor": v.minor, "patch": v.patch}))
        else:
            print(f"当前版本: {v}")

        if args.check:
            result = check_update(args.current, args.timeout)
            if result:
                print(f"有新版本: {result['current']} -> {result['latest']}")
                print(f"下载: {result['download_url']}")
                if result["is_major"]:
                    print("注意: 这是重大版本更新")
            else:
                print("已是最新版本")

    except ValueError as e:
        print(f"版本解析错误: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
