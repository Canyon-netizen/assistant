"""显式迁移、一次性审批与原子发布的统一配置仓库。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from core.paths import data_root
from .models import (
    HARNESS_SCHEMA_VERSION, ExecutionHarnessConfig, HarnessSecurityError,
    HarnessValidationError, PermissionApprovalRequired, compute_harness_hash,
    compute_unified_diff, detect_permission_escalations, sanitize_execution_config,
    sanitize_workspace_config,
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _merge(base, patch):
    if not isinstance(patch, dict):
        raise HarnessValidationError("补丁必须是对象")
    result = copy.deepcopy(base)
    for key, value in patch.items():
        result[key] = _merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else copy.deepcopy(value)
    return result


def spill_tool_output_if_needed(output: str, *, cap: int, artifacts_dir: Path, tool_name: str) -> dict:
    """完整输出先落盘，上下文文本独立截断；文件名不使用外部工具名。"""
    if not isinstance(output, str) or type(cap) is not int or cap < 1:
        raise HarnessValidationError("输出必须是文本且 cap 必须为正整数")
    digest = hashlib.sha256(output.encode()).hexdigest()
    result = {"context_text": output, "output": output, "truncated": False,
              "artifact_path": None, "full_sha256": digest, "tool_name": tool_name}
    if len(output) <= cap:
        return result
    directory = Path(artifacts_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"tool-output-{uuid4().hex}.txt"
    fd, temporary = tempfile.mkstemp(prefix=".output-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    reference = f"\n[完整输出: {path}; sha256={digest}]"
    text = output[:max(0, cap - len(reference))] + reference
    result.update(context_text=text, output=text, truncated=True, artifact_path=str(path))
    return result


class UnifiedHarnessStore:
    def __init__(self, db_path: Path | None = None, *, artifacts_dir: Path | None = None):
        self.db_path = Path(db_path) if db_path is not None else data_root() / "unified_harness.db"
        self.artifacts_dir = Path(artifacts_dir) if artifacts_dir is not None else self.db_path.parent / "harness_artifacts"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._challenges = {}
        with self._transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            versions = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            if versions - {1}:
                raise HarnessValidationError("数据库版本高于当前支持版本")
            if 1 not in versions:
                for sql in (
                    "CREATE TABLE harness_versions(version_id TEXT PRIMARY KEY, version_num INTEGER UNIQUE NOT NULL, version_hash TEXT NOT NULL, is_factory INTEGER NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, source TEXT NOT NULL, execution TEXT NOT NULL, workspace TEXT NOT NULL, diff_summary TEXT NOT NULL, created_at TEXT NOT NULL, applied_at TEXT NOT NULL, parent_version_id TEXT)",
                    "CREATE TABLE approval_challenges(approval_token TEXT PRIMARY KEY, diff_hash TEXT NOT NULL, parent_version_id TEXT NOT NULL, escalations TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT)",
                    "CREATE TABLE harness_audit_log(id INTEGER PRIMARY KEY, event TEXT NOT NULL, version_id TEXT, details TEXT NOT NULL, created_at TEXT NOT NULL)",
                ):
                    conn.execute(sql)
                conn.execute("INSERT INTO schema_migrations VALUES(1, ?)", (_now(),))
            if not conn.execute("SELECT 1 FROM harness_versions LIMIT 1").fetchone():
                self._insert(conn, asdict(ExecutionHarnessConfig()), sanitize_workspace_config({}),
                             None, "出厂配置", "安全基线", "factory", True)

    @contextmanager
    def _transaction(self, *, write=True):
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        value = dict(row)
        for key in ("execution", "workspace", "diff_summary"):
            value[key] = json.loads(value[key])
        value["is_factory"] = bool(value["is_factory"])
        return value

    def _active(self, conn):
        return self._decode(conn.execute("SELECT * FROM harness_versions ORDER BY version_num DESC LIMIT 1").fetchone())

    def get_active(self) -> dict:
        with self._transaction(write=False) as conn:
            return self._active(conn)

    def snapshot_for_run(self) -> tuple[str, ExecutionHarnessConfig]:
        active = self.get_active()
        return active["version_hash"], _freeze_config(sanitize_execution_config(active["execution"]))

    def list_versions(self, limit: int = 30) -> list[dict]:
        if type(limit) is not int or limit < 1:
            raise HarnessValidationError("limit 必须为正整数")
        with self._transaction(write=False) as conn:
            return [self._decode(row) for row in conn.execute("SELECT * FROM harness_versions ORDER BY version_num DESC LIMIT ?", (min(limit, 1000),))]

    def get_version(self, version_id: str) -> dict | None:
        with self._transaction(write=False) as conn:
            return self._decode(conn.execute("SELECT * FROM harness_versions WHERE version_id=?", (version_id,)).fetchone())

    def preview_patch(self, *, execution_patch=None, workspace_patch=None, execution=None, workspace=None, title="", summary="") -> dict:
        active = self.get_active()
        exec_raw = execution if execution is not None else _merge(active["execution"], execution_patch if execution_patch is not None else {})
        ws_raw = workspace if workspace is not None else _merge(active["workspace"], workspace_patch if workspace_patch is not None else {})
        exec_norm = asdict(sanitize_execution_config(exec_raw))
        ws_norm = sanitize_workspace_config(ws_raw)
        diff = compute_unified_diff(active["execution"], active["workspace"], exec_norm, ws_norm)
        escalations = detect_permission_escalations(active["execution"], exec_norm)
        return dict(execution=exec_norm, workspace=ws_norm, diff_summary=diff, escalations=escalations,
                    requires_approval=bool(escalations), parent_version_id=active["version_id"],
                    version_hash=compute_harness_hash(exec_norm, ws_norm), title=title, summary=summary)

    def _insert(self, conn, execution, workspace, parent, title, summary, source, factory=False):
        version_id, stamp = uuid4().hex, _now()
        diff = compute_unified_diff(parent["execution"] if parent else {}, parent["workspace"] if parent else {}, execution, workspace)
        values = (version_id, parent["version_num"] + 1 if parent else 1,
                  compute_harness_hash(execution, workspace), int(factory), title, summary, source,
                  _dump(execution), _dump(workspace), _dump(diff), stamp, stamp,
                  parent["version_id"] if parent else None)
        conn.execute("INSERT INTO harness_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
        conn.execute("INSERT INTO harness_audit_log(event,version_id,details,created_at) VALUES(?,?,?,?)",
                     (source, version_id, _dump(diff), stamp))
        return self._decode(conn.execute("SELECT * FROM harness_versions WHERE version_id=?", (version_id,)).fetchone())

    def _publish(self, *, execution=None, workspace=None, title="", summary="", source="harness_editor",
                 approval_token=None, workspace_patch=None, target=None, factory=False):
        challenge = None
        with self._transaction() as conn:
            parent = self._active(conn)
            if target is not None:
                row = conn.execute("SELECT * FROM harness_versions WHERE version_id=?", (target,)).fetchone()
                if row is None:
                    raise HarnessValidationError("历史版本不存在")
                historical = self._decode(row)
                execution, workspace = historical["execution"], historical["workspace"]
            if workspace_patch is not None:
                workspace = _merge(parent["workspace"], workspace_patch)
            execution = asdict(sanitize_execution_config(parent["execution"] if execution is None else execution))
            workspace = sanitize_workspace_config(parent["workspace"] if workspace is None else workspace)
            for value in (title, summary, source):
                if not isinstance(value, str):
                    raise HarnessValidationError("版本说明必须为字符串")
            escalations = detect_permission_escalations(parent["execution"], execution)
            diff_hash = compute_harness_hash(execution, workspace)
            if approval_token is not None:
                if not isinstance(approval_token, str):
                    raise HarnessSecurityError("无效审批令牌")
                row = conn.execute("SELECT * FROM approval_challenges WHERE approval_token=?", (approval_token,)).fetchone()
                if (row is None or row["used_at"] is not None or row["expires_at"] <= _now()
                        or row["diff_hash"] != diff_hash or row["parent_version_id"] != parent["version_id"]
                        or json.loads(row["escalations"]) != escalations):
                    raise HarnessSecurityError("审批令牌伪造、过期、重放或配置已漂移")
                conn.execute("UPDATE approval_challenges SET used_at=? WHERE approval_token=? AND used_at IS NULL", (_now(), approval_token))
            elif escalations:
                challenge = dict(approval_token=secrets.token_urlsafe(32), diff_hash=diff_hash,
                                 parent_version_id=parent["version_id"], escalations=escalations,
                                 expires_at=(datetime.now(timezone.utc) + timedelta(seconds=300)).isoformat())
                conn.execute("INSERT INTO approval_challenges VALUES(?,?,?,?,?,NULL)",
                             (challenge["approval_token"], diff_hash, parent["version_id"], _dump(escalations), challenge["expires_at"]))
                conn.execute("INSERT INTO harness_audit_log(event,version_id,details,created_at) VALUES(?,?,?,?)",
                             ("approval_required", parent["version_id"], _dump(escalations), _now()))
            if challenge is None:
                result = self._insert(conn, execution, workspace, parent, title, summary, source, factory)
        if challenge is not None:
            self._challenges[challenge["approval_token"]] = copy.deepcopy(challenge)
            raise PermissionApprovalRequired(challenge)
        if approval_token:
            self._challenges.pop(approval_token, None)
        return result

    def publish_version(self, *, execution=None, workspace=None, title="", summary="", source="harness_editor", approval_token=None) -> dict:
        return self._publish(execution=execution, workspace=workspace, title=title, summary=summary, source=source, approval_token=approval_token)

    def apply_workspace_patch(self, workspace_patch: dict, *, title="更新工作台界面", summary="", source="ui_editor") -> dict:
        sanitize_workspace_config(workspace_patch)
        return self._publish(workspace_patch=workspace_patch, title=title, summary=summary, source=source)

    def rollback(self, version_id: str, *, approval_token=None) -> dict:
        return self._publish(target=version_id, title="恢复历史版本", source="rollback", approval_token=approval_token)

    def reset_to_factory(self, *, approval_token: str | None = None, full_reset: bool = False) -> dict:
        """恢复出厂基线。
        - full_reset=True：尝试完全重置为出厂配置；若会放宽任何既有权限/策略限制，严格走一次性审批令牌。
        - full_reset=False（默认安全基线重置）：保留所有更严格的工具策略、技能白名单、执行器交集、隔离等级与预算上限，
          并数学校验所得权限绝不超过当前权限。
        """
        factory_exec = asdict(ExecutionHarnessConfig())
        factory_ws = sanitize_workspace_config({})
        if full_reset:
            return self._publish(
                execution=factory_exec,
                workspace=factory_ws,
                title="完全恢复出厂默认配置",
                source="factory_reset",
                approval_token=approval_token,
                factory=True,
            )
        current = self.get_active()
        old = current["execution"]
        execution = copy.deepcopy(factory_exec)
        for key in ("enabled_executors", "allowed_delegate_executors", "fallback_chain", "network_skills", "authorized_user_skills"):
            execution[key] = [x for x in execution[key] if x in old[key]]
        if old.get("safe_skills"):
            execution["safe_skills"] = list(old["safe_skills"])
        execution["allow_cli_delegation"] = bool(old.get("allow_cli_delegation")) and bool(factory_exec["allow_cli_delegation"])
        from .models import ISOLATION_RANK
        execution["require_isolation_level"] = max(
            (old["require_isolation_level"], execution["require_isolation_level"]),
            key=ISOLATION_RANK.get,
        )
        for key in ("max_steps", "max_tool_calls_per_step", "context_output_cap"):
            execution[key] = min(execution[key], old[key])
        execution["token_budget_limit"] = old["token_budget_limit"]
        preserved_policies = {}
        for name, pol in (old.get("tool_policies") or {}).items():
            if not isinstance(pol, dict):
                continue
            # 保留所有限制性工具策略（禁用 / 禁写 / 需审批 / 更低输出上限 / 更短超时）
            if (pol.get("enabled") is False
                    or pol.get("allow_write") is False
                    or pol.get("require_approval") is True
                    or pol.get("max_output_chars", 4000) < 4000
                    or pol.get("timeout_s", 60) < 60):
                preserved_policies[name] = copy.deepcopy(pol)
        execution["tool_policies"] = preserved_policies
        is_pure_factory = execution == factory_exec
        # 无论何时都经过统一 _publish 差异/提权检查，绝不绕过审批门禁
        return self._publish(
            execution=execution,
            workspace=factory_ws,
            title="恢复出厂安全基线",
            source="factory_reset",
            approval_token=approval_token,
            factory=is_pure_factory,
        )

    def export_bundle(self, version_id=None) -> dict:
        version = self.get_active() if version_id is None else self.get_version(version_id)
        if version is None:
            raise HarnessValidationError("版本不存在")
        return dict(schema_version=HARNESS_SCHEMA_VERSION, version_hash=version["version_hash"],
                    execution=version["execution"], workspace=version["workspace"],
                    integrity_note="SHA256 仅校验完整性，不代表可信授权；导入仍需权限审批。")

    def import_bundle(self, bundle: dict, *, approval_token=None) -> dict:
        if not isinstance(bundle, dict) or type(bundle.get("schema_version")) is not int or bundle["schema_version"] != HARNESS_SCHEMA_VERSION:
            raise HarnessValidationError("不支持的 Bundle schema")
        if not isinstance(bundle.get("execution"), dict) or not isinstance(bundle.get("workspace"), dict):
            raise HarnessValidationError("Bundle 缺少完整命名空间")
        if compute_harness_hash(bundle["execution"], bundle["workspace"]) != bundle.get("version_hash"):
            raise HarnessSecurityError("Bundle 完整性校验失败")
        return self.publish_version(execution=bundle["execution"], workspace=bundle["workspace"], source="bundle_import", approval_token=approval_token)

    def sync_workspace_spec(self, spec, *, title="同步既有工作台") -> dict:
        """同步旧领域工作台 spec 到统一 Harness 的 workspace 命名空间，保留已有扩展界面字段且绝不触及 execution。"""
        current_ws = self.get_active()["workspace"]
        incoming = spec.to_dict() if hasattr(spec, "to_dict") else dict(spec or {})
        merged = copy.deepcopy(current_ws)
        for key in ("visual", "nav_overrides", "widgets", "composer", "inject_redlines_into_chat"):
            if key in incoming:
                merged[key] = copy.deepcopy(incoming[key])
            elif not incoming:
                # 显式空 spec（reset）时仅重置基础工作台配置，保留用户扩展偏好
                merged.pop(key, None)
        workspace = sanitize_workspace_config(merged)
        return self._publish(workspace=workspace, title=title, source="legacy_workspace_sync")

    def spill_tool_output_if_needed(self, output: str, *, cap: int, tool_name: str) -> dict:
        return spill_tool_output_if_needed(output, cap=cap, artifacts_dir=self.artifacts_dir, tool_name=tool_name)


class _FrozenDict(dict):
    def _deny(self, *args, **kwargs):
        raise TypeError("运行快照不可变")
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _deny


class _PinnedConfig(ExecutionHarnessConfig):
    def __setattr__(self, key, value):
        raise TypeError("运行快照不可变")

    def __delattr__(self, key):
        raise TypeError("运行快照不可变")


def _freeze_config(config):
    def freeze(value):
        if isinstance(value, dict):
            return _FrozenDict({k: freeze(v) for k, v in value.items()})
        if isinstance(value, list):
            return tuple(freeze(v) for v in value)
        return value
    pinned = object.__new__(_PinnedConfig)
    for key, value in asdict(config).items():
        object.__setattr__(pinned, key, freeze(value))
    return pinned


_singleton = None
_singleton_lock = threading.Lock()


def get_unified_harness_store() -> UnifiedHarnessStore:
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = UnifiedHarnessStore()
        return _singleton
