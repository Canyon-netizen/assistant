# -*- coding: utf-8 -*-
"""回归守卫：论文库路由不阻塞事件循环 + D70 stats 并发缓存与写后失效 + _score_coverage 降开销。"""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.backend import config as cfg_mod
from app.backend import library
from db import connect


def _seed_library_db(path: Path, *, wal: bool = True) -> Path:
    conn = connect(str(path))
    if not wal:
        conn.execute("PRAGMA journal_mode=DELETE")
    papers = [
        ("2601.00001v1", "Paper One", 2026, "arxiv", json.dumps({"score": "0.91"})),
        ("2601.00002v1", "Paper Two", 2025, "arxiv", json.dumps({"score": "8.5"})),
        ("2601.00003v1", "Paper Three", 2024, "biorxiv", json.dumps({})),
    ]
    for pid, title, year, source, meta_json in papers:
        conn.execute(
            "INSERT INTO papers (id, title, abstract, year, source, meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (pid, title, "Abstract for " + pid, year, source, meta_json),
        )
        for seq in range(4):
            conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) VALUES (?, ?, ?, ?, ?)",
                (pid, seq, f"Body text {pid} #{seq} about retrieval systems.", "1 Intro", 12),
            )
    conn.commit()
    conn.close()
    return path


@pytest.fixture()
def sample_db(tmp_path, monkeypatch):
    library._reset_stats_cache()
    library._reset_debt_cache()
    monkeypatch.setattr(library, "_probe_embed_backend", lambda: (None, "测试隔离"))
    db = _seed_library_db(tmp_path / "papers.db", wal=True)
    monkeypatch.setattr(library, "db_path", lambda: db)
    yield db
    library._reset_stats_cache()
    library._reset_debt_cache()


# ── 1. 路由同步非阻塞与注册顺序 ──────────────────────────────────────


def test_library_routes_are_sync_and_preserve_order():
    """所有阻塞式 SQLite/磁盘路由必须是普通 def（进线程池），且严格保持既有顺序。"""
    app = FastAPI()
    library.register_library_routes(app)
    paper_routes = [
        (r.path, sorted(r.methods or ()), r.endpoint)
        for r in app.routes
        if getattr(r, "path", "").startswith("/api/papers")
    ]
    paths = [(p, m) for p, m, _ in paper_routes]
    expected = [
        ("/api/papers/stats", ["GET"]),
        ("/api/papers/debts", ["GET"]),
        ("/api/papers/export.bib", ["GET"]),
        ("/api/papers/{paper_id:path}/figures", ["GET"]),
        ("/api/papers/{paper_id:path}/figures/{name}", ["GET"]),
        ("/api/papers/{paper_id:path}/fulltext", ["GET"]),
        ("/api/papers/{paper_id:path}", ["GET"]),
        ("/api/papers/{paper_id:path}", ["DELETE"]),
        ("/api/papers", ["GET"]),
    ]
    assert paths == expected, f"路由注册顺序漂移：{paths}"
    for path, methods, endpoint in paper_routes:
        assert not inspect.iscoroutinefunction(endpoint), (
            f"阻塞式路由 {methods} {path} 仍是 async def，会冻结 FastAPI 事件循环"
        )


def test_blocking_library_route_does_not_freeze_event_loop(sample_db, monkeypatch):
    """慢 SQLite 列表请求跑在线程池里时，同进程 async 端点必须立即响应。"""
    app = FastAPI()

    @app.get("/ping")
    async def _ping():
        return {"ok": True}

    library.register_library_routes(app)

    entered = threading.Event()
    release = threading.Event()
    real_list = library.list_papers

    def slow_list(*args, **kwargs):
        entered.set()
        release.wait(timeout=3.0)
        return real_list(*args, **kwargs)

    monkeypatch.setattr(library, "list_papers", slow_list)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            slow_task = asyncio.create_task(client.get("/api/papers"))
            for _ in range(100):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set(), "慢列表路由未进入执行"
            t0 = time.monotonic()
            ping_resp = await client.get("/ping")
            ping_dt = time.monotonic() - t0
            release.set()
            list_resp = await slow_task
            return ping_resp, ping_dt, list_resp

    ping_resp, ping_dt, list_resp = asyncio.run(_run())
    assert ping_resp.status_code == 200 and ping_resp.json() == {"ok": True}
    assert ping_dt < 0.5, f"/ping 被同步列表路由阻塞了 {ping_dt:.2f}s"
    assert list_resp.status_code == 200 and list_resp.json()["total"] == 3


# ── 2. D70 stats() 并发单飞 + 指纹自动失效 ───────────────────────────


def test_stats_concurrent_requests_compute_once(sample_db, monkeypatch):
    """8 个并发 stats() 请求命中冷缓存时，底层库聚合只执行 1 次。"""
    real_grades = library._body_grade_counts
    calls = {"count": 0}
    lock = threading.Lock()

    def slow_grades(*args, **kwargs):
        with lock:
            calls["count"] += 1
        time.sleep(0.08)
        return real_grades(*args, **kwargs)

    monkeypatch.setattr(library, "_body_grade_counts", slow_grades)

    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(library.stats())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(results) == 8
    assert calls["count"] == 1, f"8 个并发 stats() 执行了 {calls['count']} 次全库统计（应为 1 次）"
    assert all(r["status"] == "ok" and r["papers"] == 3 for r in results)
    assert sum(1 for r in results if r["cached"] is False) == 1
    assert sum(1 for r in results if r["cached"] is True) == 7
    assert all("measured_at" in r and "age_seconds" in r for r in results)


