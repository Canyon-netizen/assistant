#!/usr/bin/env python3
"""scripts/dev/smoke_app.py — 后端烟测：起后端 → 打关键端点 → 报告。

用法：
    # 自己起后端再测
    python3 scripts/dev/smoke_app.py --port 7860

    # 测已经在跑的（打包后的 .app 就用这个）
    python3 scripts/dev/smoke_app.py --port 7860 --no-start

为什么单独写一个：
    打包出问题最常见的表现是「窗口弹出来但是白屏」或「后端根本没起来」，
    而 GUI 模式下这些在终端里看不到（stdout 全被重定向进 app.log）。
    这个脚本把「后端活着吗 / 主页能出吗 / 健康检查说什么」变成可断言的输出。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 必查端点：(路径, 是否必须成功)
ENDPOINTS = [
    ("/", True, "前端主页"),
    ("/health", True, "模块注册健康"),
    ("/api/health", False, "运行环境检查"),
    ("/onboarding/status", False, "引导进度"),
    ("/api/memory/stats", False, "记忆统计"),
    ("/search?q=retrieval", False, "检索"),
]


def wait_for_port(host: str, port: int, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def fetch(url: str, timeout: float = 20.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7860)
    ap.add_argument("--no-start", action="store_true", help="后端已在跑，只检查")
    args = ap.parse_args()

    port = args.port
    proc = None
    base = f"http://127.0.0.1:{port}"

    if not args.no_start:
        env = os.environ.copy()
        env["APP_PORT"] = str(port)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        print(f"==> 启动后端 (port={port}) ...")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.backend.server:app",
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        if not wait_for_port("127.0.0.1", port, timeout=40):
            print("❌ 后端 40s 内没起来。进程输出：")
            if proc.poll() is not None and proc.stdout:
                print(proc.stdout.read()[-4000:])
            else:
                print("  （进程还活着但端口没监听，可能卡在 import）")
            if proc.poll() is None:
                proc.terminate()
            return 2
        print("✅ 后端已就绪\n")

    failures = []
    try:
        print(f"{'端点':<28} {'状态':<6} 说明")
        print("-" * 74)
        for path, required, label in ENDPOINTS:
            status, body = fetch(base + path)
            snippet = " ".join(body[:60].split())
            mark = "✅" if (status == 200 or (not required and status in (200, 404, 503))) else "❌"
            if mark == "❌":
                failures.append(path)
            print(f"{mark} {path:<26} {status:<6} {label} · {snippet[:44]}")

        # /health 单独展开看模块数
        status, body = fetch(base + "/health")
        if status == 200:
            try:
                data = json.loads(body)
                mods = data.get("modules") or data.get("registered_modules") or []
                n = len(mods) if isinstance(mods, (list, dict)) else 0
                print(f"\n==> /health 注册模块数: {n}")
            except ValueError:
                print("\n==> /health 返回的不是 JSON（烟测只确认可达）")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    if failures:
        print(f"\n❌ 失败端点: {failures}")
        return 1
    print("\n✅ 烟测全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
