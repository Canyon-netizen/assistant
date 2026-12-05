"""格式模板的持久化、校验与真实渲染预览。"""
from copy import deepcopy
import json
import re

from core.quota_command_center import _data_dir, _file_lock, _now
from core.file_io import atomic_json_write

TEMPLATE_IDS = ('daily_briefing', 'research_report', 'group_meeting', 'paper_digest', 'github_issue')
_DEFINITIONS = {
'daily_briefing': (
    '每日工作简报',
    '用于定时推送、首页生成与飞书简报的固定结构模板，兼顾日常项目推进与科研工作',
    '# 每日工作简报 · {date}',
    '暂无记录',
    [
        ('progress', '一、昨日 / 近期进展', '仅写有记录的项目进展、讨论结论或阶段产出'),
        ('blockers', '二、当前阻塞与风险', '未解决的阻塞、逾期或待确认事项'),
        ('confirmed_todos', '三、已确认待办', '来自本机待办列表中已确认的未完成事项'),
        ('recommendations', '四、今日推荐事项（AI 建议，待你确认）', '只提出已确认待办之外的新增建议、拆解步骤或后续跟进'),
        ('reads_and_clues', '五、重点资料与线索', '高相关文献、资料与活跃项目线索'),
    ],
    ['recommendations'],
),
'research_report': (
    '日报 / 周报导出',
    '按日或按周汇总真实工作记录、项目活动与周期对比',
    '# 工作{kind_label} · {period_start} 至 {period_end}',
    '没有已记录活动。',
    [
        ('overview', '概览与范围', '总结本周期核心进展、统计范围与数据状态'),
        ('warnings', '完整性提示', '标明缺失来源或统计边界提醒'),
        ('events', '已记录活动', '按时间列出真实发生的项目与工作记录'),
        ('comparison', '与上一完整周比较', '对比周期变化，不编造缺失指标'),
    ],
    ['events'],
),
'group_meeting': (
    '汇报材料包',
    '用于项目评审、团队分享或学术组会的讲稿与幻灯片大纲',
    '# {title}',
    '当前材料未定位到可引用要点。',
    [
        ('agenda', '议程 · 25 分钟', '时间分配与汇报主线'),
        ('problem_and_method', '问题与方法', '背景问题、核心方案与关键依据'),
        ('core_results', '核心结果', '可验证的关键结论与数据证据'),
        ('discussion', '讨论与项目启发', '延伸思考、争议点与对当前项目的启发'),
        ('notes', '备忘笔记 · 供回查', '已保存的批注、摘录与来源定位'),
        ('action_items', '总结与行动项', '会后待验证事项与下一步安排'),
        ('verification_scope', '核实范围', '标明本次材料覆盖边界与待补核项'),
    ],
    ['problem_and_method', 'core_results', 'verification_scope'],
),
'paper_digest': (
    '论文与资料解读',
    '将论文或深度技术资料整理为带证据核验的结构化解读卡片',
    '# 资料解读：{title}',
    '本次摘录未覆盖',
    [
        ('reading_scope', '阅读范围', '标明已读范围、引句核验标记与覆盖边界'),
        ('tldr', '一句话', '高度凝练核心结论'),
        ('problem', '研究问题', '待解决的核心痛点或研究问题'),
        ('method', '方法', '核心方案、架构或实验方法'),
        ('findings', '关键发现', '带核验状态的关键证据与结果'),
        ('contributions', '贡献', '主要增量价值或创新点'),
        ('limitations', '局限', '边界条件、缺陷或未覆盖场景'),
        ('reusable', '可复用点', '可直接迁移到当前项目的思路或组件'),
        ('open_questions', '开放问题', '尚未解决或值得继续追问的问题'),
        ('reading_note', '模型自述的阅读注意', '生成过程中的边界与不确定性提示'),
    ],
    ['reading_scope'],
),
'github_issue': (
    'GitHub Issue 反馈',
    '自动脱敏后生成结构化的问题报告或功能提案',
    '{title}',
    '无',
    [
        ('description', '问题描述', '清晰说明现象、影响与背景'),
        ('steps_to_reproduce', '复现步骤', '最小可复现操作路径或触发条件'),
        ('expected_behavior', '期望行为', '预期结果或验收标准'),
        ('diagnostics', '环境诊断信息（已脱敏）', '自动附带脱敏后的版本与运行环境'),
    ],
    ['description'],
),
}
_PRESETS = {
'daily_briefing': [
    ('standard', '标准工作版', '覆盖进展、阻塞、已确认待办、AI 推荐与重点线索，兼顾项目推进与科研日常'),
    ('experiment_review', '科研推进版', '新增「实验指标与结论核对」板块，突出论文线索与基线复现检查，面向科研主场景'),
    ('compact_action', '极简行动版', '聚焦近期进展、已确认待办与今日推荐行动，适合手机快速扫读'),
],
'research_report': [
    ('standard', '标准归档版', '保留概览、完整性提示、已记录活动与周期对比，适合常规归档'),
    ('project_sync', '项目同步版', '突出核心进展与交付产出，隐藏内部校验提示，适合站会或团队同步'),
    ('advisor_sync', '科研导师版', '按科研进展汇报口吻整理核心产出与讨论重点，适合组内或导师同步'),
],
'group_meeting': [
    ('standard', '标准 25 分钟讲稿', '完整覆盖议程、问题与方法、核心结果、讨论启发与行动项'),
    ('lightning_talk', '10 分钟快讲版', '精简备忘笔记，新增「待拍板决策」板块，适合快节奏评审'),
    ('academic_seminar', '学术组会版', '面向论文精读与实验组会，突出科研背景、消融复现与备课回查'),
],
'paper_digest': [
    ('standard', '完整精读卡', '涵盖阅读范围、核心方法、关键发现、局限与开放问题，适合论文与深度资料精读'),
    ('quick_tldr', '速读摘要卡', '聚焦阅读范围、一句话结论、方法要点、关键发现与可复用点，适合快速筛选'),
],
'github_issue': [
    ('standard', '缺陷报告版', '包含问题描述、复现步骤、期望行为与脱敏环境诊断信息'),
    ('feature_rfc', '功能提案版', '聚焦需求背景与目标、典型使用场景与期望验收标准'),
],
}


