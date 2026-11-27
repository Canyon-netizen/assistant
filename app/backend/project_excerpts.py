"""本课题在架文献的索引文本选段；不清洗文本或认定 PDF 保真。"""
import hashlib
import re
import sqlite3

from app.backend.project_papers import PaperShelfStore, _row, paper_id
from app.backend.research_projects import ProjectConflict, ProjectStorageError, identifier

MAX_EXCERPTS = 4
MAX_TEXT = 2400
MAX_SOURCE = 1000000
PAGE_SIZE = 8
PICK_KEYS = {'paper_id', 'chunk_id', 'start', 'end', 'source_sha256'}


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def sha(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def picks(value, ids):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_EXCERPTS:
        raise ValueError(f'原文选段须为 1 至 {MAX_EXCERPTS} 个')
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != PICK_KEYS:
            raise ValueError('选段须包含论文、块、字符边界与整块 SHA-256')
        paper_id(item['paper_id'])
        if (item['paper_id'] not in ids or type(item['chunk_id']) is not int
                or not 1 <= item['chunk_id'] <= 2**63-1
                or any(type(item[k]) is not int for k in ('start', 'end'))
                or not 0 <= item['start'] < item['end'] <= MAX_SOURCE
                or item['end']-item['start'] > MAX_TEXT or not sha(item['source_sha256'])):
            raise ValueError('选段身份、边界或指纹不符；须来自所选文献，每段至多 2400 字符')
        key = (item['paper_id'], item['chunk_id'], item['start'], item['end'])
        if key in seen:
            raise ValueError('不能重复选择相同原文选段')
        seen.add(key)
    return value


def _schema(source):
    from app.backend import library
    tables = library._tables(source)
    if 'chunks' not in tables:
        return False
    if not {'id', 'paper_id', 'seq', 'text', 'section'} <= library._columns(source, 'chunks'):
        raise ProjectStorageError('原文索引字段损坏，不能当作没有原文')
    return True


def _raw(row):
    if (type(row['seq']) is not int or row['seq'] < 0 or not isinstance(row['text'], str)
            or not row['text'].strip() or len(row['text']) > MAX_SOURCE
            or (row['section'] is not None and (not isinstance(row['section'], str) or len(row['section']) > 1000))):
        raise ProjectStorageError('原文块内容、序号或容量无法判读；未作为空原文')
    return row['text']


def read_selected(source, selected, ids):
    picks(selected, ids)
    if not _schema(source):
        raise ProjectConflict('原文索引已不存在，请重新选择')
    result = []
    for n, pick in enumerate(selected, 1):
        row = source.execute('SELECT id,paper_id,seq,text,section FROM chunks WHERE id=? AND paper_id=?',
                             (pick['chunk_id'], pick['paper_id'])).fetchone()
        if row is None:
            raise ProjectConflict('原文块已不存在或不属于所选论文，请重新选择')
        raw = _raw(row)
        if pick['source_sha256'] != digest(raw) or pick['end'] > len(raw):
            raise ProjectConflict('索引文本已变化，请重新读取并选择；未使用替代文本')
        text = raw[pick['start']:pick['end']]
        result.append(dict(pick, label='E'+str(n), paper_label='L'+str(ids.index(pick['paper_id'])+1),
                           seq=row['seq'], section=row['section'] or '', text=text,
                           excerpt_sha256=digest(text), basis='local_index_excerpt'))
    return result


def validate(items, ids):
    if not isinstance(items, list):
        raise ValueError('历史选段结构损坏')
    keys = PICK_KEYS | {'label', 'paper_label', 'seq', 'section', 'text', 'excerpt_sha256', 'basis'}
    selected = []
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict) or set(item) != keys:
            raise ValueError('历史选段字段损坏')
        selected.append({k:item[k] for k in PICK_KEYS})
        if (item['paper_id'] not in ids or item['label'] != 'E'+str(n)
                or item['paper_label'] != 'L'+str(ids.index(item['paper_id'])+1)
                or item['basis'] != 'local_index_excerpt' or type(item['seq']) is not int or item['seq'] < 0
                or not isinstance(item['section'], str) or len(item['section']) > 1000
                or not isinstance(item['text'], str) or not item['text'].strip()
                or type(item['start']) is not int or type(item['end']) is not int
                or item['end']-item['start'] != len(item['text'])
                or not sha(item['excerpt_sha256']) or digest(item['text']) != item['excerpt_sha256']):
            raise ValueError('历史选段身份、原文或指纹损坏')
    picks(selected, ids)
    return selected


