"""原值、统计声明与算术的可失败判据，不将模拟回复当理解成绩。"""
import copy
from decimal import getcontext
import pytest

QUESTION='表 9 中 Dataset-A 的 Recall@2，Variant 与 Control 分别是多少？差多少百分点及相对提升百分比？'


def sources():
    return [dict(n=7, paper_id='test-paper', snippet='provided excerpt {literal}', pdf_tables=[dict(
        table=9, page=13, state='coordinate_consistent',
        caption='Table 9: Recall@2 (R@2) and Recall@5 (R@5). The values represent the means and standard deviations over samples.',
        text='unaltered machine table', columns=[
            dict(id=1,headers=[dict(text='Dataset-A'),dict(text='R@2 ↑')]),
            dict(id=2,headers=[dict(text='Dataset-A'),dict(text='R@5 ↑')])],
        rows=[dict(label=dict(text=label),cells=[dict(column=1,text=a),dict(column=2,text=b)])
              for label,a,b in [('Control Encoder-Z','17.20±.40','28.1±.31'),
                               ('Variant Encoder-Z','19.10±.25','33.7±.62')]])])]


def test_literal_selection_decimal_math_and_raw_offsets_survive_dynamic_inputs():
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    data=sources();before=copy.deepcopy(data);report=quantity_notes(data,QUESTION)
    assert report['state']=='used' and report['source_n']==7 and report['page']==13
    assert report['row_labels']==['Variant Encoder-Z','Control Encoder-Z']
    assert report['entries'][0]['raw_difference']=='1.9'
    assert report['entries'][0]['relative_to_right_percent']=='11.05'
    assert report['entries'][0]['left']['raw']=='19.10±.25'
    assert report['entries'][0]['right']['spread']=='.40'
    caption=data[0]['pdf_tables'][0]['caption'];d=report['statistics_declaration']
    assert caption[slice(*d['caption_span'])]==d['raw']
    assert report['entries'][0]['unit_state']=='not_explicit_in_selected_headers_or_cells'
    notes=format_quantity_notes(report)
    assert '若按题意假设' in notes and '19.10±.25' in notes and '[7] PDF第13页' in notes
    assert '不是标准误或置信区间' in notes and data==before
    data[0]['n']=24;data[0]['pdf_tables'][0]['rows'][1]['cells'][0]['text']='20.30±.18'
    changed=quantity_notes(data,QUESTION)
    assert changed['source_n']==24 and changed['entries'][0]['raw_difference']=='3.1'
    assert changed['entries'][0]['relative_to_right_percent']=='18.02'


def test_explicit_percent_marker_zero_baseline_and_decimal_context():
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    data=sources();table=data[0]['pdf_tables'][0];table['columns'][0]['headers'][-1]['text']='R@2 (%)'
    report=quantity_notes(data,QUESTION)
    assert report['entries'][0]['unit_state']=='explicit_percent_marker'
    assert '百分点差=1.9' in format_quantity_notes(report)
    table['rows'][0]['cells'][0]['text']='0±.40'
    entry=quantity_notes(data,QUESTION)['entries'][0]
    assert entry['relative_to_right_percent'] is None and entry['raw_difference']=='19.1'
    assert '基准中心值为零，未定义' in format_quantity_notes(quantity_notes(data,QUESTION))
    previous=getcontext().prec
    try:
        getcontext().prec=2
        assert quantity_notes(sources(),QUESTION)['entries'][0]['raw_difference']=='1.9'
        assert quantity_notes(sources(),QUESTION)['entries'][0]['relative_to_right_percent']=='11.05'
    finally:getcontext().prec=previous


def test_unit_claim_in_caption_does_not_turn_relative_percent_into_raw_unit():
    from app.backend.table_quantities import quantity_notes
    data=sources();data[0]['pdf_tables'][0]['caption']+=' Variant improves by 11.05%.'
    assert quantity_notes(data,QUESTION)['entries'][0]['unit_state']=='not_explicit_in_selected_headers_or_cells'
    table=data[0]['pdf_tables'][0]
    for row in table['rows']:row['cells'][0]['text']+='%'
    assert quantity_notes(data,QUESTION)['entries'][0]['unit_state']=='explicit_percent_marker'


