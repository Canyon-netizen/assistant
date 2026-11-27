"""core.records — 论文、记忆、运行事件与版本化产物的数据契约（dataclass）。

目的：让 MCP 与自我改进闭环交换同一种记录；core.contracts 定义行为接口
（Protocol），这里仅定义数据，不建表、不接线。以后只加字段，不改已有字段的含义。

Paper 对应 papers 表，作者来自 paper_authors / authors；主键保留原值。
MemoryItem 对应 short_term 会话 JSON、mid_term 项目 notes.jsonl、long_term
用户 profile.json；旧数据没有完整的信任、状态与溯源信息，不能凭记忆层推断。
RunEvent 与 retrieval_log 的检索交互日志、telemetry/ 的请求指标相关，但两者
都不是完整的运行事件账本，本模块不把 retrieval_log.id 冒充 run_id。
Artifact 对应 prompts/registry.py 的 prompt 与技能 YAML；原有 version 是
字符串（如 v1、0.1.0），本契约的正整数版本另行管理，不在这里强行转换。

时间字段保留字符串，由调用方提供 ISO 时间；不解析日期、不转换时区，尤其
papers.added_at 必须原样保留。JSON Schema 的 enum 由同一个元组转成列表。
"""
from __future__ import annotations

import json
import re
from dataclasses import MISSING, asdict, dataclass, field, fields
from typing import Any

MEMORY_KIND = ("preference", "fact", "decision", "lesson")
MEMORY_TRUST = ("user", "derived", "external")
MEMORY_STATUS = ("active", "quarantined", "retired")
RUN_EVENT_KIND = ("tool_call", "llm_call", "step", "gate")
RUN_EVENT_STATUS = ("ok", "task_error", "infra_error", "cancelled")
ARTIFACT_KIND = ("skill", "prompt", "ranker_config", "workflow_config")
ARTIFACT_STATUS = ("candidate", "approved", "pinned", "retired")
RECEIPT_VERDICT = ("pass", "fail", "inconclusive")
APPROVAL_DECISION = ("accept", "reject")

# (?![\s\S]) 表示真正的字符串末尾；$ 会放过末尾换行，导致 Schema 比 Python 松。
# 这里也能用于 JSON Schema 的正则，不依赖 Python 专属的 \Z。
_SCOPE_PATTERN = r"^(?:user|(?:project|session):[^\r\n]*\S[^\r\n]*)(?![\s\S])"
_ARTIFACT_REF_PATTERN = r"^[^\r\n]+@[1-9][0-9]*(?![\s\S])"
_HASH_PATTERN = r"^[0-9a-f]{64}(?![\s\S])"


def _default_user_state() -> dict:
    return {"saved": None, "read": None, "hidden": None, "rating": None}


def _invalid(name: str, value: Any, expected: str) -> None:
    raise ValueError(f"字段 {name} 应为{expected}，收到 {value!r}")


def _string(value: Any, name: str) -> None:
    if not isinstance(value, str):
        _invalid(name, value, "字符串")


def _optional_string(value: Any, name: str) -> None:
    if value is not None:
        _string(value, name)


def _integer(value: Any, name: str) -> None:
    # bool 是 int 的子类，但不是计数、评分或版本号。
    if type(value) is not int:
        _invalid(name, value, "整数（不含布尔值）")


def _enum(value: Any, name: str, choices: tuple[str, ...]) -> None:
    if not isinstance(value, str) or value not in choices:
        _invalid(name, value, f"枚举 {choices!r} 之一")


def _list(value: Any, name: str) -> None:
    if not isinstance(value, list):
        _invalid(name, value, "列表")


def _strings(value: Any, name: str) -> None:
    _list(value, name)
    for index, item in enumerate(value):
        _string(item, f"{name}[{index}]")


