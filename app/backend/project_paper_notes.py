"""Versioned notes for a single paper on a project shelf."""
import json
from contextlib import contextmanager
from datetime import datetime, timezone

from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectConflict

_SCHEMA = """CREATE TABLE IF NOT EXISTS project_paper_notes (
    project_id TEXT NOT NULL, paper_id TEXT NOT NULL, kind TEXT NOT NULL,
    version INTEGER NOT NULL, created_at TEXT NOT NULL, content TEXT NOT NULL,
    source TEXT,
    PRIMARY KEY (project_id, paper_id, kind, version)
)"""
NOTE_KINDS = ('four-part', 'deep-dive')


@contextmanager
def _notes_transaction(project_id, paper_id, *, write=False):
    shelf = PaperShelfStore()
    with shelf.connection() as conn:
        conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        project = shelf.reading_member(conn, project_id, paper_id, write=write)
        if write:
            conn.execute(_SCHEMA)
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_paper_notes'",
        ).fetchone() is not None
        yield conn, project, exists


def _note(conn, project_id, paper_id, kind, version=None):
    where = 'project_id=? AND paper_id=? AND kind=?'
    parameters = (project_id, paper_id, kind)
    if version is not None:
        where += ' AND version=?'
        parameters += (version,)
    row = conn.execute(
        f'SELECT kind, version, created_at, content, source FROM project_paper_notes '
        f'WHERE {where} ORDER BY version DESC LIMIT 1', parameters,
    ).fetchone()
    if row is None:
        return None
    note = dict(row)
    note['source'] = json.loads(note['source']) if note['source'] is not None else None
    if kind == 'four-part':
        note['content_json'] = json.loads(note['content'])
    return note


def get_notes(project_id, paper_id):
    with _notes_transaction(project_id, paper_id) as (conn, project, exists):
        latest = [_note(conn, project_id, paper_id, kind) for kind in NOTE_KINDS] if exists else []
        return {
            'status': 'ok', 'project_id': project_id, 'paper_id': paper_id,
            'read_only': project['status'] != 'active',
            'notes': [note for note in latest if note is not None],
        }


def get_version(project_id, paper_id, kind, version, *, connection=None):
    if connection is None:
        with _notes_transaction(project_id, paper_id) as (conn, _, exists):
            note = _note(conn, project_id, paper_id, kind, version) if exists else None
    else:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_paper_notes'",
        ).fetchone() is not None
        if exists:
            PaperShelfStore().reading_member(connection, project_id, paper_id)
        note = _note(connection, project_id, paper_id, kind, version) if exists else None
    if note is None:
        raise KeyError('课题精读笔记版本不存在')
    return note


def save_note(project_id, paper_id, kind, content, base_version, source):
    with _notes_transaction(project_id, paper_id, write=True) as (conn, _, _):
        row = conn.execute(
            'SELECT version FROM project_paper_notes WHERE project_id=? AND paper_id=? AND kind=? '
            'ORDER BY version DESC LIMIT 1', (project_id, paper_id, kind),
        ).fetchone()
        current = row['version'] if row else None
        if current != base_version:
            raise ProjectConflict('笔记已有新版本。请查看最新版本并保留草稿。')
        version = (current or 0) + 1
        created_at = datetime.now(timezone.utc).isoformat()
        conn.execute(
            'INSERT INTO project_paper_notes VALUES (?, ?, ?, ?, ?, ?, ?)',
            (project_id, paper_id, kind, version, created_at, content,
             json.dumps(source, ensure_ascii=False) if source is not None else None),
        )
        return _note(conn, project_id, paper_id, kind, version)
