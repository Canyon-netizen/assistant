"""实际 SQLite、论文库查询与 API 回执；手动阅读不冒充全文解析。"""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import project_papers as shelf, research_projects as projects, library

PID, OTHER = 'a'*32, 'b'*32
PAPER = '10.1101/test/paper'
API = '/api/research-projects/'+PID+'/papers'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path/'papers.db'))
    monkeypatch.setenv('C8_SCHEDULER_ENABLED', '0')
    with sqlite3.connect(tmp_path/'papers.db') as conn:
        conn.execute('CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT)')
        conn.execute('INSERT INTO papers VALUES (?,?,?)', (PAPER, 'Original title', json.dumps({'title_zh':'可复现推理'})))
        conn.execute('INSERT INTO papers VALUES (?,?,?)', ('other-paper', 'Other title', '{}'))
    app=FastAPI();projects.register_research_project_routes(app);shelf.register_project_paper_routes(app)
    with TestClient(app) as client:
        for pid in (PID,OTHER):
            r=client.post('/api/research-projects',json={'request_id':pid,'title':'课题 '+pid[:1],'objective':'核对真实文献'})
            assert r.status_code==201
        yield client,tmp_path


def change(client, action='add', revision=1, rid='c'*32, paper=PAPER, pid=PID, **extra):
    return client.post('/api/research-projects/'+pid+'/papers/changes',
                       json=dict(action=action,revision=revision,request_id=rid,paper_id=paper,**extra))


def read(client, removed=False, pid=PID):
    r=client.get('/api/research-projects/'+pid+'/papers',params={'include_removed':removed})
    assert r.status_code==200,r.text
    return r.json()['shelf']


def test_persistent_shelf_notes_manual_status_remove_restore_and_original_paper_unchanged(setup):
    client,root=setup; assert read(client)['items']==[]
    add=change(client); assert add.status_code==200
    assert add.json()['receipt']['project_revision']==2
    item=read(client)['items'][0]
    assert item['title_at_add']=='可复现推理' and item['paper_state']=='available' and item['reading_status']=='unread'
    assert read(client,pid=OTHER)['items']==[]
    saved=change(client,'edit',2,'d'*32,note='比较同预算结果。\n仅有摘要，继续核对全文。',reading_status='reading')
    assert saved.status_code==200 and saved.json()['receipt']['project_revision']==3
    restarted=shelf.PaperShelfStore(root/'research_projects.db').list(PID)
    assert restarted['items'][0]['note'].startswith('比较同预算') and restarted['items'][0]['reading_status']=='reading'
    marked=change(client,'edit',3,'e'*32,note='用户确认自己已阅读',reading_status='read')
    assert marked.status_code==200 and read(client)['items'][0]['reading_status']=='read'
    assert change(client,'remove',4,'f'*32).status_code==200 and read(client)['items']==[]
    removed=read(client,True)['items'][0]; assert removed['state']=='removed' and removed['note']=='用户确认自己已阅读'
    assert change(client,'restore',5,'1'*32).status_code==200
    assert read(client)['items'][0]['reading_status']=='read'
    with sqlite3.connect(root/'papers.db') as conn:
        assert conn.execute('SELECT title FROM papers WHERE id=?',(PAPER,)).fetchone()[0]=='Original title'
        assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}=={'papers'}


def test_exact_receipt_replay_before_new_source_or_archival_and_changed_body_conflict(setup):
    client,root=setup
    first=change(client).json()['receipt']
    projects.ProjectStore().update(PID,{'revision':2,'status':'archived'})
    (root/'papers.db').unlink()
    replay=change(client); assert replay.status_code==200
    r=replay.json()['receipt']; assert r['replayed'] and {k:v for k,v in r.items() if k!='replayed'}=={k:v for k,v in first.items() if k!='replayed'}
    assert projects.ProjectStore().get(PID)['revision']==3
    receipt=client.get(API+'/requests/'+'c'*32);assert receipt.status_code==200 and receipt.json()['receipt']==r
    assert change(client,paper='other-paper').status_code==409
    assert change(client,pid=OTHER).status_code==409
    assert client.get('/api/research-projects/'+OTHER+'/papers/requests/'+'c'*32).status_code==409
    assert client.get(API+'/requests/'+'9'*32).status_code==404


