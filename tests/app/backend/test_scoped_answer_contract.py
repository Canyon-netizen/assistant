"""真实模型请求必须包含科研单位/方法约束；原文不改写，不塞预计算答案。"""
from app.backend import chat

def test_scoped_contract_reaches_real_generation_request_without_rewriting_evidence(monkeypatch):
 captured={}
 class FakeClient:
  model='test-model'
  def chat(self,system,user,**kwargs):captured.update(system=system,user=user);return 'fixture reply'
 monkeypatch.setattr(chat,'build_llm_client',lambda:(FakeClient(),''))
 raw='Metrics are 26.25 and 31.50. The encoder is held fixed. We normalize the incoming signal before matching.'
 context=chat.build_context_text([{'n':1,'title':'Different benchmark','snippet':raw}],scoped=True)
 reply,error,_=chat.generate_reply_full([{'role':'user','content':'Explain the method and changes in the metric.'}],context_text=context,thinking=False)
 assert error is None and reply=='fixture reply'
 prompt=captured['user'];assert raw in prompt
 assert '冻结或不改动' in prompt and '输入变换' in prompt
 assert '百分点' in prompt and '相对变化' in prompt and '基准为零' in prompt
 assert '排版不整齐' in prompt and '矛盾' in prompt
 assert '5.25' not in prompt and '20%' not in prompt,'不把预计算值作为原文或答案提示塞进模型'

def test_generic_or_empty_context_keeps_existing_scope_boundary():
 source=[{'n':1,'snippet':'A metric at the baseline is 26.25.'}]
 assert '冻结或不改动' not in chat.build_context_text(source)
 assert chat.build_context_text([],scoped=True)==''
