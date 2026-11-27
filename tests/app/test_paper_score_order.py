"""走真实列表/API/SQLite，评分排序不能用文本序或把坏值 CAST 成零。"""
import json
import hashlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.backend import library
from app.backend.server import create_app
from db.indexer.paper_schema import SCHEMA_SQL


@pytest.fixture
def paper_db(tmp_path, monkeypatch):
    path = tmp_path / 'papers.db'
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_SQL)
    def insert(rows):
        for pid, raw, year in rows:
            conn.execute('INSERT INTO papers (id,title,abstract,year,meta_json) VALUES (?,?,?,?,?)',
                         (pid, 'Fixture ' + pid, 'calibration evidence', year, raw))
        conn.commit()
    monkeypatch.setattr(library, 'db_path', lambda: path)
    yield insert, TestClient(create_app()), path
    conn.close()


def meta(value):
    return json.dumps({'score': value})


def listing(client, **query):
    response = client.get('/api/papers', params={'sort': 'score', 'limit': 100, **query})
    assert response.status_code == 200
    data = response.json()
    assert data['status'] == 'ok' and data['degraded'] is False, data
    return data


def test_mixed_numeric_json_strings_groups_and_pagination_before_slice(paper_db):
    insert, client, path = paper_db
    insert([(pid, meta(score), 2026) for pid, score in [('t6', '6.0'), ('t10', '10.0'), ('t9', ' 9e0 '),
                                                     ('r5', 0.5), ('r9', '0.9'), ('r0', 0)]])
    before = hashlib.sha256(path.read_bytes()).digest()
    pages = [listing(client, limit=2, offset=offset) for offset in (0, 2, 4)]
    assert [p['id'] for data in pages for p in data['papers']] == ['r9', 'r5', 'r0', 't10', 't9', 't6']
    assert all(data['score_order'] == 'scale_groups_v1' and data['score_coverage'] == {'total': 6, 'scored': 6} for data in pages)
    assert pages[1]['papers'][0]['score'] == 0
    assert hashlib.sha256(path.read_bytes()).digest() == before


def test_unknown_scale_is_not_ranked_and_unreadable_scores_are_missing(paper_db):
    insert, client, _ = paper_db
    insert([(pid, meta(value), 2026) for pid, value in [('u1', 1), ('u13', 13), ('uNeg', -3),
             ('bool', True), ('array', []), ('object', {}), ('nan', 'NaN'), ('inf', 'Infinity'), ('bad', '9bad')]])
    insert([('broken', '{broken', 2026), ('nonobject', '[9]', 2026),
            ('deep', '{"score":' + '[' * 1200 + '0' + ']' * 1200 + '}', 2026)])
    data = listing(client)
    assert [p['id'] for p in data['papers'][:3]] == ['u1', 'u13', 'uNeg']
    assert all(p['score_scale'] == 'unknown' for p in data['papers'][:3])
    assert all(p['score'] is None for p in data['papers'][3:])
    assert data['score_coverage'] == {'total': 12, 'scored': 3}


def test_global_coverage_is_independent_of_filters_and_empty_page(paper_db):
    insert, client, _ = paper_db
    insert([('a', meta('0.8'), 2026), ('b', '{}', 2025), ('c', meta('10'), 2024)])
    one = listing(client, year=2026, limit=1)
    empty = listing(client, year=2023)
    beyond = listing(client, offset=50)
    assert one['total'] == 1 and empty['total'] == 0 and beyond['count'] == 0
    assert all(data['score_coverage'] == {'total': 3, 'scored': 2} for data in (one, empty, beyond))


def test_old_schema_and_missing_database_do_not_invent_zero_coverage(tmp_path, monkeypatch):
    path = tmp_path / 'old.db'
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE papers (id TEXT, title TEXT)')
    conn.execute("INSERT INTO papers VALUES ('old', 'Old paper')")
    conn.commit(); conn.close()
    monkeypatch.setattr(library, 'db_path', lambda: path)
    client = TestClient(create_app())
    normal = client.get('/api/papers').json()
    assert normal['status'] == 'ok' and normal['score_coverage'] is None
    assert client.get('/api/papers?sort=score').status_code == 400
    path.unlink()
    assert client.get('/api/papers?sort=score').json()['score_coverage'] is None


def test_score_sort_works_without_json1(paper_db, monkeypatch):
    insert, client, _ = paper_db
    insert([('t6', meta('6'), 2026), ('t10', meta('10'), 2026)])
    monkeypatch.setattr(library, '_has_json1', lambda: False)
    assert [p['id'] for p in listing(client)['papers']] == ['t10', 't6']


def test_unmeasured_coverage_does_not_turn_successful_query_into_failure(paper_db, monkeypatch):
    insert, client, _ = paper_db
    insert([('a', meta(0.8), 2026)])
    monkeypatch.setattr(library, '_score_coverage', lambda *args: None)
    data = listing(client)
    assert data['papers'][0]['score'] == 0.8 and data['score_coverage'] is None


def test_equal_scores_have_stable_ids_and_finite_parser_handles_overflow(paper_db):
    insert, client, _ = paper_db
    insert([('b', meta('0.8'), 2026), ('a', meta(0.8), 2026)])
    assert [p['id'] for p in listing(client)['papers']] == ['a', 'b']
    assert library._score_of({'score': 10**1000}) is None
    assert library._score_of({'score': float('nan')}) is None
