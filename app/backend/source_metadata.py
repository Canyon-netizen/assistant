"""只读补全当轮来源的书目快照，缺字段不猜，不触发建表或索引。"""
import json
import sqlite3
from pathlib import Path


def bibliography_snapshot(db_path, paper_ids):
    ids = list(dict.fromkeys(str(pid) for pid in paper_ids if pid))[:128]
    if not ids:
        return {}, "no_sources"
    conn = None
    try:
        path = Path(db_path).resolve()
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        conn.execute("PRAGMA query_only=ON")
        available = {row[1] for row in conn.execute('PRAGMA table_info(papers)')}
        columns = [k for k in ('id', 'title', 'url', 'year', 'doi', 'arxiv_id', 'authors', 'meta_json') if k in available]
        if 'id' not in columns:
            return {}, "unavailable"
        slots = ','.join('?' * len(ids))
        out = {}
        for values in conn.execute(f"SELECT {','.join(columns)} FROM papers WHERE id IN ({slots})", ids):
            row = dict(zip(columns, values))
            try:
                meta = json.loads(row.get('meta_json') or '{}')
                if not isinstance(meta, dict):
                    meta = {}
            except (ValueError, TypeError):
                meta = {}
            data = {"status": "available"}
            for key in ('url', 'doi', 'arxiv_id'):
                value = row.get(key) or meta.get(key)
                if isinstance(value, str) and value.strip():
                    data[key] = value.strip()[:2000]
            title = row.get('title')
            if isinstance(title, str) and title.strip():
                data['title'] = title[:2000]
                data['title_limited'] = len(title) > 2000
            year = row.get('year') or meta.get('year')
            if (type(year) is int and 1000 <= year <= 9999) or (isinstance(year, str) and year.isdigit() and len(year) == 4):
                data['year'] = int(year)
            authors = row.get('authors') or meta.get('authors')
            if isinstance(authors, str):
                try:
                    authors = json.loads(authors)
                except ValueError:
                    authors = None
            if isinstance(authors, list):
                names = [a if isinstance(a, str) else a.get('name') if isinstance(a, dict) else '' for a in authors]
                data['authors'] = [name.strip()[:200] for name in names if isinstance(name, str) and name.strip()][:100]
                data['authors_limited'] = len(names) > 100 or any(isinstance(name, str) and len(name.strip()) > 200 for name in names)
            out[str(row['id'])] = data
        # 老 schema 的独立作者表；没有就保留已有 JSON，不能令网址一起丢失。
        try:
            rows = conn.execute(f"SELECT pa.paper_id, a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id WHERE pa.paper_id IN ({slots}) ORDER BY pa.position", ids)
            names = {}
            for pid, name in rows:
                if isinstance(name, str) and name.strip():
                    names.setdefault(str(pid), []).append(name.strip())
            for pid, authors in names.items():
                if pid in out and not out[pid].get('authors'):
                    out[pid]['authors'] = [a[:200] for a in authors[:100]]
                    out[pid]['authors_limited'] = len(authors) > 100 or any(len(a) > 200 for a in authors)
        except sqlite3.Error:
            pass
        return out, "available"
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {}, "unavailable"
    finally:
        if conn is not None:
            conn.close()
