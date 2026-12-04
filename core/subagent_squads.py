"""自定义子智能体、协作编排和本地运行记录。"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from itertools import combinations
from pathlib import Path

from core.async_stream import StreamControl, StreamStopped, supported_kwargs
from core.paths import data_root
from core.runtime_relay_client import redact_relay_secrets

SUPPORTED_PROVIDERS = (
    "active", "antigravity_cli", "codex_cli", "minimax_code", "claude_code",
    "pi_cli", "hermes_cli", "custom_cli",
    "ollama", "llama_cpp", "openai", "anthropic",
)
EXECUTION_MODES = ("chat", "workspace_ro", "workspace_rw")
EFFORT_LEVELS = ("", "none", "minimal", "low", "medium", "high", "xhigh", "max")
COORDINATION_MODES = ("parallel_synthesize", "sequential_pipeline", "roundtable_debate")
_MERGE_SUGGESTION_PROVIDERS = tuple(provider for provider in SUPPORTED_PROVIDERS if provider != "custom_cli")

_CLI_COLUMNS = {
    "cli_binary": "TEXT NOT NULL DEFAULT ''",
    "cli_args_json": "TEXT NOT NULL DEFAULT '[]'",
    "cli_input_mode": "TEXT NOT NULL DEFAULT 'stdin'",
    "cli_output_mode": "TEXT NOT NULL DEFAULT 'text'",
}
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS subagents (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    system_prompt TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'active',
    model TEXT NOT NULL DEFAULT '',
    base_url TEXT NOT NULL DEFAULT '',
    api_key TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    execution_mode TEXT NOT NULL DEFAULT 'chat',
    tags_json TEXT NOT NULL DEFAULT '[]',
    archived INTEGER NOT NULL DEFAULT 0,
    merged_into TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    {", ".join(f"{column} {definition}" for column, definition in _CLI_COLUMNS.items())}
);
CREATE UNIQUE INDEX IF NOT EXISTS subagents_active_name
    ON subagents(name COLLATE CASEFOLD) WHERE archived = 0;
CREATE TABLE IF NOT EXISTS squads (
    squad_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    coordination_mode TEXT NOT NULL DEFAULT 'parallel_synthesize',
    member_agent_ids_json TEXT NOT NULL,
    leader_agent_id TEXT NOT NULL DEFAULT '',
    max_rounds INTEGER NOT NULL DEFAULT 2,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    target_name TEXT NOT NULL,
    coordination_mode TEXT NOT NULL DEFAULT '',
    task TEXT NOT NULL,
    workdir TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    final_output TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at DESC);
CREATE TABLE IF NOT EXISTS run_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    round_no INTEGER NOT NULL DEFAULT 1,
    phase TEXT NOT NULL,
    speaker_type TEXT NOT NULL,
    speaker_agent_id TEXT NOT NULL DEFAULT '',
    speaker_name TEXT NOT NULL,
    speaker_role TEXT NOT NULL DEFAULT '',
    recipient_name TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    thinking TEXT NOT NULL DEFAULT '',
    usage_json TEXT NOT NULL DEFAULT '{{}}',
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    created_at REAL NOT NULL,
    UNIQUE(run_id, seq)
);
"""

_AGENT_DEFAULTS = {
    "system_prompt": "", "provider": "active", "model": "", "base_url": "",
    "api_key": "", "reasoning_effort": "", "execution_mode": "chat", "tags": (),
    "cli_binary": "", "cli_args": (), "cli_input_mode": "stdin", "cli_output_mode": "text",
}
_SQUAD_DEFAULTS = {
    "description": "", "coordination_mode": "parallel_synthesize",
    "leader_agent_id": "", "max_rounds": 2,
}
_COORDINATOR = {
    **_AGENT_DEFAULTS, "agent_id": "", "name": "协调员", "role": "综合小队结论",
    "system_prompt": "你是小队协调员。依据成员陈述回答用户目标，标明重要分歧和不确定性。",
}
_BAD_WORKDIR = "工作目录无效，请选择具体项目目录"


def _id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _text(value, field, maximum=None, *, required=False):
    if not isinstance(value, str) or (maximum is not None and len(value) > maximum):
        raise ValueError(f"{field} 格式或长度无效")
    if required and not value.strip():
        raise ValueError(f"{field} 不能为空")
    return value


def _choice(value, field, choices):
    if value not in choices:
        raise ValueError(f"{field} 不受支持")
    return value


def _load_custom_cli():
    import importlib

    try:
        return importlib.import_module("core.custom_cli")
    except ModuleNotFoundError as exc:
        if exc.name != "core.custom_cli":
            raise
        return None


def _validate_cli_fields(cli_binary, cli_args, cli_input_mode, cli_output_mode, *, custom):
    _choice(cli_input_mode, "cli_input_mode", ("stdin", "arg"))
    _choice(cli_output_mode, "cli_output_mode", ("text", "jsonl"))
    if custom:
        module = _load_custom_cli()
        if module is not None:
            return module.validate_custom_cli_config(cli_binary, cli_args, cli_input_mode, cli_output_mode)
        if (not isinstance(cli_binary, str) or not cli_binary or cli_binary.startswith("-")
                or "\0" in cli_binary or any(char.isspace() for char in cli_binary)):
            raise ValueError("cli_binary 必须为不含空白的可执行文件名或路径，且不能以 - 开头")

    _text(cli_binary, "cli_binary")
    if not isinstance(cli_args, (list, tuple)) or any(not isinstance(arg, str) for arg in cli_args):
        raise ValueError("cli_args 必须为字符串列表")
    if custom and (len(cli_args) > 32 or any("\0" in arg for arg in cli_args)):
        raise ValueError("cli_args 最多包含 32 项且不能包含 NUL 字符")
    return {"cli_binary": cli_binary, "cli_args": list(cli_args),
            "cli_input_mode": cli_input_mode, "cli_output_mode": cli_output_mode}