def browse(pid, key, query='', offset=0, chunk_id=None, start=0):
    identifier(pid); paper_id(key)
    if not isinstance(query, str) or len(query) > 160 or any(ord(c) < 32 for c in query):
        raise ValueError('原文关键词最多 160 字符，不含控制字符')
    if type(offset) is not int or not 0 <= offset <= 200000:
        raise ValueError('原文分页位置不符')
    if (chunk_id is not None and (type(chunk_id) is not int or not 1 <= chunk_id <= 2**63-1)
            or type(start) is not int or not 0 <= start < MAX_SOURCE or (chunk_id is None and start != 0)):
        raise ValueError('原文块或窗口位置不符')
    store = PaperShelfStore()
    with store.connection() as conn:
        conn.execute('BEGIN')
        project = store.projects.read(conn, pid)
        row = conn.execute('SELECT * FROM project_papers WHERE project_id=? AND paper_id=?', (pid,key)).fetchone()
        if project['status'] != 'active' or row is None or _row(row)['state'] != 'active':
            raise ProjectConflict('请从当前活跃课题的在架文献选择原文')
        version = project['revision']
    from app.backend import library
    try:
        source = library._connect(library.db_path())
    except library._Degraded as exc:
        raise ProjectStorageError('原论文库不可读：'+exc.reason) from exc
    result = dict(project_id=pid, project_revision=version, paper_id=key, query=query,
                  offset=offset, limit=PAGE_SIZE, total=0, items=[], state='no_chunks')
    try:
        source.execute('BEGIN')
        if source.execute('SELECT id FROM papers WHERE id=?',(key,)).fetchone() is None:
            raise ProjectConflict('原论文已不存在，请重新读取文献架')
        if not _schema(source):
            return result
        where = 'paper_id=?' + (' AND id=?' if chunk_id is not None else ' AND instr(text,?)>0' if query else '')
        args = (key, chunk_id) if chunk_id is not None else (key, query) if query else (key,)
        result['total'] = source.execute('SELECT count(*) FROM chunks WHERE '+where, args).fetchone()[0]
        rows = source.execute('SELECT id,paper_id,seq,text,section FROM chunks WHERE '+where+
                              ' ORDER BY seq,id LIMIT ? OFFSET ?', args+(PAGE_SIZE,offset)).fetchall()
        if chunk_id is not None and not rows:
            raise ProjectConflict('原文块已不存在或不属于所选论文，请重新读取')
        for row in rows:
            raw = _raw(row)
            window_start = start if chunk_id is not None else max(0,raw.find(query)-400) if query else 0
            if window_start >= len(raw):
                raise ProjectConflict('原文窗口已超出当前块，请重新读取')
            end = min(len(raw),window_start+MAX_TEXT)
            selected = dict(paper_id=key,chunk_id=row['id'],start=window_start,end=end,source_sha256=digest(raw))
            picks([selected],[key])
            result['items'].append(dict(selection=selected,seq=row['seq'],section=row['section'] or '',
                                        text=raw[window_start:end],source_chars=len(raw),windowed=window_start>0 or end<len(raw)))
        result['state'] = 'available' if result['total'] else 'no_match' if query else 'no_chunks'
        return result
    except sqlite3.Error as exc:
        raise ProjectStorageError('索引文本读取失败') from exc
    finally:
        source.close()
