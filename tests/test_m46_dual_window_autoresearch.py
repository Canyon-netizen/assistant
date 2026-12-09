"""双窗防撞线、会话发布和 API 契约的离线判据。"""
import json
import threading
from dataclasses import asdict
from types import SimpleNamespace as NS

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.session import SessionStore
from app.backend.quota_command_api import register_quota_command_routes
from core import quota_harvester as h
from core.autoresearch_sessions import publish_run_to_session


@pytest.mark.parametrize('hours,weekly_used,used,reason,cap,needed', [
    (96, 0, 0, 'weekly_pacing_wait', 80000, 7),
    (5, 440000, 0, 'weekly_flush_safe_single_window', 60000, 1),
    (18, 300000, 0, 'weekly_pacing_wait', 80000, 3),
    (15.5, 300000, 0, 'weekly_flush_multi_window', 80000, 3),
    (1, 0, 80000, 'five_hour_safety_cap', 0, None),
    (1, 500000, 0, 'weekly_budget_cap', 0, None),
])
def test_dual_math(hours, weekly_used, used, reason, cap, needed):
    now = 1800000000
    p = dict(pacing_mode='dual_window_flush', max_tokens_per_window=100000,
             user_reserve_pct=20, weekly_max_tokens=500000)
    state = dict(next_reset_at=now+18000, weekly_next_reset_at=now+hours*3600,
                 stats=dict(total_tokens=used), weekly_stats=dict(total_tokens=weekly_used))
    result = h.evaluate_pacing(p, state, now=now)
    assert result['reason'] == reason
    assert result['should_run'] == reason.startswith('weekly_flush')
    assert result['run_token_cap'] == cap
    assert result['weekly_windows_needed'] == needed
    assert result['safe_from_5h_trip']
    if reason == 'weekly_pacing_wait':
        assert result['weekly_drain_starts_in_seconds'] == hours*3600 - (needed*18000+3600)


def test_old_profile_defaults_and_manual_usage(tmp_path):
    folder = tmp_path / 'harvester'
    folder.mkdir()
    (folder / 'profiles.json').write_text(json.dumps({'old': dict(profile_id='old')}))
    assert h.load_profiles(tmp_path)['old']['session_mode'] == 'new_thread'
    result = h.evaluate_pacing(dict(pacing_mode='dual_window_flush', max_tokens_per_window=101),
                              {}, now=100, pool_state=dict(manual_used_pct=90))
    assert result['five_hour_safe_cap'] == 90
    assert result['five_hour_safe_remaining'] == 0


def publish(root, **fields):
    profile = asdict(h.HarvesterProfile()) | fields
    return publish_run_to_session(
        root, profile=profile,
        executed_units=[dict(unit_id='u', title='实验方案', project_id='', track='new_problem_plan',
                             operator_id='problem_discovery', output='完整正文：对照实验和统计检验。')],
        deliverables=['result.md'], proposals_created=1,
        plan_summary={'web_papers': [dict(id='paper', title='新论文', year=2026, url='https://example.org')]},
        pacing_reason='weekly_flush_safe_single_window', tokens_used=20,
        cache_hit_rate_pct=80, stopped_reason='weekly_budget_cap')


def test_sessions_and_summary(tmp_path):
    first = publish(tmp_path)
    store = SessionStore(tmp_path / 'sessions')
    item = store.list(origin='autoresearch')[0]
    assert item['id'] == first['session_id']
    assert store.list(origin='chat') == []
    message = store.load(item['id'])['messages'][-1]
    for text in ('推进的任务 / 问题是什么', '如何推进的', '推进结果是什么', '完整正文'):
        assert text in message['content']
    assert first['summary']['web_papers'][0]['title'] == '新论文'
    reused = publish(tmp_path, session_mode='reuse_project_thread')
    assert reused['session_id'] == first['session_id']
    active = publish(tmp_path, session_mode='append_session', target_session_id=first['session_id'])
    assert active['created_new'] and active['fallback_reason'] == 'target_session_active'
    session = store.load(first['session_id'])
    session['updated_at'] = '2000-01-01T00:00:00'
    # 直接构造冷却期已过的磁盘夹具；save 会刷新更新时间。
    (tmp_path / 'sessions' / (session['id'] + '.json')).write_text(json.dumps(session))
    appended = publish(tmp_path, session_mode='append_session', target_session_id=first['session_id'])
    assert appended['session_id'] == first['session_id']


