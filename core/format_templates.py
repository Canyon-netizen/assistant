"""格式模板的持久化、校验与真实渲染预览。"""
from copy import deepcopy
import json
import re

from core.quota_command_center import _data_dir, _file_lock, _now
from core.file_io import atomic_json_write

TEMPLATE_IDS = ('daily_briefing', 'research_report', 'group_meeting', 'paper_digest', 'github_issue')
_DEFINITIONS = {
'daily_briefing': ('每日科研简报', '# 每日科研简报 · {date}', '暂无记录', [('progress','一、昨日 / 近期进展'), ('blockers','二、当前阻塞与风险'), ('confirmed_todos','三、已确认待办'), ('recommendations','四、今日推荐事项（AI 建议，待你确认）'), ('reads_and_clues','五、今日必读与线索')], ['recommendations']),
'research_report': ('科研日报 / 周报导出', '# 科研{kind_label} · {period_start} 至 {period_end}', '没有已记录活动。', [('overview','概览与范围'),('warnings','完整性提示'),('events','已记录活动'),('comparison','与上一完整周比较')], ['events']),
'group_meeting': ('组会汇报包', '# {title}', '当前材料未定位到可引用要点。', [('agenda','议程 · 25 分钟'),('problem_and_method','问题与方法'),('core_results','核心结果'),('discussion','讨论与课题启发'),('notes','已保存笔记 · 供备课回查'),('action_items','总结与行动项'),('verification_scope','核实范围')], ['problem_and_method','core_results','verification_scope']),
'paper_digest': ('论文解读导出', '# 论文解读：{title}', '本次摘录未覆盖', [('reading_scope','阅读范围'),('tldr','一句话'),('problem','研究问题'),('method','方法'),('findings','关键发现'),('contributions','贡献'),('limitations','局限'),('reusable','可复用点'),('open_questions','开放问题'),('reading_note','模型自述的阅读注意')], ['reading_scope']),
'github_issue': ('GitHub Issue 反馈', '{title}', '无', [('description','问题描述'),('steps_to_reproduce','复现步骤'),('expected_behavior','期望行为'),('diagnostics','环境诊断信息（已脱敏）')], ['description']),
}
_PRESETS = {
'daily_briefing': [('standard','标准 5 节版'),('compact_action','极简行动版'),('experiment_review','实验复盘版')],
'research_report': [('standard','标准归档版'),('advisor_sync','导师同步版')],
'group_meeting': [('standard','标准 25 分钟讲稿'),('lightning_talk','10 分钟快讲版')],
'paper_digest': [('standard','完整精读卡'),('quick_tldr','速读摘要卡')],
'github_issue': [('standard','标准缺陷模板'),('feature_rfc','功能提案版')],
}


def _default(template_id):
    if template_id not in TEMPLATE_IDS:
        raise KeyError(template_id)
    name, title, empty, sections, required = _DEFINITIONS[template_id]
    result = dict(id=template_id, name=name, description='用于' + name + '的固定结构模板', preset_id='standard', customized=False, updated_at=None, title_template=title, empty_placeholder=empty, sections=[dict(key=k,title=t,enabled=True,required=k in required,custom=False,hint='') for k,t in sections], style_instructions='', footer_note='', presets=[dict(id=k,label=t,description=t) for k,t in _PRESETS[template_id]])
    if template_id == 'daily_briefing':
        result['description'] = '用于定时简报、桌面端生成与飞书简报的固定结构模板'
        for section, hint in zip(result['sections'], ['仅写有记录的进展或讨论产出','未解决的阻塞、逾期或待确认事项','来自本机待办列表中已确认的未完成事项','只提出已确认待办之外的新增建议、拆解步骤或后续跟进','高相关论文与活跃课题线索']):
            section['hint'] = hint
    return result