def test_title_changes_missing_paper_and_unavailable_library_keep_saved_notes(setup):
    client,root=setup;change(client)
    assert change(client,'edit',2,'d'*32,note='课题中的独立备注',reading_status='reading').status_code==200
    with sqlite3.connect(root/'papers.db') as conn:
        conn.execute('UPDATE papers SET meta_json=? WHERE id=?',(json.dumps({'title_zh':'新的中文标题'}),PAPER))
    item=read(client)['items'][0];assert item['paper_state']=='changed' and item['title']=='新的中文标题' and item['title_at_add']=='可复现推理'
    with sqlite3.connect(root/'papers.db') as conn:conn.execute('DELETE FROM papers WHERE id=?',(PAPER,))
    item=read(client)['items'][0];assert item['paper_state']=='missing' and item['note']=='课题中的独立备注'
    (root/'papers.db').write_bytes(b'not a database')
    result=read(client);assert result['library_state']=='unavailable' and result['items'][0]['paper_state']=='unavailable'
    assert result['items'][0]['note']=='课题中的独立备注'
    # 移出与恢复仍属于已存引用，不需要可用的模型、embedding 或论文库。
    assert change(client,'remove',3,'e'*32).status_code==200
    assert change(client,'restore',4,'f'*32).status_code==200
    assert read(client)['items'][0]['reading_status']=='reading'
    assert change(client,'add',5,'1'*32,paper='other-paper').status_code==503
    assert (root/'papers.db').read_bytes()==b'not a database'


def test_cas_prevents_old_notes_archive_preserves_and_duplicate_add_is_noop(setup):
    client,_=setup;change(client)
    assert change(client,'add',2,'d'*32).json()['receipt']['changed'] is False
    assert change(client,'edit',2,'e'*32,note='新备注',reading_status='read').status_code==200
    old=change(client,'edit',2,'f'*32,note='旧界面覆盖',reading_status='unread')
    assert old.status_code==409 and read(client)['items'][0]['note']=='新备注'
    projects.ProjectStore().update(PID,{'revision':3,'status':'archived'})
    assert read(client)['project_status']=='archived'
    assert change(client,'remove',4,'1'*32).status_code==409
    assert read(client)['items'][0]['note']=='新备注'
    projects.ProjectStore().update(PID,{'revision':4,'status':'active'})
    assert change(client,'remove',5,'2'*32).status_code==200
    assert change(client,'add',6,'3'*32).status_code==409
    assert read(client,True)['items'][0]['note']=='新备注'


def test_two_real_writers_same_version_exactly_one_and_retry_does_not_repeat(setup):
    client,root=setup;change(client)
    def save(number):
        try:
            return shelf.PaperShelfStore().change(PID,{'request_id':str(number)*32,'revision':2,'action':'edit','paper_id':PAPER,'note':'writer'+str(number),'reading_status':'reading'})
        except projects.ProjectConflict:return 'conflict'
    with ThreadPoolExecutor(2) as pool:result=list(pool.map(save,(1,2)))
    assert result.count('conflict')==1
    winner=next(x for x in result if isinstance(x,dict))
    with sqlite3.connect(root/'research_projects.db') as conn:
        assert conn.execute('SELECT count(*) FROM project_paper_receipts').fetchone()[0]==2
    assert projects.ProjectStore().get(PID)['revision']==3 and read(client)['items'][0]['note'] in ('writer1','writer2')
    body={'request_id':winner['request_id'],'revision':2,'action':'edit','paper_id':PAPER,'note':'writer'+winner['request_id'][0],'reading_status':'reading'}
    assert shelf.PaperShelfStore().change(PID,body)['replayed']
    assert projects.ProjectStore().get(PID)['revision']==3


