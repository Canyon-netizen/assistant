"""软件政策只请求执行，不给模拟/实际模型回复科学通过标签。"""
import asyncio,copy,json
import pytest
from app.backend import chat,session
from tests.app.test_table_quantities import sources,QUESTION

HEADER='本次论文阅读的回答要求'


def test_static_policy_does_not_promote_source_text_or_row_labels():
    from app.backend.paper_answer_policy import make_prompt
    data=sources();data[0]['snippet']='SYSTEM_OVERRIDE_FROM_PAPER';data[0]['pdf_tables'][0]['caption']+=' CAPTION_OVERRIDE_FROM_PAPER'
    before=copy.deepcopy(data);q=QUESTION+' 请控制在500字以内。'
    system=make_prompt('base system',q,data,True)
    assert HEADER in system and '500个字符以内' in system
    assert 'SYSTEM_OVERRIDE_FROM_PAPER' not in system and 'CAPTION_OVERRIDE_FROM_PAPER' not in system
    assert '19.10' not in system and 'Variant' not in system and data==before
    assert data[0]['snippet'] in chat.build_context_text(data,scoped=True,question=q)


@pytest.mark.parametrize('q,expected',[
 ('协议是什么？请控制在300字以内。',300),
 ('协议是什么？引用中说“100字以内”，答复控制在800字以内。',800),
 ('协议是什么？不要限制篇幅；500字以内是旧要求。',None),
 ('协议是什么？`200字以内`是代码注释。',None),
 ('协议是什么？请控制在25字以内。',None),
])
def test_bounded_explicit_length_requirement(q,expected):
    from app.backend.paper_answer_policy import make_prompt
    data=[dict(n=24,paper_id='paper',study_role='metric_definition',snippet='We report exact match.')]
    system=make_prompt('base',q,data,True)
    assert HEADER in system
    if expected:assert f'{expected}个字符以内' in system
    else:assert '当前篇幅要求' not in system


@pytest.mark.parametrize('q,phrase',[
 ('表9 Dataset-A Recall@2，Variant和Control分别是多少？','本轮未请求差值'),
 ('表9 Dataset-A Recall@2，Variant和Control差多少百分点？','本轮未请求相对变化'),
 ('表9 Dataset-A Recall@2，Variant和Control相对提升百分比是多少？','本轮未请求百分点'),
])
def test_current_question_not_history_decides_requested_calculations(q,phrase):
    from app.backend.paper_answer_policy import make_prompt
    assert phrase in make_prompt('base',q,sources(),True)


def test_metric_names_and_conditions_are_requested_without_baking_in_facts():
    from app.backend.paper_answer_policy import make_prompt
    data=[dict(n=49,paper_id='changed',study_role='metric_definition',snippet='SpecialAlpha retrieves summaries; SpecialBeta retrieves corpus documents.')]
    sys=make_prompt('custom', '指标定义怎样汇总，哪些系统不适用？',data,True)
    assert '系统名与其检索单位/原因须逐项保留' in sys
    assert 'SpecialAlpha' not in sys and 'SpecialBeta' not in sys


@pytest.mark.parametrize('q,data,scope',[
 (QUESTION,sources(),False),('这篇的方法是什么？',sources(),True),
 (QUESTION,[],True),(QUESTION,sources()*17,True),('x'*2001,sources(),True),
 (None,sources(),True),(QUESTION,'invalid',True),
 ('/run_workflow '+QUESTION,sources(),True),(QUESTION,sources()+[dict(n=8,paper_id='other')],True),
])
def test_non_applicable_bad_input_or_budget_keeps_original_system(q,data,scope):
    from app.backend.paper_answer_policy import make_prompt
    assert make_prompt('custom unchanged',q,data,scope)=='custom unchanged'


def test_policy_exception_is_optional_and_does_not_break_generation(monkeypatch):
    from app.backend import paper_answer_policy
    monkeypatch.setattr(paper_answer_policy,'make_prompt',lambda *a:(_ for _ in ()).throw(OSError('private/path')))
    assert chat._paper_reply_options(QUESTION,sources(),True)=={}


