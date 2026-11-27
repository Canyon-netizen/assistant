"""每日扫描卡片只增字段，既有卡片内容和扫描文件读取不变。"""
import json
from unittest.mock import Mock

import pytest

from app.backend import daily_papers
from app.backend.paper_reading import scan_result


@pytest.mark.parametrize('paper_id,version', [('2611.00001v3', 3), ('2611.00001', None),
                                            ('hep-th/9901001v2', 2)])
@pytest.mark.parametrize('published,day', [('2026-11-27T01:02:03Z', '2026-11-27'),
                                        ('2026-11-27', '2026-11-27'), (None, None)])
def test_structured_digest_adds_fields_and_preserves_existing(paper_id, version, published, day):
    paper = {'arxiv_id': paper_id, 'title': '标题', 'arxiv_url': 'https://example.org/p',
             'authors': ['作者'], 'categories': ['cs.AI'], 'summary': '摘要', 'published': published}
    card, = daily_papers._digest_papers({'papers': [paper]}, '方向')
    assert card == {'id': 'arxiv:' + paper_id, 'title': '标题', 'url': 'https://example.org/p',
                    'authors': ['作者'], 'categories': ['cs.AI'], 'summary': '摘要', 'sub': '方向',
                    'published': day, 'version': version, 'reading_depth': 'abstract_only'}


def test_legacy_markdown_digest_also_has_presentation_fields():
    result = {'markdown': '## [标题](https://arxiv.org/abs/2611.00001v4)\n'
                          '- Authors: A, B\n- Categories: cs.AI, cs.CL\n- Abstract: 摘要\n'}
    card, = daily_papers._digest_papers(result, '方向')
    assert card == {'id': 'arxiv:2611.00001v4', 'title': '标题',
                    'url': 'https://arxiv.org/abs/2611.00001v4', 'authors': ['A', 'B'],
                    'categories': ['cs.AI', 'cs.CL'], 'summary': '摘要', 'sub': '方向',
                    'published': None, 'version': 4, 'reading_depth': 'abstract_only'}


def test_digest_missing_metadata_is_nullable():
    card, = daily_papers._digest_papers({'papers': [{'arxiv_id': '2611.00001'}]}, '方向')
    assert card['published'] is None and card['version'] is None
    assert card['reading_depth'] == 'abstract_only'


@pytest.mark.parametrize('new_fields', [False, True])
def test_old_and_new_result_files_are_readable(tmp_path, monkeypatch, new_fields):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    path = tmp_path / 'result.json'
    monkeypatch.setattr(daily_papers, 'store_path', Mock(return_value=path))
    paper = {'id': 'arxiv:p', 'title': '标题', 'analysis': None}
    if new_fields:
        paper.update(published=None, version=2, reading_depth='abstract_only')
    result = {'status': 'ok', 'papers': [paper]}
    path.write_text(json.dumps(result), encoding='utf-8')
    assert daily_papers.load_result() == result
    assert daily_papers.alerts_payload()['alerts'] == [paper]
    assert scan_result() == result
