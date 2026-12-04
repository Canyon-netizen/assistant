#!/usr/bin/env python3
"""CI 轻量密钥泄露扫描（只扫受 Git 跟踪的非测试源码，避免硬编码凭证入库）。"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = (
    ("GitHub Token", re.compile(r"\b(?:gh[ophus]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("OpenAI/API Key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)
SKIP_PREFIXES = ("tests/", "app/frontend/tests/", "app/frontend/vendor/", "docs/", "benchmarks/")
SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".pdf", ".woff", ".woff2", ".ttf", ".db", ".sqlite", ".dmg", ".zip")


def scan_text(text: str, rel_path: str) -> list[str]:
    findings = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if "ci-secret-allow" in line:
            continue
        for label, pattern in PATTERNS:
            if pattern.search(line):
                findings.append(f"{rel_path}:{lineno}: 疑似泄露 {label}")
    return findings


def tracked_files(root: Path = ROOT) -> list[str]:
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [item.decode("utf-8", errors="ignore") for item in proc.stdout.split(b"\0") if item]


def main(root: Path = ROOT) -> int:
    hits: list[str] = []
    for rel in tracked_files(root):
        if rel.startswith(SKIP_PREFIXES) or rel.endswith(SKIP_SUFFIXES) or "/tests/" in rel:
            continue
        path = root / rel
        if not path.is_file() or path.stat().st_size > 1_000_000:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hits.extend(scan_text(content, rel))
    if hits:
        print("发现疑似敏感凭证，请清理后再提交：")
        for hit in hits[:30]:
            print(f"  - {hit}")
        return 1
    print("Secret scan passed (0 findings).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
