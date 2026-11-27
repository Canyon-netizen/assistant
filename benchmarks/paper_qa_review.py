"""论文答案的逐项审核回执；不调用模型，不把生成成功或词项命中当理解分。"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from core.generation_provenance import answer_model
import re

VERDICTS = {'pass', 'fail', 'unassessed'}


def digest(value) -> str:
    """规范 JSON 内容指纹；缩进变化不影响绑定，任何字段变化都会影响。"""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def generation_state(result: dict | None) -> str:
    if result is None:
        return 'not_run'
    saved = result.get('generation_status')
    if saved == 'truncated':
        return 'truncated'
    if saved in {'failed', 'interrupted', 'stopped'}:
        return 'interrupted' if saved != 'failed' else 'failed'
    if result.get('error'):
        return 'interrupted' if result.get('model_partial_reply') else 'failed'
    if not isinstance(result.get('reply'), str) or not result['reply'].strip():
        return 'failed'
    if saved not in (None, 'complete'):
        return 'failed'
    return 'complete'


def _index(cases, results):
    if not isinstance(cases, list) or not cases or not isinstance(results, list):
        raise ValueError('题集必须非空，结果必须是数组')
    case_map, result_map = {}, {}
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get('id'), str) or not case['id'] or case['id'] in case_map:
            raise ValueError('题目 ID 缺失或重复')
        expected = case.get('expected', [])
        if not isinstance(expected, list) or any(not isinstance(e, str) or not e.strip() for e in expected):
            raise ValueError('冻结核对要点必须是非空字符串列表')
        if case.get('mode', 'scoped') not in {'scoped', 'fulltext'}:
            raise ValueError('未知评测模式')
        case_map[case['id']] = case
    for result in results:
        if not isinstance(result, dict) or result.get('id') not in case_map or result['id'] in result_map:
            raise ValueError('结果含未知或重复题目')
        case = case_map[result['id']]
        for key in ('paper_id', 'question', 'source_path', 'source_sha256'):
            if result.get(key) != case.get(key):
                raise ValueError('结果与冻结题目不一致：' + key)
        if result.get('mode', 'scoped') != case.get('mode', 'scoped'):
            raise ValueError('结果模式与题集不一致')
        result_map[result['id']] = result
    return case_map, result_map


def build_review_template(cases, results, metadata) -> dict:
    _index(cases, results)
    if not isinstance(metadata, dict):
        raise ValueError('运行元数据必须是对象')
    return {'version': 1, 'fingerprint_basis': 'canonical_json_sha256',
        'cases_digest': digest(cases), 'results_digest': digest(results),
        'metadata_digest': digest(metadata), 'reviewer': {'kind': '', 'id': ''},
        'questions': [{'id': c['id'], 'checks': [
            {'index': i, 'criterion': criterion, 'verdict': 'unassessed',
             'rationale': '', 'answer_quote': '', 'source_quote': '', 'source_basis': 'retrieved'}
            for i, criterion in enumerate(c.get('expected', []), 1)]} for c in cases]}


def _validate_review(cases, results, metadata, review):
    case_map, result_map = _index(cases, results)
    if not isinstance(review, dict) or review.get('version') != 1:
        raise ValueError('未知审核格式')
    reference = build_review_template(cases, results, metadata)
    for key in ('fingerprint_basis', 'cases_digest', 'results_digest', 'metadata_digest'):
        if review.get(key) != reference[key]:
            raise ValueError('审核绑定失效：' + key)
    questions = review.get('questions')
    if not isinstance(questions, list) or len(questions) != len(cases):
        raise ValueError('审核必须保留全部题目')
    seen, graded, review_map = set(), False, {}
    for row in questions:
        cid = row.get('id') if isinstance(row, dict) else None
        if cid not in case_map or cid in seen:
            raise ValueError('审核含未知或重复题目')
        seen.add(cid)
        checks = row.get('checks')
        expected = case_map[cid].get('expected', [])
        if not isinstance(checks, list) or len(checks) != len(expected):
            raise ValueError('审核不可添加或删除冻结核对要点')
        result = result_map.get(cid)
        for i, (check, criterion) in enumerate(zip(checks, expected), 1):
            if not isinstance(check, dict) or check.get('index') != i or check.get('criterion') != criterion:
                raise ValueError('审核核对要点被改写或重排')
            verdict = check.get('verdict')
            if verdict not in VERDICTS:
                raise ValueError('未知核对结论')
            if verdict == 'unassessed':
                continue
            if generation_state(result) != 'complete':
                raise ValueError('未完成生成的题目不能评为通过或错误')
            model, identity_state = answer_model(result.get('generation_provenance'))
            if model is None:
                raise ValueError('本条回答的模型留档不可用于评分：' + identity_state)
            graded = True
            for key in ('rationale', 'answer_quote', 'source_quote'):
                if not isinstance(check.get(key), str) or not check[key].strip():
                    raise ValueError('已核对结论必须记录理由、答案引用和原文引用')
            if check['answer_quote'] not in result['reply']:
                raise ValueError('答案引用不在实际回答中')
            basis = check.get('source_basis')
            if basis == 'retrieved':
                source_texts = [s.get('snippet', '') for s in result.get('sources', []) if isinstance(s, dict)]
            elif basis == 'paper':
                path = Path(case_map[cid]['source_path'])
                if hashlib.sha256(path.read_bytes()).hexdigest() != case_map[cid]['source_sha256']:
                    raise ValueError('原文指纹改变，审核失效')
                source_texts = [path.read_text(encoding='utf-8')]
            else:
                raise ValueError('原文引用依据必须是 retrieved 或 paper')
            if not any(isinstance(t, str) and check['source_quote'] in t for t in source_texts):
                raise ValueError('原文引用不在所选依据中')
        review_map[cid] = checks
    reviewer = review.get('reviewer')
    if not isinstance(reviewer, dict):
        raise ValueError('缺少评估者')
    if graded:
        if reviewer.get('kind') not in {'human', 'agent'} or not isinstance(reviewer.get('id'), str) or not reviewer['id'].strip():
            raise ValueError('已核对结论必须声明评估者身份和 human/agent 类型')
        if not all(isinstance(metadata.get(k), str) and metadata[k].strip() for k in ('provider', 'model')):
            raise ValueError('已核对答案必须保留被测模型身份')
    return result_map, review_map


def _counts(rows):
    complete = sum(r['generation_status'] == 'complete' for r in rows)
    checks = [c for r in rows for c in r['checks']]
    passed = sum(c['verdict'] == 'pass' for c in checks)
    failed = sum(c['verdict'] == 'fail' for c in checks)
    reviewed = passed + failed
    return {'questions': len(rows), 'completed_generations': complete,
        'incomplete_generations': len(rows) - complete, 'frozen_checks': len(checks),
        'reviewed_checks': reviewed, 'passed_checks': passed, 'failed_checks': failed,
        'unassessed_checks': len(checks) - reviewed,
        'reviewed_criterion_pass_rate': passed / reviewed if reviewed else None,
        'review_coverage': reviewed / len(checks) if checks else None}


def build_review_report(cases, results, metadata, review) -> dict:
    result_map, review_map = _validate_review(cases, results, metadata, review)
    rows = []
    for case in cases:
        result = result_map.get(case['id'])
        checks = review_map[case['id']]
        reviewed = sum(c['verdict'] != 'unassessed' for c in checks)
        state = generation_state(result)
        evaluation = ('generation_incomplete' if state != 'complete' else
            'no_frozen_rubric' if not checks else 'review_complete' if reviewed == len(checks) else
            'partial_review' if reviewed else 'pending_review')
        model, identity_state = answer_model((result or {}).get('generation_provenance'))
        rows.append({'id': case['id'], 'paper_id': case['paper_id'],
            'question': case['question'], 'mode': case.get('mode', 'scoped'),
            'generation_status': state, 'evaluation_status': evaluation,
            'generation_provenance': (result or {}).get('generation_provenance'),
            'model_identity': model, 'model_identity_status': identity_state,
            'checks': checks, 'reply': result.get('reply', '') if result else '',
            'model_partial_reply': result.get('model_partial_reply', '') if result else '',
            'error': result.get('error') if result else 'not_run',
            'sources': result.get('sources', []) if result else [],
            'events': result.get('events', []) if result else []})
    scoped = [r for r in rows if r['mode'] == 'scoped']
    diagnostics = [r for r in rows if r['mode'] == 'fulltext']
    return {'version': 1, 'created_at': datetime.now(timezone.utc).isoformat(),
        'cases_digest': digest(cases), 'results_digest': digest(results), 'metadata_digest': digest(metadata),
        'model': {k: metadata.get(k) for k in ('provider', 'model', 'base_url')},
        'model_identity_basis': 'per_answer_generation',
        'reviewer': review['reviewer'],
        'runtime': {k: metadata.get(k) for k in ('max_tokens', 'reasoning_mode', 'temperature',
            'snapshot_sha256', 'original_database_unchanged', 'source_code_sha256')},
        'normal_scoped': _counts(scoped),
        'fulltext_diagnostic': _counts(diagnostics), 'questions': rows,
        'overall_understanding_score': None,
        'limits': ['不自动评分；生成完成、引用数量和词项命中不等于理解正确。',
            '核对率只覆盖已审核的冻结要点，未评项不算零分；完整文本对照单列。',
            '引用验证只检查文字确实存在，结论的逻辑及数学含义由声明的评估者负责。',
            '有限样本不能代表整个论文库；评估者身份是声明值，不冒充独立盲评。']}


def _fence(text: str) -> str:
    fence = '`' * max(3, 1 + max((len(m.group()) for m in re.finditer(r'`+', text)), default=0))
    return fence + '\n' + text + '\n' + fence + '\n'


def render_review_report(report) -> str:
    lines = ['# 本地论文答案审核回执\n', '尚未自动评分；总体论文理解分数未获得。\n',
        '开始时的配置声明（不能代替逐题留档）：' + _fence(json.dumps(report['model'], ensure_ascii=False)),
        '评估者声明：' + _fence(json.dumps(report['reviewer'], ensure_ascii=False)),
        '运行条件与原库状态：' + _fence(json.dumps(report['runtime'], ensure_ascii=False, indent=2)),
        '| 路径 | 题数 | 生成完成 | 已核对/冻结要点 | 通过/错误 | 未评 | 已核对要点通过率 |',
        '|---|---:|---:|---:|---:|---:|---|']
    for name, key in [('正常单篇聊天', 'normal_scoped'), ('完整文本诊断', 'fulltext_diagnostic')]:
        count = report[key]
        rate = count['reviewed_criterion_pass_rate']
        label = '未获得' if rate is None else f'{rate:.1%}（仅已审核要点）'
        lines.append(f"| {name} | {count['questions']} | {count['completed_generations']} | "
            f"{count['reviewed_checks']}/{count['frozen_checks']} | {count['passed_checks']}/{count['failed_checks']} | "
            f"{count['unassessed_checks']} | {label} |")
    lines += ['', *report['limits'], '']
    for row in report['questions']:
        lines += ['## ' + row['id'], '', '问题：', _fence(row['question']),
            '状态：' + row['generation_status'] + ' / ' + row['evaluation_status'], '',
            '本题模型留档：' + row['model_identity_status'],
            _fence(json.dumps(row['generation_provenance'], ensure_ascii=False, indent=2)),
            '实际回答（失败时可能是应用失败提示）：', _fence(row['reply'])]
        if row['model_partial_reply']:
            lines += ['实际收到的未完成模型片段：', _fence(row['model_partial_reply'])]
        lines += ['冻结要点及核对记录：', _fence(json.dumps(row['checks'], ensure_ascii=False, indent=2)),
            '实际投递的来源与检索状态：',
            _fence(json.dumps({'sources': row['sources'], 'events': row['events']}, ensure_ascii=False, indent=2))]
    return '\n'.join(lines)


def write_review_package(out: Path, template, report) -> None:
    """调用方已创建新私有目录；不覆盖已有审核。"""
    artifacts = {'review_template.json': json.dumps(template, ensure_ascii=False, indent=2),
        'review_report.json': json.dumps(report, ensure_ascii=False, indent=2),
        'review_report.md': render_review_report(report)}
    if any((out / name).exists() for name in artifacts):
        raise FileExistsError('审核文件已存在，不覆盖')
    for name, value in artifacts.items():
        with (out / name).open('x', encoding='utf-8') as handle:
            handle.write(value + '\n')
