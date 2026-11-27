import pytest
from types import SimpleNamespace
from core.reasoning_budget import validate_budget
from core.generation_provenance import GenerationTrace,answer_model


@pytest.mark.parametrize('value',[True,False,-1,32768,1.5,'1024',{},[]])
def test_budget_type_and_range_are_not_coerced(value):
 with pytest.raises(ValueError):validate_budget(value)


@pytest.mark.parametrize('value,total',[(1024,None),(1024,True),(1024,0),(4096,4096),(4097,4096)])
def test_explicit_total_must_leave_answer_allowance(value,total):
 with pytest.raises(ValueError):validate_budget(value,total,require_total=True)


def test_request_budget_is_separate_from_observed_usage_and_keeps_cpp_placeholder_identity():
 assert validate_budget(None) is None and validate_budget(0,4096,require_total=True)==0
 t=GenerationTrace();i=t.start(SimpleNamespace(_runtime_provider='llama_cpp',api_key='llama_cpp',model='fixture',base_url='http://server.test/v1'));t.request_controls(i,1024,4096);t.observe(i,'fixture');t.finish(i,'complete');s=t.snapshot()
 assert s['attempts'][0]['provider']=='llama_cpp'
 assert s['requested_controls']==[dict(attempt=0,reasoning_budget_tokens=1024,max_tokens=4096,execution_verified=False)]
 assert answer_model(s)[1]!='invalid'
 s['requested_controls'][0]['reasoning_budget_tokens']=99;assert t.snapshot()['requested_controls'][0]['reasoning_budget_tokens']==1024
