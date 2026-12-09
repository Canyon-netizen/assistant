"""推进引擎的离线契约测试；规划器可尚未合并。"""
import io
import json
import sys
import threading
from types import SimpleNamespace as NS

import pytest

from core import quota_harvester as h


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(h, '_ACTIVITY', float('-inf'))
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('RA_DISABLE_USAGE_ANALYTICS', '1')


def pack():
    return NS(pack_id='p', cache_group='g', system_prefix='SYSTEM', context_prefix='CONTEXT'*100,
              char_count=706)


def unit(n=0, **kw):
    return NS(**(dict(unit_id=str(n), pack_id='p', cache_group='g', prompt='answer '+str(n),
                      max_output_tokens=50, is_warmup=n == 0, task_id='', project_id='',
                      operator_id='main', deliverable_rel_path=f'{n}.md') | kw))


def planner(monkeypatch, units):
    grave = []
    fake = NS(build_harvest_plan=lambda *a, **kw: NS(packs=[pack()], units=units,
                                                   to_summary_dict=lambda: dict(effective_tier='Tier-1')),
              extract_proposal_cards=lambda *a, **kw: [dict(title='提案', summary='摘要')],
              record_graveyard_entry=lambda *a, **kw: grave.append(kw), load_graveyard=lambda *a: grave)
    monkeypatch.setitem(sys.modules, 'core.harvester_planner', fake)
    import core
    monkeypatch.setattr(core, 'harvester_planner', fake, raising=False)
    return grave


def test_profiles(tmp_path):
    assert 'minimax_code' in h.load_profiles(tmp_path)
    for transport in ('http_anthropic', 'http_openai'):
        h.upsert_profile(transport, dict(transport=transport, base_url='https://example.test',
                                        api_key_source='env', api_key_env='TEST_KEY'), tmp_path)
        assert h.delete_profile(transport, tmp_path)
    for fields in (dict(base_url='file:///etc/passwd', transport='http_openai'),
                   dict(api_key_source='env', api_key_env='bad-key'), dict(api_key='secret'),
                   dict(workers=True), dict(window_seconds=299), dict(enabled=1)):
        with pytest.raises(ValueError):
            h.upsert_profile('bad', fields, tmp_path)
    with pytest.raises(ValueError):
        h.delete_profile('minimax_code', tmp_path)
    assert 'secret' not in (tmp_path / 'harvester/profiles.json').read_text()


@pytest.mark.parametrize('transport', ['http_anthropic', 'http_openai'])
def test_http_burst(transport):
    p = h.default_profiles()['minimax_code'] | dict(transport=transport, base_url='https://example.test')
    calls = []
    lock = threading.Lock()
    warm_done = threading.Event()
    barrier = threading.Barrier(2)
    def urlopen(req, **kw):
        body = json.loads(req.data)
        with lock:
            calls.append((req.full_url, body))
            first = len(calls) == 1
        if first:
            warm_done.set()
        else:
            assert warm_done.is_set()
            barrier.wait(timeout=2)
        if transport == 'http_anthropic':
            payload = dict(content=[dict(text='ok')], usage=dict(input_tokens=6, output_tokens=2,
                           cache_read_input_tokens=94, cache_creation_input_tokens=3))
        else:
            payload = dict(choices=[dict(message=dict(content='ok'))], usage=dict(prompt_tokens=100,
                           completion_tokens=2, prompt_tokens_details=dict(cached_tokens=94)))
        return io.BytesIO(json.dumps(payload).encode())
    runner = h.HttpWarmupBurstRunner(p, urlopen_fn=urlopen)
    results = list(runner.execute_pack(pack(), [unit(i) for i in range(3)]))
    assert results[0][0].is_warmup
    assert all(r.cache_hit_rate_pct == 94 for _, r in results)
    bodies = [b for _, b in calls]
    if transport == 'http_anthropic':
        assert calls[0][0].endswith('/v1/messages')
        assert bodies[0]['system'][0]['cache_control'] == {'type': 'ephemeral'}
        assert bodies[0]['messages'][0]['content'][0]['cache_control'] == {'type': 'ephemeral'}
    else:
        assert calls[0][0].endswith('/v1/chat/completions')
        assert all(b['messages'][:2] == bodies[0]['messages'][:2] for b in bodies)


