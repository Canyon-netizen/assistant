"""GPU 空转采样状态与手机端状态摘要。"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass

from core.gpu_antiban import (
    FAST_GPU_CAP, SSH_ALIAS, ZERO_UTIL_MEMORY_MIB, ZERO_UTIL_THRESHOLD, is_free_gpu, sanitize_process_name, strip_ansi,
)

WATCHDOG_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 60,
    "consecutive_checks": 2,
    "cooldown_seconds": 900,
    "notify_recovery": True,
    "include_unknown_owner": False,
    "aliases": [],
}
WATCHDOG_BOUNDS = {
    "interval_seconds": (30, 3600),
    "consecutive_checks": (1, 10),
    "cooldown_seconds": (60, 86400),
}
_MAX_COOLDOWNS = 4096


def normalize_watchdog_config(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    config = {**WATCHDOG_DEFAULTS, "aliases": []}
    for key in ("enabled", "notify_recovery", "include_unknown_owner"):
        if type(raw.get(key)) is bool:
            config[key] = raw[key]
    for key, (minimum, maximum) in WATCHDOG_BOUNDS.items():
        if type(raw.get(key)) is int:
            config[key] = min(max(raw[key], minimum), maximum)
    seen = set()
    if isinstance(raw.get("aliases"), list):
        for alias in raw["aliases"]:
            if isinstance(alias, str) and SSH_ALIAS.fullmatch(alias) and alias.casefold() not in seen:
                seen.add(alias.casefold())
                config["aliases"].append(alias)
    return config


@dataclass
class _IdleGpu:
    node_alias: str
    gpu_index: int | None
    gpu_name: str
    first_seen_at: float
    last_seen_at: float
    streak: int = 1
    notified: bool = False
    last_notified_at: float | None = None
    last_pids: tuple[int, ...] = ()
    telemetry_degraded: bool = False
    pending_event_id: str | None = None
    retry_at: float | None = None


def _card_name(gpu: dict) -> str:
    name = strip_ansi(str(gpu.get("name") or ""))
    return "".join(char for char in name if char.isprintable()).strip()[:64] or "型号未知"


def _value(data: dict, key: str, unit: str = "") -> str:
    value = data.get(key)
    return "未知" if value is None else f"{value:g}{unit}"


def _gpu_metrics(gpu: dict) -> str:
    return (f"利用率 {_value(gpu, 'utilization_gpu', '%')} · "
            f"显存 {_value(gpu, 'memory_used_mib', ' MiB')}"
            f"/{_value(gpu, 'memory_total_mib', ' MiB')}")


def _gpu_label(gpu: dict) -> str:
    index = gpu.get("index")
    return f"GPU #{index if index is not None else '?'} {_card_name(gpu)}"


def _alert_event(
    uuid: str, item: _IdleGpu, gpu: dict, pids: tuple[int, ...], apps: dict[int, str], now: float,
) -> dict:
    duration = max(0, int(now - item.first_seen_at))
    processes = "、".join(f"{pid} {sanitize_process_name(apps.get(pid) or '')}".rstrip() for pid in pids[:8])
    if len(pids) > 8:
        processes += f" 等 {len(pids)} 个"
    action = ("检查日志是否卡死，确认本人任务无进度后立即执行 kill <pid> 释放显存。"
              if pids else "请先确认进程归属并检查日志，确认本人任务无进度后释放显存。")
    location = f"{item.node_alias} · {_gpu_label(gpu)}"
    return {
        "kind": "alert", "severity": "critical", "gpu_uuid": uuid, "node_alias": item.node_alias,
        "title": f"🚨 GPU 持续空转 · {item.node_alias}",
        "body": (f"{location}\n{_gpu_metrics(gpu)} · 温度 {_value(gpu, 'temperature_gpu', '°C')}\n"
                 f"本人 PID {processes or '未知'}\n已持续 {duration} 秒（连续命中 {item.streak} 次）\n{action}"),
        "pids": list(pids), "memory_used_mib": gpu.get("memory_used_mib"),
        "utilization_gpu": gpu.get("utilization_gpu"), "consecutive_hits": item.streak,
        "duration_seconds": duration,
    }


class GpuIdleWatchdogTracker:
    def __init__(self, config: dict | None = None):
        self.config = normalize_watchdog_config(config)
        self._items: dict[str, _IdleGpu] = {}
        self.cooldown_by_task: dict[tuple[str, frozenset[int]], float] = {}
        self._event_sequence = 0

    def _event_id(self, now: float) -> str:
        self._event_sequence += 1
        return f"{now:.9f}:{self._event_sequence}"

    def record_delivery(self, event: dict, *, delivered: bool, now: float) -> None:
        # 恢复事件生成时已清除活跃项，只尝试发一次，保留独立冷却。
        if event["kind"] != "alert":
            return
        uuid = event["gpu_uuid"].casefold()
        item = self._items.get(uuid)
        if item is None or item.pending_event_id != event["event_id"]:
            return
        item.pending_event_id = None
        if not delivered:
            retry_delay = min(self.config["cooldown_seconds"], max(self.config["interval_seconds"], 120))
            item.retry_at = now + retry_delay
            return
        item.notified, item.last_notified_at, item.retry_at = True, now, None
        task = (uuid, frozenset(event["pids"]))
        self.cooldown_by_task.pop(task, None)
        self.cooldown_by_task[task] = now
        if len(self.cooldown_by_task) > _MAX_COOLDOWNS:
            del self.cooldown_by_task[next(iter(self.cooldown_by_task))]

    def evaluate_snapshot(self, overview: dict, *, now: float) -> list[dict]:
        max_age = max(3600, self.config["interval_seconds"] * 10)
        self._items = {key: item for key, item in self._items.items() if now - item.last_seen_at <= max_age}
        cooldown = self.config["cooldown_seconds"]
        self.cooldown_by_task = {task: sent_at for task, sent_at in self.cooldown_by_task.items()
                                 if now - sent_at < cooldown}
        events = []
        checked_nodes, hits = {}, set()
        for node in overview.get("nodes", []):
            if node.get("status") != "ok":
                continue
            alias = node["node_alias"]
            cards = {gpu["uuid"].casefold(): gpu for gpu in node.get("gpus", [])}
            own_pids = set(node.get("own_pids", []))
            unknown_pids = set(node.get("unknown_owner_pids", [])) if node.get("owner_complete") is False else set()
            own_apps, unknown_cards = {}, set()
            for app in node.get("apps", []):
                key = app["gpu_uuid"].casefold()
                if app.get("is_own") is True or app["pid"] in own_pids:
                    own_apps.setdefault(key, {})[app["pid"]] = app.get("process_name", "")
                elif app["pid"] in unknown_pids:
                    unknown_cards.add(key)
            missing_metrics = {uuid for uuid, gpu in cards.items()
                               if gpu.get("utilization_gpu") is None or gpu.get("memory_used_mib") is None}
            checked_nodes[alias.casefold()] = (cards, own_apps, unknown_cards, missing_metrics, unknown_pids,
                                               "apps" in node)
            for alert in node.get("zero_util_alerts", []):
                own = alert.get("involves_own") is True
                if not (own or (self.config["include_unknown_owner"] and alert.get("owner_unknown") is True)):
                    continue
                uuid = alert.get("gpu_uuid", "").casefold()
                if not uuid or uuid in hits:
                    continue
                if uuid in missing_metrics:
                    continue
                gpu = cards.get(uuid) or {"index": alert.get("gpu_index"), "name": alert.get("gpu_name"), **alert}
                apps = own_apps.get(uuid, {})
                # 实际探查提供归属信息。仅有告警的精简快照用已标为本人的 PID。
                if own and "own_pids" not in node and "apps" not in node:
                    own_pids_for_gpu = set(alert.get("pids", []))
                else:
                    own_pids_for_gpu = set(apps) | (own_pids & set(alert.get("pids", [])))
                pids = tuple(sorted(pid for pid in own_pids_for_gpu if type(pid) is int and pid > 0))
                item = self._items.get(uuid)
                if (item is not None and item.last_pids
                        and (unknown_pids.intersection(item.last_pids) or (not pids and uuid in unknown_cards))):
                    continue
                hits.add(uuid)
                if item is None:
                    item = self._items[uuid] = _IdleGpu(alias, gpu.get("index"), _card_name(gpu), now, now)
                elif item.last_pids and pids and set(item.last_pids).isdisjoint(pids):
                    item = self._items[uuid] = _IdleGpu(alias, gpu.get("index"), _card_name(gpu), now, now)
                else:
                    item.streak += 1
                item.last_seen_at, item.last_pids = now, pids
                item.node_alias, item.gpu_index, item.gpu_name = alias, gpu.get("index"), _card_name(gpu)
                item.telemetry_degraded = False
                sent_at = self.cooldown_by_task.get((uuid, frozenset(pids)))
                if (item.streak >= self.config["consecutive_checks"]
                        and (sent_at is None or now - sent_at >= cooldown)
                        and (item.last_notified_at is None or now - item.last_notified_at >= cooldown)
                        and (item.retry_at is None or now >= item.retry_at)):
                    item.pending_event_id = self._event_id(now)
                    events.append({**_alert_event(uuid, item, gpu, pids, apps, now), "event_id": item.pending_event_id})

        for uuid, item in list(self._items.items()):
            if uuid in hits or item.node_alias.casefold() not in checked_nodes:
                continue
            cards, own_apps, unknown_cards, missing_metrics, unknown_pids, apps_known = checked_nodes[item.node_alias.casefold()]
            card = cards.get(uuid)
            if card is not None:
                if uuid in missing_metrics or uuid in unknown_cards or unknown_pids.intersection(item.last_pids):
                    item.telemetry_degraded = True
                    continue
                idle = card["utilization_gpu"] < ZERO_UTIL_THRESHOLD and card["memory_used_mib"] > ZERO_UTIL_MEMORY_MIB
                if idle and (uuid in own_apps or not apps_known):
                    item.telemetry_degraded = True
                    continue
            del self._items[uuid]
            if item.notified and self.config["notify_recovery"]:
                events.append({
                    "event_id": self._event_id(now), "pids": list(item.last_pids),
                    "kind": "recovery", "severity": "recovery", "gpu_uuid": uuid, "node_alias": item.node_alias,
                    "title": f"✅ GPU 空转告警已解除 · {item.node_alias}",
                    "body": f"{item.node_alias} · {_gpu_label({'index': item.gpu_index, 'name': item.gpu_name})}"
                            " 已不再触发空转告警。",
                })
        return events

    def snapshot_state(self) -> dict:
        return {
            "tracked_idle_count": len(self._items),
            "active_alert_uuids": sorted(uuid for uuid, item in self._items.items() if item.notified),
            "telemetry_degraded": any(item.telemetry_degraded for item in self._items.values()),
            "tracked_items": [{"gpu_uuid": uuid, **asdict(item)} for uuid, item in self._items.items()],
        }


def _report_lines(lines: list[str]) -> str:
    output = "\n".join(lines)
    return output if len(output) <= 700 else output[:699] + "…"


def _disk_line(alias: str, disk: dict) -> str:
    return f"{alias} {str(disk['mount'])[:48]} {_value(disk, 'used_percent', '%')}"


def format_gpu_status_report(overview: dict, *, requested_alias: str = "") -> str:
    nodes = overview.get("nodes", [])
    if requested_alias:
        node = next((item for item in nodes if item["node_alias"].casefold() == requested_alias.casefold()), {})
        status = node.get("status", overview.get("status"))
        if status != "ok" or not node:
            reason = {
                "banned": "节点处于封禁期，已跳过 SSH。",
                "unregistered": "节点未登记，请先在 GPU 面板保存节点。",
                "unverified": "无法核实目标与封禁节点的关系，已跳过 SSH。",
            }.get(status, node.get("error") or "节点状态暂不可用，请稍后重试。")
            return _report_lines([f"{requested_alias} · {reason}"])
        host = node.get("host_metrics") or {}
        memory, cpu = host.get("memory") or {}, host.get("cpu") or {}
        disks = host.get("disks", [])
        memory_status = _value(memory, "used_percent", "%")
        if (used := memory.get("used_mib")) is not None and (total := memory.get("total_mib")) is not None:
            memory_status += f"（{used / 1024:.1f}/{total / 1024:.1f} GiB）"
        lines = [
            node["node_alias"],
            f"内存 {memory_status} · CPU 负载 {_value(cpu, 'load_1m')}"
            f" / {_value(cpu, 'cores', ' 核')}",
            "磁盘 " + (" · ".join(_disk_line("", disk).strip() for disk in disks) or "未知"),
        ]
        risks = {alert["gpu_uuid"].casefold() for alert in node.get("zero_util_alerts", [])}
        own = {uuid.casefold() for uuid in node.get("own_gpu_uuids", [])}
        for gpu in node.get("gpus", []):
            key = gpu["uuid"].casefold()
            state = " · 空转风险" if key in risks else " · 空闲" if is_free_gpu(gpu) else ""
            lines.append(f"{_gpu_label(gpu)} · {_gpu_metrics(gpu)}"
                         f"{' · 本人' if key in own else ''}{state}")
        if not node.get("gpus"):
            lines.append("未探查到 GPU。")
        return _report_lines(lines)

    if not nodes:
        return "暂无可探查的已登记 GPU 节点。"
    summary = overview.get("summary", {})
    lines = [f"已探查 {summary.get('probed_nodes', 0)}/{len(nodes)} 台 · "
             f"空闲卡 {summary.get('free_gpus', 0)}/{summary.get('total_gpus', 0)} · "
             f"我占快卡 {summary.get('own_fast_gpus_total', 0)}/{summary.get('cluster_fast_cap', FAST_GPU_CAP)}"
             f"（剩 {summary.get('own_fast_remaining', FAST_GPU_CAP)}）"]
    if unverified := sum(node.get("status") == "unverified" for node in nodes):
        lines.append(f"{unverified} 台无法核实封禁目标身份，已跳过。")
    own_cards, free_nodes, disk_warnings = [], [], []
    for node in nodes:
        if node.get("status") != "ok":
            continue
        alias = node["node_alias"]
        own = {uuid.casefold() for uuid in node.get("own_gpu_uuids", [])}
        risks = {alert["gpu_uuid"].casefold() for alert in node.get("zero_util_alerts", [])}
        for gpu in node.get("gpus", []):
            key = gpu["uuid"].casefold()
            if key in own:
                risk = " · 空转风险" if key in risks else ""
                own_cards.append(f"{alias} #{gpu.get('index', '?')} · {_gpu_metrics(gpu)}{risk}")
        if free := node.get("free_gpus"):
            models = Counter(_card_name(gpu).removeprefix("NVIDIA ").removeprefix("GeForce ")[:24] for gpu in free)
            free_nodes.append(f"{alias} {len(free)} 张（" + "、".join(models) + "）")
        for disk in (node.get("host_metrics") or {}).get("disks", []):
            if (disk.get("used_percent") or 0) >= 90:
                disk_warnings.append(_disk_line(alias, disk))

    # 为每组保留空间，避免大量卡或节点把其他信息挤出手机摘要。
    for label, rows, budget in (("本人在用", own_cards, 300), ("可用节点", free_nodes, 180),
                                ("磁盘高占用", disk_warnings, 125)):
        section = "\n".join(rows) or "无"
        if len(section) > budget:
            section = section[:budget - 1] + "…"
        lines.append(f"{label}\n{section}")
    return _report_lines(lines)
