"""请求原词、否定、尾项、字面保护和记录预算，不判回答正确性。"""
import pytest
from indexer import question_coverage as c


@pytest.mark.parametrize('query,expected',[
 ('输入如何处理？失效条件是什么？请区分作者方法与现实验证，逐项引用。',['输入如何处理？','失效条件是什么？','请区分作者方法与现实验证，逐项引用。']),
 ('How does it work? Please distinguish fixed variables from learned variables.',['How does it work?','Please distinguish fixed variables from learned variables.']),
 ('😀输入如何处理？ 最后，请逐项解释失效条件。',['😀输入如何处理？','最后，请逐项解释失效条件。']),
 ('输入如何处理？请不要假定新定义。',[]),
 ('输入如何处理？请用中文回答。',[]),
 ('输入如何处理？谢谢！',[]),
 ('输入如何处理？不确定性如何表示？控制在600字以内。',['输入如何处理？','不确定性如何表示？']),
])
def test_tail_content_requests_are_preserved_without_promoting_style_or_politeness(query,expected):
    assert c.explicit_questions(query)==expected
    for part in c.explicit_request_parts(query):
        assert query[slice(*part['span'])]==part['text']


@pytest.mark.parametrize('protected',[
 '“Why? Which?”','「为什么？怎么做？」','『为什么？』',r'"Why\" now?"',
 '`why?`','```text\nwhy?\n```','$x?y$',r'\(x?y\)',
 'https://example.org/?x=1&y=2', 'https://example.org/$x_y?q=1', '‘https://example.org/?x=1’', '“$x_? Why?”',
])
def test_literal_questions_do_not_steal_request_boundaries(protected):
    query='Read:\n'+protected+'\nHow does the method work? Please explain its limitations.'
    parts=c.explicit_request_parts(query)
    assert len(parts)==2 and parts[0]['text'].endswith('work?') and parts[1]['kind']=='trailing_request'
    assert [p['id'] for p in parts]==[1,2]
    assert all(query[slice(*p['span'])]==p['text'] for p in parts)


def test_short_explicit_questions_are_not_silently_discarded():
    assert c.explicit_questions('X？Y？请说明条件。')==['X？','Y？','请说明条件。']


@pytest.mark.parametrize('query',[None,False,123,'',('x'*6001)])
def test_non_text_and_over_budget_request_are_not_decomposed(query):
    assert c.explicit_request_parts(query)==[] and c.explicit_questions(query)==[]


def test_saved_parts_have_explicit_omission_count_and_no_source_or_answer_certification():
    query=' '.join('Question %d?'%i for i in range(20))+' Please distinguish phases.'
    questions=c.explicit_questions(query);details=c._request_details(query)
    assert len(questions)==21 and len(details['request_parts'])==16 and details['request_parts_omitted']==5
    assert details['answer_coverage_verified'] is False and details['request_text']==query


def test_early_returns_do_not_infer_a_multi_request_from_one_imperative():
    assert c.explicit_questions('请解释输入到输出的过程。')==[]
