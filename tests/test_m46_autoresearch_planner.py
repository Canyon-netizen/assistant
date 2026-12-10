"""AutoResearch 四阶段方案与离线检索契约。"""
import json
import sqlite3

import pytest

from core import harvester_planner as hp, quota_command_center as center
from core import quota_knowledge as qk
from tests.test_m42_harvester_planner import assert_grouped, seed, state


@pytest.fixture(autouse=True)
def feedback(monkeypatch):
    monkeypatch.setattr(hp.token_efficiency, 'query_adoption_stats', lambda **kw: {})


def test_priority_completion_and_graveyard(tmp_path):
    seed(tmp_path)
    state(tmp_path, [dict(id='g', title='queued', tier='main', status='queued')])
    args = dict(mode='new_problem_first', max_packs=3,
                charter=dict(allow_explore=False, exploration_ratio_pct=0))
    plan = hp.build_harvest_plan(tmp_path, **args)
    assert [p.kind for p in plan.packs] == ['new_problem_plan', 'project_dossier', 'queued_batch']
    assert [u.operator_id for u in plan.units[:4]] == [p[0] for p in hp.NEW_PROBLEM_EXPERIMENT_PIPELINE]
    assert all(u.track == 'new_problem_plan' and u.deliverable_rel_path.startswith('new_problem_plans/') for u in plan.units[:4])
    assert_grouped(plan)
    hp.record_graveyard_entry(tmp_path, title='Avoid this old question')
    updated = hp.build_harvest_plan(tmp_path, **args)
    assert plan.packs == updated.packs
    assert all('Avoid this old question' in u.prompt for u in updated.units[:4])
    partial = hp.build_harvest_plan(tmp_path, completed_units={plan.units[0].unit_id}, **args)
    assert partial.units[0].operator_id == 'method_hypothesis' and partial.units[0].is_warmup
    done = hp.build_harvest_plan(tmp_path, completed_units={u.unit_id for u in plan.units[:4]}, **args)
    assert done.units[0].track == 'project_advance' and done.skipped_completed == 4
    disabled = hp.build_harvest_plan(tmp_path, mode='new_problem_first', allow_explore=False)
    assert all(p.kind != 'new_problem_plan' for p in disabled.packs)
    without_text = hp.build_harvest_plan(tmp_path, bundle_char_budget=0, **args)
    assert [u.operator_id for u in without_text.units if u.track == 'new_problem_plan'] == ['problem_discovery']
    assert without_text.units[0].metadata['evidence_available'] is False


@pytest.mark.parametrize('mode', ['new_problem_first', 'explore_only'])
def test_web_dedup_privacy_context(tmp_path, mode):
    seed(tmp_path)
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return {'papers': [dict(id='remote', title='Graph learning message passing study 0'),
                           dict(arxiv_id='fresh', title='Novel causal sensor calibration', year=2026,
                                abstract='A' * 400 + ' /Users/person/file secret=hidden',
                                authors=['api_key=hidden']),
                           dict(id='fresh', title='A different duplicate identifier')]}

    plan = hp.build_harvest_plan(tmp_path, mode=mode, allow_web_paper_search=True, paper_search_fn=search)
    assert len(plan.web_papers) == 1 and plan.web_search_meta['added_count'] == 1
    assert 1 <= len(calls) <= 2
    assert 'Novel causal sensor calibration' in plan.packs[0].context_prefix
    assert 'fresh' in plan.packs[0].context_prefix
    assert 'secret=hidden' not in json.dumps(plan.web_papers)
    assert 'api_key=hidden' not in json.dumps(plan.web_papers)
    assert len(plan.to_summary_dict()['web_papers'][0]['abstract']) == 280


@pytest.mark.parametrize('failure', ['exception', 'dict'])
def test_search_failure_local_fallback(tmp_path, failure):
    def search(query, **kwargs):
        if failure == 'exception':
            raise OSError('secret=hidden')
        return {'error': 'unavailable'}

    plan = hp.build_harvest_plan(tmp_path, mode='new_problem_first', allow_web_paper_search=True, paper_search_fn=search)
    assert [unit.operator_id for unit in plan.units] == ['problem_discovery']
    assert not plan.units[0].metadata['evidence_available'] and plan.web_papers == []
    assert plan.web_search_meta['status'] == 'error'
    assert 'secret=hidden' not in plan.web_search_meta['error']


