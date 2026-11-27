"""任务的已核对论文来源；只读本机扫描，不重新检索或推断阅读状态。"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit


class TaskSourceError(RuntimeError):
    """来源或创建回执损坏，不能当成没有记录。"""


def reference(value):
    if (not isinstance(value, dict) or set(value) != {'kind', 'scan_id', 'paper_id'}
            or value.get('kind') != 'paper_scan'
            or not isinstance(value.get('paper_id'), str) or not 1 <= len(value['paper_id']) <= 300
            or (value.get('scan_id') is not None and (not isinstance(value['scan_id'], str)
                or not re.fullmatch(r'[a-f0-9]{32}', value['scan_id'])))):
        raise ValueError('论文来源须为 paper_scan、扫描号（旧版可为 null）和实际论文 ID')
    return dict(value)


def safe_url(value):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password:
            return None
    except ValueError:
        return None
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def resolve(value):
    from app.backend.paper_reading import scan_result, ReadingStoreError
    from app.backend.paper_scans import ScanStoreError
    ref = reference(value)
    try:
        result = scan_result(ref['scan_id'])
    except (ReadingStoreError, ScanStoreError, ValueError, TypeError) as e:
        raise TaskSourceError('扫描来源不可用：' + str(e)) from e
    # latest 接口不能把已登记的新扫描冒充无号旧版；前端须携带实际扫描号。
    if ref['scan_id'] is None and result.get('scan_id'):
        raise ValueError('请携带本次结果的实际扫描号')
    paper = next((p for p in result.get('papers', []) if p['id'] == ref['paper_id']), None)
    if paper is None:
        raise KeyError('论文不在指定扫描中')
    if not isinstance(paper.get('title'), str) or not paper['title'].strip():
        raise TaskSourceError('论文来源缺少可判读的标题')
    return dict(ref, title=paper['title'], url=safe_url(paper.get('url')),
                scan_date=result.get('date') if isinstance(result.get('date'), str) else None,
                result_digest=fingerprint(result))


def read(conn, tid, *, expected=False):
    try:
        row = conn.execute('SELECT snapshot FROM task_paper_sources WHERE task_id=?', (tid,)).fetchone()
        if row is None:
            if expected:
                raise TaskSourceError('任务的已登记来源记录缺失')
            return {'source': None, 'source_status': 'none', 'source_reason': ''}
        source = json.loads(row[0]); reference({k: source.get(k) for k in ('kind', 'scan_id', 'paper_id')})
        if (set(source) != {'kind', 'scan_id', 'paper_id', 'title', 'url', 'scan_date', 'result_digest'}
                or not isinstance(source['title'], str) or not source['title'].strip()
                or (source['url'] is not None and safe_url(source['url']) != source['url'])
                or (source['scan_date'] is not None and not isinstance(source['scan_date'], str))
                or not isinstance(source['result_digest'], str) or not re.fullmatch(r'[a-f0-9]{64}', source['result_digest'])):
            raise TaskSourceError('任务来源无法判读')
        return {'source': source, 'source_status': 'ok', 'source_reason': ''}
    except (ValueError, TypeError, AttributeError, TaskSourceError) as e:
        return {'source': None, 'source_status': 'unavailable', 'source_reason': str(e)}


def availability(source):
    if source['scan_id'] is None:
        return {'archive_status': 'snapshot_only', 'reason': '旧版结果没有扫描号，仅保留创建时的来源信息。', 'job': None}
    try:
        current = resolve({k: source[k] for k in ('kind', 'scan_id', 'paper_id')})
        if current['result_digest'] != source['result_digest']:
            raise TaskSourceError('归档内容与创建任务时的快照已不同')
        from app.backend.paper_scans import ScanService
        return {'archive_status': 'available', 'reason': '', 'job': ScanService().read(source['scan_id'])['job']}
    except Exception as e:
        # 可判读的已存来源仍返回；不能靠抓取或最新结果补冒原归档。
        return {'archive_status': 'unavailable', 'reason': '%s: %s' % (type(e).__name__, e), 'job': None}
