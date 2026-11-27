"""memory.storage — SQLite 通用 KV 存储 + 与 JSON/JSONL 的可逆迁移。

C-003-1 的核心：
- SQLiteStorage：通用 KV 表（key PRIMARY KEY, value JSON, created_at, updated_at, metadata）
- 线程隔离连接（threading.local）+ check_same_thread=False
- 事务上下文管理器，自动 commit / rollback
- 迁移函数：JSON → SQLite / JSONL → SQLite，写完后保留源文件一段时间便于回退

设计取舍：本步不替换 mid_term/long_term.py 的现有 JSON/JSONL 路径，
而是提供 storage + 迁移函数供调用方按需启用。迁移可逆：失败时数据无损。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


# SQL 标识符合法性：只允许 [A-Za-z0-9_]，避免拼接注入
def _safe_ident(name: str) -> str:
    """校验 SQL 标识符；不允许被静默过滤——含非法字符直接拒绝。"""
    n = "".join(c for c in str(name) if c.isalnum() or c == "_")
    if n != str(name):
        raise ValueError(f"非法 SQL 标识符（含特殊字符）: {name!r}")
    if not n or not (n[0].isalpha() or n[0] == "_"):
        raise ValueError(f"非法 SQL 标识符: {name!r}")
    return n


class SQLiteStorage:
    """线程安全的通用 KV 存储。

    Args:
        db_path: SQLite 文件路径；传 ":memory:" 得内存库
        table_name: 表名（默认 memory_kv）

    每条记录 schema：
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,      -- JSON 序列化
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        metadata TEXT              -- JSON 序列化 dict
    """

    def __init__(self, db_path: str, table_name: str = "memory_kv") -> None:
        self.db_path = str(db_path)
        self.table_name = _safe_ident(table_name)
        self._local = threading.local()
        self._init_db()

    # ── 连接管理 ──

    def _get_conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            # WAL 模式提升并发读写；NORMAL 平衡性能与安全
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
        return self._local.conn

    def close(self) -> None:
        """关闭当前线程的连接；其他线程的连接不受影响。"""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass
            self._local.conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """事务上下文：异常自动 rollback，否则 commit。"""
        conn = self._get_conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise

    # ── Schema ──

    def _init_db(self) -> None:
        with self.transaction() as conn:
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {self.table_name} (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    metadata TEXT
                )
            """)
            conn.execute(f"""
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_updated_at
                ON {self.table_name}(updated_at DESC)
            """)

    # ── CRUD ──

    def set(self, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        """插入或覆盖；保留原 created_at，更新 updated_at。"""
        now = time.time()
        payload = json.dumps(value, ensure_ascii=False, default=str)
        meta_payload = json.dumps(metadata or {}, ensure_ascii=False, default=str)
        with self.transaction() as conn:
            existing = conn.execute(
                f"SELECT created_at FROM {self.table_name} WHERE key = ?", (key,)
            ).fetchone()
            if existing:
                conn.execute(
                    f"UPDATE {self.table_name} SET value=?, updated_at=?, metadata=? WHERE key=?",
                    (payload, now, meta_payload, key),
                )
            else:
                conn.execute(
                    f"INSERT INTO {self.table_name} (key, value, created_at, updated_at, metadata) "
                    f"VALUES (?, ?, ?, ?, ?)",
                    (key, payload, now, now, meta_payload),
                )

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        """取单条记录；不存在返回 None。"""
        conn = self._get_conn()
        row = conn.execute(
            f"SELECT * FROM {self.table_name} WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_dict(row)

    def delete(self, key: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                f"DELETE FROM {self.table_name} WHERE key = ?", (key,)
            )
            return cur.rowcount > 0

    def scan(self, limit: int = 100, offset: int = 0,
             order_desc: bool = True) -> List[Dict[str, Any]]:
        """按 updated_at 扫描；默认倒序。"""
        order = "DESC" if order_desc else "ASC"
        conn = self._get_conn()
        rows = conn.execute(
            f"SELECT * FROM {self.table_name} "
            f"ORDER BY updated_at {order} LIMIT ? OFFSET ?",
            (max(0, int(limit)), max(0, int(offset))),
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def count(self) -> int:
        conn = self._get_conn()
        row = conn.execute(f"SELECT COUNT(*) FROM {self.table_name}").fetchone()
        return int(row[0]) if row else 0

    def clear(self) -> None:
        with self.transaction() as conn:
            conn.execute(f"DELETE FROM {self.table_name}")

    # ── 维护 ──

    def vacuum(self) -> None:
        """执行 VACUUM 回收空间（必须在无活动事务时调用）。"""
        conn = self._get_conn()
        conn.execute("VACUUM")

    # ── 内部 ──

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        meta_raw = row["metadata"]
        try:
            metadata = json.loads(meta_raw) if meta_raw else {}
        except (TypeError, ValueError):
            metadata = {}
        try:
            value = json.loads(row["value"])
        except (TypeError, ValueError):
            value = row["value"]
        return {
            "key": row["key"],
            "value": value,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "metadata": metadata,
        }


# ──────────────────────── 迁移工具 ────────────────────────


class MigrationResult(Dict[str, Any]):
    """迁移结果摘要。"""

    def __init__(self, **kwargs):
        super().__init__(error=None, **kwargs)


def migrate_json_object_to_sqlite(
    json_path: Path,
    storage: SQLiteStorage,
    facts_key: str = "facts",
    backup_suffix: str = ".bak",
) -> MigrationResult:
    """把 long_term 的 profile.json 迁到 SQLite。

    流程：
    1. 备份原文件为 {name}.bak
    2. 读取 facts（若不存在或空 → 返回 imported=0）
    3. 逐条 set；set 失败 → 抛错，调用方可恢复 .bak
    4. 全部成功 → 返回导入条数；原文件保留，调用方决定何时删除

    Args:
        json_path: 原 profile.json 路径
        storage: 目标 SQLiteStorage
        facts_key: profile.json 里 facts 的字段名
        backup_suffix: 备份后缀
    """
    result: MigrationResult = MigrationResult(
        imported=0, skipped=0, backup_path="", source=str(json_path),
    )
    if not json_path.exists():
        result["error"] = f"源文件不存在: {json_path}"
        return result

    backup = json_path.with_name(json_path.name + backup_suffix)
    try:
        backup.write_text(json_path.read_text(encoding="utf-8"), encoding="utf-8")
        result["backup_path"] = str(backup)
    except (OSError, UnicodeError) as e:
        result["error"] = f"备份失败: {e}"
        return result

    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as e:
        result["error"] = f"JSON 解析失败: {e}"
        return result

    facts = data.get(facts_key) if isinstance(data, dict) else None
    if not isinstance(facts, dict):
        result["error"] = f"facts 不是 dict: {type(facts).__name__}"
        return result

    for key, payload in facts.items():
        if not isinstance(payload, dict):
            result["skipped"] += 1
            continue
        try:
            storage.set(
                key,
                payload.get("value"),
                metadata={
                    "created_at": payload.get("updated_at"),
                    "source": "migrate_json",
                },
            )
            result["imported"] += 1
        except Exception as e:  # noqa: BLE001
            result["error"] = f"导入失败 @ {key}: {e}"
            return result
    return result


def migrate_jsonl_to_sqlite(
    jsonl_path: Path,
    storage: SQLiteStorage,
    key_field: str = "ts",
    backup_suffix: str = ".bak",
) -> MigrationResult:
    """把 mid_term 的 notes.jsonl 迁到 SQLite；以 ts 字符串作 key。"""
    result: MigrationResult = MigrationResult(
        imported=0, skipped=0, backup_path="", source=str(jsonl_path),
    )
    if not jsonl_path.exists():
        result["error"] = f"源文件不存在: {jsonl_path}"
        return result

    backup = jsonl_path.with_name(jsonl_path.name + backup_suffix)
    try:
        backup.write_text(jsonl_path.read_text(encoding="utf-8"), encoding="utf-8")
        result["backup_path"] = str(backup)
    except (OSError, UnicodeError) as e:
        result["error"] = f"备份失败: {e}"
        return result

    try:
        lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as e:
        result["error"] = f"读取失败: {e}"
        return result

    for lineno, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        try:
            note = json.loads(line)
        except json.JSONDecodeError:
            result["skipped"] += 1
            continue
        ts = note.get(key_field, f"line-{lineno}")
        try:
            storage.set(
                str(ts), note,
                metadata={"source": "migrate_jsonl", "line": lineno},
            )
            result["imported"] += 1
        except Exception as e:  # noqa: BLE001
            result["error"] = f"导入失败 @ line {lineno}: {e}"
            return result
    return result


def rollback_migration(backup_path: Path, original_path: Path) -> bool:
    """从 .bak 恢复原文件；返回是否成功。"""
    try:
        if not backup_path.exists():
            return False
        original_path.write_text(backup_path.read_text(encoding="utf-8"), encoding="utf-8")
        return True
    except (OSError, UnicodeError):
        return False