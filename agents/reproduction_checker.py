"""B-013-3：按用户参照核对本次实验指标；无需模型或网络。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import localcontext
from pathlib import Path

from core.reproduction_metrics import MAX_BYTES, metric_number, strict_json, validate_document


def _cell(value):
    return str(value).replace('\n', ' ').replace('\r', ' ').replace('|', '\\|')


@dataclass
class ReproductionChecker:
    reference_path: str = ''

    def check(self, execution):
        result = self._check(execution)
        from core.reproduction_repository import FULL_COMMIT, SCOPE, safe_source_url
        raw = execution.get('repository') if isinstance(execution, dict) else None
        repository = {'state': 'unverified', 'reason': '未绑定用户仓库来源与版本'}
        if isinstance(raw, dict):
            if (raw.get('state') == 'bound' and isinstance(raw.get('commit'), str)
                    and FULL_COMMIT.fullmatch(raw['commit']) and raw.get('scope') == SCOPE
                    and raw.get('tracked_clean') is True):
                repository = {key: raw.get(key) for key in ('state', 'commit', 'requested_ref', 'scope')}
                repository['source_url'] = safe_source_url(raw.get('source_url'))
                repository['transport_url'] = safe_source_url(raw.get('transport_url', raw.get('source_url')))
            elif raw.get('state') == 'blocked':
                repository = {'state': 'blocked', 'reason': str(raw.get('reason', '仓库校验未通过'))[:500]}
        lines = ['', '## 仓库与版本证据', '']
        if repository['state'] == 'bound':
            lines += ['来源：' + _cell(repository['source_url']), 'Git 配置解析后的地址：' + _cell(repository['transport_url']),
                      '完整 commit：`' + repository['commit'] + '`',
                      '请求版本：' + _cell(repository.get('requested_ref') or '未指定，使用已准备的 HEAD'),
                      '校验范围：每条命令启动前核对 origin、HEAD 和已跟踪文件；未检查远端最新提交。',
                      '来源由用户指定，是否为论文官方仓库尚未核查；未跟踪文件、运行中的自修改及外部代码未验证。']
        else:
            lines += ['仓库来源未绑定：' + _cell(repository['reason']) + '。']
        result['repository'] = repository
        result['markdown'] += '\n'.join(lines) + '\n'
        return result

    def _check(self, execution):
        provenance = {}
        reference = {}
        try:
            if not isinstance(execution, dict) or execution.get('dry_run') is not False:
                return self._result('unverified', '本次没有可核对的真实实验执行（可能为干跑）')
            if execution.get('error') or execution.get('failed') is not None:
                return self._result('unverified', '本次执行失败，不能用失败命令的输出证明复现')
            captured = execution.get('metrics_capture')
            if not isinstance(captured, dict) or captured.get('state') != 'captured':
                reason = captured.get('reason', '') if isinstance(captured, dict) else ''
                return self._result('unverified', reason or '本次实验没有结构化指标')
            provenance = captured.get('producer')
            steps = execution.get('steps')
            if not isinstance(provenance, dict) or not isinstance(steps, list):
                provenance = {}
                raise ValueError('指标缺少本次实验命令来源')
            index = provenance.get('step_index')
            executed = execution.get('executed')
            if (type(index) is not int or type(executed) is not int or not 1 <= index <= executed <= len(steps)
                    or provenance.get('returncode') != 0 or type(provenance.get('returncode')) is not int):
                raise ValueError('指标来源步骤没有成功执行证据')
            step = steps[index - 1]
            if (not isinstance(step, dict) or step.get('role') != 'experiment'
                    or not isinstance(step.get('cmd'), str) or not step['cmd'].strip()
                    or step.get('cmd') != provenance.get('command')):
                raise ValueError('指标来源不是本次用户实验命令')
            observed = validate_document(captured.get('data'))
            if not self.reference_path:
                return self._result('unverified', '未提供论文指标参照文件', provenance=provenance)
            path = Path(self.reference_path).expanduser()
            if not path.is_absolute() or not path.is_file():
                raise ValueError('参照文件须为存在的普通文件绝对路径')
            with path.open('rb') as file:
                raw = file.read(MAX_BYTES + 1)
            reference = {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'status': 'user_provided'}
            expected = validate_document(strict_json(raw), reference=True)
            if json.dumps(expected['conditions'], sort_keys=True) != json.dumps(observed['conditions'], sort_keys=True):
                return self._result('unverified', '实验条件与参照不一致，未进行数值比较',
                    reference=reference, provenance=provenance,
                    conditions={'reference': expected['conditions'], 'observed': observed['conditions']})
            rows = []
            by_name = {m['name']: m for m in observed['metrics']}
            with localcontext() as ctx:
                ctx.prec = 1024  # 覆盖有限浮点范围的相减，避免容差边界被二进制误差改变。
                for metric in expected['metrics']:
                    value = metric_number(metric['value'])
                    allowed = metric_number(metric['atol']) + metric_number(metric['rtol']) * abs(value)
                    row = {'name': metric['name'], 'unit': metric['unit'], 'reference': str(value),
                           'source': metric['source'], 'atol': str(metric_number(metric['atol'])),
                           'rtol': str(metric_number(metric['rtol'])), 'allowed_delta': str(allowed),
                           'observed': None, 'delta': None, 'status': 'missing_observed'}
                    measured = by_name.get(metric['name'])
                    if measured is not None:
                        row['observed'], row['observed_unit'] = str(metric_number(measured['value'])), measured['unit']
                        if measured['unit'] != metric['unit']:
                            row['status'] = 'unit_mismatch'
                        else:
                            delta = metric_number(measured['value']) - value
                            row['delta'] = str(delta)
                            row['status'] = 'in_tolerance' if abs(delta) <= allowed else 'out_of_tolerance'
                    rows.append(row)
            counts = {state: sum(r['status'] == state for r in rows) for state in
                      ['in_tolerance', 'out_of_tolerance', 'missing_observed', 'unit_mismatch']}
            status = 'deviation' if counts['out_of_tolerance'] else (
                'verified' if counts['in_tolerance'] == len(rows) else 'partial' if counts['in_tolerance'] else 'unverified')
            extra = sorted(set(by_name) - {m['name'] for m in expected['metrics']})
            return self._result(status, f"核对 {len(rows)} 个参照指标：{counts['in_tolerance']} 项在容差内，"
                f"{counts['out_of_tolerance']} 项超出容差，{counts['missing_observed'] + counts['unit_mismatch']} 项不可比较",
                rows=rows, counts=counts, reference=reference, provenance=provenance,
                conditions=expected['conditions'], unchecked_metrics=extra)
        except (OSError, ValueError, TypeError, UnicodeError) as exc:
            return self._result('invalid', f'核对输入不可读：{exc}'[:500], reference=reference, provenance=provenance)

    @staticmethod
    def _result(status, reason, **details):
        labels = {'verified': '参照指标在显式容差内', 'deviation': '指标超出显式容差',
                  'partial': '仅部分指标可核对', 'unverified': '尚不能核对', 'invalid': '核对输入无效'}
        lines = ['# 复现指标核对', '', f'结论：{labels[status]}。', '', reason,
                 '', '范围：仅核对本次命令输出与用户参照的数值一致性；论文出处真实性、实验协议正确性和统计显著性未验证。']
        if details.get('conditions'):
            lines += ['', '实验条件：`' + json.dumps(details['conditions'], ensure_ascii=False, sort_keys=True) + '`']
        if details.get('reference'):
            ref = details['reference']
            lines += ['', f"参照文件：{ref.get('path', '')}", f"参照 SHA-256：{ref.get('sha256', '')}（用户提供，出处未自动核查）"]
        if details.get('provenance'):
            lines += ['', f"指标来源：本次成功实验命令第 {details['provenance'].get('step_index')} 步。"]
        if details.get('rows'):
            lines += ['', '| 指标 | 单位 | 参照 | 本次测量 | 差值 | 允许绝对差 | 核对 | 参照出处 |',
                      '|---|---|---:|---:|---:|---:|---|---|']
            row_labels = {'in_tolerance': '在容差内', 'out_of_tolerance': '超出容差',
                          'missing_observed': '未取得测量', 'unit_mismatch': '单位不一致'}
            for row in details['rows']:
                cells = [row['name'], row['unit'], row['reference'], row['observed'] if row['observed'] is not None else '未取得',
                         row['delta'] if row['delta'] is not None else '未比较', row['allowed_delta'], row_labels[row['status']], row['source']]
                lines.append('| ' + ' | '.join(_cell(v) for v in cells) + ' |')
        if details.get('unchecked_metrics'):
            lines += ['', '未在参照中声明的指标未核对：' + '、'.join(details['unchecked_metrics'])]
        result = {'status': status, 'reason': reason, 'scope': 'numeric_consistency_only',
                  'markdown': '\n'.join(lines) + '\n', **details}
        if status != 'verified':
            result['warnings'] = [reason]
        return result
