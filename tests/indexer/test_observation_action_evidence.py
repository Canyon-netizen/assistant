"""观测→行动的选段回归；执行返回值不证明该输入方向已定位。"""
import hashlib
import sqlite3
from pathlib import Path

import pytest

from db.indexer.paper_schema import init_db
from indexer.method_evidence import method_snippet, select_method_evidence
from indexer.search import PaperRetriever

ZH = '方法如何从观测到行动再到新状态？无效动作怎样处理，rolling forecast 与 commit 有何区别？为什么 PPO 与 GRPO 对延迟奖励的归因不同？'
EN = 'How does the method work, turning observations into actions and advancing the state? How are invalid actions, rolling forecasts and commits handled? Explain PPO and GRPO credit assignment.'
DEFINITION = ('3\nPOLICY ENVIRONMENT\nAt each turn the observed state is o, and tokens encode policy action u. '
              'The simulator advances the hidden state x using F(x,u), and the next observation is H(x). '
              'The controller chooses exported levers. ')
WRAPPER = ('Our wrapper validates an action, advances the simulator and returns the next observation, reward, termination and validity flag. '
           'Rolling forecasts and irreversible commits share initial states. GRPO uses group-relative advantages; PPO receives token probabilities. ')
VALIDATION = ('Invalid JSON actions and out-of-range levers are penalized without repair. '
              'A rolling forecast is temporary; commit makes the first transition irreversible. ')
CREDIT = ('We compute PPO token advantages from critic values using bootstrapping and GAE. '
          'GRPO broadcasts a trajectory advantage over tokens, so it cannot distinguish earlier decisions within that trajectory. '
          'PPO training retains generation-time token probabilities while a separate critic supplies token values. '
          'Both algorithms receive the same input states. If rewards are identical, GRPO supplies no task gradient. ')
AUX = ('Credit assignment is not exploration. The critic can propagate reward along an observed trajectory but cannot learn actions that were never sampled. '
       'Our first step initializes training; the second step samples inputs; the third step updates the policy. ')


def library(tmp_path):
    path = tmp_path / 'reading.db'
    with sqlite3.connect(path) as con:
        init_db(con)
        con.execute('INSERT INTO papers(id,title) VALUES (?,?)', ('target', 'Closed-loop controller'))
        for seq, text in enumerate([DEFINITION, WRAPPER, VALIDATION, CREDIT, AUX]):
            con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                        ('target', seq, 'Related Work', text))
    return PaperRetriever(str(path))


def snippets(hits):
    return [method_snippet(h['text'], h['method_excerpt'], 2400) for h in hits]


@pytest.mark.parametrize('question', [ZH, EN])
def test_input_definition_and_execution_credit_fit_original_four_source_budget(tmp_path, question):
    r = library(tmp_path)
    before = hashlib.sha256(Path(r.db_path).read_bytes()).hexdigest()
    hits, status = select_method_evidence(r, question, [], 'target')
    # 冻结所需原文，不允许拿空结果、改写句或只返回下一观测冒充定义。
    assert len(hits) == 4
    assert {h['chunk_id'] for h in hits} == {1, 2, 3, 4}
    assert DEFINITION in snippets(hits) and CREDIT in snippets(hits)
    p = status['process_lookup']
    assert 'observation_action' in p['candidate_topics']
    assert p['missing_topics'] == [] and p['meaning_verified'] is False
    for h, snippet in zip(hits, snippets(hits)):
        ex = h['method_excerpt']
        assert h['text'][ex['start']:ex['end']] == snippet
        assert len(snippet) <= 2400
    assert hashlib.sha256(Path(r.db_path).read_bytes()).hexdigest() == before


def test_small_budget_reports_missing_input_direction_instead_of_using_return_value(tmp_path):
    r = library(tmp_path)
    # 一位由明确公式原窗占据，另一位仍先分配多个执行线索。
    with sqlite3.connect(r.db_path) as con:
        con.execute('UPDATE chunks SET section=? WHERE id=4', ('Methods',))
    raw = r._hydrate([4], {})[0]
    raw['formula_excerpt'] = {'start': 0, 'end': len(CREDIT)}
    hits, status = select_method_evidence(r, ZH, [raw], 'target', limit=2)
    assert len(hits) == 2 and 1 not in [h['chunk_id'] for h in hits]
    p = status['process_lookup']
    assert 'state_flow' in p['candidate_topics']
    assert 'observation_action' in p['missing_topics']
    assert p['meaning_verified'] is False


@pytest.mark.parametrize('barrier', ['no_definition', 'excluded', 'gap', 'reference', 'prompt'])
def test_missing_or_protected_definition_cannot_be_filled_by_wrapper(tmp_path, barrier):
    r = library(tmp_path)
    options = {}
    with sqlite3.connect(r.db_path) as con:
        if barrier == 'no_definition':
            con.execute('UPDATE chunks SET text=? WHERE id=1', ('3\nPOLICY ENVIRONMENT\n' + WRAPPER,))
        elif barrier == 'excluded':
            options['exclude_chunks'] = [1]
        elif barrier == 'gap':
            # 后续块仍可各自有章节，但不能跨空洞继承已排除输入定义。
            con.execute('UPDATE chunks SET seq=seq+3 WHERE id>1')
            options['exclude_chunks'] = [1]
        elif barrier == 'reference':
            con.execute('UPDATE chunks SET section=? WHERE id=1', ('References',))
        else:
            con.execute('UPDATE chunks SET text=? WHERE id=1', ('Table 3: Full Evaluation Prompt\nYou are an evaluator.\n' + DEFINITION,))
    hits, status = select_method_evidence(r, ZH, [], 'target', **options)
    assert DEFINITION not in snippets(hits)
    assert 'observation_action' in status['process_lookup']['missing_topics']
    assert status['process_lookup']['meaning_verified'] is False


def test_question_only_about_executed_action_does_not_request_observation_encoding(tmp_path):
    r = library(tmp_path)
    _, status = select_method_evidence(r, 'How does the method work with invalid actions and rolling forecasts?', [], 'target')
    assert 'observation_action' not in status['process_lookup']['requested_topics']


@pytest.mark.parametrize('question', ['方法如何处理观测？无效动作有什么处罚？', 'How does the method work with observations? Which actions are invalid?'])
def test_separate_questions_do_not_invent_observation_to_action_request(question):
    from indexer._method_process import _process_request
    assert 'observation_action' not in _process_request(question)[0]


@pytest.mark.parametrize('raw', [WRAPPER,
    'An action advances the simulator and returns the next observation. Generated reward trains the policy.',
    'An action is generated from policy tokens. The next observation is computed afterward.'])
def test_execution_only_or_reversed_direction_cannot_count_as_observation_encoding(raw):
    from indexer._method_process import _process_cues
    assert _process_cues(raw, ['observation_action']) == []
