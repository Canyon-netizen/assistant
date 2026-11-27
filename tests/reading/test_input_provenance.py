"""阅读输入说明与旧 note 格式兼容；所有笔记只写内存库。"""
import json
import sqlite3
from contextlib import closing

import pytest

from reading.four_part import input_info
from reading.notes import write
from reading.prompts import FOUR_PART_BODY_CHARS, four_part_user


@pytest.fixture
def databases():
    with closing(sqlite3.connect(':memory:')) as state, closing(sqlite3.connect(':memory:')) as papers:
        state.execute('CREATE TABLE paper_notes (id INTEGER PRIMARY KEY, paper_id TEXT, kind TEXT, '
                      'content TEXT, provenance_json TEXT, created_at TEXT)')
        papers.execute('CREATE TABLE papers (id TEXT PRIMARY KEY)')
        papers.execute("INSERT INTO papers VALUES ('p')")
        yield state, papers


@pytest.mark.parametrize('source', [None, '', 'pymupdf'])
@pytest.mark.parametrize('kind', ['four-part', 'deep-dive'])
def test_without_input_note_is_byte_for_byte_unchanged(databases, source, kind):
    state, papers = databases
    write(state, papers, 'p', kind, '正文', model='model', prompt_version='v2', run_id='r', source=source)
    provenance = json.loads(state.execute('SELECT provenance_json FROM paper_notes').fetchone()[0])
    expected = f'prompt={kind}@v2' + (f'; source={source}' if source else '')
    assert provenance == {'author': 'model', 'paper_id': 'p', 'run_id': 'r',
                          'version': f'{kind}@v2', 'note': expected}


@pytest.mark.parametrize('source', [None, 'jina'])
def test_input_appends_fixed_order_and_numeric_flags(databases, source):
    state, papers = databases
    info = {'input_chars': 9000, 'input_used': 8000, 'chunks': 1, 'merged': False, 'truncated': True}
    write(state, papers, 'p', 'four-part', '{}', model='model', prompt_version='v2', run_id='r',
          source=source, input=info)
    provenance = json.loads(state.execute('SELECT provenance_json FROM paper_notes').fetchone()[0])
    prefix = 'prompt=four-part@v2' + (f'; source={source}' if source else '')
    assert provenance['note'] == prefix + '; input_chars=9000; input_used=8000; chunks=1; merged=0; truncated=1'
    assert provenance['version'] == 'four-part@v2'
    assert info['merged'] is False and info['truncated'] is True


@pytest.mark.parametrize('length', [0, 25, 7999, 8000, 8001])
def test_input_info_matches_actual_prompt_excerpt(length):
    text = '甲' * length
    assert FOUR_PART_BODY_CHARS == 8000
    info = input_info(text)
    assert info == {'input_chars': length, 'input_used': min(8000, length),
                    'chunks': 1, 'merged': 0, 'truncated': int(length > 8000)}
    user = four_part_user('标题', '摘要', text)
    payload, _ = json.JSONDecoder().raw_decode(user[user.index('{'):])
    assert len(payload['body_excerpt']) == info['input_used']
