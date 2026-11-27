"""调度记录；时间保留调用方字符串，权限与状态在记录边界校验。"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256

from core.records import (
    _ARTIFACT_REF_PATTERN, _HASH_PATTERN, _dict, _enum, _integer, _invalid,
    _json_value, _keys, _list, _optional_string, _record_values, _string, _strings,
)

TRIGGER_SOURCES = ("server_log", "task_status", "manual")
DISPOSITION_STATES = ("filtered", "queued", "decided")
TICKET_KINDS = ("small", "task")
TICKET_STATES = ("open", "ended")
TICKET_END_BY = ("router", "human", "executor")
TICKET_OUTCOMES = ("completed", "failed", "stopped", "rejected")
STEP_KINDS = ("exec", "gate")
STEP_STATUSES = ("pending", "running", "done", "failed", "rejected", "skipped")
DECISION_KINDS = ("accept", "ignore", "stop", "gate")
GATE_OUTCOMES = ("approved", "rejected")
EFFECT_KINDS = ("launch", "cancel", "reply")
MESSAGE_PURPOSES = ("notify", "ask")
MESSAGE_CHANNELS = ("inbox",)
MESSAGE_STATUSES = ("pending", "sent", "dropped")
ATTENTION_VERDICTS = ("necessary", "unnecessary")
EXECUTOR_AGENTS = ("codex", "fake")
RUN_STATES = ("running", "ended")
STOP_REASONS = ("completed", "failed", "infra_error", "cancelled", "interrupted")
SANDBOXES = ("read-only", "workspace-write")
USAGE_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
              "output_tokens", "reasoning_output_tokens")


def key(*parts: str) -> str:
    """按有序 JSON 编码生成稳定的 32 位标识，避免拼接歧义。"""
    for part in parts:
        _string(part, "parts")
    return sha256(json.dumps(list(parts), ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


def now_ts() -> str:
    """UTC 毫秒时间；固定以 +00:00 结尾。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _boolean(value, name: str) -> None:
    if type(value) is not bool:
        _invalid(name, value, "布尔值")


def _nonnegative(value, name: str) -> None:
    _integer(value, name)
    if value < 0:
        _invalid(name, value, "非负整数")


def _hash(value, name: str) -> None:
    _string(value, name)
    if re.fullmatch(_HASH_PATTERN, value) is None:
        _invalid(name, value, "64 位小写十六进制 sha256")


def _policy_version(value, name: str) -> None:
    _string(value, name)
    if re.fullmatch(_ARTIFACT_REF_PATTERN, value) is None:
        _invalid(name, value, "<id>@<正整数>")


def _file_ref(value, name: str) -> None:
    _dict(value, name)
    _keys(value, name, ("path", "sha256"), ("path", "sha256"))
    _string(value["path"], f"{name}.path")
    _hash(value["sha256"], f"{name}.sha256")


def check_policy(policy: dict) -> dict:
    """不可信输入与外发、联网搜索互斥；返回原策略。"""
    _dict(policy, "policy")
    names = ("sandbox", "web_search", "outbound", "untrusted_input")
    _keys(policy, "policy", names, names)
    _enum(policy["sandbox"], "policy.sandbox", SANDBOXES)
    for name in names[1:]:
        _boolean(policy[name], f"policy.{name}")
    if policy["untrusted_input"] and (policy["outbound"] or policy["web_search"]):
        raise ValueError("读不可信内容的运行不能对外发送或联网搜索")
    return policy


def _mandate(value: dict) -> None:
    _dict(value, "mandate")
    required = ("policy_version", "rules", "actor", "scope", "basis", "limits")
    _keys(value, "mandate", (*required, "task_md"), required)
    _policy_version(value["policy_version"], "mandate.policy_version")
    _strings(value["rules"], "mandate.rules")
    for name in ("actor", "scope"):
        _string(value[name], f"mandate.{name}")
        if not value[name]:
            _invalid(f"mandate.{name}", value[name], "非空字符串")
    basis = value["basis"]
    _dict(basis, "mandate.basis")
    _keys(basis, "mandate.basis", ("source", "trigger_id"), ("source", "trigger_id"))
    for name in basis:
        _string(basis[name], f"mandate.basis.{name}")
    limits = value["limits"]
    _dict(limits, "mandate.limits")
    _keys(limits, "mandate.limits", ("sandbox_max", "outbound"), ("sandbox_max", "outbound"))
    _enum(limits["sandbox_max"], "mandate.limits.sandbox_max", SANDBOXES)
    _boolean(limits["outbound"], "mandate.limits.outbound")
    if "task_md" in value:
        _file_ref(value["task_md"], "mandate.task_md")


