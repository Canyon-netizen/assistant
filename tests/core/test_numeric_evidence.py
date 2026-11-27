"""数值守卫负控：不能用角标、硬件型号、未引用片段或 float 精度替数字作证。"""
import pytest

from core.numeric_evidence import review_numeric_evidence as check


@pytest.mark.parametrize('claim, quote', [
    ('BLEU 达到28.4 [7]。', 'BLEU score of 28.4.'),
    ('训练 3.50 天，8 块 GPU [7]。', 'Training took 3.5 days on 8 P100 GPUs.'),
    ('样本 1,000 个 [7]。', 'The sample size is 1e3.'),
    ('变化为 −2.50 [7]。', 'The change is -2.5.'),
    ('准确率为 12％ [7]。', 'Accuracy was 12%.'),
    ('浓度 2‰ [7]。', 'Concentration was 2‰.'),
    ('比例 .50 [7]。', 'The ratio was 0.5.'),
    ('偏差 +0 [7]。', 'The bias was -0.0.'),
    ('耗时为100ms [7]。', 'Duration was 100 ms.'),
    ('使用8P100 GPU [7]。', 'Training used 8P100 GPUs.'),
])
def test_common_values_use_exact_decimal_without_unit_conversion(claim, quote):
    result = check(claim, [quote])
    assert result['state'] == 'values_found' and result['missing'] == []
    assert '单位、指标、条件和关系未验证' in result['scope']
    assert all(claim[slice(*n['span'])] == n['raw'] for n in result['values'])


@pytest.mark.parametrize('claim, quotes, missing', [
    ('BLEU 是99.9 [7]。', ['BLEU score of 28.4.'], '99.9'),
    ('BLEU99.9 [7]。', ['BLEU28.4.'], '99.9'),
    ('训练3.6天 [7]。', ['Training took 3.5 days.'], '3.6'),
    ('训练100天 [7]。', ['Training used P100 GPUs.'], '100'),
    ('训练100天 [7]。', ['Training used P100.'], '100'),
    ('训练100天 [7]。', ['Training used 8P100 GPUs.'], '100'),
    ('结果为7 [7]。', ['The previous citation is [7].'], '7'),
    ('准确率为12% [7]。', ['The count is 12.'], '12%'),
    ('准确率为12 [7]。', ['Accuracy is 12%.'], '12'),
    ('花了1000秒 [7]。', ['Training took 1 hour.'], '1000'),
    ('比例为0.25 [7]。', ['The evidence does not state a ratio.'], '0.25'),
    ('值为9007199254740993 [7]。', ['The value is 9007199254740992.'], '9007199254740993'),
    ('值为0.123456789012345678901234567890123 [7]。', ['The value is 0.123456789012345678901234567890124.'], '0.123456789012345678901234567890123'),
])
def test_absent_value_is_not_inferred_or_rounded(claim, quotes, missing):
    result = check(claim, quotes)
    assert result['state'] == 'needs_review'
    assert [n['raw'] for n in result['missing']] == [missing]


@pytest.mark.parametrize('claim', ['使用 P100 GPU [7]。', '使用 GPT-4.1 与 H2O [7]。',
    '出处 https://arxiv.org/abs/1706.03762 [7]。', '出处 arxiv:1706.03762v7 [7]。', '文中提出新方法 [7]。'])
def test_identifiers_urls_and_citation_numbers_are_not_experimental_values(claim):
    result = check(claim, [])
    assert result['state'] == 'not_applicable' and result['values'] == []


@pytest.mark.parametrize('text', ['计数1,23', '值1.2.3', '值1e9999', '值1efoo', '值1/4',
    '值2×10^3', '值10⁹', '值1-4', '值' + '9' * 129, ' '.join(str(i) for i in range(129))])
def test_unparsed_or_limit_never_becomes_values_found(text):
    assert check(text, [text])['state'] in {'needs_review', 'unknown'}


@pytest.mark.parametrize('claim, quotes', [(None, []), ('x' * 2001, []), ('3', None), ('3', [None]),
    ('3', ['x' * 801]), ('3', ['3'] * 17)])
def test_bad_inputs_do_not_silently_clip_to_a_green_subset(claim, quotes):
    assert check(claim, quotes)['state'] == 'unknown'


def test_same_value_presence_does_not_claim_metric_or_unit_correctness():
    result = check('BLEU 是8 [7]。', ['Training used 8 GPUs.'])
    assert result['state'] == 'values_found'
    assert '不证明语义支持' in result['reason']