def test_cli_affinity_and_exhaustion(tmp_path, monkeypatch):
    planner(monkeypatch, [unit(i) for i in range(3)])
    monkeypatch.setattr(h.cli_agents, 'find_agent_binary', lambda p: '/fake/mcode')
    inputs, commands = [], []
    class Proc:
        def __init__(self, args, **kw):
            commands.append(args)
            self.returncode = 4 if len(commands) == 3 else 0
        def communicate(self, input=None, timeout=None):
            inputs.append(input)
            if self.returncode:
                return '', '(2056) Token Plan 用量上限'
            return json.dumps(dict(output='结果', sessionId='session', usage=dict(
                inputTokens=6, outputTokens=2, cacheReadTokens=94))), ''
    runner = h.CliSessionAffinityRunner(h.default_profiles()['minimax_code'], popen_fn=Proc)
    result = h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=runner)
    assert pack().context_prefix in inputs[0]
    assert pack().context_prefix not in inputs[1]
    assert '--session' in commands[1]
    assert result['phase'] == 'WAITING_FOR_RESET'
    assert result['cache_hit_rate_pct'] == 94
    state = json.loads((tmp_path / 'harvester/state.json').read_text())['minimax_code']
    assert state['next_reset_at'] > state['window_started_at']
    assert state['completed_units'] == ['0', '1']


def test_pacing_and_activity():
    p = h.default_profiles()['minimax_code']
    now = 100000
    assert h.evaluate_pacing(p, {}, now=now)['should_run']
    s = dict(exhausted=True, next_reset_at=now+1000)
    assert not h.evaluate_pacing(p, s, now=now)['should_run']
    assert h.evaluate_pacing(p, s, now=now+900)['should_run']
    p['pacing_mode'] = 'pre_reset_flush'
    assert h.evaluate_pacing(p, dict(next_reset_at=now+60), now=now, pool_state=dict(remaining_pct=5))['should_run']
    assert not h.evaluate_pacing(p, dict(next_reset_at=now+10000), now=now, pool_state=dict(remaining_pct=5))['should_run']
    p.update(pacing_mode='budget_capped_idle', max_tokens_per_window=100)
    assert not h.evaluate_pacing(p, dict(next_reset_at=now+1000, stats=dict(total_tokens=100)), now=now)['should_run']
    h.mark_user_activity(now)
    assert h.is_user_active(now=now+10)
    assert not h.is_user_active(now=now+200)
    assert h.evaluate_pacing(p, {}, now=now, user_active=True)['reason'] == 'user_active_yield'


def test_end_to_end_frozen(tmp_path, monkeypatch):
    grave = planner(monkeypatch, [unit(task_id='task', operator_id='divergent_ideation'), unit(1)])
    monkeypatch.setattr(h.paths, 'is_frozen', lambda: True)
    with h.center.edit_state(tmp_path) as state:
        state['tasks'].append(dict(id='task', status='queued'))
    class Runner:
        def execute_pack(self, pack, units, event):
            for u in units:
                yield u, h.UnitCallResult(True, 'ok', '# 产物', input_tokens=6, cache_read_tokens=94)
    result = h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=Runner())
    assert len(result['deliverables']) == 2
    assert result['proposals_created'] == len(grave) == 1
    state = h.center.load_state(tmp_path)
    assert state['tasks'][0]['status'] == 'review'
    assert len(state['proposals']) == 1
    assert h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=Runner())['deliverables'] == []
    manager = h.HarvesterManager()
    assert manager.start_once_async('minimax_code', data_dir=tmp_path)['started']
    for thread, _ in manager.jobs.values():
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert manager.status(tmp_path)['graveyard_count'] == 1