@dataclass
class Trigger:
    """来源事件；标识只依赖来源及其原生 id。"""

    trigger_id: str
    source: str
    thread: str
    actor: str
    human: bool
    at: str
    text: str
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("trigger_id", "thread", "actor", "at", "text"):
            _string(getattr(self, name), name)
        _enum(self.source, "source", TRIGGER_SOURCES)
        prefix = f"{self.source}:"
        if not self.thread.startswith(prefix) or len(self.thread) == len(prefix):
            _invalid("thread", self.thread, f"以 {prefix} 开头且后面非空的字符串")
        _boolean(self.human, "human")
        _dict(self.meta, "meta")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Trigger:
        return cls(**_record_values(d, cls))


def new_trigger(source, native_id, thread, actor, human, text, meta=None, at=None) -> Trigger:
    """从来源原生 id 构造事件，重收事件会得到同一标识。"""
    return Trigger(key(source, native_id), source, thread, actor, human,
                   now_ts() if at is None else at, text, {} if meta is None else meta)


@dataclass
class Disposition:
    """事件去向；重排队不丢失既有分发记录。"""

    trigger_id: str
    state: str
    updated_at: str
    filtered_reason: str | None = None
    decision_id: str | None = None
    fanout: list[str] = field(default_factory=list)
    requeued: bool = False

    def __post_init__(self) -> None:
        _string(self.trigger_id, "trigger_id")
        _enum(self.state, "state", DISPOSITION_STATES)
        _string(self.updated_at, "updated_at")
        _optional_string(self.filtered_reason, "filtered_reason")
        _optional_string(self.decision_id, "decision_id")
        _strings(self.fanout, "fanout")
        _boolean(self.requeued, "requeued")
        if ((self.state == "filtered") != (self.filtered_reason is not None)
                or self.filtered_reason == ""):
            raise ValueError("filtered 状态必须且只能带非空 filtered_reason")
        if self.decision_id is not None and self.state != "decided":
            raise ValueError("decision_id 只能出现在 decided 状态")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Disposition:
        return cls(**_record_values(d, cls))


@dataclass
class Step:
    """工单步骤；执行引用运行，人工闸门引用决定。"""

    step_id: str
    kind: str
    status: str = "pending"
    input_hash: str | None = None
    output_ref: dict | None = None
    run_id: str | None = None
    decision_id: str | None = None
    attempts: int = 0
    started_at: str | None = None
    ended_at: str | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        _string(self.step_id, "step_id")
        _enum(self.kind, "kind", STEP_KINDS)
        _enum(self.status, "status", STEP_STATUSES)
        if self.input_hash is not None:
            _hash(self.input_hash, "input_hash")
        if self.output_ref is not None:
            _file_ref(self.output_ref, "output_ref")
        for name in ("run_id", "decision_id", "started_at", "ended_at", "error"):
            _optional_string(getattr(self, name), name)
        _nonnegative(self.attempts, "attempts")
        if self.kind == "gate" and self.run_id is not None:
            raise ValueError("gate 步骤不能有 run_id")
        if self.kind == "exec" and self.decision_id is not None:
            raise ValueError("exec 步骤不能有 decision_id")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Step:
        return cls(**_record_values(d, cls))


