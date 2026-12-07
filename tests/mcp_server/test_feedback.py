"""反馈 v2 契约与显式升级；旧结构用独立 SQL 夹具，避免随实现一起变。"""
import json
import sqlite3
from contextlib import closing

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server import state, tools
from mcp_server.server import Service

OLD_SCHEMA = """CREATE TABLE paper_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('saved','read','hidden','rating')),
    on_value INTEGER, rating INTEGER, ts TEXT NOT NULL, actor TEXT, search_id INTEGER)"""
BASE = dict.fromkeys(('saved', 'read', 'hidden', 'rating'))
PID, OTHER = 'a' * 32, 'b' * 32


@pytest.fixture
def old_path(tmp_path):
    path = tmp_path / 'old.db'
    with sqlite3.connect(path) as conn:
        conn.execute(OLD_SCHEMA)
        conn.execute("INSERT INTO paper_feedback VALUES (17,'p','saved',1,NULL,'old','mcp',23)")
    return path


def test_connect_does_not_upgrade_old_table_and_old_serialization_is_identical(old_path):
    with closing(state.connect_state(old_path)) as conn:
        assert state.feedback_schema_version(conn) == 1
        columns = [row[1] for row in conn.execute('PRAGMA table_info(paper_feedback)')]
        assert columns == ['id', 'paper_id', 'state', 'on_value', 'rating', 'ts', 'actor', 'search_id']
        assert json.dumps(state.user_state_of(conn, ['none'])['none']) == json.dumps(BASE)
        for flag in ('saved', 'read', 'hidden'):
            state.add_feedback(conn, 'p', flag, ts='on', actor='mcp', search_id=23)
            assert state.user_state_of(conn, ['p'])['p'][flag] == 'on'
            state.add_feedback(conn, 'p', flag, on=False, ts='off')
            assert state.user_state_of(conn, ['p'])['p'][flag] is None
        state.add_feedback(conn, 'p', 'rating', rating=4)
        assert state.user_state_of(conn, ['p'])['p']['rating'] == 4
        state.add_feedback(conn, 'p', 'rating')
        assert json.dumps(state.user_state_of(conn, ['p'])['p']) == json.dumps(BASE)
        assert state.feedback_schema_version(conn) == 1


@pytest.mark.parametrize('values', [
    {'state': 'not_interested'}, {'state': 'meeting'}, {'state': 'project', 'project_id': PID},
    {'state': 'not_interested', 'reason': 'off_topic'}, {'state': 'read', 'project_id': PID},
    {'state': 'saved', 'source': 'app'}, {'state': 'read', 'source': ''},
])
def test_old_schema_new_writes_give_migration_instruction(old_path, values):
    with closing(state.connect_state(old_path)) as conn:
        with pytest.raises(RuntimeError, match='反馈表还是旧结构，请先运行 python -m scripts.ops.migrate_feedback --apply'):
            state.add_feedback(conn, 'p', **values)
        assert conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 1


def test_new_optional_state_shape_and_per_project_latest_append(tmp_path):
    with closing(state.connect_state(tmp_path / 'new.db')) as conn:
        assert state.feedback_schema_version(conn) == 2
        assert state.user_state_of(conn, ['none']) == {'none': BASE}
        state.add_feedback(conn, 'p', 'saved', ts='saved')
        assert state.user_state_of(conn, ['p'])['p'] == {**BASE, 'saved': 'saved'}
        state.add_feedback(conn, 'p', 'not_interested', reason='off_topic', ts='z')
        assert state.user_state_of(conn, ['p'])['p'] == {
            **BASE, 'saved': 'saved', 'not_interested': 'z', 'not_interested_reason': 'off_topic'}
        state.add_feedback(conn, 'p', 'not_interested', on=False, ts='a')
        values = state.user_state_of(conn, ['p'])['p']
        assert values['not_interested'] is None and values['not_interested_reason'] is None
        state.add_feedback(conn, 'p', 'meeting', ts='meeting')
        assert state.user_state_of(conn, ['p'])['p']['meeting'] == 'meeting'
        state.add_feedback(conn, 'p', 'meeting', on=False)
        assert state.user_state_of(conn, ['p'])['p']['meeting'] is None
        state.add_feedback(conn, 'p', 'project', project_id=OTHER, ts='z')
        state.add_feedback(conn, 'p', 'project', project_id=PID, ts='a')
        assert state.user_state_of(conn, ['p'])['p']['projects'] == [PID, OTHER]
        state.add_feedback(conn, 'p', 'project', project_id=OTHER, on=False)
        assert state.user_state_of(conn, ['p'])['p']['projects'] == [PID]
        state.add_feedback(conn, 'p', 'project', project_id=PID, on=False)
        assert state.user_state_of(conn, ['p'])['p']['projects'] == []
        state.add_feedback(conn, 'read-only', 'read', project_id=PID, source='app')
        assert set(state.user_state_of(conn, ['read-only'])['read-only']) == set(BASE)


@pytest.mark.parametrize('values', [
    {'state': 'unknown'}, {'state': 'read', 'reason': 'off_topic'},
    {'state': 'not_interested', 'reason': 'unknown'}, {'state': 'not_interested', 'reason': ''},
    {'state': 'not_interested', 'on': False, 'reason': 'invalid'},
    {'state': 'project'}, {'state': 'project', 'project_id': 'x' * 32},
    {'state': 'project', 'project_id': 'a' * 31}, {'state': 'project', 'project_id': PID + '\n'},
    {'state': 'project', 'on': False}, {'state': 'read', 'project_id': 42},
    {'state': 'rating', 'rating': True}, {'state': 'rating', 'rating': 0}, {'state': 'read', 'on': 1},
])
def test_feedback_validation_leaves_no_row(tmp_path, values):
    with closing(state.connect_state(tmp_path / 'new.db')) as conn:
        with pytest.raises(ValueError):
            state.add_feedback(conn, 'p', **values)
        assert conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 0