def validate_template_patch(template_id: str, patch: dict) -> dict:
    defaults = _default(template_id)
    limits = dict(title_template=(1,200),empty_placeholder=(1,60),style_instructions=(0,1000),footer_note=(0,500))
    if not isinstance(patch, dict) or set(patch) - (set(limits) | {'sections','preset_id'}):
        raise ValueError('未知模板字段')
    result = deepcopy(patch)
    def string(value, lo, hi):
        if not isinstance(value,str) or not lo <= len(value) <= hi or (lo and not value.strip()):
            raise ValueError('文本长度或类型无效')
    for key, bounds in limits.items():
        if key in patch:
            string(patch[key], *bounds)
    if 'preset_id' in patch and patch['preset_id'] not in [p['id'] for p in defaults['presets']]:
        raise ValueError('未知预设')
    if 'sections' in patch:
        sections = patch['sections']
        if not isinstance(sections,list) or not 1 <= len(sections) <= 15:
            raise ValueError('章节数量无效')
        builtins = {s['key']:s for s in defaults['sections']}
        seen = set()
        normalized = []
        for s in sections:
            if not isinstance(s,dict) or set(s) - {'key','title','enabled','hint','custom','required'}:
                raise ValueError('章节字段无效')
            key = s.get('key')
            if not isinstance(key,str) or not re.fullmatch('[a-z][a-z0-9_]{0,39}',key) or key in seen:
                raise ValueError('章节 key 无效或重复')
            string(s.get('title'),1,80)
            string(s.get('hint',''),0,200)
            if type(s.get('enabled')) is not bool or ('custom' in s and type(s['custom']) is not bool):
                raise ValueError('章节开关必须是 bool')
            seen.add(key)
            normalized.append(dict(key=key,title=s['title'],enabled=s['enabled'],hint=s.get('hint',''),required=builtins.get(key,{}).get('required',False),custom=key not in builtins))
        for key,s in builtins.items():
            if s['required'] and not any(v['key']==key and v['enabled'] for v in normalized):
                raise ValueError('必选章节不可删除或停用：' + key)
        result['sections'] = normalized
    return result


def _read(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value,dict) else {}
    except (OSError, ValueError):
        return {}


def get_template(template_id: str, data_dir=None) -> dict:
    result = _default(template_id)
    path = _data_dir(data_dir) / 'format_templates.json'
    if not path.exists():
        return result
    with _file_lock(path.with_suffix('.lock')):
        saved = _read(path).get(template_id)
    if isinstance(saved,dict):
        fields = {k:v for k,v in saved.items() if k in {'title_template','empty_placeholder','sections','style_instructions','footer_note','preset_id'}}
        try:
            result.update(validate_template_patch(template_id,fields))
            result.update(customized=saved.get('customized',True),updated_at=saved.get('updated_at'))
        except ValueError:
            pass
    return result


def list_templates(data_dir=None) -> list[dict]:
    return [get_template(k,data_dir) for k in TEMPLATE_IDS]


def _save(template_id, patch, data_dir, *, replace=False):
    path = _data_dir(data_dir) / 'format_templates.json'
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        value = _default(template_id)
        if not replace:
            value.update(state.get(template_id,{}))
        value.update(patch, updated_at=_now().isoformat())
        state[template_id] = value
        atomic_json_write(path,state)
    return deepcopy(value)


def update_template(template_id: str, patch: dict, *, data_dir=None) -> dict:
    return _save(template_id,dict(validate_template_patch(template_id,patch),customized=True),data_dir)


def reset_template(template_id: str, *, data_dir=None) -> dict:
    result = _default(template_id)
    path = _data_dir(data_dir) / 'format_templates.json'
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        state.pop(template_id,None)
        atomic_json_write(path,state)
    return result


def _build_preset_template(template_id: str, preset_id: str) -> dict:
    tpl = _default(template_id)
    if preset_id not in [p['id'] for p in tpl['presets']]:
        raise ValueError('未知预设：' + str(preset_id))
    if preset_id == 'standard':
        return tpl
    for s in tpl['sections']:
        k = s['key']
        if preset_id == 'compact_action': s['enabled'] = k in ('progress','confirmed_todos','recommendations')
        if preset_id == 'quick_tldr': s['enabled'] = k in ('reading_scope','tldr','method','findings','reusable')
        if preset_id == 'advisor_sync':
            if k == 'warnings': s['enabled'] = False
            if k == 'events': s['title'] = '核心科研活动与产出'
        if preset_id == 'lightning_talk':
            if k == 'agenda': s['title'] = '议程 · 10 分钟速讲'
            if k == 'notes': s['enabled'] = False
        if preset_id == 'feature_rfc': s['title'] = dict(description='需求背景与目标',steps_to_reproduce='典型使用场景',expected_behavior='期望效果与验收标准',diagnostics='环境诊断信息（已脱敏）')[k]
    if preset_id == 'advisor_sync':
        tpl.update(title_template='# 科研进展汇报（{kind_label}）· {period_start} 至 {period_end}',footer_note='以上汇报基于已记录活动，供导师同步与后续讨论。')
    if preset_id in ('lightning_talk','experiment_review'):
        tpl['sections'].append(dict(key='decisions' if preset_id=='lightning_talk' else 'experiment_metrics',title='待拍板决策' if preset_id=='lightning_talk' else '实验指标与结论核对',enabled=True,required=False,custom=True,hint='核对基线、消融与复现检查' if preset_id=='experiment_review' else ''))
    tpl.update(preset_id=preset_id,customized=True)
    return tpl


