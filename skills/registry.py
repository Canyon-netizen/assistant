"""Skills framework — registry + loader.

Usage:
    from skills.registry import SkillRegistry

    reg = SkillRegistry.from_dir("skills")
    handler = reg.get("arxiv_search")
    result = handler(query="transformer", max_results=3)
"""
from __future__ import annotations

import importlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yaml
import logging
logger = logging.getLogger(__name__)


@dataclass
class SkillDef:
    """YAML-driven skill definition."""

    name: str
    version: str
    description: str
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: Dict[str, Any] = field(default_factory=dict)
    cost_estimate: Dict[str, Any] = field(default_factory=dict)
    failure_handling: Dict[str, Any] = field(default_factory=dict)
    dependencies: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    module: str = ""  # 实际 handler 所在模块名（默认 = name）
    enabled: bool = True
    source_path: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "cost_estimate": self.cost_estimate,
            "failure_handling": self.failure_handling,
            "dependencies": self.dependencies,
            "tags": self.tags,
            "module": self.module or self.name,
            "enabled": self.enabled,
            "source_path": self.source_path,
        }


class SkillRegistry:
    """加载 + 持有 + 调用 skills。"""

    def __init__(self) -> None:
        self._skills: Dict[str, SkillDef] = {}
        self._handlers: Dict[str, Callable] = {}

    # ────────── 加载 ──────────

    @classmethod
    def from_dir(cls, skills_dir: str | Path) -> "SkillRegistry":
        """从 skills_dir 加载所有 skills。"""
        reg = cls()
        skills_dir = Path(skills_dir)
        reg.load_from_dir(skills_dir)
        return reg

    def load_from_dir(self, skills_dir: Path) -> None:
        registry_yaml = skills_dir / "registry.yaml"
        if not registry_yaml.exists():
            raise FileNotFoundError(f"registry.yaml not found in {skills_dir}")
        manifest = yaml.safe_load(registry_yaml.read_text(encoding="utf-8")) or {}
        registered_names = set()
        for entry in manifest.get("skills", []):
            yaml_file = skills_dir / entry["file"]
            if not yaml_file.exists():
                print(f"[warn] {entry['file']} 不存在，跳过 {entry['name']}", file=sys.stderr)
                continue
            defn = yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
            raw_module = defn.get("module", entry["name"])
            rel_parent = yaml_file.parent.relative_to(skills_dir)
            if rel_parent != Path(".") and "." not in raw_module:
                qualified_module = f"{rel_parent.as_posix().replace('/', '.')}.{raw_module}"
            else:
                qualified_module = raw_module
            skill = SkillDef(
                name=defn["name"],
                version=defn.get("version", "0.0.0"),
                description=defn.get("description", ""),
                inputs=defn.get("input_schema", {}),
                outputs=defn.get("output_schema", {}),
                cost_estimate=defn.get("cost_estimate", {}),
                failure_handling=defn.get("failure_handling", {}),
                dependencies=defn.get("dependencies", []),
                tags=entry.get("tags", defn.get("tags", [])),
                module=qualified_module,
                enabled=entry.get("enabled", True),
                source_path=str(yaml_file),
            )
            if skill.enabled:
                self._skills[skill.name] = skill
                registered_names.add(skill.name)

        # 自动扫描未在 registry.yaml 注册但有同名 .yaml 的 skill（兜底）
        from skills.router_registry import SKILL_DOMAINS
        yaml_candidates = list(skills_dir.glob("*.yaml"))
        for dom in SKILL_DOMAINS:
            dom_dir = skills_dir / dom
            if dom_dir.is_dir():
                yaml_candidates.extend(sorted(dom_dir.glob("*.yaml")))
        for yaml_file in yaml_candidates:
            if yaml_file.name == "registry.yaml":
                continue
            try:
                defn = yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
            except Exception as _exc:
                logger.debug("Skipped item after error in skills/registry.py:109: %s", _exc)
                continue
            if not defn or "name" not in defn:
                continue
            name = defn["name"]
            if name in registered_names:
                continue
            try:
                raw_module = defn.get("module", name)
                rel_parent = yaml_file.parent.relative_to(skills_dir)
                if rel_parent != Path(".") and "." not in raw_module:
                    qualified_module = f"{rel_parent.as_posix().replace('/', '.')}.{raw_module}"
                else:
                    qualified_module = raw_module
                skill = SkillDef(
                    name=name,
                    version=defn.get("version", "0.0.0"),
                    description=defn.get("description", ""),
                    inputs=defn.get("input_schema", {}),
                    outputs=defn.get("output_schema", {}),
                    cost_estimate=defn.get("cost_estimate", {}),
                    failure_handling=defn.get("failure_handling", {}),
                    dependencies=defn.get("dependencies", []),
                    tags=defn.get("tags", []),
                    module=qualified_module,
                    enabled=True,
                    source_path=str(yaml_file),
                )
                self._skills[name] = skill
            except Exception as _exc:
                logger.debug("Skipped item after error in skills/registry.py:132: %s", _exc)
                continue

        # 把 skills_dir 加进 sys.path，让 from X import run 工作
        if str(skills_dir.parent) not in sys.path:
            sys.path.insert(0, str(skills_dir.parent))

    # ────────── 绑定 handler ──────────

    def bind_handler(self, name: str) -> Callable:
        """导入 skill 的 run 函数并缓存。"""
        if name in self._handlers:
            return self._handlers[name]
        skill = self._skills.get(name)
        if not skill:
            raise KeyError(f"skill {name!r} 未注册")
        mod = importlib.import_module(f"skills.{skill.module}")
        handler = getattr(mod, "run", None)
        if handler is None:
            raise AttributeError(f"skills.{skill.module} 没有 run() 函数")
        self._handlers[name] = handler
        return handler

    # ────────── 查询 ──────────

    def get(self, name: str) -> Optional[SkillDef]:
        return self._skills.get(name)

    def list(self) -> List[SkillDef]:
        return list(self._skills.values())

    def find_by_tag(self, tag: str) -> List[SkillDef]:
        return [s for s in self._skills.values() if tag in s.tags]

    # ────────── 调用 ──────────

    def call(self, name: str, **kwargs) -> Any:
        """调用 skill.run(**kwargs)，返回 handler 结果。"""
        handler = self.bind_handler(name)
        return handler(**kwargs)

    def describe_for_llm(self) -> str:
        """生成给 LLM 看的 skill 描述（用于 routing）。"""
        lines = []
        for s in self.list():
            lines.append(f"## {s.name} (v{s.version})")
            lines.append(s.description.strip())
            if s.tags:
                lines.append(f"tags: {', '.join(s.tags)}")
            lines.append("")
        return "\n".join(lines)


__all__ = ["SkillRegistry", "SkillDef"]