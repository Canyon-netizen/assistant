"""本机论文阅读标记与扫描归档展示；不把检索或点击推断为阅读。"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from core.paths import data_path
from mcp_server.state import add_feedback, connect_state, feedback_schema_version, user_state_of
from app.backend.paper_feedback import normalize_paper_id


class ReadingConflict(ValueError):
    """阅读记录已变化，请读取当前记录再操作。"""


class ReadingStoreError(RuntimeError):
    """数据不可判读，不制造空阅读记录。"""


def scan_result(scan_id=None):
    from app.backend import daily_papers
    if scan_id is None:
        try:
            result = daily_papers.load_result()
        except (ValueError, TypeError) as e:
            raise ReadingStoreError("最近扫描结果无法判读：" + str(e)) from e
    else:
        from app.backend.paper_scans import ScanService
        ScanService().read(scan_id)  # 已验证身份；不能用参数指定任意文件。
        path = daily_papers.store_path().parent / "paper_scan_results" / (scan_id + ".json")
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as e:
            raise KeyError("本次扫描尚无已保存的结果") from e
        if not isinstance(result, dict) or result.get("scan_id") != scan_id:
            raise ReadingStoreError("扫描归档与任务身份不一致")
    if result and (not isinstance(result, dict) or result.get("status") not in (
            "ok", "no_new", "error", "paused", "no_subscription", "stopped")
            or not isinstance(result.get("papers"), list)
            or any(not isinstance(p, dict) or not isinstance(p.get("id"), str) for p in result["papers"])):
        raise ReadingStoreError("扫描归档无法判读")
    return result


class ReadingStore:
    def __init__(self, path=None):
        self.path = None if path is None else Path(path)

    @contextmanager
    def _connection(self):
        path = data_path("assistant_state.db") if self.path is None else self.path
        con = connect_state(path)
        try:
            yield con
        finally:
            con.close()

    @staticmethod
    def _read(con, paper_id):
        paper_id = normalize_paper_id(paper_id)
        state = user_state_of(con, [paper_id])[paper_id]
        count = con.execute("SELECT count(*) FROM paper_feedback WHERE paper_id=? AND state='read'", (paper_id,)).fetchone()[0]
        row = con.execute("SELECT ts FROM paper_feedback WHERE paper_id=? AND state='read' ORDER BY id DESC LIMIT 1", (paper_id,)).fetchone()
        if row is None:
            return {"status": "ok", "is_read": False, "revision": 0, "marked_at": None}
        try:
            marked_at = datetime.fromisoformat(row[0].replace('Z', '+00:00')).timestamp()
        except (ValueError, TypeError, AttributeError, OverflowError, OSError) as exc:
            raise ReadingStoreError('阅读记录时间无法判读') from exc
        return {"status": "ok", "is_read": state['read'] is not None, "revision": count, "marked_at": marked_at}

    def overlay(self, payload):
        payload = dict(payload)
        papers = [dict(p) for p in payload.get("alerts", [])]
        try:
            with self._connection() as con:
                # 同页读取来自同一数据库快照，不让并发修改造成一页前后不一致。
                con.execute("BEGIN")
                for paper in papers:
                    paper["reading"] = self._read(con, paper["id"])
            payload.update(reading_status="ok", reading_reason="")
        except (sqlite3.Error, OSError, ReadingStoreError) as e:
            for paper in papers:
                paper["reading"] = None
            payload.update(reading_status="unavailable", reading_reason="阅读记录不可用：%s: %s" % (type(e).__name__, e))
        payload["alerts"] = papers
        return payload

    def save(self, body):
        if (not isinstance(body, dict) or set(body) != {"scan_id", "paper_id", "is_read", "revision"}
                or type(body.get("is_read")) is not bool or type(body.get("revision")) is not int or body["revision"] < 0
                or not isinstance(body.get("paper_id"), str) or not 1 <= len(body["paper_id"]) <= 300
                or (body.get("scan_id") is not None and (not isinstance(body["scan_id"], str)
                    or not re.fullmatch(r"[0-9a-f]{32}", body["scan_id"])))):
            raise ValueError("阅读操作须含扫描号、论文 ID、严格布尔 is_read 和非负整数 revision")
        result = scan_result(body["scan_id"])
        if not any(p["id"] == body["paper_id"] for p in result.get("papers", [])):
            raise KeyError("论文不在该扫描结果中")
        with self._connection() as con:
            # 与版本检查处于同一写事务，两个页面不能覆盖彼此的标记。
            con.execute("BEGIN IMMEDIATE")
            previous = self._read(con, body["paper_id"])
            if previous["revision"] != body["revision"]:
                raise ReadingConflict("阅读记录已变化，本次未保存；请重读论文结果")
            if previous["is_read"] != body["is_read"] or previous["revision"] == 0:
                source = 'app' if feedback_schema_version(con) == 2 else None
                add_feedback(con, normalize_paper_id(body['paper_id']), 'read',
                             on=body['is_read'], actor='app', source=source)
            con.commit()
            return {"status": "ok", "paper_id": body["paper_id"], "reading": self._read(con, body["paper_id"])}


def archived_payload(scan_id):
    from app.backend.daily_papers import alerts_payload
    return ReadingStore().overlay(alerts_payload(scan_result(scan_id)))


def register_reading_routes(app):
    from fastapi import HTTPException
    from starlette.concurrency import run_in_threadpool
    from app.backend.paper_scans import ScanStoreError

    def handle(action):
        try:
            return action()
        except ReadingConflict as e:
            raise HTTPException(409, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, str(e.args[0])) from e
        except (sqlite3.Error, OSError, ReadingStoreError, ScanStoreError, json.JSONDecodeError) as e:
            raise HTTPException(503, "论文记录不可用：" + str(e)) from e
        except (ValueError, TypeError) as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/api/proactive/paper-scans/{scan_id}/papers")
    async def archived_papers(scan_id: str):
        return await run_in_threadpool(handle, lambda: archived_payload(scan_id))

    @app.put("/api/proactive/paper-reading")
    async def mark_paper(body: dict):
        return await run_in_threadpool(handle, lambda: ReadingStore().save(body))
