"""真实 SQLite 跨进程闸门，不用进程锁替代数据库迁移隔离。"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.backend.tasks import TaskStore


def legacy(path):
    with sqlite3.connect(path) as conn:
        conn.execute('''CREATE TABLE research_tasks (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, due_at REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', remind_before_minutes INTEGER NOT NULL DEFAULT 60,
            upcoming_ack INTEGER NOT NULL DEFAULT 0, overdue_ack INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL)''')
        conn.execute("INSERT INTO research_tasks VALUES (?, '旧任务', 1800000000, 'pending', 60, 0, 0, 7, 123, 124)", ('a'*32,))


@pytest.mark.parametrize('initial', ['fresh', 'legacy'])
@pytest.mark.parametrize('column', ['plan_expected', 'review_revision'])
def test_another_process_waits_for_schema_migration_then_reads_consistent_data(tmp_path, monkeypatch, initial, column):
    path = tmp_path/'tasks.db'
    if initial == 'legacy':legacy(path)
    reached, release = threading.Event(), threading.Event()
    connect = sqlite3.connect
    class GatedConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            if threading.current_thread().name.startswith('schema-first') and sql.startswith('ALTER TABLE') and f'ADD COLUMN {column}' in sql:
                reached.set()
                assert release.wait(8), '迁移闸门没有释放'
            return super().execute(sql, *args)
    def own_connection(database, *args, **kwargs):
        if str(database) == str(path):kwargs['factory'] = GatedConnection
        return connect(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', own_connection)
    script = '''import json,sys
from app.backend.tasks import TaskStore
print("started",flush=True)
print(json.dumps(TaskStore(sys.argv[1]).list(),ensure_ascii=False),flush=True)
'''
    env = os.environ.copy();env['ASSISTANT_DATA_DIR'] = str(tmp_path/'worker-data')
    worker = None
    with ThreadPoolExecutor(1,thread_name_prefix='schema-first') as first, ThreadPoolExecutor(1) as reading:
        future = first.submit(TaskStore(path).list)
        try:
            assert reached.wait(3), '生产迁移没有到达被测列'
            worker = subprocess.Popen([sys.executable,'-c',script,str(path)],cwd=Path(__file__).resolve().parents[2],
                env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            assert reading.submit(worker.stdout.readline).result(timeout=3).strip() == 'started'
            # started 在导入完成后发出；另一个进程真正进入生产 TaskStore，
            # 不能在首个迁移仍暂停时完成一次读或尝试重复加列。
            try:
                worker.wait(timeout=.25)
                finished_early = True
            except subprocess.TimeoutExpired:
                finished_early = False
        finally:
            release.set()
            if worker is not None:
                out, err = worker.communicate(timeout=5)
        first_rows = future.result(timeout=3)
    assert not finished_early, '另一进程越过未完成的结构迁移，可能重复加列或读到半成品'
    assert worker.returncode == 0, err
    second_rows = json.loads(out.strip())
    assert first_rows == second_rows
    if initial == 'legacy':
        assert first_rows[0]['id'] == 'a'*32 and first_rows[0]['revision'] == 7
        assert first_rows[0]['created_at'] == 123 and first_rows[0]['updated_at'] == 124
        assert first_rows[0]['review_revision'] == 0
    else:assert first_rows == []
    with connect(path) as conn:
        assert [r[1] for r in conn.execute('PRAGMA table_info(research_tasks)')].count('review_revision') == 1
        assert [r[1] for r in conn.execute('PRAGMA table_info(task_create_requests)')].count('plan_expected') == 1
    assert TaskStore(path).list() == first_rows


def test_failed_schema_migration_rolls_back_added_column_and_preserves_old_task(tmp_path, monkeypatch):
    path=tmp_path/'tasks.db';legacy(path);connect=sqlite3.connect
    class FailedConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith('CREATE TABLE IF NOT EXISTS task_reviews'):
                raise sqlite3.OperationalError('注入后续迁移失败')
            return super().execute(sql,*args)
    def own_connection(database,*args,**kwargs):
        if str(database)==str(path):kwargs['factory']=FailedConnection
        return connect(database,*args,**kwargs)
    monkeypatch.setattr(sqlite3,'connect',own_connection)
    with pytest.raises(sqlite3.OperationalError,match='注入后续迁移失败'):TaskStore(path).list()
    with connect(path) as conn:
        assert 'review_revision' not in {r[1] for r in conn.execute('PRAGMA table_info(research_tasks)')}
        assert conn.execute('SELECT title,revision,created_at,updated_at FROM research_tasks').fetchone()==('旧任务',7,123,124)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='task_create_requests'").fetchone() is None
    monkeypatch.setattr(sqlite3,'connect',connect)
    assert TaskStore(path).list()[0]['review_state']=='none'


def test_damaged_task_database_is_not_reported_as_empty(tmp_path):
    path=tmp_path/'tasks.db';path.write_bytes(b'broken sqlite file')
    with pytest.raises(sqlite3.DatabaseError):TaskStore(path).list()
