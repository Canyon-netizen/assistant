"""本地配额产物的增量全文索引与结构化审计查询。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
import unicodedata
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path, PureWindowsPath

from core import paths

try:
    import fcntl
except ImportError:  # Windows 通过单次 SQLite 写事务串行同步。
    fcntl = None

SUBDIR_TRACKS = {
    "new_problem_plans": "new_problem_plan",
    "project_advance": "project_advance",
    "divergent": "divergent_ideation",
    "project_mega_dossiers": "project_mega_dossier",
    "mega_code_audits": "codebase_mega_audit",
    "four_part_notes": "four_part_backfill",
    "ultra_dossiers": "ultra_dossier",
    "code_audits": "code_audit",
    "deep_dives": "deep_dive",
    "project_syntheses": "project_synthesis",
    "library_clusters": "library_cluster",
    "frontier_sweeps": "frontier_sweep", "nightly_ingests": "nightly_ingest",
    "iterative_directions": "iterative_research",
}

TRACK_LABELS = {
    "new_problem_plan": "新问题探索与实验草案",
    "project_mega_dossier": "课题 30 视角档案",
    "nightly_ingest": "夜间新论文简报",
    "divergent_ideation": "新课题发散推荐",
    "project_advance": "课题自治推进",
    "project_synthesis": "课题专题综合",
    "frontier_sweep": "前沿抢先核查",
    "deep_dive": "论文全文精读",
    "four_part_backfill": "论文四段速览",
    "codebase_mega_audit": "代码库深度审计",
    "code_audit": "代码审计（旧版）",
    "ultra_dossier": "全库兜底综述（#4）", "library_cluster": "文献聚类综述",
    "iterative_research": "方向多轮迭代深思", "trending_radar": "前沿热点雷达",
}

_AUDIT_TRACKS = {"codebase_mega_audit", "code_audit"}
_IGNORED_FILES = {
    "STATE.json", "TASK_LEDGER.jsonl", "WINDOW_LEDGER.jsonl",
    "DASHBOARD.md", "DAEMON.lock",
}
_SEVERITIES = ("P0", "P1", "P2", "P3")
_SEVERITY_ALIASES = {
    **{value.lower(): value for value in _SEVERITIES},
    "critical": "P0", "high": "P1", "medium": "P2", "low": "P3", "info": "P3",
}
_JSON_FENCE = re.compile(
    r"^ {0,3}(`{3,})[ \t]*json[ \t]*\r?\n(.*?)^ {0,3}\1`*[ \t]*\r?$",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U000323af]")
_CJK_RUN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U000323af]+")
_FTS_VERSION = "cjk_v1"
_BUSY_TIMEOUT_MS = 60_000
_BODY_CHARS = 60_000
_BATCH_SIZE = 200

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS knowledge_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT UNIQUE NOT NULL,
    track TEXT NOT NULL,
    title TEXT NOT NULL,
    project_hint TEXT NOT NULL DEFAULT '',
    mtime_ns INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    body TEXT NOT NULL,
    indexed_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    title, body, rel_path, track, project_hint,
    content='knowledge_docs', content_rowid='id', tokenize='unicode61'
);
DROP TRIGGER IF EXISTS knowledge_docs_insert;
DROP TRIGGER IF EXISTS knowledge_docs_delete;
DROP TRIGGER IF EXISTS knowledge_docs_update;
CREATE TABLE IF NOT EXISTS audit_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_rel_path TEXT NOT NULL REFERENCES knowledge_docs(rel_path) ON DELETE CASCADE,
    severity TEXT NOT NULL,
    severity_rank INTEGER NOT NULL,
    category TEXT NOT NULL,
    file_path TEXT NOT NULL,
    lines TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    issue TEXT NOT NULL,
    impact TEXT NOT NULL DEFAULT '',
    fix TEXT NOT NULL DEFAULT '',
    regression_test TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_severity_file ON audit_findings(severity_rank, file_path);
CREATE INDEX IF NOT EXISTS audit_doc_path ON audit_findings(doc_rel_path);
CREATE INDEX IF NOT EXISTS audit_dedup_doc ON audit_findings(dedup_key, doc_rel_path);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
COMMIT;
"""

