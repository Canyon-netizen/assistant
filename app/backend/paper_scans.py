"""论文扫描任务：本机持久化、手动/每日共用、协作式停止。"""
from __future__ import annotations

import os

import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from core.paths import data_path

_LOCK = threading.RLock()
_WORKERS = {}
_ACTIVE = {"queued", "running", "stopping"}
_TERMINAL = {"succeeded", "partial", "failed", "skipped", "stopped", "interrupted"}
#: 合法的扫描阶段。⚠ **改动必须同步前端白名单**
#: `app/frontend/js/proactive-client.js` 的 `SCAN_PHASES`（:729）：前端对
#: 未知 phase 会判「扫描任务响应无法判读」⇒ 只在后端加一个新值 = 接口契约破。
#: 2026-10-17 的反例：`_execute` 曾写 `phase="ingesting"`，这里没有它，
#: 前端也不认它 ⇒ 成功扫描的记录变得**谁都读不了**（后端 `_read` 抛
#: «扫描记录无法判读»，收尾自读抛进线程，下一次读按 interrupted 收尸）。
_PHASES = {"queued", "preparing", "scanning", "analyzing", "persisting", "finished"}


class ScanConflict(ValueError):
    """已有扫描，或同一请求号的选项不同。"""


class ScanStoreError(RuntimeError):
    """记录存在但不可判读，不能当作没有扫描。"""


@dataclass
class _Worker:
    id: str
    stop: threading.Event = field(default_factory=threading.Event)
    reason: str = ""
    cause: str = "user"
    thread: object = None
    timer: object = None


