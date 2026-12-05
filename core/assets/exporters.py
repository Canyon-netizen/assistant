"""跨 CLI 文本导出及基于目录描述符的原子落盘。"""
import json
import os
import uuid
from dataclasses import asdict
from pathlib import Path

import yaml

from . import importers as _importers
from .importers import _resolve_safe_path, safe_parent
from .schema import AssetSecurityError, AssetValidationError, canonical_asset_hash, scan_asset_secrets, validate_asset_id


def _bundle(asset, target, filename, content, losses):
    if scan_asset_secrets(content):
        raise AssetSecurityError('导出包含明文凭证')
    return dict(format=target, filename=filename, content=content,
                files=[dict(relpath=filename, content=content)],
                content_sha256=canonical_asset_hash(asdict(asset)), loss_disclosure=list(asset.loss_disclosure) + losses)


def export_skill(asset, target='skill_md'):
    validate_asset_id(asset.asset_id)
    if asset.kind != 'skill':
        raise AssetValidationError('需要 Skill')
    data = asdict(asset)
    data['content_sha256'] = canonical_asset_hash(data)
    if target in ('nexus_json', 'yaml'):
        content = json.dumps(data, ensure_ascii=False, indent=2) if target == 'nexus_json' else yaml.safe_dump(data, allow_unicode=True)
        return _bundle(asset, target, asset.asset_id + ('.json' if target == 'nexus_json' else '.yaml'), content, [])
    prefixes = {'skill_md': '', 'claude_cli': '.claude/skills/', 'codex_cli': '.codex/skills/', 'agents_cli': '.agents/skills/', 'gemini_cli': '.gemini/skills/'}
    if target not in prefixes:
        raise AssetValidationError('未知导出格式')
    keys = ('name', 'description', 'version', 'license', 'tags')
    meta = {k: data[k] for k in keys}
    meta['inputs'] = asset.params
    meta['allowed-tools'] = asset.permissions.get('allowed_tools', [])
    content = '---\n' + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + '---\n\n' + asset.body
    filename = prefixes[target] + asset.asset_id + '/SKILL.md' if prefixes[target] else 'SKILL.md'
    losses = ['Markdown 未保留扩展字段：' + ', '.join(k for k in data if k not in keys and k not in ('body', 'params')),
              'allowed-tools 仅为声明；导出不授予执行权限']
    return _bundle(asset, target, filename, content, losses)


def export_workflow(asset, target='nexus_yaml'):
    if asset.kind != 'workflow':
        raise AssetValidationError('需要 Workflow')
    data = asdict(asset)
    data['content_sha256'] = canonical_asset_hash(data)
    if target == 'nexus_json':
        content = json.dumps(data, ensure_ascii=False, indent=2)
        return _bundle(asset, target, asset.asset_id + '.json', content, [])
    if target == 'nexus_yaml':
        return _bundle(
            asset, target, asset.asset_id + '.yaml', asset.body,
            ['纯 Nexus 工作流 YAML 不保留资产包生命周期、授权状态与校验回执；重新导入后须再次验证与授权'],
        )
    if target not in ('markdown_runbook', 'cli_prompt_script'):
        raise AssetValidationError('未知导出格式')
    content = '# ' + asset.name + '\n\n' + '\n\n'.join('## ' + s['id'] + '\n' + yaml.safe_dump(s, allow_unicode=True) for s in asset.steps)
    return _bundle(asset, target, asset.asset_id + '.md', content,
                   ['自动依赖图、参数类型校验和审批状态不再由引擎执行；所有步骤须人工确认'])


def write_exported_files(export_bundle, target_dir, *, allowed_roots, overwrite=False):
    if not _importers._POSIX_DIRFD:
        prepared_paths = []
        for entry in export_bundle['files']:
            if scan_asset_secrets(entry['content']):
                raise AssetSecurityError('导出包含凭证')
            rel = Path(entry['relpath'])
            if rel.is_absolute() or '..' in rel.parts or not rel.parts:
                raise AssetSecurityError('导出相对路径无效')
            dest = _resolve_safe_path(Path(target_dir) / rel, allowed_roots, create_parents=True)
            prepared_paths.append((dest, entry['content'], entry['relpath']))
        written = []
        for dest, content, relpath in prepared_paths:
            if dest.is_symlink():
                raise AssetSecurityError('禁止覆盖符号链接文件')
            tmp_path = dest.parent / ('.asset-' + uuid.uuid4().hex)
            try:
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                if overwrite:
                    if dest.is_symlink():
                        raise AssetSecurityError('禁止覆盖符号链接文件')
                    os.replace(tmp_path, dest)
                else:
                    if dest.exists() or dest.is_symlink():
                        raise FileExistsError(f'目标文件已存在：{dest}')
                    try:
                        os.link(tmp_path, dest)
                    except OSError as exc:
                        if isinstance(exc, FileExistsError):
                            raise
                        if dest.exists() or dest.is_symlink():
                            raise FileExistsError(f'目标文件已存在：{dest}') from exc
                        os.replace(tmp_path, dest)
                written.append(str(Path(target_dir) / relpath))
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return written

    prepared = []
    try:
        for entry in export_bundle['files']:
            if scan_asset_secrets(entry['content']):
                raise AssetSecurityError('导出包含凭证')
            rel = Path(entry['relpath'])
            if rel.is_absolute() or '..' in rel.parts or not rel.parts:
                raise AssetSecurityError('导出相对路径无效')
            parent, name = safe_parent(Path(target_dir) / rel, allowed_roots, create=True)
            prepared.append((parent, name, entry['content']))
        written = []
        for parent, name, content in prepared:
            tmp = '.asset-' + uuid.uuid4().hex
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                if overwrite:
                    os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
                else:
                    os.link(tmp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                written.append(str(Path(target_dir) / export_bundle['files'][len(written)]['relpath']))
            finally:
                try:
                    os.unlink(tmp, dir_fd=parent)
                except FileNotFoundError:
                    pass
        return written
    finally:
        for parent, _, _ in prepared:
            os.close(parent)