def test_yield_stops_dispatch(monkeypatch, tmp_path):
    planner(monkeypatch, [unit(), unit(1)])
    class Runner:
        def execute_pack(self, pack, units, event):
            yield units[0], h.UnitCallResult(True, 'ok', '完成')
            raise AssertionError('不应继续派发')
    h.mark_user_activity()
    assert h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=Runner())['stopped_reason'] == 'user_active_yield'
    monkeypatch.setattr(h, '_ACTIVITY', float('-inf'))
    class YieldRunner:
        def execute_pack(self, pack, units, event):
            h.mark_user_activity()
            yield units[0], h.UnitCallResult(True, 'ok', '完成')
            raise AssertionError('不应继续派发')
    result = h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=YieldRunner())
    assert result['phase'] == 'PAUSED_USER_ACTIVE'
    assert len(result['deliverables']) == 1


def test_http_error_redacts_and_reset(monkeypatch):
    from urllib.error import HTTPError
    p = h.default_profiles()['minimax_code'] | dict(transport='http_openai', base_url='https://example.test',
                                                   api_key_source='env', api_key_env='TEST_KEY')
    monkeypatch.setenv('TEST_KEY', 'very-private-key')
    def fail(*a, **kw):
        raise HTTPError('https://example.test', 429, 'limit', {'Retry-After': '90'}, io.BytesIO(b'very-private-key'))
    result = h.HttpWarmupBurstRunner(p, urlopen_fn=fail).call_unit(pack(), unit())
    assert result.kind == 'rate_limited'
    assert result.reset_at is not None
    assert 'very-private-key' not in result.evidence


def test_dry_run_and_path_guard(tmp_path, monkeypatch):
    planner(monkeypatch, [unit(deliverable_rel_path='../../escape.md')])
    assert h.run_harvest_once('minimax_code', data_dir=tmp_path, dry_run=True)['dry_run']
    class Runner:
        def execute_pack(self, pack, units, event):
            yield units[0], h.UnitCallResult(True, 'ok', 'escape')
    result = h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=Runner())
    assert result['stopped_reason'] == 'error'
    assert result['deliverables'] == []


def test_ttl_rewarm(monkeypatch):
    p = h.default_profiles()['minimax_code'] | dict(workers=1, cache_ttl_seconds=30)
    runner = h.HttpWarmupBurstRunner(p)
    clock = [0]
    calls = []
    monkeypatch.setattr(h.time, 'monotonic', lambda: clock[0])
    def call(pack, u, event):
        calls.append(u.unit_id)
        if not u.is_warmup:
            clock[0] += 31
        return h.UnitCallResult(True, 'ok')
    monkeypatch.setattr(runner, 'call_unit', call)
    list(runner.execute_pack(pack(), [unit(i) for i in range(3)]))
    assert calls == ['0', '1', '0', '2']


def test_cli_pack_slots_parallel(monkeypatch):
    p = h.default_profiles()['minimax_code']
    runner = h.CliSessionAffinityRunner(p)
    barrier = threading.Barrier(2)
    def call(pack, u, event):
        barrier.wait(timeout=2)
        return h.UnitCallResult(True, 'ok')
    monkeypatch.setattr(runner, '_call', call)
    other_pack = NS(**(vars(pack()) | dict(pack_id='q', cache_group='other')))
    units = [unit(), unit(1, pack_id='q', cache_group='other')]
    results = list(h._cli_parallel_results(runner, [pack(), other_pack], units, threading.Event(), 2))
    assert len(results) == 2


def test_rate_limit_backoff_and_scheduler(tmp_path, monkeypatch):
    planner(monkeypatch, [unit()])
    class Event:
        def __init__(self):
            self.waits = []
        def is_set(self):
            return False
        def wait(self, seconds):
            self.waits.append(seconds)
            return False
    class Runner:
        def execute_pack(self, *args):
            yield unit(), h.UnitCallResult(False, 'rate_limited')
        def call_unit(self, *args):
            return h.UnitCallResult(False, 'rate_limited')
    event = Event()
    result = h.run_harvest_once('minimax_code', data_dir=tmp_path, runner=Runner(), stop_event=event)
    assert event.waits == [1, 2, 4, 8]
    assert result['exhausted']
    manager = h.HarvesterManager()
    h.upsert_profile('minimax_code', dict(enabled=True), tmp_path)
    assert manager.tick_scheduled(tmp_path) == []


