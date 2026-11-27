"""评测门禁：judge 不可信时必须 INCONCLUSIVE，绝不当通过。

锁住的核心语义（每条都对应一个真实踩过的坑）：

1. ``-1`` 是「judge 判不出来」，不是「答案错」——两者不能混成同一个数字
2. judge 挂掉时**不能**报 pass，也不能报 fail，只能 INCONCLUSIVE
3. judge 不可信时**拒绝写基线**（坏基线比没基线更糟）
4. 只有数字可信时才允许下 pass/fail 结论
"""
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from benchmarks.gate import (  # noqa: E402
    EXIT_CODE, FAIL, INCONCLUSIVE, PASS,
    JudgeHealth, _is_judge_failure, _score_of, assess_judge, gate, load_results,
)


def _rows(scores, fallbacks=None, corpus=None):
    """一批结果行。

    ⚠ `corpus` 是 2026-10-07 补的：门禁开始读检索语料指纹后，
    「带指纹」与「不带指纹」成了两种不同形态，helper 必须能造这两种。
    默认 `None` = **不放那个键**，复现现存那份 `bare-*.jsonl` 的样子
    （实测 50 行无一条带 `corpus`）。
    """
    out = []
    for i, s in enumerate(scores):
        r = {"qid": "q%03d" % i, "score": s}
        if fallbacks is not None:
            r["fallback_score"] = fallbacks[i]
        if corpus is not None:
            r["corpus"] = corpus
        out.append(r)
    return out


# ────────── 核心：judge 挂掉不许判通过 ──────────

def test_all_judge_failures_is_inconclusive_not_pass():
    """judge 全部判不出分 -> INCONCLUSIVE。

    这是本文件存在的理由。修之前：均分 -1、胜率 0%，看数字像「全错」，
    实则是「尺子坏了」。
    """
    r = gate(_rows([-1.0] * 20))
    assert r.verdict == INCONCLUSIVE
    assert r.win_rate == 0.0, "没有任何有效数字时不该报出一个胜率"
    assert any("判不出分" in x for x in r.reasons)


def test_all_judge_failures_never_passes_even_with_great_fallback():
    """退化打分很好也不能救 —— judge 才是这批的判分依据。"""
    r = gate(_rows([-1.0] * 20, fallbacks=[1.0] * 20))
    assert r.verdict == INCONCLUSIVE


def test_judge_failure_is_distinguishable_from_wrong_answer():
    """-1 与 0.0 必须走向不同判定，否则无法归因。"""
    broken = gate(_rows([-1.0] * 20))
    wrong = gate(_rows([0.0] * 20, fallbacks=[0.0] * 20))
    assert broken.verdict == INCONCLUSIVE
    assert wrong.verdict == FAIL, "真·全错应该判 fail，不是 inconclusive"


def test_exit_codes_distinguish_all_three():
    """CI 要能靠退出码区分：0 通过 / 1 未通过 / 2 判不出。"""
    assert EXIT_CODE[PASS] == 0
    assert EXIT_CODE[FAIL] == 1
    assert EXIT_CODE[INCONCLUSIVE] == 2
    assert len(set(EXIT_CODE.values())) == 3, "三种判定必须有不同退出码"


# ────────── judge 健康度三条信号 ──────────

def test_low_judge_rate_triggers_inconclusive():
    """90% 判分成功率以下 -> 数字里混了太多噪声。"""
    scores = [1.0] * 8 + [-1.0] * 2          # 80% 成功率
    r = gate(_rows(scores, fallbacks=[1.0] * 10))
    assert r.verdict == INCONCLUSIVE
    assert r.judge.rate == pytest.approx(0.8)
    assert any("判分失败率" in x for x in r.reasons)


def test_zero_spread_judge_triggers_inconclusive():
    """全给 1.0 的 judge 等于没判。"""
    r = gate(_rows([1.0] * 20, fallbacks=[1.0] * 20))
    assert r.verdict == INCONCLUSIVE
    assert any("区分度" in x for x in r.reasons)