def _json_value(value: Any, name: str) -> None:
    """不偷偷把 tuple、非字符串键或 NaN 转成另一种数据。"""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            _invalid(name, value, "有限 JSON 数值")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _json_value(item, f"{name}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _string(key, f"{name} 的键")
            _json_value(item, f"{name}.{key}")
        return
    _invalid(name, value, "JSON 可序列化值")


def _dict(value: Any, name: str) -> None:
    if not isinstance(value, dict):
        _invalid(name, value, "字典")
    try:
        _json_value(value, name)
    except RecursionError as exc:
        raise ValueError(f"字段 {name} 收到循环引用或嵌套过深的字典") from exc


def _keys(value: dict, name: str, allowed: tuple[str, ...], required: tuple[str, ...]) -> None:
    for key in required:
        if key not in value:
            raise ValueError(f"字段 {name}.{key} 缺少必需键，收到 {value!r}")
    for key in value:
        if key not in allowed:
            _invalid(f"{name}.{key}", value[key], f"约定的键 {allowed!r}")


def _record_values(d: Any, cls: type) -> dict:
    """只收本记录的字段；顶层多余键忽略，缺必需键统一报 ValueError。"""
    if not isinstance(d, dict):
        _invalid(cls.__name__, d, "字典")
    result = {}
    for item in fields(cls):
        if item.name in d:
            result[item.name] = d[item.name]
        elif item.default is MISSING and item.default_factory is MISSING:
            raise ValueError(f"字段 {item.name} 缺少必需键，收到 <缺失>")
    return result


@dataclass
class Paper:
    """库内论文；paper_id 不规范化，aliases 才承载跨来源的规范别名。"""

    paper_id: str
    title: str
    abstract: str | None = None
    year: int | None = None
    venue: str | None = None
    url: str | None = None
    source: str | None = None
    authors: list[str] = field(default_factory=list)
    added_at: str | None = None
    version: int | None = None
    aliases: list[str] = field(default_factory=list)
    user_state: dict = field(default_factory=_default_user_state)
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        _string(self.paper_id, "paper_id")
        _string(self.title, "title")
        for name in ("abstract", "venue", "url", "source", "added_at"):
            _optional_string(getattr(self, name), name)
        for name in ("year", "version"):
            value = getattr(self, name)
            if value is not None:
                _integer(value, name)
        _strings(self.authors, "authors")
        _strings(self.aliases, "aliases")
        self.aliases = sorted(set(self.aliases) - {self.paper_id})
        _dict(self.meta, "meta")
        _dict(self.user_state, "user_state")
        state_keys = ("saved", "read", "hidden", "rating")
        optional_keys = ('not_interested', 'not_interested_reason', 'meeting', 'projects')
        _keys(self.user_state, "user_state", state_keys + optional_keys, state_keys)
        for name in ("saved", "read", "hidden", "not_interested", "not_interested_reason", "meeting"):
            _optional_string(self.user_state.get(name), f"user_state.{name}")
        if 'projects' in self.user_state:
            _strings(self.user_state['projects'], 'user_state.projects')
        rating = self.user_state["rating"]
        if rating is not None:
            _integer(rating, "user_state.rating")
            if not 1 <= rating <= 5:
                _invalid("user_state.rating", rating, "1–5 的整数或 None")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Paper:
        return cls(**_record_values(d, cls))


def paper_from_row(row: Any, authors: list[str] | None = None,
                   user_state: dict | None = None) -> Paper:
    """papers 行 → Paper；不查数据库，作者由调用方按 position 排序传入。

    sqlite3.Row 没有 get()，先转 dict。meta_json 损坏时保留诊断，论文仍可读。
    判 arXiv 形态直接复用既有判据（虽是私有常量），不另写一份正则。
    """
    from db.arxiv_source import _ARXIV_FORM_RE, base_arxiv_id, version_of  # noqa: PLC0415  懒加载防环

    try:
        data = dict(row)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"字段 row 应为 papers 行，收到 {row!r}") from exc
    raw = data.get("meta_json", "{}")
    if raw is None:
        meta = {}
    else:
        try:
            meta = json.loads(raw)
            _dict(meta, "meta_json")
        except (TypeError, ValueError, RecursionError) as exc:
            meta = {"_meta_json_error": f"meta_json 解析失败：{exc}"}
    values = {"meta": meta}
    if "id" in data:
        values["paper_id"] = data["id"]
    for name in ("title", "abstract", "year", "venue", "url", "source", "added_at"):
        if name in data:
            values[name] = data[name]
    paper = Paper.from_dict(values)
    aliases = []
    if _ARXIV_FORM_RE.match(paper.paper_id.strip()):
        paper.version = version_of(paper.paper_id)
        aliases.append(f"arxiv:{base_arxiv_id(paper.paper_id)}")
    doi = meta.get("doi")
    if isinstance(doi, str) and doi.strip():
        aliases.append(f"doi:{doi.strip().lower()}")
    values.update(paper_id=paper.paper_id, version=paper.version, aliases=aliases)
    values["authors"] = [] if authors is None else authors
    values["user_state"] = _default_user_state() if user_state is None else user_state
    return Paper.from_dict(values)