@dataclass
class Ticket:
    """带授权依据、输入及可恢复步骤的工单。"""

    ticket_id: str
    title: str
    kind: str
    decision_id: str
    mandate: dict
    workdir: str
    created_at: str
    updated_at: str
    state: str = "open"
    flow: str | None = None
    steps: list[Step] = field(default_factory=list)
    threads: list[str] = field(default_factory=list)
    inputs: list[dict] = field(default_factory=list)
    ended: dict | None = None

    def __post_init__(self) -> None:
        for name in ("ticket_id", "title", "decision_id", "workdir", "created_at", "updated_at"):
            _string(getattr(self, name), name)
        _enum(self.kind, "kind", TICKET_KINDS)
        _enum(self.state, "state", TICKET_STATES)
        _optional_string(self.flow, "flow")
        _mandate(self.mandate)
        _list(self.steps, "steps")
        for step in self.steps:
            if not isinstance(step, Step):
                _invalid("steps", step, "Step 记录")
            _json_value(step.to_dict(), "steps")
        _strings(self.threads, "threads")
        _list(self.inputs, "inputs")
        for item in self.inputs:
            _dict(item, "inputs")
            names = ("trigger_id", "at", "human")
            _keys(item, "inputs", names, names)
            _string(item["trigger_id"], "inputs.trigger_id")
            _string(item["at"], "inputs.at")
            _boolean(item["human"], "inputs.human")
        if self.ended is not None:
            _dict(self.ended, "ended")
            names = ("at", "by", "outcome", "reason")
            _keys(self.ended, "ended", names, names)
            _string(self.ended["at"], "ended.at")
            _enum(self.ended["by"], "ended.by", TICKET_END_BY)
            _enum(self.ended["outcome"], "ended.outcome", TICKET_OUTCOMES)
            _optional_string(self.ended["reason"], "ended.reason")
        if (self.state == "ended") != (self.ended is not None):
            raise ValueError("工单 ended 状态与 ended 记录必须同时存在")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Ticket:
        values = _record_values(d, cls)
        if "steps" in values:
            _list(values["steps"], "steps")
            values["steps"] = [Step.from_dict(step) for step in values["steps"]]
        return cls(**values)


@dataclass
class Decision:
    """路由决定或人工闸门；只有闸门能记录审批结果。"""

    decision_id: str
    kind: str
    policy_version: str
    created_at: str
    reason: list[dict] = field(default_factory=list)
    thread: str | None = None
    trigger_ids: list[str] = field(default_factory=list)
    ticket_id: str | None = None
    step_id: str | None = None
    outcome: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None

    def __post_init__(self) -> None:
        _string(self.decision_id, "decision_id")
        _enum(self.kind, "kind", DECISION_KINDS)
        _policy_version(self.policy_version, "policy_version")
        _string(self.created_at, "created_at")
        _list(self.reason, "reason")
        for item in self.reason:
            _dict(item, "reason")
            _keys(item, "reason", ("code", "values", "trigger_id"), ("code",))
            _string(item["code"], "reason.code")
            if "values" in item:
                _dict(item["values"], "reason.values")
                for value in item["values"].values():
                    _string(value, "reason.values")
            if "trigger_id" in item:
                _string(item["trigger_id"], "reason.trigger_id")
        _strings(self.trigger_ids, "trigger_ids")
        for name in ("thread", "ticket_id", "step_id", "outcome", "decided_by", "decided_at"):
            _optional_string(getattr(self, name), name)
        if self.kind == "gate":
            if self.thread is not None or self.trigger_ids or not self.ticket_id or not self.step_id:
                raise ValueError("gate 必须有 ticket_id、step_id，且 thread、trigger_ids 为空")
            if self.outcome is not None:
                _enum(self.outcome, "outcome", GATE_OUTCOMES)
            if ((self.outcome is None) != (self.decided_by is None)
                    or (self.outcome is None) != (self.decided_at is None)):
                raise ValueError("gate 的 outcome、decided_by、decided_at 必须同时为空或非空")
        else:
            if not self.thread or not self.trigger_ids or self.step_id is not None:
                raise ValueError("路由决定必须有 thread、trigger_ids，且 step_id 为空")
            if any(value is not None for value in (self.outcome, self.decided_by, self.decided_at)):
                raise ValueError("非 gate 决定不能带审批结果")
            if self.kind in ("accept", "stop") and not self.ticket_id:
                raise ValueError("accept、stop 决定必须有 ticket_id")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Decision:
        return cls(**_record_values(d, cls))


@dataclass
class Effect:
    """持久副作用；generation 防止旧执行结果删除新载荷。"""

    kind: str
    key: str
    payload: dict
    seq: int
    due_ms: int
    since: str
    generation: int = 0
    attempts: int = 0
    error: str = ""

    def __post_init__(self) -> None:
        _enum(self.kind, "kind", EFFECT_KINDS)
        _string(self.key, "key")
        _dict(self.payload, "payload")
        for name in ("seq", "due_ms", "generation", "attempts"):
            _nonnegative(getattr(self, name), name)
        _string(self.since, "since")
        _string(self.error, "error")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Effect:
        return cls(**_record_values(d, cls))


