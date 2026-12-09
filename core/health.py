"""core.health — 统一健康检查接口。

提供标准化的健康检查接口，用于：
- 系统级健康检查（/health 端点）
- 组件级健康检查（各模块自检）
- 健康状态聚合展示
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

# 健康状态常量
class HealthStatus(str):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class HealthLevel(str):
    """健康检查级别。"""
    SYSTEM = "system"      # 系统级（进程、内存、磁盘）
    SERVICE = "service"   # 服务级（LLM、数据库、检索）
    COMPONENT = "component"  # 组件级（skills、memory、bridge）


class ComponentHealth:
    """单个组件的健康状态。"""

    def __init__(
        self,
        name: str,
        status: str,
        message: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.name = name
        self.status = status
        self.message = message
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "message": self.message,
            "details": self.details,
        }


class HealthChecker:
    """健康检查器。"""

    def __init__(self) -> None:
        self._checks: Dict[str, callable] = {}

    def register(self, name: str, check_fn: callable) -> None:
        """注册一个健康检查函数。"""
        self._checks[name] = check_fn

    def check(self, name: str) -> ComponentHealth:
        """执行指定名称的健康检查。"""
        if name not in self._checks:
            return ComponentHealth(
                name=name,
                status=HealthStatus.UNKNOWN,
                message=f"未注册的健康检查: {name}",
            )

        try:
            result = self._checks[name]()
            if isinstance(result, ComponentHealth):
                return result
            # 简单返回值处理
            if result is True or result is None:
                return ComponentHealth(name=name, status=HealthStatus.HEALTHY)
            elif result is False:
                return ComponentHealth(name=name, status=HealthStatus.UNHEALTHY)
            else:
                return ComponentHealth(
                    name=name,
                    status=HealthStatus.DEGRADED,
                    details={"result": result},
                )
        except Exception as e:
            return ComponentHealth(
                name=name,
                status=HealthStatus.UNHEALTHY,
                message=str(e),
            )

    def check_all(self) -> Dict[str, ComponentHealth]:
        """执行所有健康检查。"""
        return {name: self.check(name) for name in self._checks}

    def get_aggregate_status(self, results: Optional[Dict[str, ComponentHealth]] = None) -> str:
        """获取聚合健康状态。"""
        results = self.check_all() if results is None else results
        if not results:
            return HealthStatus.UNKNOWN

        has_unhealthy = any(r.status == HealthStatus.UNHEALTHY for r in results.values())
        has_degraded = any(r.status == HealthStatus.DEGRADED for r in results.values())

        if has_unhealthy:
            return HealthStatus.UNHEALTHY
        if has_degraded:
            return HealthStatus.DEGRADED
        return HealthStatus.HEALTHY


# ────────────────────────── 内置健康检查 ──────────────────────────

def check_system() -> ComponentHealth:
    """系统级健康检查（内存、磁盘）。"""
    try:
        import psutil
    except ImportError:
        return ComponentHealth(
            name="system",
            status=HealthStatus.DEGRADED,
            message="psutil 未安装，跳过系统检查",
        )

    try:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("/")

        details = {
            "memory_percent": memory.percent,
            "memory_available_mb": memory.available / (1024 * 1024),
            "disk_percent": disk.percent,
        }

        # 阈值判断
        if memory.percent > 95 or disk.percent > 95:
            status = HealthStatus.UNHEALTHY
        elif memory.percent > 85 or disk.percent > 85:
            status = HealthStatus.DEGRADED
        else:
            status = HealthStatus.HEALTHY

        return ComponentHealth(
            name="system",
            status=status,
            details=details,
        )
    except Exception as e:
        return ComponentHealth(
            name="system",
            status=HealthStatus.UNKNOWN,
            message=f"无法获取系统信息: {e}",
        )


def check_database() -> ComponentHealth:
    """数据库健康检查。"""

    db_path = data_root() / "papers.db"

    if not db_path.exists():
        return ComponentHealth(
            name="database",
            status=HealthStatus.DEGRADED,
            message="数据库文件不存在（首次使用）",
        )

    try:
        from db import connect
        conn = connect(str(db_path))
        # 简单查询验证
        conn.execute("SELECT 1").fetchone()
        conn.close()
        return ComponentHealth(
            name="database",
            status=HealthStatus.HEALTHY,
            details={"db_path": str(db_path)},
        )
    except Exception as e:
        return ComponentHealth(
            name="database",
            status=HealthStatus.UNHEALTHY,
            message=f"数据库连接失败: {e}",
        )


def check_llm() -> ComponentHealth:
    """LLM 服务健康检查。"""
    try:
        from core.config import Config
        cfg = Config()

        if not cfg.llm_enabled():
            return ComponentHealth(
                name="llm",
                status=HealthStatus.DEGRADED,
                message="LLM 未配置（规则模式）",
            )

        # 尝试连接 Ollama
        import httpx
        base_url = cfg.get("llm_base_url", "http://localhost:11434")
        try:
            resp = httpx.get(f"{base_url}/api/tags", timeout=5.0)
            if resp.status_code == 200:
                return ComponentHealth(
                    name="llm",
                    status=HealthStatus.HEALTHY,
                    details={"base_url": base_url},
                )
            else:
                return ComponentHealth(
                    name="llm",
                    status=HealthStatus.UNHEALTHY,
                    message=f"LLM 服务响应异常: {resp.status_code}",
                )
        except Exception as e:
            return ComponentHealth(
                name="llm",
                status=HealthStatus.UNHEALTHY,
                message=f"无法连接 LLM 服务: {e}",
            )
    except Exception as e:
        return ComponentHealth(
            name="llm",
            status=HealthStatus.UNKNOWN,
            message=f"LLM 检查失败: {e}",
        )


def check_skills() -> ComponentHealth:
    """Skills 注册表健康检查。"""
    try:
        from skills.registry import SkillRegistry

        root = Path(__file__).resolve().parents[1]
        registry = SkillRegistry.from_dir(str(root / "skills"))
        skills = registry.list()

        if not skills:
            return ComponentHealth(
                name="skills",
                status=HealthStatus.DEGRADED,
                message="未注册任何 skill",
            )

        # list() 返回的是 skill 列表，需要用 get() 获取名称
        skill_names = []
        for s in skills:
            if hasattr(s, 'name'):
                skill_names.append(s.name)
            elif isinstance(s, dict):
                skill_names.append(s.get('name', 'unknown'))

        return ComponentHealth(
            name="skills",
            status=HealthStatus.HEALTHY,
            details={"count": len(skills), "skills": skill_names[:5]},
        )
    except Exception as e:
        return ComponentHealth(
            name="skills",
            status=HealthStatus.UNHEALTHY,
            message=f"Skill 检查失败: {e}",
        )


# ────────────────────────── 全局检查器 ──────────────────────────

_default_checker: Optional[HealthChecker] = None


def get_checker() -> HealthChecker:
    """获取默认健康检查器（带内置检查）。"""
    global _default_checker
    if _default_checker is None:
        _default_checker = HealthChecker()
        # 注册内置检查
        _default_checker.register("system", check_system)
        _default_checker.register("database", check_database)
        _default_checker.register("llm", check_llm)
        _default_checker.register("skills", check_skills)
    return _default_checker


def get_health_summary() -> Dict[str, Any]:
    """获取健康状态摘要（用于 /health 端点）。"""
    checker = get_checker()
    results = checker.check_all()
    aggregate = checker.get_aggregate_status(results)

    return {
        "status": aggregate,
        "timestamp": time.time(),
        "components": {name: h.to_dict() for name, h in results.items()},
    }