def _string_list(values, field):
    if not isinstance(values, (list, tuple)) or any(
        not isinstance(value, str) or not value.strip() for value in values
    ):
        raise ValueError(f"{field} 必须为非空字符串列表")
    return list(dict.fromkeys(values))


def _unpack(row, *fields):
    result = dict(row)
    for field in fields:
        result[field] = json.loads(result.pop(f"{field}_json"))
    return result


def _public_agent(agent):
    return {**agent, "archived": bool(agent["archived"]), "has_api_key": bool(agent["api_key"]),
            "api_key": "***" if agent["api_key"] else ""}


def _clean(value, secrets=()):
    return redact_relay_secrets(str(value or ""), known_secrets=secrets)


def _clean_usage(usage, secrets):
    # 保留嵌套 token 明细和用量来源，清理供应商返回的自由文本。
    if isinstance(usage, dict):
        return {_clean(key, secrets): _clean_usage(value, secrets) for key, value in usage.items()}
    if isinstance(usage, list):
        return [_clean_usage(value, secrets) for value in usage]
    if isinstance(usage, str):
        return _clean(usage, secrets)
    if type(usage) in (bool, int) or (isinstance(usage, float) and math.isfinite(usage)):
        return usage
    return None


def _workspace(workdir):
    try:
        path = Path(workdir).expanduser().resolve(strict=True) if workdir else None
        if path and path.is_dir() and path.parent != path and path != Path.home().resolve():
            return str(path)
    except (OSError, RuntimeError, ValueError):
        pass
    raise ValueError(_BAD_WORKDIR)


def _execute_agent_call(agent, user_prompt, workdir, cancel_event, timeout=180):
    from app.backend.config import config
    from app.backend.llm_runtime import LLMTarget
    from core import cli_agents

    settings = config.llm
    active = agent["provider"] == "active"
    provider = settings.provider if active else agent["provider"]
    model = agent["model"]
    secrets = (agent["api_key"], settings.llm_api_key)
    start = time.monotonic()
    result = {"text": "", "thinking": "", "provider": provider, "model": model,
              "usage": {}, "elapsed_ms": 0, "status": "ok", "error": ""}
    if cancel_event.is_set():
        return dict(result, status="cancelled")

    custom = provider == "custom_cli"
    cli = cli_agents.is_cli_agent_provider(provider)
    workspace = (custom or cli) and agent["execution_mode"] != "chat"
    governed = active and agent["execution_mode"] == "chat" and not custom
    if workspace:
        workdir = _workspace(workdir)

    client, reason = None, ""
    try:
        if custom:
            result["model"] = model or agent["cli_binary"] or "custom_cli"
            module = _load_custom_cli()
            if module is None:
                raise ValueError("自定义 CLI 运行模块暂不可用")
            raw = module.run_custom_cli(
                agent["cli_binary"], agent["cli_args"], prompt=user_prompt, system_prompt=agent["system_prompt"],
                model=model, workdir=workdir if workspace else "", input_mode=agent["cli_input_mode"],
                output_mode=agent["cli_output_mode"], cancel_event=cancel_event, timeout=timeout,
            )
        elif cli:
            model = model or (settings.llm_model if active else "")
            result["model"] = model or cli_agents.CLI_AGENT_SPECS[provider]["default_model"]
            if workspace:
                full_task = f"{agent['system_prompt']}\n\n{user_prompt}".strip()
                raw = cli_agents.run_agent_task(
                    provider, full_task, workdir=workdir,
                    allow_write=agent["execution_mode"] == "workspace_rw",
                    timeout=timeout, model=model, cancel_event=cancel_event,
                )
            else:
                try:
                    client = cli_agents.CLIAgentClient(provider, model=model, timeout=timeout)
                except RuntimeError as exc:
                    if not governed:
                        raise
                    client, reason = None, str(exc)
        else:
            _choice(provider, "provider", ("ollama", "llama_cpp", "openai", "anthropic"))
            custom_url = agent["base_url"] if provider != "ollama" else ""
            base_url = custom_url or settings.llm_base_url
            key = agent["api_key"]
            if not key and (not custom_url or custom_url == settings.llm_base_url):
                key = settings.llm_api_key
            target = LLMTarget.from_settings({
                "provider": provider, "llm_base_url": base_url, "llm_api_key": key,
                "llm_model": model or settings.llm_model,
                "ollama_model": model or settings.ollama_model,
            })
            result["model"] = target.model
            client, reason = target.build_client()
            if hasattr(client, "timeout"):
                client.timeout = timeout

        if not custom and not workspace:
            options = {"reasoning_effort": agent["reasoning_effort"] or None, "cancel_event": cancel_event}
            if governed and (client is not None or not (agent["base_url"] or agent["api_key"])):
                from app.backend.chat import build_governed_llm_client

                client, gov_reason = build_governed_llm_client(
                    _base_client=client,
                    handoff_context={
                        "caller_agent": f"subagent:{agent.get('agent_id') or agent.get('name') or 'active'}",
                        "task_type": "subagent",
                        "goal": str(user_prompt or "")[:600],
                    },
                )
                reason = gov_reason or reason
                control = StreamControl()
                # 共用取消事件，让接力客户端在候选调用边界检查取消。
                control.stopped = cancel_event
                options["stream_control"] = control
            if client is None:
                raise ValueError(reason)
            chat = getattr(client, "chat_full", None) or client.chat
            raw = chat(agent["system_prompt"], user_prompt, **supported_kwargs(chat, options))

        raw = {"text": raw} if isinstance(raw, str) else raw
        result["text"] = _clean(raw.get("text") or raw.get("output"), secrets)
        result["thinking"] = _clean(raw.get("thinking"), secrets)
        active_model = ""
        if governed:
            actual_provider = getattr(client, "active_provider", "") or provider
            result["provider"] = actual_provider
            active_model = getattr(client, "active_model", "")
            if actual_provider != provider:
                result["relay_from"] = provider
        result["model"] = raw.get("reported_model") or raw.get("model") or active_model or result["model"]
        if isinstance(raw.get("usage"), dict):
            result["usage"] = _clean_usage(raw["usage"], secrets)
        if raw.get("cancelled") or raw.get("stop_reason") == "cancelled" or raw.get("status") == "cancelled":
            result["status"] = "cancelled"
        elif raw.get("ok") is False or raw.get("status") == "error" or raw.get("error") or not result["text"].strip():
            result.update(status="error", error=_clean(raw.get("error") or raw.get("stderr"), secrets)
                          or "模型调用失败或返回空内容")
    except StreamStopped:
        result["status"] = "cancelled"
    except Exception as exc:
        result.update(status="error", error=_clean(exc, secrets) or "模型调用失败")
    if cancel_event.is_set() or result["status"] == "cancelled":
        result.update(status="cancelled", error="", text="", thinking="")
    result["model"] = _clean(result["model"], secrets)
    result["elapsed_ms"] = int((time.monotonic() - start) * 1000)
    return result


