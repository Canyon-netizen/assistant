"""用户工作流定义：可写数据目录、原子保存、版本冲突与运行快照。

沿用真实引擎的 YAML 格式。保存不运行；每次执行固定到内容指纹对应的
不可变版本，后续编辑不会改变已提交任务或运行账本里的模板指纹。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path

import yaml

from core.paths import data_root
from workflows.engine import validate_workflow_definition, _topo_order
from workflows.parameters import parameter_metadata, resolve_parameters

MAX_SOURCE_BYTES = 256 * 1024
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,79}")
_LOCK = threading.RLock()  # 桌面后端单进程，多窗口仍须检查版本。


class DefinitionConflict(ValueError):
    """同名创建或旧版本覆盖被拒绝。"""


class _UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str) or key in result:
            raise ValueError("YAML 的键须为文本，且不能重复")
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def validate_name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("名称须以英文字母开头，最多 80 位，只含字母、数字、下划线和短横线")
    return name


def validate_source(source, name=None):
    """校验格式、默认参数、依赖和实际支持的节点策略，返回原始定义。"""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("请提供工作流 YAML")
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("工作流定义不能超过 256 KiB")
    try:
        spec = yaml.load(source, Loader=_UniqueLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"（第 {mark.line + 1} 行）" if mark else ""
        raise ValueError("YAML 格式无效" + where) from exc
    if not isinstance(spec, dict):
        raise ValueError("工作流 YAML 须为对象")
    validate_name(spec.get("name"))
    if name is not None and spec["name"] != validate_name(name):
        raise ValueError("YAML name 与保存名称不一致；另存请修改 name")
    try:
        json.dumps(spec, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("定义须为有限数值、文本、列表和对象，不能使用循环引用或日期对象") from exc
    if not isinstance(spec.get("description", ""), str) or not isinstance(spec.get("category", "general"), str):
        raise ValueError("description 和 category 须为文本")
    if not isinstance(spec.get("tags", []), list) or any(not isinstance(t, str) for t in spec.get("tags", [])):
        raise ValueError("tags 须为文本列表")
    params = spec.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params 须为参数声明对象")
    parameter_metadata(params)
    resolve_parameters(params, require_values=False)
    steps = spec.get("steps") or spec.get("nodes")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 200:
        raise ValueError("steps 须包含 1 至 200 个节点")
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("每个节点须为对象")
        validate_name(step.get("id"))
        if not isinstance(step.get("params", {}), dict):
            raise ValueError(f"节点 {step['id']} 的 params 须为对象")
        deps = step.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            raise ValueError(f"节点 {step['id']} 的 depends_on 须为文本列表")
        if step.get("on_error", "fail") not in ("fail", "skip"):
            raise ValueError(f"节点 {step['id']} 当前只支持 on_error: fail / skip")
        kind = step.get("type") or ("skill" if "skill" in step else "prompt" if "prompt" in step else "human")
        if not isinstance(kind, str):
            raise ValueError(f"节点 {step['id']} 的 type 须为文本")
        field = "skill" if kind == "skill" else "prompt" if kind == "prompt" else None
        if field and (not isinstance(step.get(field), str) or not step[field].strip()):
            raise ValueError(f"节点 {step['id']} 缺少 {field}")
    validate_workflow_definition(spec)
    _topo_order(spec["steps"])
    return spec


def contained_path(base, name):
    """规范化后验证目录边界，并拒绝符号链接逃逸。"""
    root = str(Path(base).resolve())
    candidate = os.path.normpath(os.path.join(root, str(name)))
    if not candidate.startswith(root + os.sep):
        raise ValueError("路径越界")
    candidate = str(Path(candidate).resolve())
    if not candidate.startswith(root + os.sep):
        raise ValueError("路径越界")
    return Path(candidate)


def revision(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


class DefinitionStore:
    def __init__(self, root=None, builtins=None):
        self.root = Path(root) if root is not None else data_root() / "workflow_definitions"
        self.builtins = Path(builtins) if builtins is not None else None

    def _path(self, name):
        return contained_path(self.root, validate_name(name) + ".yaml")

    def builtin_path(self, name):
        validate_name(name)
        if self.builtins is not None:
            for path in sorted(self.builtins.glob("*.yaml")):
                path = contained_path(self.builtins, path)
                if path.stem == name:
                    return path
                try:
                    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
                    if isinstance(spec, dict) and (spec.get("name") or path.stem) == name:
                        return path
                except (OSError, UnicodeError, yaml.YAMLError):
                    continue
        return None

    def read(self, name):
        builtin = self.builtin_path(name)
        path = builtin or self._path(name)
        source = path.read_text(encoding="utf-8")
        return {"name": name, "yaml": source, "revision": revision(source),
                "source": "builtin" if builtin else "custom", "editable": builtin is None}

    @staticmethod
    def _write(path, source):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".writing-", delete=False) as handle:
                temp = Path(handle.name)
                handle.write(source)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            if temp is not None and temp.exists():
                temp.unlink()

    def _snapshot(self, source):
        path = self.root / ".revisions" / (revision(source) + ".yaml")
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("版本目录不能指向数据目录之外")
        if path.exists():
            if path.read_text(encoding="utf-8") != source:
                raise OSError("已有版本快照损坏，请检查本地工作流数据")
        else:
            self._write(path, source)
        return path

    def save(self, name, source, expected_revision=None):
        spec = validate_source(source, name)
        with _LOCK:
            if self.builtin_path(name):
                raise DefinitionConflict("内置模板只读，请修改 name 后另存一份")
            path = self._path(name)
            current = revision(path.read_text(encoding="utf-8")) if path.exists() else None
            if expected_revision != current:
                raise DefinitionConflict("定义已被修改或同名已存在，请重新打开后再保存，或换一个名称另存")
            self._snapshot(source)
            self._write(path, source)
        return {"name": name, "yaml": source, "revision": revision(source),
                "source": "custom", "editable": True, "node_count": len(spec["steps"])}

    def execution_path(self, name):
        """取运行提交时的固定版本；不存在的自定义定义交由内置查找处理。"""
        path = self._path(name)
        if self.builtin_path(name) or not path.exists():
            return None
        with _LOCK:
            source = path.read_text(encoding="utf-8")
            validate_source(source, name)
            return self._snapshot(source)

    def scan(self):
        items, errors = [], []
        # glob 会吞目录读取错误；显式枚举才能向面板报告存储不可读。
        paths = sorted(p for p in self.root.iterdir() if p.suffix == '.yaml') if self.root.exists() else []
        for path in paths:
            try:
                name = validate_name(path.stem)
                if self.builtin_path(name):
                    raise ValueError("自定义定义与内置模板同名，未覆盖内置模板")
                source = self._path(name).read_text(encoding="utf-8")
                items.append((validate_source(source, name), path))
            except (ValueError, OSError, UnicodeError, RecursionError) as exc:
                errors.append({"name": path.stem, "reason": str(exc)[:300]})
        return items, errors
