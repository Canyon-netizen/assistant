"""真实评审实现：受控模型可以说谎，引句守卫必须拒绝伪造证据。"""
import json

import pytest

from agents import SourceClaimReviewer
from prompts import get_prompt, get_snapshot, verify_snapshot


QUOTE = 'Accuracy was 12% on the held-out dataset.'
SOURCES = {7: {"n": 7, "paper_id": "fixture", "chunk_id": 19, "snippet": QUOTE, "title": "Study"}}
CLAIMS = [{"id": 1, "text": "准确率为 12% [7]。", "span": [0, 14], "citations": [7], "reason": ""}]


def item(**extra):
    return {"id": 1, "verdict": "supported", "reason": "片段明确报告该值", "evidence": [{"n": 7, "quote": QUOTE}], **extra}


class Model:
    model = "controlled-fixture"
    def __init__(self, items=None, raw=None, truncated=False):
        self.items = [item()] if items is None else items
        self.raw, self.truncated, self.calls = raw, truncated, []
    def chat_full(self, **kwargs):
        self.calls.append(kwargs)
        claims = json.loads(kwargs['user'].split('输入：', 1)[1])['claims']
        text_by_id = {c['id']: c['text'] for c in claims}
        rows = []
        for value in self.items:
            row = dict(value)
            row.setdefault('parts', [dict(text=text_by_id.get(row.get('id'), CLAIMS[0]['text']),
                verdict=row.get('verdict'), reason=row.get('reason'),
                evidence=list(range(1, len(row.get('evidence') or [])+1)))])
            rows.append(row)
        return {"text": self.raw if self.raw is not None else json.dumps({"items": rows}), "truncated": self.truncated}


def review(model=None, claims=None, sources=None):
    return SourceClaimReviewer().review(CLAIMS if claims is None else claims, SOURCES if sources is None else sources, model)


def test_substantive_review_sends_actual_claims_and_quotes_and_central_prompt():
    model = Model()
    report = review(model)
    assert report.model_reviewed == 1
    entry = report.entries[0]
    assert entry['verdict'] == 'supported' and entry['evidence'][0]['source']['chunk_id'] == 19
    sent = model.calls[0]
    assert QUOTE in sent['user'] and '准确率为 12%' in sent['user']
    assert sent['thinking'] is False and sent['temperature'] == 0 and sent['max_tokens'] == 4096
    prompt = get_prompt('claim_review.evidence')
    assert get_snapshot(prompt.key) and verify_snapshot(prompt.key, prompt.version, prompt.digest())
    assert report.prompt_digest == prompt.digest()


@pytest.mark.parametrize('bad', [item(evidence=[]), item(evidence=[{'n': 1, 'quote': QUOTE}]),
    item(evidence=[{'n': True, 'quote': QUOTE}]), item(evidence=[{'n': 7, 'quote': 'Accuracy was 99% on the held-out dataset.'}]),
    item(evidence=[{'n': 7, 'quote': '12%'}]), item(evidence=[{'n': 7, 'quote': QUOTE.upper()}]),
    item(evidence=['bad']), item(evidence=None), item(verdict='passed'), item(reason=''), item(reason=12)])
def test_model_cannot_convert_forged_or_malformed_output_into_support(bad):
    report = review(Model([bad]))
    assert report.entries[0]['verdict'] == 'unknown'
    assert report.entries[0]['evidence'] == [] and report.model_reviewed == 0


@pytest.mark.parametrize('items', [[], [item(id=True)], [item(id='1')], [item(), item()], [item(id=999)]])
def test_missing_duplicate_or_wrong_claim_id_stays_unknown(items):
    assert review(Model(items)).entries[0]['verdict'] == 'unknown'


@pytest.mark.parametrize('raw', ['{}', 'not json', '{"items":[', '{"items":[],"items":[]}',
    '{"items":[{"id":1,"verdict":"supported","verdict":"non_claim"}]}', '{"items":NaN}', 'x' * 100001])
def test_unparseable_or_duplicate_fields_are_never_green(raw):
    result = review(Model(raw=raw))
    assert result.reason and result.model_reviewed == 0 and result.entries[0]['verdict'] == 'unknown'


def test_truncated_output_even_valid_json_is_not_accepted():
    result = review(Model(truncated=True))
    assert result.model_reviewed == 0 and '截断' not in json.dumps(result.entries)
    assert result.entries[0]['verdict'] == 'unknown'


@pytest.mark.parametrize('verdict', ['contradicted', 'insufficient', 'non_claim'])
def test_semantic_verdicts_remain_model_suggestions(verdict):
    ev = [{'n': 7, 'quote': QUOTE}] if verdict == 'contradicted' else []
    entry = review(Model([item(verdict=verdict, evidence=ev)])).entries[0]
    assert entry['verdict'] == ('unknown' if verdict == 'non_claim' else verdict)


def test_supported_sentence_cannot_ignore_one_of_its_sources():
    claims = [dict(CLAIMS[0], citations=[7, 9])]
    entry = review(Model(), claims, dict(SOURCES, **{})).entries[0]
    assert entry['verdict'] == 'unknown' and '所有引用' in entry['reason']