@pytest.mark.parametrize('reason', ['off_topic', 'too_theoretical', 'benchmark_only', 'seen_similar', 'other', None])
def test_allowed_reasons_and_context_project(tmp_path, reason):
    with closing(state.connect_state(tmp_path / 'new.db')) as conn:
        state.add_feedback(conn, 'p', 'not_interested', reason=reason, project_id=PID)
        assert state.user_state_of(conn, ['p'])['p']['not_interested_reason'] == reason
        assert 'projects' not in state.user_state_of(conn, ['p'])['p']


def test_explicit_upgrade_keeps_id_old_columns_and_null_new_columns(old_path):
    with closing(state.connect_state(old_path)) as conn:
        before = conn.execute('SELECT * FROM paper_feedback').fetchall()
        state.upgrade_feedback_schema(conn)
        assert state.feedback_schema_version(conn) == 2
        assert conn.execute('SELECT * FROM paper_feedback').fetchall() == [(*before[0], None, None, None)]
        state.upgrade_feedback_schema(conn)
        assert state.add_feedback(conn, 'p', 'meeting') == 18


def test_upgrade_failure_rolls_back_original_table(old_path):
    with closing(state.connect_state(old_path)) as conn:
        # 模拟复制失败，不允许 DROP 原表后留下半个新表。
        conn.execute('CREATE TABLE paper_feedback_v2 (occupied INTEGER)')
        before = conn.execute('SELECT * FROM paper_feedback').fetchall()
        with pytest.raises(sqlite3.Error):
            state.upgrade_feedback_schema(conn)
        assert state.feedback_schema_version(conn) == 1
        assert conn.execute('SELECT * FROM paper_feedback').fetchall() == before


class MissingCopiedRow(sqlite3.Connection):
    def execute(self, sql, parameters=()):
        cursor = super().execute(sql, parameters)
        if sql.startswith('INSERT INTO paper_feedback_v2 '):
            super().execute('DELETE FROM paper_feedback_v2 WHERE id=17')
        return cursor


def test_upgrade_row_count_mismatch_rolls_back_before_dropping_original(old_path):
    with closing(sqlite3.connect(old_path, factory=MissingCopiedRow)) as conn:
        with pytest.raises(AssertionError, match='反馈升级行数不等'):
            state.upgrade_feedback_schema(conn)
        assert state.feedback_schema_version(conn) == 1
        assert conn.execute('SELECT id FROM paper_feedback').fetchall() == [(17,)]
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='paper_feedback_v2'").fetchall() == []


def test_add_feedback_participates_in_callers_transaction(tmp_path):
    with closing(state.connect_state(tmp_path / 'new.db')) as conn:
        conn.execute('BEGIN IMMEDIATE')
        state.add_feedback(conn, 'p', 'read')
        assert conn.in_transaction
        conn.rollback()
        assert state.user_state_of(conn, ['p'])['p'] == BASE


def test_papers_mark_new_parameters_and_service_wrapper(dbs, library):
    conn, state_conn, _ = dbs
    key = library['ids'][0]
    marked = tools.papers_mark(conn, state_conn, key, 'not_interested', reason='seen_similar', project_id=PID)
    assert marked['user_state']['not_interested_reason'] == 'seen_similar'
    assert tools.papers_mark(conn, state_conn, key, 'project', project_id=PID)['user_state']['projects'] == [PID]
    assert tools.papers_mark(conn, state_conn, key, 'meeting')['user_state']['meeting']
    service = Service(library['papers_db'], library['state_db'], use_vector=False)
    result = service.papers_mark(key, 'not_interested', reason='other', project_id=OTHER)
    assert result['user_state']['not_interested_reason'] == 'other'


@pytest.mark.parametrize('values', [
    {'state': 'project'}, {'state': 'read', 'reason': 'other'},
    {'state': 'not_interested', 'reason': 'bad'}, {'state': 'meeting', 'project_id': 'bad'},
])
def test_papers_mark_new_validation_before_search_click(dbs, library, values):
    conn, state_conn, retriever = dbs
    search = tools.papers_search(conn, state_conn, retriever, 'gamma', run_id='test')
    with pytest.raises(ToolError):
        tools.papers_mark(conn, state_conn, library['ids'][0], search_id=search['search_id'], **values)
    clicked = conn.execute('SELECT clicked FROM retrieval_log WHERE id=?', (search['search_id'],)).fetchone()[0]
    assert json.loads(clicked or '[]') == []
    assert state_conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 0


def test_papers_mark_old_schema_is_still_usable_and_new_states_explain_migration(dbs, library, old_path):
    conn, _, _ = dbs
    with closing(state.connect_state(old_path)) as state_conn:
        for flag in ('saved', 'read', 'hidden', 'rating'):
            result = tools.papers_mark(conn, state_conn, library['ids'][0], flag)
            assert set(result['user_state']) == set(BASE)
        for values in ({'state': 'meeting'}, {'state': 'not_interested', 'reason': 'other'},
                       {'state': 'project', 'project_id': PID}):
            with pytest.raises(ToolError, match='scripts.ops.migrate_feedback --apply'):
                tools.papers_mark(conn, state_conn, library['ids'][0], **values)
