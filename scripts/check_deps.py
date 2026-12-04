#!/usr/bin/env python3
"""运行环境自检工具。"""
import argparse
import json
import os
import socket
import sys
from pathlib import Path


def check_data_dir() -> tuple:
    """检查数据目录。"""
    try:
        from app.utils.resources import data_dir
        d = data_dir()
        import shutil
        free = shutil.disk_usage(d).free // (1024 * 1024)
        return ("pass", "data_dir", f"{d} ({free}MB free)")
    except Exception as e:
        return ("fail", "data_dir", str(e))


def check_port(port: int = 7860) -> tuple:
    """检查端口可用性。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return ("pass", "port", f"{port} 可用")
        except OSError:
            return ("warn", "port", f"{port} 被占用（服务可能已在运行）")


def check_python() -> tuple:
    """检查 Python 版本。"""
    v = f"{sys.version_info.major}.{sys.version_info.minor}"
    if sys.version_info >= (3, 10):
        return ("pass", "python", f"{v} (OK)")
    return ("fail", "python", f"{v} < 3.10")


def check_dependencies() -> tuple:
    """检查关键依赖。"""
    missing = []
    for mod in ["fastapi", "pydantic", "sqlite3", "json", "pathlib"]:
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)

    if missing:
        return ("fail", "dependencies", f"缺少: {', '.join(missing)}")
    return ("pass", "dependencies", "OK")


def run() -> dict:
    """运行所有检查。"""
    checks = [check_python, check_data_dir, check_port, check_dependencies]
    results = []
    for fn in checks:
        try:
            results.append(fn())
        except Exception as e:
            results.append(("fail", fn.__name__, str(e)))

    return {
        "python": sys.version.split()[0],
        "results": [{"status": s, "name": n, "detail": d} for s, n, d in results],
        "failures": sum(1 for s, _, _ in results if s == "fail"),
    }


def main():
    parser = argparse.ArgumentParser(description="运行环境自检")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--port", type=int, default=7860, help="检查端口")

    args = parser.parse_args()

    # 动态设置端口检查
    global check_port
    _orig_check_port = check_port
    check_port = lambda p=args.port: _orig_check_port(p)

    report = run()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["results"]:
            print(f"[{item['status']}] {item['name']}: {item['detail']}")
        print(f"\nPython: {report['python']}")

    raise SystemExit(1 if report["failures"] else 0)


if __name__ == "__main__":
    main()