def test_runtime_cap_and_receipt(tmp_path):
    p = h.upsert_profile('dual', dict(pacing_mode='dual_window_flush', weekly_max_tokens=2000,
                                     max_tokens_per_window=2500, user_reserve_pct=20), tmp_path)
    unit = NS(unit_id='u', pack_id='p', prompt='', max_output_tokens=1, task_id='', project_id='',
              operator_id='experiment', title='实验', track='project_advance', deliverable_rel_path='u.md')
    pack = NS(pack_id='p', system_prefix='', context_prefix='', char_count=0)
    plan = NS(packs=[pack], units=[unit, NS(**(vars(unit) | {'unit_id': 'v'}))],
              to_summary_dict=lambda: {})
    planner = NS(build_harvest_plan=lambda *a, **kw: plan)
    class Runner:
        calls = 0

        def call_unit(self, *args):
            self.calls += 1
            return h.UnitCallResult(True, 'ok', output='完整产物', input_tokens=1000, output_tokens=1000)
    runner = Runner()
    result = h._run('dual', tmp_path, None, None, True, False, runner, threading.Event(),
                    planner, respect_pacing=False)
    assert runner.calls == 1
    assert result['stopped_reason'] == 'weekly_budget_cap'
    assert result['session_id'] and result['autoresearch_summary']
    state = json.loads((tmp_path / 'harvester/state.json').read_text())['dual']
    assert state['weekly_stats']['total_tokens'] == 2000
    receipt = json.loads((tmp_path / 'harvester/runs.jsonl').read_text())
    assert receipt['session_title'] == result['session_title']
    status = h.HarvesterManager().status(tmp_path)
    assert status['runs'][0]['session_id'] == result['session_id']
    assert status['pacing_preview']['dual']['reason'] == 'weekly_budget_cap'
    assert p['weekly_max_tokens'] == 2000


@pytest.mark.parametrize('bad', [dict(weekly_max_tokens=0), dict(weekly_reset_at='bad'),
                                dict(target_session_id='../x'), dict(allow_web_paper_search=1)])
def test_api(tmp_path, monkeypatch, bad):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    app = FastAPI()
    register_quota_command_routes(app)
    with TestClient(app) as client:
        url = '/api/quota-center/harvester/profiles/dual_api'
        fields = dict(pacing_mode='dual_window_flush', work_mode='new_problem_first',
                      weekly_max_tokens=500000, weekly_window_seconds=604800,
                      weekly_reset_at='2026-12-12T12:00:00+08:00',
                      weekly_flush_buffer_minutes=60, allow_web_paper_search=False,
                      session_mode='append_session', target_session_id='chat_123')
        assert client.put(url, json=fields).status_code == 200
        assert client.put(url, json=bad).status_code == 422


def test_pre_reset_flush_does_not_shadow_weekly_remaining():
    now = 1800000000
    p = dict(pacing_mode='pre_reset_flush', user_reserve_pct=20, pre_reset_flush_minutes=45)
    res = h.evaluate_pacing(p, dict(next_reset_at=now + 600), now=now, pool_state=dict(remaining_pct=15))
    assert res['should_run'] is True
    assert res['weekly_remaining'] is None


