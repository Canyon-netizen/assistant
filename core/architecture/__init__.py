"""核心架构领域归类与边界元数据。"""
from core.architecture.domains import (
    DOMAIN_BY_ID,
    DOMAIN_SPECS,
    STRICT_PURE_CORE_PACKAGES,
    VALID_DOMAIN_IDS,
    DomainArchitectureReport,
    DomainSpec,
    ModuleHealthRecord,
    build_architecture_report,
    validate_module_manifest,
)

__all__ = [
    "DOMAIN_BY_ID",
    "DOMAIN_SPECS",
    "DomainArchitectureReport",
    "DomainSpec",
    "ModuleHealthRecord",
    "STRICT_PURE_CORE_PACKAGES",
    "VALID_DOMAIN_IDS",
    "build_architecture_report",
    "validate_module_manifest",
]
