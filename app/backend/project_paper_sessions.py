"""Reserve one native Harness session identity per active project paper."""
from uuid import uuid4

from app.backend.project_papers import PaperShelfStore


def reserve(project_id, paper_id):
    shelf = PaperShelfStore()
    with shelf.connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        project = shelf.reading_member(conn, project_id, paper_id, write=True)
        conn.execute("""CREATE TABLE IF NOT EXISTS project_paper_sessions (
            project_id TEXT NOT NULL, paper_id TEXT NOT NULL, session_id TEXT UNIQUE NOT NULL,
            PRIMARY KEY (project_id, paper_id)
        )""")
        row = conn.execute(
            'SELECT session_id FROM project_paper_sessions WHERE project_id=? AND paper_id=?',
            (project_id, paper_id),
        ).fetchone()
        if row is not None:
            session_id = row['session_id']
        else:
            session_id = 'session-' + str(uuid4())
            conn.execute('INSERT INTO project_paper_sessions VALUES (?, ?, ?)',
                         (project_id, paper_id, session_id))
        return {'project_id': project_id, 'paper_id': paper_id, 'session_id': session_id,
                'workspace_dir': project['workspace_dir']}