@dataclass
class OutboxMessage:
    """发件收据；送达时写注意力台账。"""

    message_id: str
    purpose: str
    text: str
    created_at: str
    channel: str = "inbox"
    status: str = "pending"
    ticket_id: str | None = None
    decision_id: str | None = None
    sent_at: str | None = None
    dropped_reason: str | None = None

    def __post_init__(self) -> None:
        for name in ("message_id", "text", "created_at"):
            _string(getattr(self, name), name)
        if not self.text:
            _invalid("text", self.text, "非空字符串")
        _enum(self.purpose, "purpose", MESSAGE_PURPOSES)
        _enum(self.channel, "channel", MESSAGE_CHANNELS)
        _enum(self.status, "status", MESSAGE_STATUSES)
        for name in ("ticket_id", "decision_id", "sent_at", "dropped_reason"):
            _optional_string(getattr(self, name), name)
        if self.purpose == "ask" and not self.decision_id:
            raise ValueError("ask 消息必须有 decision_id")
        if (self.status == "sent") != (self.sent_at is not None) or self.sent_at == "":
            raise ValueError("sent 状态必须且只能带非空 sent_at")
        if ((self.status == "dropped") != (self.dropped_reason is not None)
                or self.dropped_reason == ""):
            raise ValueError("dropped 状态必须且只能带非空 dropped_reason")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> OutboxMessage:
        return cls(**_record_values(d, cls))


def message_id_for(ticket_id, purpose, ref) -> str:
    """同一工单、用途与引用只生成一条消息。"""
    return key("message", ticket_id or "", purpose, ref)


@dataclass
class AttentionFeedback:
    """用户对一次消息打扰的追加标注。"""

    message_id: str
    verdict: str
    actor: str
    ts: str
    note: str | None = None
    id: int | None = None

    def __post_init__(self) -> None:
        for name in ("message_id", "actor", "ts"):
            _string(getattr(self, name), name)
        _enum(self.verdict, "verdict", ATTENTION_VERDICTS)
        _optional_string(self.note, "note")
        if self.id is not None:
            _integer(self.id, "id")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> AttentionFeedback:
        return cls(**_record_values(d, cls))


@dataclass
class ExecutorRun:
    """执行者运行与临时令牌；未知用量保留 None。"""

    run_id: str
    agent: str
    workdir: str
    policy: dict
    started_at: str
    state: str = "running"
    ticket_id: str | None = None
    step_id: str | None = None
    agent_version: str | None = None
    token_hash: str | None = None
    token_revoked_at: str | None = None
    pid: int | None = None
    stop_reason: str | None = None
    exit_code: int | None = None
    usage: dict | None = None
    session_id: str | None = None
    last_message: str | None = None
    events_path: str | None = None
    ended_at: str | None = None
    artifacts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name in ("run_id", "workdir", "started_at"):
            _string(getattr(self, name), name)
        _enum(self.agent, "agent", EXECUTOR_AGENTS)
        _enum(self.state, "state", RUN_STATES)
        check_policy(self.policy)
        for name in ("ticket_id", "step_id", "agent_version", "token_revoked_at",
                     "session_id", "last_message", "events_path", "ended_at"):
            _optional_string(getattr(self, name), name)
        if self.token_hash is not None:
            _hash(self.token_hash, "token_hash")
        if self.pid is not None:
            _nonnegative(self.pid, "pid")
        if self.exit_code is not None:
            _integer(self.exit_code, "exit_code")
        if self.stop_reason is not None:
            _enum(self.stop_reason, "stop_reason", STOP_REASONS)
        if ((self.state == "ended") != (self.stop_reason is not None)
                or (self.state == "ended") != (self.ended_at is not None)
                or self.ended_at == ""):
            raise ValueError("ended 状态必须且只能同时带 stop_reason 和非空 ended_at")
        if self.usage is not None:
            _dict(self.usage, "usage")
            _keys(self.usage, "usage", USAGE_KEYS, ())
            for name, value in self.usage.items():
                _nonnegative(value, f"usage.{name}")
        _strings(self.artifacts, "artifacts")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> ExecutorRun:
        return cls(**_record_values(d, cls))