@pytest.mark.parametrize('caption', [
    'Table 9: Recall@2 (R@2). Means and standard errors.',
    'Table 9: Recall@2 (R@2). We do not state that the values represent the means and standard deviations.',
    'Table 9: Recall@2 (R@2). Confidence intervals.',
])
def test_plusminus_meaning_is_not_guessed_or_negative_declaration_accepted(caption):
    from app.backend.table_quantities import quantity_notes
    data=sources();data[0]['pdf_tables'][0]['caption']=caption
    report=quantity_notes(data,QUESTION)
    assert report['state']=='used' and report['statistics_declaration'] is None
    assert report['entries'][0]['left']['spread']=='.25'


def test_only_requested_computations_and_explicit_row_order():
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    q=QUESTION.replace('及相对提升百分比','；不要把相对百分比当成百分点')
    report=quantity_notes(sources(),q);assert not report['relative_requested']
    assert '相对变化=11.05%' not in format_quantity_notes(report)
    q=QUESTION.replace('Variant 与 Control','Control 与 Variant')
    assert quantity_notes(sources(),q)['entries'][0]['raw_difference']=='-1.9'
    only=QUESTION.split('？')[0]+'？'
    report=quantity_notes(sources(),only)
    assert not report['difference_requested'] and '原中心值差=' not in format_quantity_notes(report)


@pytest.mark.parametrize('mutate,q', [
    (lambda s:None,QUESTION.replace('Dataset-A','Unknown-Dataset')),
    (lambda s:None,QUESTION+' 表 10'),
    (lambda s:s[0]['pdf_tables'][0]['rows'].append(copy.deepcopy(s[0]['pdf_tables'][0]['rows'][0])),QUESTION),
    (lambda s:s[0]['pdf_tables'][0]['rows'][1]['label'].update(text='Control Other'),QUESTION),
    (lambda s:s.append(copy.deepcopy(s[0])),QUESTION),
    (lambda s:s[0].update(paper_id=''),QUESTION),
    (lambda s:s[0]['pdf_tables'][0]['rows'][1]['cells'][0].update(text='—'),QUESTION),
    (lambda s:s[0]['pdf_tables'][0]['rows'][1]['cells'][0].update(text='1/3'),QUESTION),
    (lambda s:s[0]['pdf_tables'][0]['rows'][1]['cells'][0].update(text='3±-.2'),QUESTION),
    (lambda s:s[0]['pdf_tables'][0]['rows'][1]['cells'][0].update(text='1e999'),QUESTION),
    (lambda s:s[0]['pdf_tables'][0]['rows'][1]['cells'][0].update(text='20.1%'),QUESTION),
    (lambda s:None,QUESTION+'x'*1001),
    (lambda s:None,QUESTION+' 不要计算差值'),
])
def test_ambiguous_unreadable_or_over_budget_comparison_remains_unknown(mutate,q):
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    data=sources();mutate(data);report=quantity_notes(data,q)
    assert report['state']=='unknown' and report['entries']==[]
    assert '计算依据受限' in format_quantity_notes(report)


def test_non_numeric_question_unscoped_and_raw_template_fields_are_preserved():
    from app.backend import chat
    from app.backend.table_quantities import quantity_notes
    data=sources()
    assert quantity_notes(data,'表9 的标题和比较方法行是什么？')['state']=='not_applicable'
    assert '本轮框架计算依据' not in chat.build_context_text(data,question=QUESTION,scoped=False)
    context=chat.build_context_text(data,question=QUESTION,scoped=True)
    assert '本轮框架计算依据' in context and data[0]['snippet'] in context
    assert data[0]['pdf_tables'][0]['text'] in context and '原中心值差=1.9' in context


@pytest.mark.parametrize('mode',['send','edit','sse'])
def test_actual_generation_pipeline_receives_current_question_quantity_notes(tmp_path,monkeypatch,mode):
    import asyncio,json
    from app.backend import chat
    from app.backend.session import SessionStore
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];data=sources();captured=[]
    monkeypatch.setattr(chat,'get_store',lambda:store)
    monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**k:(data,dict(state='ok',scoped=True,study_lookup=dict(requested_tables=[9]))))
    class Client:
        def chat_full(self,system,user,**kwargs):captured.append(user);return dict(text='fixture response, not a scientific answer')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    if mode=='send':result=chat.send_message(sid,QUESTION)
    elif mode=='edit':
        store.append_message(sid,'user','earlier nonnumeric question');result=chat.edit_and_regenerate(sid,0,QUESTION)
    else:
        def stream(*a,**kw):captured.append(kw['context_text']);yield dict(text='fixture response')
        monkeypatch.setattr(chat,'iter_reply_deltas',stream)
        async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,QUESTION,paper_id='test-paper',web_search=False)]
        result=asyncio.run(run());assert next(e for e in result if e['type']=='done')['error'] is None
    assert captured and '本轮框架计算依据' in captured[-1] and '19.10±.25' in captured[-1]
    assert '原中心值差=1.9' in captured[-1]
    assert '不扩展未经请求的0到1' in captured[-1] and '指标标度不明确就说明假设' not in captured[-1]
    saved=store.load(sid)['messages'][-1]
    assert saved['sources']==data and saved['content'].startswith('fixture response')
    quantities=saved['citation_audit']['table_quantities']
    assert quantities['state']=='used' and quantities['entries'][0]['left']['raw']=='19.10±.25'
    assert quantities['percentage_points_requested'] is True
    assert SessionStore(store.dir).load(sid)['messages'][-1]['citation_audit']['table_quantities']==quantities


