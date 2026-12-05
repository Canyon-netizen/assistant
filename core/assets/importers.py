"""不执行资产的导入预览；文件使用逐层目录描述符读取。"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from .schema import (AssetPackage, AssetSecurityError, AssetValidationError,
                     MAX_ASSET_BYTES, canonical_asset_hash, load_safe,
                     preflight_yaml_safe, scan_asset_secrets)

UNKNOWN = '无法识别的资产格式，请提供 SKILL.md、Nexus YAML/JSON、Dify/n8n JSON 或 Markdown SOP'
_POSIX_DIRFD = (
    os.name != 'nt'
    and hasattr(os, 'O_DIRECTORY')
    and hasattr(os, 'O_NOFOLLOW')
    and os.open in getattr(os, 'supports_dir_fd', set())
)


def _normalize_newlines(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n')


@dataclass
class ImportPreview:
    asset: AssetPackage
    detected_format: str
    warnings: list[str] = field(default_factory=list)
    loss_disclosure: list[str] = field(default_factory=list)
    unsupported_nodes: list[dict] = field(default_factory=list)
    secret_findings: list[str] = field(default_factory=list)
    can_commit: bool = True

    def to_dict(self):
        return asdict(self)


def slug(name):
    result = re.sub(r'[^A-Za-z0-9_-]', '-', str(name)).strip('-')[:64]
    return result if result and result[0].isalpha() and result[0].isascii() else 'asset-' + hashlib.sha256(str(name).encode()).hexdigest()[:12]


def finish(asset, original):
    findings = scan_asset_secrets(original + '\n' + str(asdict(asset)))
    asset.content_sha256 = canonical_asset_hash(asdict(asset))
    return ImportPreview(asset, asset.source_format, secret_findings=findings,
                         can_commit=not findings, loss_disclosure=list(asset.loss_disclosure))


def parse_skill_markdown(text, *, source_origin='paste', source_format='skill_md'):
    text = _normalize_newlines(text)
    if len(text.encode()) > MAX_ASSET_BYTES:
        raise AssetSecurityError('资产超过 512 KiB')
    meta, body = {}, text
    if text.startswith('---\n'):
        match = re.match(r'\A---\n(.*?)\n---(?:\n|$)(.*)\Z', text, re.S)
        if not match:
            raise AssetValidationError('frontmatter 未闭合')
        meta, body = load_safe(match[1]), match[2]
        if not isinstance(meta, dict):
            raise AssetValidationError('frontmatter 须为对象')
    if not body.strip():
        raise AssetValidationError('Skill 正文不能为空')
    name = meta.get('name', 'imported-skill')
    asset = AssetPackage(slug(name), 'skill', name, body=body.strip(), source_format=source_format,
                         source_origin=source_origin)
    for key in ('description', 'tags', 'license', 'version'):
        if key in meta:
            setattr(asset, key, meta[key])
    asset.params = meta.get('inputs', {})
    tools = meta.get('allowed-tools', [])
    asset.permissions['allowed_tools'] = tools.split() if isinstance(tools, str) else tools
    return finish(asset, text)


def bundle(data, text, origin):
    try:
        asset = AssetPackage(**data)
    except (TypeError, ValueError) as exc:
        raise AssetValidationError('资产包字段无效') from exc
    if asset.content_sha256 and asset.content_sha256 != canonical_asset_hash(data):
        raise AssetSecurityError('资产内容哈希不匹配')
    asset.source_origin = origin if not asset.source_origin else asset.source_origin
    asset.lifecycle_state, asset.enabled, asset.authorized = 'draft', False, False
    asset.validation_receipt = {}
    return finish(asset, text)


def parse_skill_yaml_or_json(text, *, source_origin='paste'):
    data = load_safe(text)
    if not isinstance(data, dict):
        raise AssetValidationError(UNKNOWN)
    if 'asset_id' in data:
        result = bundle(data, text, source_origin)
        if result.asset.kind != 'skill':
            raise AssetValidationError('需要 Skill 资产')
        return result
    if 'name' not in data or not any(k in data for k in ('body', 'instructions', 'prompt')):
        raise AssetValidationError(UNKNOWN)
    body = data.pop('body', data.pop('instructions', data.pop('prompt', '')))
    return parse_skill_markdown('---\n' + yaml.safe_dump(data, allow_unicode=True) + '---\n' + body,
                                source_origin=source_origin)


def workflow_preview(spec, origin, fmt, original):
    from workflows.definitions import validate_source
    source = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)
    preflight_yaml_safe(source)
    try:
        spec = validate_source(source)
    except ValueError as exc:
        raise AssetValidationError(str(exc)) from exc
    asset = AssetPackage(spec['name'], 'workflow', spec['name'], description=spec.get('description', ''),
                         body=source, steps=spec['steps'], params=spec.get('params', {}),
                         source_origin=origin, source_format=fmt)
    return finish(asset, original)


def parse_workflow_content(text, *, source_origin='paste', allow_lossy_conversion=False):
    text = _normalize_newlines(text)
    # Markdown 在 YAML 解析之前识别。
    parts = re.findall(r'(?:^##\s+Step[^\n]*|^\d+[.)]\s+[^\n]*)(?:\n(?!(?:##\s+Step|\d+[.)]\s))[^\n]*)*', text, re.M | re.I)
    if parts:
        return workflow_preview({'name': 'imported-sop', 'steps': [
            {'id': f'step_{i}', 'type': 'prompt', 'prompt': p,
             'depends_on': [f'step_{i-1}'] if i > 1 else []}
            for i, p in enumerate(parts, 1)]}, source_origin, 'markdown_sop', text)
    data = load_safe(text)
    if not isinstance(data, dict):
        raise AssetValidationError(UNKNOWN)
    if 'asset_id' in data:
        result = bundle(data, text, source_origin)
        if result.asset.kind != 'workflow':
            raise AssetValidationError('需要 Workflow 资产')
        preflight_yaml_safe(result.asset.body)
        from workflows.definitions import validate_source
        spec = validate_source(result.asset.body)
        if spec['steps'] != result.asset.steps or spec.get('params', {}) != result.asset.params:
            raise AssetValidationError('Workflow 正文与结构不一致')
        return result
    graph = data.get('workflow', {}).get('graph') if isinstance(data.get('workflow'), dict) else None
    nodes = graph.get('nodes') if isinstance(graph, dict) else data.get('nodes')
    if isinstance(nodes, list) and ('connections' in data or graph is not None):
        fmt = 'dify_json' if graph is not None else 'n8n_json'
        unsupported, steps = [], []
        for i, node in enumerate(nodes, 1):
            if not isinstance(node, dict):
                raise AssetValidationError('节点须为对象')
            kind = node.get('data', {}).get('type', node.get('type', 'unknown'))
            unsupported.append({'id': str(node.get('id', i)), 'type': kind,
                                'reason': '外部节点执行语义与连接图无法无损映射'})
            steps.append({'id': f'step_{i}', 'type': 'prompt',
                          'prompt': '人工重建外部节点：' + str(node),
                          'depends_on': [f'step_{i-1}'] if i > 1 else []})
        result = workflow_preview({'name': slug(data.get('name', 'imported-workflow')), 'steps': steps}, source_origin, fmt, text)
        result.unsupported_nodes = unsupported
        result.can_commit = result.can_commit and allow_lossy_conversion
        result.loss_disclosure = [f"节点 {n['id']} ({n['type']}) 已替换为人工重建提示；原控制流、连线和执行行为丢失" for n in unsupported]
        result.asset.loss_disclosure = list(result.loss_disclosure)
        result.asset.content_sha256 = canonical_asset_hash(asdict(result.asset))
        return result
    if 'name' in data and isinstance(data.get('steps'), list):
        return workflow_preview(data, source_origin, 'nexus_yaml', text)
    raise AssetValidationError(UNKNOWN)


def preview_import_content(content, *, kind='auto', filename='', source_origin='paste', allow_lossy_conversion=False):
    if kind not in ('auto', 'skill', 'workflow'):
        raise AssetValidationError('未知资产类型')
    content = _normalize_newlines(content)
    if kind == 'workflow':
        return parse_workflow_content(content, source_origin=source_origin, allow_lossy_conversion=allow_lossy_conversion)
    if filename.lower().endswith('.md') and ('skill' in filename.lower() or kind == 'skill'):
        return parse_skill_markdown(content, source_origin=source_origin)
    if content.startswith('---\n'):
        if kind == 'skill':
            return parse_skill_markdown(content, source_origin=source_origin)
        fm_match = re.match(r'\A---\n(.*?)\n---(?:\n|$)(.*)\Z', content, re.S)
        if fm_match and fm_match[2].strip():
            return parse_skill_markdown(content, source_origin=source_origin)
    if kind == 'skill':
        return parse_skill_yaml_or_json(content, source_origin=source_origin)
    try:
        data = load_safe(content)
    except AssetValidationError:
        data = None
    if isinstance(data, dict) and (data.get('kind') == 'skill' or any(k in data for k in ('instructions', 'body', 'prompt')) and 'steps' not in data):
        return parse_skill_yaml_or_json(content, source_origin=source_origin)
    return parse_workflow_content(content, source_origin=source_origin, allow_lossy_conversion=allow_lossy_conversion)


def _match_allowed_root(path, allowed_roots):
    path = Path(os.path.abspath(Path(path).expanduser()))
    roots = []
    for entry in allowed_roots:
        lexical = Path(os.path.abspath(Path(entry).expanduser()))
        resolved = lexical.resolve()
        if path.is_relative_to(lexical):
            path = resolved / path.relative_to(lexical)
        roots.append(resolved)
    root = next((r for r in roots if path.is_relative_to(r) and path != r), None)
    if root is None:
        raise AssetSecurityError('路径超出允许目录')
    return root, path


def _resolve_safe_path(path, allowed_roots, *, create_parents=False):
    """Windows / 无 dir_fd 平台的等价防穿越、防符号链接安全路径校验。"""
    root, target = _match_allowed_root(path, allowed_roots)
    if root.is_symlink() or not root.is_dir():
        raise AssetSecurityError('允许根目录无效或为符号链接')
    parts = target.relative_to(root).parts
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise AssetSecurityError('禁止经由符号链接目录访问')
        if create_parents and not current.exists():
            current.mkdir(mode=0o700, exist_ok=True)
        if current.is_symlink() or not current.is_dir():
            raise AssetSecurityError('禁止经由非目录或符号链接访问')
    final = current / parts[-1]
    if final.is_symlink():
        raise AssetSecurityError('禁止读取符号链接文件')
    if not final.parent.resolve().is_relative_to(root):
        raise AssetSecurityError('路径超出允许目录')
    return final


def safe_parent(path, allowed_roots, *, create=False):
    root, path = _match_allowed_root(path, allowed_roots)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = path.relative_to(root).parts
        for part in parts[:-1]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise AssetSecurityError('禁止经由符号链接目录访问') from exc
                raise
            os.close(fd)
            fd = child
        return fd, parts[-1]
    except BaseException:
        os.close(fd)
        raise


def read_safe(path, roots):
    if not _POSIX_DIRFD:
        target = _resolve_safe_path(path, roots, create_parents=False)
        st_l = os.lstat(target)
        if stat.S_ISLNK(st_l.st_mode):
            raise AssetSecurityError('禁止读取符号链接文件')
        if not stat.S_ISREG(st_l.st_mode) or st_l.st_size > MAX_ASSET_BYTES:
            raise AssetSecurityError('必须是 <=512 KiB 的普通文件')
        with target.open('rb') as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ASSET_BYTES:
                raise AssetSecurityError('必须是 <=512 KiB 的普通文件')
            raw = handle.read(MAX_ASSET_BYTES + 1)
            if len(raw) > MAX_ASSET_BYTES:
                raise AssetSecurityError('文件过大')
            return raw
    parent, name = safe_parent(path, roots)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0)
        try:
            fd = os.open(name, flags, dir_fd=parent)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise AssetSecurityError('禁止读取符号链接文件') from exc
            raise
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ASSET_BYTES:
                raise AssetSecurityError('必须是 <=512 KiB 的普通文件')
            raw = handle.read(MAX_ASSET_BYTES + 1)
            if len(raw) > MAX_ASSET_BYTES:
                raise AssetSecurityError('文件过大')
            return raw
    finally:
        os.close(parent)


def preview_import_file(file_path, *, allowed_roots, kind='auto', allow_lossy_conversion=False):
    raw = read_safe(file_path, allowed_roots)
    return preview_import_content(raw.decode('utf-8'), kind=kind, filename=Path(file_path).name,
                                  source_origin=str(file_path), allow_lossy_conversion=allow_lossy_conversion)


def discover_local_cli_skills(search_roots=None, *, max_items=200):
    roots = search_roots if search_roots is not None else ['~/.claude/skills', '~/.codex/skills', '~/.gemini/config/skills', '.agents/skills', 'agent_skills']
    results = []
    for root in roots:
        root = Path(root).expanduser().resolve()
        for folder, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not Path(folder, d).is_symlink())
            if 'SKILL.md' not in files:
                continue
            if len(results) >= max_items:
                return results
            path = Path(folder, 'SKILL.md')
            try:
                raw = read_safe(path, [root])
                preview = parse_skill_markdown(raw.decode(), source_origin=str(path))
                results.append(dict(path=str(path), source_cli=next((c for c in ('claude', 'codex', 'gemini', 'agents') if c in str(root)), 'local'), asset_id=preview.asset.asset_id, name=preview.asset.name, description=preview.asset.description, size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
            except (OSError, ValueError, UnicodeError):
                continue
    return results
