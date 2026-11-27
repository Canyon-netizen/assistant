import io,json
import pytest
from skills.router import LLMClient,_reasoning_fields


@pytest.mark.parametrize('stream',[False,True])
def test_known_cpp_sync_and_stream_send_same_budget_payload(monkeypatch,stream):
 sent=[]
 def response(request,**kw):
  body=json.loads(request.data);sent.append(body)
  raw=b'data: {"choices":[{"delta":{"content":"fixture"}}]}\n\ndata: [DONE]\n\n' if body.get('stream') else b'{"choices":[{"message":{"content":"fixture"},"finish_reason":"stop"}]}'
  return io.BytesIO(raw)
 monkeypatch.setattr('urllib.request.urlopen',response)
 c=LLMClient(base_url='http://fixture.test/v1',api_key='',model='fixture');c._runtime_provider='llama_cpp'
 args=dict(thinking=True,max_tokens=4096,reasoning_budget_tokens=1024)
 if stream:list(c.iter_chat_full('s','u',**args))
 else:c.chat_full('s','u',**args)
 assert len(sent)==1 and sent[0]['reasoning_budget_tokens']==1024 and sent[0]['max_tokens']==4096 and sent[0]['chat_template_kwargs']==dict(enable_thinking=True)


@pytest.mark.parametrize('provider,thinking',[('llama_cpp',False),('llama_cpp',None),('ollama',True),('openai',True),('',True)])
def test_budget_not_sent_to_off_default_or_other_protocol(provider,thinking):
 assert 'reasoning_budget_tokens' not in _reasoning_fields(provider,thinking,None,1024,4096)


def test_bad_cpp_budget_rejected_before_network(monkeypatch):
 c=LLMClient(base_url='http://fixture.test/v1',api_key='',model='fixture');c._runtime_provider='llama_cpp';monkeypatch.setattr('urllib.request.urlopen',lambda *a,**kw:pytest.fail('不得发出非法预算'))
 with pytest.raises(ValueError):c.chat_full('s','u',thinking=True,max_tokens=4096,reasoning_budget_tokens=4096)