def test_failure_in_receipt_write_rolls_back_item_and_project_version(setup):
    client,root=setup;change(client)
    with sqlite3.connect(root/'research_projects.db') as conn:
        conn.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON project_paper_receipts BEGIN SELECT RAISE(FAIL,'disk failure'); END")
    result=change(client,'edit',2,'d'*32,note='不应提交的备注',reading_status='read')
    assert result.status_code==503
    item=read(client)['items'][0];assert item['note']=='' and item['reading_status']=='unread'
    assert projects.ProjectStore().get(PID)['revision']==2
    assert client.get(API+'/requests/'+'d'*32).status_code==404


@pytest.mark.parametrize('corruption',["UPDATE project_papers SET reading_status='invented'","UPDATE project_papers SET note=123","UPDATE project_papers SET paper_id=''","UPDATE project_papers SET title_at_add=''"])
def test_invalid_saved_row_is_not_empty_or_writable(setup,corruption):
    client,root=setup;change(client)
    with sqlite3.connect(root/'research_projects.db') as conn:conn.execute(corruption)
    # SQLite TEXT 会把整数转成文本；使用真实不合规长度检验备注。
    if 'note=123' in corruption:
        with sqlite3.connect(root/'research_projects.db') as conn:conn.execute('UPDATE project_papers SET note=?',('x'*2001,))
    assert client.get(API).status_code==503
    assert change(client,'remove',2,'d'*32).status_code in (404,503)


def test_invalid_receipt_fails_closed_instead_of_reapplying(setup):
    client,root=setup;change(client)
    with sqlite3.connect(root/'research_projects.db') as conn:conn.execute("UPDATE project_paper_receipts SET payload_hash='bad'")
    assert change(client).status_code==503
    assert client.get(API+'/requests/'+'c'*32).status_code==503
    assert projects.ProjectStore().get(PID)['revision']==2


@pytest.mark.parametrize('field,value',[('action','invented'),('paper_id',' x'),('paper_id',True),('paper_id','a\nb'),('request_id','../id'),('revision',True),('revision',0),('extra','ignored')])
def test_malformed_request_never_writes(setup,field,value):
    client,_=setup
    body={'request_id':'c'*32,'action':'add','paper_id':PAPER,'revision':1};body[field]=value
    assert client.post(API+'/changes',json=body).status_code==422 and read(client)['items']==[]


@pytest.mark.parametrize('extra',[{'note':'x'*2001,'reading_status':'read'},{'note':False,'reading_status':'read'},{'note':'test','reading_status':'passed'},{'reading_status':'reading'}])
def test_invalid_edit_preserves_manual_state(setup,extra):
    client,_=setup;change(client)
    assert change(client,'edit',2,'d'*32,**extra).status_code==422
    assert read(client)['items'][0]['note']=='' and read(client)['items'][0]['reading_status']=='unread'


def test_capacity_includes_removed_and_receipts_and_other_projects_remain_independent(setup,monkeypatch):
    client,_=setup;monkeypatch.setattr(shelf,'MAX_PAPERS',1)
    change(client);assert change(client,'remove',2,'d'*32).status_code==200
    assert change(client,'add',3,'e'*32,paper='other-paper').status_code==422
    assert change(client,'restore',3,'f'*32).status_code==200
    monkeypatch.setattr(shelf,'MAX_RECEIPTS',3)
    assert change(client,'edit',4,'1'*32,note='cap',reading_status='read').status_code==422
    assert change(client,pid=OTHER,rid='2'*32).status_code==200