def test_conflicting_caption_alias_does_not_pick_last_meaning():
    from app.backend.table_quantities import quantity_notes
    data=sources();table=data[0]['pdf_tables'][0]
    table['caption']='Table 9: OtherMetric (R@2). '+table['caption']
    assert quantity_notes(data,QUESTION)['state']=='unknown'


def test_stopped_reply_keeps_independent_calculation_and_original_text(tmp_path):
    import asyncio
    from app.backend import chat
    from app.backend.session import SessionStore
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'user',QUESTION)
    text='partial model reply [7]'
    async def run():
        chat._save_stopped_reply(store,sid,[text],[],sources(),'test-paper',[],question=QUESTION)
        await asyncio.gather(*list(chat._INTERRUPTED_SAVES))
    asyncio.run(run());msg=store.load(sid)['messages'][-1]
    assert msg['content']==text and msg['generation_status']=='stopped'
    assert msg['citation_audit']['table_quantities']['state']=='used'
    assert msg['citation_audit']['table_quantities']['entries'][0]['raw_difference']=='1.9'


def test_quantity_report_exception_does_not_destroy_source_report(monkeypatch):
    from app.backend import citation_audit,table_quantities
    monkeypatch.setattr(table_quantities,'quantity_notes',lambda *a:(_ for _ in ()).throw(OSError('private/path')))
    report=citation_audit.audit_for_reply('text [7]',sources(),question=QUESTION)
    assert report['status']=='resolved' and report['table_quantities']['state']=='unknown'
    assert 'private/path' not in str(report['table_quantities'])


def test_failed_generation_still_saves_calculation_without_fabricating_answer(tmp_path,monkeypatch):
    from app.backend import chat
    from app.backend.session import SessionStore
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**k:(sources(),dict(state='ok',scoped=True,study_lookup=dict(requested_tables=[9]))))
    class Client:
        def chat_full(self,*a,**k):raise OSError('controlled failure')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    result=chat.send_message(sid,QUESTION);saved=store.load(sid)['messages'][-1]
    assert result['error'] and saved['content']==chat.FAILED_TEXT
    assert saved['citation_audit']['table_quantities']['state']=='used'
    assert saved['citation_audit']['table_quantities']['entries'][0]['left']['raw']=='19.10±.25'


@pytest.mark.parametrize('tail,points,relative,difference', [
 ('分别是多少？',False,False,False),
 ('原数值差是多少？',False,False,True),
 ('相对提升百分比是多少？',False,True,True),
 ('差多少个百分点？',True,False,True),
])
def test_percentage_point_condition_is_only_for_the_actual_request(tail,points,relative,difference):
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    data=sources();q='表9 Dataset-A Recall@2，Variant与Control'+tail
    before=copy.deepcopy(data);r=quantity_notes(data,q)
    assert r['state']=='used' and r['percentage_points_requested'] is points
    assert r['relative_requested'] is relative and r['difference_requested'] is difference
    assert r['entries'][0]['raw_difference']=='1.9'
    text=format_quantity_notes(r)
    assert ('若按题意假设' in text) is points
    assert ('原中心值差=' in text) is difference
    assert '不追加未请求的0到1换算分支' in text
    assert data==before and '19.10±.25' in text


def test_forbidden_point_explanation_does_not_reappear_in_relative_answer():
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    q='表9 Dataset-A Recall@2，Variant与Control的相对提升百分比是多少？不要解释百分点。'
    r=quantity_notes(sources(),q);text=format_quantity_notes(r)
    assert r['relative_requested'] and not r['percentage_points_requested']
    assert '相对变化=11.05%' in text and '若按题意假设' not in text
    data=sources();data[0]['pdf_tables'][0]['columns'][0]['headers'][-1]['text']='R@2 (%)'
    text=format_quantity_notes(quantity_notes(data,q))
    assert '百分点差=' not in text and '相对变化=11.05%' in text


