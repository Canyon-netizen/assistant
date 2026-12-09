"""装置验证审核回执，不将桩答案的通过率当实际模型成绩。"""
import copy
import json
from pathlib import Path

import pytest

from benchmarks.paper_qa_review import (build_review_template, build_review_report,
    generation_state, render_review_report, write_review_package)
from scripts.probes.evaluate_local_paper_qa import fingerprint
from scripts.probes.review_local_paper_qa import main


@pytest.fixture
def artifacts(tmp_path):
    source = tmp_path / 'paper.txt'
    source.write_text('An agent simulation uses ten agents.\n' * 50)
    cases = [{'id': 'method', 'paper_id': 'paper', 'question': 'Which method?',
        'source_path': str(source), 'source_sha256': fingerprint(source),
        'expected': ['simulation, not animal experiment', 'ten agents']}]
    results = [{k: cases[0][k] for k in ('id', 'paper_id', 'question', 'source_path', 'source_sha256')}]
    results[0].update(mode='scoped', reply='The simulation uses ten agents.', error=None,
        generation_status='complete', sources=[{'snippet': 'An agent simulation uses ten agents.'}])
    results[0]['generation_provenance'] = {'version':1, 'attempts':[{'provider':'fixture_only', 'requested_model':'fixture_not_real', 'base_url':'http://127.0.0.1:9', 'reported_models':[], 'status':'complete'}]}
    metadata = {'provider': 'fixture_only', 'model': 'fixture_not_real',
        'original_database_unchanged': True}
    return cases, results, metadata


def graded(artifacts):
    cases, results, metadata = artifacts
    review = build_review_template(*artifacts)
    review['reviewer'] = {'kind': 'agent', 'id': 'test_fixture_not_a_real_grader'}
    for check in review['questions'][0]['checks']:
        check.update(verdict='pass', rationale='Fixture assertion only.',
            answer_quote='simulation uses ten agents', source_quote='simulation uses ten agents')
    return review


def test_generation_is_not_a_score_and_unassessed_is_not_zero(artifacts):
    review = build_review_template(*artifacts)
    report = build_review_report(*artifacts, review)
    counts = report['normal_scoped']
    assert counts['completed_generations'] == 1
    assert counts['reviewed_checks'] == 0 and counts['unassessed_checks'] == 2
    assert counts['reviewed_criterion_pass_rate'] is None
    assert report['overall_understanding_score'] is None
    assert report['questions'][0]['evaluation_status'] == 'pending_review'
    assert '未获得' in render_review_report(report)


@pytest.mark.parametrize('result,state',[(None, 'not_run'), ({'reply': ' '}, 'failed'),
    ({'reply': 'application failure text', 'error': 'failed'}, 'failed'),
    ({'reply': 'part', 'error': 'EOF', 'model_partial_reply': 'part'}, 'interrupted'),
    ({'reply': 'part', 'generation_status': 'stopped'}, 'interrupted'),
    ({'reply': 'answer', 'generation_status': 'unknown'}, 'failed'),
    ({'reply': 'answer'}, 'complete')])
def test_generation_states_do_not_promote_failure_text(result, state):
    assert generation_state(result) == state


def test_partial_review_counts_only_explicit_checks_and_records_identity(artifacts):
    review = graded(artifacts)
    review['questions'][0]['checks'][1]['verdict'] = 'unassessed'
    report = build_review_report(*artifacts, review)
    assert report['normal_scoped']['reviewed_checks'] == 1
    assert report['normal_scoped']['review_coverage'] == .5
    assert report['normal_scoped']['reviewed_criterion_pass_rate'] == 1
    assert report['questions'][0]['evaluation_status'] == 'partial_review'
    assert report['reviewer']['kind'] == 'agent'
    assert report['overall_understanding_score'] is None


def test_fulltext_diagnostics_do_not_raise_normal_scoped_rate(artifacts):
    cases, results, metadata = artifacts
    cases.append(dict(cases[0], id='diagnostic', mode='fulltext'))
    results.append(dict(results[0], id='diagnostic', mode='fulltext'))
    review = build_review_template(*artifacts)
    review['reviewer'] = {'kind': 'human', 'id': 'declared_fixture'}
    for c in review['questions'][1]['checks']:
        c.update(verdict='pass', rationale='Fixture only', answer_quote='ten agents',
                 source_quote='ten agents', source_basis='paper')
    report = build_review_report(*artifacts, review)
    assert report['normal_scoped']['reviewed_criterion_pass_rate'] is None
    assert report['fulltext_diagnostic']['reviewed_checks'] == 2


@pytest.mark.parametrize('field', ['cases_digest', 'results_digest', 'metadata_digest'])
def test_changed_artifacts_invalidate_existing_review(artifacts, field):
    review = graded(artifacts)
    review[field] = 'different'
    with pytest.raises(ValueError, match='绑定失效'):
        build_review_report(*artifacts, review)


@pytest.mark.parametrize('change', ['verdict', 'criterion', 'missing_check', 'missing_question',
    'reviewer', 'rationale', 'answer_quote', 'source_quote', 'source_basis'])
def test_review_requires_actual_quotes_identity_and_frozen_checks(artifacts, change):
    review = graded(artifacts)
    check = review['questions'][0]['checks'][0]
    if change == 'missing_check': review['questions'][0]['checks'].pop()
    elif change == 'missing_question': review['questions'].clear()
    elif change == 'reviewer': review['reviewer'] = {'kind': '', 'id': ''}
    else: check[change] = '' if change == 'rationale' else 'invented'
    with pytest.raises(ValueError): build_review_report(*artifacts, review)


