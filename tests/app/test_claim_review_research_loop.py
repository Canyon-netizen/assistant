"""真实 PDF→SQLite/FTS→SSE→证据核查→历史，模型只替外部服务边界。"""
import json

from app.backend.session import SessionStore, message_snapshot
from tests.app.test_reply_source_audit import research_app  # noqa: F401 - 复用已隔离的真实解析管线


# ⚠⚠ 2026-10-22（清 F811）：参数名 `research_app` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
def test_imported_paper_streamed_claim_review_and_reopen(research_app):  # noqa: F811
    client, model, root = research_app
    model.reply = '校准准确率为 0.92 [1]。还有虚构出处 [49]。'
    response = client.post('/api/chat/stream', json={'message': 'Calibration accuracy evidence'})
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    done = next(frame for frame in frames if frame['type'] == 'done')
    message = done['session']['messages'][-1]
    assert any('Calibration accuracy is 0.92.' in s['snippet'] for s in message['sources'])
    body = {'session_id': done['session']['id'], 'index': len(done['session']['messages']) - 1,
            'expected': message_snapshot(message)}
    calls = []
    def check_model(**kwargs):
        payload = json.loads(kwargs['user'].split('输入：', 1)[1])
        calls.append(payload)
        assert len(payload['claims']) == 1 and payload['claims'][0]['citations'] == [1]
        assert '0.92' in payload['claims'][0]['text']
        assert any('Calibration accuracy is 0.92.' in s['snippet'] for s in payload['sources'])
        return {'text': json.dumps({'items': [{'id': 1, 'verdict': 'supported', 'reason': '所引片段报告 0.92',
                                               'evidence': [{'n': 1, 'quote': 'Calibration accuracy is 0.92.'}], 'parts': [{'text':payload['claims'][0]['text'],'verdict':'supported','reason':'受控模型建议','evidence':[1]}]}]})}
    model.chat_full = check_model
    model.model = 'controlled-fixture'
    result = client.post('/api/chat/claim-review/run', json=body).json()
    assert result['status'] == 'ok', result
    report = result['report']
    assert report['entries'][0]['verdict'] == 'supported'
    assert report['entries'][1]['verdict'] == 'unknown' and '缺失' in report['entries'][1]['reason']
    assert report['entries'][0]['evidence'][0]['source']['chunk_id'] == message['sources'][0]['chunk_id']
    assert SessionStore(root / 'sessions').load(body['session_id'])['messages'][-1]['claim_review'] == report
    assert client.get('/api/chat/sessions/' + body['session_id']).json()['session']['messages'][-1]['claim_review'] == report
    assert client.post('/api/chat/claim-review/status', json=body).json()['report'] == report
    assert len(calls) == 1
