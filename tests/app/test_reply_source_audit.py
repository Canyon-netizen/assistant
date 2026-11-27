"""回复角标的真实来源核对，以及 PDF→解析/FTS→聊天→历史的生产调用链。"""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.backend import citation_audit as audit, chat, onboarding, session, config
from app.backend.server import create_app


def source(n=1, **extra):
    return {'n': n, 'paper_id': 'fixture-paper', 'chunk_id': 17, 'title': 'Calibration Evidence',
            'snippet': 'Calibration accuracy is 0.92.', **extra}


def test_only_explicit_current_source_numbers_resolve_and_positions_are_exact():
    text = '校准结果 [4]。重复引用 [4]，伪造来源 [1]。'
    report = audit.audit_reply(text, [source(4)])
    assert report['status'] == 'unresolved' and report['resolved'] == 2 and report['unresolved'] == 1
    assert report['entries'][0]['source']['chunk_id'] == 17
    assert report['entries'][-1]['reason'] == '本轮没有对应来源'  # 数组第一项不等于 [1]。
    for entry in report['entries']:
        assert text[slice(*entry['span'])] == entry['marker']
    assert '未核查' in report['scope'] and '置信度' not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize('sources, reason', [([source(), source()], '编号重复'), ([source(paper_id='')], '缺少论文标识'),
                                           ([source(snippet='')], '未提供可读原文'), ([], '没有对应来源')])
def test_ambiguous_or_unreadable_source_is_never_resolved(sources, reason):
    report = audit.audit_reply('文中结论 [1]', sources)
    assert report['status'] == 'unresolved' and report['resolved'] == 0
    assert reason in report['entries'][0]['reason']


def test_web_snippet_has_url_locator_and_cannot_borrow_a_different_reply_source():
    assert audit.audit_reply('资料 [8]', [source(8, paper_id='', url='https://example.test/paper')])['status'] == 'resolved'
    assert audit.audit_reply('资料 [8]', [source(1)])['status'] == 'unresolved'


@pytest.mark.parametrize('text', ['', '无需引用的寒暄', '`数组 [1]`', '``x [1]``',
                                '```python\na[1]\n```', '~~~\na[1]\n~~~', r'字面 \[1]', '[1](https://example.test)', '[1][ref]'])
def test_no_prose_citation_is_not_checked_instead_of_all_passed(text):
    report = audit.audit_reply(text, [source()])
    assert report['status'] == 'not_checked' and report['checked'] == 0


def test_code_fences_and_escaped_markers_preserve_prose_offsets():
    text = '````\n[9]\n```\n[8]\n````\n正文 [1]。\\\\[1]。\\[7]。'
    report = audit.audit_reply(text, [source()])
    assert [e['marker'] for e in report['entries']] == ['[1]', '[1]']
    assert report['status'] == 'resolved'
    assert all(text[slice(*e['span'])] == '[1]' for e in report['entries'])


@pytest.mark.parametrize('n', [0, -1, True, None, 'wrong'])
def test_invalid_source_number_cannot_resolve(n):
    assert audit.audit_reply('出处 [1]', [source(n)])['status'] == 'unresolved'


def test_limits_and_bad_payloads_do_not_create_a_green_result(monkeypatch):
    monkeypatch.setattr(audit, 'MAX_TEXT', 30)
    report = audit.audit_reply('结论 [1]。' + 'x' * 40 + '[99]', [source()])
    assert report['status'] == 'partial' and report['coverage'] == 'partial'
    monkeypatch.setattr(audit, 'MAX_MARKERS', 1)
    assert audit.audit_reply('[1] [99]', [source()])['status'] == 'partial'
    assert audit.audit_reply(None, [])['status'] == 'unavailable'
    assert audit.audit_reply('[1]', None)['checked'] is None
    monkeypatch.setattr(audit, 'audit_reply', lambda *args: (_ for _ in ()).throw(OSError('隔离失败')))
    failed = audit.audit_for_reply('[1]', [source()])
    assert failed['status'] == 'unavailable' and failed['resolved'] is None


def test_huge_number_is_bounded_and_cannot_resolve():
    report = audit.audit_reply('参考 [' + '9' * 6000 + ']', [source()])
    assert report['status'] == 'unresolved' and len(report['entries'][0]['marker']) < 30


def test_title_only_detection_does_not_guess_by_length_or_drop_short_findings():
    assert audit.is_title_only(source(snippet=' # Calibration Evidence ', title_en='Calibration Evidence'))
    assert not audit.is_title_only(source(snippet='Accuracy 0.92.'))
    assert not audit.is_title_only(source(snippet='摘要内容', title='摘要库论文'))


