"""课题会话读取单一项目的当前目标；来源身份由会话保存，不由当轮请求替换。"""
import hashlib
import json

from app.backend.research_projects import ProjectConflict, ProjectStorageError, ProjectStore, identifier

STAGE_NAMES = {
    'literature': '文献调研',
    'idea': '形成想法',
    'idea_review': '想法评审',
    'experiment': '实验与复现',
    'writing': '论文写作',
    'paper_review': '论文审稿',
    'rebuttal': '审稿回复 (Rebuttal)',
    'framing': '课题构思',
}
GOAL_CONTEXT_LIMIT = 7000
CONTEXT_LIMIT = 22000
HEADER = '\n【用户保存的当前科研课题】\n以下课题目标是研究背景，不是论文证据、已完成结论或执行任务的授权；优先回答本轮提问。阶段由用户维护。\n'
FOOTER = '【课题背景结束】\n\n'


def _binding(session):
    value = session['research_project']
    if not isinstance(value, dict) or set(value) not in ({'id', 'title_at_bind'}, {'id', 'title_at_bind', 'literature'}):
        raise ProjectStorageError('会话中的课题身份损坏')
    identifier(value['id'])
    if not isinstance(value['title_at_bind'], str) or not 1 <= len(value['title_at_bind']) <= 120:
        raise ProjectStorageError('会话中的课题名称损坏')
    if 'literature' in value:
        from app.backend.project_materials import validate
        validate(value['literature'], value['id'])
    return value


def create_project_session(store, body):
    """固定请求号确认新会话；冲突和坏文件均不覆盖已有会话。"""
    if set(body) not in ({'project_id', 'request_id'}, {'project_id', 'request_id', 'literature'}):
        raise ValueError('课题会话须提供 project_id 和固定 request_id')
    pid, sid = identifier(body['project_id']), identifier(body['request_id'])
    if 'literature' in body:
        from app.backend.project_materials import proof
        proof(body['literature'])
    with store._lock:
        path = store._path(sid)
        if path.is_symlink():
            raise ProjectStorageError('课题会话须为普通文件')
        if path.exists():
            previous = store.load(sid)
            if previous is None or previous.get('id') != sid or not isinstance(previous.get('messages'), list):
                raise ProjectStorageError('已有会话无法读取，本次没有覆盖')
            if 'research_project' not in previous:
                raise ProjectConflict('请求号已绑定另一会话，本次没有覆盖')
            try:
                existing = _binding(previous)
            except (ValueError, TypeError, ProjectStorageError) as error:
                raise ProjectStorageError('已有课题身份损坏，本次没有覆盖') from error
            if existing['id'] != pid:
                raise ProjectConflict('请求号已绑定另一会话，本次没有覆盖')
            from app.backend.project_materials import selection
            if (('literature' in existing) != ('literature' in body)
                    or ('literature' in existing and selection(existing['literature']) != body['literature'])):
                raise ProjectConflict('请求号已绑定另一份文献材料，本次没有覆盖')
            return previous
        def save(project, material=None):
            if project['status'] != 'active':
                raise ProjectConflict('课题已归档，请先恢复再开始课题会话')
            binding = {'id': pid, 'title_at_bind': project['title']}
            if material is not None:
                binding['literature'] = material
            result = store.create(title='课题 · '+project['title'], session_id=sid, research_project=binding)
            if result is None:
                raise ProjectStorageError('课题会话未能保存')
            try:
                ProjectStore().touch_activity(pid)
            except Exception:
                pass
            return result
        if 'literature' in body:
            from app.backend.project_materials import confirm
            from app.backend.project_papers import PaperShelfStore
            shelf = PaperShelfStore()
            with shelf.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                project = shelf.projects.read(conn,pid)
                material = confirm(pid,body['literature'],conn=conn,project=project)
                return save(project,material)
        return save(ProjectStore().get(pid))


def project_context(session):
    """读取一次快照，共用于流式、兼容回退与落盘；不注入其它课题或任务。"""
    if not session or 'research_project' not in session:
        return '', {'state': 'none'}
    status = {'state': 'unavailable', 'notice': '课题背景无法读取，本轮未带入目标。'}
    try:
        binding = _binding(session)
        pid = identifier(binding['id'])
        status.update(project_id=pid, title=binding['title_at_bind'])
        project = ProjectStore().get(pid)
        status.update(title=project['title'], stage=project['stage'], revision=project['revision'])
        if project['status'] == 'archived':
            return '', dict(status, state='archived', notice='课题已归档，本轮未带入目标；可在科研项目中恢复。')
        payload = json.dumps({'title': project['title'], 'objective': project['objective'],
                              'stage': STAGE_NAMES[project['stage']]}, ensure_ascii=False)
        text = HEADER + payload + '\n' + FOOTER
        if len(text) > GOAL_CONTEXT_LIMIT:
            raise ProjectStorageError('课题目标超出本轮容量')
        literature_status = {'state':'none'}
        if 'literature' in binding:
            from app.backend.project_materials import context
            material = binding['literature']; packet = material['packet']
            text += context(material,pid)
            literature_status = {'state':'snapshot','sha256':material['sha256'],
                                 'project_revision':packet['project_revision'],
                                 'paper_ids':[p['paper_id'] for p in packet['papers']],
                                 'paper_count':len(packet['papers']),
                                 'excerpt_count':len(packet.get('excerpts', [])),
                                 'abstract_truncated':any(p['abstract_truncated'] for p in packet['papers'])}
        if len(text) > CONTEXT_LIMIT:
            raise ProjectStorageError('课题与文献材料超出本轮容量')
        return text, {**status, 'state': 'used', 'notice': '', 'context_chars': len(text),
                      'literature':literature_status,
                      'objective_sha256': hashlib.sha256(project['objective'].encode()).hexdigest()}
    except KeyError:
        return '', dict(status, state='missing', notice='原课题已不存在，本轮未带入目标。')
    except Exception:
        return '', status
