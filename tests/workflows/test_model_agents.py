"""实际生成边界；软件模型替身仅验证执行与拒绝无效结果。"""
import json
from pathlib import Path

import pytest
import yaml

from workflows import run_workflow
from workflows.agent_runner import run_agent
from workflows.history import RunHistory
from workflows.research_context import prepare

PROPOSALS = [dict(id='unique_a', title='软件方案甲', content='明确输入对象A，未验证实验'),
             dict(id='unique_b', title='软件方案乙', content='明确输入对象B，需人工核对')]
REVIEW = dict(score=4, confidence=.2, rationale='仅提供模型意见，需要独立验证')
TEMPLATE = Path(__file__).resolve().parents[2]/'workflows/templates/research_proposal.yaml'


class Client:
    def __init__(self, answer=None, **meta):
        self.answer, self.meta, self.calls = answer, meta, []

    def chat_full(self, system, user, **kwargs):
        self.calls.append(dict(system=system, user=user))
        value = self.answer if self.answer is not None else (PROPOSALS if '设计师' in system else REVIEW)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return dict(text=text, **self.meta)

    def chat(self, *a, **kw):
        pytest.fail('有 chat_full 时不能丢弃截断信号')


def test_real_output_bound_to_review_and_both_files_and_history_persist(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    source={'id':'a'*32,'title':'固定科研任务','source':None}
    record=RunHistory().start('research_proposal',str(TEMPLATE),'model-linked',
        task_context=source,task_request_hash='b'*64)
    llm=Client();run=run_workflow(str(TEMPLATE),{'question':'实际研究问题'},llm=llm,recorder=record)
    assert run.status=='ok' and len(llm.calls)==7
    assert run.step('design').result['proposals']==PROPOSALS
    assert run.step('design').result['generation']['model_calls_attempted']==1
    review=run.step('critique').result
    assert review['generation']['model_calls_attempted']==6
    assert review['coverage']==dict(expected=6,completed=6,personas=['novice','expert','reviewer'])
    assert {(r['proposal_id'],r['persona']) for r in review['feedback']}=={
        (p['id'],role) for p in PROPOSALS for role in ['novice','expert','reviewer']}
    for i,p in enumerate(PROPOSALS):
        for call in llm.calls[1+i*3:4+i*3]:
            assert p['content'] in call['user'] and PROPOSALS[1-i]['content'] not in call['user']
            assert '实际研究问题' in call['user']
    bg=prepare(source)
    for call in llm.calls:
        assert call['user'].startswith(bg.text) and call['user'].count(bg.text)==1
        assert '不能当作全文证据' in call['user']
    assert [s.research_context['model_calls_attempted'] for s in run.steps]==[1,6]
    for s in run.steps:
        text=Path(s.output_path).read_text()
        assert '同一个模型' in text and '未核对全文、实验' in text and '尚未选择、批准或执行' in text
    restored=RunHistory().get('model-linked')
    assert restored['steps']==run.summary()['steps'] and restored['task_context']==source
    assert len(llm.calls)==7


@pytest.mark.parametrize('value',[
    [], [PROPOSALS[0]], [PROPOSALS[0],PROPOSALS[0]],
    [{'id':'x','title':'空内容','content':''},PROPOSALS[1]],
    [{'title':'无编号','content':'无编号'},PROPOSALS[1]],
    [{'id':4,'title':'非文本编号','content':'x'},PROPOSALS[1]],
    ['不是对象',PROPOSALS[1]], '自由文本不能作为示例方案',
    '[{"id":"p1","id":"p2","title":"重复","content":"x"}]',
])
def test_invalid_design_not_replaced_or_partially_accepted(value):
    llm=Client(value)
    with pytest.raises(ValueError):run_agent('designer','实际请求',llm=llm)
    assert len(llm.calls)==1


@pytest.mark.parametrize('patch',[
    {'score':None},{'score':True},{'score':'8.5'},{'score':11},{'score':float('nan')},
    {'confidence':-1},{'confidence':True},{'rationale':''}, {'rationale':['不是文本']},
])
def test_invalid_feedback_never_becomes_zero_or_average(patch):
    llm=Client(dict(REVIEW,**patch))
    with pytest.raises(RuntimeError,match='已解析 0/6 条'):
        run_agent('feedback','评估',llm=llm,params={'proposals':PROPOSALS})
    assert len(llm.calls)==1


@pytest.mark.parametrize('value',[{'confidence':.2,'rationale':'没有实际评分'},
    {'score':4,'rationale':'没有实际置信度'}, '{"score":4,"score":8,"confidence":0.2,"rationale":"重复字段"}'])
def test_missing_or_duplicate_review_fields_fail(value):
    with pytest.raises(RuntimeError,match='反馈未完成'):
        run_agent('feedback','评估',llm=Client(value),params={'proposals':PROPOSALS})


@pytest.mark.parametrize('meta',[{'truncated':True},{'finish_reason':'length'},{'stop_reason':'max_tokens'}])
@pytest.mark.parametrize('name',['designer','feedback'])
def test_even_parseable_truncated_response_fails(name,meta):
    llm=Client(PROPOSALS if name=='designer' else REVIEW,**meta)
    with pytest.raises((ValueError,RuntimeError),match='截断'):
        run_agent(name,'明确任务',llm=llm,params={} if name=='designer' else {'proposals':PROPOSALS})
    assert len(llm.calls)==1


@pytest.mark.parametrize('name,params',[
    ('designer',{'n':True}),('designer',{'n':5}),('designer',{'steps':[]}),
    ('feedback',{}),('feedback',{'proposals':PROPOSALS,'personas':['expert','expert']}),
    ('feedback',{'proposals':PROPOSALS,'personas':['untrusted persona']}),
    ('feedback',{'proposals':'«未解析:steps.design.result»'}),
])
def test_invalid_inputs_make_no_model_call(name,params):
    llm=Client()
    with pytest.raises(ValueError):run_agent(name,'完整任务',llm=llm,params=params)
    assert llm.calls==[]


def test_no_model_marks_failed_and_blocks_downstream_without_fake_artifacts(tmp_path):
    run=run_workflow(str(TEMPLATE),{'question':'实际任务'},llm=None,outputs_dir=str(tmp_path))
    assert run.status=='failed' and run.step('design').result is None
    assert '需要可用模型' in run.step('design').error
    assert run.step('critique').status=='skipped' and not list(tmp_path.rglob('*.md'))


def test_declared_degraded_client_is_not_called_or_counted_as_real_attempt(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    from app.backend.workflows_api import _DegradableLLM
    class Degraded(_DegradableLLM):
        def chat(self,*a,**kw):pytest.fail('不能调用已知不可用替身来增加模型尝试计数')
    rec=RunHistory().start('research_proposal',str(TEMPLATE),'known-degraded',
        task_context={'id':'a'*32,'title':'完整任务','source':None},task_request_hash='b'*64)
    run=run_workflow(str(TEMPLATE),{'question':'完整研究问题'},llm=Degraded('软件验证：未配置模型'),recorder=rec)
    assert run.status=='failed' and '未配置模型' in run.step('design').error
    assert [s.research_context['model_calls_attempted'] for s in run.steps]==[0,0]
    assert run.step('design').research_context['state']=='not_used'


def test_failed_late_review_blocks_downstream_and_keeps_actual_attempts(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    spec=yaml.safe_load(TEMPLATE.read_text());spec['steps'].append({'id':'later','prompt':'不会执行','depends_on':['critique']})
    path=tmp_path/'research_proposal.yaml';path.write_text(yaml.safe_dump(spec,allow_unicode=True))
    class Late(Client):
        def chat_full(self,**kw):
            result=super().chat_full(**kw)
            if len(self.calls)==4:result['text']='{"rationale":"没有评分"}'
            return result
    llm=Late();rec=RunHistory().start('research_proposal',str(path),'late-failure',
        task_context={'id':'a'*32,'title':'受理时任务','source':None},task_request_hash='b'*64)
    run=run_workflow(str(path),{'question':'原问题'},llm=llm,recorder=rec)
    assert run.status=='failed' and len(llm.calls)==4
    assert '已解析 2/6 条' in run.step('critique').error and run.step('critique').result is None
    assert run.step('later').status=='skipped'
    assert [s.research_context['model_calls_attempted'] for s in run.steps]==[1,3,0]
    assert Path(run.step('design').output_path).is_file() and run.step('critique').output_path == ''


def test_plain_workflow_and_deterministic_agent_not_given_research_background(tmp_path):
    spec=yaml.safe_load(TEMPLATE.read_text());spec['steps'].append({'id':'rule','type':'agent','agent':'fact_checker','task':'https://arxiv.org/abs/1706.03762'})
    path=tmp_path/'research_proposal.yaml';path.write_text(yaml.safe_dump(spec,allow_unicode=True))
    llm=Client();run=run_workflow(str(path),{'question':'自己的实际问题'},llm=llm,outputs_dir='')
    assert run.status=='ok' and len(llm.calls)==7
    assert all('受理时关联' not in c['user'] for c in llm.calls)
    assert run.step('rule').research_context == {}


def test_chat_only_client_and_fenced_json_preserve_real_zero_score():
    class Old:
        def chat(self,system,user,**kw):return '```json\n'+json.dumps(dict(REVIEW,score=0,rationale='parse fail: 实验脚本解析器需要检查，这是模型意见'))+'\n```'
    out=run_agent('feedback','评估真实方案',llm=Old(),params={'proposals':[PROPOSALS[0]],'personas':['expert']})
    assert out['feedback'][0]['score']==0 and out['aggregated']['unique_a']['avg_score']==0


def test_agent_parser_cannot_replace_valid_model_feedback_with_default_zero(monkeypatch):
    from agents import Feedback
    from workflows import model_agents
    class BrokenParser:
        def __init__(self,client,personas):self.client=client;self.persona=personas[0]
        def run(self,ctx):
            self.client.chat(system='评审员',user='实际方案')
            return {'feedback':[Feedback(ctx['proposals'][0].id,self.persona,0,0,'parse fail: 包装器失败')]}
    monkeypatch.setattr(model_agents,'FeedbackAgent',BrokenParser)
    llm=Client()
    with pytest.raises(RuntimeError,match='实际模型 JSON 不一致'):
        run_agent('feedback','评估真实方案',llm=llm,params={'proposals':PROPOSALS,'personas':['expert']})
    assert len(llm.calls)==1
