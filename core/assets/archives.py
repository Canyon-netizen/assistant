"""本机技能 ZIP 的预览和导出。技能包内的文件始终作为数据读写。"""
from __future__ import annotations

from base64 import b64encode
from io import BytesIO
from pathlib import PurePosixPath
import stat
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .exporters import export_file_bytes, export_skill
from .importers import finish, parse_skill_markdown
from .schema import (
    MAX_SKILL_FILES, MAX_SKILL_FILES_BYTES, AssetSecurityError, AssetValidationError,
    validate_skill_file_path, validate_skill_files,
)


def _companion(data: bytes) -> str | dict[str, str]:
    if b'\x00' not in data:
        try:
            return data.decode('utf-8')
        except UnicodeDecodeError:
            pass
    return {'base64': b64encode(data).decode('ascii')}


def preview_skill_archive(data: bytes):
    if not data or len(data) > MAX_SKILL_FILES_BYTES:
        raise AssetValidationError('技能 ZIP 须小于或等于 256 KiB')
    files = {}
    paths = set()
    total_read = 0
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_SKILL_FILES or sum(item.file_size for item in entries) > MAX_SKILL_FILES_BYTES:
                raise AssetSecurityError('技能 ZIP 展开后超过 100 项或 256 KiB')
            for item in entries:
                path = validate_skill_file_path(item.orig_filename.removesuffix('/'))
                folded = path.casefold()
                if folded in paths:
                    raise AssetSecurityError('技能 ZIP 包含重名路径')
                paths.add(folded)
                mode = stat.S_IFMT(item.external_attr >> 16)
                if mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG) or item.flag_bits & 1:
                    raise AssetSecurityError('技能 ZIP 须使用普通文件及目录')
                if item.is_dir() or path.startswith('__MACOSX/') or path.rsplit('/', 1)[-1] == '.DS_Store':
                    continue
                remaining = MAX_SKILL_FILES_BYTES - total_read
                with archive.open(item) as stream:
                    chunk = stream.read(remaining + 1)
                if len(chunk) > remaining:
                    raise AssetSecurityError('技能 ZIP 展开后超过 100 项或 256 KiB')
                total_read += len(chunk)
                files[path] = chunk
    except (BadZipFile, RuntimeError, NotImplementedError, OSError) as exc:
        raise AssetValidationError('技能 ZIP 无法读取，请使用标准的未加密 ZIP') from exc

    manifests = [PurePosixPath(name) for name in sorted(files) if PurePosixPath(name).name == 'SKILL.md']
    if not manifests:
        raise AssetValidationError('技能 ZIP 中没有找到 SKILL.md')
    roots = {manifest.parent for manifest in manifests}
    if len(roots) != len(manifests) or any(set(root.parents) & roots for root in roots):
        raise AssetValidationError('请将每个技能放在独立目录中')
    result = {}
    included = set()
    for manifest in manifests:
        name = manifest.as_posix()
        try:
            content = files[name].decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            raise AssetValidationError('SKILL.md 须使用 UTF-8 编码') from exc
        preview = parse_skill_markdown(content, source_origin='local_zip', source_format='skill_zip')
        if preview.asset.name == 'imported-skill' or not isinstance(preview.asset.name, str) or not preview.asset.name.strip():
            raise AssetValidationError('每个 SKILL.md 都需要有效的 name')
        companions = {}
        for path, data in files.items():
            candidate = PurePosixPath(path)
            if path != name and candidate.is_relative_to(manifest.parent):
                companions[candidate.relative_to(manifest.parent).as_posix()] = _companion(data)
                included.add(path)
        included.add(name)
        validate_skill_files(companions)
        preview.asset.files = companions
        result[name] = finish(preview.asset, content)
    if len(included) < len(files):
        for preview in result.values():
            preview.warnings.append('包内公共文件未导入。请把需要的配套文件放进技能目录。')
    return result


def export_skill_archive(asset) -> bytes:
    files = export_skill(asset)['files']
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED) as archive:
        for entry in files:
            archive.writestr(f"{asset.asset_id}/{entry['relpath']}", export_file_bytes(entry))
    return buffer.getvalue()