@pytest.mark.parametrize("wal", [True, False])
def test_stats_cache_invalidates_immediately_on_db_write(tmp_path, monkeypatch, wal):
    """无论 WAL 还是 rollback 模式，外部写库后 stats() 立即读到最新值，不返回旧缓存。"""
    library._reset_stats_cache()
    monkeypatch.setattr(library, "_probe_embed_backend", lambda: (None, "测试隔离"))
    db = _seed_library_db(tmp_path / f"papers_{wal}.db", wal=wal)
    monkeypatch.setattr(library, "db_path", lambda: db)

    first = library.stats()
    assert first["papers"] == 3 and first["cached"] is False
    second = library.stats()
    assert second["papers"] == 3 and second["cached"] is True

    # 外部直接写入一篇新论文
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO papers (id, title, abstract, year, source, meta_json) "
        "VALUES ('2601.00004v1', 'Paper Four', 'abs', 2026, 'arxiv', '{}')"
    )
    conn.commit()
    conn.close()

    after = library.stats()
    assert after["papers"] == 4, f"写库后 stats() 仍返回旧数：{after}"
    assert after["cached"] is False


def test_stats_cache_invalidates_on_delete_and_embed_model_change(sample_db, monkeypatch):
    """delete_paper()、_reset_stats_cache() 以及切换 embed_model 都会立即失效缓存。"""
    s1 = library.stats()
    assert s1["papers"] == 3 and s1["cached"] is False
    s2 = library.stats()
    assert s2["cached"] is True

    deleted = library.delete_paper("2601.00003v1")
    assert deleted["deleted"] is True

    s3 = library.stats()
    assert s3["papers"] == 2 and s3["cached"] is False

    # 切换 embed_model 配置不能命中旧模型的缓存
    monkeypatch.setattr(cfg_mod.config.llm, "embed_model", "custom-test-embed")
    s4 = library.stats()
    assert s4["cached"] is False
    assert s4["index_legs"]["vector"]["configured"] == "custom-test-embed"

    library._reset_stats_cache()
    s5 = library.stats()
    assert s5["cached"] is False


def test_stats_does_not_cache_degraded_missing_db(tmp_path, monkeypatch):
    """库不存在时的降级响应不被缓存，建库后立刻读到正常统计。"""
    library._reset_stats_cache()
    monkeypatch.setattr(library, "_probe_embed_backend", lambda: (None, "测试隔离"))
    db = tmp_path / "later.db"
    monkeypatch.setattr(library, "db_path", lambda: db)

    missing = library.stats()
    assert missing["degraded"] is True and missing["db_exists"] is False

    _seed_library_db(db, wal=True)
    ready = library.stats()
    assert ready["degraded"] is False and ready["papers"] == 3


# ── 3. _score_coverage 仅在 sort=score 计算并按库指纹缓存 ────────────


def test_score_coverage_skipped_for_non_score_sort_and_cached_for_score_sort(sample_db, monkeypatch):
    """普通 GET /api/papers 不扫全表 json.loads；sort=score 按库指纹缓存且写库即失效。"""
    calls = {"n": 0}
    real_cov = library._score_coverage

    def spy_cov(*args, **kwargs):
        calls["n"] += 1
        return real_cov(*args, **kwargs)

    monkeypatch.setattr(library, "_score_coverage", spy_cov)

    normal = library.list_papers(sort="date", limit=10)
    assert normal["status"] == "ok"
    assert "score_coverage" in normal and normal["score_coverage"] is None
    assert calls["n"] == 0, "sort=date 不应触发 _score_coverage 全表扫描"

    # 切回真实函数，测 sort=score 的指纹缓存命中与自动失效
    monkeypatch.setattr(library, "_score_coverage", real_cov)
    sql_log = []
    real_connect = sqlite3.connect

    def traced_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(sql_log.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", traced_connect)

    p1 = library.list_papers(sort="score", limit=2, offset=0)
    assert p1["score_coverage"] == {"total": 3, "scored": 2}
    cov_sql_p1 = [s for s in sql_log if "COUNT(assistant_score(" in s]
    assert len(cov_sql_p1) == 1, f"首次 sort=score 应跑 1 次覆盖率查询，实际 {len(cov_sql_p1)}"

    # 第二页再次请求应直接命中指纹缓存，0 次重跑 _score_coverage 全表 SQL
    sql_log.clear()
    p2 = library.list_papers(sort="score", limit=2, offset=2)
    assert p2["score_coverage"] == {"total": 3, "scored": 2}
    cov_sql_p2 = [s for s in sql_log if "COUNT(assistant_score(" in s]
    assert len(cov_sql_p2) == 0, f"翻页 sort=score 应命中指纹缓存（0 次 SQL），实际 {len(cov_sql_p2)}"

    # 写入一篇新带分论文后，指纹变化自动失效缓存，立即更新 coverage
    monkeypatch.setattr(sqlite3, "connect", real_connect)
    conn = sqlite3.connect(str(sample_db))
    conn.execute(
        "INSERT INTO papers (id, title, abstract, year, source, meta_json) "
        "VALUES ('2601.00005v1', 'Paper Five', 'abs', 2026, 'arxiv', ?)",
        (json.dumps({"score": "0.95"}),),
    )
    conn.commit()
    conn.close()

    p3 = library.list_papers(sort="score", limit=2, offset=0)
    assert p3["score_coverage"] == {"total": 4, "scored": 3}
