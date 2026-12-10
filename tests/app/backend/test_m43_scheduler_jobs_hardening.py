"""Issue #37：临时数据库与受控线程验证调度边界，不访问网络。"""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.backend import daily_papers as dp, paper_add_jobs as jobs
from app.backend import proactive_scheduler as scheduler
from app.backend.research_projects import ProjectStore


@pytest.mark.parametrize('replace', [False, True])
def test_worker_cleanup_preserves_replacement(tmp_path, monkeypatch, replace):
    projects = ProjectStore(tmp_path / 'projects.db')
    key = jobs._key(projects, 'paper')
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(jobs, '_owns', lambda *a: True)
    monkeypatch.setattr(jobs, '_finish', lambda *a: None)
    def classify(*args):
        entered.set()
        assert release.wait(5)
        return 'ok', ''
    monkeypatch.setattr(jobs, '_classify', classify)
    thread = threading.Thread(target=jobs._generate, args=(
        projects, tmp_path, {'id': 'paper'}, ('classify',), 1, None, None, None))
    replacement = (2, threading.Thread())
    try:
        with jobs._guard:
            jobs._workers[key] = (1, thread)
            thread.start()
        assert entered.wait(5)
        if replace:
            with jobs._guard:
                jobs._workers[key] = replacement
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        assert jobs._workers.get(key) == (replacement if replace else None)
    finally:
        release.set()
        thread.join(5)
        jobs._workers.pop(key, None)


def test_classify_rechecks_after_model_reply(tmp_path, monkeypatch):
    projects = ProjectStore(tmp_path / 'projects.db')
    versions = {'project': 1}
    monkeypatch.setattr(jobs, '_direction_snapshot', lambda p: ([{}], versions))
    monkeypatch.setattr(jobs, '_classification', lambda *a: {})
    recorded = Mock()
    monkeypatch.setattr(jobs, 'record_client_result', recorded)
    with jobs.connection(projects) as conn:
        conn.execute("INSERT INTO paper_add_jobs VALUES ('paper','classify','running','',1,NULL)")
    def reply(*a, **kw):
        # 模拟模型生成期间另一调用先提交同版本建议。
        with jobs.connection(projects) as conn:
            conn.execute("INSERT INTO paper_add_proposals VALUES ('first','paper','proposed',?,?, '',1,NULL)",
                         (jobs.encode(versions), '{}'))
        return {'text': '{}'}
    client = SimpleNamespace(model='fixture', chat_full=reply)
    monkeypatch.setattr(jobs, 'build_client', lambda t: (client, ''))
    assert jobs._classify(projects, {'id': 'paper', 'title': 'T'}, 1, None) == ('skipped', '已有建议')
    with jobs.connection(projects) as conn:
        assert conn.execute('SELECT count(*) FROM paper_add_proposals').fetchone()[0] == 1
    assert recorded.call_args.args[1] is True


@pytest.fixture
def clean_scheduler():
    scheduler.reset_c8_singletons()
    yield
    scheduler.reset_c8_singletons()


def test_daily_acceptance_retries_and_blocks_reentry(monkeypatch, clean_scheduler):
    from app.backend.paper_scans import ScanService
    start = Mock(side_effect=[RuntimeError('temporary'), {}])
    monkeypatch.setattr(ScanService, 'start', start)
    async def run():
        await scheduler._maybe_run_daily_papers()
        assert scheduler._last_daily_scan_date is None
        await asyncio.gather(*(scheduler._maybe_run_daily_papers() for _ in range(3)))
        assert scheduler._last_daily_scan_date is not None
        await scheduler._maybe_run_daily_papers()
    asyncio.run(run())
    assert start.call_count == 2


def test_worker_timeout_cleans_up_waiting_task():
    async def run():
        worker_stopped = asyncio.Event()

        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                worker_stopped.set()

        with pytest.raises(asyncio.TimeoutError):
            await scheduler._wait_for_worker(worker(), timeout=0.01)

        assert worker_stopped.is_set()

    asyncio.run(run())


