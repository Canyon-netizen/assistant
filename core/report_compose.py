"""从实际材料组成报告正文；文字预览有界，原始材料按读到的快照交付。"""
from __future__ import annotations
import base64
import csv
import hashlib
import html
import io
import json
import re
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from core.report_delivery import MAX_DELIVERY_BYTES, MAX_SOURCE_BYTES, MAX_SOURCES

TEXT_CHARS = 16000
TABLE_ROWS = 30
FIGURES = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.pdf'}


def fenced(text, language=''):
    marker = '`' * max(3, 1 + max((len(m[0]) for m in re.finditer(r'`+', text)), default=0))
    return marker + language + '\n' + text + '\n' + marker


def table_text(text, delimiter=',', max_rows=TABLE_ROWS):
    rows = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
    try: columns = next(rows)
    except StopIteration: return '_（空表）_', ['表没有数据行']
    if not columns or any(not c.strip() for c in columns) or len(set(columns)) != len(columns):
        raise ValueError('表头为空或存在重复列名')
    def cell(value): return html.escape(value, quote=False).replace('|', r'\|').replace('\r', '').replace('\n', '<br>')
    result = ['| ' + ' | '.join(map(cell, columns)) + ' |', '|' + '|'.join(['---'] * len(columns)) + '|']
    total = 0
    for row in rows:
        if not row: continue
        if len(row) != len(columns): raise ValueError(f'第 {total+2} 行列数与表头不一致')
        if total < max_rows: result.append('| ' + ' | '.join(map(cell, row)) + ' |')
        total += 1
    warnings = []
    if not total: warnings.append('表没有数据行')
    if total > max_rows:
        warnings.append(f'表已截断：共 {total} 行，仅显示前 {max_rows} 行')
        result.append('\n_' + warnings[-1] + '_')
    return '\n'.join(result), warnings


def compose_report(outline, root, *, portable=False, output_parent=None):
    if (not isinstance(outline, dict) or not isinstance(outline.get('sections'), list)
            or not outline['sections'] or len(outline['sections']) > 30):
        raise ValueError('报告大纲必须包含 1 至 30 个章节')
    base = Path(root).expanduser().resolve(strict=True)
    if not base.is_dir(): raise ValueError('结果路径不是目录')
    directory = 'materials-' + uuid.uuid4().hex
    files, sources, warnings, lines, seen = [], [], [], [f"# {outline.get('title', '实验报告')}", ''], {}
    total_bytes, placeholders = 0, 0
    if portable:
        lines += ['本报告只整理本机已有材料；未运行的实验、统计检验和科研结论不据此推断。', '']
    for sec in outline['sections']:
        if not isinstance(sec, dict) or not isinstance(sec.get('sources', []), list):
            raise ValueError('报告章节或来源列表非法')
        lines += [f"## {sec.get('title', '未命名章节')}", '']; body = []
        if len(sec.get('sources', [])) + len(sources) > MAX_SOURCES:
            raise ValueError('报告最多引用 100 项材料')
        for entry in sec.get('sources', []):
            if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
                raise ValueError('材料条目须包含相对路径')
            name = entry['path']
            record = {'path': name, 'sha256': None, 'size_bytes': None, 'state': 'unavailable', 'reason': ''}
            try:
                if (not 1 <= len(name) <= 1024 or any(ord(c)<32 for c in name) or name == '.' or PurePosixPath(name).is_absolute() or '\\' in name or ':' in name
                        or '..' in name.split('/') or str(PurePosixPath(name)) != name):
                    raise ValueError('材料须为目录内的规范相对路径')
                path = (base / name).resolve(strict=True)
                if not path.is_relative_to(base) or not path.is_file():
                    raise ValueError('材料越界或不是普通文件')
                if name in seen:
                    raw = seen[name]
                else:
                    with path.open('rb') as stream: raw = stream.read(MAX_SOURCE_BYTES + 1)
                    record['size_bytes'] = path.stat().st_size
                    if len(raw) > MAX_SOURCE_BYTES or total_bytes + len(raw) > MAX_DELIVERY_BYTES:
                        raise ValueError('材料超过单项 2 MiB 或本次 16 MiB 读取上限，未纳入交付')
                    total_bytes += len(raw); seen[name] = raw
                    if portable: files.append({'path': name, 'sha256': hashlib.sha256(raw).hexdigest(), 'data': base64.b64encode(raw).decode('ascii')})
                record.update(sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw), state='ok')
                suffix = path.suffix.lower()
                if suffix in FIGURES:
                    if portable: link = directory + '/' + quote(name, safe='/')
                    else:
                        import os
                        link = quote(os.path.relpath(path, output_parent or base), safe='/')
                    title = html.escape(path.stem, quote=False).replace(']', r'\]')
                    rendered = f'[{title}]({link})' if suffix == '.pdf' else f'![{title}]({link})'
                    local_warnings = []
                else:
                    text = raw.decode('utf-8-sig')
                    if suffix in {'.csv', '.tsv'}:
                        rendered, local_warnings = table_text(text, '\t' if suffix == '.tsv' else ',')
                    else:
                        if suffix == '.json': text = json.dumps(json.loads(text, parse_constant=lambda v: (_ for _ in ()).throw(ValueError('非有限 JSON 数值'))), ensure_ascii=False, indent=2, allow_nan=False)
                        local_warnings = []
                        if len(text) > TEXT_CHARS:
                            text = text[:TEXT_CHARS]; local_warnings.append(f'正文预览已截断为 {TEXT_CHARS} 字符；材料包生成成功后可核对原文件' if portable else f'正文预览已截断为 {TEXT_CHARS} 字符')
                        rendered = fenced(text, 'json' if suffix == '.json' else 'yaml' if suffix in {'.yaml', '.yml'} else 'text')
                if local_warnings:
                    record.update(state='unavailable' if '表没有数据行' in local_warnings else 'truncated', reason='；'.join(local_warnings)); warnings.extend(f'{name}：{w}' for w in local_warnings)
                body += [f"来源：`{name.replace('`', '')}` · SHA256 `{record['sha256']}`", '', rendered, '']
                if record['reason']: body += ['> ' + record['reason'], '']
            except (OSError, ValueError, UnicodeError, csv.Error, RuntimeError) as exc:
                record.update(state='unavailable', reason=str(exc)); warnings.append(f'{name}：{exc}')
                body += [f'材料 `{name}` 无法呈现：{exc}', '']
            sources.append(record)
        if not body:
            placeholders += 1
            if portable:
                body = ['本节没有已读取材料，需人工补充或判断。', '']
                if sec.get('id') in {'setup', 'results'}: warnings.append(f"{sec['id']} 章节没有数据源")
            else: body = ['_TODO: 本章节暂无数据源，请人工补充_', '']
        lines += body + ['']
    if portable:
        lines += ['## 材料来源与读取范围', '', '材料包生成成功后包含本次实际读取快照；无法读取的文件未纳入。解析失败但已读取的原文件仍可随包查看，正文截断不改变已纳入的原始材料。材料包是否保存成功以执行结果中的下载项为准。', '']
        for record in sources:
            lines.append(f"- `{record['path']}`：{record['state']}；SHA256 `{record['sha256'] or '未取得'}`" + (f"；{record['reason']}" if record['reason'] else ''))
        if warnings: lines += ['', '## 缺失项与限制', ''] + ['- ' + w for w in warnings]
    result = {'markdown': '\n'.join(lines), 'sources': sources, 'sections_rendered': len(outline['sections']), 'placeholders': placeholders, 'warnings': warnings or None}
    if portable: result['report_delivery'] = {'directory': directory, 'files': files, 'manifest': sources}
    return result