def test_missing_paper_storage_data_root_isolation_and_full_server_route(setup,monkeypatch):
    client,root=setup
    assert change(client,paper='missing').status_code==404
    assert read(client)['items']==[]
    (root/'papers.db').unlink()
    assert change(client).status_code==503 and not (root/'papers.db').exists()
    change_db=root/'research_projects.db';change_db.write_bytes(b'bad project database')
    assert client.get(API).status_code==503 and change_db.read_bytes()==b'bad project database'
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(root/'other'))
    assert client.get(API).status_code==404
    from app.backend.server import create_app
    assert '/api/research-projects/{project_id}/papers/changes' in {getattr(r,'path',None) for r in create_app().routes}


def test_search_finds_metadata_only_title_abstract_and_chinese_without_chunks(setup):
    client,root=setup
    with sqlite3.connect(root/'papers.db') as conn:
        conn.execute('ALTER TABLE papers ADD COLUMN abstract TEXT')
        conn.execute('UPDATE papers SET abstract=?,meta_json=? WHERE id=?',
                     ('budget matched search',json.dumps({'title_zh':'可复现推理','abstract_zh':'在同预算下比较实验'}),PAPER))
        conn.execute("UPDATE papers SET meta_json='invalid json' WHERE id='other-paper'")
    for q in ('Original','budget matched','可复现','同预算'):
        result=client.get(API+'/search',params={'q':q})
        assert result.status_code==200,result.text
        data=result.json()
        assert data['project_id']==PID and data['metadata_zh_search']=='available'
        assert data['total']==1 and data['papers'][0]['id']==PAPER and data['papers'][0]['title_zh']=='可复现推理'
    assert client.get(API+'/search',params={'q':'no match'}).json()['total']==0
    assert client.get(API+'/search',params={'q':'Other'}).json()['papers'][0]['title']=='Other title'
    assert read(client)['items']==[] and read(client,pid=OTHER)['items']==[]
    with sqlite3.connect(root/'papers.db') as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='chunks'").fetchone()


def test_search_literal_wildcards_backslash_and_pagination_do_not_expand_or_write(setup):
    client,root=setup
    with sqlite3.connect(root/'papers.db') as conn:
        conn.execute('UPDATE papers SET title=? WHERE id=?',(r'Literal %_\ identifier',PAPER))
        conn.executemany('INSERT INTO papers VALUES (?,?,?)',[(f'page/{n:02}',f'Page {n:02}','{}') for n in range(23)])
    for q in ('%', '_', '\\', '%_\\', "' OR 1=1 --"):
        data=client.get(API+'/search',params={'q':q}).json()
        expected=[] if q.startswith("'") else [PAPER]
        assert [x['id'] for x in data['papers']]==expected
    first=client.get(API+'/search',params={'q':'Page'}).json()
    second=client.get(API+'/search',params={'q':'Page','offset':20}).json()
    assert first['total']==second['total']==23 and first['limit']==20 and first['offset']==0
    assert [x['id'] for x in first['papers']]==[f'page/{n:02}' for n in range(20)]
    assert [x['id'] for x in second['papers']]==[f'page/{n:02}' for n in range(20,23)]
    assert client.get('/api/research-projects/'+'9'*32+'/papers/search').status_code==404
    assert read(client)['revision']==1 and read(client)['items']==[]


def test_search_json_capability_missing_is_explicit_and_original_title_still_works(setup,monkeypatch):
    client,_=setup;connect=library._connect
    class NoJson:
        def __init__(self,conn):self.conn=conn
        def execute(self,sql,*args):
            if sql.startswith('SELECT json_valid'):
                raise sqlite3.OperationalError('no such function: json_valid')
            return self.conn.execute(sql,*args)
        def close(self):self.conn.close()
    monkeypatch.setattr(library,'_connect',lambda path:NoJson(connect(path)))
    data=client.get(API+'/search',params={'q':'Original'}).json()
    assert data['metadata_zh_search']=='unavailable' and data['papers'][0]['id']==PAPER
    assert client.get(API+'/search',params={'q':'可复现'}).json()['total']==0


