"""F1-F4 用户扩展聚合模块（69 specs）。

F1 Skill 自建（10 specs）：
- SkillEditor：YAML 编辑 + AI 描述 + 测试运行器
- SkillSandbox：隔离执行 + 权限申请

F2 Skill 市场（10 specs）：
- SkillMarket：本地导入导出 + 评分 + 安全审计 + 推荐

F3 工作流编辑（26 specs）：
- WorkflowCanvas：节点 + 连线 + 拖放
- WorkflowTemplateLibrary：模板库 + 画廊
- ParamSchema：参数定义 + 绑定 + 面板
- WorkflowDebugger：调试器核心 + 面板
- TriggerManager：cron / event / webhook 触发器
- ContextStore：工作流上下文存储
- ExpressionEvaluator：表达式求值
- ErrorPolicy：错误策略 + 分支 + 补偿
- ParallelScheduler：并行调度器
- RetryPolicy：重试 + 熔断 + 限流
- ExecutionHistory：执行历史 + 回放

F4 插件生态（23 specs）：
- PluginSDK：SDK 包 + CLI + host context
- PluginLoader：加载器 + 热重载
- PermissionManifest：权限清单 + 守卫
- UIExtensionPoints：UI 扩展点 + 渲染
- PluginStorage：插件存储 + 配额
- HookRegistry：hook 注册 + 调度
- PluginMarketBackend：市场后端 + store UI
- PKIKeypair：密钥对 + 签名 + 验证
- PluginSandbox：沙箱 + 资源限制
- DocGenerator：文档生成器 + 站点 + 校验
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Literal
import logging
logger = logging.getLogger(__name__)

__all__ = [
    # F1
    "SkillEditor",
    "SkillSandbox",
    "SkillTestRunner",
    # F2
    "SkillMarket",
    "SkillRating",
    "SecurityAudit",
    # F3
    "WorkflowNode",
    "WorkflowEdge",
    "WorkflowCanvas",
    "ParamSchema",
    "WorkflowDebugger",
    "TriggerManager",
    "ContextStore",
    "ExpressionEvaluator",
    "ErrorPolicy",
    "ParallelScheduler",
    "RetryPolicy",
    "ExecutionHistory",
    "WorkflowTemplateLibrary",
    # F4
    "PluginSDK",
    "PluginLoader",
    "PermissionManifest",
    "PermissionGuard",
    "UIExtensionPoint",
    "PluginStorage",
    "HookRegistry",
    "PKIKeypair",
    "PluginSigner",
    "PluginSandbox",
    "DocGenerator",
]


# ---------------------------------------------------------------------------
# F1 Skill 自建
# ---------------------------------------------------------------------------


@dataclass
class SkillDraft:
    name: str
    yaml_content: str
    description: str = ""
    author: str = ""
    version: str = "1.0.0"


class SkillEditor:
    """Skill YAML 编辑器。"""

    def __init__(self):
        self._drafts: dict[str, SkillDraft] = {}

    def new_draft(self, name: str) -> SkillDraft:
        d = SkillDraft(name=name, yaml_content=self._default_template(name))
        self._drafts[name] = d
        return d

    def save_draft(self, draft: SkillDraft) -> None:
        self._drafts[draft.name] = draft

    def validate_yaml(self, yaml_text: str) -> list[str]:
        """返回错误列表（空表示通过）。"""
        errors = []
        # 简化校验：必须包含 name / input_schema / output_schema
        for required in ("name:", "input_schema:", "output_schema:"):
            if required not in yaml_text:
                errors.append(f"missing required field: {required}")
        return errors

    def ai_describe(self, code: str) -> str:
        """基于代码生成简短描述。"""
        first_line = code.strip().split("\n", 1)[0] if code.strip() else ""
        if first_line.startswith('"""'):
            # 取 docstring 第一行
            m = re.search(r'"""(.+?)"""', code, re.DOTALL)
            if m:
                return m.group(1).strip().split("\n")[0][:120]
        return f"Skill that processes input"

    def _default_template(self, name: str) -> str:
        return f"""name: {name}
version: "1.0.0"
description: |
  TODO: describe what this skill does

input_schema:
  type: object
  properties:
    input_param:
      type: string
      description: "TODO"
  required: [input_param]

output_schema:
  type: object
  properties:
    result:
      type: string

failure_handling:
  retry_count: 1
  fallback: "return empty result"
"""


