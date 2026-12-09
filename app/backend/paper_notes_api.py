"""按论文读取共享笔记的最新版本；缺库不初始化，坏速览保留原文。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing

from fastapi import HTTPException

from app.backend.paper_feedback import normalize_paper_id
from core.paths import data_path
from mcp_server.state import latest_notes


def get_paper_notes(paper_id: str):
    try:
        paper_id = normalize_paper_id(paper_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        path = data_path('assistant_state.db')
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            # 最新笔记和版本计数取同一个快照，避免并发追加造成错配。
            conn.execute('BEGIN')
            notes = latest_notes(conn, paper_id)
            counts = dict(conn.execute('SELECT kind,COUNT(*)-1 FROM paper_notes WHERE paper_id=? GROUP BY kind',
                                       (paper_id,)))
        for note in notes:
            note['older_versions'] = counts[note['kind']]
            if note['kind'] == 'four-part':
                try:
                    note['content_json'] = json.loads(note['content'])
                except (ValueError, TypeError):
                    note['content_json'] = None
        return {'status': 'ok', 'paper_id': paper_id, 'notes': notes}
    except (sqlite3.Error, ValueError, TypeError):
        return {'status': 'unavailable', 'paper_id': paper_id,
                'reason': 'Note storage is unavailable', 'notes': []}


def register_paper_notes_routes(app):
    from app.backend.paper_reading_workbench import register_workbench_reading_routes

    app.add_api_route('/api/paper-notes/{paper_id:path}', get_paper_notes, methods=['GET'])
    register_workbench_reading_routes(app, get_paper_notes)