@pytest.mark.parametrize('params',[{'q':'x'*201},{'offset':-1},{'offset':100001},{'offset':'not-integer'}])
def test_search_invalid_query_never_writes(setup,params):
    client,_=setup
    assert client.get(API+'/search',params=params).status_code==422
    assert read(client)['items']==[] and read(client)['revision']==1


@pytest.mark.parametrize('damage',['missing','bad database','missing columns','invalid id','empty title'])
def test_search_broken_library_is_not_an_empty_success(setup,damage):
    client,root=setup;path=root/'papers.db'
    if damage=='missing':path.unlink()
    elif damage=='bad database':path.write_bytes(b'bad database')
    else:
        with sqlite3.connect(path) as conn:
            if damage=='missing columns':conn.execute('ALTER TABLE papers RENAME COLUMN title TO absent')
            elif damage=='invalid id':conn.execute("UPDATE papers SET id='' WHERE id=?",(PAPER,))
            else:conn.execute("UPDATE papers SET title='',meta_json='{}' WHERE id=?",(PAPER,))
    result=client.get(API+'/search')
    assert result.status_code==503,result.text
    assert read(client)['items']==[]
    if damage=='missing':assert not path.exists()


def feedback_rows(root):
    with sqlite3.connect(root / 'assistant_state.db') as conn:
        return conn.execute('SELECT paper_id,state,project_id,on_value,actor,source FROM paper_feedback ORDER BY id').fetchall()


def test_add_feedback_and_receipt_replay_are_idempotent(setup):
    client, root = setup
    first = change(client)
    assert first.status_code == 200 and first.json()['receipt']['feedback'] == 'ok'
    expected = [(PAPER, 'project', PID, 1, 'app', 'app')]
    assert feedback_rows(root) == expected
    replay = change(client)
    assert replay.status_code == 200 and replay.json()['receipt']['replayed']
    assert replay.json()['receipt']['feedback'] == 'ok'
    assert change(client, revision=2, rid='d' * 32).json()['receipt']['changed'] is False
    assert feedback_rows(root) == expected
    assert change(client, pid=OTHER, rid='e' * 32).status_code == 200
    assert feedback_rows(root)[1] == (PAPER, 'project', OTHER, 1, 'app', 'app')


def test_edit_read_writes_global_feedback_but_other_reading_states_and_remove_do_not(setup):
    client, root = setup
    change(client)
    assert change(client, 'edit', 2, 'd' * 32, note='', reading_status='reading').status_code == 200
    assert len(feedback_rows(root)) == 1
    response = change(client, 'edit', 3, 'e' * 32, note='', reading_status='read')
    assert response.status_code == 200
    assert feedback_rows(root)[1] == (PAPER, 'read', PID, 1, 'app', 'app')
    assert change(client, 'edit', 3, 'e' * 32, note='', reading_status='read').json()['receipt']['replayed']
    assert len(feedback_rows(root)) == 2
    assert change(client, 'edit', 4, 'f' * 32, note='', reading_status='unread').status_code == 200
    assert read(client)['items'][0]['reading_status'] == 'unread'
    assert change(client, 'remove', 5, '1' * 32).status_code == 200
    assert len(feedback_rows(root)) == 2


def test_only_entering_read_appends_feedback_and_note_edits_do_not(setup):
    client, root = setup
    assert change(client).status_code == 200
    assert read(client)['items'][0]['reading_status'] == 'unread'
    assert change(client, 'edit', 2, 'd' * 32, note='', reading_status='read').status_code == 200
    before = feedback_rows(root)
    assert before == [(PAPER, 'project', PID, 1, 'app', 'app'), (PAPER, 'read', PID, 1, 'app', 'app')]
    assert change(client, 'edit', 3, 'e' * 32, note='仅补充备注', reading_status='read').status_code == 200
    assert read(client)['items'][0]['note'] == '仅补充备注'
    assert feedback_rows(root) == before
    assert change(client, 'edit', 4, 'f' * 32, note='仅补充备注', reading_status='unread').status_code == 200
    assert feedback_rows(root) == before
    assert change(client, 'edit', 5, '1' * 32, note='仅补充备注', reading_status='read').status_code == 200
    assert feedback_rows(root) == before + [(PAPER, 'read', PID, 1, 'app', 'app')]