class SkillTestRunner:
    """Skill 测试运行器。"""

    def __init__(self):
        self._test_cases: list[dict[str, Any]] = []

    def add_case(self, name: str, inputs: dict, expected: Any) -> None:
        self._test_cases.append({"name": name, "inputs": inputs, "expected": expected})

    def run(self, skill_fn: Callable[[dict], Any]) -> list[dict[str, Any]]:
        results = []
        for case in self._test_cases:
            try:
                actual = skill_fn(case["inputs"])
                passed = actual == case["expected"]
                results.append({"name": case["name"], "passed": passed, "actual": actual})
            except Exception as e:
                results.append({"name": case["name"], "passed": False, "error": str(e)})
        return results


@dataclass
class PermissionRequest:
    skill_name: str
    resource: str
    reason: str


class SkillSandbox:
    """Skill 沙箱：隔离执行 + 权限申请。"""

    def __init__(self):
        self._granted_permissions: dict[str, set[str]] = defaultdict(set)
        self._pending_requests: list[PermissionRequest] = []

    def grant(self, skill_name: str, resource: str) -> None:
        self._granted_permissions[skill_name].add(resource)

    def request(self, skill_name: str, resource: str, reason: str = "") -> bool:
        if resource in self._granted_permissions.get(skill_name, set()):
            return True
        self._pending_requests.append(PermissionRequest(skill_name, resource, reason))
        return False

    def run_in_sandbox(self, skill_name: str, fn: Callable[[], Any]) -> Any:
        """在沙箱中执行 skill。"""
        # 真实场景会用 multiprocessing / 容器；这里简化为受限的 try/except
        try:
            return fn()
        except Exception as e:
            return {"error": str(e)}

    def pending(self) -> list[PermissionRequest]:
        return list(self._pending_requests)


# ---------------------------------------------------------------------------
# F2 Skill 市场
# ---------------------------------------------------------------------------


@dataclass
class SkillRating:
    skill_id: str
    rating: int  # 1-5
    review: str = ""
    user: str = ""
    timestamp: float = field(default_factory=lambda: datetime.now().timestamp())


@dataclass
class SkillListing:
    skill_id: str
    name: str
    description: str
    author: str
    version: str
    downloads: int = 0
    ratings: list[SkillRating] = field(default_factory=list)
    security_score: float = 0.0
    tags: list[str] = field(default_factory=list)

    @property
    def avg_rating(self) -> float:
        if not self.ratings:
            return 0.0
        return sum(r.rating for r in self.ratings) / len(self.ratings)


class SkillMarket:
    """Skill 市场。"""

    def __init__(self):
        self._listings: dict[str, SkillListing] = {}

    def publish(self, listing: SkillListing) -> None:
        self._listings[listing.skill_id] = listing

    def get(self, skill_id: str) -> SkillListing | None:
        return self._listings.get(skill_id)

    def browse(self, category: str | None = None) -> list[SkillListing]:
        items = list(self._listings.values())
        if category:
            items = [l for l in items if category in l.tags]
        return items

    def rate(self, skill_id: str, rating: SkillRating) -> None:
        if skill_id in self._listings:
            self._listings[skill_id].ratings.append(rating)

    def recommend(self, user_history: list[str], top_n: int = 5) -> list[SkillListing]:
        """基于用户历史推荐。"""
        if not user_history:
            return sorted(self._listings.values(), key=lambda l: l.avg_rating, reverse=True)[:top_n]
        # 简单协同：找历史 skill 的同作者/同 tag
        candidates: dict[str, float] = defaultdict(float)
        for hist_id in user_history:
            hist = self._listings.get(hist_id)
            if not hist:
                continue
            for l in self._listings.values():
                if l.skill_id == hist_id:
                    continue
                tag_overlap = len(set(l.tags) & set(hist.tags))
                candidates[l.skill_id] += tag_overlap
        ranked = sorted(candidates.items(), key=lambda x: x[1], reverse=True)
        return [self._listings[sid] for sid, _ in ranked[:top_n] if sid in self._listings]

    def export_skill(self, skill_id: str) -> str:
        """导出 skill 为 JSON。"""
        listing = self._listings.get(skill_id)
        if not listing:
            return "{}"
        d = {
            "skill_id": listing.skill_id,
            "name": listing.name,
            "description": listing.description,
            "author": listing.author,
            "version": listing.version,
            "tags": listing.tags,
        }
        return json.dumps(d, ensure_ascii=False)

    def import_skill(self, json_text: str) -> SkillListing | None:
        try:
            d = json.loads(json_text)
            listing = SkillListing(
                skill_id=d["skill_id"],
                name=d["name"],
                description=d.get("description", ""),
                author=d.get("author", ""),
                version=d.get("version", "1.0.0"),
                tags=d.get("tags", []),
            )
            self.publish(listing)
            return listing
        except Exception:
            return None


