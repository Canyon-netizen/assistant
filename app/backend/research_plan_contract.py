"""行动步骤和批准时快照的有限契约；计划不等于科研结论。"""
import json

from app.backend.research_projects import STAGES, identifier, revision

WORKFLOWS = ('manual', 'paper_deep_read', 'repro_bench', 'experiment_report', 'literature_map',
             'method_contrast', 'citation_audit', 'paper_ingest', 'daily_paper_digest', 'research_proposal')
LIMITS = {'title':300, 'instructions':1200, 'output':400, 'acceptance':600}


def text(value, limit, name):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise ValueError(f'{name} 须为 1 至 {limit} 字符的文本')
    return value.strip()


def content(value):
    if not isinstance(value, dict) or set(value) != {'rationale', 'steps'}:
        raise ValueError('计划须包含 rationale 和 steps')
    if not isinstance(value['steps'], list) or not 1 <= len(value['steps']) <= 7:
        raise ValueError('计划须为 1 至 7 个具体步骤')
    out={'rationale':text(value['rationale'],1200,'计划依据与局限'),'steps':[]}
    for step in value['steps']:
        if not isinstance(step, dict) or set(step) != set(LIMITS)|{'workflow'}:
            raise ValueError('步骤须包含名称、执行说明、预期产物、验收要求与工作流建议')
        item={k:text(step[k],v,k) for k,v in LIMITS.items()}
        if step['workflow'] not in WORKFLOWS:
            raise ValueError('工作流建议须来自本机支持的名称或 manual')
        item['workflow']=step['workflow'];out['steps'].append(item)
    if len({s['title'].casefold() for s in out['steps']}) != len(out['steps']):
        raise ValueError('步骤名称不能重复，请明确每项行动')
    return out


def snapshot(value):
    keys={'schema','plan_id','plan_revision','step_number','project_id','project_revision',
          'project_title','objective','stage','step'}
    if (not isinstance(value,dict) or type(value.get('schema')) is not int
            or (value['schema']==1 and set(value)!=keys)
            or (value['schema']==2 and set(value)!=keys|{'literature'}) or value['schema'] not in (1,2)):
        raise ValueError('计划来源快照无法判读')
    identifier(value['plan_id']);identifier(value['project_id'])
    revision(value['plan_revision']);revision(value['project_revision'])
    if type(value['step_number']) is not int or not 1<=value['step_number']<=7 or value['stage'] not in STAGES:
        raise ValueError('计划步骤与阶段无法判读')
    text(value['project_title'],120,'课题名称')
    if not isinstance(value['objective'], str) or len(value['objective'].strip()) > 3000:
        raise ValueError('批准时目标须为至多 3000 字符的文本')
    content({'rationale':'来源校验','steps':[value['step']]})
    if value['schema']==2:
        from app.backend.project_materials import validate
        validate(value['literature'],value['project_id'])
    return value


def read_task_plan(conn, tid, expected=False):
    try:
        row=conn.execute('SELECT snapshot FROM task_plan_sources WHERE task_id=?',(tid,)).fetchone()
        if row is None:
            if expected:raise ValueError('任务已登记计划来源，但快照缺失')
            return {'plan_status':'none','plan_context':None,'plan_reason':''}
        if not expected:raise ValueError('计划快照缺少创建时来源登记')
        def pairs(items):
            result = {}
            for key, val in items:
                if key in result:
                    raise ValueError('来源快照字段重复')
                result[key] = val
            return result
        value=snapshot(json.loads(row[0],object_pairs_hook=pairs))
        return {'plan_status':'available','plan_context':value,'plan_reason':''}
    except (ValueError,TypeError,KeyError):
        return {'plan_status':'unavailable','plan_context':None,'plan_reason':'批准时计划来源缺失或损坏，不能当作普通任务运行。'}