@dataclass
class MemoryItem:
    """带信任边界的记忆；external 不得直接成为 active。

    用户确认外部记忆时，新建 trust="user"、supersedes=<旧 id> 的记录，
    provenance 保留原来的论文或运行；不要原地把 external 改成 active。
    """

    id: str
    scope: str
    kind: str
    content: str
    trust: str
    created_at: str
    provenance: dict = field(default_factory=dict)
    status: str = "active"
    supersedes: str | None = None
    last_used_at: str | None = None

    def __post_init__(self) -> None:
        for name in ("id", "scope", "content", "created_at"):
            _string(getattr(self, name), name)
        if re.fullmatch(_SCOPE_PATTERN, self.scope) is None:
            _invalid("scope", self.scope, "user、project:<非空名> 或 session:<非空 id>")
        if not self.content.strip():
            _invalid("content", self.content, "非空字符串")
        _enum(self.kind, "kind", MEMORY_KIND)
        _enum(self.trust, "trust", MEMORY_TRUST)
        _enum(self.status, "status", MEMORY_STATUS)
        if self.trust == "external" and self.status == "active":
            _invalid("status", self.status, "trust='external' 时的 quarantined 或 retired")
        _optional_string(self.supersedes, "supersedes")
        _optional_string(self.last_used_at, "last_used_at")
        _dict(self.provenance, "provenance")
        _keys(self.provenance, "provenance", ("author", "paper_id", "run_id", "note", "version"), ())
        for name, value in self.provenance.items():
            _string(value, f"provenance.{name}")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> MemoryItem:
        return cls(**_record_values(d, cls))


def scope_for_layer(layer: str, session_id: str | None = None,
                    project: str | None = None) -> str:
    """只映射作用域，不从层级推断 kind、trust 或 status。"""
    if layer == "long":
        return "user"
    if layer == "short":
        _string(session_id, "session_id")
        scope = f"session:{session_id}"
    elif layer == "mid":
        _string(project, "project")
        scope = f"project:{project}"
    else:
        _invalid("layer", layer, "short、mid 或 long")
    if re.fullmatch(_SCOPE_PATTERN, scope) is None:
        _invalid("session_id" if layer == "short" else "project", scope.split(":", 1)[1],
                 "非空且不含换行的字符串")
    return scope


@dataclass
class RunEvent:
    """一次工具、模型、步骤或闸门事件。

    infra_error 指上游 429、5xx、529、请求超时等基础设施故障，与任务本身
    失败 task_error 分开记；自我改进的判定只看 task_error，infra_error 的运行要重跑。
    """

    event_id: str
    run_id: str
    ts: str
    actor: str
    kind: str
    name: str
    status: str
    parent_run_id: str | None = None
    error: str | None = None
    tokens_in: int | None = None
    tokens_cached: int | None = None
    tokens_out: int | None = None
    tokens_reasoning: int | None = None
    cost: float | None = None
    latency_ms: int | None = None
    artifacts: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name in ("event_id", "run_id", "ts", "actor", "name"):
            _string(getattr(self, name), name)
        _enum(self.kind, "kind", RUN_EVENT_KIND)
        _enum(self.status, "status", RUN_EVENT_STATUS)
        _optional_string(self.parent_run_id, "parent_run_id")
        _optional_string(self.error, "error")
        if self.error is not None and len(self.error) > 500:
            # 省略号算在 500 字符内，避免截断后再超过上限。
            self.error = self.error[:499] + "…"
        for name in ("tokens_in", "tokens_cached", "tokens_out", "tokens_reasoning",
                     "latency_ms"):
            value = getattr(self, name)
            if value is not None:
                _integer(value, name)
                if value < 0:
                    _invalid(name, value, "非负整数或 None")
        if self.cost is not None:
            if type(self.cost) not in (int, float):
                _invalid("cost", self.cost, "非负有限数值或 None")
            _json_value(self.cost, "cost")
            if self.cost < 0:
                _invalid("cost", self.cost, "非负有限数值或 None")
        _strings(self.artifacts, "artifacts")
        for index, ref in enumerate(self.artifacts):
            if re.fullmatch(_ARTIFACT_REF_PATTERN, ref) is None:
                _invalid(f"artifacts[{index}]", ref, "<artifact_id>@<正整数>")
        _strings(self.tags, "tags")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> RunEvent:
        return cls(**_record_values(d, cls))


