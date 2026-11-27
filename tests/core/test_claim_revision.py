"""只验证输出边界，不把JSON格式当作论文理解成绩。"""
import json
import pytest
from core.claim_revision import parse_revision


def test_raw_candidate_keeps_original_spaces_unicode_and_math():
    text = '  使用 $q^*$ 的样本估计 ﬁ [1]。\n'
    assert parse_revision(dict(text=json.dumps(dict(text=text)))) == text


@pytest.mark.parametrize('output', [None, {}, {"text":"{}"}, {"text":'{"text":"a","text":"b"}'},
    {"text":'{"text":NaN}'}, {"text":'{"text":"valid [1]", "extra":1}'},
    {"text":'{"text":1}'}, {"text":'{"text":" "}'}, {"text":'{"text":"a [1]"}',"truncated":True},
    {"text":json.dumps({"text":"a"*2001})}, {"text":'```json\n{"text":"a [1]"}\n```'}])
def test_invalid_or_truncated_output_cannot_be_a_draft(output):
    with pytest.raises((ValueError, TypeError)):
        parse_revision(output)


from core.claim_revision import compose_qualifier_patch, parse_qualifier_patch

ORIGINAL = '😀**PPO 与 GRPO 归因差异**：GRPO 无价值函数，整条轨迹共享相同组相对优势信号，无法区分具体哪一步导致结果；若组内回报相同，梯度为零 [4]。'
TARGETS = [dict(target_id=f't{i}', span=[ORIGINAL.index(word), ORIGINAL.index(word)+len(word)], text=word) for i,word in enumerate(['无价值函数','梯度为零'],1)]
REPLACEMENTS = [dict(target_id='t1',text='没有学得价值函数'),dict(target_id='t2',text='任务梯度为零')]


def test_targeted_composition_preserves_every_non_target_character():
    output=dict(text=json.dumps(dict(replacements=REPLACEMENTS),ensure_ascii=False))
    new, rows=parse_qualifier_patch(output,ORIGINAL,TARGETS)
    assert rows==REPLACEMENTS
    # 显式完整预期保护标题、组信号、条件、归因和引用，不能只检查新范围词出现。
    assert new=='😀**PPO 与 GRPO 归因差异**：GRPO 没有学得价值函数，整条轨迹共享相同组相对优势信号，无法区分具体哪一步导致结果；若组内回报相同，任务梯度为零 [4]。'
    assert ORIGINAL=='😀**PPO 与 GRPO 归因差异**：GRPO 无价值函数，整条轨迹共享相同组相对优势信号，无法区分具体哪一步导致结果；若组内回报相同，梯度为零 [4]。'


@pytest.mark.parametrize('raw',[
 '{"text":"整句替换 [4]。"}', '{"replacements":[]}',
 '{"replacements":[],"extra":1}', '{"replacements":[],"replacements":[]}',
 json.dumps(dict(replacements=REPLACEMENTS[:1])),
 json.dumps(dict(replacements=REPLACEMENTS[::-1])),
 json.dumps(dict(replacements=[REPLACEMENTS[0],REPLACEMENTS[0]])),
 *[json.dumps(dict(replacements=[dict(target_id='t1',text=text),REPLACEMENTS[1]])) for text in ['无价值函数',' ',None,'新句 [99]','\n新增条件','`code`','a'*161]],
 json.dumps(dict(replacements=[dict(REPLACEMENTS[0],span=[0,3]),REPLACEMENTS[1]])),
])
def test_patch_invalid_output_is_rejected_without_best_effort_composition(raw):
    with pytest.raises((ValueError,TypeError)):
        parse_qualifier_patch(dict(text=raw),ORIGINAL,TARGETS)


def test_patch_rejects_truncated_output_and_changed_or_overlapping_target():
    import copy
    output=dict(text=json.dumps(dict(replacements=REPLACEMENTS)))
    with pytest.raises(ValueError):parse_qualifier_patch(dict(output,truncated=True),ORIGINAL,TARGETS)
    for change in [lambda t:t[0].update(text='other'),lambda t:t[0].update(span=[True,4]),lambda t:t[1].update(span=t[0]['span'])]:
        t=copy.deepcopy(TARGETS);change(t)
        with pytest.raises(ValueError):compose_qualifier_patch(ORIGINAL,t,REPLACEMENTS)