_INSERT_DOC = """
INSERT INTO knowledge_docs(rel_path, track, title, project_hint, mtime_ns, size_bytes, body, indexed_at, source_id)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_UPDATE_DOC = """
UPDATE knowledge_docs
SET track=?, title=?, project_hint=?, mtime_ns=?, size_bytes=?, body=?, indexed_at=?, source_id=?
WHERE id=?
"""

_INSERT_FINDING = """
INSERT INTO audit_findings(
    doc_rel_path, severity, severity_rank, category, file_path, lines,
    symbol, issue, impact, fix, regression_test, dedup_key
) VALUES (
    :doc_rel_path, :severity, :severity_rank, :category, :file_path, :lines,
    :symbol, :issue, :impact, :fix, :regression_test, :dedup_key
)
"""


def resolve_quota_work_dir(quota_dir: str | Path | None = None) -> Path | None:
    resolvers = (
        lambda: quota_dir,
        lambda: os.environ.get("RA_QUOTA_WORK_DIR"),
        lambda: paths.resource_root() / "docs" / "minimax_quota_work",
        lambda: paths.data_root() / "minimax_quota_daemon",
    )
    for resolve in resolvers:
        try:
            candidate = resolve()
            if not candidate:
                continue
            path = Path(candidate).expanduser().resolve()
            if path.is_dir():
                return path
        except (OSError, ValueError, RuntimeError):
            continue
    return None


def index_db_path(db_path: str | Path | None = None) -> Path:
    path = Path(db_path) if db_path is not None else paths.data_root() / "quota_knowledge.db"
    return path.expanduser().resolve()


def _load_json(text: str):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _field(card: dict, *names: str) -> str:
    for name in names:
        value = card.get(name)
        if isinstance(value, str):
            # JSON 可以编码孤立代理字符，SQLite 文本需要有效的 UTF-8。
            value = value.encode("utf-8", errors="replace").decode("utf-8").strip()
            if value:
                return value
        elif type(value) is int:
            return str(value)
    return ""


def extract_audit_findings(rel_path: str, text: str) -> list[dict]:
    """解析结构化卡片并保留原文，去重键供跨文档归并使用。"""
    text = text.lstrip("\ufeff")
    payloads = [_load_json(text)] if text.lstrip().startswith(("[", "{")) else []
    payloads.extend(_load_json(match[2]) for match in _JSON_FENCE.finditer(text))
    findings = []
    for payload in payloads:
        cards = payload.get("findings") if isinstance(payload, dict) else payload
        if not isinstance(cards, list):
            continue
        for card in cards:
            if not isinstance(card, dict):
                continue
            file_path = _field(card, "file", "file_path")
            issue = _field(card, "issue", "description", "summary")
            if not file_path or not issue:
                continue
            severity = _SEVERITY_ALIASES.get(_field(card, "severity").lower(), "P3")
            category = _field(card, "category")
            lines = _field(card, "lines", "line")
            normalized_issue = " ".join(unicodedata.normalize("NFKC", issue).casefold().split())
            key = f"{file_path.lower()}|{lines}|{category.lower()}|{normalized_issue[:120]}"
            findings.append({
                "doc_rel_path": rel_path, "severity": severity,
                "severity_rank": _SEVERITIES.index(severity), "category": category,
                "file_path": file_path, "lines": lines, "issue": issue,
                "symbol": _field(card, "symbol"), "impact": _field(card, "impact"),
                "fix": _field(card, "fix"), "regression_test": _field(card, "regression_test"),
                "dedup_key": hashlib.sha256(key.encode()).hexdigest()[:24],
            })
    return findings


def _document_fields(path: Path, rel_path: str, track: str, text: str) -> tuple[str, str]:
    parts = rel_path.split("/")
    project_hint = parts[1] if len(parts) > 2 else parts[0]
    title = ""
    if path.suffix.lower() == ".json":
        value = _load_json(text)
        if isinstance(value, dict):
            title = _field(value, "title", "title_en")
            if track.startswith("project_"):
                project_hint = _field(value, "project_key", "project_id", "project_hint") or project_hint
    else:
        heading = re.search(r"^#[ \t]+([^\r\n]+)", text, re.MULTILINE)
        if heading:
            title = heading[1].strip()
        if track.startswith("project_"):
            project = re.search(r"^[ \t]*(?:课题|project(?:[_ ](?:key|id))?)[：:][ \t]*(.+)$",
                                text, re.MULTILINE | re.IGNORECASE)
            filename_key = re.match(r"(.+?)_(?:hypotheses|comparison|latex|review)_", path.stem)
            if project:
                project_hint = project[1].strip()
            elif len(parts) == 2 and filename_key:
                project_hint = filename_key[1]
    return title or path.stem, project_hint


def _valid_rel_path(rel_path: str) -> bool:
    return (
        bool(rel_path) and "\x00" not in rel_path and "\\" not in rel_path
        and not PureWindowsPath(rel_path).drive
        and all(part not in {"", ".", ".."} for part in rel_path.split("/"))
    )


def _walk_error(error: OSError) -> None:
    raise error


def _deliverables(root: Path):
    for directory, track in SUBDIR_TRACKS.items():
        base = root / directory
        if base.is_symlink() or not base.is_dir() or not base.resolve().is_relative_to(root):
            continue
        for folder, dirs, names in os.walk(base, onerror=_walk_error):
            folder = Path(folder)
            dirs[:] = sorted(name for name in dirs if not (folder / name).is_symlink())
            for name in sorted(names):
                path = folder / name
                if (path.suffix.lower() not in {".md", ".json"} or name in _IGNORED_FILES
                        or name.startswith("ACTIONABLE_CODE_AUDIT_REPORT.") or path.is_symlink()):
                    continue
                rel_path = path.relative_to(root).as_posix()
                if _valid_rel_path(rel_path) and path.resolve() == path:
                    yield path, rel_path, track


def _read_deliverable(root: Path, rel_path: str) -> tuple[str, os.stat_result] | None:
    # 逐级拒绝链接，避免扫描与打开之间的目录或文件替换越过根目录。
    parts = rel_path.split("/")
    try:
        if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in parts[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                    dir_fd=directory)
                    os.close(directory)
                    directory = child
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
            finally:
                os.close(directory)
        else:
            path = root.joinpath(*parts)
            if path.resolve() != path or not path.is_file():
                return None
            fd = os.open(path, os.O_RDONLY)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                return None
            data = stream.read()
            after = os.fstat(stream.fileno())
    except FileNotFoundError:
        return None
    if _fingerprint(before) != _fingerprint(after):
        return None
    return data.decode("utf-8-sig", errors="replace"), after


def _fingerprint(info: os.stat_result) -> tuple[int, int]:
    return info.st_mtime_ns, info.st_size


@contextmanager
def _sync_lock(db: Path):
    # WAL 读者无需拿锁。同步进程持锁跨越批次，避免不同扫描互相清理。
    lock_path = db.with_name(db.name + ".sync.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _cjk_segment(text: str) -> str:
    """按字切分 CJK 字符，供 FTS5 unicode61 索引与查询双侧一致使用。"""
    if not text or not _CJK.search(text):
        return text
    return re.sub(r"\s+", " ", _CJK.sub(r" \g<0> ", text)).strip()


def _fts_insert_row(
    conn: sqlite3.Connection, doc_id: int, title: str, body: str,
    rel_path: str, track: str, project_hint: str,
) -> None:
    conn.execute(
        "INSERT INTO knowledge_fts(rowid, title, body, rel_path, track, project_hint) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            int(doc_id),
            _cjk_segment(title),
            _cjk_segment(body),
            _cjk_segment(rel_path),
            track,
            _cjk_segment(project_hint),
        ),
    )


def _fts_delete_row(
    conn: sqlite3.Connection, doc_id: int, title: str, body: str,
    rel_path: str, track: str, project_hint: str,
) -> None:
    try:
        present = conn.execute(
            "SELECT 1 FROM knowledge_fts_docsize WHERE id=?", (int(doc_id),)
        ).fetchone()
    except sqlite3.DatabaseError:
        present = True
    if not present:
        return
    conn.execute(
        "INSERT INTO knowledge_fts(knowledge_fts, rowid, title, body, rel_path, track, project_hint) "
        "VALUES ('delete', ?, ?, ?, ?, ?, ?)",
        (
            int(doc_id),
            _cjk_segment(title),
            _cjk_segment(body),
            _cjk_segment(rel_path),
            track,
            _cjk_segment(project_hint),
        ),
    )


def _ensure_fts_cjk_index(conn: sqlite3.Connection) -> None:
    """将旧版未分词的 knowledge_fts 一次性升级为按字分段 CJK 索引。"""
    row = conn.execute("SELECT value FROM meta WHERE key=?", ("fts_version",)).fetchone()
    if row and row[0] == _FTS_VERSION:
        return
    conn.execute("INSERT INTO knowledge_fts(knowledge_fts) VALUES ('delete-all')")
    for doc_id, title, body, rel_path, track, project_hint in conn.execute(
        "SELECT id, title, body, rel_path, track, project_hint FROM knowledge_docs"
    ).fetchall():
        _fts_insert_row(conn, doc_id, title, body, rel_path, track, project_hint)
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", ("fts_version", _FTS_VERSION))


def _source_info_for_rel_path(rel_path: str) -> tuple[str, str]:
    rel = str(rel_path or "")
    if rel.startswith("harvester/"):
        parts = rel.split("/", 2)
        profile = parts[1] if len(parts) > 1 else "harvester"
        if profile.startswith("codex"):
            return "codex", "Codex"
        if profile.startswith("minimax"):
            return "minimax", "MiniMax"
        return profile, profile
    return "minimax", "MiniMax"


def _source_filter_sql(source: str | None) -> tuple[str, tuple]:
    if not source or source.strip().lower() in ("all", ""):
        return "1=1", ()
    s = source.strip().lower()
    if s == "codex":
        return "d.rel_path LIKE 'harvester/codex%'", ()
    if s == "minimax":
        return "(d.rel_path NOT LIKE 'harvester/%' OR d.rel_path LIKE 'harvester/minimax%')", ()
    escaped = _escape_like(s)
    return "d.rel_path LIKE ? ESCAPE '\\'", (f"harvester/{escaped}%",)


def _ensure_source_column(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(knowledge_docs)").fetchall()}
    if "source_id" not in cols:
        conn.execute("ALTER TABLE knowledge_docs ADD COLUMN source_id TEXT NOT NULL DEFAULT 'primary'")
        conn.execute(
            "UPDATE knowledge_docs SET source_id = 'harvester:' || "
            "substr(rel_path, 11, instr(substr(rel_path, 11), '/') - 1) "
            "WHERE rel_path LIKE 'harvester/%/%'"
        )


def _harvester_deliverable_roots(data_dir: Path | None = None) -> list[tuple[str, Path, str]]:
    base = (data_dir or paths.data_root()) / "harvester" / "deliverables"
    try:
        if base.is_symlink() or not base.is_dir():
            return []
        roots: list[tuple[str, Path, str]] = []
        for child in sorted(base.iterdir(), key=lambda p: p.name):
            if child.is_symlink() or not child.is_dir():
                continue
            roots.append((f"harvester:{child.name}", child.resolve(), f"harvester/{child.name}"))
        return roots
    except (OSError, ValueError, RuntimeError):
        return []


def _upsert_doc_with_fts(
    conn: sqlite3.Connection, rel_path: str, track: str, title: str,
    project_hint: str, mtime_ns: int, size_bytes: int, body: str, indexed_at: float,
    source_id: str = "primary",
) -> None:
    old = conn.execute(
        "SELECT id, title, body, rel_path, track, project_hint FROM knowledge_docs WHERE rel_path=?",
        (rel_path,),
    ).fetchone()
    if old is not None:
        doc_id = int(old[0])
        _fts_delete_row(conn, doc_id, old[1], old[2], old[3], old[4], old[5])
        conn.execute(
            _UPDATE_DOC,
            (track, title, project_hint, mtime_ns, size_bytes, body, indexed_at, source_id, doc_id),
        )
        _fts_insert_row(conn, doc_id, title, body, rel_path, track, project_hint)
    else:
        cur = conn.execute(
            _INSERT_DOC,
            (rel_path, track, title, project_hint, mtime_ns, size_bytes, body, indexed_at, source_id),
        )
        _fts_insert_row(conn, int(cur.lastrowid), title, body, rel_path, track, project_hint)


def _delete_docs_with_fts(conn: sqlite3.Connection, rel_paths) -> int:
    removed = 0
    for rel_path in rel_paths:
        old = conn.execute(
            "SELECT id, title, body, rel_path, track, project_hint FROM knowledge_docs WHERE rel_path=?",
            (rel_path,),
        ).fetchone()
        if old is None:
            continue
        _fts_delete_row(conn, int(old[0]), old[1], old[2], old[3], old[4], old[5])
        conn.execute("DELETE FROM knowledge_docs WHERE id=?", (int(old[0]),))
        removed += 1
    return removed


def _sync_single_source(
    conn: sqlite3.Connection, root: Path, *, source_id: str, rel_prefix: str,
    max_files: int, result: dict,
) -> None:
    meta_key = "work_dir" if source_id == "primary" else f"work_dir:{source_id}"
    previous_root = conn.execute("SELECT value FROM meta WHERE key=?", (meta_key,)).fetchone()
    if previous_root and previous_root[0] != str(root):
        if max_files:
            raise ValueError("更换配额产物目录时须执行完整同步。")
        stale_paths = [
            row[0] for row in conn.execute(
                "SELECT rel_path FROM knowledge_docs WHERE source_id=?", (source_id,)
            ).fetchall()
        ]
        result["removed"] += _delete_docs_with_fts(conn, stale_paths)
        if source_id == "primary":
            conn.execute("DELETE FROM meta WHERE key=?", ("last_sync_ts",))
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (meta_key, str(root)))
    existing = {path: (mtime, size) for path, mtime, size in conn.execute(
        "SELECT rel_path, mtime_ns, size_bytes FROM knowledge_docs WHERE source_id=?", (source_id,)
    )}
    changed = 0
    for path, rel_path, track in _deliverables(root):
        stored_rel = f"{rel_prefix}/{rel_path}" if rel_prefix else rel_path
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        if max_files and result["scanned"] >= max_files:
            break
        result["scanned"] += 1
        prior = existing.pop(stored_rel, None)
        if prior == _fingerprint(info):
            result["skipped"] += 1
            continue
        document = _read_deliverable(root, rel_path)
        if document is None:
            result["skipped"] += 1
            continue
        body, info = document
        title, project_hint = _document_fields(path, rel_path, track, body)
        findings = extract_audit_findings(stored_rel, body) if track in _AUDIT_TRACKS else []
        _upsert_doc_with_fts(
            conn, stored_rel, track, title, project_hint,
            *_fingerprint(info), body[:_BODY_CHARS], time.time(), source_id=source_id,
        )
        conn.execute("DELETE FROM audit_findings WHERE doc_rel_path=?", (stored_rel,))
        conn.executemany(_INSERT_FINDING, findings)
        result["updated" if prior is not None else "added"] += 1
        result["findings_extracted"] += len(findings)
        changed += 1
        if fcntl and changed % _BATCH_SIZE == 0:
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
    if max_files == 0 and existing:
        result["removed"] += _delete_docs_with_fts(conn, existing)


def sync_knowledge_index(quota_dir=None, db_path=None, *, max_files: int = 0,
                         source_id: str | None = None) -> dict:
    """刷新已变化的文档（支持多来源非破坏性共存），并在完整扫描后删除失效路径。"""
    if max_files < 0:
        raise ValueError("max_files 须为非负整数。")
    started = time.perf_counter()
    db = index_db_path(db_path)

    explicit_single = (quota_dir is not None) or (source_id is not None)
    sources: list[tuple[str, Path, str]] = []
    if explicit_single:
        root = resolve_quota_work_dir(quota_dir)
        if root is not None:
            sid = source_id or "primary"
            rel_prefix = "" if sid == "primary" else sid.replace(":", "/", 1)
            sources.append((sid, root, rel_prefix))
    else:
        primary_root = resolve_quota_work_dir(None)
        if primary_root is not None:
            sources.append(("primary", primary_root, ""))
        data_root = db.parent if db_path is not None else None
        sources.extend(_harvester_deliverable_roots(data_root))

    primary_dir_str = str(sources[0][1]) if sources else None
    result = dict(status="ok", work_dir=primary_dir_str, db_path=str(db),
                  scanned=0, added=0, updated=0, skipped=0, removed=0, findings_extracted=0,
                  sources_synced=[])
    if not sources:
        return {**result, "status": "unavailable", "indexed": db.is_file(),
                "duration_ms": round((time.perf_counter() - started) * 1000, 2)}

    db.parent.mkdir(parents=True, exist_ok=True)
    with (_sync_lock(db) if fcntl else nullcontext()), closing(
        sqlite3.connect(db, timeout=_BUSY_TIMEOUT_MS / 1000.0)
    ) as conn:
        conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(_SCHEMA)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_source_column(conn)
            _ensure_fts_cjk_index(conn)
            for sid, src_root, rel_prefix in sources:
                _sync_single_source(
                    conn, src_root, source_id=sid, rel_prefix=rel_prefix,
                    max_files=max_files, result=result,
                )
                result["sources_synced"].append(sid)
            conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", ("last_sync_ts", str(time.time())))
    return {**result, "indexed": True, "duration_ms": round((time.perf_counter() - started) * 1000, 2)}


def _open_reader_connection(db: Path) -> sqlite3.Connection | None:
    """只读打开索引库；WAL 缺 `-shm` 时安全回退到 `query_only=ON` 或 `immutable=1`。"""
    if not db.is_file():
        return None
    timeout = _BUSY_TIMEOUT_MS / 1000.0
    try:
        conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=timeout)
        try:
            conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return conn
        except sqlite3.OperationalError:
            conn.close()
            raise
    except (OSError, sqlite3.OperationalError, ValueError):
        # WAL 库只拷贝主文件（缺少 `-shm` 旁文件）时，`mode=ro` 无法建立共享内存索引。
        # 回退到普通连接并设 `PRAGMA query_only = ON`（禁止任何写入）；若目录只读无法建 `-shm`
        # 且没有未合并的 `-wal`，再回退 `immutable=1`。
        try:
            conn = sqlite3.connect(str(db), timeout=timeout)
            try:
                conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
                conn.execute("PRAGMA query_only = ON")
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                return conn
            except sqlite3.OperationalError:
                conn.close()
                raise
        except (OSError, sqlite3.OperationalError):
            wal = db.with_name(db.name + "-wal")
            if wal.is_file() and wal.stat().st_size > 0:
                raise
            conn = sqlite3.connect(
                db.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=timeout
            )
            try:
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                return conn
            except Exception:
                conn.close()
                raise


@contextmanager
def _reader(db_path):
    try:
        db = index_db_path(db_path)
    except (OSError, ValueError, RuntimeError):
        yield None
        return
    conn = _open_reader_connection(db)
    if conn is None:
        yield None
        return
    with closing(conn):
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        # WAL 初始化期间，读者也可收到空索引响应。
        ready = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type=? AND name=?", ("table", "knowledge_docs")
        ).fetchone()
        yield conn if ready else None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fallback_snippet(row: dict, phrase: str) -> str:
    title, body = row["title"], row.pop("body")
    for source in (body, title):
        match = re.search(re.escape(phrase), source, re.IGNORECASE)
        if match:
            start, end = match.span()
            return (("…" if start > 90 else "") + source[max(0, start - 90):start]
                    + "【" + source[start:end] + "】" + source[end:end + 140]
                    + ("…" if end + 140 < len(source) else ""))
    return body[:230]


def _build_snippet(title: str, body: str, terms: list[str], phrase: str = "") -> str:
    """在原文（未插空格）中定位并高亮命中词，避免 external-content CJK 分词导致 snippet 偏移。"""
    candidates: list[str] = []
    if phrase and not re.search(r"[\s*\":()]", phrase):
        candidates.append(phrase)
    for term in sorted(dict.fromkeys(t for t in terms if t), key=len, reverse=True):
        if term not in candidates:
            candidates.append(term)
    if not candidates:
        return body[:230]
    pattern = re.compile("|".join(re.escape(c) for c in candidates), re.IGNORECASE)
    for source in (body, title):
        match = pattern.search(source)
        if match:
            start, end = match.span()
            win_start = max(0, start - 90)
            win_end = min(len(source), end + 140)
            window = source[win_start:win_end]
            highlighted = pattern.sub(lambda m: "【" + m.group(0) + "】", window)
            return (("…" if win_start > 0 else "") + highlighted
                    + ("…" if win_end < len(source) else ""))
    return body[:230]


def _fts_query_expression(tokens: list[str], *, cjk_segmented: bool) -> str:
    if not cjk_segmented:
        return " AND ".join(f'"{token}"' for token in tokens)
    parts: list[str] = []
    for token in tokens:
        if not _CJK.search(token):
            parts.append(f'"{token}"')
            continue
        pos = 0
        for m in _CJK_RUN.finditer(token):
            if m.start() > pos:
                seg = token[pos:m.start()]
                if seg:
                    parts.append(f'"{seg}"')
            parts.append(f'"{_cjk_segment(m.group(0))}"')
            pos = m.end()
        if pos < len(token):
            tail = token[pos:]
            if tail:
                parts.append(f'"{tail}"')
    return " AND ".join(parts)


def _is_cjk_fts_ready(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", ("fts_version",)).fetchone()
        return bool(row and row[0] == _FTS_VERSION)
    except sqlite3.Error:
        return False


def _matches_cjk_phrase(row: dict, phrase: str) -> bool:
    """校验 CJK 查询字面子串（含标点如 `机器%学习`），过滤 unicode61 忽略标点造成的误召回。"""
    chunks = [seg for seg in phrase.split() if _CJK.search(seg)]
    if not chunks:
        return True
    haystack = "\n".join((
        row.get("title") or "",
        row.get("body") or "",
        row.get("rel_path") or "",
        row.get("project_hint") or "",
    )).casefold()
    return all(chunk.casefold() in haystack for chunk in chunks)


def search_knowledge(
    query: str, *, track: str | None = None, project_hint: str | None = None,
    source: str | None = None, limit: int = 20, db_path=None, quota_dir=None, auto_sync: bool = False,
) -> dict:
    if auto_sync:
        sync_knowledge_index(quota_dir, db_path)
    if limit < 1:
        raise ValueError("limit 须为正整数。")
    tokens = re.findall(r"[^\W_]+", query)
    with _reader(db_path) as conn:
        result = {"status": "ok", "indexed": conn is not None, "query": query,
                  "results": [], "search_mode": None}
        if conn is None or not tokens:
            return result
        fields = "d.rel_path, d.track, d.title, d.project_hint"
        src_sql, src_params = _source_filter_sql(source)
        filters = f"AND (? IS NULL OR d.track=?) AND (? IS NULL OR d.project_hint=?) AND ({src_sql})"
        phrase = query.strip(' \t\r\n*":-()')
        cjk_fts = _is_cjk_fts_ready(conn)
        has_cjk = bool(_CJK.search(phrase))
        expression = _fts_query_expression(tokens, cjk_segmented=cjk_fts)

        if cjk_fts:
            fetch_limit = max(limit * 5, 100) if has_cjk else limit
            rows = conn.execute(f"""
                SELECT {fields}, d.body, bm25(knowledge_fts) AS score
                FROM knowledge_fts JOIN knowledge_docs d ON d.id=knowledge_fts.rowid
                WHERE knowledge_fts MATCH ? {filters}
                ORDER BY score, d.rel_path LIMIT ?
            """, (expression, track, track, project_hint, project_hint, *src_params, fetch_limit)).fetchall()
            items: list[dict] = []
            for row in rows:
                item = dict(row)
                if has_cjk and not _matches_cjk_phrase(item, phrase):
                    continue
                body = item.pop("body")
                src_key, src_label = _source_info_for_rel_path(item["rel_path"])
                item["source"] = src_key
                item["source_label"] = src_label
                item["track_label"] = TRACK_LABELS.get(item["track"], item["track"])
                item["snippet"] = _build_snippet(
                    item["title"], body, tokens, phrase=phrase if has_cjk else "",
                )
                items.append(item)
                if len(items) >= limit:
                    break
            result["results"] = items
            result["search_mode"] = "fts5"
            return result

        # 旧版未迁移索引库：沿用既有 FTS5 + CJK LIKE 回退（调用 sync_knowledge_index 自动升级）
        params = (track, track, project_hint, project_hint, *src_params, limit)
        rows = conn.execute(f"""
            SELECT {fields}, bm25(knowledge_fts) AS score,
                   snippet(knowledge_fts, 1, '【', '】', '…', 28) AS snippet
            FROM knowledge_fts JOIN knowledge_docs d ON d.id=knowledge_fts.rowid
            WHERE knowledge_fts MATCH ? {filters}
            ORDER BY score, d.rel_path LIMIT ?
        """, (expression, *params)).fetchall()
        result["results"] = [
            {**dict(row), "source": _source_info_for_rel_path(row["rel_path"])[0],
             "source_label": _source_info_for_rel_path(row["rel_path"])[1],
             "track_label": TRACK_LABELS.get(row["track"], row["track"])}
            for row in rows
        ]
        result["search_mode"] = "fts5"
        if not rows and has_cjk:
            pattern = f"%{_escape_like(phrase)}%"
            rows = conn.execute(f"""
                SELECT {fields}, d.body, NULL AS score
                FROM knowledge_docs d
                WHERE (d.title LIKE ? ESCAPE '\\' OR d.body LIKE ? ESCAPE '\\') {filters}
                ORDER BY d.rel_path LIMIT ?
            """, (pattern, pattern, *params))
            for row in rows:
                item = dict(row)
                src_key, src_label = _source_info_for_rel_path(item["rel_path"])
                item["source"] = src_key
                item["source_label"] = src_label
                item["track_label"] = TRACK_LABELS.get(item["track"], item["track"])
                item["snippet"] = _fallback_snippet(item, phrase)
                result["results"].append(item)
            result["search_mode"] = "like"
        return result


def get_knowledge_document(rel_path: str, *, quota_dir=None, db_path=None,
                           max_chars: int = _BODY_CHARS) -> dict:
    if not _valid_rel_path(rel_path):
        raise ValueError("须使用配额产物目录内的 POSIX 相对路径。")
    if max_chars < 0:
        raise ValueError("max_chars 须为非负整数。")
    with _reader(db_path) as conn:
        if conn is None:
            return {"status": "ok", "indexed": False, "document": None}
        row = conn.execute("""
            SELECT rel_path, track, title, project_hint, mtime_ns, size_bytes, indexed_at,
                   body
            FROM knowledge_docs WHERE rel_path=?
        """, (rel_path,)).fetchone()
        document = dict(row) if row else None
        if document is not None:
            document["body"] = document["body"][:max_chars]
            src_key, src_label = _source_info_for_rel_path(document["rel_path"])
            document["source"] = src_key
            document["source_label"] = src_label
            document["track_label"] = TRACK_LABELS.get(document["track"], document["track"])
        return {"status": "ok" if row else "not_found", "indexed": True,
                "document": document}


def knowledge_summary(*, db_path=None, quota_dir=None) -> dict:
    root = resolve_quota_work_dir(quota_dir)
    try:
        db = index_db_path(db_path)
        db_exists = db.is_file()
    except (OSError, ValueError, RuntimeError):
        db_exists = False
    with _reader(db_path) as conn:
        status = "unavailable" if (conn is None and root is None) else "ok"
        result = dict(status=status, indexed=conn is not None, db_exists=db_exists,
                      total_docs=0, by_track={}, by_source={}, track_labels=dict(TRACK_LABELS),
                      total_audit_findings=0, deduplicated_audit_findings=0,
                      by_severity=dict.fromkeys(_SEVERITIES, 0),
                      last_sync_ts=None, work_dir=str(root) if root else None)
        if conn is None:
            return result
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        counts = dict(conn.execute("SELECT track, COUNT(*) FROM knowledge_docs GROUP BY track"))
        result["by_track"] = counts
        result["total_docs"] = sum(counts.values())
        codex_cnt = conn.execute("SELECT COUNT(*) FROM knowledge_docs WHERE rel_path LIKE 'harvester/codex%'").fetchone()[0]
        minimax_cnt = conn.execute(
            "SELECT COUNT(*) FROM knowledge_docs WHERE rel_path NOT LIKE 'harvester/%' OR rel_path LIKE 'harvester/minimax%'"
        ).fetchone()[0]
        by_src = {}
        if minimax_cnt:
            by_src["minimax"] = minimax_cnt
        if codex_cnt:
            by_src["codex"] = codex_cnt
        result["by_source"] = by_src
        result["total_audit_findings"] = conn.execute("SELECT COUNT(*) FROM audit_findings").fetchone()[0]
        for rank, count in conn.execute("""
            SELECT min_rank, COUNT(*) FROM (
                SELECT MIN(severity_rank) AS min_rank FROM audit_findings GROUP BY dedup_key
            ) GROUP BY min_rank
        """):
            result["by_severity"][_SEVERITIES[rank]] = count
        result["deduplicated_audit_findings"] = sum(result["by_severity"].values())
        result["last_sync_ts"] = float(meta["last_sync_ts"]) if "last_sync_ts" in meta else None
        result["work_dir"] = meta.get("work_dir", result["work_dir"])
        return result


def list_audit_findings(
    *, severity: str | None = None, category: str | None = None, file_prefix: str | None = None,
    deduplicate: bool = True, limit: int = 50, db_path=None,
) -> dict:
    if limit < 1:
        raise ValueError("limit 须为正整数。")
    if severity is not None:
        severity = _SEVERITY_ALIASES.get(severity.strip().lower())
        if severity is None:
            raise ValueError("severity 须为 P0、P1、P2 或 P3。")
    prefix = _escape_like(file_prefix) + "%" if file_prefix is not None else None
    params = (severity, severity, category, category, prefix, prefix)
    filtered = """
        SELECT * FROM audit_findings
        WHERE (? IS NULL OR severity=?) AND (? IS NULL OR category = ? COLLATE NOCASE)
          AND (? IS NULL OR file_path LIKE ? ESCAPE '\\')
    """
    order = "severity_rank, file_path, doc_rel_path, id"
    ranked = f"""
        SELECT *, ROW_NUMBER() OVER (PARTITION BY dedup_key ORDER BY {order}) AS position,
                  COUNT(*) OVER (PARTITION BY dedup_key) AS occurrences
        FROM filtered
    """ if deduplicate else "SELECT *, 1 AS occurrences, 1 AS position FROM filtered"
    cte = f"WITH filtered AS ({filtered}), ranked AS ({ranked})"
    with _reader(db_path) as conn:
        result = dict(status="ok", indexed=conn is not None, findings=[], total=0,
                      by_severity_category={value: {} for value in _SEVERITIES})
        if conn is None:
            return result
        for level, kind, count in conn.execute(f"""
            {cte} SELECT severity, category, COUNT(*) FROM ranked WHERE position=1
            GROUP BY severity, category ORDER BY severity, category
        """, params):
            result["by_severity_category"][level][kind] = count
            result["total"] += count
        for row in conn.execute(f"""
            {cte} SELECT * FROM ranked WHERE position=1 ORDER BY {order} LIMIT ?
        """, (*params, limit)):
            item = dict(row)
            item.pop("position")
            if deduplicate:
                item["source_docs"] = [source[0] for source in conn.execute(f"""
                    SELECT DISTINCT doc_rel_path FROM ({filtered}) WHERE dedup_key=?
                    ORDER BY doc_rel_path LIMIT 5
                """, (*params, item["dedup_key"]))]
            else:
                item["source_docs"] = [item["doc_rel_path"]]
            result["findings"].append(item)
        return result


def _body_excerpt(body: str, limit: int = 220) -> str:
    lines = []
    for raw in str(body or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        lines.append(line)
        if sum(len(item) for item in lines) >= limit:
            break
    text = " ".join(lines) or str(body or "").strip()
    return (text[:limit - 1].rstrip() + "…") if len(text) > limit else text


def list_knowledge_documents(
    *, track: str | None = None, project_hint: str | None = None,
    project_id: str | None = None, source: str | None = None,
    limit: int = 30, offset: int = 0, db_path=None,
) -> dict:
    """按最新修改时间免关键词浏览本地配额产物，支持按赛道、来源或课题 ID 筛选。"""
    if limit < 1:
        raise ValueError("limit 须为正整数。")
    if offset < 0:
        raise ValueError("offset 须为非负整数。")
    clean_pid = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    pid_like = f"%{_escape_like(clean_pid)}%" if clean_pid else None
    with _reader(db_path) as conn:
        result = {
            "status": "ok",
            "indexed": conn is not None,
            "total": 0,
            "items": [],
            "track_labels": dict(TRACK_LABELS),
        }
        if conn is None:
            return result
        src_sql, src_params = _source_filter_sql(source)
        where = (
            "WHERE (? IS NULL OR d.track = ?) "
            "AND (? IS NULL OR d.project_hint = ?) "
            "AND (? IS NULL OR d.rel_path LIKE ? ESCAPE '\\' OR d.project_hint LIKE ? ESCAPE '\\') "
            f"AND ({src_sql})"
        )
        params = (track, track, project_hint, project_hint, pid_like, pid_like, pid_like, *src_params)
        result["total"] = conn.execute(f"SELECT COUNT(*) FROM knowledge_docs d {where}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT d.rel_path, d.track, d.title, d.project_hint, d.mtime_ns, d.size_bytes, d.body
            FROM knowledge_docs d
            {where}
            ORDER BY d.mtime_ns DESC, d.rel_path DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            body = item.pop("body", "")
            src_key, src_label = _source_info_for_rel_path(item["rel_path"])
            item["source"] = src_key
            item["source_label"] = src_label
            item["track_label"] = TRACK_LABELS.get(item["track"], item["track"])
            item["excerpt"] = _body_excerpt(body)
            items.append(item)
        result["items"] = items
        return result


def _readonly_sqlite_rows(db_file: Path, sql: str, params=()) -> list[dict]:
    if not db_file.is_file():
        return []
    conn = _open_reader_connection(db_file)
    if conn is None:
        return []
    try:
        with closing(conn):
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
    except (OSError, sqlite3.Error):
        return []


def summarize_project_progress(
    *, project_id: str | None = None, db_path=None, data_dir=None,
) -> dict:
    """聚合各活跃科研课题的 MiniMax 文献消化、深度档案、夜间简报与发散新课题进度。"""
    root = Path(data_dir).expanduser().resolve() if data_dir is not None else paths.data_root()
    clean_pid = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    projects_db = root / "research_projects.db"
    state_db = root / "assistant_state.db"

    if clean_pid:
        raw_projects = _readonly_sqlite_rows(
            projects_db,
            "SELECT id, title, stage, status, updated_at FROM research_projects WHERE id = ?",
            (clean_pid,),
        )
    else:
        raw_projects = _readonly_sqlite_rows(
            projects_db,
            "SELECT id, title, stage, status, updated_at FROM research_projects "
            "WHERE status = 'active' ORDER BY updated_at DESC, id",
        )

    attached: dict[str, list[str]] = {}
    for row in _readonly_sqlite_rows(
        projects_db,
        "SELECT project_id, paper_id FROM project_papers WHERE state = 'active' OR state IS NULL",
    ):
        attached.setdefault(str(row["project_id"]), []).append(str(row["paper_id"]))

    deep_noted = {
        str(r["paper_id"])
        for r in _readonly_sqlite_rows(
            state_db, "SELECT DISTINCT paper_id FROM paper_notes WHERE kind = 'deep-dive'",
        )
    }
    four_noted = {
        str(r["paper_id"])
        for r in _readonly_sqlite_rows(
            state_db, "SELECT DISTINCT paper_id FROM paper_notes WHERE kind = 'four-part'",
        )
    }

    result = {
        "status": "ok",
        "indexed": False,
        "last_sync_ts": None,
        "projects": [],
        "divergent": {"total_docs": 0, "recent": []},
        "track_labels": dict(TRACK_LABELS),
    }

    with _reader(db_path) as conn:
        result["indexed"] = conn is not None
        if conn is not None:
            meta = dict(conn.execute("SELECT key, value FROM meta"))
            result["last_sync_ts"] = float(meta["last_sync_ts"]) if "last_sync_ts" in meta else None

            div_count = conn.execute(
                "SELECT COUNT(*) FROM knowledge_docs WHERE track = 'divergent_ideation'"
            ).fetchone()[0]
            div_rows = conn.execute(
                """
                SELECT rel_path, track, title, mtime_ns, body
                FROM knowledge_docs
                WHERE track = 'divergent_ideation'
                ORDER BY mtime_ns DESC, rel_path DESC
                LIMIT 8
                """
            ).fetchall()
            result["divergent"] = {
                "total_docs": div_count,
                "recent": [
                    {
                        "rel_path": r["rel_path"],
                        "track": r["track"],
                        "track_label": TRACK_LABELS.get(r["track"], r["track"]),
                        "title": r["title"],
                        "mtime_ns": r["mtime_ns"],
                        "excerpt": _body_excerpt(r["body"]),
                    }
                    for r in div_rows
                ],
            }

        for proj in raw_projects:
            pid = str(proj["id"])
            pids = attached.get(pid, [])
            pid_set = set(pids)
            entry = {
                "project_id": pid,
                "title": proj["title"],
                "stage": proj.get("stage") or "",
                "status": proj.get("status") or "active",
                "papers_total": len(pid_set),
                "deep_dive_count": len(pid_set & deep_noted),
                "four_part_count": len(pid_set & four_noted),
                "mega_dossier_count": 0,
                "nightly_brief_count": 0,
                "total_project_docs": 0,
                "by_track": {},
                "latest_mtime_ns": None,
                "latest_exec_brief": None,
                "latest_scoop_alert": None,
                "recent_docs": [],
            }
            if conn is not None:
                like_pat = f"%{_escape_like(pid)}%"
                track_rows = conn.execute(
                    """
                    SELECT track, COUNT(*) AS cnt, MAX(mtime_ns) AS mx
                    FROM knowledge_docs
                    WHERE rel_path LIKE ? ESCAPE '\\' OR project_hint LIKE ? ESCAPE '\\'
                    GROUP BY track
                    """,
                    (like_pat, like_pat),
                ).fetchall()
                max_mtime = None
                for trow in track_rows:
                    tname, cnt, mx = trow["track"], int(trow["cnt"]), trow["mx"]
                    entry["by_track"][tname] = cnt
                    entry["total_project_docs"] += cnt
                    if mx is not None and (max_mtime is None or mx > max_mtime):
                        max_mtime = mx
                entry["mega_dossier_count"] = entry["by_track"].get("project_mega_dossier", 0)
                entry["nightly_brief_count"] = entry["by_track"].get("nightly_ingest", 0)
                entry["latest_mtime_ns"] = max_mtime

                for field_name, suffix in (
                    ("latest_exec_brief", "%/06_nightly_exec_brief.md"),
                    ("latest_scoop_alert", "%/01_scoop_alert.md"),
                ):
                    hit = conn.execute(
                        """
                        SELECT rel_path, title, mtime_ns, body
                        FROM knowledge_docs
                        WHERE track = 'nightly_ingest'
                          AND (rel_path LIKE ? ESCAPE '\\' OR project_hint LIKE ? ESCAPE '\\')
                          AND rel_path LIKE ?
                        ORDER BY rel_path DESC, mtime_ns DESC
                        LIMIT 1
                        """,
                        (like_pat, like_pat, suffix),
                    ).fetchone()
                    if hit is not None:
                        entry[field_name] = {
                            "rel_path": hit["rel_path"],
                            "title": hit["title"],
                            "mtime_ns": hit["mtime_ns"],
                            "excerpt": _body_excerpt(hit["body"], 260),
                        }

                recent_rows = conn.execute(
                    """
                    SELECT rel_path, track, title, mtime_ns, body
                    FROM knowledge_docs
                    WHERE rel_path LIKE ? ESCAPE '\\' OR project_hint LIKE ? ESCAPE '\\'
                    ORDER BY mtime_ns DESC, rel_path DESC
                    LIMIT 6
                    """,
                    (like_pat, like_pat),
                ).fetchall()
                entry["recent_docs"] = [
                    {
                        "rel_path": r["rel_path"],
                        "track": r["track"],
                        "track_label": TRACK_LABELS.get(r["track"], r["track"]),
                        "title": r["title"],
                        "mtime_ns": r["mtime_ns"],
                        "excerpt": _body_excerpt(r["body"], 160),
                    }
                    for r in recent_rows
                ]
            result["projects"].append(entry)
    return result


def build_knowledge_context_snippet(query: str, *, project_hint: str | None = None,
                                    max_chars: int = 4000, db_path=None) -> str:
    results = search_knowledge(query, project_hint=project_hint, limit=5, db_path=db_path)
    blocks = []
    remaining = max_chars
    for row in results["results"]:
        label = f'[{len(blocks) + 1}] {row["title"]} — {row["rel_path"]}\n'
        budget = remaining - len(label) - (2 if blocks else 0)
        if budget <= 0:
            break
        snippet = row["snippet"]
        if len(snippet) > budget:
            snippet = snippet[:budget - 1].rstrip() + "…"
        block = label + snippet
        blocks.append(block)
        remaining -= len(block) + (2 if len(blocks) > 1 else 0)
    return "\n\n".join(blocks)