@dataclass
class Artifact:
    """版本化产物；pinned 是“坏版本钉住”，永远不会被自动选中。

    使用方只读 approved；本记录不实现选择器，也不自动升级审批状态。
    """

    artifact_id: str
    kind: str
    version: int
    content_hash: str
    parent: int | None = None
    status: str = "candidate"
    receipts: list[dict] = field(default_factory=list)
    approvals: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        _string(self.artifact_id, "artifact_id")
        _enum(self.kind, "kind", ARTIFACT_KIND)
        _enum(self.status, "status", ARTIFACT_STATUS)
        _integer(self.version, "version")
        if self.version < 1:
            _invalid("version", self.version, "大于等于 1 的整数")
        if re.fullmatch(_ARTIFACT_REF_PATTERN, f"{self.artifact_id}@{self.version}") is None:
            _invalid("artifact_id", self.artifact_id, "非空且不含换行的产物 id")
        if self.parent is not None:
            _integer(self.parent, "parent")
            if self.parent >= self.version:
                _invalid("parent", self.parent, f"小于 version={self.version} 的整数或 None")
        _string(self.content_hash, "content_hash")
        if re.fullmatch(_HASH_PATTERN, self.content_hash) is None:
            _invalid("content_hash", self.content_hash, "64 位小写十六进制 sha256")
        _list(self.receipts, "receipts")
        receipt_keys = ("run_id", "prereg_hash", "verdict")
        for index, receipt in enumerate(self.receipts):
            name = f"receipts[{index}]"
            _dict(receipt, name)
            _keys(receipt, name, receipt_keys, receipt_keys)
            _string(receipt["run_id"], f"{name}.run_id")
            _string(receipt["prereg_hash"], f"{name}.prereg_hash")
            _enum(receipt["verdict"], f"{name}.verdict", RECEIPT_VERDICT)
        _list(self.approvals, "approvals")
        approval_keys = ("by", "at", "decision", "note")
        for index, approval in enumerate(self.approvals):
            name = f"approvals[{index}]"
            _dict(approval, name)
            _keys(approval, name, approval_keys, approval_keys)
            for key in ("by", "at", "note"):
                _string(approval[key], f"{name}.{key}")
            _enum(approval["decision"], f"{name}.decision", APPROVAL_DECISION)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Artifact:
        return cls(**_record_values(d, cls))


def artifact_ref(artifact: Artifact) -> str:
    """产物版本引用，与 RunEvent.artifacts 的格式相同。"""
    return f"{artifact.artifact_id}@{artifact.version}"


# 手写 Schema 与 dataclass 各自陈述字段，测试比较两者，避免从同一处生成的假一致。
PAPER_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "paper_id": {"type": "string"},
        "title": {"type": "string"},
        "abstract": {"type": ["string", "null"]},
        "year": {"type": ["integer", "null"]},
        "venue": {"type": ["string", "null"]},
        "url": {"type": ["string", "null"]},
        "source": {"type": ["string", "null"]},
        "authors": {"type": "array", "items": {"type": "string"}, "default": []},
        "added_at": {"type": ["string", "null"]},
        "version": {"type": ["integer", "null"]},
        "aliases": {"type": "array", "items": {"type": "string"},
                    "uniqueItems": True, "default": []},
        "user_state": {
            "type": "object",
            "properties": {
                "saved": {"type": ["string", "null"]},
                "read": {"type": ["string", "null"]},
                "hidden": {"type": ["string", "null"]},
                "rating": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
                "not_interested": {"type": ["string", "null"]},
                "not_interested_reason": {"type": ["string", "null"]},
                "meeting": {"type": ["string", "null"]},
                "projects": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["saved", "read", "hidden", "rating"],
            "additionalProperties": False,
            "default": _default_user_state(),
        },
        "meta": {"type": "object", "default": {}},
    },
    "required": ["paper_id", "title"],
    "additionalProperties": False,
}