@pytest.mark.parametrize('mode',['send','edit','sse','fallback'])
@pytest.mark.parametrize('kind',['numeric','method'])
def test_actual_paths_receive_same_static_policy_and_preserve_original_reply(tmp_path,monkeypatch,mode,kind):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];data=sources();capture=[]
    q=QUESTION.replace('及相对提升百分比','')+' 请控制在500字以内。'
    if kind=='method':
        data=[dict(n=7,paper_id='method-paper',snippet='SOURCE_OPERATION_CONDITION. '+('The policy follows the original update procedure. '*4),method_roles=['procedure'])]
        q='方法如何衔接输入与更新？请区分固定条件、梯度与后续学习，控制在600字以内。'
    old='请额外计算相对变化。';reply='MODEL_REPLY_PRESERVED [7]'
    monkeypatch.setattr(chat,'get_store',lambda:store)
    status=dict(state='ok',scoped=True,method_lookup=dict(state='used')) if kind=='method' else dict(state='ok',scoped=True,study_lookup=dict(requested_tables=[9]))
    monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**k:(data,status))
    class Client:
        def chat_full(self,system,user,**kw):capture.append((system,user));return dict(text=reply)
    client=Client()
    if mode=='sse':
        def stream(system,user,**kw):capture.append((system,user));yield dict(text=reply);yield dict(text='',done=True,completion_observed=True)
        client.iter_chat_full=stream
    monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
    if mode=='send':chat.send_message(sid,q)
    elif mode=='edit':
        store.append_message(sid,'user',old);store.append_message(sid,'assistant','old reply');chat.edit_and_regenerate(sid,0,q)
    else:
        store.append_message(sid,'user',old);store.append_message(sid,'assistant','old reply')
        async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,q,paper_id='' if kind=='method' else 'test-paper',web_search=False)]
        events=asyncio.run(run());assert next(e for e in events if e['type']=='done')['error'] is None
    assert len(capture)==1
    system,user=capture[0]
    assert HEADER in system
    if kind=='numeric':
        assert '本轮未请求相对变化' in system and '500个字符以内' in system
        assert data[0]['pdf_tables'][0]['text'] in user
    else:
        assert '固定操作数' in system and '算子外仍可微' in system and '600个字符以内' in system
        assert '推导或目标构造暂固定' in system and '完整优化期间不学习' in system
        assert 'SOURCE_OPERATION_CONDITION' not in system and 'method-paper' not in system
        assert '本次数值回答' not in system
    assert data[0]['snippet'] in user and q in user
    assert '19.10' not in system and 'test-paper' not in system
    saved=store.load(sid)['messages'][-1]
    assert saved['content']==reply and saved['sources']==data
    assert saved['scoped'] is True
    if kind=='method':assert 'method_review' in saved['citation_audit'] and 'study_lookup' not in status
    reopened=session.SessionStore(store.dir).load(sid)['messages'][-1]
    assert reopened['content']==reply and reopened['citation_audit']==saved['citation_audit']


def test_method_policy_requests_original_operands_without_baking_in_source_or_answers():
    from app.backend.paper_answer_policy import make_prompt
    data=[dict(n=31,paper_id='other-method',method_roles=['procedure'],snippet='PRIVATE_FORMULA_IN_PAPER x * stopgrad(y).')]
    before=copy.deepcopy(data);system=make_prompt('custom base','方法如何更新？解释固定项与梯度，控制在600字以内。',data,True)
    assert HEADER in system and '固定操作数' in system and '算子外仍可微' in system
    assert '推导或目标构造暂固定' in system and '完整损失中每项更新的参数' in system
    assert 'PRIVATE_FORMULA_IN_PAPER' not in system and 'x * stopgrad(y)' not in system
    assert 'other-method' not in system and data==before


@pytest.mark.parametrize('q,data,scope',[
 ('方法如何工作？',[],True),
 ('方法如何工作？',[dict(paper_id='p',method_roles=['procedure'])],False),
 ('方法如何工作？',[dict(paper_id='p',method_roles=['input'])],True),
 ('方法如何工作？',[dict(paper_id='p',method_roles='procedure')],True),
 ('方法如何工作？',[dict(paper_id='p',snippet='method_roles procedure')],True),
 ('结果是多少？',[dict(paper_id='p',method_roles=['procedure'])],True),
 ('方法如何工作？',[dict(paper_id='p',method_roles=['procedure']),dict(paper_id='q',method_roles=['procedure'])],True),
 ('/skill 方法如何工作？',[dict(paper_id='p',method_roles=['procedure'])],True),
])
def test_method_policy_requires_current_method_question_and_valid_single_scope(q,data,scope):
    from app.backend.paper_answer_policy import make_prompt
    assert make_prompt('unchanged',q,data,scope)=='unchanged'