def test_percentage_absent_in_verified_quote_requires_manual_review_even_if_model_says_supported():
    entry = review(Model(), [dict(CLAIMS[0], text='准确率为 99% [7]。')]).entries[0]
    assert entry['verdict'] == 'insufficient' and entry['warnings']
    assert entry['evidence'][0]['quote'] == QUOTE


def test_unavailable_and_no_evidence_never_call_model_or_report_success():
    assert review().entries[0]['verdict'] == 'unknown'
    model = Model()
    result = review(model, [dict(CLAIMS[0], reason='无来源')])
    assert result.model_reviewed == 0 and model.calls == [] and result.reason


def test_service_failure_does_not_store_private_exception_detail():
    class Broken:
        def chat_full(self, **kwargs):
            raise RuntimeError('secret-key=DO-NOT-STORE private-server-address')
    result = review(Broken())
    assert result.model_reviewed == 0 and 'secret-key' not in result.reason


# 来自已实读的公开论文 arxiv:1706.03762 第 8 页，只保留两个短引句。
PAPER_QUOTE = 'establishing a new state-of-the-art BLEU score of 28.4. Training took 3.5 days on 8 P100 GPUs.'


@pytest.mark.parametrize('text, verdict, missing', [
    ('Transformer big 的 BLEU 是99.9 [7]。', 'insufficient', ['99.9']),
    ('Transformer big 的 BLEU 是28.4，训练3.5天，使用8块P100 GPU [7]。', 'supported', []),
    ('训练3.6天 [7]。', 'insufficient', ['3.6']),
])
def test_verified_real_paper_quote_does_not_cover_wrong_bleu_or_training_days(text, verdict, missing):
    claims = [dict(CLAIMS[0], text=text, span=[0, len(text)])]
    sources = {7: dict(SOURCES[7], paper_id='arxiv:1706.03762', snippet=PAPER_QUOTE)}
    # 故意错误的评审只检验守卫，不构成模型语义质量验收。
    entry = review(Model([item(evidence=[{'n': 7, 'quote': PAPER_QUOTE}])]), claims, sources).entries[0]
    assert entry['verdict'] == verdict
    assert [n['raw'] for n in entry['number_check']['missing']] == missing
    assert entry['evidence'][0]['quote'] == PAPER_QUOTE and entry['reason'] == '片段明确报告该值'


def test_number_present_in_unquoted_source_cannot_borrow_support():
    sources = {7: dict(SOURCES[7], snippet=QUOTE + ' Another experiment reached 99%.')}
    entry = review(Model(), [dict(CLAIMS[0], text='准确率为99% [7]。')], sources).entries[0]
    assert entry['verdict'] == 'insufficient'
    assert entry['number_check']['missing'][0]['raw'] == '99%'


def test_unavailable_review_cannot_report_numbers_checked():
    assert review().entries[0]['number_check']['state'] == 'unknown'


@pytest.mark.parametrize('value,verdict',[('12','supported'),('99.9','insufficient')])
def test_bound_grouped_citations_not_treated_as_numeric_results(value,verdict):
 text=f'😀 准确率为{value}% [1,3]。';start=text.index('[1,3]')
 claims=[dict(id=1,text=text,span=[0,len(text)],citations=[1,3],citation_spans=[[start,start+5]],reason='')]
 sources={n:dict(n=n,paper_id='p',snippet=QUOTE) for n in (1,3)}
 model=Model([item(evidence=[dict(n=n,quote=QUOTE) for n in (1,3)])])
 entry=review(model,claims,sources).entries[0]
 assert entry['verdict']==verdict and entry['text']==text
 assert entry['number_check']['unparsed']==[] and [v['raw'] for v in entry['number_check']['values']]==[value+'%']
 for v in entry['number_check']['values']:
  a,b=v['span'];assert text[a:b]==v['raw']


def test_grouped_claim_without_original_citation_binding_does_not_hide_numbers():
 text='准确率12% [1,3]。';claims=[dict(id=1,text=text,span=[0,len(text)],citations=[1,3],reason='')]
 sources={n:dict(n=n,paper_id='p',snippet=QUOTE) for n in (1,3)}
 model=Model([item(evidence=[dict(n=n,quote=QUOTE) for n in (1,3)])])
 entry=review(model,claims,sources).entries[0]
 assert entry['verdict']=='insufficient' and entry['number_check']['unparsed']==['1,3']


@pytest.mark.parametrize('raw,verdict',[(QUOTE.replace(' was','\nwas'),'supported'),(QUOTE.replace('12%','99%'),'unknown'),(QUOTE+' '+QUOTE,'unknown')])
def test_original_quote_recovery_is_ascii_only_unique_and_keeps_verbatim_window(raw,verdict):
 data={7:dict(SOURCES[7],snippet=raw)};entry=review(Model(),sources=data).entries[0]
 assert entry['verdict']==verdict
 if verdict=='supported':
  ev=entry['evidence'][0];a,b=ev['quote_span'];assert raw[a:b]==ev['quote'] and '\n' in ev['quote']
  assert ev['quote_match']=='whitespace_candidate' and ev['model_quote']==QUOTE and entry['warnings']
 else:assert not entry['evidence']