class _RunFailed(Exception):
    pass


class _RunCancelled(Exception):
    pass


class SubagentSquadService:
    def __init__(self, db_path=None, *, max_active_runs=4):
        self.db_path = Path(db_path) if db_path is not None else data_root() / "subagent_squads.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self._lock = threading.RLock()
        self._active_runs: dict[str, threading.Event] = {}
        self._threads = {}
        self._max_active_runs = max_active_runs
        self._closed = False
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(subagents)")}
            for column, definition in _CLI_COLUMNS.items():
                if column not in columns:
                    db.execute(f"ALTER TABLE subagents ADD COLUMN {column} {definition}")

    @contextmanager
    def _db(self, *, write=False):
        with self._lock:
            db = sqlite3.connect(self.db_path)
            try:
                db.row_factory = sqlite3.Row
                db.create_collation("CASEFOLD", lambda a, b: (a.casefold() > b.casefold()) - (a.casefold() < b.casefold()))
                db.execute("PRAGMA foreign_keys=ON")
                with db:
                    if write:
                        db.execute("BEGIN IMMEDIATE")
                    yield db
            finally:
                db.close()

    @staticmethod
    def _row(db, table, id_column, key):
        row = db.execute(f"SELECT * FROM {table} WHERE {id_column} = ?", (key,)).fetchone()
        if row is None:
            raise KeyError("记录不存在")
        return row

    @classmethod
    def _agent(cls, db, agent_id, *, active=False):
        agent = _unpack(cls._row(db, "subagents", "agent_id", agent_id), "tags", "cli_args")
        if active and agent["archived"]:
            raise ValueError("子智能体已归档")
        return agent

    @classmethod
    def _squad(cls, db, squad_id):
        return _unpack(cls._row(db, "squads", "squad_id", squad_id), "member_agent_ids")

    @staticmethod
    def _save(db, table, id_column, key, fields, *, create=False):
        now = time.time()
        values = {**fields, "updated_at": now}
        if create:
            values.update({id_column: key, "created_at": now})
            placeholders = ", ".join("?" for _ in values)
            db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({placeholders})", tuple(values.values()))
        else:
            assignments = ", ".join(f"{field} = ?" for field in values)
            db.execute(f"UPDATE {table} SET {assignments} WHERE {id_column} = ?", (*values.values(), key))

    def list_agents(self, include_archived=False):
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM subagents WHERE archived = 0 OR ? ORDER BY created_at, agent_id",
                (bool(include_archived),),
            )
            return [_public_agent(_unpack(row, "tags", "cli_args")) for row in rows]

    def get_agent(self, agent_id):
        with self._db() as db:
            return _public_agent(self._agent(db, agent_id))

    def _save_agent(self, db, agent_id, fields, *, create=False):
        fields = dict(fields)
        fields["name"] = _text(fields["name"], "name", 80, required=True).strip()
        fields["role"] = _text(fields["role"], "role", 200, required=True).strip()
        for field, limit in (("system_prompt", 16000), ("model", 200), ("base_url", None), ("api_key", None)):
            fields[field] = _text(fields[field], field, limit)
        fields["base_url"] = fields["base_url"].strip()
        for field, options in (("provider", SUPPORTED_PROVIDERS), ("execution_mode", EXECUTION_MODES),
                               ("reasoning_effort", EFFORT_LEVELS)):
            _choice(fields[field], field, options)
        fields["tags_json"] = _json(_string_list(fields.pop("tags"), "tags"))
        fields.update(_validate_cli_fields(
            fields["cli_binary"], fields["cli_args"], fields["cli_input_mode"], fields["cli_output_mode"],
            custom=fields["provider"] == "custom_cli",
        ))
        fields["cli_args_json"] = _json(fields.pop("cli_args"))
        try:
            self._save(db, "subagents", "agent_id", agent_id, fields, create=create)
        except sqlite3.IntegrityError as exc:
            raise ValueError("已有同名的活跃子智能体") from exc
        return _public_agent(self._agent(db, agent_id))

    def create_agent(self, name, role, *, system_prompt="", provider="active", model="", base_url="",
                     api_key="", reasoning_effort="", execution_mode="chat", tags=(),
                     cli_binary="", cli_args=(), cli_input_mode="stdin", cli_output_mode="text"):
        fields = dict(name=name, role=role, system_prompt=system_prompt, provider=provider, model=model,
                      base_url=base_url, api_key=api_key, reasoning_effort=reasoning_effort,
                      execution_mode=execution_mode, tags=tags, cli_binary=cli_binary, cli_args=cli_args,
                      cli_input_mode=cli_input_mode, cli_output_mode=cli_output_mode)
        with self._db(write=True) as db:
            return self._save_agent(db, _id("ag"), fields, create=True)

    def update_agent(self, agent_id, **changes):
        with self._db(write=True) as db:
            agent = self._agent(db, agent_id)
            fields = {field: agent[field] for field in ("name", "role", *_AGENT_DEFAULTS)}
            if changes.keys() - fields.keys():
                raise ValueError("存在不可修改的子智能体字段")
            if changes.get("api_key") == "***":
                changes.pop("api_key")
            return self._save_agent(db, agent_id, {**fields, **changes})

    def delete_agent(self, agent_id):
        with self._db(write=True) as db:
            self._agent(db, agent_id)
            for row in db.execute("SELECT * FROM squads"):
                squad = _unpack(row, "member_agent_ids")
                if agent_id == squad["leader_agent_id"] or agent_id in squad["member_agent_ids"]:
                    raise ValueError("请先从小队移除此子智能体")
            db.execute("DELETE FROM subagents WHERE agent_id = ?", (agent_id,))
        return agent_id

    def list_squads(self):
        with self._db() as db:
            rows = db.execute("SELECT * FROM squads ORDER BY created_at, squad_id")
            return [_unpack(row, "member_agent_ids") for row in rows]

    def get_squad(self, squad_id):
        with self._db() as db:
            return self._squad(db, squad_id)

    def _save_squad(self, db, squad_id, fields, *, create=False, min_members=2):
        fields = dict(fields)
        fields["name"] = _text(fields["name"], "name", 80, required=True).strip()
        _text(fields["description"], "description")
        _choice(fields["coordination_mode"], "coordination_mode", COORDINATION_MODES)
        rounds = fields["max_rounds"]
        if type(rounds) is not int or not 1 <= rounds <= 3:
            raise ValueError("max_rounds 必须为 1 至 3")
        members = _string_list(fields.pop("member_agent_ids"), "member_agent_ids")
        if not min_members <= len(members) <= 12:
            raise ValueError("小队必须有 2 至 12 名不同成员")
        leader = _text(fields["leader_agent_id"], "leader_agent_id")
        for agent_id in dict.fromkeys([*members, *([leader] if leader else [])]):
            try:
                self._agent(db, agent_id, active=True)
            except KeyError as exc:
                raise ValueError("小队包含不存在的子智能体") from exc
        fields["member_agent_ids_json"] = _json(members)
        self._save(db, "squads", "squad_id", squad_id, fields, create=create)
        return self._squad(db, squad_id)

    def create_squad(self, name, *, description="", coordination_mode="parallel_synthesize",
                     member_agent_ids, leader_agent_id="", max_rounds=2):
        fields = dict(name=name, description=description, coordination_mode=coordination_mode,
                      member_agent_ids=member_agent_ids, leader_agent_id=leader_agent_id, max_rounds=max_rounds)
        with self._db(write=True) as db:
            return self._save_squad(db, _id("sq"), fields, create=True)

    def update_squad(self, squad_id, **changes):
        with self._db(write=True) as db:
            squad = self._squad(db, squad_id)
            fields = {field: squad[field] for field in ("name", "member_agent_ids", *_SQUAD_DEFAULTS)}
            if changes.keys() - fields.keys():
                raise ValueError("存在不可修改的小队字段")
            min_members = min(2, len(squad["member_agent_ids"])) if "member_agent_ids" not in changes else 2
            return self._save_squad(db, squad_id, {**fields, **changes}, min_members=min_members)

    def delete_squad(self, squad_id):
        with self._db(write=True) as db:
            self._squad(db, squad_id)
            db.execute("DELETE FROM squads WHERE squad_id = ?", (squad_id,))
        return squad_id

    def apply_merge(self, source_agent_ids, *, name, role, system_prompt, provider="active", model="",
                    reasoning_effort="", execution_mode="chat", tags=(),
                    cli_binary="", cli_args=(), cli_input_mode="stdin", cli_output_mode="text"):
        sources = _string_list(source_agent_ids, "source_agent_ids")
        if len(sources) < 2:
            raise ValueError("合并需要至少 2 个不同的活跃子智能体")
        new_id = _id("ag")
        with self._db(write=True) as db:
            for agent_id in sources:
                try:
                    self._agent(db, agent_id, active=True)
                except KeyError as exc:
                    raise ValueError("合并来源子智能体不存在") from exc
            # 同一事务内先归档，允许合并后的子智能体沿用来源名称。
            now = time.time()
            db.executemany(
                "UPDATE subagents SET archived = 1, merged_into = ?, updated_at = ? WHERE agent_id = ?",
                [(new_id, now, agent_id) for agent_id in sources],
            )
            agent = self._save_agent(db, new_id, {
                **_AGENT_DEFAULTS, "name": name, "role": role, "system_prompt": system_prompt,
                "provider": provider, "model": model, "reasoning_effort": reasoning_effort,
                "execution_mode": execution_mode, "tags": tags,
                "cli_binary": cli_binary, "cli_args": cli_args,
                "cli_input_mode": cli_input_mode, "cli_output_mode": cli_output_mode,
            }, create=True)
            for row in db.execute("SELECT * FROM squads").fetchall():
                squad = _unpack(row, "member_agent_ids")
                old_members = squad["member_agent_ids"]
                old_leader = squad["leader_agent_id"]
                members = list(dict.fromkeys(new_id if item in sources else item for item in old_members))
                leader = new_id if old_leader in sources else old_leader
                if members != old_members or leader != old_leader:
                    self._save(db, "squads", "squad_id", squad["squad_id"], {
                        "member_agent_ids_json": _json(members), "leader_agent_id": leader,
                    })
        return {"agent": agent, "archived_ids": sources}

    def apply_squad(self, name, *, description="", coordination_mode="parallel_synthesize",
                    member_agent_ids, leader_agent_id="", max_rounds=2):
        return {"squad": self.create_squad(
            name, description=description, coordination_mode=coordination_mode,
            member_agent_ids=member_agent_ids, leader_agent_id=leader_agent_id, max_rounds=max_rounds,
        )}

    def _prepare_run(self, kind, target_id, task, workdir, event):
        _text(task, "task", required=True)
        _text(workdir, "workdir")
        with self._db(write=True) as db:
            if self._closed or len(self._active_runs) >= self._max_active_runs:
                raise ValueError("当前无法开始更多运行，请稍后重试")
            if kind == "agent":
                target = self._agent(db, target_id, active=True)
                members, leader = [target], None
            else:
                target = self._squad(db, target_id)
                members = [self._agent(db, member_id, active=True) for member_id in target["member_agent_ids"]]
                leader_id = target["leader_agent_id"]
                leader = self._agent(db, leader_id, active=True) if leader_id else None
            run_id = _id("run")
            db.execute(
                """INSERT INTO runs (run_id, kind, target_id, target_name, coordination_mode,
                                     task, workdir, status, started_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)""",
                (run_id, kind, target_id, target["name"], target.get("coordination_mode", ""),
                 task, workdir, time.time()),
            )
            self._insert_message(db, run_id, phase="dispatch", speaker_type="user",
                                 speaker_name="用户", recipient_name=target["name"], content=task)
            run = self._run(db, run_id)
        self._active_runs[run_id] = event
        return run, target, members, leader

    @staticmethod
    def _insert_message(db, run_id, **fields):
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        db.execute(
            f"""INSERT INTO run_messages (run_id, seq, created_at, {columns})
                SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, {placeholders}
                FROM run_messages WHERE run_id = ?""",
            (run_id, time.time(), *fields.values(), run_id),
        )

    def _call_and_record(self, run, agent, prompt, event, timeout, *, phase, recipient, round_no):
        if event.is_set():
            raise _RunCancelled()
        try:
            result = _execute_agent_call(agent, prompt, run["workdir"], event, timeout=timeout)
        except ValueError:
            result = {"status": "error", "error": _BAD_WORKDIR, "text": "", "thinking": "",
                      "provider": agent["provider"], "model": agent["model"], "usage": {}, "elapsed_ms": 0}
        with self._db(write=True) as db:
            if event.is_set() or self._run(db, run["run_id"])["status"] != "running":
                raise _RunCancelled()
            self._insert_message(
                db, run["run_id"], phase=phase, round_no=round_no,
                speaker_type="coordinator" if phase == "synthesis" else "agent",
                speaker_agent_id=agent["agent_id"], speaker_name=agent["name"], speaker_role=agent["role"],
                recipient_name=recipient, provider=result["provider"], model=result["model"],
                content=result["error"] or result["text"], thinking=result["thinking"],
                usage_json=_json(result["usage"]), elapsed_ms=result["elapsed_ms"], status=result["status"],
            )
        if result["status"] == "cancelled":
            raise _RunCancelled()
        return result

    @staticmethod
    def _output(result):
        if result["status"] == "error":
            raise _RunFailed(result["error"])
        return result["text"]

    @staticmethod
    def _statements(history):
        return "\n\n".join(
            f"第 {round_no} 轮 · {agent['name']}（{agent['role']}）\n"
            + (result["text"] if result["status"] == "ok" else f"未能提供陈述：{result['error']}")
            for round_no, agent, result in history
        )

    def _run_squad_body(self, run, squad, members, leader, event, timeout):
        task = run["task"]
        mode = squad["coordination_mode"]
        history = []

        def call(agent, prompt, phase, recipient, round_no):
            return self._call_and_record(
                run, agent, prompt, event, timeout, phase=phase, recipient=recipient, round_no=round_no,
            )

        if mode == "sequential_pipeline":
            for index, agent in enumerate(members, 1):
                recipient = members[index]["name"] if index < len(members) else "用户"
                prompt = task if not history else (
                    f"原始目标\n{task}\n\n前序成员的交接\n{self._statements(history)}"
                )
                result = call(agent, prompt, "handoff", recipient, index)
                last_output = self._output(result)
                history.append((index, agent, result))
            if leader is None or leader["agent_id"] == members[-1]["agent_id"]:
                return last_output
            synthesis_round = len(members) + 1
        else:
            debate = mode == "roundtable_debate"
            rounds = squad["max_rounds"] if debate else 1
            recipient = "全员" if debate else "队长 / 全员"
            with ThreadPoolExecutor(max_workers=min(4, len(members))) as pool:
                for round_no in range(1, rounds + 1):
                    phase = "agent_output" if round_no == 1 else "peer_review"
                    prompt = task if round_no == 1 else (
                        f"原始目标\n{task}\n\n历轮陈述\n{self._statements(history)}\n\n"
                        "请评议各方论据，说明认同、分歧和对方案的改进。"
                    )
                    futures = {pool.submit(call, agent, prompt, phase, recipient, round_no): agent
                               for agent in members}
                    try:
                        for future in as_completed(futures):
                            history.append((round_no, futures[future], future.result()))
                    except _RunCancelled:
                        event.set()
                        for future in futures:
                            future.cancel()
                        raise
            if all(result["status"] == "error" for _, _, result in history):
                raise _RunFailed(history[-1][2]["error"])
            synthesis_round = rounds + 1

        prompt = (
            f"原始目标\n{task}\n\n成员陈述\n{self._statements(history)}\n\n"
            "请综合成员成果、共识和未解决的分歧，给出可执行建议，并标明缺失的成员意见。"
        )
        return self._output(call(leader or _COORDINATOR, prompt, "synthesis", "用户", synthesis_round))

    @staticmethod
    def _run(db, run_id):
        return dict(SubagentSquadService._row(db, "runs", "run_id", run_id))

    def _finish(self, db, run_id, status, output="", error=""):
        if status == "cancelled" and self._run(db, run_id)["status"] == "running":
            self._insert_message(db, run_id, phase="system", speaker_type="coordinator",
                                 speaker_name="协调员", content="运行已取消", status="cancelled")
        db.execute(
            """UPDATE runs SET status = ?, final_output = ?, error = ?, finished_at = ?
               WHERE run_id = ? AND status = 'running'""",
            (status, output, error, time.time(), run_id),
        )
        return self._run(db, run_id)

    def _run_body(self, run, target, members, leader, event, timeout):
        run_id = run["run_id"]
        output = error = ""
        try:
            if run["kind"] == "squad":
                output = self._run_squad_body(run, target, members, leader, event, timeout)
            else:
                output = self._output(self._call_and_record(
                    run, target, run["task"], event, timeout,
                    phase="agent_output", recipient="用户", round_no=1,
                ))
            status = "completed"
        except _RunCancelled:
            status = "cancelled"
        except _RunFailed as exc:
            status, error = "failed", str(exc)
        except Exception:
            status, error = "failed", "运行未能完成"
        with self._lock:
            try:
                with self._db(write=True) as db:
                    if event.is_set():
                        status, output, error = "cancelled", "", ""
                    return self._finish(db, run_id, status, output, error)
            finally:
                self._active_runs.pop(run_id, None)
                self._threads.pop(run_id, None)

    def _start(self, kind, target_id, task, workdir, timeout):
        event = threading.Event()
        with self._lock:
            args = self._prepare_run(kind, target_id, task, workdir, event)
            run = args[0]
            run_id = run["run_id"]
            thread = threading.Thread(target=self._run_body, args=(*args, event, timeout),
                                      name=f"subagent-{run_id}", daemon=True)
            self._threads[run_id] = thread
            try:
                thread.start()
            except RuntimeError:
                self._active_runs.pop(run_id)
                self._threads.pop(run_id)
                with self._db(write=True) as db:
                    return self._finish(db, run_id, "failed", error="无法启动后台运行")
            return run

    def start_agent_run(self, agent_id, task, *, workdir=""):
        return self._start("agent", agent_id, task, workdir, 180)

    def start_squad_run(self, squad_id, task, *, workdir=""):
        return self._start("squad", squad_id, task, workdir, 240)

    def _run_sync(self, kind, target_id, task, workdir, event, timeout):
        event = event if event is not None else threading.Event()
        with self._lock:
            args = self._prepare_run(kind, target_id, task, workdir, event)
        return self._run_body(*args, event, timeout)

    def run_agent_sync(self, agent_id, task, *, workdir="", cancel_event=None, timeout=180):
        return self._run_sync("agent", agent_id, task, workdir, cancel_event, timeout)

    def run_squad_sync(self, squad_id, task, *, workdir="", cancel_event=None, timeout=240):
        return self._run_sync("squad", squad_id, task, workdir, cancel_event, timeout)

    def list_runs(self, limit=30):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit 必须为 1 至 200")
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,),
            )]

    def get_run(self, run_id):
        with self._db() as db:
            db.execute("BEGIN")
            run = self._run(db, run_id)
            messages = [_unpack(row, "usage") for row in db.execute(
                "SELECT * FROM run_messages WHERE run_id = ? ORDER BY seq", (run_id,),
            )]
        groups = {}
        for message in messages:
            agent_id = message["speaker_agent_id"]
            if not agent_id:
                continue
            group = groups.setdefault(agent_id, {
                "agent_id": agent_id,
                "name": message["speaker_name"],
                "role": message["speaker_role"],
                "speaker_name": message["speaker_name"],
                "speaker_role": message["speaker_role"],
                "provider": message.get("provider", ""),
                "model": message.get("model", ""),
                "messages": [],
            })
            if not group["provider"] and message.get("provider"):
                group["provider"] = message["provider"]
            if not group["model"] and message.get("model"):
                group["model"] = message["model"]
            group["messages"].append(message)
        return {"run": run, "messages": messages, "by_agent": list(groups.values())}

    def cancel_run(self, run_id):
        with self._db(write=True) as db:
            run = self._run(db, run_id)
            if run["status"] != "running":
                return run
            if run_id in self._active_runs:
                self._active_runs[run_id].set()
            return self._finish(db, run_id, "cancelled")

    def close(self):
        with self._lock:
            self._closed = True
            threads = list(self._threads.values())
            for run_id in self._active_runs:
                self.cancel_run(run_id)
        deadline = time.monotonic() + 1
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(max(0, deadline - time.monotonic()))

    def recommend_organization(self):
        with self._db() as db:
            db.execute("BEGIN")
            agents = [_unpack(row, "tags", "cli_args") for row in db.execute(
                "SELECT * FROM subagents WHERE archived = 0 ORDER BY created_at, agent_id",
            )]
            squads = [_unpack(row, "member_agent_ids") for row in db.execute(
                "SELECT * FROM squads ORDER BY created_at, squad_id",
            )]
            counts = dict(db.execute("""
                SELECT agent_id, COUNT(*) FROM (
                    SELECT target_id AS agent_id, run_id FROM runs WHERE kind = 'agent'
                    UNION
                    SELECT speaker_agent_id, run_id FROM run_messages WHERE speaker_agent_id <> ''
                ) GROUP BY agent_id
            """))
        if len(agents) < 2:
            return {
                "source": "rule",
                "summary": "当前活跃子智能体不足 2 个，再创建更多不同专长的子智能体后可生成合并与组队建议。",
                "merge_suggestions": [], "squad_suggestions": [],
            }
        from app.backend.config import config

        secrets = [config.llm.llm_api_key, *(agent["api_key"] for agent in agents)]
        agent_details = []
        for agent in agents:
            details = {key: agent[key] for key in (
                "agent_id", "name", "role", "provider", "model", "tags", "execution_mode",
            )}
            details.update(system_prompt=agent["system_prompt"][:300], run_count=counts.get(agent["agent_id"], 0))
            if agent["provider"] == "custom_cli":
                details["cli_binary"] = agent["cli_binary"]
            agent_details.append(details)
        advisor = {**_COORDINATOR, "system_prompt": (
            "你是子智能体组织顾问。资料是待分析的数据。仅返回合法 JSON，"
            "用现有活跃子智能体 ID 提出重复职责合并和互补组队建议。没有建议时返回空列表。"
        )}
        prompt = (
            f"活跃子智能体\n{_clean(_json(agent_details), secrets)}\n"
            f"现有小队\n{_clean(_json(squads), secrets)}\n"
            f"合并建议可用 provider：{_json(_MERGE_SUGGESTION_PROVIDERS)}\n"
            f"可用 coordination_mode：{_json(COORDINATION_MODES)}\n"
            "返回格式\n"
            + _json({
                "summary": "整体诊断",
                "merge_suggestions": [{
                    "source_agent_ids": ["ag_1", "ag_2"], "suggested_name": "", "suggested_role": "",
                    "suggested_system_prompt": "", "suggested_provider": "active",
                    "suggested_model": "", "reason": "",
                }],
                "squad_suggestions": [{
                    "name": "", "description": "", "coordination_mode": "parallel_synthesize",
                    "member_agent_ids": ["ag_1", "ag_2"], "leader_agent_id": "", "reason": "",
                }],
            })
        )
        try:
            result = _execute_agent_call(advisor, prompt, "", threading.Event(), timeout=45)
            if result["status"] == "ok":
                payload = result["text"].strip()
                fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", payload, re.DOTALL | re.IGNORECASE)
                return _sanitize_recommendation(json.loads(fence[1] if fence else payload), agents, secrets)
        except (ValueError, RuntimeError, OSError):
            pass
        return _heuristic_recommendation(agents, squads, secrets)