def test_queries_fallback_and_id_normalization():
    seen = []

    def search(query):
        seen.append(query)
        return [dict(id='https://arxiv.org/abs/2612.00001v2', title='Completely different title')]

    fresh, meta = hp.search_fresh_papers([], [dict(id='2612.00001', title='Local')], search_fn=search)
    assert not fresh and meta['status'] == 'empty'
    assert seen == ['LLM research reasoning benchmark']
    hp.search_fresh_papers([dict(title='Other topic')], [], charter={'custom_focus': 'x! ' * 100}, search_fn=search)
    assert all(len(q) <= 120 and '!' not in q for q in seen)


@pytest.mark.parametrize('op', ['problem_discovery', 'plan_redteam_finalize'])
def test_proposal_cards(tmp_path, op):
    text = '```json\n' + json.dumps([dict(title='Causal calibration under distribution shift', core_insight='Mechanism', kill_test='Verify')]) + '\n```'
    cards = hp.extract_proposal_cards([dict(operator_id=op, text=text)], data_dir=tmp_path)
    assert len(cards) == 1 and cards[0]['operator_id'] == op
    quota_state = {'proposals': [], 'tasks': []}
    lead = center.add_proposal(quota_state, **cards[0])
    assert center.decide_proposal(quota_state, lead, status='accepted', promote_to_task=True) is None
    assert lead['status'] == 'accepted' and not quota_state['tasks']


def test_knowledge_track(tmp_path):
    root = tmp_path / 'quota'
    path = root / 'new_problem_plans' / 'hash' / 'experiment.md'
    path.parent.mkdir(parents=True)
    path.write_text('# 完整实验方案\n数据集与消融实验。', encoding='utf-8')
    db = tmp_path / 'index.db'
    result = qk.sync_knowledge_index(root, db)
    assert result['added'] == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT track FROM knowledge_docs').fetchone()[0] == 'new_problem_plan'
    assert qk.TRACK_LABELS['new_problem_plan'] == '新问题探索与实验草案'


def test_legacy_modes_ignore_web(tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail('旧模式不应调用搜索')

    for mode in ('auto', 'project_only'):
        assert hp.build_harvest_plan(tmp_path, mode=mode) == hp.build_harvest_plan(
            tmp_path, mode=mode, allow_web_paper_search=True, paper_search_fn=forbidden)


def test_default_search_adapter_and_recent_queries(monkeypatch):
    import sys
    from types import SimpleNamespace

    calls = []

    def run(query, **kwargs):
        calls.append((query, kwargs))
        return []

    monkeypatch.setitem(sys.modules, 'skills.research.arxiv_search', SimpleNamespace(run=run))
    year = hp.datetime.now(hp.timezone.utc).year
    _, meta = hp.search_fresh_papers([], [
        dict(title='Old highly cited', year=year - 3, citation_count=10000),
        dict(title='Recent important discovery', year=year, citation_count=200),
        dict(title='Recent secondary finding', year=year - 1, citation_count=10),
    ])
    assert meta['queries'] == ['Recent important discovery', 'Recent secondary finding']
    assert meta['status'] == 'empty'
    assert all(kwargs == dict(max_results=6, sort_by='submittedDate', retries=0,
                              timeout=8, auto_zh=True, auto_zh_llm=False) for _, kwargs in calls)


def test_disabled_search_metadata_and_capacity(tmp_path):
    plan = hp.build_harvest_plan(tmp_path, mode='new_problem_first')
    assert plan.web_search_meta == dict(enabled=False, queries=[], status='disabled',
                                       fetched_count=0, added_count=0, error='')
    assert not hp.build_harvest_plan(tmp_path, mode='new_problem_first', max_packs=0).units
    assert not hp.build_harvest_plan(tmp_path, mode='new_problem_first',
                                     charter={'allow_frontier_exploration': False}).units
