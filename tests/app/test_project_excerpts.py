"""真实 SQLite 原文与生产 API 交接；合成材料不证明科研结论。"""
import copy
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from tests.app.test_project_materials import setup as material_setup, PID, OTHER, SID, RID, PAPER, API, start, plan
from app.backend import project_materials as materials, project_chat, task_workflows
from app.backend.tasks import TaskStore
from app.backend.research_projects import ProjectStore
from app.backend.project_papers import PaperShelfStore
from workflows.research_context import prepare

RAW = '前言 🧪 e\u0301\n' + 'unreviewed source <script>bad()</script>\n' + 'x'*2700 + '\nControl update: x(t+1)=A x(t)+B u(t).\nLimits are not measured results.'


# ⚠⚠ 2026-10-22（清 F811）：参数名 `material_setup` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
@pytest.fixture
def setup(material_setup):  # noqa: F811
    client, root, sessions, sent = material_setup
    with sqlite3.connect(root/'papers.db') as conn:
        conn.execute('CREATE TABLE chunks(id INTEGER PRIMARY KEY,paper_id TEXT,seq INTEGER,text TEXT,section TEXT)')
        conn.execute('INSERT INTO chunks VALUES (1,?,0,?,?)',(PAPER,RAW,'Indexed method'))
        conn.execute('INSERT INTO chunks VALUES (2,?,0,?,?)',('fixture:paper/2','Other paper text','Other'))
    return client, root, sessions, sent


def choices(client, **kwargs):
    response = client.get(API+'/papers/excerpts',params={'paper_id':PAPER,**kwargs})
    assert response.status_code == 200, response.text
    return response.json()['excerpts']


def quoted(client, selections=None):
    picked = selections or [choices(client,q='Control update')['items'][0]['selection']]
    response = client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':[PAPER],'excerpts':picked})
    assert response.status_code == 200, response.text
    return response.json()['material']


def test_browse_returns_literal_unicode_window_and_preview_never_sends_or_writes(setup):
    client, root, _, sent = setup
    before = hashlib.sha256((root/'papers.db').read_bytes()).hexdigest()
    result = choices(client,q='Control update'); item=result['items'][0]; pick=item['selection']
    assert result['total']==1 and pick['start']>0
    assert item['text']==RAW[pick['start']:pick['end']] and len(item['text'])<=2400
    assert pick['source_sha256']==hashlib.sha256(RAW.encode()).hexdigest()
    m=quoted(client,[pick]); e=m['packet']['excerpts'][0]
    assert m['packet']['schema']==2 and e['text']==item['text']
    assert e['label']=='E1' and e['paper_label']=='L1' and e['basis']=='local_index_excerpt'
    assert materials.validate(m,PID)==m and materials.selection(m)['excerpts']==[pick]
    assert sent==[] and hashlib.sha256((root/'papers.db').read_bytes()).hexdigest()==before
    assert ProjectStore().get(PID)['revision']==4
    first=choices(client)['items'][0]
    assert first['text']==RAW[:2400] and first['windowed'] is True
    assert '🧪 e\u0301' in quoted(client,[first['selection']])['packet']['excerpts'][0]['text']


@pytest.mark.parametrize('damage',['paper','chunk','negative','bool','oversize','hash','duplicate','count','extra'])
def test_untrusted_selections_cannot_invent_or_cross_paper_source(setup,damage):
    client, _, _, sent=setup; p=choices(client)['items'][0]['selection']; picks=[p]
    if damage=='paper':p['paper_id']='fixture:paper/2'
    elif damage=='chunk':p['chunk_id']=2
    elif damage=='negative':p['start']=-1
    elif damage=='bool':p['chunk_id']=True
    elif damage=='oversize':p['end']=p['start']+2401
    elif damage=='hash':p['source_sha256']='0'*64
    elif damage=='duplicate':picks=[p,p]
    elif damage=='count':picks=[dict(p,chunk_id=i+1) for i in range(5)]
    else:p['text']='invented quotation'
    r=client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':[PAPER],'excerpts':picks})
    assert r.status_code in (409,422) and sent==[]


def test_scope_archive_removed_no_chunks_and_bad_database_are_explicit(setup):
    client, root, _, sent=setup
    assert client.get('/api/research-projects/'+OTHER+'/papers/excerpts',params={'paper_id':PAPER}).status_code==409
    PaperShelfStore().change(PID,{'request_id':'8'*32,'revision':4,'action':'remove','paper_id':PAPER})
    assert client.get(API+'/papers/excerpts',params={'paper_id':PAPER}).status_code==409
    PaperShelfStore().change(PID,{'request_id':'9'*32,'revision':5,'action':'restore','paper_id':PAPER})
    ProjectStore().update(PID,{'revision':6,'status':'archived'})
    assert client.get(API+'/papers/excerpts',params={'paper_id':PAPER}).status_code==409
    ProjectStore().update(PID,{'revision':7,'status':'active'})
    with sqlite3.connect(root/'papers.db') as conn:conn.execute('DROP TABLE chunks')
    result=choices(client);assert result['state']=='no_chunks' and result['items']==[]
    (root/'papers.db').unlink()
    assert client.get(API+'/papers/excerpts',params={'paper_id':PAPER}).status_code==503
    assert not (root/'papers.db').exists() and sent==[]


