"""在真实可执行包内离线验证阅读链路；不启动GUI、模型或用户数据服务。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import importlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


@contextmanager
def offline_guard():
    """即使被调用模块吞掉异常，也记录网络/子进程尝试并判验证失败。"""
    attempts = {'network': 0, 'subprocess': 0}
    saved = []
    def block(kind):
        def denied(*args, **kwargs):
            attempts[kind] += 1
            raise RuntimeError('离线阅读检查禁止' + kind)
        return denied

    orig_popen = subprocess.Popen

    class _BlockedPopen(orig_popen):
        """保持类形态，避免 Windows asyncio 等模块继承 subprocess.Popen 时触发 TypeError。"""

        def __new__(cls, *args, **kwargs):
            attempts['subprocess'] += 1
            raise RuntimeError('离线阅读检查禁止subprocess')

    for obj, name, kind in (
        (socket, 'create_connection', 'network'),
        (socket.socket, 'connect', 'network'),
        (socket.socket, 'connect_ex', 'network'),
        (os, 'system', 'subprocess'),
        (os, 'fork', 'subprocess'),
        (os, 'posix_spawn', 'subprocess'),
        (os, 'posix_spawnp', 'subprocess'),
    ):
        if hasattr(obj, name):
            saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, block(kind))
    saved.append((subprocess, 'Popen', orig_popen))
    setattr(subprocess, 'Popen', _BlockedPopen)
    try:
        yield attempts
    finally:
        for obj, name, value in reversed(saved):
            setattr(obj, name, value)


def frozen_bundle_root(executable):
    """Locate the backend bundle from a macOS app entry or a PyInstaller onedir entry."""
    directory = Path(executable).resolve().parent
    if directory.name == 'MacOS' and directory.parent.name == 'Contents':
        return directory.parent.parent
    return directory


def run_checks(*, allow_source=False):
    from core.paths import data_root, is_frozen, resource_root
    frozen = is_frozen()
    bundle = frozen_bundle_root(sys.executable) if frozen else None
    checks, modules = [], {}
    report = dict(version=1, mode='frozen' if frozen else 'source',
                  bundle_verified=False, checks=checks)

    def check(name, fn):
        try:
            state = fn()
            checks.append(dict(name=name, state='not_applicable' if state == 'not_applicable' else 'passed'))
        except Exception as exc:
            checks.append(dict(name=name, state='failed', error=f'{type(exc).__name__}: {exc}'[:400]))

    def load(name):
        mod = importlib.import_module(name)
        modules[name] = str(getattr(mod, '__file__', '') or '')
        return mod

    with offline_guard() as attempts:
        check('execution_mode', lambda: _require(frozen or allow_source, '当前不是打包可执行文件'))
        check('isolated_data', lambda: _require(
            data_root().resolve() == Path(os.environ['ASSISTANT_DATA_DIR']).resolve(), '数据目录未隔离'))

        def prompts():
            registry = load('prompts')
            keys = [key for key in registry.list_all() if key.startswith('claim_review.')]
            _require(bool(keys), '没有阅读核查提示')
            for key in keys:
                prompt = registry.get_prompt(key)
                rendered = prompt.render(payload='OFFLINE_READING_FIXTURE')
                _require('OFFLINE_READING_FIXTURE' in rendered, '提示未渲染实际输入')
            report['reading_prompts'] = keys
        check('reading_prompts', prompts)

        sources = [dict(n=n, paper_id='offline-fixture', chunk_id=n,
                        snippet='Readable original evidence for the offline fixture.') for n in (1, 2, 3)]
        def citations():
            mod = load('app.backend.citation_audit')
            result = mod.audit_reply('结论[1][2,3]。', sources)
            _require(result['version'] == 2 and result['resolved'] == 3, '完整引用组未绑定')
        check('citation_groups', citations)

        def claims():
            mod = load('app.backend.claim_review')
            text = '结论。[1,2]'
            entries, selected, coverage = mod.prepare(dict(content=text, sources=sources))
            _require(len(entries) == 1 and entries[0]['text'] == text
                     and entries[0]['citations'] == [1, 2] and set(selected) == {1, 2}
                     and coverage['claim_partition_version'] == 2, '句后引用或新版分句未生效')
            from fastapi import FastAPI
            api = FastAPI()
            mod.register_claim_review_routes(api)
            paths = {route.path for route in api.routes}
            _require({'/api/chat/claim-review/status', '/api/chat/claim-review/qualifier-run',
                      '/api/chat/claim-review/export'}.issubset(paths), '阅读核查路由未注册')
        check('claim_partition_and_routes', claims)

        def requests():
            mod = load('indexer.question_coverage')
            parts = mod.explicit_request_parts('方法如何工作？请说明局限。')
            _require(len(parts) == 2 and parts[-1]['text'] == '请说明局限。', '末尾阅读请求丢失')
        check('trailing_reading_request', requests)

        def scope():
            mod = load('app.backend.method_qualifiers')
            text = '回报相同时，该组不提供任何梯度 [1]。'
            raw = 'When returns coincide, the group supplies no task gradient.'
            src = dict(n=1, paper_id='offline-fixture', chunk_id=1, snippet=raw)
            hints = mod.review_for_reply(text, [src])
            _require(hints['attention'] == 1 and mod.bound_entries(hints, text, [src]) == hints['entries'],
                     '否定提供梯度未形成可重绑的task限定候选')
            guard = load('app.backend.claim_scope')
            entry = dict(id=1, text=text, span=[0, len(text)], citations=[1], verdict='supported',
                         reason='受控建议，仅检查状态契约', parts=[], evidence=[dict(n=1, quote=raw)])
            _require(guard.apply_qualifier_scope([entry], {1: src}, scoped=True) == (1, 1)
                     and entry['verdict'] == 'unknown' and entry['model_verdict'] == 'supported',
                     '句级待核未保留支持建议')
        check('negative_provision_scope', scope)

        def sampling_target():
            mod = load('app.backend.method_claim_review')
            text = '无法直接从 $q^*$ 采样 [1]。'
            src = dict(n=1, paper_id='offline-fixture', chunk_id=1,
                       method_roles=['procedure'], snippet='We estimate expectations using candidate samples.')
            result = mod.review_for_reply(text, [src], '方法如何采样？', True)
            _require(result['attention'] == 1, '带采样对象的可行性字词未回看')
            entry = result['entries'][0]
            _require(text[slice(*entry['span'])] == entry['claim'] == '无法直接从 $q^*$ 采样'
                     and entry['source_checks'][0]['state'] == 'not_located'
                     and entry['state'] == 'needs_review', '采样回看未保持原字或待核边界')
        check('sampling_target_feasibility', sampling_target)

        def method_export():
            mod = load('app.backend.method_claim_review')
            exporter = load('app.backend.export')
            text = '😀无法直接从 $q^*$ 采样 [1]。'
            sources = [dict(n=1, paper_id='offline-fixture', chunk_id=1,
                            method_roles=['procedure'], snippet='We estimate the expectation.')]
            report = mod.review_for_reply(text, sources, '方法如何采样？控制在600字以内。', True)
            message = dict(role='assistant', content=text, sources=sources,
                           citation_audit=dict(method_review=report))
            _require(mod.bound_report(report, text, sources) is not None, '方法回看未绑定保存记录')
            for output in (exporter.to_markdown(dict(messages=[message])), exporter.to_html(dict(messages=[message]))):
                _require('需核对的回复原字' in output and '上限 600' in output
                         and '不证明答复完整或内容正确' in output, '导出丢失方法待核/篇幅限制')
            sources[0]['chunk_id'] = 2
            _require('无法绑定，状态未知' in exporter.to_markdown(dict(messages=[message])), '来源漂移仍被导出为已绑定')
        check('method_review_bound_export', method_export)

        def skill_cache():
            if not frozen:
                return 'not_applicable'
            mod = load('skills')
            cache = resource_root() / 'skills/registry.json'
            _require(not cache.exists(), '包内携带机器生成的技能缓存')
            reg = mod.SkillRouterRegistry(str(resource_root() / 'skills'))
            reg.register('offline-cache-fixture', lambda: 'offline')
            reg.save()
            _require((data_root() / 'skills_registry.json').exists() and not cache.exists(),
                     '默认技能缓存写入了bundle')
        check('frozen_skill_cache', skill_cache)

        def resource_manifest():
            if not frozen:
                report['manifest_checked'] = False
                return 'not_applicable'
            manifest = json.loads((bundle / 'Contents/Resources/SOURCE_MANIFEST.json').read_text())
            prompt_key = 'prompts/data/claim_review.yaml'
            keys = ('app/backend/method_qualifiers.py', 'app/backend/claim_review.py',
                    'app/backend/method_claim_review.py',
                    'core/citation_groups.py', 'indexer/question_coverage.py',
                    prompt_key)
            for key in keys:
                digest = manifest.get(key)
                _require(isinstance(digest, str) and len(digest) == 64, '源码指纹缺少 ' + key)
            digest = hashlib.sha256((resource_root() / prompt_key).read_bytes()).hexdigest()
            _require(digest == manifest[prompt_key], '包内实际资源与指纹不一致：' + prompt_key)
            report['manifest_checked'] = True
        check('reading_resource_manifest', resource_manifest)

        def module_origins():
            origin_root = bundle if frozen else resource_root().resolve()
            _require(bool(modules) and all(path and Path(path).resolve().is_relative_to(origin_root)
                                           for path in modules.values()), '阅读模块从目标根目录外加载')
            report['module_origins'] = modules
        check('module_origins', module_origins)
        check('offline_attempts', lambda: _require(not any(attempts.values()), '出现网络或子进程尝试'))
        report['attempts'] = dict(attempts)
    report['state'] = 'passed' if all(c['state'] in {'passed', 'not_applicable'} for c in checks) else 'failed'
    report['bundle_verified'] = frozen and report['state'] == 'passed'
    return report


def _require(value, reason):
    if not value:
        raise AssertionError(reason)


def main(argv=None):
    parser = argparse.ArgumentParser(description='离线运行包内阅读契约，不启动GUI或模型')
    parser.add_argument('--verify-reading-bundle', action='store_true')
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--allow-source', action='store_true', help='源码回归专用；不声称已验证bundle')
    args = parser.parse_args(argv)
    dest = args.report.resolve()
    if getattr(sys, 'frozen', False) and dest.is_relative_to(frozen_bundle_root(sys.executable)):
        return 2  # 不在已签名包内写报告或临时数据。
    dest.parent.mkdir(parents=True, exist_ok=True)
    previous = os.environ.get('ASSISTANT_DATA_DIR')
    bytecode = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        with tempfile.TemporaryDirectory(prefix='.reading-check-', dir=dest.parent) as temporary:
            os.environ['ASSISTANT_DATA_DIR'] = temporary
            report = run_checks(allow_source=args.allow_source)
            report['data_isolated'] = True
            dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        if report['state'] != 'passed':
            failed = [c for c in report.get('checks', []) if c.get('state') == 'failed']
            print(json.dumps({'failed_checks': failed, 'attempts': report.get('attempts')}, ensure_ascii=False),
                  file=sys.stderr)
        return 0 if report['state'] == 'passed' else 1
    finally:
        sys.dont_write_bytecode = bytecode
        if previous is None:
            os.environ.pop('ASSISTANT_DATA_DIR', None)
        else:
            os.environ['ASSISTANT_DATA_DIR'] = previous


if __name__ == '__main__':
    raise SystemExit(main())
