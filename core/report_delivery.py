"""保存已读取的报告材料快照；不依赖原始目录，不读取客户端给出的文件路径。"""
from __future__ import annotations
import base64
import hashlib
import json
import re
import shutil
import uuid
import zipfile
from pathlib import Path, PurePosixPath

MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_DELIVERY_BYTES = 16 * 1024 * 1024
MAX_SOURCES = 100


def save_report_bundle(output: str | Path, delivery: dict) -> str:
    """验证完整快照后写材料与 ZIP；材料与报告的相对链接在 ZIP 内保持可用。"""
    if (not isinstance(delivery, dict) or set(delivery) != {'directory', 'files', 'manifest'}
            or not isinstance(delivery['directory'], str)
            or not re.fullmatch(r'materials-[a-f0-9]{32}', delivery['directory'])
            or not isinstance(delivery['files'], list) or len(delivery['files']) > MAX_SOURCES
            or not isinstance(delivery['manifest'], list)):
        raise ValueError('报告材料快照结构非法')
    decoded, names, total = [], set(), 0
    for item in delivery['files']:
        if not isinstance(item, dict) or set(item) != {'path', 'sha256', 'data'}:
            raise ValueError('报告材料条目非法')
        name, data = item['path'], item['data']
        if (not isinstance(name, str) or not 1 <= len(name) <= 1024 or any(ord(c)<32 for c in name) or name == '.' or '\\' in name or ':' in name
                or PurePosixPath(name).is_absolute() or '..' in name.split('/')
                or str(PurePosixPath(name)) != name or name in names
                or not isinstance(data, str) or len(data) > (MAX_SOURCE_BYTES + 2) * 4 // 3):
            raise ValueError('报告材料路径、大小或名称非法')
        raw = base64.b64decode(data, validate=True)
        total += len(raw)
        if len(raw) > MAX_SOURCE_BYTES or total > MAX_DELIVERY_BYTES:
            raise ValueError('报告材料超过交付上限')
        if hashlib.sha256(raw).hexdigest() != item['sha256']:
            raise ValueError('报告材料摘要不一致')
        names.add(name); decoded.append((name, raw))
    if len(delivery['manifest']) > MAX_SOURCES:
        raise ValueError('报告来源清单条目过多')
    included = {name: (hashlib.sha256(raw).hexdigest(), len(raw)) for name,raw in decoded}
    recorded = set()
    for source in delivery['manifest']:
        if (not isinstance(source, dict) or set(source) != {'path','sha256','size_bytes','state','reason'}
                or not isinstance(source['path'], str) or not isinstance(source['reason'], str)
                or source['state'] not in ('ok','truncated','unavailable')):
            raise ValueError('报告来源清单结构非法')
        if source['sha256'] is not None:
            if included.get(source['path']) != (source['sha256'],source['size_bytes']):
                raise ValueError('报告来源清单与材料快照不一致')
            recorded.add(source['path'])
        elif source['state'] != 'unavailable':
            raise ValueError('可用来源缺少读取摘要')
    if recorded != names:
        raise ValueError('报告材料缺少来源记录')
    manifest = json.dumps(delivery['manifest'], ensure_ascii=False, indent=2, allow_nan=False).encode()
    if len(manifest) > 256 * 1024:
        raise ValueError('报告来源清单过大')
    target = Path(output).resolve(strict=True)
    if target.suffix.lower() != '.md' or not target.is_file() or target.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('报告正文不是可交付的有界文件')
    base = target.parent
    folder = base / delivery['directory']
    if folder.exists() or folder.is_symlink():
        raise ValueError('报告材料目录已存在，不能覆盖')
    stage = base / ('.report-' + uuid.uuid4().hex)
    bundle = target.with_suffix('.zip')
    temporary = base / ('.bundle-' + uuid.uuid4().hex)
    installed = False
    try:
        stage.mkdir()
        for name, raw in decoded:
            path = stage / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(target, 'report.md')
            archive.writestr('sources.json', manifest)
            for name, raw in decoded:
                archive.writestr(delivery['directory'] + '/' + name, raw)
        stage.rename(folder); installed = True
        temporary.replace(bundle)
        return str(bundle)
    except Exception:
        if installed: shutil.rmtree(folder)
        raise
    finally:
        if stage.exists(): shutil.rmtree(stage)
        temporary.unlink(missing_ok=True)
