"""领域模块架构分类与边界元数据定义（零 app.backend 反向依赖）。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple


@dataclass(frozen=True)
class DomainSpec:
    """顶层业务领域定义，用于统一后端模块归类、前端目录投影和故障域隔离。"""

    id: str
    label: str
    label_en: str
    description: str
    order: int
    icon_name: str
    allowed_dependencies: Tuple[str, ...] = ("platform",)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


# 六大高内聚、低耦合领域边界（单一真源）
DOMAIN_SPECS: Tuple[DomainSpec, ...] = (
    DomainSpec(
        id="execution",
        label="执行与跨 CLI 迁移",
        label_en="Execution & Migration",
        description="CLI 无绑定执行适配层、跨 CLI 任务迁移、多 Agent 协同、接力路由、配额自治与 GPU 算力集群。",
        order=10,
        icon_name="cpu-exchange",
        allowed_dependencies=("platform", "assets", "workspace"),
    ),
    DomainSpec(
        id="tasks",
        label="对话与任务协作",
        label_en="Conversations & Tasks",
        description="多轮对话会话、科研课题管理、研究计划、今日待办、定时任务调度、IM 机器人与团队协作。",
        order=20,
        icon_name="messages-square",
        allowed_dependencies=("platform", "execution", "assets", "knowledge", "workspace"),
    ),
    DomainSpec(
        id="assets",
        label="技能与工作流资产",
        label_en="Skills & Workflows",
        description="Skill 与 Workflow 资产导入、对话/任务提取、校验试跑、跨 CLI 导出、模板中心与学术提示词。",
        order=30,
        icon_name="blocks",
        allowed_dependencies=("platform", "execution"),
    ),
    DomainSpec(
        id="knowledge",
        label="知识库与科研资料",
        label_en="Knowledge & Papers",
        description="本地论文库、PDF 精读与笔记、比较矩阵、引文与主张核查、每日发现、博客追踪、个人记忆与论文写作工坊。",
        order=40,
        icon_name="book-open",
        allowed_dependencies=("platform", "execution", "assets"),
    ),
    DomainSpec(
        id="workspace",
        label="工作台与可编辑 Harness",
        label_en="Workspace & Harness",
        description="统一可编辑 Execution/Workspace Harness、DSH 风格可视化界面定制、学科自进化、主题外观与多方案推演。",
        order=50,
        icon_name="sliders",
        allowed_dependencies=("platform", "assets", "execution"),
    ),
    DomainSpec(
        id="platform",
        label="平台基础设施",
        label_en="Platform Infrastructure",
        description="配置管理、多配置档案、健康诊断、运行时监控、日志、安装器、账号授权、引导与版本更新。",
        order=60,
        icon_name="shield-check",
        allowed_dependencies=(),
    ),
)

DOMAIN_BY_ID: Dict[str, DomainSpec] = {spec.id: spec for spec in DOMAIN_SPECS}
VALID_DOMAIN_IDS: Tuple[str, ...] = tuple(DOMAIN_BY_ID.keys())

# 严禁任何新核心领域包引入对 app.backend 的反向依赖
STRICT_PURE_CORE_PACKAGES: Tuple[str, ...] = (
    "core/execution",
    "core/architecture",
    "core/assets",
    "core/harness",
)


@dataclass(frozen=True)
class ModuleHealthRecord:
    name: str
    domain: str
    module: str
    capabilities: Tuple[str, ...] = ()
    status: str = "registered"
    error: str = ""
    route_count: int = 0

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class DomainArchitectureReport:
    domains: List[Dict[str, object]] = field(default_factory=list)
    modules: List[Dict[str, object]] = field(default_factory=list)
    fault_domains: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    duplicate_capabilities: List[str] = field(default_factory=list)
    duplicate_modules: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def validate_module_manifest(specs: Sequence[Mapping[str, object]]) -> Tuple[List[str], List[str]]:
    """校验模块声明表：无未知领域、无重复模块 ID、无重复能力 ID。"""
    errors: List[str] = []
    warnings: List[str] = []
    seen_modules: Dict[str, str] = {}
    seen_caps: Dict[str, str] = {}

    for spec in specs:
        name = str(spec.get("name") or "").strip()
        domain = str(spec.get("domain") or "").strip()
        module_path = str(spec.get("module") or "").strip()
        if not name:
            errors.append(f"空模块名（module={module_path}）")
            continue
        if name in seen_modules:
            errors.append(f"重复模块名: {name} ({seen_modules[name]} vs {module_path})")
        else:
            seen_modules[name] = module_path
        if domain not in DOMAIN_BY_ID:
            errors.append(f"模块 {name} 使用未注册领域: {domain!r}（有效域: {', '.join(VALID_DOMAIN_IDS)}）")
        caps = spec.get("capabilities") or ()
        for cap in caps:
            cap_id = str(cap or "").strip()
            if not cap_id:
                continue
            if cap_id in seen_caps:
                errors.append(f"重复能力 ID: {cap_id} ({seen_caps[cap_id]} vs {name})")
            else:
                seen_caps[cap_id] = name

    return errors, warnings


def build_architecture_report(
    specs: Sequence[Mapping[str, object]],
    *,
    registered_names: Iterable[str],
    failed_records: Sequence[Mapping[str, str]] = (),
    route_counts: Mapping[str, int] | None = None,
) -> DomainArchitectureReport:
    """按领域汇总模块注册健康状态与单域故障隔离报告。"""
    reg_set = set(registered_names)
    failed_by_name = {str(item.get("name") or ""): str(item.get("error") or "") for item in failed_records}
    counts = dict(route_counts or {})

    seen_mods: Dict[str, int] = {}
    seen_caps: Dict[str, int] = {}
    modules: List[Dict[str, object]] = []
    fault_domains: Dict[str, List[Dict[str, str]]] = {}
    domain_stats: Dict[str, Dict[str, int]] = {
        spec.id: {"total": 0, "registered": 0, "failed": 0}
        for spec in DOMAIN_SPECS
    }

    for spec in specs:
        name = str(spec.get("name") or "")
        domain = str(spec.get("domain") or "platform")
        if domain not in domain_stats:
            domain_stats[domain] = {"total": 0, "registered": 0, "failed": 0}
        seen_mods[name] = seen_mods.get(name, 0) + 1
        caps = tuple(str(c) for c in (spec.get("capabilities") or ()) if str(c).strip())
        for cap in caps:
            seen_caps[cap] = seen_caps.get(cap, 0) + 1

        domain_stats[domain]["total"] += 1
        if name in failed_by_name:
            status = "failed"
            error = failed_by_name[name]
            domain_stats[domain]["failed"] += 1
            fault_domains.setdefault(domain, []).append({"module": name, "error": error})
        elif name in reg_set:
            status = "registered"
            error = ""
            domain_stats[domain]["registered"] += 1
        else:
            status = "skipped"
            error = ""

        modules.append(
            ModuleHealthRecord(
                name=name,
                domain=domain,
                module=str(spec.get("module") or ""),
                capabilities=caps,
                status=status,
                error=error,
                route_count=int(counts.get(name, 0)),
            ).to_dict()
        )

    domains_out: List[Dict[str, object]] = []
    for spec in DOMAIN_SPECS:
        st = domain_stats[spec.id]
        health = "ok" if st["failed"] == 0 else ("degraded" if st["registered"] > 0 else "down")
        domains_out.append({
            **spec.to_dict(),
            "health": health,
            "module_count": st["total"],
            "registered_count": st["registered"],
            "failed_count": st["failed"],
            "modules": [m["name"] for m in modules if m["domain"] == spec.id],
        })

    return DomainArchitectureReport(
        domains=domains_out,
        modules=modules,
        fault_domains=fault_domains,
        duplicate_capabilities=sorted(k for k, v in seen_caps.items() if v > 1),
        duplicate_modules=sorted(k for k, v in seen_mods.items() if v > 1),
    )
