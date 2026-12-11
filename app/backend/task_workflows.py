"""科研任务的工作流受理：来源只从任务库读取，请求号绑定原始提交内容。"""
import hashlib
import json
import re

from app.backend.paper_tasks import TaskSourceError


def request_hash(name, body):
    from workflows.report_materials import selected
    if 'task_id' not in body:
        selected(name, None, body.get('report_literature', False))
    if type(body.get('report_literature', False)) is not bool:
        raise ValueError('report_literature 须为布尔值')
    if body.get('report_literature') and name != 'experiment_report':
        raise ValueError('文献材料入包仅支持实验报告')
    if 'task_id' not in body:
        return None
    if (not isinstance(body['task_id'], str) or not re.fullmatch(r'[a-f0-9]{32}', body['task_id'])
            or set(body) - {'task_id','params','run_id','async','interactive_human','capture_values','report_literature'}
            or not body.get('run_id') or body.get('async') not in (True, 1)
            or body.get('interactive_human') is not True):
        raise ValueError('关联任务须提供实际任务号、固定运行号及异步人工确认；不能自动同意节点')
    value = {key: body.get(key) for key in ('task_id','params','interactive_human')}
    value.update(name=name, capture_values=body.get('capture_values', False))
    if body.get('report_literature') is True:
        value['report_literature'] = True  # false/省略保留旧版请求指纹
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    except (ValueError, TypeError) as exc:
        raise ValueError('工作流请求必须是有限 JSON 值') from exc
    if len(encoded) > 65536:
        raise ValueError('关联任务的运行请求最多 64 KiB')
    return hashlib.sha256(encoded).hexdigest()


def context(task_id):
    from app.backend.tasks import TaskStore
    task = TaskStore().get(task_id)
    if task['source_status'] == 'unavailable':
        raise TaskSourceError('任务来源不可用，不能无来源受理关联运行：' + task['source_reason'])
    if task.get('plan_status') == 'unavailable':
        raise TaskSourceError('批准时计划来源不可用：' + task['plan_reason'])
    value = {'id':task['id'], 'title':task['title'], 'source':task['source']}
    if task.get('plan_context'):
        value['plan'] = task['plan_context']
    from workflows.research_context import ResearchContextTooLarge, prepare
    try:
        prepare(value)
    except ResearchContextTooLarge:
        raise
    except (ValueError, TypeError) as exc:
        raise TaskSourceError('科研生成背景无法判读：'+str(exc)) from exc
    return value


def receipt(run, task_id, digest):
    from workflows.history import RunConflict
    if (run.get('task_request_hash') != digest or (run.get('task_context') or {}).get('id') != task_id):
        raise RunConflict('运行号已关联不同的请求；本次没有再次执行')
    return {'status':'accepted','run_id':run['run_id'],'name':run['name'],'replayed':True,
            'task_context':run['task_context'],'history_status':run['history_status'],
            **({'report_literature':True} if run.get('report_literature') is True else {}),
            'poll':'/api/workflows/runs/' + run['run_id']}