def test_old_schema_add_skips_project_feedback_and_read_edit_stays_usable(setup):
    client, root = setup
    with sqlite3.connect(root / 'assistant_state.db') as conn:
        conn.execute("""CREATE TABLE paper_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('saved','read','hidden','rating')),
            on_value INTEGER, rating INTEGER, ts TEXT NOT NULL, actor TEXT, search_id INTEGER)""")
    response = change(client)
    assert response.status_code == 200 and response.json()['receipt']['feedback'] == 'skipped_old_schema'
    assert change(client).json()['receipt']['feedback'] == 'skipped_old_schema'
    assert change(client, 'edit', 2, 'd' * 32, note='', reading_status='read').status_code == 200
    with sqlite3.connect(root / 'assistant_state.db') as conn:
        assert len(conn.execute('PRAGMA table_info(paper_feedback)').fetchall()) == 8
        assert conn.execute('SELECT paper_id,state FROM paper_feedback').fetchall() == [(PAPER, 'read')]


def test_feedback_failure_prevents_shelf_write(setup):
    client, root = setup
    (root / 'assistant_state.db').write_bytes(b'broken state')
    response = change(client)
    assert response.status_code == 503
    assert read(client)['items'] == [] and read(client)['revision'] == 1
    assert client.get(API + '/requests/' + 'c' * 32).status_code == 404


def test_batch_feedback_runs_after_shelf_and_receipt_commit(setup):
    _, root = setup
    store = shelf.PaperShelfStore()
    rid = 'c' * 32
    body = dict(request_id=rid, revision=1, items=[dict(paper_id=PAPER, reading_status='read')])
    observed = []

    def feedback_writer(key, pid, state):
        with closing(sqlite3.connect(root / 'research_projects.db', timeout=0)) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            saved = conn.execute('SELECT reading_status FROM project_papers WHERE project_id=? AND paper_id=?',
                                 (pid, key)).fetchone()
            receipt = conn.execute('SELECT project_id FROM project_paper_receipts WHERE request_id=?', (rid,)).fetchone()
            observed.append((key, pid, state, saved, receipt))

    with store.connection() as conn:
        conn.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON project_paper_receipts
                        BEGIN SELECT RAISE(ABORT,'receipt failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='receipt failed'):
        store.batch_change(PID, body, feedback_writer=feedback_writer)
    assert observed == [] and store.list(PID)['items'] == []
    with store.connection() as conn:
        conn.execute('DROP TRIGGER reject_receipt')

    saved = store.batch_change(PID, body, feedback_writer=feedback_writer)
    assert saved['shelf']['revision'] == 2
    assert store.batch_change(PID, body, feedback_writer=feedback_writer) == dict(saved, replayed=True)
    assert observed == [
        (PAPER, PID, 'project', ('read',), (PID,)),
        (PAPER, PID, 'read', ('read',), (PID,))]


def test_shelf_failure_leaves_replayable_project_feedback_once(setup):
    client, root = setup
    read(client)  # 建立隔离的 shelf 表，再在 shelf 写入处模拟失败。
    with sqlite3.connect(root / 'research_projects.db') as conn:
        conn.execute("CREATE TRIGGER reject_shelf BEFORE INSERT ON project_papers BEGIN SELECT RAISE(ABORT,'shelf failed'); END")
    assert change(client).status_code == 503
    assert feedback_rows(root) == [(PAPER, 'project', PID, 1, 'app', 'app')]
    assert read(client)['items'] == [] and read(client)['revision'] == 1
    with sqlite3.connect(root / 'research_projects.db') as conn:
        conn.execute('DROP TRIGGER reject_shelf')
    assert change(client).status_code == 200
    assert len(feedback_rows(root)) == 1
