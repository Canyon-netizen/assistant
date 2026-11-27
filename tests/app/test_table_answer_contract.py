"""表格提纲与真实请求的可失败判据；不将模拟回答当理解评分。"""
import copy
import json
import pytest


def sources(n=7):
    return [dict(n=n, snippet='Table 9: raw source {braces}.', pdf_tables=[dict(
        table=9, page=13, state='coordinate_consistent', caption='Table 9: test conditions.',
        text='unaltered coordinate candidate', columns=[
            dict(id=1, headers=[dict(text='Dataset A'), dict(text='Recall@2')]),
            dict(id=2, headers=[dict(text='Dataset A'), dict(text='Recall@5')])],
        rows=[dict(label=dict(text=label), cells=[dict(column=1, text='17.2'),
                                                dict(column=2, text='21.3')])
              for label in ['Control Backbone-Z No-search', 'New Approach Backbone-Z Encoder-Y']])]),
        dict(n=12, snippet='17.2 21.3 adjacent numbers only')]


def outline(text):
    return json.loads(text.split('字段归属提纲：\n', 1)[1])


def test_dynamic_ownership_rows_and_hierarchy_without_splitting_or_mutation():
    from app.backend.table_answer_contract import build_table_answer_contract
    data=sources(); before=copy.deepcopy(data); result=build_table_answer_contract(data)
    item=outline(result)['pdf_candidate_owners'][0]
    assert item['source_n']==7 and item['pdf_page']==13 and item['table_number']==9
    assert item['columns'][1]['header_path']==['Dataset A','Recall@5']
    assert item['raw_left_labels']==['Control Backbone-Z No-search','New Approach Backbone-Z Encoder-Y']
    assert item['supplied_comparison_row_count']==2 and item['left_fields_separated'] is False
    assert item['semantic_verified'] is False and item['outside_footnotes']=='not_assessed'
    assert outline(result)['sources_without_pdf_candidate']==[12]
    assert data==before and '例如' in result and '相邻编号只能支持它自己的索引原文' in result
    renamed=sources(31);renamed[0]['pdf_tables'][0]['rows'][1]['label']['text']='Distinct Variant Model-Q Retriever-R'
    changed=outline(build_table_answer_contract(renamed))['pdf_candidate_owners'][0]
    assert changed['source_n']==31 and changed['raw_left_labels'][1]=='Distinct Variant Model-Q Retriever-R'


def test_scope_and_actual_model_request_preserve_original_fields(monkeypatch):
    from app.backend import chat
    data=sources(); before=copy.deepcopy(data)
    assert '字段归属提纲' not in chat.build_context_text(data, scoped=False)
    context=chat.build_context_text(data, scoped=True); captured={}
    class Client:
        def chat_full(self, system, user, **kwargs):
            captured['user']=user; return dict(text='fixture only')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    chat.generate_reply_full([dict(role='user',content='核对表9的比较行')], context_text=context,thinking=False)
    text=captured['user']
    assert '字段归属提纲' in text and '"source_n": 7' in text and '"pdf_page": 13' in text
    for source in data:
        assert source['snippet'] in text
        for table in source.get('pdf_tables',[]): assert table['text'] in text
    assert data==before and '数值比较问题只列所问方法与列' in text


@pytest.mark.parametrize('mutate', [
    lambda s:s.append(dict(n=7, snippet='duplicate')),
    lambda s:s[0].update(n=True),
    lambda s:s[0].update(pdf_tables='invalid'),
    lambda s:s[0]['pdf_tables'][0].update(state='ambiguous'),
    lambda s:s[0]['pdf_tables'][0].update(page=0),
    lambda s:s[0]['pdf_tables'][0]['columns'][1].update(id=1),
    lambda s:s[0]['pdf_tables'][0]['rows'][0]['cells'][0].update(column=8),
    lambda s:s[0]['pdf_tables'][0]['rows'][0]['label'].update(text=''),
    lambda s:s[0]['pdf_tables'][0].update(caption='x'*1601),
    lambda s:s[0]['pdf_tables'][0].update(rows=s[0]['pdf_tables'][0]['rows']*31),
    lambda s:s[0].update(pdf_tables=s[0]['pdf_tables']*3),
    lambda s:s.extend(dict(n=i, snippet='x') for i in range(40,56)),
])
def test_invalid_or_oversized_outline_is_unknown_without_partial_complete_list(mutate):
    from app.backend.table_answer_contract import build_table_answer_contract
    data=sources();mutate(data);result=build_table_answer_contract(data)
    assert '提纲受限' in result and '不能据此宣称比较行已完整列出' in result
    assert '字段归属提纲：' not in result


def test_total_outline_budget_and_no_candidate_fallback():
    from app.backend.table_answer_contract import build_table_answer_contract
    assert build_table_answer_contract([dict(n=1,snippet='only text')])==''
    data=sources();row=data[0]['pdf_tables'][0]['rows'][0]
    data[0]['pdf_tables'][0]['rows']=[dict(row,label=dict(text='x'*599)) for _ in range(30)]
    assert '提纲受限' in build_table_answer_contract(data)
    assert build_table_answer_contract(None)==''
