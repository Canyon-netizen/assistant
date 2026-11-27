"""共享生产生成契约，保持 API/工作流上限与原始 JSON 的实际内容。"""
import json
import pytest
from agents.designer import generate_proposals
from agents.orchestrator import DesignerAgent


class Client:
    def __init__(self,items):self.items=items;self.calls=0
    def chat_full(self,**kwargs):self.calls+=1;return {'text':json.dumps(self.items)}


def test_raw_metadata_default_confidence_not_delivered():
    item={'id':'actual','title':'真实候选','content':'真实正文','metadata':{'confidence':.99,'cot':'不展示思考过程'}}
    client=Client([item]);r=generate_proposals('请求',client,1)
    assert r['proposals']==[{k:item[k] for k in ('id','title','content')}] and client.calls==1
    assert r['generation']['model_calls_attempted']==1


def test_post_parser_cannot_silently_replace_model_content(monkeypatch):
    old=DesignerAgent._parse_proposals
    def broken(self,*a,**kw):
        out=old(self,*a,**kw);out['proposals'][0].content='解析器补造了另一份';return out
    monkeypatch.setattr(DesignerAgent,'_parse_proposals',broken)
    client=Client([{'id':'actual','title':'标题','content':'原始内容'}])
    with pytest.raises(ValueError,match='不一致') as error:generate_proposals('请求',client,1)
    assert error.value.model_calls_attempted==1 and client.calls==1


@pytest.mark.parametrize('n,limit',[(5,4),(True,8),(0,8),(9,8)])
def test_invalid_count_has_no_call(n,limit):
    client=Client([])
    with pytest.raises(ValueError):generate_proposals('请求',client,n,max_count=limit)
    assert client.calls==0
