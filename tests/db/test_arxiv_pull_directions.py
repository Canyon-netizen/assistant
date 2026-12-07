"""方向检索式独立下发，共享旧轮转次序。"""
import json
import sys
from unittest.mock import Mock

import pytest

from db.arxiv_pull import queries_from_directions


def profiles():
    return [dict(tag=tag, categories=['cs.AI'], lanes=[dict(query_en=tag+' one'), dict(query_en=tag+' two')])
            for tag in ('A','B','C','D')]


def test_structure_lane_queries_and_categories(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    result = queries_from_directions(profiles(), max_subs=2)
    assert set(result) == {'subscription','derived','skipped','missing','rotation','total_papers'}
    assert result['subscription'] == dict(name='from-directions', keywords=['A one','A two','B one','B two'],
                                          categories=[], max_results=20)
    assert result['derived'][0] == dict(label='A', axis='direction', count=0,
                                        query='A one OR A two', categories=['cs.AI'])
    assert [d['label'] for d in result['skipped']] == ['C','D']
    assert result['missing'] == [] and result['total_papers'] == 0


def test_oldest_first_repeated_labels_and_rotation_progress(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    result = queries_from_directions(profiles(), max_subs=2, recently_served=['A','B','C','A','D'])
    assert [d['label'] for d in result['derived']] == ['D','C']
    assert result['rotation'] == dict(history=['A','B','C','A','D'], prev_served=['A','B'],
                                       displaced_by_rotation=['B','A'], promoted_by_rotation=['D','C'])
    history, served = [], set()
    for _ in range(4):
        result = queries_from_directions(profiles(), max_subs=1, recently_served=history)
        labels = [d['label'] for d in result['derived']]
        history = labels+history
        served.update(labels)
    assert served == {'A','B','C','D'}
    assert queries_from_directions(profiles(), max_subs=0)['derived'] == []
    assert queries_from_directions([])['subscription']['keywords'] == []


@pytest.mark.parametrize('mode', ['directions','legacy','manual'])
def test_nightly_dispatch_history_and_version_state(tmp_path, monkeypatch, mode):
    from core import directions
    from scripts.papers import arxiv_pull
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    db_path = tmp_path/'papers.db'
    db_path.touch()
    state_path = tmp_path/'pull.json'
    state_path.write_text(json.dumps({'served_labels':['A','D','C']}), encoding='utf-8')
    supplied = [dict(p, project_id='a'*32, version=3) for p in profiles()]
    read = Mock(return_value=supplied if mode == 'directions' else [])
    if mode == 'manual':
        read.side_effect = AssertionError('手工查询不应读取课题方向')
    monkeypatch.setattr(directions, 'active_profiles', read)
    legacy = Mock(return_value=dict(subscription=dict(name='legacy', keywords=['old'], categories=[]),
                                  derived=[], skipped=[], missing=[], rotation={}))
    monkeypatch.setattr(arxiv_pull, 'queries_from_library', legacy)
    monkeypatch.setattr(arxiv_pull, 'connect', Mock())
    monkeypatch.setattr(arxiv_pull, '_propagate_embed_url', Mock())
    pull = Mock(return_value=dict(ok=True, fetched=0, ingest={}, errors=[]))
    monkeypatch.setattr(arxiv_pull, 'run_pull', pull)
    args = ['arxiv_pull', '--db',str(db_path), '--state',str(state_path), '--max-subs','1', '--no-embed']
    if mode == 'manual':
        args += ['--queries','manual query']
    monkeypatch.setattr(sys, 'argv', args)
    assert arxiv_pull.main() == 0
    state = json.loads(state_path.read_text(encoding='utf-8'))
    if mode == 'directions':
        assert pull.call_args.args[1]['keywords'] == ['B one','B two']
        assert state['direction_versions'] == {'a'*32:3}
        assert state['served_labels'][0] == 'B'
        legacy.assert_not_called()
    else:
        assert 'direction_versions' not in state
        assert pull.call_args.args[1]['keywords'] == (['old'] if mode == 'legacy' else ['manual query'])
        if mode == 'legacy':
            assert legacy.call_args.kwargs['recently_served'] == ['A','D','C']
        else:
            legacy.assert_not_called()
            read.assert_not_called()