@pytest.mark.parametrize('state', ['failed', 'interrupted', 'stopped'])
def test_incomplete_answers_cannot_receive_pass_or_fail(artifacts, state):
    artifacts[1][0]['generation_status'] = state
    review = graded(artifacts)
    with pytest.raises(ValueError, match='未完成生成'):
        build_review_report(*artifacts, review)


def test_empty_reply_cannot_be_graded_as_correct(artifacts):
    artifacts[1][0]['reply'] = ''
    with pytest.raises(ValueError, match='未完成生成'):
        build_review_report(*artifacts, graded(artifacts))


def test_changed_original_quote_file_is_rejected(artifacts):
    review = graded(artifacts)
    review['questions'][0]['checks'][0]['source_basis'] = 'paper'
    path = Path(artifacts[0][0]['source_path'])
    path.write_text(path.read_text() + 'Changed source after freeze')
    with pytest.raises(ValueError, match='原文指纹'):
        build_review_report(*artifacts, review)


@pytest.mark.parametrize('change', ['duplicate', 'unknown', 'question', 'mode'])
def test_results_cannot_substitute_another_question_or_mode(artifacts, change):
    cases, results, metadata = artifacts
    if change == 'duplicate': results.append(copy.deepcopy(results[0]))
    elif change == 'unknown': results[0]['id'] = 'unknown'
    else: results[0][change] = 'changed'
    with pytest.raises(ValueError): build_review_template(*artifacts)


def test_missing_result_and_no_rubric_are_not_completed_evaluations(artifacts):
    cases, results, metadata = artifacts
    report = build_review_report(cases, [], metadata, build_review_template(cases, [], metadata))
    assert report['questions'][0]['generation_status'] == 'not_run'
    cases[0].pop('expected')
    report = build_review_report(*artifacts, build_review_template(*artifacts))
    assert report['questions'][0]['evaluation_status'] == 'no_frozen_rubric'
    assert report['normal_scoped']['review_coverage'] is None


def test_markdown_keeps_answer_fences_inside_literal_blocks_and_does_not_overwrite(artifacts, tmp_path):
    artifacts[1][0]['reply'] = 'answer\n```\n# forged heading\n````'
    template = build_review_template(*artifacts)
    report = build_review_report(*artifacts, template)
    text = render_review_report(report)
    assert '`````\nanswer\n```\n# forged heading\n````\n`````' in text
    write_review_package(tmp_path, template, report)
    before = (tmp_path / 'review_report.json').read_bytes()
    with pytest.raises(FileExistsError): write_review_package(tmp_path, template, report)
    assert (tmp_path / 'review_report.json').read_bytes() == before


def test_cli_exports_review_without_invoking_a_model_and_keeps_errors_private(artifacts, tmp_path, capsys):
    paths = []
    for name, value in zip(('cases', 'results', 'metadata'), artifacts):
        p = tmp_path / (name + '.json');p.write_text(json.dumps(value));paths += ['--' + name, str(p)]
    out = tmp_path / 'audit'
    assert main(paths + ['--out', str(out)]) == 0
    report = json.loads((out / 'review_report.json').read_text())
    assert report['normal_scoped']['reviewed_checks'] == 0
    assert out.stat().st_mode & 0o777 == 0o700
    bad = tmp_path / 'private-parse.json';bad.write_text('secret credential malformed JSON')
    with pytest.raises(SystemExit) as exc:
        main(['--cases', str(bad), *paths[2:], '--out', str(tmp_path / 'bad')])
    assert exc.value.code == 2
    assert 'secret credential' not in capsys.readouterr().err


@pytest.mark.parametrize('change',['missing','unknown','ambiguous','incomplete','bad_type'])
def test_each_answer_requires_its_own_complete_unambiguous_model_record(artifacts,change):
    result=artifacts[1][0]
    if change=='missing':result.pop('generation_provenance')
    else:
        record=result['generation_provenance']['attempts'][0]
        if change=='unknown':record['requested_model']=None
        elif change=='ambiguous':record['reported_models']=['A','B']
        elif change=='incomplete':record['status']='failed'
        else:record['status']=[]
    review=graded(artifacts)
    with pytest.raises(ValueError,match='模型留档'):build_review_report(*artifacts,review)
    unassessed=build_review_report(*artifacts,build_review_template(*artifacts))
    assert unassessed['normal_scoped']['reviewed_checks']==0
    assert unassessed['questions'][0]['model_identity'] is None


def test_run_start_settings_do_not_replace_per_answer_identity(artifacts):
    artifacts[2]['model']='different-start-setting'
    report=build_review_report(*artifacts,graded(artifacts))
    assert report['model']['model']=='different-start-setting'
    assert report['questions'][0]['model_identity']['requested_model']=='fixture_not_real'
    assert '不能代替逐题留档' in render_review_report(report)


def test_model_record_changes_invalidate_an_existing_review(artifacts):
    review=graded(artifacts)
    artifacts[1][0]['generation_provenance']['attempts'][0]['requested_model']='changed'
    with pytest.raises(ValueError,match='审核绑定'):build_review_report(*artifacts,review)