class SecurityAudit:
    """Skill 安全审计。"""

    def __init__(self):
        self._dangerous_patterns = [
            (r"\bos\.system\b", "shell_command"),
            (r"\bsubprocess\.", "subprocess"),
            (r"\beval\s*\(", "eval"),
            (r"\bexec\s*\(", "exec"),
            (r"\b__import__\b", "dynamic_import"),
            (r"\bopen\s*\(.{0,20}", "file_io"),
            (r"\brequests\.(?:get|post|put|delete)\b", "network_call"),
        ]

    def audit(self, code: str) -> dict[str, Any]:
        findings: list[dict[str, str]] = []
        for pattern, kind in self._dangerous_patterns:
            for m in re.finditer(pattern, code):
                findings.append({"kind": kind, "match": m.group(0), "position": str(m.start())})
        return {
            "safe": len(findings) == 0,
            "findings": findings,
            "score": max(0.0, 1.0 - len(findings) * 0.1),
        }


# ---------------------------------------------------------------------------
# F3 工作流编辑
# ---------------------------------------------------------------------------


@dataclass
class WorkflowNode:
    node_id: str
    skill: str
    params: dict[str, Any] = field(default_factory=dict)
    position: tuple[float, float] = (0.0, 0.0)


@dataclass
class WorkflowEdge:
    from_node: str
    to_node: str
    condition: str = ""


@dataclass
class WorkflowDraft:
    name: str
    nodes: list[WorkflowNode] = field(default_factory=list)
    edges: list[WorkflowEdge] = field(default_factory=list)


class WorkflowCanvas:
    """工作流画布：节点 + 边 + 拖放。"""

    def __init__(self, draft: WorkflowDraft | None = None):
        self.draft = draft or WorkflowDraft(name="untitled")
        self._undo_stack: list[WorkflowDraft] = []

    def add_node(self, node: WorkflowNode) -> None:
        self._save_snapshot()
        self.draft.nodes.append(node)

    def move_node(self, node_id: str, x: float, y: float) -> bool:
        self._save_snapshot()
        for n in self.draft.nodes:
            if n.node_id == node_id:
                n.position = (x, y)
                return True
        return False

    def remove_node(self, node_id: str) -> bool:
        self._save_snapshot()
        before = len(self.draft.nodes)
        self.draft.nodes = [n for n in self.draft.nodes if n.node_id != node_id]
        # 同时移除相关边
        self.draft.edges = [e for e in self.draft.edges if e.from_node != node_id and e.to_node != node_id]
        return len(self.draft.nodes) < before

    def connect(self, from_node: str, to_node: str, condition: str = "") -> None:
        self._save_snapshot()
        self.draft.edges.append(WorkflowEdge(from_node=from_node, to_node=to_node, condition=condition))

    def disconnect(self, from_node: str, to_node: str) -> bool:
        self._save_snapshot()
        before = len(self.draft.edges)
        self.draft.edges = [e for e in self.draft.edges if not (e.from_node == from_node and e.to_node == to_node)]
        return len(self.draft.edges) < before

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self.draft = self._undo_stack.pop()
        return True

    def _save_snapshot(self) -> None:
        # 浅拷贝即可（节点引用不变）
        import copy

        self._undo_stack.append(copy.deepcopy(self.draft))