def test_real_planner_integration_cli_flags_context_and_manual_run(tmp_path, monkeypatch):
    import sqlite3
    with sqlite3.connect(tmp_path / 'papers.db') as db:
        db.executescript('''
        CREATE TABLE papers(id TEXT, title TEXT, abstract TEXT, year INT, venue TEXT, citation_count INT);
        CREATE TABLE chunks(id TEXT, paper_id TEXT, seq INT, text TEXT);
        CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED);
        ''')
        for i in range(6):
            title = f'Neural world model {i}' if i < 4 else f'Compiler verification {i}'
            db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)', (f'p{i}', title, 'abstract text', 2026, 'ICML', 10))
            db.execute('INSERT INTO chunks VALUES (?,?,?,?)', (f'c{i}', f'p{i}', 0, 'paper full body ' * 20))
            db.execute('INSERT INTO papers_fts VALUES (?,?,?)', (title, 'abstract text', f'p{i}'))

    monkeypatch.setattr(h.cli_agents, 'find_agent_binary', lambda p: '/fake/mcode')
    commands = []

    class MultiTurnProc:
        def __init__(self, args, **kw):
            commands.append(args)
            self.returncode = 0

        def communicate(self, input=None, timeout=None):
            turn = len(commands)
            out = '```json\n[{"title": "跨领域验证世界模型新范式", "core_insight": "把编译器不变式引入世界模型", "why_unsolved": "缺乏统一验证器", "kill_test": "1天构造反例基准", "min_verification_cost": "1天", "expected_gain": "降低幻觉率", "novelty_score": 0.9, "impact_score": 0.85, "feasibility_score": 0.8}]\n```'
            # 模拟 150k cacheReadTokens，若错误累加会在第 3 轮就超 320k 破坏会话复用
            usage = dict(inputTokens=150000 if turn == 1 else 2000, outputTokens=500,
                         cacheReadTokens=0 if turn == 1 else 150000)
            return json.dumps(dict(output=out, sessionId='sess_real', usage=usage)), ''

    h.mark_user_activity()
    runner = h.CliSessionAffinityRunner(h.default_profiles()['minimax_code'], popen_fn=MultiTurnProc)
    try:
        # 手动试跑（respect_pacing=False）即使刚点击过界面也不会被 user_active_yield 拦截
        res = h.run_harvest_once('minimax_code', data_dir=tmp_path, work_mode='explore_only',
                                 max_units=4, runner=runner, respect_pacing=False)
    finally:
        runner.close()
    assert res['proposals_created'] == 1
    assert len(commands) == 4
    # 首轮用 --mode lightweight，后续全部复用同一个 --session 且不混传 --mode lightweight
    assert '--mode' in commands[0] and '--session' not in commands[0]
    for cmd in commands[1:]:
        assert '--session' in cmd and 'sess_real' in cmd and '--mode' not in cmd
    assert res['cache_hit_rate_pct'] > 70
    assert len(h.center.load_state(tmp_path)['proposals']) == 1


def test_runtime_app_key_and_stop(tmp_path, monkeypatch):
    (tmp_path / 'config.json').write_text(json.dumps(dict(llm=dict(llm_api_key='runtime-secret'))))
    p = h.upsert_profile('http', dict(transport='http_openai', base_url='http://localhost:1234',
                                     api_key_source='app_config'), tmp_path)
    runner = h.HttpWarmupBurstRunner(p, data_dir=tmp_path)
    assert runner._key() == 'runtime-secret'
    assert 'runtime-secret' not in (tmp_path / 'harvester/profiles.json').read_text()
    manager = h.HarvesterManager()
    entered = threading.Event()
    def run(*args, stop_event, **kw):
        entered.set()
        stop_event.wait(2)
    monkeypatch.setattr(h, 'run_harvest_once', run)
    assert manager.start_continuous('minimax_code', data_dir=tmp_path)['started']
    assert entered.wait(1)
    assert not manager.start_once_async('minimax_code', data_dir=tmp_path)['started']
    assert manager.stop('minimax_code', data_dir=tmp_path)
    for thread, _ in manager.jobs.values():
        thread.join(1)
        assert not thread.is_alive()


