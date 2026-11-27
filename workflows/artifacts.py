"""已登记终态产物的键集分页；不扫描文件、不复制生成文本。"""
import base64
import hashlib
import json
import math
import re

from workflows.history import TERMINAL, _payload, validate_run_id


def registered(store, *, task_ids=None, scope='all', limit=12, cursor=None):
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('产物每页 1 至 20 项')
    if task_ids is not None and (not isinstance(task_ids, list) or len(task_ids)>50 or len(set(task_ids))!=len(task_ids)
            or any(not isinstance(t,str) or not re.fullmatch(r'[a-f0-9]{32}',t) for t in task_ids)):
        raise ValueError('产物任务范围无法判读')
    fingerprint=hashlib.sha256(scope.encode()).hexdigest()
    after=None
    if cursor is not None:
        try:
            if not isinstance(cursor,str) or len(cursor)>1024:raise ValueError()
            value=json.loads(base64.b64decode(cursor.encode(),altchars=b'-_',validate=True))
            if set(value)!={'scope','after'} or value['scope']!=fingerprint:raise ValueError()
            after=value['after']
            if (not isinstance(after,list) or len(after)!=4 or type(after[0]) not in (int,float)
                    or not math.isfinite(after[0]) or after[0]<=0 or type(after[2]) is not int
                    or not 0<=after[2]<500 or after[3] not in ('output_path','bundle_path')):raise ValueError()
            validate_run_id(after[1])
        except (ValueError,TypeError,KeyError,UnicodeError) as exc:
            raise ValueError('产物分页范围已变化或游标非法；请从首页重新读取') from exc
    if task_ids==[]:
        return dict(items=[],next_cursor=None)
    where='' if task_ids is None else ' WHERE l.task_id IN ('+','.join('?' for _ in task_ids)+')'
    values=() if task_ids is None else tuple(task_ids)
    with store._connection() as conn:
        missing=conn.execute('SELECT 1 FROM workflow_task_links l LEFT JOIN workflow_runs w ON w.id=l.run_id'+where+(' AND' if where else ' WHERE')+' w.id IS NULL LIMIT 1',values).fetchone()
        if missing:raise OSError('产物所属的已关联运行记录缺失')
        # 与 for_task 相同：不能把缺失/换绑的索引读成没有产物。
        ctx="json_extract(w.payload,'$.task_context.id')"
        check_scope='' if task_ids is None else ' AND '+ctx+' IN ('+','.join('?' for _ in task_ids)+')'
        bad=conn.execute("SELECT 1 FROM workflow_runs w LEFT JOIN workflow_task_links l ON l.run_id=w.id WHERE json_valid(w.payload) AND "+ctx+" IS NOT NULL AND (l.task_id IS NULL OR l.task_id!="+ctx+")"+check_scope+' LIMIT 1',values).fetchone()
        if bad:raise OSError('产物所属运行的任务关联缺失或不一致')
        scoped='SELECT w.*,l.task_id FROM workflow_runs w LEFT JOIN workflow_task_links l ON l.run_id=w.id'+where
        invalid=conn.execute('WITH scoped AS MATERIALIZED ('+scoped+") SELECT 1 FROM scoped WHERE NOT json_valid(payload) OR json_type(payload,'$.steps')!='array' LIMIT 1",values).fetchone()
        if invalid:raise OSError('运行账本损坏，不能作为空产物目录')
        invalid=conn.execute('WITH scoped AS MATERIALIZED ('+scoped+") SELECT 1 FROM scoped w,json_each(w.payload,'$.steps') j WHERE w.status IN ('ok','partial','failed','interrupted') AND (json_type(j.value,'$.output_path') NOT IN ('null','text') OR json_type(j.value,'$.bundle_path') NOT IN ('null','text')) LIMIT 1",values).fetchone()
        if invalid:raise OSError('已登记产物路径结构非法')
        cte='WITH scoped AS MATERIALIZED ('+scoped+"""), refs AS (
            SELECT w.*,CAST(j.key AS INTEGER) AS step_index,k.kind FROM scoped w,
            json_each(w.payload,'$.steps') j,
            (SELECT 'output_path' AS kind UNION ALL SELECT 'bundle_path') k
            WHERE w.status IN ('ok','partial','failed','interrupted')
            AND json_type(j.value,'$.'||k.kind)='text'
            AND json_extract(j.value,'$.'||k.kind)!='') """
        clause='' if after is None else ' WHERE (started_at,id,step_index,kind)<(?,?,?,?)'
        rows=conn.execute(cte+'SELECT * FROM refs'+clause+' ORDER BY started_at DESC,id DESC,step_index DESC,kind DESC LIMIT ?',(*values,*(after or []),limit+1)).fetchall()
    items=[]
    for row in rows[:limit]:
        run=_payload(row['payload']);ctx=run.get('task_context') or {}
        if (run['run_id']!=row['id'] or run['name']!=row['name'] or run['status']!=row['status']
                or run['status'] not in TERMINAL or ctx.get('id')!=row['task_id']
                or run.get('started_ts')!=row['started_at'] or len(run['steps'])>500):
            raise OSError('产物所属运行身份、状态或任务关联不一致')
        try:validate_run_id(run['run_id'])
        except ValueError as exc:raise OSError('产物所属运行标识损坏') from exc
        step=run['steps'][row['step_index']];path=step[row['kind']]
        if not isinstance(step.get('id'),str) or not 1<=len(step['id'])<=160 or not 1<=len(path)<=4096:
            raise OSError('产物步骤或路径无法判读')
        items.append(dict(run_id=run['run_id'],workflow=run['name'],run_status=run['status'],started_ts=run['started_ts'],
            step_id=step['id'],step_status=step['status'],accept=step.get('accept'),accept_declared=step.get('accept_declared',False),
            warning=step.get('warning'),path=path,kind=row['kind'],task_id=ctx.get('id'),task_title=ctx.get('title')))
    next_cursor=None
    if len(rows)>limit:
        last=rows[limit-1];key=[last['started_at'],last['id'],last['step_index'],last['kind']]
        next_cursor=base64.urlsafe_b64encode(json.dumps(dict(scope=fingerprint,after=key),separators=(',',':')).encode()).decode()
    return dict(items=items,next_cursor=next_cursor)
