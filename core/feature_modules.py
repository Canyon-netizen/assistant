"""可选功能模块注册表（Feature Modules Registry）。

Nexus v2.0 采用「核心极简 + 高阶能力按需开关」原则：
- 核心层（项目、项目内直连对话、资料与知识库）始终启用；
- 14 个传统专业工作台与高阶工程面板默认隐藏，全部收拢为可热切换的功能模块，
  持久化保存在 ``<data_root>/feature_modules.json``，修改后立即生效且零数据丢失。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from core import paths

_LOCK = threading.Lock()
_SCHEMA_VERSION = 1


FEATURE_MODULE_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "brainstorm_mindmap",
        "name": "思维风暴与交互式思维脑图",
        "category": "ideation",
        "category_label": "灵感与发散",
        "description": "在项目内与自由空间开展科研发散，支持大纲列表 ⇄ 交互式思维脑图画布自由切换及一键立项。",
        "default_enabled": True,
        "controls": [
            "项目顶栏「思维风暴」视图",
            "左侧「自由头脑风暴」快捷入口",
            "脑图节点发散 / 红队拍砖 / 一键立项",
        ],
    },
    {
        "id": "quota_automation",
        "name": "多池配额总控与后台自治",
        "category": "automation",
        "category_label": "后台自治",
        "description": "MiniMax / Codex / Antigravity 多池配额监控、定时任务与夜间自动新论文入库调度。",
        "default_enabled": False,
        "controls": [
            "左侧「定时任务」入口",
            "多池配额总控与后台调度台",
        ],
    },
    {
        "id": "paper_writing",
        "name": "论文精修与投稿工作台",
        "category": "studio",
        "category_label": "写作与投稿",
        "description": "构思与论文 Studio、论文配图工作室、LaTeX 引用核查及审稿回复工作台。",
        "default_enabled": False,
        "controls": [
            "右侧「构思与论文」工作台入口",
            "项目页「LaTeX 引用核查」折叠面板",
        ],
    },
    {
        "id": "code_workflows",
        "name": "代码与工作流编排",
        "category": "studio",
        "category_label": "工程与流程",
        "description": "可视化研究工作流编排画布、脚本工作台与自动化流水线执行。",
        "default_enabled": False,
        "controls": [
            "右侧「代码与工作流」工作台入口",
        ],
    },
    {
        "id": "gpu_cluster",
        "name": "算力集群 GPU 监控与调度",
        "category": "infra",
        "category_label": "实验基础设施",
        "description": "实验室共享 GPU 服务器状态监控、每日加权卡时防封号核算与多卡调度面板。",
        "default_enabled": False,
        "controls": [
            "右侧「算力集群 GPU」工作台入口",
        ],
    },
    {
        "id": "advanced_agents",
        "name": "高级多 Agent 与技能生态",
        "category": "agents",
        "category_label": "多智能体与插件",
        "description": "SuperAgent 控制台、子智能体小队、技能与插件库、每日发现、设计模式与多方案推演。",
        "default_enabled": False,
        "controls": [
            "左侧「技能与插件」入口",
            "右侧「Agent 与配额」「每日发现」入口",
            "输入框「设计」「多方案」高阶按钮",
        ],
    },
    {
        "id": "developer_harness",
        "name": "开发者 Harness 与界面定制",
        "category": "developer",
        "category_label": "开发者与高级定制",
        "description": "顶栏所见即所得「定制界面 (Live Edit)」、Unified Harness 控制面、跨 CLI 迁移、资产提取与运行监控。",
        "default_enabled": False,
        "controls": [
            "顶栏「定制界面」「Harness」按钮",
            "右侧「跨 CLI 迁移」「技能与工作流」「Harness 控制面」「运行监控」入口",
        ],
    },
)

FEATURE_MODULE_IDS: Tuple[str, ...] = tuple(spec["id"] for spec in FEATURE_MODULE_SPECS)
_SPEC_BY_ID: Dict[str, Dict[str, Any]] = {spec["id"]: spec for spec in FEATURE_MODULE_SPECS}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def feature_modules_path() -> Path:
    return paths.data_root() / "feature_modules.json"


def default_module_states() -> Dict[str, bool]:
    return {spec["id"]: bool(spec["default_enabled"]) for spec in FEATURE_MODULE_SPECS}


def _read_raw_unlocked(path: Path) -> Tuple[Dict[str, bool], str]:
    defaults = default_module_states()
    if not path.is_file():
        return defaults, ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults, ""
    if not isinstance(raw, dict):
        return defaults, ""
    saved_states = raw.get("states") if isinstance(raw.get("states"), dict) else raw
    states = dict(defaults)
    for mod_id in FEATURE_MODULE_IDS:
        val = saved_states.get(mod_id)
        if isinstance(val, bool):
            states[mod_id] = val
    updated_at = str(raw.get("updated_at") or "")
    return states, updated_at


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".feature_modules_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _build_snapshot(states: Dict[str, bool], updated_at: str) -> Dict[str, Any]:
    modules: List[Dict[str, Any]] = []
    for spec in FEATURE_MODULE_SPECS:
        mod_id = spec["id"]
        modules.append({
            "id": mod_id,
            "name": spec["name"],
            "category": spec["category"],
            "category_label": spec["category_label"],
            "description": spec["description"],
            "default_enabled": bool(spec["default_enabled"]),
            "enabled": bool(states.get(mod_id, spec["default_enabled"])),
            "controls": list(spec["controls"]),
        })
    enabled_count = sum(1 for item in modules if item["enabled"])
    return {
        "version": _SCHEMA_VERSION,
        "updated_at": updated_at,
        "states": {item["id"]: item["enabled"] for item in modules},
        "modules": modules,
        "enabled_count": enabled_count,
        "total_count": len(modules),
    }


def load_feature_modules(*, path: Optional[Path] = None) -> Dict[str, Any]:
    """读取全部可选功能模块状态（未写入过文件时返回默认极简配置）。"""
    target = path or feature_modules_path()
    with _LOCK:
        states, updated_at = _read_raw_unlocked(target)
    return _build_snapshot(states, updated_at)


def is_module_enabled(module_id: str, *, path: Optional[Path] = None) -> bool:
    if module_id not in _SPEC_BY_ID:
        return False
    snap = load_feature_modules(path=path)
    return bool(snap["states"].get(module_id, False))


def update_feature_modules(
    updates: Mapping[str, Any],
    *,
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    """校验并持久化一个或多个功能模块开关，返回最新快照。"""
    if not isinstance(updates, Mapping) or not updates:
        raise ValueError("modules 不能为空且必须为对象")
    clean: Dict[str, bool] = {}
    for raw_key, raw_val in updates.items():
        key = str(raw_key or "").strip()
        if key not in _SPEC_BY_ID:
            raise ValueError(f"未知的功能模块：{key}")
        if type(raw_val) is not bool:
            raise ValueError(f"模块 {key} 的开关值必须为布尔值")
        clean[key] = raw_val

    target = path or feature_modules_path()
    with _LOCK:
        states, _ = _read_raw_unlocked(target)
        states.update(clean)
        updated_at = _now_iso()
        payload = {
            "version": _SCHEMA_VERSION,
            "updated_at": updated_at,
            "states": states,
        }
        _atomic_write_json(target, payload)
    return _build_snapshot(states, updated_at)


def reset_feature_modules(*, path: Optional[Path] = None) -> Dict[str, Any]:
    """恢复为 v2.0 极简默认开关状态。"""
    target = path or feature_modules_path()
    with _LOCK:
        states = default_module_states()
        updated_at = _now_iso()
        payload = {
            "version": _SCHEMA_VERSION,
            "updated_at": updated_at,
            "states": states,
        }
        _atomic_write_json(target, payload)
    return _build_snapshot(states, updated_at)
