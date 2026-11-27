"""公开论文短引句的数值反例穿过生产 HTTP、原子保存、历史恢复与导出。"""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.tests.test_source_claim_review import PAPER_QUOTE
from app.backend import chat, claim_review, session


@pytest.mark.parametrize('bleu, verdict', [('99.9', 'insufficient'), ('28.4', 'supported')])
def test_numeric_guard_is_saved_and_exported_with_reply(tmp_path, monkeypatch, bleu, verdict):
    store = session.SessionStore(tmp_path / 'sessions')
    monkeypatch.setattr(session, '_store', store)
    store.create(session_id='numeric')
    store.append_message('numeric', 'user', '这篇论文的 BLEU 是多少？')
    saved = store.append_message('numeric', 'assistant', f'Transformer big 的 BLEU 是{bleu} [1]。', sources=[
        {'n': 1, 'paper_id': 'arxiv:1706.03762', 'chunk_id': 8, 'title': 'Attention Is All You Need',
         'url': 'https://arxiv.org/abs/1706.03762', 'snippet': PAPER_QUOTE}])
    body = {'session_id': 'numeric', 'index': 1, 'expected': session.message_snapshot(saved['messages'][1])}
    calls = []
    class WrongJudge:
        model = 'controlled-wrong-judge'
        def chat_full(self, **kwargs):
            calls.append(kwargs)
            return {'text': json.dumps({'items': [{'id': 1, 'verdict': 'supported', 'reason': '模型建议保留以便复核',
                'evidence': [{'n': 1, 'quote': PAPER_QUOTE}], 'parts': [{'text':f'Transformer big 的 BLEU 是{bleu} [1]。','verdict':'supported','reason':'受控模型建议','evidence':[1]}]}]})}
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (WrongJudge(), ''))
    api = FastAPI()
    claim_review.register_claim_review_routes(api)
    session.register_session_routes(api)
    with TestClient(api) as client:
        result = client.post('/api/chat/claim-review/run', json=body)
        assert result.status_code == 200
        report = result.json()['report']
        entry = report['entries'][0]
        assert entry['verdict'] == verdict and entry['reason'] == '模型建议保留以便复核'
        assert entry['number_check']['state'] == ('needs_review' if verdict == 'insufficient' else 'values_found')
        assert session.SessionStore(store.dir).load('numeric')['messages'][1]['claim_review'] == report
        assert client.get('/api/chat/sessions/numeric').json()['session']['messages'][1]['claim_review'] == report
        assert client.post('/api/chat/claim-review/status', json=body).json()['report'] == report
        download = client.post('/api/chat/claim-review/export', json=dict(body, report_id=report['report_id']))
        assert download.status_code == 200
        assert '数值证据' in download.text and '单位、指标、条件和关系未验证' in download.text
        assert PAPER_QUOTE in download.text and bleu in download.text
        if verdict == 'insufficient':
            assert '未在本次原文引句中找到同值：99.9' in download.text
        assert len(calls) == 1  # 读取历史、报告、下载不重跑模型。
        # 老报告仍能恢复导出，但不能读成已核对数字。
        legacy = dict(report, entries=[{k: v for k, v in entry.items() if k != 'number_check'}])
        assert store.set_message_review('numeric', 1, report['fingerprint'], legacy) == 'saved'
        old = client.post('/api/chat/claim-review/export', json=dict(body, report_id=report['report_id']))
        assert '旧报告不代表已核对数值' in old.text and len(calls) == 1
