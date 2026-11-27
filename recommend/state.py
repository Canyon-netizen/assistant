"""在共享状态库里管理推荐表；表定义集中保存，供后续运行记录扩展。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from mcp_server.state import connect_state


TABLES = {
    "recommend_pools": [
        ("day", "TEXT PRIMARY KEY"), ("categories_key", "TEXT PRIMARY KEY"),
        ("categories_json", "TEXT"), ("paper_ids_json", "TEXT"),
        ("ids_sha256", "TEXT"), ("fetched_at", "TEXT"), ("source", "TEXT"),
    ],
    "recommend_runs": [
        ("run_id", "TEXT PRIMARY KEY"), ("day", "TEXT"), ("started_at", "TEXT"),
        ("finished_at", "TEXT"), ("status", "TEXT"), ("config_json", "TEXT"),
        ("pool_json", "TEXT"), ("recall_json", "TEXT"), ("scores_json", "TEXT"),
        ("selection_json", "TEXT"), ("notes_json", "TEXT"), ("tokens_json", "TEXT"),
        ("error", "TEXT"),
    ],
}

RUN_STATUSES = {"running", "ok", "partial", "budget_stopped", "stopped", "error"}
JSON_FIELDS = {name for name, definition in TABLES["recommend_runs"] if name.endswith("_json")}


def _create_table(conn, table, columns) -> None:
    primary = [name for name, definition in columns if "PRIMARY KEY" in definition]
    definitions = []
    for name, definition in columns:
        if len(primary) > 1:
            definition = definition.replace(" PRIMARY KEY", "")
        definitions.append(f'"{name}" {definition}')
    if len(primary) > 1:
        definitions.append("PRIMARY KEY (" + ",".join(primary) + ")")
    conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({','.join(definitions)})")


def open_state(path=None) -> sqlite3.Connection:
    conn = connect_state(path)
    try:
        with conn:
            for table, columns in TABLES.items():
                _create_table(conn, table, columns)
    except BaseException:
        conn.close()
        raise
    return conn


def get_pool(conn, day, categories_key) -> dict | None:
    row = conn.execute(
        "SELECT day,categories_json,paper_ids_json,ids_sha256,fetched_at,source "
        "FROM recommend_pools WHERE day=? AND categories_key=?",
        (str(day), categories_key)).fetchone()
    if row is None:
        return None
    return {"day": row[0], "categories": json.loads(row[1]), "paper_ids": json.loads(row[2]),
            "ids_sha256": row[3], "fetched_at": row[4], "source": row[5]}


def save_pool(conn, record) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO recommend_pools "
            "(day,categories_key,categories_json,paper_ids_json,ids_sha256,fetched_at,source) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(record["day"]), ",".join(sorted(set(record["categories"]))),
             json.dumps(record["categories"], ensure_ascii=False),
             json.dumps(record["paper_ids"], ensure_ascii=False), record["ids_sha256"],
             record["fetched_at"], record["source"]))


def start_run(conn, day, config=None, *, run_id=None) -> str:
    run_id = run_id or uuid4().hex
    values = {"run_id": run_id, "day": str(day), "started_at": datetime.now(timezone.utc).isoformat(),
              "finished_at": None, "status": "running", "error": None}
    for name in JSON_FIELDS:
        values[name] = json.dumps(config if name == "config_json" and config is not None else {},
                                  ensure_ascii=False)
    columns = ",".join(values)
    with conn:
        conn.execute(f"INSERT INTO recommend_runs ({columns}) VALUES ({','.join('?' for _ in values)})",
                     tuple(values.values()))
    return run_id


def update_run(conn, run_id, **fields) -> None:
    allowed = {name for name, definition in TABLES["recommend_runs"]} - {"run_id"}
    if fields.keys() - allowed:
        raise ValueError(f"未知运行记录列：{sorted(fields.keys() - allowed)}")
    if "status" in fields and fields["status"] not in RUN_STATUSES:
        raise ValueError("运行状态无效")
    if not fields:
        return
    values = [json.dumps(value, ensure_ascii=False) if name in JSON_FIELDS else value
              for name, value in fields.items()]
    with conn:
        cursor = conn.execute("UPDATE recommend_runs SET " + ",".join(f"{name}=?" for name in fields)
                              + " WHERE run_id=?", (*values, run_id))
        if cursor.rowcount != 1:
            raise ValueError(f"运行不存在：{run_id}")


def _read_runs(cursor) -> list[dict]:
    names = [column[0] for column in cursor.description]
    runs = []
    for row in cursor:
        record = dict(zip(names, row))
        for name in JSON_FIELDS:
            record[name] = json.loads(record[name]) if record[name] is not None else {}
        runs.append(record)
    return runs


def get_run(conn, run_id) -> dict | None:
    records = _read_runs(conn.execute("SELECT * FROM recommend_runs WHERE run_id=?", (run_id,)))
    return records[0] if records else None


def previous_runs(conn, day) -> list[dict]:
    records = _read_runs(conn.execute(
        "SELECT * FROM recommend_runs WHERE day<? AND status IN ('ok','partial') "
        "ORDER BY day ASC, started_at DESC, rowid DESC", (str(day),)))
    latest = {}
    for record in records:
        latest.setdefault(record["day"], record)
    return list(latest.values())