def test_disagreement_with_fallback_triggers_inconclusive():
    """judge 判「过」而退化打分判「不过」-> judge 在乱判。"""
    scores = [1.0] * 10 + [0.0] * 10
    fallbacks = [0.0] * 10 + [1.0] * 10       # 完全相反
    r = gate(_rows(scores, fallbacks=fallbacks))
    assert r.verdict == INCONCLUSIVE
    assert r.judge.agreement == pytest.approx(0.0)
    assert any("一致率" in x for x in r.reasons)


def test_all_zero_scores_is_fail_not_inconclusive():
    """**全 0 分是可信的质量结论，不是 judge 故障。**

    区分度规则的盲点：全 0 分同样「区分度不足」，但它和全 1 分含义完全相反
    —— 全 0 = 模型确实全错（该判 fail），全 1 = 判分器没在判（该 inconclusive）。
    一视同仁会让「模型崩了」被报成「测不出来」，真正的质量回归就此被掩盖。
    这条是写上一条测试时才发现的。
    """
    r = gate(_rows([0.0] * 20, fallbacks=[0.0] * 20))
    assert r.verdict == FAIL, "全 0 分应判 fail：%s" % r.reasons
    assert not r.judge.saturated_high


def test_all_one_scores_is_inconclusive():
    """全 1 分则是判分器失灵（饱和），必须 INCONCLUSIVE。"""
    r = gate(_rows([1.0] * 20, fallbacks=[1.0] * 20))
    assert r.verdict == INCONCLUSIVE
    assert r.judge.saturated_high


def test_healthy_judge_can_produce_pass():
    """judge 可信 + 胜率达标 -> pass。"""
    scores = [1.0] * 14 + [0.0] * 6
    fallbacks = [1.0] * 14 + [0.0] * 6        # 完全一致
    r = gate(_rows(scores, fallbacks=fallbacks))
    assert r.verdict == PASS
    assert r.win_rate == pytest.approx(0.7)


# ────────── 基线比较 ──────────

def test_significant_drop_from_baseline_is_fail():
    """可信 judge + 相对基线退步超阈值 -> fail。

    ⚠⚠ 2026-10-07：**基线必须带语料指纹**，否则本条与 B1 的语义直接冲突。
    本条原先传的是裸 `{"win_rate": 0.85}`（无 `meta`），
    而 B1 要求「两边都读不到语料 ⇒ 不得给出 delta」——
    同一份输入，一个要求 FAIL 一个要求 `delta is None`，不可能同时成立。

    选 B1 的语义：**跨语料的 delta 没有依据**，
    据此判 FAIL 等于拿一个证不出的东西去否决一批题。
    读不到时的正确处置是「跳过退步判定 + 说清」（见
    `test_gate_corpus_consistency.py::test_missing_corpus_...`）。

    ⇒ 本条改为给基线补上与本批**相同**的语料，
    让它继续守「退步检测在可比时确实生效」，而不是守一个已被否掉的形态。
    """
    c = {"db": "/tmp/papers.db", "papers": 18142, "chunks": 47867,
         "searchable_papers": 799, "meta_indexed": 18142,
         "ids_sha256": "sha-same-for-this-test", "status": "ok"}
    scores = [1.0] * 12 + [0.0] * 8          # 60%
    fallbacks = list(scores)
    r = gate(_rows(scores, fallbacks=fallbacks, corpus=dict(c)),
             baseline={"win_rate": 0.85, "meta": {"corpus": dict(c)}})
    assert r.verdict == FAIL
    assert r.delta == pytest.approx(-0.25)
    assert any("退步" in x for x in r.reasons)


def test_significant_drop_is_not_judged_without_corpus():
    """⚠ 本条的**另一半**：基线无语料 ⇒ 退步**检测不到**，但必须说出来。

    ⚠ 这不是「把安全网拆了」而是「换了一条会撒谎的安全网」：
    原来无语料也算 delta 并可能判 FAIL，而那个 delta 跨着两套未知的语料。
    现在 `delta` 为 None、verdict 不变，但 `reasons` 里必须写明
    「退步判定被跳过」—— 不知道是要说出来的，不是静默。
    """
    scores = [1.0] * 12 + [0.0] * 8          # 60% vs 基线 85%，差 -0.25
    fallbacks = list(scores)
    r = gate(_rows(scores, fallbacks=fallbacks),
             baseline={"win_rate": 0.85})    # 无 meta ⇒ 无语料
    assert r.delta is None, (
        "两边都读不到语料却算出了 delta：%r" % (r.delta,))
    assert r.baseline_win_rate is None, (
        "不可比时 baseline_win_rate 也要留空 —— 留着它，render() 会印出"
        "「基线胜率 85% / 差值 +0.0」，那是在显示一个不存在的比较。")
    assert any("语料" in x and "跳过" in x for x in r.reasons), \
        "跳过退步判定必须说清为什么：%s" % r.reasons