def test_end_to_end_new_problem_web_search_dual_window_session(tmp_path, monkeypatch):
    import sqlite3
    import time
    from app.backend import session as session_mod
    from app.backend.session import register_session_routes
    from core import harvester_planner as hp

    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('RA_DISABLE_USAGE_ANALYTICS', '1')
    monkeypatch.setattr(session_mod, '_store', SessionStore(tmp_path / 'sessions'))
    monkeypatch.setattr(h, '_ACTIVITY', float('-inf'))
    monkeypatch.setattr(hp.token_efficiency, 'query_adoption_stats', lambda **kw: {})

    with sqlite3.connect(tmp_path / 'papers.db') as db:
        db.executescript('''
        CREATE TABLE papers(id TEXT, title TEXT, abstract TEXT, year INT, venue TEXT, citation_count INT);
        CREATE TABLE chunks(id TEXT, paper_id TEXT, seq INT, text TEXT);
        CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED);
        ''')
        db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)',
                   ('p0', 'Test-time reasoning scaling', 'Local abstract', 2026, 'ICML', 50))
        db.execute('INSERT INTO chunks VALUES (?,?,?,?)', ('c0', 'p0', 0, 'Local evidence chunk'))
        db.execute('INSERT INTO papers_fts VALUES (?,?,?)', ('Test-time reasoning scaling', 'Local abstract', 'p0'))

    monkeypatch.setattr(
        'skills.research.arxiv_search.run',
        lambda query, **kw: [dict(
            arxiv_id='2612.00042',
            title='Adaptive Budgeted Tree Search for Reasoning',
            authors=['Alice Zhang', 'Bob Li'],
            abstract='A fresh arXiv paper on adaptive budgeted reasoning.',
            published='2026-12-01',
            url='https://arxiv.org/abs/2612.00042',
        )],
    )

    now = time.time()
    h.upsert_profile('dual_research', dict(
        name='双层实验方案引擎',
        pacing_mode='dual_window_flush',
        work_mode='new_problem_first',
        max_tokens_per_window=100000,
        user_reserve_pct=20,
        weekly_max_tokens=60000,
        weekly_reset_at='',
        allow_web_paper_search=True,
        session_mode='new_thread',
    ), tmp_path)
    (tmp_path / 'harvester/state.json').write_text(json.dumps({
        'dual_research': {
            'window_id': 1,
            'window_started_at': now - 3600,
            'next_reset_at': now + 14400,
            'weekly_started_at': now - 600000,
            'weekly_next_reset_at': now + 3600 * 4,
            'stats': {},
            'weekly_stats': {},
            'completed_units': [],
            'lifetime': {},
        }
    }), encoding='utf-8')

    class Runner:
        def call_unit(self, pack, unit, stop_event=None):
            text = (
                f'# {unit.title}\n\n完整实验方案细节：数据集 GSM8K/MATH、公平基线、消融表与 Kill Test。\n'
                '```json\n[{"title": "Adaptive Budgeted Reasoning Kill-Test", '
                '"core_insight": "Dynamic branching", "kill_test": "Small 200-sample eval", '
                '"novelty_score": 0.9, "impact_score": 0.85, "feasibility_score": 0.8}]\n```'
            )
            return h.UnitCallResult(True, 'ok', output=text, input_tokens=200, output_tokens=300, cache_read_tokens=1500)

    result = h.run_harvest_once('dual_research', data_dir=tmp_path, max_units=4, runner=Runner(), respect_pacing=True)
    assert len(result['deliverables']) == 4
    assert result['session_id']
    assert 'Adaptive Budgeted Tree Search for Reasoning' in result['autoresearch_summary']['how']
    assert result['autoresearch_summary']['web_papers'][0]['id'] == '2612.00042'

    app = FastAPI()
    register_quota_command_routes(app)
    register_session_routes(app)
    with TestClient(app) as client:
        sessions = client.get('/api/chat/sessions?origin=autoresearch').json()['sessions']
        assert len(sessions) == 1
        assert sessions[0]['id'] == result['session_id']
        assert sessions[0]['origin'] == 'autoresearch'
        assert sessions[0]['autoresearch']['what'] == result['autoresearch_summary']['what']
        status = client.get('/api/quota-center/harvester/status').json()
        assert status['runs'][0]['session_id'] == result['session_id']
        assert status['pacing_preview']['dual_research']['safe_from_5h_trip'] is True