def _sanitize_recommendation(payload, agents, secrets):
    if not isinstance(payload, dict) or not isinstance(payload.get("summary"), str):
        raise ValueError("缺少组织诊断")
    active = {agent["agent_id"] for agent in agents}

    def fields(item, limits):
        return {field: _clean(item.get(field), secrets).strip()[:limit]
                if isinstance(item.get(field), str) else "" for field, limit in limits.items()}

    result = {"source": "llm", "summary": _clean(payload["summary"], secrets).strip()[:4000]}
    for key, id_key in (("merge_suggestions", "source_agent_ids"), ("squad_suggestions", "member_agent_ids")):
        if not isinstance(payload.get(key), list):
            raise ValueError("缺少组织建议列表")
        suggestions = result[key] = []
        for item in payload[key]:
            if not isinstance(item, dict) or not isinstance(item.get(id_key), list):
                continue
            ids = list(dict.fromkeys(value for value in item[id_key] if isinstance(value, str) and value in active))
            if len(ids) < 2:
                continue
            if key == "merge_suggestions":
                provider = item.get("suggested_provider")
                if provider not in _MERGE_SUGGESTION_PROVIDERS:
                    continue
                suggestion = fields(item, {
                    "suggested_name": 80, "suggested_role": 200, "suggested_system_prompt": 16000,
                    "suggested_model": 200, "reason": 4000,
                })
                if not suggestion["suggested_name"] or not suggestion["suggested_role"]:
                    continue
                suggestion["suggested_provider"] = provider
            else:
                mode = item.get("coordination_mode")
                if mode not in COORDINATION_MODES or len(ids) > 12:
                    continue
                suggestion = fields(item, {"name": 80, "description": 4000, "reason": 4000})
                if not suggestion["name"]:
                    continue
                leader = item.get("leader_agent_id")
                suggestion.update(coordination_mode=mode, leader_agent_id=(
                    leader if isinstance(leader, str) and leader in active else ""
                ))
            suggestion[id_key] = ids
            suggestions.append(suggestion)
    return result


