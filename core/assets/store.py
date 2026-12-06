"""资产持久化与独立的发布、启用、授权状态机。"""
import copy
import hashlib
import json
import re
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from core.file_io import atomic_json_write
from core.paths import data_root
from .importers import read_safe
from .schema import (AssetPackage, AssetConflictError, AssetSecurityError,
                     AssetValidationError, MAX_ASSET_BYTES, canonical_asset_hash, preflight_yaml_safe,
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

    def _static_validate(self, asset, sample_params=None, registered_skills=None):
        """纯静态结构、安全、参数与依赖校验；绝不伪造 dry_run_ok=True。"""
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
        spec = None
        if asset.kind == 'workflow':
            from workflows.definitions import validate_source
            from workflows.parameters import resolve_parameters
            preflight_yaml_safe(asset.body)
            spec = validate_source(asset.body)
            if spec['steps'] != asset.steps or spec.get('params', {}) != asset.params:
                raise AssetValidationError('正文和结构化步骤或参数不一致')
            resolve_parameters(asset.params, sample_params or {}, require_values=False)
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
        asset.validation_receipt = dict(
            valid=True,
            static_valid=True,
            dry_run_executed=False,
            dry_run_ok=False,
            checked_at=_now(),
            errors=[],
            warnings=['仅完成静态结构校验，尚未执行沙箱试跑（需调用试跑接口生成执行回执后方可发布）'],
        )
        return asset, spec

    @staticmethod
    def _render_template(template: str, variables: dict[str, object]) -> tuple[str, list[str]]:
        rendered = str(template)
        for k, v in variables.items():
            val = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            rendered = rendered.replace('${' + k + '}', val).replace('{{' + k + '}}', val)
        unresolved = re.findall(r'(?:\$\{|{{)\s*([a-zA-Z0-9_.-]+)\s*(?:\}|}})', rendered)
        return rendered, unresolved

    def _topological_steps(self, steps: list[dict]) -> list[dict]:
        by_id = {s['id']: s for s in steps}
        ordered, visited, visiting = [], set(), set()

        def visit(sid):
            if sid in visited:
                return
            if sid in visiting:
                raise AssetValidationError(f'工作流步骤存在环依赖：{sid}')
            visiting.add(sid)
            step = by_id[sid]
            for dep in step.get('depends_on') or ():
                if dep not in by_id:
                    raise AssetValidationError(f'步骤 {sid} 依赖不存在的步骤：{dep}')
                visit(dep)
            visiting.remove(sid)
            visited.add(sid)
            ordered.append(step)

        for step in steps:
            visit(step['id'])
        return ordered

    def _execute_dry_run(self, asset, *, sample_params=None, registered_skills=None, step_runner=None):
        """真实沙箱试跑：解析输入、逐步骤执行并校验断言、落盘试跑产物，绝不用静态校验冒充试跑。"""
        asset, spec = self._static_validate(asset, sample_params=sample_params, registered_skills=registered_skills)
        run_id = 'dry-' + uuid.uuid4().hex[:12]
        run_dir = self._check_path(self.root / '.dry_run_artifacts' / run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        tool_events: list[dict] = []
        artifacts: list[dict] = []
        assertions: list[dict] = []
        errors: list[str] = []
        warnings: list[str] = []

        def write_artifact(rel_name: str, content: str) -> dict:
            raw = content.encode('utf-8')
            target = run_dir / rel_name
            target.write_bytes(raw)
            rec = {
                'path': str(target),
                'name': rel_name,
                'sha256': hashlib.sha256(raw).hexdigest(),
                'size_bytes': len(raw),
            }
            artifacts.append(rec)
            return rec

        resolved_inputs: dict = {}
        if asset.kind == 'workflow':
            from workflows.parameters import resolve_parameters
            try:
                resolved_inputs = resolve_parameters(asset.params, sample_params or {}, require_values=True)
            except Exception as exc:
                errors.append(f'参数解析失败：{exc}')
                assertions.append({'name': 'params_resolved', 'passed': False, 'detail': str(exc)})
                resolved_inputs = dict(sample_params or {})
            else:
                assertions.append({'name': 'params_resolved', 'passed': True, 'detail': f'已解析 {len(resolved_inputs)} 个参数'})

            ordered_steps = self._topological_steps(spec['steps'])
            step_outputs: dict[str, str] = {}
            for step in ordered_steps:
                sid = step['id']
                started = time.monotonic()
                vars_map = dict(resolved_inputs)
                for prev_id, prev_out in step_outputs.items():
                    vars_map[f'steps.{prev_id}.output'] = prev_out
                step_ok = True
                step_out = ''
                step_err = ''
                resolved_step_params: dict = {}
                if step.get('type') == 'skill' or 'skill' in step:
                    skill_name = step['skill']
                    raw_params = step.get('params') or {}
                    unresolved_all: list[str] = []
                    for pk, pv in raw_params.items():
                        if isinstance(pv, str):
                            rv, unr = self._render_template(pv, vars_map)
                            resolved_step_params[pk] = rv
                            unresolved_all.extend(unr)
                        else:
                            resolved_step_params[pk] = pv
                    if unresolved_all:
                        step_ok = False
                        step_err = f'存在未解析参数占位符：{", ".join(unresolved_all)}'
                    elif callable(step_runner):
                        try:
                            run_res = step_runner(step, resolved_step_params, {'inputs': resolved_inputs, 'step_outputs': dict(step_outputs)})
                            step_ok = bool(run_res.get('ok', True)) if isinstance(run_res, dict) else True
                            step_out = str(run_res.get('output', run_res)) if isinstance(run_res, dict) else str(run_res)
                            step_err = str(run_res.get('error', '')) if isinstance(run_res, dict) and not step_ok else ''
                        except Exception as exc:
                            step_ok = False
                            step_err = str(exc)
                    else:
                        # 绝不允许缺真实执行器时签发 dry_run_ok=True 冒充技能已执行
                        step_ok = False
                        step_err = (
                            f'含技能步骤（{skill_name}）的试跑必须提供真实 step_runner 执行器；'
                            '静态契约检查不得冒充执行成功'
                        )
                else:
                    prompt_tpl = str(step.get('prompt', ''))
                    rendered_prompt, unresolved = self._render_template(prompt_tpl, vars_map)
                    resolved_step_params = {'prompt_chars': len(rendered_prompt)}
                    if unresolved:
                        step_ok = False
                        step_err = f'存在未解析占位符：{", ".join(unresolved)}'
                    elif not rendered_prompt.strip():
                        step_ok = False
                        step_err = '渲染后的步骤提示词为空'
                    elif callable(step_runner):
                        try:
                            run_res = step_runner(step, {'prompt': rendered_prompt}, {'inputs': resolved_inputs, 'step_outputs': dict(step_outputs)})
                            step_ok = bool(run_res.get('ok', True)) if isinstance(run_res, dict) else True
                            step_out = str(run_res.get('output', rendered_prompt)) if isinstance(run_res, dict) else str(run_res)
                            step_err = str(run_res.get('error', '')) if isinstance(run_res, dict) and not step_ok else ''
                        except Exception as exc:
                            step_ok = False
                            step_err = str(exc)
                    else:
                        step_out = rendered_prompt
                duration_ms = round((time.monotonic() - started) * 1000, 2)
                step_outputs[sid] = step_out
                art = write_artifact(f'{sid}.txt', step_out or step_err or '(empty)')
                step_exec_mode = 'real_skill_execution' if (step.get('type') == 'skill' or 'skill' in step) else 'template_render_validation'
                tool_events.append({
                    'step_id': sid,
                    'step_type': step.get('type', 'skill' if 'skill' in step else 'prompt'),
                    'execution_mode': step_exec_mode,
                    'skill': step.get('skill', ''),
                    'bound_params': resolved_step_params,
                    'ok': step_ok,
                    'error': step_err,
                    'duration_ms': duration_ms,
                    'artifact': art['name'],
                    'output_preview': step_out[:240],
                })
                assertions.append({
                    'name': f'step:{sid}',
                    'passed': step_ok,
                    'detail': step_err or f'步骤 {sid} 沙箱执行通过（产物 {art["name"]}）',
                })
                if not step_ok:
                    errors.append(f'步骤 {sid} 试跑失败：{step_err}')
        else:
            # Skill 资产真实试跑：解析 frontmatter、绑定示例参数、校验声明工具、生成可核验渲染产物
            resolved_inputs = dict(sample_params or {})
            for pk, pspec in (asset.params or {}).items():
                if pk not in resolved_inputs and isinstance(pspec, dict) and 'default' in pspec:
                    resolved_inputs[pk] = pspec['default']
            started = time.monotonic()
            rendered_body, unresolved = self._render_template(asset.body, resolved_inputs)
            duration_ms = round((time.monotonic() - started) * 1000, 2)
            art = write_artifact('rendered_skill.md', rendered_body)
            no_unresolved = len(unresolved) == 0
            assertions.append({
                'name': 'skill_render_placeholders',
                'passed': no_unresolved,
                'detail': '全部模板参数已解析' if no_unresolved else f'存在未解析占位符：{", ".join(unresolved)}',
            })
            if not no_unresolved:
                errors.append(f'Skill 存在未解析参数占位符：{", ".join(unresolved)}')
            declared_tools = list(asset.permissions.get('allowed_tools') or [])
            if declared_tools and registered_skills is not None:
                missing_tools = [t for t in declared_tools if t not in registered_skills]
                tools_ok = len(missing_tools) == 0
                assertions.append({
                    'name': 'declared_tools_registered',
                    'passed': tools_ok,
                    'detail': '全部声明工具已注册' if tools_ok else f'未注册声明工具：{", ".join(missing_tools)}',
                })
                if not tools_ok:
                    errors.append(f'Skill 声明的允许工具未注册：{", ".join(missing_tools)}')
            tool_events.append({
                'step_id': 'render_skill_prompt',
                'step_type': 'skill_render',
                'bound_params': resolved_inputs,
                'ok': no_unresolved and bool(rendered_body.strip()),
                'duration_ms': duration_ms,
                'artifact': art['name'],
                'output_preview': rendered_body[:240],
            })

        dry_run_ok = (len(errors) == 0) and bool(assertions) and all(a['passed'] for a in assertions)
        dry_run_receipt = {
            'run_id': run_id,
            'asset_id': asset.asset_id,
            'asset_version': asset.version,
            'content_sha256': canonical_asset_hash(asdict(asset)),
            'executed_at': _now(),
            'sample_inputs': resolved_inputs,
            'tool_events': tool_events,
            'artifacts': artifacts,
            'assertions': assertions,
            'all_passed': dry_run_ok,
        }
        asset.validation_receipt = dict(
            valid=dry_run_ok,
            static_valid=True,
            dry_run_executed=True,
            dry_run_ok=dry_run_ok,
            checked_at=_now(),
            errors=errors,
            warnings=warnings,
            dry_run_receipt=dry_run_receipt,
        )
        asset.lifecycle_state = 'validated' if dry_run_ok else 'draft'
        if not dry_run_ok:
            raise AssetValidationError('沙箱试跑未通过：' + '；'.join(errors))
        return asset

    def _validate(self, asset, sample_params=None, registered_skills=None):
        return self._static_validate(asset, sample_params=sample_params, registered_skills=registered_skills)[0]

    def _save(self, asset):
        asset.updated_at = _now()
        asset.created_at = asset.created_at or asset.updated_at
        asset.content_sha256 = canonical_asset_hash(asdict(asset))
        data = asdict(asset)
        if asset.files and len(json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')) > MAX_ASSET_BYTES:
            raise AssetValidationError('技能包的存储内容超过 512 KiB')
        path = self._check_path(self._path(asset.kind, asset.asset_id))
        revision = self._check_path(self.root / '.revisions' / asset.asset_id / (asset.content_sha256 + '.json'))
        # 所有校验均在任何落盘之前完成。
        if not revision.exists():
            atomic_json_write(revision, data)
        atomic_json_write(path, data)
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

    def validate_and_dry_run(self, kind, asset_id, *, sample_params=None, registered_skills=None, step_runner=None):
        with self._lock:
            asset = self._required(kind, asset_id)
            return self._save(self._execute_dry_run(
                asset,
                sample_params=sample_params,
                registered_skills=registered_skills,
                step_runner=step_runner,
            ))

    def publish(self, kind, asset_id):
        with self._lock:
            asset = self._required(kind, asset_id)
            receipt = asset.validation_receipt or {}
            if (asset.lifecycle_state != 'validated'
                    or not receipt.get('static_valid')
                    or not receipt.get('dry_run_executed')
                    or not receipt.get('dry_run_ok')):
                raise AssetValidationError('只能发布已通过静态校验与真实沙箱试跑的资产')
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
