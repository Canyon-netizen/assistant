"""指标导出器（telemetry/exporter）。

支持：
- JSON 文件导出（本地存储）
- Prometheus Pushgateway 格式（可选，pushgateway 不可用时静默跳过）
- 标准 JSON 结构，便于后续接入 Prometheus/Otel

纯 Python，优雅降级。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

# 可选依赖检查（不强制安装）
try:
    import requests
    _HAS_REQUESTS = True
except ImportError:
    _HAS_REQUESTS = False

EXPORT_DIR = Path(os.environ.get(
    "TELEMETRY_EXPORT_DIR",
    os.path.expanduser("~/.assistant/telemetry/exports")))
PUSHGATEWAY_URL = os.environ.get("PUSHGATEWAY_URL", "")


class MetricsExporter:
    """线程安全的指标导出器。"""

    def __init__(
        self,
        export_dir: Optional[Path] = None,
        pushgateway_url: Optional[str] = None,
    ) -> None:
        self._export_dir = export_dir or EXPORT_DIR
        self._pushgateway_url = pushgateway_url or PUSHGATEWAY_URL
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Prometheus 格式导出（兼容 Pushgateway）
    # ------------------------------------------------------------------

    def to_prometheus_text(self, metrics: List[Dict[str, Any]]) -> str:
        """将指标列表转为 Prometheus text exposition 格式。"""
        lines: List[str] = []
        for m in metrics:
            metric_name = m.get("metric", "unknown")
            labels = ",".join(
                f'{k}="{v}"'
                for k, v in m.get("labels", {}).items()
            )
            if labels:
                lines.append(f"{metric_name}{{{labels}}} {m.get('value', 0)}")
            else:
                lines.append(f"{metric_name} {m.get('value', 0)}")
            # 可选：HELP / TYPE 行（仅首次出现时）
            if m.get("help"):
                lines.append(f"# HELP {metric_name} {m['help']}")
            if m.get("type"):
                lines.append(f"# TYPE {metric_name} {m['type']}")
        return "\n".join(lines) + "\n"

    def export_prometheus_text(self, metrics: List[Dict[str, Any]]) -> Path:
        """将指标写入 Prometheus text 文件。返回文件路径。"""
        self._export_dir.mkdir(parents=True, exist_ok=True)
        filename = self._export_dir / "metrics.prom"
        content = self.to_prometheus_text(metrics)
        with self._lock:
            filename.write_text(content, encoding="utf-8")
        return filename

    # ------------------------------------------------------------------
    # JSON 导出
    # ------------------------------------------------------------------

    def export_json(
        self,
        metrics: List[Dict[str, Any]],
        filename: Optional[str] = None,
    ) -> Path:
        """将指标写入 JSON 文件。"""
        self._export_dir.mkdir(parents=True, exist_ok=True)
        if filename is None:
            from datetime import datetime
            filename = f"metrics_{datetime.now():%Y%m%d_%H%M%S}.json"
        path = self._export_dir / filename
        with self._lock:
            path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def export_jsonl(
        self,
        metrics: List[Dict[str, Any]],
        filename: str = "metrics.jsonl",
    ) -> Path:
        """将指标逐行写入 JSONL 文件。"""
        self._export_dir.mkdir(parents=True, exist_ok=True)
        path = self._export_dir / filename
        with self._lock:
            with open(path, "a", encoding="utf-8") as f:
                for m in metrics:
                    f.write(json.dumps(m, ensure_ascii=False) + "\n")
        return path

    # ------------------------------------------------------------------
    # Pushgateway 推送（可选，优雅降级）
    # ------------------------------------------------------------------

    def push_to_gateway(self, metrics: List[Dict[str, Any]], job: str = "assistant") -> bool:
        """推送指标到 Prometheus Pushgateway。Pushgateway 不可用时静默返回 False。"""
        if not self._pushgateway_url:
            return False
        if not _HAS_REQUESTS:
            return False
        try:
            text = self.to_prometheus_text(metrics)
            resp = requests.post(
                f"{self._pushgateway_url}/metrics/job/{job}",
                data=text.encode("utf-8"),
                headers={"Content-Type": "text/plain"},
                timeout=5,
            )
            return resp.status_code in (200, 202)
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 快照（当前状态汇总）
    # ------------------------------------------------------------------

    def snapshot_json(self, snapshot: Dict[str, Any]) -> Path:
        """将系统快照写入 JSON 文件。"""
        return self.export_json([snapshot], "snapshot.json")