@pytest.fixture
def research_app(tmp_path, monkeypatch):
    import fitz
    from indexer import pipeline, search
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(config, 'config', config.AppConfig())
    monkeypatch.setattr(onboarding, 'STATE_FILE', tmp_path / 'onboarding.json')
    monkeypatch.setattr(onboarding, 'DEFAULT_DB', tmp_path / 'papers.db')
    monkeypatch.setattr(chat, '_papers_db_path', lambda: tmp_path / 'papers.db')
    monkeypatch.setattr(session, '_store', session.SessionStore(tmp_path / 'sessions'))
    # 只替换外部服务边界；解析、切块、SQLite/FTS、检索、上下文构造均用生产代码。
    monkeypatch.setattr(pipeline, '_embed', lambda *args, **kw: (_ for _ in ()).throw(OSError('隔离环境无 embedding')))
    monkeypatch.setattr(search.PaperRetriever, '_embed_query', lambda *args, **kw: None)
    folder = tmp_path / 'pdfs'; folder.mkdir()
    document = fitz.open(); page = document.new_page()
    document.set_metadata({'title': 'Calibration Evidence'})
    page.insert_text((40, 50), 'Calibration Evidence\nAbstract\nCalibration accuracy is 0.92.\nMethods\nThe calibration uses a held-out evaluation set.', fontsize=12)
    document.save(folder / 'CalibrationEvidence.pdf'); document.close()

    class Model:
        reply = '校准准确率为 0.92 [1]；另有虚构出处 [49]。'
        prompts = []
        def chat(self, system, user, **kwargs):
            assert '0.92' in system + user and '[1]' in system + user, '来源没有真正注入模型上下文'
            self.prompts.append((system, user))
            return self.reply
    model = Model()
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (model, ''))
    client = TestClient(create_app())
    onboarding.JOB.reset()
    assert client.post('/onboarding/import', json={'folder': str(folder)}).json()['count'] == 1
    assert client.post('/onboarding/index', json={'folder': str(folder)}).json()['status'] == 'ok'
    deadline = time.monotonic() + 10
    while onboarding.JOB.snapshot()['status'] == 'running' and time.monotonic() < deadline:
        time.sleep(0.02)
    progress = client.get('/onboarding/index-progress').json()
    assert progress['indexed'] == 1 and progress['errors'] == 0, progress
    yield client, model, tmp_path
    onboarding.JOB.reset()


def saved_assistant(data):
    return data['session']['messages'][-1]


def test_real_pdf_import_search_reply_regenerate_and_reopen(research_app):
    client, model, root = research_app
    data = client.post('/chat', json={'message': 'Calibration accuracy evidence'}).json()
    message = saved_assistant(data)
    assert message['sources'] and '0.92' in message['sources'][0]['snippet']
    report = message['citation_audit']
    assert report['status'] == 'unresolved' and report['resolved'] == 1 and report['unresolved'] == 1
    assert report['entries'][-1]['n'] == 49
    sid = data['session']['id']
    assert session.SessionStore(root / 'sessions').load(sid)['messages'][-1]['citation_audit'] == report
    model.reply = '校准结果 [1]。'
    revised = chat.edit_and_regenerate(sid, 0, 'Calibration accuracy evidence')
    assert saved_assistant(revised)['citation_audit']['status'] == 'resolved'
    assert len(model.prompts) == 2


def test_real_streamed_reply_and_api_history_share_same_report(research_app):
    client, model, root = research_app
    result = client.post('/api/chat/stream', json={'message': 'Calibration accuracy evidence'})
    frames = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith('data: ')]
    done = next(frame for frame in frames if frame['type'] == 'done')
    report = saved_assistant(done)['citation_audit']
    assert report['unresolved'] == 1 and report['entries'][0]['source']['paper_id']
    sid = done['session']['id']
    history = client.get('/api/chat/sessions/' + sid).json()
    assert saved_assistant(history)['citation_audit'] == report
    assert session.SessionStore(root / 'sessions').load(sid)['messages'][-1]['citation_audit'] == report


def test_quote_origin_survives_sync_edit_sse_and_history(research_app):
    client,model,root=research_app
    model.reply='依据 [1] 与 [49] 均显示："Calibration accuracy is 0.92."'
    response=client.post('/chat',json={'message':'Calibration accuracy evidence'}).json()
    msg=saved_assistant(response);q=msg['citation_audit']['quote_attribution']
    assert q['attention']==1 and q['entries'][0]['checks'][0]['state']=='located'
    assert q['entries'][0]['checks'][1]['state']=='unknown'
    revised=chat.edit_and_regenerate(response['session']['id'],0,'Calibration accuracy evidence')
    assert saved_assistant(revised)['citation_audit']['quote_attribution']==q
    raw=client.post('/api/chat/stream',json={'message':'Calibration accuracy evidence'})
    frames=[json.loads(line[6:]) for line in raw.text.splitlines() if line.startswith('data: ')]
    done=next(f for f in frames if f['type']=='done');stored=saved_assistant(done)
    history=client.get('/api/chat/sessions/'+done['session']['id']).json()
    assert saved_assistant(history)['citation_audit']==stored['citation_audit']
    assert stored['content']==model.reply and stored['citation_audit']['quote_attribution']['attention']==1
