"""个人科研插件共用的输入解析和输出格式。"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


def decode(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def text(value):
    return value.strip() if isinstance(value, str) else ""


def entries(value, *, split_commas=False):
    value = decode(value)
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, dict):
        return [value]
    if isinstance(value, str) and value.strip().casefold() not in {"none", "null"}:
        separators = r"[,，\n;；]+" if split_commas else r"[\n;；]+"
        lines = re.split(separators, value)
        return [line for part in lines
                if (line := re.sub(r"^\s*(?:[-*•]\s+|\d+[.)、]\s*)", "", part).strip())]
    return []


def integer(value, default):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def table(headers, rows):
    def line(values):
        cells = [str(value).replace("|", r"\|").replace("\r", " ").replace("\n", " ")
                 for value in values]
        return "| " + " | ".join(cells) + " |"

    return [line(headers), line(["---"] * len(headers)),
            *(line(row) for row in rows)]


def read_only(path):
    path = Path(path)
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def dispatch(name, run, keys, kwargs):
    try:
        return run(**{key: kwargs[key] for key in keys if key in kwargs})
    except Exception as exc:
        return {"error": f"{name} 执行失败：{type(exc).__name__}: {exc}"}


def project_shelf(project_id):
    from app.backend.project_papers import PaperShelfStore
    from app.backend.research_projects import identifier

    shelf = PaperShelfStore()
    identifier(project_id)
    with read_only(shelf.projects.path) as conn:
        shelf.projects.read(conn, project_id)
        return [row for row in shelf._rows(conn, project_id) if row["state"] == "active"]
