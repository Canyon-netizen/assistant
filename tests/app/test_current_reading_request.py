"""三条聊天路径传当前请求；主题补全、保存及历史保持原字。"""
import asyncio,copy,json
import pytest
from app.backend import chat,session

OLD='Which old task is first? Which old task is second? Which old task is third?'
CURRENT='它的工作流程如何组织？请解释其假设。'


@pytest.mark.parametrize('path',['sync','edit','stream'])
def test_chat_paths_keep_topic_query_and_deliver_current_request_separately(tmp_path,monkeypatch,path):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
    store.append_message(sid,'user',OLD);store.append_message(sid,'assistant','受控历史确认，不是论文事实。',sources=[dict(n=1,paper_id='fixture',chunk_id=1,snippet='Previous original evidence.')])
    monkeypatch.setattr(chat,'get_store',lambda:store)
    from app.backend import personal_memory,project_chat
    monkeypatch.setattr(personal_memory,'personal_context',lambda:('',{'state':'disabled'}))
    monkeypatch.setattr(project_chat,'project_context',lambda *a:('',{'state':'none'}))
    focus=dict(version=1,state='current',request_text=CURRENT,context_used=True,meaning_verified=False)
    sources=[dict(n=1,paper_id='fixture',chunk_id=1,snippet='Original method evidence.')]
    seen=[]
    def retrieve(query,*a,**kw):
        seen.append((query,kw));return copy.deepcopy(sources),dict(state='ok',scoped=True,request_focus=copy.deepcopy(focus))
    monkeypatch.setattr(chat,'retrieve_sources_detailed',retrieve)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:('受控回答',None,''))
    def stream(*a,**kw):yield dict(text='受控回答')
    monkeypatch.setattr(chat,'iter_reply_deltas',stream)
    if path=='sync':chat.send_message(sid,CURRENT)
    elif path=='edit':
        store.append_message(sid,'user','它的旧追问？');store.append_message(sid,'assistant','旧回复')
        chat.edit_and_regenerate(sid,2,CURRENT)
    else:
        async def run():
            events=[]
            async for raw in chat.stream_chat_response(sid,CURRENT,paper_id='fixture',web_search=False):events.append(json.loads(raw.decode()[6:]))
            return events
        events=asyncio.run(run())
        assert next(e for e in events if e['type']=='local_search_status')['request_focus']==focus
    assert len(seen)==1 and seen[0][0]==OLD+' '+CURRENT and seen[0][1]['current_request']==CURRENT
    if path=='stream':assert seen[0][1]['exclude_chunks']==[]
    saved=session.SessionStore(store.dir).load(sid)['messages'][-1]
    assert saved['content']=='受控回答' and saved['sources']==sources and saved['local_search']['request_focus']==focus


def test_independent_question_does_not_add_current_request_option():
    assert chat._current_request_options('独立问题','独立问题')=={}
    assert chat._current_request_options(' 它的条件呢？ ','旧主题 它的条件呢？')=={'current_request':'它的条件呢？'}


@pytest.mark.parametrize('query,expected',[
 (None,False),(False,False),(123,False),('继续',True),('继续读下一段',True),('请继续阅读。',True),('next section',True),('read on',True),
 ('继续解释这个公式',False),('请继续解释这个公式',False),('下一轮权重如何构造？',False),('它的实验怎么做？',False),
])
def test_only_explicit_reading_continuation_requests_fresh_chunks(query,expected):
    assert chat.wants_unseen_reading_chunks(query) is expected


def test_continue_stream_excludes_seen_originals(tmp_path,monkeypatch):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'user',OLD)
    store.append_message(sid,'assistant','旧内容',sources=[dict(paper_id='fixture',chunk_id=9)])
    monkeypatch.setattr(chat,'get_store',lambda:store);seen=[]
    def retrieve(query,*a,**kw):seen.append(kw);return [],dict(state='ok',scoped=True,scoped_exhausted=True)
    monkeypatch.setattr(chat,'retrieve_sources_detailed',retrieve)
    async def run():
        gen=chat.stream_chat_response(sid,'继续',paper_id='fixture',web_search=False)
        try:
            async for raw in gen:
                if json.loads(raw.decode()[6:]).get('type')=='local_search_status':break
        finally:await gen.aclose()
    asyncio.run(run());assert seen[0]['exclude_chunks']==[9]
