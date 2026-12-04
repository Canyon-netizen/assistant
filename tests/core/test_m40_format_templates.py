"""模板中心离线契约与渲染集成。"""
import pytest
from core import format_templates as ft


def test_defaults(tmp_path):
    templates = ft.list_templates(tmp_path)
    assert tuple(t['id'] for t in templates) == ft.TEMPLATE_IDS
    assert all(t['preset_id']=='standard' and not t['customized'] for t in templates)
    names = {t['id']: t['name'] for t in templates}
    assert names['daily_briefing'] == '每日工作简报'
    assert names['research_report'] == '日报 / 周报导出'
    assert names['group_meeting'] == '汇报材料包'
    assert names['paper_digest'] == '论文与资料解读'
    for t in templates:
        assert all(p['description'] for p in t['presets'])
    assert 'project_sync' in [p['id'] for p in ft.get_template('research_report', tmp_path)['presets']]
    assert 'academic_seminar' in [p['id'] for p in ft.get_template('group_meeting', tmp_path)['presets']]


@pytest.mark.parametrize('tid',ft.TEMPLATE_IDS)
def test_presets_and_reset(tmp_path,tid):
    default = ft.get_template(tid,tmp_path)
    for preset in default['presets']:
        result = ft.apply_preset(tid,preset['id'],data_dir=tmp_path)
        assert result['preset_id']==preset['id']
        assert result['customized'] == (preset['id']!='standard')
        assert ft.get_template(tid,tmp_path)==result
    assert ft.reset_template(tid,data_dir=tmp_path)==default


@pytest.mark.parametrize('tid',ft.TEMPLATE_IDS)
def test_persistence_and_preview(tmp_path,tid):
    sections = ft.get_template(tid,tmp_path)['sections']
    for s in sections:
        s['title'] = '自定义' + s['title']
        if not s['required']: s['enabled']=False
    sections.reverse()
    sections.insert(0,dict(key='experiment_log',title='实验记录',enabled=True,hint='核对实验基线'))
    saved = ft.update_template(tid,dict(sections=sections,style_instructions='保持简洁',footer_note='模板结语'),data_dir=tmp_path)
    assert ft.get_template(tid,tmp_path)==saved
    path = tmp_path/'format_templates.json'
    before = path.read_bytes()
    preview = ft.preview_template(tid,{'footer_note':'候选结语'},data_dir=tmp_path)
    assert '实验记录' in preview['markdown'] and '候选结语' in preview['markdown']
    assert '模板结语' not in preview['markdown']
    for section in sections:
        assert (section['title'] in preview['markdown']) == section['enabled']
    assert preview['markdown'].index('实验记录') < preview['markdown'].index(next(s['title'] for s in sections[1:] if s['enabled']))
    assert path.read_bytes()==before


@pytest.mark.parametrize('tid,key',[('daily_briefing','recommendations'),('paper_digest','reading_scope'),('github_issue','description')])
def test_required(tmp_path,tid,key):
    sections = ft.get_template(tid,tmp_path)['sections']
    with pytest.raises(ValueError,match='必选章节'):
        ft.update_template(tid,{'sections':[s for s in sections if s['key']!=key]},data_dir=tmp_path)
    for s in sections:
        if s['key']==key: s['enabled']=False
    with pytest.raises(ValueError,match='必选章节'):
        ft.validate_template_patch(tid,{'sections':sections})


@pytest.mark.parametrize('patch',[{'unknown':True},{'title_template':' '},{'sections':[dict(key='BAD',title='标题',enabled=True)]},{'sections':[dict(key='description',title='标题',enabled=1)]}])
def test_invalid(patch):
    with pytest.raises(ValueError): ft.validate_template_patch('github_issue',patch)
    with pytest.raises(KeyError): ft.validate_template_patch('unknown',{})


def test_briefing_renamed_recommendations(tmp_path):
    from core.briefing_format import format_fixed_local_briefing, build_briefing_system_prompt, extract_recommended_tasks
    sections = ft.get_template('daily_briefing',tmp_path)['sections']
    for s in sections:
        if s['key']=='recommendations': s['title']='今日必做三件事'
    sections.append(dict(key='experiment_log',title='实验记录',enabled=True,hint='核对实验基线'))
    ft.update_template('daily_briefing',{'sections':sections},data_dir=tmp_path)
    md = format_fixed_local_briefing({'projects':[{'title':'复现实验'}]},max_tasks=3,focus_prompt='',today_str='2026-12-04',data_dir=tmp_path,fallback_reason='模型响应超时')
    assert '今日必做三件事' in md and '实验记录' in md
    prompt = build_briefing_system_prompt(data_dir=tmp_path)
    assert '今日必做三件事' in prompt and '实验记录' in prompt
    tasks = extract_recommended_tasks(md,data_dir=tmp_path)
    assert [t['title'] for t in tasks]==['推进课题：复现实验']
    assert '模型响应超时' in md


def test_issue_redaction(tmp_path):
    from core.github_issues import format_issue_body
    ft.apply_preset('github_issue','feature_rfc',data_dir=tmp_path)
    ft.update_template('github_issue',{'footer_note':'token=supersecretvalue'},data_dir=tmp_path)
    body = format_issue_body('secret=veryprivatevalue',include_diagnostics=False,data_dir=tmp_path)
    assert '需求背景与目标' in body
    assert 'supersecretvalue' not in body and 'veryprivatevalue' not in body


def test_preview_no_files(tmp_path):
    ft.preview_template('daily_briefing',{'footer_note':'预览'},data_dir=tmp_path)
    assert list(tmp_path.iterdir())==[]


def test_controlled_placeholders():
    assert ft.substitute('{title} {unknown} {title.__class__}', {'title':'示例'}) == '示例 {unknown} {title.__class__}'


def test_slides_template(tmp_path, monkeypatch):
    from reading import group_meeting
    packets = []
    renderer = group_meeting.render_markdown
    def capture(packet, **kwargs):
        packets.append(packet)
        return renderer(packet, **kwargs)
    monkeypatch.setattr(group_meeting, 'render_markdown', capture)
    ft.apply_preset('group_meeting','lightning_talk',data_dir=tmp_path)
    ft.preview_template('group_meeting',data_dir=tmp_path)
    slides = group_meeting.render_slides_outline(packets[0],data_dir=tmp_path)
    assert slides.startswith('---\nmarp: true')
    assert '议程 · 10 分钟速讲' in slides and '待拍板决策' in slides
    assert '备忘笔记 · 供回查' not in slides
    ft.apply_preset('group_meeting','academic_seminar',data_dir=tmp_path)
    seminar = group_meeting.render_markdown(packets[0],data_dir=tmp_path)
    assert '实验复现与消融核对' in seminar and '讨论与课题启发' in seminar
