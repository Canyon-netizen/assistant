#!/usr/bin/env python3
"""灰度发布脚本：按比例分阶段开启新版本，支持 canary 阶段、健康检查、自动回滚。"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = Path.home() / ".assistant" / "gray_release_state.json"

# 灰度阶段配置
STAGES = [
    {"name": "canary", "percentage": 5, "duration": 300},   # 5% 流量，持续 5 分钟
    {"name": "small", "percentage": 25, "duration": 600},   # 25% 流量，持续 10 分钟
    {"name": "medium", "percentage": 50, "duration": 900},  # 50% 流量，持续 15 分钟
    {"name": "full", "percentage": 100, "duration": 0},     # 100% 流量
]

DEFAULT_HEALTH_URL = "http://localhost:7860/health"


def load_state() -> dict:
    """加载灰度发布状态。"""
    if not STATE_FILE.exists():
        return {
            "version": "unknown",
            "current_stage": -1,
            "started_at": None,
            "history": [],
        }
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, IOError):
        return {
            "version": "unknown",
            "current_stage": -1,
            "started_at": None,
            "history": [],
        }


def save_state(state: dict) -> None:
    """保存灰度发布状态。"""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(state, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )


def check_health(url: str = DEFAULT_HEALTH_URL, timeout: int = 5) -> bool:
    """健康检查：HTTP GET 请求。"""
    try:
        req = Request(url, method="GET")
        with urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except (URLError, ValueError, OSError):
        return False


def wait_for_health(url: str = DEFAULT_HEALTH_URL, timeout: int = 60) -> bool:
    """等待服务健康（最多 timeout 秒）。"""
    start = time.time()
    while time.time() - start < timeout:
        if check_health(url):
            return True
        time.sleep(2)
    return False


def rollback_to_previous(state: dict) -> dict:
    """回滚到上一阶段。"""
    if state["current_stage"] > 0:
        state["current_stage"] -= 1
        state["history"].append({
            "action": "rollback",
            "from_stage": state["current_stage"] + 1,
            "to_stage": state["current_stage"],
            "timestamp": time.time(),
        })
    return state


def start_new_release(version: str) -> dict:
    """开始新的灰度发布。"""
    state = {
        "version": version,
        "current_stage": 0,
        "started_at": time.time(),
        "history": [{"action": "start", "version": version, "timestamp": time.time()}],
    }
    save_state(state)
    print(f"Started gray release of {version}")
    print(f"Stage 0: {STAGES[0]['name']} ({STAGES[0]['percentage']}%)")
    return state


def advance_stage(state: dict, health_url: str | None = None) -> dict:
    """推进到下一阶段。"""
    current = state["current_stage"]
    if current >= len(STAGES) - 1:
        print("Already at full rollout")
        return state

    # 健康检查
    if health_url:
        print(f"Checking health at {health_url}...")
        if not wait_for_health(health_url, timeout=30):
            print("Health check failed! Rolling back...")
            return rollback_to_previous(state)

    state["current_stage"] += 1
    stage = STAGES[state["current_stage"]]
    state["history"].append({
        "action": "advance",
        "from_stage": current,
        "to_stage": state["current_stage"],
        "stage_name": stage["name"],
        "percentage": stage["percentage"],
        "timestamp": time.time(),
    })
    save_state(state)
    print(f"Advanced to stage {state['current_stage']}: {stage['name']} ({stage['percentage']}%)")
    return state


def status(state: dict) -> None:
    """显示当前状态。"""
    current = state["current_stage"]
    if current < 0:
        print("No active gray release")
        return

    stage = STAGES[current] if current < len(STAGES) else STAGES[-1]
    print(f"Version: {state['version']}")
    print(f"Stage: {current}/{len(STAGES)-1} ({stage['name']})")
    print(f"Percentage: {stage['percentage']}%")
    if state.get("started_at"):
        import time as time_module
        elapsed = int(time_module.time() - state["started_at"])
        print(f"Running for: {elapsed}s")


def main() -> int:
    parser = argparse.ArgumentParser(description="灰度发布管理")
    parser.add_argument("--version", help="新版本号（开始新发布时必填）")
    parser.add_argument("--advance", action="store_true", help="推进到下一阶段")
    parser.add_argument("--rollback", action="store_true", help="回滚到上一阶段")
    parser.add_argument("--status", action="store_true", help="查看当前状态")
    parser.add_argument("--health-url", default=DEFAULT_HEALTH_URL, help="健康检查 URL")
    parser.add_argument("--no-health-check", action="store_true", help="跳过健康检查")
    args = parser.parse_args()

    state = load_state()

    if args.status:
        status(state)
        return 0

    if args.version:
        state = start_new_release(args.version)
        return 0

    if args.advance:
        health_url = None if args.no_health_check else args.health_url
        state = advance_stage(state, health_url)
        save_state(state)
        return 0

    if args.rollback:
        state = rollback_to_previous(state)
        save_state(state)
        print(f"Rolled back to stage {state['current_stage']}")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