def test_source_change_rejects_confirmation_and_keeps_saved_history_original(setup):
    client, root, sessions, sent=setup;m=quoted(client);assert start(client,m).status_code==200
    assert plan(client,m).status_code==201
    with sqlite3.connect(root/'papers.db') as conn:conn.execute('UPDATE chunks SET text=? WHERE id=1',('CHANGED source',))
    assert start(client,m).status_code==200  # 原请求回执只回放已保存内容。
    assert start(client,m,sid='e'*32).status_code==409 and sessions.load('e'*32) is None
    assert client.post(API+'/plans',json={'request_id':'f'*32,'project_revision':4,'mode':'model','literature':materials.selection(m)}).status_code==409
    r=client.post(API+'/plans/'+RID+'/approve',json={'revision':1,'project_revision':4,'due_at':2000000000})
    assert r.status_code==200,r.text
    tid=r.json()['plan']['task_ids'][0];source=TaskStore().get(tid)['plan_context']
    assert source['literature']==m
    text,status=project_chat.project_context(sessions.load(SID))
    assert status['literature']['excerpt_count']==1 and 'Control update' in text and 'CHANGED source' not in text
    background=prepare(task_workflows.context(tid))
    assert background.value['plan']['literature']==m and background.status()['excerpt_count']==1
    assert '索引文本选段' in background.text and '未作' in background.text and sent==[]
    (root/'papers.db').unlink()
    assert prepare(task_workflows.context(tid)).value['plan']['literature']==m


def test_actual_chat_model_protocol_receives_exact_confirmed_excerpt(setup):
    client, _, sessions, sent=setup;m=quoted(client);assert start(client,m).status_code==200
    r=client.post('/api/chat/stream',json={'session_id':SID,'message':'核对 E1 并列出未知条件','thinking':False})
    assert r.status_code==200
    prompt='\n'.join(x['content'] for x in sent[-1]['messages'])
    e=m['packet']['excerpts'][0]
    assert json.dumps(e['text'],ensure_ascii=False)[1:-1] in prompt
    assert 'E1' in prompt and 'PDF' in prompt
    assert sessions.load(SID)['research_project']['literature']==m


@pytest.mark.parametrize('damage',['scope','label','text','range','basis','hash','duplicate'])
def test_corrupt_historical_excerpt_rejected_even_with_recomputed_packet_hash(setup,damage):
    client, _, _, _=setup;m=copy.deepcopy(quoted(client));e=m['packet']['excerpts'][0]
    if damage=='scope':e['paper_id']='fixture:paper/2'
    elif damage=='label':e['paper_label']='L2'
    elif damage=='text':e['text']='invented'
    elif damage=='range':e['end']+=1
    elif damage=='basis':e['basis']='verified_fulltext'
    elif damage=='hash':e['excerpt_sha256']='0'*64
    else:m['packet']['excerpts'].append(copy.deepcopy(e))
    m['sha256']=materials.fingerprint(m['packet'])
    with pytest.raises(ValueError):materials.validate(m,PID)


def test_combined_packet_capacity_never_truncates_selected_excerpt(setup,monkeypatch):
    client, _, _, _=setup; pick=choices(client)['items'][0]['selection']
    monkeypatch.setattr(materials,'MAX_CHARS',2500)
    r=client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':[PAPER],'excerpts':[pick]})
    assert r.status_code==422 and '没有删减' in r.text


def test_long_chunk_windows_cover_complete_original_without_gaps(setup):
    client, _, _, _=setup
    first=choices(client)['items'][0]; assert first['source_chars']==len(RAW)
    second=choices(client,chunk_id=1,start=first['selection']['end'])['items'][0]
    assert first['text']+second['text']==RAW
    assert second['selection']['start']==2400 and second['selection']['end']==len(RAW)
    material=quoted(client,[first['selection'],second['selection']])
    assert ''.join(e['text'] for e in material['packet']['excerpts'])==RAW
    assert client.get(API+'/papers/excerpts',params={'paper_id':PAPER,'chunk_id':2,'start':0}).status_code==409
    assert client.get(API+'/papers/excerpts',params={'paper_id':PAPER,'chunk_id':1,'start':len(RAW)}).status_code==409


def test_browse_page_is_bounded_and_literal_query_never_acts_as_sql(setup):
    client, root, _, _=setup
    with sqlite3.connect(root/'papers.db') as conn:
        for i in range(3,14):conn.execute('INSERT INTO chunks VALUES (?,?,?,?,?)',(i,PAPER,i,"literal '+ DROP TABLE chunks; --",''))
    result=choices(client,q="'+ DROP TABLE")
    assert result['total']==11 and len(result['items'])==8
    second=choices(client,q="'+ DROP TABLE",offset=8)
    assert second['total']==11 and len(second['items'])==3
    assert not set(i['selection']['chunk_id'] for i in result['items']) & set(i['selection']['chunk_id'] for i in second['items'])
    assert choices(client,q='control')['state']=='no_match'  # 区分大小写的原文匹配。


@pytest.mark.parametrize('damage',['columns','sequence','text','section','oversize'])
def test_damaged_index_is_not_silent_empty_result(setup,damage):
    client, root, _, _=setup
    with sqlite3.connect(root/'papers.db') as conn:
        if damage=='columns':conn.execute('ALTER TABLE chunks RENAME COLUMN section TO broken')
        elif damage=='sequence':conn.execute('UPDATE chunks SET seq=NULL WHERE id=1')
        elif damage=='text':conn.execute('UPDATE chunks SET text=NULL WHERE id=1')
        elif damage=='section':conn.execute('UPDATE chunks SET section=? WHERE id=1',('x'*1001,))
        else:conn.execute('UPDATE chunks SET text=? WHERE id=1',('x'*1000001,))
    assert client.get(API+'/papers/excerpts',params={'paper_id':PAPER}).status_code==503