def test_cli_runner_large_stdin_real_pipe_no_deadlock(monkeypatch):
    # 超过 OS 64KB 管道缓冲区的大上下文必须完整写入并收到 EOF，绝不能在 communicate(timeout=0.25) 上死锁。
    import subprocess
    script = (
        "import json, sys; data = sys.stdin.read(); "
        "print(json.dumps({'output': f'len={len(data)}', 'sessionId': 's_pipe', "
        "'usage': {'inputTokens': 100, 'outputTokens': 10, 'cacheReadTokens': 900}}))"
    )
    real_popen = subprocess.Popen
    monkeypatch.setattr(h.cli_agents, 'find_agent_binary', lambda p: sys.executable)

    def redirect_popen(args, **kw):
        return real_popen([sys.executable, '-c', script], **kw)

    big_pack = NS(pack_id='big', cache_group='big_g', system_prefix='SYS',
                  context_prefix='X' * 300_000, char_count=300_003)
    runner = h.CliSessionAffinityRunner(h.default_profiles()['minimax_code'], popen_fn=redirect_popen)
    try:
        res = runner.call_unit(big_pack, unit(0))
    finally:
        runner.close()
    assert res.ok and res.output.startswith('len=300')
    assert res.session_id == 's_pipe'
    assert res.cache_hit_rate_pct == 90.0


def test_probe_pool_telemetry_and_stagger_lock(tmp_path, monkeypatch):
    # 空目录纯只读返回 None 且不建目录
    absent = tmp_path / 'absent_dir'
    assert h.probe_pool_telemetry('minimax_5h', data_dir=absent) is None
    assert not absent.exists()

    # 写入 harvester/state.json 后 probe_minimax_live 能直接读出真实 Token 与缓存命中率
    h_dir = tmp_path / 'harvester'
    h_dir.mkdir()
    now = 1800000000.0
    (h_dir / 'state.json').write_text(json.dumps({
        'minimax_code': {
            'window_id': 7, 'phase': 'IDLE', 'exhausted': False,
            'window_started_at': now, 'next_reset_at': now + 18000,
            'stats': {'input_tokens': 10000, 'cache_read_tokens': 90000, 'total_tokens': 102000, 'deliverables_written': 5},
            'lifetime': {'total_tokens': 500000},
        }
    }), encoding='utf-8')
    monkeypatch.setenv('RA_QUOTA_WORK_DIR', str(tmp_path / 'empty_legacy'))
    live = h.center.probe_minimax_live(data_dir=tmp_path)
    assert live['available'] is True and live['source'] == 'quota_harvester'
    assert live['cache_hit_rate_pct'] == 90.0
    assert live['window_total_tokens'] == 102000
    assert live['lifetime_total_tokens'] == 500000

    # 验证 minimax_code 使用真实 subprocess.Popen 时启用错峰启动锁
    import subprocess
    stamps = []
    monkeypatch.setattr(h, '_MINIMAX_LAUNCH_STAGGER_S', 0.08)
    monkeypatch.setattr(h, '_LAST_LAUNCH', float('-inf'))
    monkeypatch.setattr(h.cli_agents, 'find_agent_binary', lambda p: '/fake/mcode')

    class FakePopen:
        def __init__(self, args, **kw):
            stamps.append(h.time.monotonic())
            self.returncode = 0

        def communicate(self, input=None, timeout=None):
            return json.dumps(dict(output='ok', sessionId='s1', usage=dict(inputTokens=10, outputTokens=2, cacheReadTokens=90))), ''

    monkeypatch.setattr(subprocess, 'Popen', FakePopen)
    runner = h.CliSessionAffinityRunner(h.default_profiles()['minimax_code'])
    try:
        r1 = runner.call_unit(pack(), unit(0))
        r2 = runner.call_unit(pack(), unit(1))
    finally:
        runner.close()
    assert r1.ok and r2.ok and len(stamps) == 2
    assert stamps[1] - stamps[0] >= 0.07


