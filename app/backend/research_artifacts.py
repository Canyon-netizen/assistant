"""科研产物目录：保存引用与当前文件可用性分开；只读，不自动科研验收。"""
import os
import sqlite3
import stat
from pathlib import Path

from app.backend.research_projects import ProjectStore, ProjectStorageError
from app.backend.tasks import TaskStore
from workflows.history import RunHistory, artifact_path


def availability(path, root):
    from app.backend.task_reviews import _open_artifact
    result=dict(state='unavailable',reason='',size_bytes=None,modified_at=None)
    try:
        target=artifact_path(path,root)
        fd=_open_artifact(target,root)
        try:
            before=os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):raise ValueError('不是普通文件')
            now=artifact_path(path,root).stat()
            identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
            if identity(before)!=identity(now):raise OSError('读取时路径发生变化，请重新读取')
            return dict(state='available' if before.st_size else 'empty',reason='' if before.st_size else '文件为空',
                size_bytes=before.st_size,modified_at=before.st_mtime)
        finally:os.close(fd)
    except FileNotFoundError:
        result.update(state='missing',reason='已登记文件不存在，可能被清理')
    except (OSError,ValueError) as exc:result['reason']=str(exc)
    return result


def catalog(project_id=None, *, limit=12, cursor=None):
    project=ProjectStore().get(project_id) if project_id is not None else None
    ids=sorted(t['task_id'] for t in project['tasks']) if project else None
    scope='all' if project is None else project['id']+':'+str(project['revision'])+':'+','.join(ids)
    history=RunHistory();page=history.artifacts(task_ids=ids,scope=scope,limit=limit,cursor=cursor)
    reviews={}
    for item in page['items']:
        item['filename']=Path(item['path']).name
        item['file']=availability(item['path'],history.root)
        tid=item['task_id']
        if tid not in reviews:
            if tid is None:reviews[tid]=dict(state='none',summary=None,reason='运行未关联科研任务')
            else:
                try:
                    task=TaskStore().get(tid)
                    reviews[tid]=dict(state=task['review_state'],summary=task['review_summary'],reason=task['review_reason'])
                except KeyError:reviews[tid]=dict(state='unavailable',summary=None,reason='原任务已不存在；运行与产物记录保留')
                except Exception as exc:reviews[tid]=dict(state='unavailable',summary=None,reason='人工验收记录未读到：'+str(exc))
        item['review']=reviews[tid]
    return dict(status='ok',project=({k:project[k] for k in ('id','title','revision','status')} if project else None),
        **page,scope='registered_terminal_artifacts_current_files',notice='文件可用性仅反映本次读取，不核验历史字节或科研质量；人工验收需核对当前证据。')


def register_research_artifact_routes(app):
    from fastapi import HTTPException
    @app.get('/api/research-artifacts')
    def artifacts(project_id: str=None, limit: int=12, cursor: str=None):
        try:return catalog(project_id,limit=limit,cursor=cursor)
        except (OSError,sqlite3.Error,ProjectStorageError) as exc:raise HTTPException(503,'科研产物读取失败：'+str(exc)) from exc
        except ValueError as exc:raise HTTPException(422,str(exc)) from exc
        except KeyError as exc:raise HTTPException(404,str(exc.args[0])) from exc
