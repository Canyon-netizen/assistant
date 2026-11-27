"""prompts.registry — YAML 注册表实现。

约定：
- data/<file>.yaml 内 items：id / version / model_family / notes / template
- template 用 str.format 占位（与既有代码一致）：{var}；字面花括号写 {{ }}
- key = "<file>.<id>"，如 router.intent_route
- version 变更 = 显式动作：改 YAML + version++ + 更新快照（tests/snapshots/prompts/）
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Dict, List

import yaml

DATA_DIR = Path(__file__).parent / "data"
_cache: Dict[str, "Prompt"] = {}


class Prompt:
    def __init__(self, key: str, spec: dict):
        self.key = key
        self.version = str(spec.get("version", "v1"))
        self.model_family = spec.get("model_family", "any")
        self.template = spec["template"]
        self.notes = spec.get("notes", "")

    def render(self, **kwargs) -> str:
        return self.template.format(**kwargs)

    def digest(self) -> str:
        return hashlib.sha256(self.template.encode("utf-8")).hexdigest()[:12]

    def __repr__(self) -> str:
        return "Prompt(%s, %s, %s)" % (self.key, self.version, self.digest())


def _load_file(file_key: str) -> List[dict]:
    path = DATA_DIR / ("%s.yaml" % file_key)
    if not path.exists():
        raise KeyError("prompt 文件不存在: %s" % path)
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    return spec.get("prompts") or []


def get_prompt(key: str) -> Prompt:
    """key 形如 "router.intent_route"。"""
    if key in _cache:
        return _cache[key]
    file_key, _, pid = key.partition(".")
    for item in _load_file(file_key):
        if item.get("id") == pid:
            p = Prompt(key, item)
            _cache[key] = p
            return p
    raise KeyError("prompt 未注册: %s" % key)


def list_all() -> List[str]:
    keys: List[str] = []
    for f in sorted(DATA_DIR.glob("*.yaml")):
        for item in _load_file(f.stem):
            keys.append("%s.%s" % (f.stem, item.get("id")))
    return keys
