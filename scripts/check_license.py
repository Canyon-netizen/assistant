#!/usr/bin/env python3
"""许可证扫描脚本。

扫描项目依赖的许可证，确保合规。
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Set
import logging
logger = logging.getLogger(__name__)


# 许可证映射（简化版）
LICENSE_ALIASES = {
    "mit": "MIT",
    "apache": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "bsd": "BSD",
    "bsd-3-clause": "BSD-3-Clause",
    "gpl": "GPL",
    "gpl-3.0": "GPL-3.0",
    "gplv3": "GPL-3.0",
    "lgpl": "LGPL",
    "agpl": "AGPL-3.0",
    "agpl-3.0": "AGPL-3.0",
    "mpl": "MPL-2.0",
    "mpl-2.0": "MPL-2.0",
    "isc": "ISC",
    "unlicense": "Unlicense",
    "cc0": "CC0-1.0",
    "cc-by": "CC-BY-4.0",
}


def normalize_license(license: str) -> str:
    """标准化许可证名称。"""
    key = license.lower().strip()
    return LICENSE_ALIASES.get(key, license)


# 项目允许的许可证列表
ALLOWED_LICENSES = {
    "MIT", "Apache-2.0", "BSD", "BSD-3-Clause", "ISC",
    "GPL-3.0", "LGPL", "AGPL-3.0", "MPL-2.0",
    "Unlicense", "CC0-1.0", "CC-BY-4.0",
}


def get_installed_packages() -> List[Dict[str, str]]:
    """获取已安装的包列表。"""
    try:
        result = subprocess.run(
            ["pip", "list", "--format=json"],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)
    except Exception as e:
        print(f"Warning: Could not get pip list: {e}", file=sys.stderr)
        return []


def get_package_license(package: str) -> str:
    """获取包的许可证。"""
    try:
        result = subprocess.run(
            ["pip", "show", package],
            capture_output=True,
            text=True,
        )
        for line in result.stdout.split("\n"):
            if line.startswith("License:"):
                return line.split(":", 1)[1].strip()
    except Exception as _exc:
        logger.debug("Ignored error in scripts/check_license.py:78: %s", _exc)
    return "Unknown"


def check_licenses() -> Dict[str, Any]:
    """检查许可证合规性。"""
    packages = get_installed_packages()

    issues: List[Dict[str, str]] = []
    allowed: List[Dict[str, str]] = []
    unknown: List[Dict[str, str]] = []

    for pkg in packages:
        name = pkg["name"]
        version = pkg["version"]
        license_raw = get_package_license(name)
        license_norm = normalize_license(license_raw)

        entry = {"name": name, "version": version, "license": license_raw}

        if license_norm in ALLOWED_LICENSES:
            allowed.append(entry)
        elif license_raw == "Unknown":
            unknown.append(entry)
        else:
            issues.append(entry)

    return {
        "total": len(packages),
        "allowed": allowed,
        "unknown": unknown,
        "issues": issues,
        "compliant": len(issues) == 0,
    }


def main():
    parser = argparse.ArgumentParser(description="扫描项目依赖许可证")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--strict", action="store_true", help="严格模式：禁止未知许可证")
    args = parser.parse_args()

    result = check_licenses()

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["compliant"] else 1

    # 人类可读输出
    print(f"总包数: {result['total']}")
    print(f"合规: {len(result['allowed'])}")

    if result["issues"]:
        print("\n许可证问题:")
        for pkg in result["issues"]:
            print(f"  - {pkg['name']}: {pkg['license']}")

    if result["unknown"] and args.strict:
        print("\n未知许可证 (strict 模式):")
        for pkg in result["unknown"]:
            print(f"  - {pkg['name']}")
        return 1

    return 0 if result["compliant"] else 1


if __name__ == "__main__":
    sys.exit(main())
