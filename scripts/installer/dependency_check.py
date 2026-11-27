"""依赖检查脚本（E-039）。"""
from __future__ import annotations

import importlib
import shutil
import sys
from dataclasses import dataclass, field

REQUIRED: list[tuple[str, str]] = [
    ("python3", "3.9"),
    ("ollama", "any"),
]

PYTHON_DEPS: list[str] = [
    "fastapi",
    "pydantic",
    "requests",
    "yaml",
    "pytest",
]


@dataclass
class CheckResult:
    ok: bool = True
    missing: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def check_command(cmd: str, min_version: str = "any") -> bool:
    return shutil.which(cmd) is not None


def check_python_dep(module: str) -> bool:
    try:
        importlib.import_module(module)
        return True
    except ImportError:
        return False


def main() -> int:
    result = CheckResult()
    for cmd, _ in REQUIRED:
        if not check_command(cmd):
            result.missing.append(f"command:{cmd}")
            result.ok = False

    for mod in PYTHON_DEPS:
        if not check_python_dep(mod):
            result.missing.append(f"python:{mod}")
            result.ok = False

    if result.ok:
        print("all dependencies OK")
        return 0
    print(f"MISSING: {result.missing}")
    return 1


if __name__ == "__main__":
    sys.exit(main())