def test_http_pipeline_carries_prior_stage_outputs_and_cross_window_resume(tmp_path, monkeypatch):
    import io
    import sqlite3
    from core import harvester_planner as hp

    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('RA_DISABLE_USAGE_ANALYTICS', '1')
    monkeypatch.setattr(h, '_ACTIVITY', float('-inf'))
    monkeypatch.setattr(hp.token_efficiency, 'query_adoption_stats', lambda **kw: {})

    with sqlite3.connect(tmp_path / 'papers.db') as db:
        db.executescript('''
        CREATE TABLE papers(id TEXT, title TEXT, abstract TEXT, year INT, venue TEXT, citation_count INT);
        CREATE TABLE chunks(id TEXT, paper_id TEXT, seq INT, text TEXT);
        CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED);
        ''')
        db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)',
                   ('p0', 'Reasoning Compression', 'Abstract', 2026, 'ICLR', 40))

    h.upsert_profile('http_plan', dict(
        name='HTTP 多阶段方案',
        transport='http_anthropic',
        base_url='https://example.test/v1',
        api_key_source='env',
        api_key_env='TEST_HTTP_KEY',
        model='claude-test',
        pacing_mode='rolling_harvest',
        work_mode='new_problem_first',
        allow_web_paper_search=False,
        session_mode='new_thread',
    ), tmp_path)
    monkeypatch.setenv('TEST_HTTP_KEY', 'dummy-key')

    seen = []

    def fake_urlopen(req, timeout=120):
        body = json.loads(req.data.decode('utf-8'))
        sys_prefix = body['system'][0]['text']
        ctx_prefix = body['messages'][0]['content'][0]['text']
        prompt = body['messages'][0]['content'][1]['text']
        seen.append((sys_prefix, ctx_prefix, prompt))
        idx = len(seen)
        payload = {
            'content': [{'text': f'STAGE_{idx}_UNIQUE_ANCHOR_TOKEN'}],
            'usage': {'input_tokens': 100, 'output_tokens': 80, 'cache_read_input_tokens': 500},
        }
        return io.BytesIO(json.dumps(payload).encode('utf-8'))

    runner = h.HttpWarmupBurstRunner(h.load_profiles(tmp_path)['http_plan'], data_dir=tmp_path, urlopen_fn=fake_urlopen)
    # 第一轮跑前 2 个阶段，验证阶段 2 能看到阶段 1 的产出，且缓存前缀完全一致。
    first = h.run_harvest_once('http_plan', data_dir=tmp_path, max_units=2, runner=runner, respect_pacing=False)
    assert len(first['deliverables']) == 2
    assert 'STAGE_1_UNIQUE_ANCHOR_TOKEN' not in seen[0][2]
    assert 'STAGE_1_UNIQUE_ANCHOR_TOKEN' in seen[1][2]
    assert seen[0][0] == seen[1][0] and seen[0][1] == seen[1][1]

    # 第二轮模拟跨 5h 窗口续跑阶段 3 与阶段 4，验证能从落盘文件恢复阶段 1 与阶段 2 的产出。
    second = h.run_harvest_once('http_plan', data_dir=tmp_path, max_units=2, runner=runner, respect_pacing=False)
    assert len(second['deliverables']) == 2
    assert 'STAGE_1_UNIQUE_ANCHOR_TOKEN' in seen[2][2]
    assert 'STAGE_2_UNIQUE_ANCHOR_TOKEN' in seen[2][2]
    assert 'STAGE_3_UNIQUE_ANCHOR_TOKEN' in seen[3][2]
    assert seen[0][1] == seen[2][1] == seen[3][1]