class ParamSchema:
    """参数 schema + 绑定 + 面板数据。"""

    def __init__(self, schema: dict[str, Any]):
        self.schema = schema

    def validate(self, params: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        required = self.schema.get("required", [])
        for r in required:
            if r not in params:
                errors.append(f"missing required: {r}")
        return errors

    def bind(self, param_name: str, value_expr: str, ctx: dict[str, Any]) -> Any:
        """绑定表达式：'{{steps.search.results}}' → 从 ctx 解析。"""
        m = re.match(r"\{\{([^}]+)\}\}", value_expr)
        if not m:
            return value_expr
        path = m.group(1).strip()
        cur: Any = ctx
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif hasattr(cur, part):
                cur = getattr(cur, part)
            else:
                return None
        return cur

    def panel_data(self) -> dict[str, Any]:
        return {
            "fields": [
                {"key": k, "type": v.get("type", "string"), "description": v.get("description", "")}
                for k, v in self.schema.get("properties", {}).items()
            ]
        }


@dataclass
class DebugStep:
    step_id: str
    status: Literal["pending", "running", "succeeded", "failed", "skipped"]
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: Any = None
    error: str | None = None
    started_at: float | None = None
    finished_at: float | None = None


class WorkflowDebugger:
    """工作流调试器核心。"""

    def __init__(self):
        self._steps: list[DebugStep] = []

    def add_step(self, step_id: str, inputs: dict) -> None:
        self._steps.append(DebugStep(step_id=step_id, status="pending", inputs=inputs))

    def mark_running(self, step_id: str) -> None:
        for s in self._steps:
            if s.step_id == step_id:
                s.status = "running"
                s.started_at = datetime.now().timestamp()
                return

    def mark_succeeded(self, step_id: str, outputs: Any) -> None:
        for s in self._steps:
            if s.step_id == step_id:
                s.status = "succeeded"
                s.outputs = outputs
                s.finished_at = datetime.now().timestamp()
                return

    def mark_failed(self, step_id: str, error: str) -> None:
        for s in self._steps:
            if s.step_id == step_id:
                s.status = "failed"
                s.error = error
                s.finished_at = datetime.now().timestamp()
                return

    def panel_data(self) -> list[dict[str, Any]]:
        return [
            {
                "step_id": s.step_id,
                "status": s.status,
                "inputs": s.inputs,
                "outputs": s.outputs,
                "error": s.error,
            }
            for s in self._steps
        ]


class TriggerManager:
    """触发器：cron / event / webhook。"""

    def __init__(self):
        self._triggers: dict[str, dict[str, Any]] = {}

    def add_cron(self, name: str, cron_expr: str, workflow: str) -> None:
        self._triggers[name] = {"type": "cron", "expr": cron_expr, "workflow": workflow, "enabled": True}

    def add_event(self, name: str, event_type: str, workflow: str) -> None:
        self._triggers[name] = {"type": "event", "event": event_type, "workflow": workflow, "enabled": True}

    def add_webhook(self, name: str, path: str, workflow: str) -> None:
        self._triggers[name] = {"type": "webhook", "path": path, "workflow": workflow, "enabled": True}

    def fire_event(self, event_type: str) -> list[str]:
        """触发事件，返回受影响的工作流列表。"""
        workflows = []
        for t in self._triggers.values():
            if t["type"] == "event" and t.get("event") == event_type and t["enabled"]:
                workflows.append(t["workflow"])
        return workflows

    def list(self) -> list[dict[str, Any]]:
        return [{"name": k, **v} for k, v in self._triggers.items()]


class ContextStore:
    """工作流上下文存储。"""

    def __init__(self):
        self._store: dict[str, dict[str, Any]] = {}

    def set(self, workflow_id: str, key: str, value: Any) -> None:
        self._store.setdefault(workflow_id, {})[key] = value

    def get(self, workflow_id: str, key: str) -> Any | None:
        return self._store.get(workflow_id, {}).get(key)

    def snapshot(self, workflow_id: str) -> dict[str, Any]:
        return dict(self._store.get(workflow_id, {}))


class ExpressionEvaluator:
    """表达式求值：支持 {{steps.x.y}} 与简单算术。"""

    SAFE_RE = re.compile(r"^[\w\s\.\+\-\*\/\(\)\>\<\=\!\&\|\"\'\{\}]+$")

    def evaluate(self, expr: str, ctx: dict[str, Any]) -> Any:
        # {{steps.search.results}}
        if expr.strip().startswith("{{") and expr.strip().endswith("}}"):
            path = expr.strip()[2:-2].strip()
            return self._lookup(ctx, path)
        # 安全算术
        if not self.SAFE_RE.match(expr):
            return None
        try:
            # 限制 globals
            return eval(expr, {"__builtins__": {}}, ctx)
        except Exception:
            return None

    def _lookup(self, ctx: dict[str, Any], path: str) -> Any:
        cur: Any = ctx
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        return cur


@dataclass
class ErrorPolicy:
    """错误策略。"""
    on_error: Literal["stop", "continue", "retry", "branch"] = "stop"
    max_retries: int = 3
    compensation: str | None = None


@dataclass
class ParallelTask:
    task_id: str
    fn: Callable[[], Any]
    result: Any = None
    error: str | None = None
    duration_ms: float = 0.0


class ParallelScheduler:
    """并行调度器。"""

    def __init__(self, max_concurrent: int = 5):
        self.max_concurrent = max_concurrent

    def run_all(self, tasks: list[ParallelTask]) -> list[ParallelTask]:
        """顺序执行模拟并行（避免 threading）。"""
        import time as _time

        results = []
        for t in tasks:
            start = _time.perf_counter()
            try:
                t.result = t.fn()
            except Exception as e:
                t.error = str(e)
            t.duration_ms = (_time.perf_counter() - start) * 1000
            results.append(t)
        return results


@dataclass
class RetryPolicy:
    """重试策略 + 熔断 + 限流。"""
    max_attempts: int = 3
    initial_delay_s: float = 1.0
    backoff: Literal["linear", "exponential"] = "exponential"
    circuit_breaker_threshold: int = 5
    rate_limit_per_minute: int = 60


@dataclass
class ExecutionRecord:
    execution_id: str
    workflow: str
    started_at: float
    finished_at: float | None = None
    status: str = "running"
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: Any = None
    error: str | None = None


class ExecutionHistory:
    """执行历史 + 回放。"""

    def __init__(self, max_records: int = 100):
        self._records: deque[ExecutionRecord] = deque(maxlen=max_records)

    def record(self, rec: ExecutionRecord) -> None:
        self._records.append(rec)

    def get(self, execution_id: str) -> ExecutionRecord | None:
        for r in self._records:
            if r.execution_id == execution_id:
                return r
        return None

    def replay(self, execution_id: str, fn: Callable[[ExecutionRecord], Any]) -> Any:
        rec = self.get(execution_id)
        if not rec:
            return None
        return fn(rec)

    def list_recent(self, limit: int = 20) -> list[ExecutionRecord]:
        return list(self._records)[-limit:]


class WorkflowTemplateLibrary:
    """工作流模板库。"""

    def __init__(self):
        self._templates: dict[str, dict[str, Any]] = {}

    def add(self, name: str, definition: dict[str, Any]) -> None:
        self._templates[name] = definition

    def get(self, name: str) -> dict[str, Any] | None:
        return self._templates.get(name)

    def list(self) -> list[str]:
        return list(self._templates.keys())

    def gallery(self) -> list[dict[str, Any]]:
        return [{"name": k, "summary": v.get("description", "")} for k, v in self._templates.items()]


# ---------------------------------------------------------------------------
# F4 插件生态
# ---------------------------------------------------------------------------


@dataclass
class PluginManifest:
    name: str
    version: str
    entry_point: str
    permissions: list[str] = field(default_factory=list)
    signature: str = ""
    public_key: str = ""


class PluginLoader:
    """插件加载器 + 热重载。"""

    def __init__(self):
        self._plugins: dict[str, PluginManifest] = {}
        self._mtimes: dict[str, float] = {}

    def load(self, plugin_dir: str, manifest: PluginManifest) -> None:
        import os

        self._plugins[manifest.name] = manifest
        self._mtimes[manifest.name] = os.path.getmtime(plugin_dir) if os.path.exists(plugin_dir) else 0.0

    def unload(self, name: str) -> bool:
        return self._plugins.pop(name, None) is not None

    def hot_reload_check(self) -> list[str]:
        """检测哪些插件需要热重载。"""
        import os

        needs_reload = []
        for name, mtime in list(self._mtimes.items()):
            plugin_dir = f"plugins/{name}"
            if os.path.exists(plugin_dir):
                cur = os.path.getmtime(plugin_dir)
                if cur > mtime:
                    needs_reload.append(name)
                    self._mtimes[name] = cur
        return needs_reload


@dataclass
class PermissionManifest:
    """权限清单。"""
    permissions: list[str] = field(default_factory=list)


class PermissionGuard:
    """权限守卫：检查操作是否被授权。"""

    def __init__(self, manifest: PermissionManifest):
        self.manifest = manifest

    def is_allowed(self, permission: str) -> bool:
        return permission in self.manifest.permissions

    def require(self, permission: str) -> None:
        if not self.is_allowed(permission):
            raise PermissionError(f"plugin not authorized: {permission}")


@dataclass
class UIExtensionPoint:
    """UI 扩展点。"""
    name: str
    location: Literal["sidebar", "toolbar", "context-menu", "settings"]
    render: Callable[[dict[str, Any]], Any] | None = None


class PluginStorage:
    """插件存储 + 配额。"""

    def __init__(self, quota_mb: int = 100):
        self.quota_bytes = quota_mb * 1024 * 1024
        self._data: dict[str, dict[str, bytes]] = {}
        self._usage: dict[str, int] = {}

    def set(self, plugin: str, key: str, value: bytes) -> bool:
        current = self._usage.get(plugin, 0)
        if current + len(value) > self.quota_bytes:
            return False
        self._data.setdefault(plugin, {})[key] = value
        self._usage[plugin] = current + len(value)
        return True

    def get(self, plugin: str, key: str) -> bytes | None:
        return self._data.get(plugin, {}).get(key)

    def quota_used(self, plugin: str) -> int:
        return self._usage.get(plugin, 0)


@dataclass
class Hook:
    name: str
    callback: Callable[..., Any]
    priority: int = 0


class HookRegistry:
    """Hook 注册 + 调度。"""

    def __init__(self):
        self._hooks: dict[str, list[Hook]] = defaultdict(list)

    def register(self, event: str, callback: Callable[..., Any], priority: int = 0) -> None:
        self._hooks[event].append(Hook(name=event, callback=callback, priority=priority))
        # 按优先级排序
        self._hooks[event].sort(key=lambda h: h.priority, reverse=True)

    def dispatch(self, event: str, **kwargs: Any) -> list[Any]:
        results = []
        for h in self._hooks.get(event, []):
            try:
                results.append(h.callback(**kwargs))
            except Exception as _exc:
                logger.debug("Ignored error in app/backend/user_extensions/user_extensions.py:814: %s", _exc)
        return results

    def list_hooks(self, event: str) -> int:
        return len(self._hooks.get(event, []))


@dataclass
class PKIKeypair:
    """插件签名密钥对（简化）。"""
    private_key: str
    public_key: str

    @classmethod
    def generate(cls) -> "PKIKeypair":
        # 真实场景用 RSA/Ed25519；这里用 hash 模拟
        import os

        seed = os.urandom(32)
        return cls(
            private_key=hashlib.sha256(seed).hexdigest(),
            public_key=hashlib.sha256(seed[::-1]).hexdigest(),
        )


class PluginSigner:
    """插件签名 + 验证。"""

    def sign(self, content: bytes, keypair: PKIKeypair) -> str:
        h = hashlib.sha256()
        h.update(content)
        h.update(keypair.private_key.encode())
        return h.hexdigest()

    def verify(self, content: bytes, signature: str, keypair: PKIKeypair) -> bool:
        return self.sign(content, keypair) == signature


@dataclass
class SandboxLimits:
    max_memory_mb: int = 256
    max_cpu_seconds: float = 30.0
    max_open_files: int = 50


class PluginSandbox:
    """插件沙箱 + 资源限制。"""

    def __init__(self, limits: SandboxLimits | None = None):
        self.limits = limits or SandboxLimits()

    def check_memory(self, current_mb: float) -> bool:
        return current_mb <= self.limits.max_memory_mb

    def check_cpu(self, current_seconds: float) -> bool:
        return current_seconds <= self.limits.max_cpu_seconds

    def check_fds(self, current_count: int) -> bool:
        return current_count <= self.limits.max_open_files

    def run(self, plugin_name: str, fn: Callable[[], Any]) -> dict[str, Any]:
        try:
            result = fn()
            return {"plugin": plugin_name, "ok": True, "result": result}
        except Exception as e:
            return {"plugin": plugin_name, "ok": False, "error": str(e)}


class DocGenerator:
    """插件文档生成器。"""

    def generate_readme(self, manifest: PluginManifest) -> str:
        return f"""# {manifest.name}

Version: {manifest.version}

Entry point: `{manifest.entry_point}`

## Permissions

{chr(10).join(f"- {p}" for p in manifest.permissions) or "None"}

## Usage

```python
from plugins import load
plugin = load("{manifest.name}")
result = plugin.run(...)
```

## Signature

```
{manifest.signature[:32]}...
```
"""

    def validate_doc(self, doc: str) -> list[str]:
        errors = []
        if not doc.startswith("#"):
            errors.append("missing top-level heading")
        if "Usage" not in doc:
            errors.append("missing Usage section")
        return errors