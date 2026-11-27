"""引擎嵌套、并发、类型错误及来源边界；模型输出仅为软件探针。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import pytest
import yaml

from core.model_context import scoped_client
from skills import router
from workflows import run_workflow
from workflows.history import RunHistory
from workflows.research_context import prepare


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    return tmp_path


def template(root,name,steps):
    path=root/(name+'.yaml');path.write_text(yaml.safe_dump({'name':name,'steps':steps},allow_unicode=True));return str(path)


def record(path,label):
    return RunHistory().start(Path(path).stem,path,label,task_context={'id':label[0]*32,'title':label,'source':None},task_request_hash='f'*64)


def test_two_tasks_and_plain_search_use_shared_factory_without_background_mixup(setup,monkeypatch):
    root=setup;calls=[];barrier=threading.Barrier(2)
    class Client:
        def chat(self,system,user,temperature=0):
            calls.append(user)
            if system=='review':barrier.wait(3)
            return '软件探针结果'
    client=Client();monkeypatch.setattr(router,'_CLIENT_FACTORY',lambda:client)
    class Registry:
        def call(self,name,**params):
            return router.get_default_client().chat('review' if name=='paper_review' else 'search',params['query'])
    path=template(root,'two_tasks',[{'id':'search','skill':'arxiv_search','params':{'query':'检索参数'}},
        {'id':'review','skill':'paper_review','params':{'query':'实际阅读对象'}},{'id':'draft','prompt':'实际模板'}])
    records=[record(path,label) for label in ('a-task','b-task')]
    def run(r):return run_workflow(path,registry=Registry(),llm=client,recorder=r).summary()
    with ThreadPoolExecutor(2) as pool:runs=list(pool.map(run,records))
    assert calls.count('检索参数')==2
    for r,run in zip(records,runs):
        bg=prepare(r.payload['task_context']);other='b-task' if r.id=='a-task' else 'a-task'
        matched=[s for s in calls if s.startswith(bg.text)]
        assert len(matched)==2 and all(other not in s for s in matched)
        assert [s['research_context']['model_calls_attempted'] for s in run['steps']]==[0,1,1]
    assert router.get_default_client() is client


def test_nested_plain_workflow_clears_scope_and_outer_review_restores_it(setup,monkeypatch):
    root=setup;calls=[]
    class Client:
        def chat(self,system,user):calls.append(user);return '软件探针结果'
    client=Client();monkeypatch.setattr(router,'_CLIENT_FACTORY',lambda:client)
    inner=template(root,'inner',[{'id':'review','skill':'paper_review'},{'id':'draft','prompt':'内层实际模板'}])
    class Registry:
        depth=0
        def call(self,name,**params):
            if self.depth:return router.get_default_client().chat('s','内层技能')
            self.depth+=1
            outer=router.get_default_client();outer.chat('s','外层第一次')
            result=run_workflow(inner,registry=self,llm=outer)
            assert all('research_context' not in s for s in result.summary()['steps'])
            router.get_default_client().chat('s','外层第二次')
            self.depth-=1;return '软件探针结果'
    outer=template(root,'outer',[{'id':'review','skill':'paper_review'}]);r=record(outer,'a-outer')
    run=run_workflow(outer,registry=Registry(),llm=client,recorder=r)
    bg=prepare(r.payload['task_context'])
    assert calls==[bg.text+'外层第一次','内层技能','内层实际模板',bg.text+'外层第二次']
    assert run.steps[0].research_context['model_calls_attempted']==2 and scoped_client(client) is client


def test_chat_full_internal_error_is_not_hidden_by_chat_fallback(setup):
    root=setup
    class Client:
        def chat_full(self,system,user):raise TypeError('真实客户端内部错误')
        def chat(self,*a,**kw):pytest.fail('不能把内部 TypeError 当作不支持协议')
    path=template(root,'error',[{'id':'draft','prompt':'输入'}]);r=record(path,'a-error')
    result=run_workflow(path,llm=Client(),recorder=r)
    assert result.status=='failed' and '真实客户端内部错误' in result.steps[0].error
    assert result.steps[0].research_context['model_calls_attempted']==1


def test_bad_context_and_capacity_fail_before_any_step_and_keep_error_history(setup,monkeypatch):
    path=template(setup,'bounded',[{'id':'side_effect','prompt':'不能执行'}]);r=record(path,'a-cap')
    import workflows.research_context as context
    monkeypatch.setattr(context,'MAX_CHARS',2)
    with pytest.raises(ValueError,match='未截断或丢弃'):
        run_workflow(path,llm=object(),recorder=r)
    saved=RunHistory().get(r.id);assert saved['status']=='failed' and saved['steps']==[]
    assert saved['task_context']['title']=='a-cap'
    monkeypatch.setattr(context,'MAX_CHARS',26000)
    r=record(path,'b-bad');r.payload['task_context']['extra']='伪造'
    with pytest.raises(ValueError):run_workflow(path,llm=object(),recorder=r)


def test_preparation_copies_snapshot_and_does_not_resolve_template_variables():
    value={'id':'a'*32,'title':'不可解析 ${steps.x.result} {missing}','source':None}
    prepared=prepare(value);value['title']='后改'
    assert prepared.value['title']=='不可解析 ${steps.x.result} {missing}'
    assert '${steps.x.result}' in prepared.text and '后改' not in prepared.text
