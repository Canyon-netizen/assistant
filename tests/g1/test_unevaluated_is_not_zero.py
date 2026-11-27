#!/usr/bin/env python3
# tests/g1/test_unevaluated_is_not_zero.py
#
# 被测对象：benchmarks 的「没评测过」与「评测了但答错」必须是两件事
#        （harness/runner.py · baselines/runner.py · baselines/scorer.py · baselines/report.py）
#
# 为什么钉：2026-10-01 实跑 50 题 RAG 基线，20 道 paper 题 judge 全挂
# （限流），结果输出长这样：
#
#   [01/50] paper-001: ✗ 7352ms (judge_unavailable)
#   ...
#   [rag] 平均分 83.3% · 平均延迟 1629ms · 有效 30/50
#
# 两个问题叠在一起：
#   ① 未评测的题 score 记成 **0.0**，而 0.0 的含义是「评测了、答错了」。
#      输出里两者都是 ✗，人眼分不出来。
#   ② 汇总把裸的百分比放在最前面，「有效 30/50」挂在末尾当补充说明。
#      40% 的题根本没测，就这么被读成了「模型 83.3% 正确」。
#
# 而且这个 0.0 还把下游的计算带歪了：
#   · scorer.compute_accuracy 写着 `if r.get("score") is not None`，
#     **还配了一条测试 test_compute_accuracy_skip_none 在测它** ——
#     可生产端从来没写过 None，那个过滤器从未生效过，那条测试是条死测试。
#   · scorer.compute_by_type / report.compute_stats 用 `r.get("score", 0)`，
#     未评测按 0 分计进分类型平均 → paper 一栏显示 0.0%，
#     读起来像「RAG 在论文题上全军覆没」，实际是「一题都没测」。
"""评测器：未评测的题不能被当成 0 分。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.baselines.report import compute_stats, format_table  # noqa: E402
from benchmarks.baselines.runner import summarize  # noqa: E402
from benchmarks.baselines.scorer import (  # noqa: E402
    compute_accuracy, compute_by_type, compute_coverage, compute_type_coverage,
)


# 复刻 2026-10-01 的实测分布：20 道 paper 全 judge 挂，code/math 正常
def _mixed():
    data = [{"qid": "paper-%03d" % i, "score": None, "error": "judge_unavailable"}
            for i in range(20)]
    data += [{"qid": "code-%03d" % i, "score": 1.0, "error": ""} for i in range(9)]
    data.append({"qid": "code-009", "score": 0.0, "error": ""})
    data += [{"qid": "math-%03d" % i, "score": 1.0 if i % 4 else 0.0, "error": ""}
             for i in range(10)]
    return data


# ────────── 生产端：runner 必须写 None ──────────

def test_judge挂掉时score是None不是0():
    """0.0 的含义是「测了、答错」。judge 挂掉是「没测」。"""
    from benchmarks.baselines.runner import run_one, load_questions

    class _LLM:
        model = "stub"
        def chat(self, system, user):
            return "some answer"

    q = next(x for x in load_questions() if x.get("scoring", "rubric") == "rubric")
    r = run_one(q, mode="bare", llm=_LLM(), dry_run=False)
    # 本机 judge 连不上 → 走的是「没测」分支
    assert r.error, "judge 没跑成却没有 error，调用方无法知道这题没被评测"
    assert r.score is None, "没评测的题记成了 %r，应该记 None" % (r.score,)


def test_dry_run也是未评测():
    """dry-run 是验证管线，本来就不打分。

    注释原本写着「dry-run 不计分」，断言却钉的是 0.0 ——
    结果汇总会显示「覆盖 50/50 · 平均分 0.0%」，自相矛盾。
    """
    from benchmarks.baselines.runner import run_one, load_questions

    class _Dry:
        model = "dry-run"
        def chat(self, prompt, **_):
            return "DRY RUN"

    r = run_one(load_questions()[0], mode="bare", llm=_Dry(), dry_run=True)
    assert r.score is None
    assert r.error == "dry_run"


def test_真答错时score仍然是0():
    """反向自证：把 0.0 也改成 None 的话，这条会红 —— 真正的 0 分不能丢。"""
    data = _mixed()
    code0 = [r for r in data if r["qid"] == "code-009"][0]
    assert code0["score"] == 0.0 and not code0["error"]


# ────────── 消费端：未评测不能进任何平均 ──────────

def test_覆盖率把未评测单列出来():
    c = compute_coverage(_mixed())
    assert c["total"] == 40
    assert c["evaluated"] == 20, "20 道 paper 都没评测，不该混进 evaluated"
    assert c["unevaluated"] == 20
    assert c["reasons"] == {"judge_unavailable": 20}


def test_by_type不含未评测的类别():
    """paper 一题都没测过 → 干脆不出现，由渲染层画成「—」。

    渲染成 0.0% 等于宣称「这类题全错」，而事实是「这类题没测」——
    这两句话对读者的行动指令完全相反。
    """
    by_type = compute_by_type(_mixed())
    assert "paper" not in by_type, "未评测的类别被算成了 0.0%%"
    assert abs(by_type["code"] - 0.9) < 1e-9
    assert abs(by_type["math"] - 0.7) < 1e-9


def test_类型覆盖能区分_零分_与_没测():
    cov = compute_type_coverage(_mixed())
    assert cov.get("paper") is None
    assert cov["code"] == 10 and cov["math"] == 10


def test_accuracy不把未评测算成0分():
    """20 道未评测 + 20 道被评测（16 道满分）→ 80%，不是 40%。"""
    assert abs(compute_accuracy(_mixed()) - 0.8) < 1e-9


def test_同一份数据_scorer和report不能给出两个数():
    """2026-10-01 修第一层时实测到：compute_accuracy 40% / compute_stats 80%。

    「同一份数据、两个数、没人知道该信哪个」比一个错的数更糟。
    """
    data = _mixed()
    assert abs(compute_accuracy(data) - compute_stats(data)["accuracy"]) < 1e-9


def test_compute_stats也带覆盖率():
    st = compute_stats(_mixed())
    assert st["evaluated"] == 20 and st["unevaluated"] == 20
    assert st["by_type"].get("paper") is None


# ────────── 呈现层：不能只报一个裸百分比 ──────────

def test_表格把没测过的类别画成横杠():
    md = format_table(compute_stats(_mixed()))
    row = [ln for ln in md.splitlines() if "裸模型" in ln][0]
    assert "—" in row, "未评测的 paper 栏不是「—」：%s" % row
    assert "0.0%" not in row.split("|")[4], "paper 栏画成了 0.0%%：%s" % row
    assert "20/40" in row, "表格没有覆盖列：%s" % row


def test_汇总行先说覆盖再说分数():
    """旧格式是「平均分 83.3% · 有效 30/50」——裸百分比在第一位。

    读者只看第一眼就会把 40% 未测的事实漏掉。
    """
    line = summarize(_mixed(), "rag")
    i_cov, i_score = line.index("覆盖"), line.index("平均分")
    assert i_cov < i_score, "覆盖率必须排在分数前面：%s" % line
    assert "20/40" in line
    assert "50%" in line, "没给出覆盖率百分比：%s" % line


def test_汇总要点名未评测的原因():
    line = summarize(_mixed(), "rag")
    assert "judge_unavailable" in line, "没点名未评测的原因：%s" % line


def test_一个都没评测时不给平均分():
    data = [{"qid": "paper-%03d" % i, "score": None, "error": "judge_unavailable"}
            for i in range(5)]
    line = summarize(data, "rag")
    assert "无可计分结果" in line
    assert "平均分" not in line, "一题没测却报了平均分：%s" % line


def test_全覆盖时汇总仍然正常():
    data = [{"qid": "code-%03d" % i, "score": 1.0, "error": ""} for i in range(4)]
    line = summarize(data, "bare")
    assert "4/4" in line and "未评测 0" in line
    assert "100.0%" in line


# ────────── 标记：没测与答错不能是同一个符号 ──────────

def test_未评测用问号_答错用叉():
    from benchmarks.baselines.runner import _mark

    class _R:
        def __init__(self, score, error):
            self.score, self.error = score, error

    assert _mark(_R(None, "judge_unavailable")) == "?"
    assert _mark(_R(0.0, "")) == "✗"
    assert _mark(_R(0.5, "")) == "◐"
    assert _mark(_R(1.0, "")) == "✓"


def test_harness与baselines两个runner的判定一致():
    """两个 runner 是近重复的实现，语义不能各说各话。"""
    from benchmarks.harness.runner import summarize as h_sum
    from benchmarks.baselines.runner import summarize as b_sum
    data = _mixed()
    assert h_sum(data, "rag") == b_sum(data, "rag")


# ────────── 变异自测：把 score 改回 0.0 必须被抓住 ──────────

_RUNNER = ROOT / "benchmarks" / "baselines" / "runner.py"
_ORIGINAL = _RUNNER.read_text(encoding="utf-8")

# 变异锚点：dry-run 分支里那个 None。锚点失效时测试会明确报错，
# 而不是静默跳过变异。
#
# ⚠ 2026-10-06 更新了两次锚点，**两次都是同一个原因**：
#   runner 的结果类新增字段 → `run_one` 的返回就多出关键字参数。
#     第一次加 `judge=judge_id`（记录是谁判的）
#     第二次加 `corpus=corpus`（记录检索语料指纹）
#   ⇒ 锚点必须跟着结构走 —— **锚点漂移检测器就是这么报红的**，
#     它不是「测试坏了」，它在说「被测对象改了结构，去看一眼是不是你要的」。
#     连着两次都撞上，本身就说明「加字段 ⇒ 锚点要改」是这条线的**常态成本**，
#     而锚点漂移检测器是唯一会告诉你这件事的东西 —— **别把它注释掉**。
# ⚠ 变异后的替换文本必须把**全部**关键字参数原样带上：
#   变异的目标只是「把未评测的 None 换成 0.0」，
#   少带一个就会额外引入「参数个数不对」的 TypeError ——
#   那样测的就不是「假绿灯复活」而是「模块加载失败」，**测错了东西**。
_ANCHOR = '                        None, "dry_run", judge=judge_id, corpus=corpus)'


def test_变异_把未评测写回0分_判定必须变():
    """最关键的一条：生产端一旦退回 0.0，整条链的假绿灯会原样复活。

    做法是把 dry-run 分支的 None 换成 0.0（等于退回修复前的写法），
    然后验证 summarize 会把 dry-run 当成「评测了、答错」——
    也就是修复前那个「覆盖 50/50 · 平均分 0.0%」的自相矛盾数字。
    """
    assert _ANCHOR in _ORIGINAL, "变异锚点失效，runner 结构变了"
    mutated = _ORIGINAL.replace(
        _ANCHOR, '                        0.0, "", judge=judge_id, corpus=corpus)', 1)
    assert mutated != _ORIGINAL
    try:
        _RUNNER.write_text(mutated, encoding="utf-8")
        import importlib
        mod = importlib.import_module("benchmarks.baselines.runner")
        importlib.reload(mod)
        r = mod.run_one({"id": "code-001", "question": "x", "scoring": "exact"},
                        mode="bare", llm=type("L", (), {
                            "model": "m",
                            "chat": lambda self, *a, **k: "DRY"})(),
                        dry_run=True)
        line = mod.summarize([r], "bare")
        # 变异后的行为：dry-run 被当成「评测了、答错」，
        # 于是报出「覆盖 1/1（100%）· 未评测 0 · 平均分 0.0%」——
        # 一道没打分的题贡献了一个满分覆盖率和 0.0% 的分数，自相矛盾。
        assert "未评测 0" in line, "变异没生效，dry-run 已经不算未评测了"
        assert "覆盖 1/1" in line, "变异后覆盖率应当是 100%%：%s" % line
    finally:
        _RUNNER.write_text(_ORIGINAL, encoding="utf-8")
        import importlib
        importlib.reload(importlib.import_module("benchmarks.baselines.runner"))
