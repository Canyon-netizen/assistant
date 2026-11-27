"""C-022-3：只核验本条回复所引来源的官方元数据，不使用模型。"""
import asyncio
import json
import threading
import time
import uuid
from datetime import datetime

from agents import CitationIdentityVerifier
from app.backend.citation_audit import _number, _prose
from app.backend.claim_review import _target
from app.backend.session import get_store
import re

MAX_SOURCES = 16
BUDGET_SECONDS = 20
SCOPE = ("仅核验本条保存来源的 DOI/arXiv 标识或受支持的官方论文页面与题名；"
         "列出作者、年份的实际比较范围。未找到不代表不存在；元数据一致不认证全文、研究结论、质量或撤稿状态。")
_guard = threading.Lock()
_running = set()


def prepare(message):
    text = message['content'][:64_000]
    markers = [m[1] for m in re.finditer(r'\[([0-9]+)\]', _prose(text))]
    numbers = list(dict.fromkeys(_number(marker) for marker in markers))
    numbers = [n for n in numbers if n is not None]
    grouped = {}
    for source in message.get('sources') or []:
        if isinstance(source, dict) and _number(source.get('n')) is not None:
            grouped.setdefault(_number(source['n']), []).append(source)
    entries = []
    for n in numbers[:MAX_SOURCES]:
        rows = grouped.get(n, [])
        entries.append({'n': n, 'source': rows[0] if len(rows) == 1 else None,
                        'status': 'unknown', 'reason': '' if len(rows) == 1 else '编号缺失或重复，无法定位本条来源', 'checks': []})
    coverage = {'included': len(entries), 'cited_numbers': len(numbers), 'omitted_numbers': max(0, len(numbers) - MAX_SOURCES),
                'invalid_markers': sum(_number(marker) is None for marker in markers),
                'omitted_characters': max(0, len(message['content']) - 64_000),
                'uncited_sources': sum(len(rows) for n, rows in grouped.items() if n not in numbers),
                'max_sources': MAX_SOURCES, 'budget_seconds': BUDGET_SECONDS}
    return entries, coverage


def cached_report(message, fingerprint):
    report = message.get('source_verification')
    return report if isinstance(report, dict) and report.get('fingerprint') == fingerprint else None


def run_verification(body, store=None):
    store = store or get_store()
    sid, index, message, fingerprint = _target(store, body)
    key = (str(store.dir.resolve()), sid, index)
    with _guard:
        if key in _running or len(_running) >= 2:
            return {'status': 'busy', 'error': '来源核验正在运行，请稍后重试'}
        _running.add(key)
    try:
        rows, coverage = prepare(message)
        verifier = CitationIdentityVerifier()
        deadline = time.monotonic() + BUDGET_SECONDS
        entries = []
        for row in rows:
            source = row.pop('source')
            if source is not None:
                row['saved_source'] = {k: source.get(k) for k in ('paper_id', 'title', 'title_en', 'url', 'bibliography')}
                row.update(verifier.verify(source, deadline))
            entries.append(row)
        report = {'version': 1, 'report_id': uuid.uuid4().hex, 'fingerprint': fingerprint,
                  'created_at': datetime.now().isoformat(timespec='seconds'), 'scope': SCOPE,
                  'coverage': coverage, 'entries': entries,
                  'matched': sum(e['status'] == 'matched' for e in entries),
                  'needs_review': sum(e['status'] == 'needs_review' for e in entries),
                  'unknown': sum(e['status'] == 'unknown' for e in entries),
                  'reason': ('引用编号无效，未联网核验' if coverage['invalid_markers'] else '回复没有独立数字引用，未联网核验') if not entries else ''}
        saved = store.set_message_report(sid, index, fingerprint, 'source_verification', report)
        if saved == 'changed':
            return {'status': 'changed', 'error': '核验期间回复或来源已改变，未保存旧报告'}
        if saved != 'saved':
            return {'status': 'storage_error', 'error': '核验已运行但报告保存失败', 'report': report}
        return {'status': 'ok', 'report': report}
    finally:
        with _guard:
            _running.discard(key)


def markdown(report):
    lines = ['# 官方来源核验', '', report['scope'], '', '时间：' + report['created_at'],
             '回复绑定：' + report['fingerprint'], '', '覆盖范围：' + json.dumps(report['coverage'], ensure_ascii=False), '']
    for entry in report['entries']:
        lines += [f"## [{entry['n']}] " + {'matched': '标识与题名一致', 'needs_review': '需人工复核', 'unknown': '核验未知'}[entry['status']],
                  entry['reason'], '保存来源：' + json.dumps(entry.get('saved_source'), ensure_ascii=False)]
        for check in entry['checks']:
            # 结构化输出保留具体字段和官方查询 URL，不生成论文真实/总体通过结论。
            lines += ['', json.dumps(check, ensure_ascii=False, indent=2)]
        lines.append('')
    return '\n'.join(lines)


def register_source_verification_routes(app):
    from fastapi import HTTPException
    from fastapi.responses import PlainTextResponse
    def target(body):
        try:
            return _target(get_store(), body)
        except LookupError as exc:
            raise HTTPException(409, str(exc))
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))

    @app.post('/api/chat/source-verification/status')
    async def status(body: dict):
        _, _, message, fingerprint = target(body)
        return {'status': 'ok', 'report': cached_report(message, fingerprint)}

    @app.post('/api/chat/source-verification/run')
    async def run(body: dict):
        target(body)
        try:
            return await asyncio.to_thread(run_verification, body)
        except LookupError as exc:
            raise HTTPException(409, str(exc))
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))

    @app.post('/api/chat/source-verification/export')
    async def export(body: dict):
        _, _, message, fingerprint = target(body)
        report = cached_report(message, fingerprint)
        if report is None or body.get('report_id') != report.get('report_id'):
            raise HTTPException(409, '报告已改变或尚未保存，请重新打开结果')
        return PlainTextResponse(markdown(report), headers={'Content-Disposition': 'attachment; filename="source-verification.md"'})