def test_no_baseline_skips_drop_check():
    """没有基线时不做退步判定，也不该因此判 fail。"""
    scores = [1.0] * 14 + [0.0] * 6
    r = gate(_rows(scores, fallbacks=list(scores)))
    assert r.verdict == PASS
    assert r.baseline_win_rate is None
    assert r.delta is None


def test_untrusted_judge_with_bad_baseline_is_still_inconclusive():
    """**顺序不能反**：基线再难看，judge 不可信时也只能 INCONCLUSIVE。

    先比基线会得出「退步了」的结论，可那个退步完全来自 judge 故障。
    """
    scores = [-1.0] * 20
    r = gate(_rows(scores), baseline={"win_rate": 0.9})
    assert r.verdict == INCONCLUSIVE
    assert not any("退步" in x for x in r.reasons)


# ────────── 边界 ──────────

def test_empty_results_is_inconclusive():
    r = gate([])
    assert r.verdict == INCONCLUSIVE
    assert r.n == 0


def test_single_row_judge_failure():
    r = gate(_rows([-1.0]))
    assert r.verdict == INCONCLUSIVE


def test_partial_judge_failure_above_threshold_still_judges():
    """少量判分失败但成功率够 -> 仍给出结论，但保留失败计数。"""
    scores = [1.0] * 17 + [-1.0] * 3        # 85%... 低于 0.9 故 inconclusive
    r1 = gate(_rows(scores, fallbacks=[1.0] * 20))
    assert r1.verdict == INCONCLUSIVE

    # 95% 成功率 + 有区分度 + 与退化打分一致 => 仍给出结论
    scores2 = [1.0] * 15 + [0.0] * 4 + [-1.0]     # 19/20 = 95%
    fb = [1.0] * 15 + [0.0] * 5
    r2 = gate(_rows(scores2, fallbacks=fb))
    assert r2.judge.failed == 1
    assert r2.judge.rate == pytest.approx(0.95)
    assert r2.verdict != INCONCLUSIVE, "95% 成功率不该被判成测不出来"
    assert r2.verdict in (PASS, FAIL)


# ────────── 渲染与 IO ──────────

def test_render_shows_inconclusive_warning():
    """INCONCLUSIVE 必须在输出里显著说明，不能让人误读成「通过」。"""
    r = gate(_rows([-1.0] * 20))
    text = r.render()
    assert "无法判定" in text
    assert "不是「通过」" in text
    assert "判分" in text


def test_render_for_pass_has_no_warning():
    r = gate(_rows([1.0] * 14 + [0.0] * 6, fallbacks=[1.0] * 14 + [0.0] * 6))
    text = r.render()
    assert "通过" in text
    # 「无法判定」「不是通过」是 INCONCLUSIVE 专属措辞，通过时不该出现
    assert "无法判定" not in text
    assert "不是" not in text


def test_load_results_treats_missing_score_as_judge_failure(tmp_path):
    """结果里没 score 字段 = 没判出来，不能默认 0 分。"""
    p = tmp_path / "r.jsonl"
    p.write_text('{"qid":"a"}\n{"qid":"b","score":1.0}\n', encoding="utf-8")
    rows = load_results(str(p))
    assert len(rows) == 2
    r = gate(rows)
    assert r.judge.failed == 1


def test_load_results_raises_on_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_results(str(tmp_path / "nope.jsonl"))


def test_to_dict_is_json_serialisable():
    r = gate(_rows([1.0] * 14 + [0.0] * 6, fallbacks=[1.0] * 14 + [0.0] * 6))
    json.dumps(r.to_dict(), ensure_ascii=False)      # 不抛异常即可
    assert r.to_dict()["verdict"] in (PASS, FAIL, INCONCLUSIVE)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))