@pytest.mark.parametrize('a,b,delta',[('0.12±.01','0.10±.02','0.02'),('71.4±.30','63.1±.27','8.3')])
def test_scale_is_not_inferred_from_numeric_range_or_ratio_definition(a,b,delta):
    from app.backend import chat
    from app.backend.table_quantities import quantity_notes
    data=sources();table=data[0]['pdf_tables'][0]
    table['rows'][1]['cells'][0]['text']=a;table['rows'][0]['cells'][0]['text']=b
    data.append(dict(n=8,paper_id='test-paper',study_role='metric_definition',snippet='Recall is a ratio of retrieved gold items to all gold items.'))
    r=quantity_notes(data,QUESTION)
    assert r['entries'][0]['unit_state']=='not_explicit_in_selected_headers_or_cells'
    assert r['entries'][0]['raw_difference']==delta
    text=chat.build_context_text(data,scoped=True,question=QUESTION)
    assert a in text and b in text and f'原中心值差={delta}' in text
    assert '指标比例定义与表格显示标度分别核对' in text
    assert '指标标度不明确就说明假设' not in text
    assert '这是假设口径，不是论文显示声明' in text


def test_only_numeric_or_metric_context_replaces_ambiguous_general_guidance():
    from app.backend import chat
    data=sources();before=copy.deepcopy(data)
    ordinary=chat.build_context_text(data,scoped=True,question='表9的比较方法行是什么？')
    assert chat._RAG_NUMERIC_GUIDANCE in ordinary and '不扩展未经请求的0到1' not in ordinary
    metric=dict(n=24,paper_id='test-paper',study_role='metric_definition',snippet='We report exact match on a fixed evaluation split.')
    context=chat.build_context_text([metric],scoped=True,question='Accuracy协议是什么？')
    assert metric['snippet'] in context and '不扩展未经请求的0到1' in context
    assert chat._RAG_NUMERIC_GUIDANCE not in context and data==before
    general=chat.build_context_text([metric],scoped=False,question='Accuracy协议是什么？')
    assert '不扩展未经请求的0到1' not in general


def test_invalid_numeric_source_has_restricted_guidance_without_calculated_values():
    from app.backend import chat
    data=sources();data[0]['pdf_tables'][0]['rows'][1]['cells'][0]['text']='ambiguous 19.1/21.2'
    text=chat.build_context_text(data,scoped=True,question=QUESTION)
    assert '本轮数值计算依据受限' in text and '不扩展未经请求的0到1' in text
    assert '原中心值差=' not in text and '指标标度不明确就说明假设' not in text


def test_numeric_answer_plan_keeps_actual_raw_values_and_one_unit_boundary():
    from app.backend.table_quantities import quantity_notes,format_quantity_notes
    data=sources();before=copy.deepcopy(data);r=quantity_notes(data,QUESTION)
    plan=format_quantity_notes(r).split('本轮数值作答提纲',1)[1]
    assert 'Variant=19.10±.25，Control=17.20±.40' in plan
    assert '[7] PDF第13页，表9，列C1' in plan
    assert '19.10−17.20=1.9' in plan and '结果11.05%' in plan
    assert plan.count('单位依据：')==1 and '0到1' not in plan and '0.019' not in plan
    assert '非作者显示声明' in plan and data==before
    data[0]['pdf_tables'][0]['rows'][1]['cells'][0]['text']='20.30±.18'
    data[0]['n']=24
    plan=format_quantity_notes(quantity_notes(data,QUESTION)).split('本轮数值作答提纲',1)[1]
    assert 'Variant=20.30±.18' in plan and '[24] PDF第13页' in plan and '=3.1' in plan


def test_user_requested_display_transformation_remains_in_actual_request(monkeypatch):
    from app.backend import chat
    question='表9 Dataset-A Recall@2，Variant与Control的原数值差是多少？另将原数值除以100作为我指定的展示，不能当作作者单位。'
    captured={}
    class Client:
        def chat_full(self,system,user,**kwargs):captured.update(system=system,user=user);return dict(text='request capture only')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    context=chat.build_context_text(sources(),scoped=True,question=question)
    chat.generate_reply_full([dict(role='user',content=question)],context_text=context)
    assert question in captured['user'] and '用户指定计算，不冒充原表显示约定' in captured['user']
    assert '19.10±.25' in captured['user'] and '原数值差：19.10−17.20=1.9' in captured['user']