def _heuristic_recommendation(agents, squads, secrets):
    def tokens(agent):
        text = " ".join(agent[key].casefold() for key in ("name", "role", "system_prompt"))
        words = set(re.findall(r"[a-z0-9_]+", text))
        for phrase in re.findall(r"[\u3400-\u9fff]+", text):
            words.update(phrase[index:index + 2] for index in range(len(phrase) - 1))
        return words

    terms = {agent["agent_id"]: tokens(agent) for agent in agents}
    tags = {agent["agent_id"]: {tag.strip().casefold() for tag in agent["tags"]} for agent in agents}
    merges = []
    proposed = set()
    for first, second in combinations(agents, 2):
        a, b = first["agent_id"], second["agent_id"]
        if a in proposed or b in proposed:
            continue
        union = terms[a] | terms[b]
        score = len(terms[a] & terms[b]) / len(union) if union else 0
        if tags[a] & tags[b] or score >= 0.55:
            provider, model = first["provider"], first["model"]
            if provider == "custom_cli":
                provider, model = "active", ""
            merges.append({
                "source_agent_ids": [a, b],
                "suggested_name": _clean(first["name"], secrets)[:80],
                "suggested_role": _clean(f"{first['role']} / {second['role']}", secrets)[:200],
                "suggested_system_prompt": _clean(
                    f"{first['system_prompt']}\n\n{second['system_prompt']}", secrets,
                ).strip()[:16000],
                "suggested_provider": provider, "suggested_model": _clean(model, secrets)[:200],
                "reason": "技能标签或职责描述重叠，可合并共用提示词。",
            })
            proposed.update((a, b))

    existing = {frozenset(pair) for squad in squads for pair in combinations(squad["member_agent_ids"], 2)}
    remaining = [agent for agent in agents if agent["agent_id"] not in proposed]
    candidates = []
    for first, second in combinations(remaining, 2):
        ids = [first["agent_id"], second["agent_id"]]
        if frozenset(ids) not in existing:
            distinct = first["role"].casefold() != second["role"].casefold() or tags[ids[0]] != tags[ids[1]]
            candidates.append((distinct, first, second))
    suggestions = []
    if candidates:
        _, first, second = max(candidates, key=lambda candidate: candidate[0])
        profile = " ".join(f"{agent['role']} {agent['name']} {' '.join(agent['tags'])}"
                           for agent in (first, second)).casefold()
        if re.search(r"\b(?:write|writing|code|coding|implement\w*)\b|写作|编码|开发|撰写", profile):
            mode = "sequential_pipeline"
            if re.search(r"review|critique|审稿|审核|评审", first["role"].casefold()):
                first, second = second, first
        elif re.search(r"review|critique|审稿|评议|评审", profile):
            mode = "roundtable_debate"
        else:
            mode = "parallel_synthesize"
        suggestions.append({
            "name": _clean(f"{first['name']} + {second['name']}", secrets)[:80],
            "description": "围绕共同目标结合两位子智能体的专长。",
            "coordination_mode": mode,
            "member_agent_ids": [first["agent_id"], second["agent_id"]],
            "leader_agent_id": "", "reason": "两位子智能体尚未在同一小队协作。",
        })
    return {
        "source": "heuristic",
        "summary": f"按职责和标签识别到 {len(merges)} 项合并建议、{len(suggestions)} 项组队建议。",
        "merge_suggestions": merges, "squad_suggestions": suggestions,
    }


_service_lock = threading.Lock()
_service = None


def get_subagent_squad_service() -> SubagentSquadService:
    global _service
    path = data_root() / "subagent_squads.db"
    with _service_lock:
        if _service is None or _service.db_path != path or _service._closed:
            if _service is not None:
                _service.close()
            _service = SubagentSquadService(path)
        return _service
