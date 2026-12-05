"""资产持久化与独立的发布、启用、授权状态机。"""
import copy
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from core.file_io import atomic_json_write
from core.paths import data_root
from .importers import read_safe
from .schema import (AssetPackage, AssetConflictError, AssetSecurityError,
                     AssetValidationError, canonical_asset_hash, preflight_yaml_safe,
                     scan_asset_secrets, validate_asset_id)

_LOCK = RLock()


def _now():
    return datetime.now(timezone.utc).isoformat()


class AssetStore:
    def __init__(self, root=None):
        self.root = (Path(root) if root is not None else data_root() / 'assets').resolve()
        self._lock = _LOCK

    def _path(self, kind, asset_id):
        if kind not in ('skill', 'workflow'):
            raise AssetValidationError('未知资产类型')
        validate_asset_id(asset_id)
        return self.root / (kind + 's') / (asset_id + '.json')

    def _check_path(self, path):
        path = Path(path)
        for part in [path, *path.parents]:
            if part.is_symlink():
                raise AssetSecurityError('存储路径禁止符号链接')
        return path

    def _validate(self, asset, sample_params=None, registered_skills=None):
        data = asdict(asset)
        if scan_asset_secrets(json.dumps(data, ensure_ascii=False)):
            raise AssetSecurityError('资产包含明文凭证')
        permissions = asset.permissions
        expected = 'prompt_instruction' if asset.kind == 'skill' else 'workflow_dag'
        if permissions.get('execution_kind') != expected:
            raise AssetSecurityError('资产执行类型不匹配')
        if permissions.get('risk_level') not in ('low', 'medium', 'high'):
            raise AssetValidationError('风险等级无效')
        for key in ('requires_network', 'requires_write'):
            if type(permissions.get(key)) is not bool:
                raise AssetValidationError('权限必须为布尔值')
        if not isinstance(permissions.get('allowed_tools'), list) or any(not isinstance(t, str) for t in permissions['allowed_tools']):
            raise AssetValidationError('allowed_tools 须为文本列表')
        if not isinstance(asset.body, str) or not asset.body.strip():
            raise AssetValidationError('正文不能为空')
        if asset.kind == 'workflow':
            from workflows.definitions import validate_source
            from workflows.parameters import resolve_parameters
            preflight_yaml_safe(asset.body)
            spec = validate_source(asset.body)
            if spec['steps'] != asset.steps or spec.get('params', {}) != asset.params:
                raise AssetValidationError('正文和结构化步骤或参数不一致')
            resolve_parameters(asset.params, sample_params or {}, require_values=sample_params is not None)
            skills = [s['skill'] for s in spec['steps'] if 'skill' in s]
            if skills and registered_skills is None:
                raise AssetValidationError('需要注册技能集合才能验证技能存在性')
            if any(s not in (registered_skills or set()) for s in skills):
                raise AssetValidationError('工作流引用未注册技能')
        else:
            from .importers import parse_skill_markdown
            parse_skill_markdown(asset.body)
        for dep in asset.dependencies:
            if not isinstance(dep, dict) or not dep.get('name') or not dep.get('version') or not isinstance(dep.get('sha256'), str) or len(dep['sha256']) != 64:
                raise AssetValidationError('依赖必须锁定名称、版本和 SHA256')
        asset.lifecycle_state = 'validated'
        asset.validation_receipt = dict(valid=True, checked_at=_now(), errors=[], warnings=['静态试跑未执行工具或模型'], dry_run_ok=True)
        return asset

    def _save(self, asset):
        asset.updated_at = _now()
        asset.created_at = asset.created_at or asset.updated_at
        asset.content_sha256 = canonical_asset_hash(asdict(asset))
        path = self._check_path(self._path(asset.kind, asset.asset_id))
        revision = self._check_path(self.root / '.revisions' / asset.asset_id / (asset.content_sha256 + '.json'))
        # 所有校验均在任何落盘之前完成。
        if not revision.exists():
            atomic_json_write(revision, asdict(asset))
        atomic_json_write(path, asdict(asset))
        return asset

    def get(self, kind, asset_id):
        with self._lock:
            path = self._check_path(self._path(kind, asset_id))
            if not path.exists():
                return None
            asset = AssetPackage(**json.loads(read_safe(path, [self.root]).decode()))
            if asset.content_sha256 != canonical_asset_hash(asdict(asset)):
                raise AssetSecurityError('存储内容哈希不匹配')
            return asset

    def commit_preview(self, preview, *, conflict_policy='reject', auto_validate=True, registered_skills=None):
        if conflict_policy not in ('reject', 'rename', 'overwrite', 'skip'):
            raise AssetValidationError('未知冲突策略')
        if not preview.can_commit or preview.secret_findings:
            raise AssetSecurityError('预览存在阻断项')
        with self._lock:
            asset = copy.deepcopy(preview.asset)
            existing = self.get(asset.kind, asset.asset_id)
            if existing:
                if conflict_policy == 'reject':
                    raise AssetConflictError('同名资产已存在')
                if conflict_policy == 'skip':
                    return dict(status='skipped', asset=asdict(existing))
                if conflict_policy == 'rename':
                    base, i = asset.asset_id[:70], 2
                    while self.get(asset.kind, f'{base}-{i}'):
                        i += 1
                    new_id = f'{base}-{i}'
                    asset.asset_id = new_id
                    if asset.kind == 'workflow':
                        import yaml
                        spec = yaml.safe_load(asset.body)
                        if isinstance(spec, dict):
                            spec['name'] = new_id
                            asset.body = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)
                            asset.name = new_id
            asset.lifecycle_state, asset.enabled, asset.authorized = 'draft', False, False
            asset.validation_receipt = {}
            if auto_validate:
                self._validate(asset, registered_skills=registered_skills)
            elif scan_asset_secrets(json.dumps(asdict(asset), ensure_ascii=False)):
                raise AssetSecurityError('资产包含凭证')
            return dict(status='committed', asset=asdict(self._save(asset)))

    def _required(self, kind, asset_id):
        asset = self.get(kind, asset_id)
        if asset is None:
            raise AssetValidationError('资产不存在')
        return asset

    def list_assets(self, kind=None, *, enabled_only=False, authorized_only=False):
        with self._lock:
            results = []
            for k in ([kind] if kind else ['skill', 'workflow']):
                self._path(k, 'probe')
                for path in sorted((self.root / (k + 's')).glob('*.json')):
                    asset = self.get(k, path.stem)
                    if (not enabled_only or asset.enabled) and (not authorized_only or asset.authorized):
                        results.append(asdict(asset))
            return results

    def validate_and_dry_run(self, kind, asset_id, *, sample_params=None, registered_skills=None):
        with self._lock:
            asset = self._required(kind, asset_id)
            return self._save(self._validate(asset, sample_params, registered_skills))

    def publish(self, kind, asset_id):
        with self._lock:
            asset = self._required(kind, asset_id)
            if asset.lifecycle_state != 'validated' or not asset.validation_receipt.get('valid'):
                raise AssetValidationError('只能发布已验证资产')
            asset.lifecycle_state = 'published'
            return self._save(asset)

    def set_activation(self, kind, asset_id, *, enabled=None, authorized=None, confirm_authorization=False):
        with self._lock:
            asset = self._required(kind, asset_id)
            if any(v is not None and type(v) is not bool for v in (enabled, authorized)):
                raise AssetValidationError('状态须为布尔值')
            if authorized is True and (confirm_authorization is not True or asset.lifecycle_state != 'published'):
                raise AssetSecurityError('授权须显式确认且资产已经发布')
            if enabled is not None:
                asset.enabled = enabled
            if authorized is not None:
                asset.authorized = authorized
            return self._save(asset)

    def update_asset(self, kind, asset_id, patch):
        with self._lock:
            if not isinstance(patch, dict):
                raise AssetValidationError('更新补丁须为对象')
            asset = self._required(kind, asset_id)
            allowed = {'name', 'description', 'version', 'license', 'tags', 'dependencies', 'permissions', 'params', 'body', 'steps', 'examples'}
            if set(patch) - allowed:
                raise AssetValidationError('禁止修改身份、哈希或生命周期字段')
            data = asdict(asset)
            patch_copy = copy.deepcopy(patch)
            if 'permissions' in patch_copy:
                if not isinstance(patch_copy['permissions'], dict):
                    raise AssetValidationError('permissions 须为对象')
                merged_perms = dict(asset.permissions)
                merged_perms.update(patch_copy['permissions'])
                patch_copy['permissions'] = merged_perms
            if kind == 'workflow' and 'body' in patch_copy:
                if not isinstance(patch_copy['body'], str) or not patch_copy['body'].strip():
                    raise AssetValidationError('Workflow 正文不能为空')
                from workflows.definitions import validate_source

                preflight_yaml_safe(patch_copy['body'])
                try:
                    spec = validate_source(patch_copy['body'])
                except ValueError as exc:
                    raise AssetValidationError(str(exc)) from exc
                if 'steps' not in patch_copy:
                    patch_copy['steps'] = spec['steps']
                if 'params' not in patch_copy:
                    patch_copy['params'] = spec.get('params', {})
            data.update(patch_copy)
            updated = AssetPackage(**data)
            # 内容变化全部撤销授权，比仅识别权限扩张更保守。
            if canonical_asset_hash(data) != asset.content_sha256:
                updated.lifecycle_state, updated.authorized = 'draft', False
                updated.validation_receipt = {}
            if scan_asset_secrets(json.dumps(data, ensure_ascii=False)):
                raise AssetSecurityError('更新包含凭证')
            if updated.permissions.get('execution_kind') != ('prompt_instruction' if kind == 'skill' else 'workflow_dag'):
                raise AssetSecurityError('禁止改变执行类型')
            return self._save(updated)

    def delete(self, kind, asset_id):
        with self._lock:
            path = self._check_path(self._path(kind, asset_id))
            existed = path.exists()
            path.unlink(missing_ok=True)
            return existed

    def list_revisions(self, kind, asset_id):
        with self._lock:
            self._path(kind, asset_id)
            folder = self._check_path(self.root / '.revisions' / asset_id)
            if not folder.exists():
                return []
            return [data for path in sorted(folder.glob('*.json'))
                    if (data := json.loads(read_safe(path, [self.root]).decode())).get('kind') == kind]