def test_codex_cli_runner_flags_and_live_weekly_pacing(tmp_path, monkeypatch):
    monkeypatch.setattr(h.cli_agents, 'find_agent_binary', lambda p: '/fake/codex')
    commands = []

    class FakeCodexProc:
        def __init__(self, args, **kw):
            commands.append(args)
            self.returncode = 0

        def communicate(self, input=None, timeout=None):
            lines = [
                json.dumps({'type': 'thread.started', 'thread_id': 'th_1'}),
                json.dumps({'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'internal'}}),
                json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'ls'}}),
                json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '最终结论'}}),
                json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 120, 'cached_input_tokens': 100, 'output_tokens': 10}}),
            ]
            return '\n'.join(lines), ''

    profile = h.upsert_profile(
        'codex_cli',
        dict(
            name='Codex CLI',
            pool_id='codex_weekly',
            transport='cli_session',
            cli_provider='codex_cli',
            model='gpt-6.2-sol',
            effort='high',
            pacing_mode='pre_reset_flush',
            user_reserve_pct=40,
            pre_reset_flush_minutes=720,
        ),
        tmp_path,
    )
    runner = h.CliSessionAffinityRunner(profile, popen_fn=FakeCodexProc)
    try:
        r1 = runner.call_unit(pack(), unit(0))
        r2 = runner.call_unit(pack(), unit(1))
    finally:
        runner.close()

    assert r1.ok and r1.output == '最终结论'
    assert r2.ok and r2.output == '最终结论'
    assert 'internal' not in r1.output
    assert commands[0][:2] == ['/fake/codex', 'exec']
    assert 'resume' not in commands[0]
    assert 'approval_policy="never"' in commands[0]
    assert 'model_reasoning_effort="high"' in commands[0]
    assert '--skip-git-repo-check' in commands[0]
    assert '-s' in commands[0] and 'read-only' in commands[0]
    assert '--model' in commands[0] and 'gpt-6.2-sol' in commands[0]
    assert commands[0][-1] == '-'

    assert commands[1][:3] == ['/fake/codex', 'exec', 'resume']
    assert 'model_reasoning_effort="high"' in commands[1]
    assert '--skip-git-repo-check' in commands[1]
    assert '-s' not in commands[1]
    assert commands[1][-2:] == ['th_1', '-']

    now = 1800000000
    monkeypatch.setattr(
        h.center,
        'probe_codex_live',
        lambda: {'available': True, 'remaining_pct': 95.0, 'reached': False,
                 'next_reset_at': h.datetime.fromtimestamp(now + 3600 * 96).astimezone().isoformat()},
    )
    enriched = h._enriched_pool_state('codex_weekly', {})
    assert h.evaluate_pacing(profile, {}, now=now, pool_state=enriched)['should_run'] is True

    monkeypatch.setattr(
        h.center,
        'probe_codex_live',
        lambda: {'available': True, 'remaining_pct': 40.0, 'reached': False,
                 'next_reset_at': h.datetime.fromtimestamp(now + 3600 * 96).astimezone().isoformat()},
    )
    assert h.evaluate_pacing(profile, {}, now=now, pool_state=h._enriched_pool_state('codex_weekly', {}))['should_run'] is False

    monkeypatch.setattr(
        h.center,
        'probe_codex_live',
        lambda: {'available': True, 'remaining_pct': 20.0, 'reached': False,
                 'next_reset_at': h.datetime.fromtimestamp(now + 1800).astimezone().isoformat()},
    )
    res_flush = h.evaluate_pacing(profile, {}, now=now, pool_state=h._enriched_pool_state('codex_weekly', {}))
    assert res_flush['should_run'] is True and res_flush['reason'] == 'flush'


