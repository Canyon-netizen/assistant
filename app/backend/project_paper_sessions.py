"""Reserve native Harness sessions for a project paper or one of its sections."""
from uuid import uuid4

from app.backend.project_papers import PaperShelfStore


def _find_or_create(conn, table, scope):
    # Table and column names come from the two fixed session scopes below.
    columns = ", ".join(scope)
    where = " AND ".join(f"{column}=?" for column in scope)
    values = tuple(scope.values())
    row = conn.execute(f"SELECT session_id FROM {table} WHERE {where}", values).fetchone()
    if row is not None:
        return row["session_id"]
    session_id = "session-" + str(uuid4())
    marks = ", ".join("?" for _ in range(len(values) + 1))
    conn.execute(f"INSERT INTO {table} ({columns}, session_id) VALUES ({marks})", (*values, session_id))
    return session_id


def reserve(project_id, paper_id, *, section=None):
    shelf = PaperShelfStore()
    with shelf.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project = shelf.reading_member(conn, project_id, paper_id, write=True)
        scope = {"project_id": project_id, "paper_id": paper_id}
        if section is None:
            table = "project_paper_sessions"
            conn.execute("""CREATE TABLE IF NOT EXISTS project_paper_sessions (
                project_id TEXT NOT NULL, paper_id TEXT NOT NULL, session_id TEXT UNIQUE NOT NULL,
                PRIMARY KEY (project_id, paper_id)
            )""")
        else:
            table = "project_paper_section_sessions"
            scope["section"] = section
            conn.execute("""CREATE TABLE IF NOT EXISTS project_paper_section_sessions (
                project_id TEXT NOT NULL, paper_id TEXT NOT NULL, section TEXT NOT NULL,
                session_id TEXT UNIQUE NOT NULL, PRIMARY KEY (project_id, paper_id, section)
            )""")
        session_id = _find_or_create(conn, table, scope)
        return {**scope, "session_id": session_id, "workspace_dir": project["workspace_dir"]}