def apply_preset(template_id: str, preset_id: str, *, data_dir=None) -> dict:
    tpl = _build_preset_template(template_id, preset_id)
    if preset_id == 'standard':
        return reset_template(template_id,data_dir=data_dir)
    return _save(template_id,tpl,data_dir,replace=True)


def substitute(text, values):
    """仅替换已知占位符，保留用户的其他花括号。"""
    return re.sub(r'\{([a-z_]+)\}', lambda m: str(values.get(m[1],m[0])), text)


def render_sections(tpl, contents, values, *, separator='\n\n'):
    parts = [substitute(tpl['title_template'],values)]
    for s in tpl['sections']:
        if s['enabled']:
            parts += ['## ' + s['title'], (s.get('hint') if s.get('custom') else contents.get(s['key'])) or tpl['empty_placeholder']]
    if tpl.get('style_instructions'): parts.append(tpl['style_instructions'])
    if tpl.get('footer_note'): parts.append(tpl['footer_note'])
    return separator.join(parts) + '\n'


def preview_template(template_id: str, candidate: dict | None = None, *, data_dir=None) -> dict:
    # 无存储也不创建目录或锁文件。
    resolved = _default(template_id)
    path = _data_dir(data_dir) / 'format_templates.json'
    saved = _read(path).get(template_id) if path.exists() else None
    if isinstance(saved, dict):
        fields = {k: v for k, v in saved.items() if k in {'title_template','empty_placeholder','sections','style_instructions','footer_note','preset_id'}}
        try:
            resolved.update(validate_template_patch(template_id, fields))
            resolved.update(customized=saved.get('customized', True), updated_at=saved.get('updated_at'))
        except ValueError:
            pass
    if candidate is not None:
        resolved.update(validate_template_patch(template_id,candidate),customized=True)
    if template_id == 'daily_briefing':
        from core.briefing_format import format_fixed_local_briefing
        rendered = format_fixed_local_briefing({'projects':[{'title':'复现实验','objective':'核对基线'}]},max_tasks=3,focus_prompt='',today_str='2026-12-04',template=resolved)
    elif template_id == 'research_report':
        from app.backend.research_reports import _markdown
        rendered = _markdown(dict(kind='daily',date='2026-12-04',period_start='2026-12-04',period_end='2026-12-04',summary='完成一次基线实验',scope='本机记录',status='ok',finalized=False,warnings=[],events=[dict(date='2026-12-04',text='核对实验指标')]),template=resolved)
    elif template_id == 'paper_digest':
        from app.backend.paper_digest import markdown_record
        rendered = markdown_record(dict(title='示例论文',paper_id='sample',digest=dict(tldr='研究一种可复现的方法',method='对照实验',findings=[dict(claim='基线得到改善',verified=False)])),template=resolved)
    elif template_id == 'github_issue':
        from core.github_issues import format_issue_body
        rendered = format_issue_body('导出报告时标题显示异常',steps_to_reproduce='打开报告并导出',expected_behavior='保留自定义标题',include_diagnostics=False,template=resolved)
    else:
        from reading.group_meeting import render_markdown
        paper = dict(title='示例论文',paper_id='sample',arxiv_id='',venue='',year='2026',reading_depth='abstract_only',version=None,latest_arxiv_version=None,published='',updated='',accepted='',coverage=dict(truncated=False),url='',why_present='对照基线',packet_time_plan={'讲解':8},time_plan={'讲解':8},packet_slot_minutes=8,problem_and_method=[],key_results=[],project_relevance='可复用实验设计',discussion_questions=['是否补充消融？'],notes=[])
        rendered = render_markdown(dict(title='本周组会',mode='notes_only',papers=[paper],verification_scope=dict(paper_count=1,window='本周',directions_matched=False,gaps=['待核对全文'])),template=resolved)
    return dict(template_id=template_id,markdown=rendered,template=resolved)