class ScanService:
    def __init__(self, path=None, *, budget=300, read_only=False):
        self.path = data_path("paper_scans.db") if path is None else Path(path)
        self.key = str(self.path.resolve())
        self.budget = budget
        self.read_only = read_only

    def _connect(self):
        if self.read_only:
            return sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=5)
        try:
            con.execute("CREATE TABLE IF NOT EXISTS paper_scans (id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, started_at REAL NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL)")
            con.commit()
            return con
        except Exception:
            con.close()
            raise

    def _read(self, con, id=None):
        row = con.execute("SELECT id,payload FROM paper_scans WHERE id=?", (id,)).fetchone() if id else con.execute("SELECT id,payload FROM paper_scans ORDER BY rowid DESC LIMIT 1").fetchone()
        if row is None:
            return None
        job = json.loads(row[1])
        if (not isinstance(job, dict) or not isinstance(job.get("state"), str)
                or job["state"] not in _ACTIVE | _TERMINAL
                or job.get("id") != row[0] or not re.fullmatch(r"[0-9a-f]{32}", str(job.get("id", "")))
                or not re.fullmatch(r"[0-9a-f]{32}", str(job.get("request_id", "")))
                or type(job.get("analyze")) is not bool or type(job.get("force")) is not bool
                or any(type(job.get(k)) is not int or job[k] < 0 for k in ("completed", "total", "paper_count"))
                or job["completed"] > job["total"] or not isinstance(job.get("reason"), str)
                or not isinstance(job.get("phase"), str) or job["phase"] not in _PHASES
                or not isinstance(job.get("source"), str) or job["source"] not in {"manual", "automatic"}
                or not isinstance(job.get("current_subscription"), str)):
            raise ScanStoreError("扫描记录无法判读")
        return job

    @staticmethod
    def _write(con, job):
        con.execute("UPDATE paper_scans SET payload=?, state=? WHERE id=?", (json.dumps(job, ensure_ascii=False), job["state"], job["id"]))
        con.commit()

    def _recover(self, con):
        if self.read_only:
            return  # 首页只展示已有状态，恢复仍由原有入口负责。
        for row in con.execute("SELECT id FROM paper_scans WHERE state IN ('queued','running','stopping')").fetchall():
            job = self._read(con, row[0])
            worker = _WORKERS.get(self.key)
            if job["state"] in _ACTIVE and not (worker and worker.id == job["id"] and worker.thread.is_alive()):
                job.update(state="interrupted", phase="finished", finished_at=time.time(),
                           reason="应用已重启或扫描线程已结束；没有完成回执，不推断扫描成功。")
                self._write(con, job)

    def read(self, id=None):
        if id is not None and not re.fullmatch(r"[0-9a-f]{32}", id):
            raise KeyError(id)
        with _LOCK, closing(self._connect()) as con:
            try:
                self._recover(con)
                job = self._read(con, id)
                if id and job is None:
                    raise KeyError(id)
                return {"status": "ok", "job": job}
            finally:
                con.close()

    def history(self, *, limit=20, before=None):
        if type(limit) is not int or not 1 <= limit <= 50 or (before is not None and (type(before) is not int or before < 1)):
            raise ValueError("历史页大小须为 1..50，游标须为正整数")
        with _LOCK, closing(self._connect()) as con:
            self._recover(con)
            # 用受理顺序分页，不依赖系统时钟始终递增。
            rows = con.execute("SELECT rowid,id FROM paper_scans WHERE (? IS NULL OR rowid < ?) ORDER BY rowid DESC LIMIT ?",
                               (before, before, limit + 1)).fetchall()
            items = [self._read(con, row[1]) for row in rows[:limit]]
            return {"status": "ok", "items": items,
                    "next_cursor": rows[limit - 1][0] if len(rows) > limit else None}

    def start(self, *, request_id, analyze=True, force=True, source="manual", subscription_revision=None):
        if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
            raise ValueError("request_id 须为 32 位小写十六进制请求号")
        if type(analyze) is not bool or type(force) is not bool or source not in {"manual", "automatic"}:
            raise ValueError("analyze/force 须为布尔值，来源须为手动或每日扫描")
        if subscription_revision is not None and (not isinstance(subscription_revision, str)
                or not re.fullmatch(r"[0-9a-f]{64}", subscription_revision)):
            raise ValueError("订阅版本须为读取时的 revision")
        with _LOCK, closing(self._connect()) as con:
            try:
                self._recover(con)
                previous = con.execute("SELECT id FROM paper_scans WHERE request_id=?", (request_id,)).fetchone()
                if previous:
                    job = self._read(con, previous[0])
                    if job["analyze"] != analyze or job["force"] != force or job.get("subscription_revision") != subscription_revision:
                        raise ScanConflict("同一请求号的扫描选项不一致，本次没有启动")
                    return {"status": "ok", "job": job, "reused": True}
                latest = self._read(con)
                if latest and latest["state"] in _ACTIVE:
                    if source == "automatic":
                        return {"status": "ok", "job": latest, "reused": True}
                    raise ScanConflict("已有论文扫描正在执行，请查看进度或停止；本次没有启动")
                if subscription_revision is not None:
                    from app.backend.paper_subscriptions import SubscriptionStore
                    if SubscriptionStore().read()["revision"] != subscription_revision:
                        raise ScanConflict("订阅已变化，请重读当前订阅后再扫描；本次没有启动")
                if not force:
                    from app.backend import daily_papers
                    try:
                        last = daily_papers.load_result()
                    except (ValueError, TypeError) as e:
                        raise ScanStoreError("已存扫描结果不可判读") from e
                    if last.get("date") == time.strftime("%Y-%m-%d") and last.get("status") == "ok":
                        return {"status": "ok", "job": latest, "reused": True, "cached": True}
                job = {"id": uuid.uuid4().hex, "request_id": request_id, "state": "queued", "source": source,
                       "analyze": analyze, "force": force, "phase": "queued", "completed": 0, "total": 0,
                       "current_subscription": "", "started_at": time.time(), "finished_at": None,
                       "reason": "等待扫描线程，尚未查询 arXiv。", "paper_count": 0, "result_status": None,
                       "analysis_status": "not_run"}
                job["subscription_revision"] = subscription_revision
                con.execute("INSERT INTO paper_scans VALUES (?,?,?,?,?)", (job["id"], request_id, job["started_at"], job["state"], json.dumps(job, ensure_ascii=False)))
                con.commit()  # 确认受理之前先持久化；写不进去不联网。
                worker = _Worker(job["id"])
                worker.thread = threading.Thread(target=self._execute, args=(worker, job.copy()), daemon=True, name="paper-scan")
                _WORKERS[self.key] = worker
                try:
                    worker.thread.start()
                except Exception as e:
                    job.update(state="failed", phase="finished", reason="扫描线程未能启动", finished_at=time.time())
                    self._write(con, job)
                    raise ScanStoreError("扫描线程未能启动，本次未查询 arXiv") from e
                return {"status": "ok", "job": job, "reused": False}
            finally:
                con.close()

    def stop(self, id, *, reason="已请求停止；等待当前请求结束，保留已抓到的结果，不启动后续订阅。", cause="user"):
        # 已受理的本进程线程有确切身份；停止信号不依赖磁盘还能否写入。
        with _LOCK:
            worker = _WORKERS.get(self.key)
            if worker and worker.id == id and worker.thread.is_alive():
                worker.reason, worker.cause = reason, cause
                worker.stop.set()
        with _LOCK, closing(self._connect()) as con:
            try:
                self._recover(con)
                job = self._read(con, id)
                if job is None:
                    raise KeyError(id)
                if job["state"] in _ACTIVE:
                    worker = _WORKERS.get(self.key)
                    if worker and worker.id == id:
                        job.update(state="stopping", reason=reason)
                        worker.reason, worker.cause = reason, cause
                        worker.stop.set()
                        self._write(con, job)
                return {"status": "ok", "job": job}
            finally:
                con.close()

    def _tick(self, worker, phase, current="", completed=0, total=0):
        with _LOCK, closing(self._connect()) as con:
            try:
                job = self._read(con, worker.id)
                job.update(state="stopping" if worker.stop.is_set() else "running", phase=phase,
                           current_subscription=current, completed=completed, total=total)
                if not worker.stop.is_set():
                    job["reason"] = "正在处理；已完成的抓取会保留，停止须等待在途请求结束。"
                self._write(con, job)
            finally:
                con.close()

    def _execute(self, worker, accepted):
        result = None
        try:
            self._tick(worker, "preparing")
            def expire():
                try:
                    self.stop(worker.id, cause="timeout", reason="扫描达到时间预算，等待在途请求结束后中断。")
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning("扫描预算中断未能写入记录；已向线程发出停止请求")
            worker.timer = threading.Timer(self.budget, expire)
            worker.timer.daemon = True
            worker.timer.start()
            client = None
            if accepted["analyze"] and not worker.stop.is_set():
                from app.backend.chat import build_llm_client
                client, _ = build_llm_client()
            from app.backend import daily_papers
            result = daily_papers.scan_once(force=accepted["force"], llm_client=client,
                analyze=accepted["analyze"], scan_id=worker.id, stop_event=worker.stop,
                progress=lambda *args: self._tick(worker, *args))
            if not isinstance(result, dict) or result.get("status") not in {"ok", "no_new", "error", "paused", "no_subscription", "stopped"}:
                raise RuntimeError("扫描返回了无法判读的状态")
            if result.get("persist_error"):
                raise RuntimeError("扫描结果未能落盘：" + str(result["persist_error"]))
            status = result["status"]
            state = ("interrupted" if worker.cause != "user" else "stopped") if status == "stopped" else (
                "failed" if status == "error" else "skipped" if status in {"paused", "no_subscription"} else
                "partial" if result.get("partial") or result.get("analysis_status") == "degraded" else "succeeded")
            if accepted["source"] == "automatic" and result.get("papers"):
                from app.backend.proactive_scheduler import _feed_paper_alert
                _feed_paper_alert(result)
                # ⚠⚠ 2026-11-11：把扫到的论文**入库**（自动迭代的接线）。
                #   每日扫描一直自动跑，但它只落盘 + 通知
                #   （`daily_papers.scan_once`），而入库那条腿
                #   `db.arxiv_pull.run_pull` **零生产调用方**
                #   （实测 `grep -rn run_pull app/` 只命中注释与本模块）⇒
                #   「自动迭代」一直不是自动的。
                #   ⚠ 挂在这**后台扫描线程**里而不是 60 秒一轮的调度循环：
                #   实测一轮 `run_pull` 19.5 分钟，绝不能挡住循环；
                #   且 `start_from_scan` 只**起线程**就返回（JOB 单例互斥）。
                # ⚠⚠ 这一句**绝不能抛**：入库是锦上添花，
                #   扫到了却没入库要**被看见但不能连累扫描** ——
                #   否则整次扫描被判 failed，而扫描结果其实已落盘、界面正常，
                #   那正是「能力在、入口无」被换个方向再演一遍。
                try:
                    from app.backend.arxiv_pull_api import start_from_scan
                    _pull = start_from_scan(result)
                    if _pull.get("status") in {"ok", "busy"}:
                        # 2026-10-17：原为 "ingesting"，两端白名单都不认（见顶部说明）。
                        self._tick(worker, "persisting",
                                   "正在入库 %d 篇新论文" % (_pull.get("n_papers") or 0))
                    elif _pull.get("reason"):
                        import logging
                        logging.getLogger(__name__).info(
                            "扫描后未入库：%s", _pull.get("reason"))
                except Exception as _pe:                    # noqa: BLE001
                    import logging
                    logging.getLogger(__name__).warning(
                        "扫描后入库未能启动（不影响本次扫描）：%s: %s",
                        type(_pe).__name__, _pe)
            final = {"state": state, "phase": "finished", "finished_at": time.time(),
                     "reason": (("已中断后续处理（%s）；在途请求已结束。" %
                                 ("时间预算" if worker.cause == "timeout" else "应用退出"))
                                if status == "stopped" and worker.cause != "user" else "") + result.get("reason", ""),
                     "paper_count": len(result.get("papers", [])), "result_status": status,
                     "analysis_status": result.get("analysis_status", "not_run")}
        except Exception as e:
            final = {"state": "failed", "phase": "finished", "finished_at": time.time(),
                     "reason": "%s: %s" % (type(e).__name__, e)}
            if isinstance(result, dict) and isinstance(result.get("papers"), list):
                final["paper_count"] = len(result["papers"])
        finally:
            if worker.timer is not None:
                worker.timer.cancel()
        with _LOCK, closing(self._connect()) as con:
            try:
                job = self._read(con, worker.id)
                job.update(final)
                self._write(con, job)
            finally:
                con.close()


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