def _default(template_id):
    if template_id not in TEMPLATE_IDS:
        raise KeyError(template_id)
    name, description, title, empty, sections, required = _DEFINITIONS[template_id]
    return dict(
        id=template_id,
        name=name,
        description=description,
        preset_id='standard',
        customized=False,
        updated_at=None,
        title_template=title,
        empty_placeholder=empty,
        sections=[dict(key=k, title=t, enabled=True, required=k in required, custom=False, hint=h) for k, t, h in sections],
        style_instructions='',
        footer_note='',
        presets=[dict(id=k, label=t, description=d) for k, t, d in _PRESETS[template_id]],
    )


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
        if preset_id == 'experiment_review' and k == 'reads_and_clues':
            s['title'] = '五、今日必读论文与课题线索'
            s['hint'] = '高相关论文、实验基线与活跃课题线索'
        if preset_id == 'quick_tldr': s['enabled'] = k in ('reading_scope','tldr','method','findings','reusable')
        if preset_id == 'project_sync':
            if k == 'warnings': s['enabled'] = False
            if k == 'events': s['title'] = '核心工作进展与交付产出'
        if preset_id == 'advisor_sync':
            if k == 'warnings': s['enabled'] = False
            if k == 'events': s['title'] = '核心科研活动与产出'
        if preset_id == 'lightning_talk':
            if k == 'agenda': s['title'] = '议程 · 10 分钟速讲'
            if k == 'notes': s['enabled'] = False
        if preset_id == 'academic_seminar':
            if k == 'discussion': s['title'] = '讨论与课题启发'
            if k == 'notes': s['title'] = '已保存笔记 · 供备课回查'
        if preset_id == 'feature_rfc': s['title'] = dict(description='需求背景与目标',steps_to_reproduce='典型使用场景',expected_behavior='期望效果与验收标准',diagnostics='环境诊断信息（已脱敏）')[k]
    if preset_id == 'project_sync':
        tpl.update(title_template='# 项目进展同步（{kind_label}）· {period_start} 至 {period_end}',footer_note='以上汇总基于已记录项目活动，供团队同步与后续跟进。')
    if preset_id == 'advisor_sync':
        tpl.update(title_template='# 科研进展汇报（{kind_label}）· {period_start} 至 {period_end}',footer_note='以上汇报基于已记录活动，供导师同步与后续讨论。')
    if preset_id == 'experiment_review':
        tpl['title_template'] = '# 每日科研简报 · {date}'
    if preset_id in ('lightning_talk','experiment_review','academic_seminar'):
        extra = {
            'lightning_talk': ('decisions', '待拍板决策', '列出需要当场确认的选项与结论'),
            'experiment_review': ('experiment_metrics', '实验指标与结论核对', '核对基线、消融与复现检查'),
            'academic_seminar': ('repro_checklist', '实验复现与消融核对', '标注关键基线、评测设置与待复核指标'),
        }[preset_id]
        tpl['sections'].append(dict(key=extra[0], title=extra[1], enabled=True, required=False, custom=True, hint=extra[2]))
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
        rendered = format_fixed_local_briefing({'projects':[{'title':'核心评测管线','stage':'进行中','objective':'核对基线指标并补齐自动化回归'}],'tasks':{'today':[{'title':'整理本周项目里程碑','due_at':'18:00'}]},'papers':[{'title':'Speculative Decoding Survey','note':'可借鉴草稿树验证思路'}]},max_tasks=3,focus_prompt='',today_str='2026-12-04',template=resolved)
    elif template_id == 'research_report':
        from app.backend.research_reports import _markdown
        rendered = _markdown(dict(kind='daily',date='2026-12-04',period_start='2026-12-04',period_end='2026-12-04',summary='完成核心模块联调与一组基线实验验证',scope='本机项目与任务记录',status='ok',finalized=False,warnings=[],events=[dict(date='2026-12-04',text='完成基线对照并记录异常排查结论')]),template=resolved)
    elif template_id == 'paper_digest':
        from app.backend.paper_digest import markdown_record
        rendered = markdown_record(dict(title='示例文献与技术资料',paper_id='sample',digest=dict(tldr='提出一种可复现的高效推理方案',method='对照实验与消融分析',findings=[dict(claim='端到端延迟降低且输出保持一致',verified=False)])),template=resolved)
    elif template_id == 'github_issue':
        from core.github_issues import format_issue_body
        rendered = format_issue_body('导出报告时自定义标题未生效',steps_to_reproduce='打开模板中心修改标题并导出报告',expected_behavior='导出文件保留自定义标题与板块顺序',include_diagnostics=False,template=resolved)
    else:
        from reading.group_meeting import render_markdown
        paper = dict(title='核心方案与对照材料',paper_id='sample',arxiv_id='',venue='',year='2026',reading_depth='abstract_only',version=None,latest_arxiv_version=None,published='',updated='',accepted='',coverage=dict(truncated=False),url='',why_present='对照基线与工程可行性',packet_time_plan={'讲解':8},time_plan={'讲解':8},packet_slot_minutes=8,problem_and_method=[],key_results=[],project_relevance='可直接复用到当前项目评测环节',discussion_questions=['是否需要补充边界场景验证？'],notes=[])
        rendered = render_markdown(dict(title='本周项目与研究汇报',mode='notes_only',papers=[paper],verification_scope=dict(paper_count=1,window='本周',directions_matched=False,gaps=['待核对完整正文与实验表'])),template=resolved)
    return dict(template_id=template_id,markdown=rendered,template=resolved)
