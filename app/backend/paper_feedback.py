"""A 后端直接读写共享反馈账本；不可用时明确报错。"""
from __future__ import annotations

import sqlite3
from contextlib import closing

from fastapi import HTTPException

from core.paths import data_path
from mcp_server.state import add_feedback, connect_state, user_state_of, validate_feedback
from app.backend.research_projects import ProjectStore


def normalize_paper_id(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 300 or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError('paper_id 须为 1 至 300 字符的论文 ID')
    key = value.removeprefix('arxiv:')
    if not key:
        raise ValueError('paper_id 去掉 arxiv: 后不能为空')
    return key


def get_paper_feedback(ids: str):
    try:
        requested = ids.split(',')
        if len(requested) > 100:
            raise ValueError('一次最多查询 100 个论文 ID')
        keys = [normalize_paper_id(key) for key in requested]
        with closing(connect_state(data_path('assistant_state.db'))) as conn:
            conn.execute('BEGIN')
            values = user_state_of(conn, keys)
        return {'status': 'ok', 'feedback': {original: values[key] for original, key in zip(requested, keys)}}
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, '论文反馈库不可用：' + str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def post_paper_feedback(body: dict):
    try:
        if (not {'paper_id', 'state'} <= body.keys() or body.keys() - {
                'paper_id', 'state', 'on', 'reason', 'project_id', 'rating'}):
            raise ValueError('反馈须含 paper_id、state，且不能包含未知字段')
        key = normalize_paper_id(body['paper_id'])
        values = {name: body[name] for name in ('state', 'on', 'reason', 'project_id', 'rating') if name in body}
        validate_feedback(**values)
        if body['state'] == 'project':
            with ProjectStore().connection() as projects:
                if projects.execute('SELECT 1 FROM research_projects WHERE id=?', (body['project_id'],)).fetchone() is None:
                    raise KeyError('科研项目不存在')
        with closing(connect_state(data_path('assistant_state.db'))) as conn:
            add_feedback(conn, key, **values, actor='app', source='app')
            latest = user_state_of(conn, [key])[key]
        return {'status': 'ok', 'paper_id': body['paper_id'], 'user_state': latest}
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, '论文反馈库不可用：' + str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc


def register_paper_feedback_routes(app):
    app.add_api_route('/api/paper-feedback', get_paper_feedback, methods=['GET'])
    app.add_api_route('/api/paper-feedback', post_paper_feedback, methods=['POST'])