def interrupt_scans():
    """关服只请求协作式停止；线程未返回时仍保留 stopping，重启再恢复。"""
    with _LOCK:
        for key, worker in list(_WORKERS.items()):
            if worker.thread.is_alive():
                worker.reason, worker.cause = "应用正在退出，扫描已请求中断；在途请求可能尚未结束。", "shutdown"
                worker.stop.set()
                try:
                    ScanService(Path(key)).stop(worker.id, cause=worker.cause, reason=worker.reason)
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning("扫描退出中断未能写入记录；已向线程发出停止请求")


def register_scan_routes(app):
    from fastapi import HTTPException
    from starlette.concurrency import run_in_threadpool
    from skills.research.arxiv_daily import ConfigCorruptError
    from app.backend.paper_reading import ReadingStoreError

    def handle(action):
        try:
            return action()
        except ScanConflict as e:
            raise HTTPException(409, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, "扫描任务不存在") from e
        except (sqlite3.Error, OSError, json.JSONDecodeError, ScanStoreError, ReadingStoreError, ConfigCorruptError) as e:
            raise HTTPException(503, "扫描记录不可用：" + str(e)) from e

    @app.get("/api/proactive/paper-scans")
    async def latest_scan():
        return await run_in_threadpool(handle, lambda: ScanService().read())

    @app.get("/api/proactive/paper-scans/history")
    async def scan_history(limit: int = 20, before: int | None = None):
        try:
            return await run_in_threadpool(handle, lambda: ScanService().history(limit=limit, before=before))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/api/proactive/paper-scans/{id}")
    async def read_scan(id: str):
        return await run_in_threadpool(handle, lambda: ScanService().read(id))

    @app.post("/api/proactive/paper-scans", status_code=202)
    async def start_scan(body: dict):
        if set(body) - {"request_id", "analyze", "force", "subscription_revision"}:
            raise HTTPException(422, "扫描含不支持的字段")
        try:
            return await run_in_threadpool(handle, lambda: ScanService().start(**body))
        except (ValueError, TypeError) as e:
            raise HTTPException(422, str(e)) from e

    @app.post("/api/proactive/paper-scans/{id}/stop")
    async def stop_scan(id: str):
        return await run_in_threadpool(handle, lambda: ScanService().stop(id))

    @app.get("/api/proactive/paper-scans/{id}/result")
    async def download_result(id: str):
        from fastapi.responses import FileResponse
        await run_in_threadpool(handle, lambda: ScanService().read(id))
        from app.backend.daily_papers import store_path
        if not re.fullmatch(r"[0-9a-f]{32}", id):
            raise HTTPException(422, "扫描编号无效")
        path = contained_path(store_path().parent / "paper_scan_results", id + ".json")
        if not path.is_file():
            raise HTTPException(404, "本次扫描尚无已保存的结果")
        from app.backend.paper_reading import scan_result
        await run_in_threadpool(handle, lambda: scan_result(id))
        return FileResponse(path, media_type="application/json", filename="paper-scan-" + id + ".json")