def test_shutdown_stops_scheduler_when_worker_finishes(monkeypatch, clean_scheduler):
    from core import scheduled_tasks

    async def noop():
        pass

    async def unexpected_quota_tick():
        pytest.fail("关闭请求后启动了下一项配额调度")

    monkeypatch.setenv("CUSTOM_SCHEDULES_ENABLED", "1")
    monkeypatch.setattr(scheduler, "_SCHEDULER_ENABLED", True)
    monkeypatch.setattr(scheduler, "_get_bridge_hub", lambda: None)
    monkeypatch.setattr(scheduler, "_maybe_run_daily_papers", noop)
    monkeypatch.setattr(scheduler, "_maybe_run_daily_blogs", noop)
    monkeypatch.setattr(scheduler, "_maybe_tick_quota_harvester", unexpected_quota_tick)

    async def run():
        loop = asyncio.get_running_loop()
        worker_completed = asyncio.Event()

        async def finish_worker(callback):
            assert callback is scheduled_tasks.run_due_jobs
            loop.call_soon(task.cancel)
            worker_completed.set()

        monkeypatch.setattr(scheduler.asyncio, "to_thread", finish_worker)
        task = asyncio.create_task(scheduler.run_c8_scheduler())
        await asyncio.wait_for(task, timeout=2)
        assert worker_completed.is_set()

    asyncio.run(run())


@pytest.mark.parametrize('always_fail,attempts', [(False, 2), (True, 4)])
def test_broadcast_retry_in_real_loop(monkeypatch, clean_scheduler, always_fail, attempts):
    scheduler._feed_paper_alert({'papers': [{'id': 'paper', 'title': 'T'}]})
    calls = []
    async def broadcast(message):
        calls.append(message)
        if always_fail or len(calls) == 1:
            raise RuntimeError('temporary')
    async def noop():
        pass
    for name in ('_maybe_run_daily_papers', '_maybe_run_daily_blogs',
                 '_maybe_run_scheduled_tasks', '_maybe_tick_quota_harvester'):
        monkeypatch.setattr(scheduler, name, noop)
    monkeypatch.setattr(scheduler, '_SCHEDULER_ENABLED', True)
    monkeypatch.setattr(scheduler, '_get_idle_detector', lambda: SimpleNamespace(is_idle=lambda: False))
    monkeypatch.setattr(scheduler, '_get_task_reminder', lambda: SimpleNamespace(get_due=lambda: []))
    monkeypatch.setattr(scheduler, '_get_paper_alert', lambda: SimpleNamespace(_subscriptions={}))
    monkeypatch.setattr(scheduler, '_get_bridge_hub', lambda: SimpleNamespace(broadcast=broadcast))
    ticks = 0
    async def sleep(interval):
        nonlocal ticks
        ticks += 1
        if ticks == 6:
            raise asyncio.CancelledError
    monkeypatch.setattr(scheduler.asyncio, 'sleep', sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.run_c8_scheduler())
    assert len(calls) == attempts
    assert scheduler._scanned_papers == []
    assert scheduler._paper_retry_counts == ({'paper': 3} if always_fail else {})
    scheduler.reset_c8_singletons()
    assert scheduler._paper_retry_counts == {}


def test_scan_serializes_cache_and_seen(tmp_path, monkeypatch):
    from skills.research import arxiv_daily as ad
    config = str(tmp_path / 'config.json')
    monkeypatch.setattr(dp, 'store_path', lambda: tmp_path / 'daily_papers.json')
    sub = dict(name='fixture', keywords=['test'], categories=[], max_results=1)
    monkeypatch.setattr(dp, 'load_subscriptions', lambda path: [sub])
    monkeypatch.setattr(dp, '_recommend_switch', lambda path: None)
    entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
    def fetch(**kw):
        entered.set()
        assert release.wait(5)
        return dict(papers=[dict(arxiv_id='2610.00001', title='T')], new_count=1,
                    fetched_count=1, subscription_snapshot=sub)
    fetch_mock = Mock(side_effect=fetch)
    merge = Mock()
    monkeypatch.setattr(ad, 'run', fetch_mock)
    monkeypatch.setattr(ad, '_merge_seen', merge)
    original = dp._scan_lock_for
    def lock_for(path):
        if entered.is_set():
            second_entered.set()
        return original(path)
    monkeypatch.setattr(dp, '_scan_lock_for', lock_for)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(dp.scan_once, config_path=config, analyze=False)
        try:
            assert entered.wait(5)
            second = pool.submit(dp.scan_once, config_path=config, analyze=False)
            assert second_entered.wait(5)
        finally:
            release.set()
        a, b = first.result(5), second.result(5)
    assert a == b == dp.load_result()
    assert a['status'] == 'ok'
    assert fetch_mock.call_count == merge.call_count == 1
    assert original(config) is original(str(tmp_path / '.' / 'config.json'))