MEMORY_ITEM_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "scope": {"type": "string", "pattern": _SCOPE_PATTERN},
        "kind": {"type": "string", "enum": list(MEMORY_KIND)},
        "content": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "provenance": {
            "type": "object",
            "properties": {
                "author": {"type": "string"},
                "paper_id": {"type": "string"},
                "run_id": {"type": "string"},
                "note": {"type": "string"},
                "version": {"type": "string"},
            },
            "additionalProperties": False,
            "default": {},
        },
        "trust": {"type": "string", "enum": list(MEMORY_TRUST)},
        "status": {"type": "string", "enum": list(MEMORY_STATUS), "default": "active"},
        "supersedes": {"type": ["string", "null"]},
        "created_at": {"type": "string"},
        "last_used_at": {"type": ["string", "null"]},
    },
    "required": ["id", "scope", "kind", "content", "trust", "created_at"],
    "additionalProperties": False,
    # 省略 status 时默认 active，也不能让 external 通过。
    "if": {"properties": {"trust": {"const": "external"}}, "required": ["trust"]},
    "then": {"required": ["status"], "properties": {
        "status": {"not": {"const": "active"}},
    }},
}

RUN_EVENT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "event_id": {"type": "string"},
        "run_id": {"type": "string"},
        "parent_run_id": {"type": ["string", "null"]},
        "ts": {"type": "string"},
        "actor": {"type": "string"},
        "kind": {"type": "string", "enum": list(RUN_EVENT_KIND)},
        "name": {"type": "string"},
        "status": {"type": "string", "enum": list(RUN_EVENT_STATUS)},
        "error": {"type": ["string", "null"], "maxLength": 500},
        "tokens_in": {"type": ["integer", "null"], "minimum": 0},
        "tokens_cached": {"type": ["integer", "null"], "minimum": 0},
        "tokens_out": {"type": ["integer", "null"], "minimum": 0},
        "tokens_reasoning": {"type": ["integer", "null"], "minimum": 0},
        "cost": {"type": ["number", "null"], "minimum": 0},
        "latency_ms": {"type": ["integer", "null"], "minimum": 0},
        "artifacts": {"type": "array", "items": {
            "type": "string", "pattern": _ARTIFACT_REF_PATTERN,
        }, "default": []},
        "tags": {"type": "array", "items": {"type": "string"}, "default": []},
    },
    "required": ["event_id", "run_id", "ts", "actor", "kind", "name", "status"],
    "additionalProperties": False,
}

ARTIFACT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "artifact_id": {"type": "string", "minLength": 1,
                        "pattern": r"^[^\r\n]+(?![\s\S])"},
        "kind": {"type": "string", "enum": list(ARTIFACT_KIND)},
        "version": {"type": "integer", "minimum": 1},
        "parent": {"type": ["integer", "null"],
                   "description": "有值时必须小于 version；跨字段比较由 Python 校验。"},
        "content_hash": {"type": "string", "minLength": 64, "maxLength": 64,
                         "pattern": _HASH_PATTERN},
        "status": {"type": "string", "enum": list(ARTIFACT_STATUS), "default": "candidate"},
        "receipts": {
            "type": "array", "default": [],
            "items": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "prereg_hash": {"type": "string"},
                    "verdict": {"type": "string", "enum": list(RECEIPT_VERDICT)},
                },
                "required": ["run_id", "prereg_hash", "verdict"],
                "additionalProperties": False,
            },
        },
        "approvals": {
            "type": "array", "default": [],
            "items": {
                "type": "object",
                "properties": {
                    "by": {"type": "string"},
                    "at": {"type": "string"},
                    "decision": {"type": "string", "enum": list(APPROVAL_DECISION)},
                    "note": {"type": "string"},
                },
                "required": ["by", "at", "decision", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["artifact_id", "kind", "version", "content_hash"],
    "additionalProperties": False,
}
