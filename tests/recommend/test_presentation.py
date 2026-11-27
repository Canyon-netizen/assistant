"""推荐卡片元数据和笔记输入说明沿真实的读取、写入链路传递。"""
import json
import sqlite3
from contextlib import closing
from datetime import date
from unittest.mock import Mock

import pytest

from recommend import pipeline
from recommend.state import open_state, start_run
from reading.llm import Caller
from tests.recommend.fakes import StreamClient


@pytest.mark.parametrize('paper_id,version', [('2611.00001v2', 2), ('arxiv:2611.00001v12', 12),
                                            ('2611.00001', None), ('hep-th/9901001v3', 3)])
@pytest.mark.parametrize('published,day', [('2026-11-27T12:00:00Z', '2026-11-27'), (None, None)])
def test_display_adds_fields_and_preserves_every_existing_key(paper_id, version, published, day):
    paper = {'id': paper_id, 'title': '标题', 'url': 'https://example.org/p', 'authors': ['作者'],
             'categories': ['cs.AI'], 'abstract': '摘要', 'llm_score': 8.5, 'llm_tldr_cn': '速览',
             'llm_evidence_cn': '依据', 'published': published}
    before = dict(paper)
    card = pipeline._display_paper(paper, 'deep', [])
    assert card == {'id': 'arxiv:' + paper_id.removeprefix('arxiv:'), 'title': '标题',
                    'url': 'https://example.org/p', 'authors': ['作者'], 'categories': ['cs.AI'],
                    'summary': '摘要', 'sub': pipeline.rank.direction_of(None, []),
                    'analysis': {'note': '速览', 'relevance': '高度相关', 'why': '依据'},
                    'score': 8.5, 'tier': 'deep', 'published': day, 'version': version,
                    'reading_depth': 'abstract_only'}
    assert paper == before


def test_old_selection_without_published_keeps_defaults():
    card = pipeline._display_paper({'id': '2611.00001', 'title': '标题', 'llm_score': 6}, 'quick', [])
    assert card['published'] is None and card['version'] is None
    assert card['reading_depth'] == 'abstract_only'
    assert card['score'] == 6 and card['tier'] == 'quick'
    assert card['url'] == 'https://arxiv.org/abs/2611.00001'
    assert card['analysis']['relevance'] == '部分相关'


def test_load_papers_reuses_meta_json_for_publication():
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.executescript('CREATE TABLE papers (id TEXT,title TEXT,abstract TEXT,url TEXT,meta_json TEXT);'
                           'CREATE TABLE authors (id INTEGER,name TEXT);'
                           'CREATE TABLE paper_authors (paper_id TEXT,author_id INTEGER,position INTEGER);')
        conn.execute('INSERT INTO papers VALUES (?,?,?,?,?)', ('p', '标题', '摘要', 'url', json.dumps({
            'published': '2026-11-27T12:00:00Z', 'categories': ['cs.AI']})))
        conn.execute('INSERT INTO papers VALUES (?,?,?,?,?)', ('old', '旧论文', None, None, None))
        papers = pipeline._load_papers(conn, ['p', 'old'])
    assert papers[0]['published'] == '2026-11-27T12:00:00Z'
    assert papers[0]['categories'] == ['cs.AI']
    assert pipeline._display_paper({**papers[0], 'llm_score': 8}, 'deep', [])['published'] == '2026-11-27'
    assert papers[1]['published'] is None and papers[1]['abstract'] == ''


@pytest.mark.parametrize('length,chunks,merged', [(100, 1, 0), (200001, 2, 1)])
def test_pipeline_writes_actual_input_details(tmp_path, monkeypatch, length, chunks, merged):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    path = tmp_path / 'assistant_state.db'
    text = '甲' * length
    monkeypatch.setattr(pipeline.fulltext, 'get_text', Mock(return_value=(text, 'fake-fulltext')))
    with closing(sqlite3.connect(':memory:')) as papers, closing(open_state(path)) as state:
        papers.execute('CREATE TABLE papers (id TEXT PRIMARY KEY)')
        papers.execute("INSERT INTO papers VALUES ('p')")
        run_id = start_run(state, date(2026, 11, 27))
        caller = Caller(StreamClient(), path, run_id, budget_tokens=10000)
        report, status = pipeline._write_notes(papers, state, run_id,
            {'deep_dive': [{'id': 'p', 'title': '标题', 'abstract': '摘要'}]}, caller, {},
            data_dir=tmp_path, deep_dive_limit=None)
        assert status == 'ok' and report['papers']['p']['deep-dive']['chunks'] == chunks
        notes = {kind: json.loads(prov) for kind, prov in state.execute(
            'SELECT kind,provenance_json FROM paper_notes')}
    assert notes['four-part']['note'].endswith(
        f'; input_chars={length}; input_used={min(length, 8000)}; chunks=1; merged=0; truncated={int(length > 8000)}')
    assert notes['deep-dive']['note'].endswith(
        f'; input_chars={length}; input_used={length}; chunks={chunks}; merged={merged}; truncated=0')
    assert notes['four-part']['version'] == 'four-part@' + pipeline.PROMPT_VERSIONS['four-part']
    assert notes['deep-dive']['version'] == 'deep-dive@' + pipeline.PROMPT_VERSIONS['deep-dive']