def test_codex_zero_reserve_rolling_and_transient_429_backoff(tmp_path, monkeypatch):
    now = 1800000000
    reset_iso = h.datetime.fromtimestamp(now + 86400 * 3).astimezone().isoformat()
    profile = h.upsert_profile(
        'codex_cli',
        dict(
            name='Codex CLI',
            pool_id='codex_weekly',
            transport='cli_session',
            cli_provider='codex_cli',
            model='gpt-6.2-sol',
            effort='high',
            pacing_mode='rolling_harvest',
            user_reserve_pct=0,
            yield_on_user_activity=False,
            workers=4,
            max_units_per_run=16,
        ),
        tmp_path,
    )
    # 1. user_reserve_pct=0 + rolling_harvest 在仅剩 5% 时仍应放行
    monkeypatch.setattr(
        h.center,
        'probe_codex_live',
        lambda: {'available': True, 'remaining_pct': 5.0, 'reached': False, 'next_reset_at': reset_iso},
    )
    gate = h.evaluate_pacing(profile, {}, now=now, pool_state=h._enriched_pool_state('codex_weekly', {}))
    assert gate['should_run'] is True and gate['reason'] == 'rolling_harvest'

    # 2. 捕获传入 build_harvest_plan 的 max_packs == max(3, workers) 并测试瞬时 429 不误置 7 天 exhausted
    seen_kwargs = {}

    def fake_build(root, **kw):
        seen_kwargs.update(kw)
        return NS(packs=[pack()], units=[unit(0)], to_summary_dict=lambda: dict(effective_tier='main'))

    fake = NS(
        build_harvest_plan=fake_build,
        extract_proposal_cards=lambda *a, **kw: [],
        record_graveyard_entry=lambda *a, **kw: None,
        load_graveyard=lambda *a: [],
    )
    monkeypatch.setitem(sys.modules, 'core.harvester_planner', fake)
    import core
    monkeypatch.setattr(core, 'harvester_planner', fake, raising=False)
    monkeypatch.setattr(
        h.center,
        'probe_codex_live',
        lambda: {'available': True, 'remaining_pct': 80.0, 'reached': False, 'next_reset_at': reset_iso},
    )

    class InstantEvent:
        def is_set(self):
            return False
        def wait(self, seconds):
            return False

    class RateLimitRunner:
        def execute_pack(self, *args):
            yield unit(0), h.UnitCallResult(False, 'rate_limited', evidence='429 too many requests')
        def call_unit(self, *args):
            return h.UnitCallResult(False, 'rate_limited', evidence='429 too many requests')

    res_rl = h.run_harvest_once('codex_cli', data_dir=tmp_path, runner=RateLimitRunner(), stop_event=InstantEvent())
    assert seen_kwargs['max_packs'] == 4
    assert res_rl['exhausted'] is False
    assert res_rl['stopped_reason'] == 'rate_limited'
    st = json.loads((tmp_path / 'harvester/state.json').read_text(encoding='utf-8'))['codex_cli']
    assert st['exhausted'] is False
    assert st['backoff_until'] > h.time.time()

    # 3. 明确 quota_exhausted 时应置 exhausted=True 并写入 live_next_reset_at
    st.pop('backoff_until', None)
    (tmp_path / 'harvester/state.json').write_text(json.dumps({'codex_cli': st}), encoding='utf-8')

    class ExhaustedRunner:
        def execute_pack(self, *args):
            yield unit(0), h.UnitCallResult(False, 'quota_exhausted', evidence='hit your usage limit')

    res_ex = h.run_harvest_once('codex_cli', data_dir=tmp_path, runner=ExhaustedRunner(), stop_event=InstantEvent())
    assert res_ex['exhausted'] is True
    assert res_ex['phase'] == 'WAITING_FOR_RESET'
    st_after = json.loads((tmp_path / 'harvester/state.json').read_text(encoding='utf-8'))['codex_cli']
    assert abs(st_after['next_reset_at'] - h._timestamp(reset_iso)) < 2.0


def test_off_peak_active_hours_sets_waiting_off_peak_phase(tmp_path, monkeypatch):
    from datetime import datetime

    planner(monkeypatch, [unit(0)])
    h.upsert_profile('minimax_code', {'active_hours': '23-8'}, tmp_path)
    peak_ts = datetime(2026, 12, 7, 14, 0, 0).timestamp()
    monkeypatch.setattr(h.time, 'time', lambda: peak_ts)

    res = h.run_harvest_once('minimax_code', data_dir=tmp_path, respect_pacing=True)
    assert res['stopped_reason'] == 'outside_active_hours'
    st = json.loads((tmp_path / 'harvester/state.json').read_text(encoding='utf-8'))['minimax_code']
    assert st['phase'] == 'WAITING_OFF_PEAK'

    telem = h.probe_pool_telemetry('minimax_5h', data_dir=tmp_path)
    assert telem is not None
    assert telem['phase'] == 'WAITING_OFF_PEAK'