# ────────────── 判分健康度检查的幂等性（2026-10-06） ──────────────


def test_trustworthy_is_idempotent():
    """⚠⚠ `JudgeHealth.trustworthy()` 被调用**两次**（`assess_judge()` 算健康度
    一次，`gate()` 下结论再一次），而它会往 `self.reasons` 追加原因。

    不清空 ⇒ 同一条原因在报告里出现两遍。实测门禁打印
    「与退化打分一致率过低：12% < 80%」两次。
    """
    h = JudgeHealth(total=10, rate=1.0, agreement=0.12, spread=1.0)
    assert h.trustworthy(0.9, 0.8, 0.2) is False
    first = list(h.reasons)
    assert first, "前提不成立：这条用例本来就不该产生原因"
    h.trustworthy(0.9, 0.8, 0.2)
    assert h.reasons == first, \
        f"同一个对象检查两次，原因从 {first} 变成了 {h.reasons} —— 报告里会重复打印"


def test_gate_report_has_no_duplicated_reasons():
    """端到端：门禁报告里**不许**有重复的原因行。

    ⚠ 重复不只是难看：它**占掉了本该出现的位置**。
    一次真退步 + 一次判分器不可信时，读的人会以为是同一个问题，
    而「模型变差了」这个结论就被「judge 乱判」盖住了。
    """
    rows = _rows([1.0, 1.0, 0.0, 0.0, 0.5, 0.5],
                 fallbacks=[0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    rep = gate(rows)
    assert len(rep.reasons) == len(set(rep.reasons)), \
        f"报告里有重复原因：{rep.reasons}"
    rendered = rep.render()
    for r in rep.reasons:
        assert rendered.count("    - %s" % r) == 1, \
            "原因 %r 在渲染文本里出现了不止一次" % r


# ────────────── 「未评测」的两种形态（2026-10-06） ──────────────


def test_null_score_is_judge_failure_not_a_crash():
    """⚠⚠⚠ 门禁读不了 runner **唯一被允许写出**的那种形态。

    `results/README.md` 的三态契约写死：「未评测」必须记成
    ``{"score": null, "error": "judge_unavailable:…"}``，
    `test_results_files_honest.py` 也**强制**这一点（有 error ⇒ score 为 null）。

    而 `row.get("score", _JUDGE_FAILED)` 只处理「**键不存在**」——
    键存在、值为 None 时它原样返回 None ⇒ `float(None)` **直接崩**。

    实测：跑完第一份真基线，`python3 -m benchmarks.gate` 崩在
    `TypeError: float() argument must be … not 'NoneType'`。
    **旧判据叫 `…treats_missing_score…`，测的是键不存在，所以一直是绿的。**
    """
    rows = [{"qid": "a", "score": 1.0, "error": ""},
            {"qid": "b", "score": None, "error": "judge_unavailable:no_endpoint"},
            {"qid": "c", "score": 0.0, "error": ""}]
    rep = gate(rows)          # 旧实现在这里抛 TypeError
    assert rep.n == 3


def test_both_missing_and_null_score_become_the_same_sentinel():
    """两种「没有分数」必须归到**同一个**哨兵，否则门禁会算错分母。"""
    missing = _score_of({"qid": "a"})
    null = _score_of({"qid": "a", "score": None})
    assert missing == null, f"缺键 {missing} 与 null {null} 归到了不同哨兵"
    assert _is_judge_failure(missing) and _is_judge_failure(null)


def test_non_numeric_score_also_counts_as_unmeasured():
    """值存在但不是数字 ⇒ 那也不是「测出了个分数」，不许崩也不许当 0 分。"""
    for v in ("abc", [], {}, True):
        s = _score_of({"qid": "a", "score": v})
        assert _is_judge_failure(s), f"score={v!r} 归成了 {s}"


def test_real_scores_pass_through_unchanged():
    """正控：正常分数不许被这个归一化改动。"""
    for v in (1.0, 0.5, 0.0):
        assert _score_of({"qid": "a", "score": v}) == v


# ────────────── 交叉检查那两条腿（2026-10-06，实测揭穿） ──────────────
#
# 这两条的由来：门禁对第一份真基线判 INCONCLUSIVE（一致率 61% < 80%），
# 而顺着查下去发现**否决理由本身站不住** —— 交叉检查的「独立第二意见」
# 有两个缺陷，且它俩都不会崩、不会报错，只会静悄悄地把结论带偏。
#
#   ① `enrich_with_fallback()` 把「参考答案」传了两次当两个参数
#      ⇒ 拿参考答案和它自己比 ⇒ 有术语必然 1.0。实测 50 条里 13 条值是错的。
#   ② `_keyword_coverage()` 抽不出术语时 return 0.0
#      ⇒ 真库 50 题里 **31 题**拿到一个**凭空捏造的 0.0「不及格」**。
#      ⚠ 成因分两种（本轮第一遍写成「31 题参考答案是纯中文」是错的，已更正）：
#        30 道 exec/exact **根本没有 reference 字段**，评分来自真跑代码/精确匹配，
#        本来就独立可信 —— 是被这个假信号拖下水的；
#        真正「参考答案是纯中文」的 rubric 题只有 1 道（paper-006）。
#
# 修完两处，一致率从 **59% → 95%**，门禁由 INCONCLUSIVE 变**通过**，
# 而 **阈值一个字没动**（仍 80%）。⇒ 是仪器坏了，不是尺子不准。


def test_keyword_coverage_returns_none_when_nothing_to_check():
    """⚠⚠「没有可检查的东西」必须返回 **None**，不是 0.0。

    0.0 的含义是「检查了，不合格」。返回 0.0 会让这批题
    **无论答得多好都被判不及格**，然后被门禁拿去当「独立第二意见」。

    真库实测：50 题里 31 题抽不出任何 ≥3 字符英文词
    （30 道 exec/exact 没有 reference 字段 + 1 道纯中文 rubric）。
    """
    from benchmarks.harness.scorer import _keyword_coverage
    assert _keyword_coverage("自注意力计算，见复杂度分析。", "自注意力 O(n^2 d)") is None
    # 正控：有词可查时照常给数字
    assert _keyword_coverage("LoRA 注入低秩分解", "LoRA 用低秩分解") == 1.0


def test_enrich_uses_the_answer_not_the_reference_twice():
    """⚠⚠⚠ 第二个参数必须是**答案**。

    原来的写法把 `reference` 传了两次 ⇒ 拿参考答案和它自己比，
    有术语时覆盖率必然 1.0。**它不崩、不报错**，只是让「独立第二意见」
    悄悄变成「参考答案自己的一致率」。
    """
    from benchmarks.gate import enrich_with_fallback
    rows = [{"qid": "q1", "score": 1.0, "answer": "答案里完全没提那个词",
             "fallback_score": None}]
    qs = tmp_questions({"id": "q1", "question": "Q",
                        "reference": "Transformer 的 self-attention 机制",
                        "scoring": "rubric"})
    out = enrich_with_fallback(rows, str(qs))
    fb = out[0]["fallback_score"]
    assert fb is not None and fb < 0.5, \
        f"退化打分没在比对答案（拿到 {fb}）—— 那说明它拿参考答案和它自己比了"


def test_enrich_leaves_none_when_reference_has_no_terms():
    """没有可比的东西 ⇒ `fallback_score` 保持 None（= 没有第二意见），
    而不是填一个 0 假装有意见。"""
    from benchmarks.gate import enrich_with_fallback
    rows = [{"qid": "q1", "score": 1.0, "answer": "任意答案", "fallback_score": None}]
    qs = tmp_questions({"id": "q1", "question": "Q",
                        "reference": "纯中文参考答案，没有任何英文术语。",
                        "scoring": "rubric"})
    out = enrich_with_fallback(rows, str(qs))
    assert out[0]["fallback_score"] is None, \
        f"无词可查却给出了分数 {out[0]['fallback_score']}"


def test_load_results_keeps_the_answer():
    """`load_results()` 必须把 `answer` 带出来。

    ⚠ 它原来**不**带 ⇒ `enrich_with_fallback()` 手边没有答案可传，
    这正是「传了两次 reference」那个缺陷的上游成因。
    """
    import json as _json
    import tempfile as _tf
    from benchmarks.gate import load_results
    with _tf.TemporaryDirectory() as d:
        p = Path(d) / "r.jsonl"
        p.write_text(_json.dumps({"qid": "q1", "score": 1.0,
                                  "answer": "ABC"}, ensure_ascii=False),
                     encoding="utf-8")
        rows = load_results(str(p))
    assert rows[0].get("answer") == "ABC", \
        "load_results 丢了 answer ⇒ 上游拿不到答案，只能传错参"


def test_enrich_does_not_substitute_reference_for_a_missing_answer():
    """⚠ 没有答案时**不许**拿参考答案顶替 —— 那正是本轮那个缺陷本身。

    这条单独存在是因为 `test_enrich_uses_the_answer_…` 里的记录都**带答案**，
    `answer is None` 那一支永远走不到 ⇒ 变异台直接指出它是**无效变异**
    （改成 `answer = q.get("reference","")` 后判据照样全绿）。
    ⇒ 判据必须**显式构造**「这条记录没有答案」这个状态。
    """
    from benchmarks.gate import enrich_with_fallback
    rows = [{"qid": "q1", "score": 1.0, "fallback_score": None}]  # 没有 answer 键
    qs = tmp_questions({"id": "q1", "question": "Q",
                        "reference": "Transformer 的 self-attention 机制",
                        "scoring": "rubric"})
    out = enrich_with_fallback(rows, str(qs))
    assert out[0]["fallback_score"] is None, \
        (f"没有答案却给出了分数 {out[0]['fallback_score']} —— "
         "那就是拿参考答案顶替了，独立性已失效")


def test_both_runners_treat_none_score_as_unevaluated_not_crash():
    """⚠⚠ `score_answer()` 现在会返回 None（= 没有任何打分信号）。
    两个 runner 都必须把它记成「未评测」，而不是 `None < 0` 崩掉。

    ⚠ 这条路径在真库 50 题里占 **31 条**（30 道无 reference 的 exec/exact
    + 1 道纯中文 rubric）—— 它是主路径不是边角。

    ⚠⚠ **补丁必须打在「runner 模块里绑定的那个名字」上**：
      runner 写的是 ``from benchmarks.harness.scorer import score_answer``，
      import 语句在**模块加载时**就把名字绑到 runner 的命名空间了 ——
      改 `scorer.score_answer` 对已经导入的 runner **完全无效**。

      第一版就是这么写的：判据全绿，而把 ``if score is None or score < 0``
      改回 ``if score < 0`` **它照样绿** —— 变异台直接判定「变异无效」，
      才暴露这条判据在测空气。**绿得毫无意义的那种绿。**
    """
    import benchmarks.harness.runner as hc
    import benchmarks.baselines.runner as bl

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q",
         "reference": "纯中文参考，无英文术语。", "scoring": "rubric"}
    for mod, label in ((bl, "benchmarks.baselines.runner"),
                       (hc, "benchmarks.harness.runner")):
        orig = mod.score_answer
        mod.score_answer = lambda question, answer, judge_fn=None: None
        try:
            rr = mod.run_one(q, "bare", _LLM())
        finally:
            mod.score_answer = orig
        assert rr.score is None, f"{label}: None 被当成了分数 {rr.score}"
        assert rr.error, f"{label}: None 没被记成「未评测」（error 为空）"
        # ⚠⚠ 不能只查前缀！变异台第一版的断言是
        #   `startswith("judge_unavailable:")`，而那条变异把 reason 删掉、
        #   **冒号留着** —— 于是它照样通过，判据报 GREEN 而实际退化已发生。
        #   ⇒ 必须拆开看：**前缀之后必须有非空的失败原因**。
        prefix, _, reason = rr.error.partition(":")
        assert prefix == "judge_unavailable", \
            f"{label}: 失败类别不对 —— {rr.error}"
        assert reason.strip(), \
            f"{label}: error 没带失败原因（「哪一类失败」被吞掉了）—— {rr.error}"


def tmp_questions(row):
    """把一条题写成临时 questions.jsonl（enrich 的入参就是它）。"""
    import json as _json
    import tempfile as _tf
    d = Path(_tf.mkdtemp())
    p = d / "questions.jsonl"
    p.write_text(_json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return p
