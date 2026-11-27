#!/usr/bin/env python3
# tests/g1/test_aggregate_unevaluated.py
#
# 被测对象：benchmarks 聚合层（scorer.py · report.py）必须把
#        「一题都没被评测过」表达成 None /「未评测」，而不是 0.0
#
# 为什么单独一个文件：tests/g1/test_unevaluated_is_not_zero.py 钉的是
# **逐题层**（runner 写进 JSONL 的 score 是不是 None）。
# 那一层修好之后，聚合层漏了一整层没跟上：
# runner.summarize 对同一份数据正确地报「无可计分结果：50/50 未评测」，
# 而 scorer/report 两个出口对同一份数据说「准确率 0.0%」。
# 同一个包里两个出口对同一份数据说两句话 —— 这正是那一层的原始教训。
#
# 2026-10-01 实测证据（全部用真 CLI / 真函数跑出来的，不是读代码推的）：
#   1. $ python3 benchmarks/baselines/scorer.py --results <50/50 全 dry-run>
#      → 准确率: 0.0%
#   2. $ python3 -m benchmarks.baselines.report --bare <同一份>
#      → | 裸模型 | 0/50 | 0.0% | — | — | — | 0ms |
#      同一行里「0/50 被评测」和「平均分 0.0%」互相打脸
#   3. $ python3 benchmarks/baselines/report.py --bare ...
#      → ModuleNotFoundError: No module named 'benchmarks'
#      （docstring 里写给用户的那条命令一次都没跑通过）
#   4. generate_report 从没跑过 RAG 组时报「+RAG = -100.0%」
#      （compute_gain(0.5, 0) = (0-0.5)/0.5，给从未测过的组编造结论）
#   5. generate_report 的 tools 增益用 tools_results[0]['score']，
#      真实均值 0.25 的一组报成 +0.0%（真值 -50.0%）
#   6. tools 组第一题未评测时 TypeError 崩掉整个报告
"""聚合层：未评测必须与「实测 0 分」区分开。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.baselines import report as _report  # noqa: E402
from benchmarks.baselines import scorer as _scorer  # noqa: E402

# 复刻 2026-10-01 的实测分布：20 道 paper 全 judge 挂，code/math 正常
def _mixed():
    data = [{"qid": "paper-%03d" % i, "score": None, "error": "judge_unavailable"}
            for i in range(20)]
    data += [{"qid": "code-%03d" % i, "score": 1.0, "error": ""} for i in range(9)]
    data.append({"qid": "code-009", "score": 0.0, "error": ""})
    data += [{"qid": "math-%03d" % i, "score": 1.0 if i % 4 else 0.0, "error": ""}
             for i in range(10)]
    return data


def _all_unevaluated(n=20, err="judge_unavailable"):
    return [{"qid": "paper-%03d" % i, "score": None, "error": err,
             "latency_ms": 1, "answer": "x"} for i in range(n)]


def _scored(vals, tag="code"):
    return [{"qid": "%s-%03d" % (tag, i), "score": v, "error": "",
             "latency_ms": 1, "answer": "x"} for i, v in enumerate(vals)]


# ────────── 空集：无定义不是零 ──────────

def test_一个都没评测时accuracy是None():
    assert _scorer.compute_accuracy([]) is None
    assert _scorer.compute_accuracy(_all_unevaluated()) is None


def test_compute_stats的accuracy也是None():
    assert _report.compute_stats(_all_unevaluated())["accuracy"] is None


def test_scorer与report对全未评测数据给同一个答案():
    """同一份数据、两个出口说两句话，比一个错的数更糟。"""
    data = _all_unevaluated()
    assert _scorer.compute_accuracy(data) is None
    assert _report.compute_stats(data)["accuracy"] is None


def test_有被评测的题时照常给数():
    """反向自证：不能为了「不撒谎」把真实分数也一起弄没。"""
    assert abs(_scorer.compute_accuracy(_scored([0.5, 0.5])) - 0.5) < 1e-9
    assert abs(_report.compute_stats(_scored([0.5, 0.5]))["accuracy"] - 0.5) < 1e-9


def test_实测0分仍然是0而不是None():
    """「全错」必须还能算出来，否则「没测」和「全错」又变成同一件事。"""
    data = _scored([0.0, 0.0])
    assert _scorer.compute_accuracy(data) == 0.0
    assert _report.compute_stats(data)["accuracy"] == 0.0


# ────────── 呈现层：不能画成 0.0% ──────────

def test_表格不画0_0而是画未评测():
    md = _report.format_table(_report.compute_stats(_all_unevaluated()))
    row = [ln for ln in md.splitlines() if "裸模型" in ln][0]
    assert "未评测" in row, "总平均分栏不是「未评测」：%s" % row
    assert "0.0%" not in row, "未评测被画成了 0.0%%：%s" % row
    assert "0/20" in row, "覆盖列不对：%s" % row


def test_表格不崩在未评测数据上():
    """旧实现是 `st["accuracy"] * 100` 配 `%.1f%%` —— None 会 TypeError。"""
    out = _report.format_table(_report.compute_stats(_all_unevaluated()),
                               _report.compute_stats(_all_unevaluated(5)),
                               _report.compute_stats(_scored([1.0])))
    assert out.count("\n") == 4, "三组对比表应有 4 行：\n%s" % out


def test_空的框架增益段必须说明原因():
    """旧实现什么都不输出，只留一个空标题，读者只能猜。

    两种「算不出」都必须给出**不同的**原因：
      · 只跑了基线            → 「未提供对比组」（用法问题，去补跑 --rag）
      · 对比组在但一题没测过  → 「无可比较的增益」（数据问题，去修 judge/依赖）
    """
    only_bare = _report.generate_markdown(_report.compute_stats(_scored([1.0])))
    with_rag = _report.generate_markdown(
        _report.compute_stats(_scored([1.0])),
        _report.compute_stats(_all_unevaluated()))
    for md, why in ((only_bare, "未提供对比组"), (with_rag, "无可比较的增益")):
        assert why in md, "没说明为什么算不出：\n%s" % md
        assert "-RAG:" not in md and "-Tools:" not in md, md


def test_只跑基线要说没提供对比组而不是未评测():
    """「用法问题」和「数据问题」是两回事，不能报成同一句。

    generate_markdown(bare) 是最常见的调用（只跑基线），
    第一版把它说成「一题都没被评测过」——把用法问题误报成了数据问题，
    读者会去查 judge 和依赖，而真正该做的是补跑 --rag。
    """
    md = _report.generate_markdown(_report.compute_stats(_scored([1.0, 1.0])))
    assert "未提供对比组" in md
    assert "一题都没被评测过" not in md, "把「没跑」误报成了「没测」：\n%s" % md


def test_提供了对比组但未评测时要说未评测():
    """对照组在、但一题都没测过 —— 这里才轮到「未评测」。"""
    md = _report.generate_markdown(
        _report.compute_stats(_scored([1.0, 1.0])),
        _report.compute_stats(_all_unevaluated()))
    assert "一题都没被评测过" in md
    assert "未提供对比组" not in md, "对照组明明给了，却说没给：\n%s" % md
    assert "**未评测，不予报告**" in md


def test_有可比数据时增益照常输出():
    bare = _report.compute_stats(_scored([0.5, 0.5]))
    rag = _report.compute_stats(_scored([0.75, 0.75]))
    md = _report.generate_markdown(bare, rag)
    assert "+RAG: +50.0%" in md
    assert "无可比较的增益" not in md


def test_compute_gains在基线未评测时不产出条目():
    """旧实现 `base > 0` 遇到 None 会 TypeError；返回 0% 则是编造。"""
    assert _report.compute_gains(_report.compute_stats(_all_unevaluated()),
                                 _report.compute_stats(_scored([1.0]))) == {}


# ────────── generate_report 的三条独立缺陷 ──────────

def test_没跑过的组写未跑而不是负一百():
    """旧实现 `compute_gain(bare_acc, 0)` = (0-0.5)/0.5 = -100.0%。

    给一个从未被评测过的 RAG 组编造「框架让成绩掉了 100%」——
    这句话会被直接抄进结论文档。
    """
    out = _scorer.generate_report(_scored([0.5, 0.5]),
                                  tools_results=_scored([0.5, 0.5]))
    line = [ln for ln in out.splitlines() if "框架增益" in ln][0]
    assert "+RAG = 未跑" in line, "没跑的组被编了一个数字：%s" % line
    assert "-100" not in line, "出现了编造的 -100%%：%s" % line


def test_增益用整组准确率而不是第一题():
    """旧实现 tools_results[0]['score']：真实均值 0.25 报成 +0.0%（真值 -50%）。"""
    tools = _scored([0.5, 0.0])          # 真实均值 0.25，第一题 0.5
    assert abs(_scorer.compute_accuracy(tools) - 0.25) < 1e-9
    line = [ln for ln in _scorer.generate_report(
        _scored([0.5, 0.5]), tools_results=tools).splitlines()
        if "框架增益" in ln][0]
    assert "+Tools = -50.0%" in line, "增益用了第一题而不是整组：%s" % line


def test_首题未评测时不崩():
    """旧实现直接取 [0]['score'] → None 参与减法 → TypeError 崩掉整个报告。"""
    tools = [{"qid": "code-000", "score": None, "error": "judge_unavailable",
              "latency_ms": 1, "answer": "x"}] + _scored([1.0])
    out = _scorer.generate_report(_scored([0.5, 0.5]), tools_results=tools)
    line = [ln for ln in out.splitlines() if "框架增益" in ln][0]
    assert "+Tools = +100.0%" in line, "按被评测的子集算错了：%s" % line


def test_总平均分栏在全未评测时不是0_0():
    out = _scorer.generate_report(_all_unevaluated())
    row = [ln for ln in out.splitlines() if "裸模型" in ln][0]
    assert "未评测" in row and "0.0%" not in row, row


# ────────── CLI：docstring 里写的用法必须真能跑 ──────────

def _run(args):
    return subprocess.run([sys.executable, "-B"] + args, cwd=str(ROOT),
                          capture_output=True, text=True, timeout=120)


def test_scorer_cli对全未评测打印未评测(tmp_path):
    p = tmp_path / "r.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False)
                           for r in _all_unevaluated()), encoding="utf-8")
    r = _run(["benchmarks/baselines/scorer.py", "--results", str(p)])
    assert r.returncode == 0, r.stderr
    assert "准确率: 未评测" in r.stdout, r.stdout
    assert "0.0%" not in r.stdout, r.stdout


def test_report脚本直跑不崩(tmp_path):
    """docstring 里写给用户的正是这条命令，它曾经必然 ModuleNotFoundError。"""
    p = tmp_path / "r.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False)
                           for r in _all_unevaluated()), encoding="utf-8")
    r = _run(["benchmarks/baselines/report.py", "--bare", str(p)])
    assert r.returncode == 0, "脚本直跑失败：%s" % r.stderr[-800:]
    assert "未评测" in r.stdout, r.stdout
    assert "ModuleNotFoundError" not in r.stderr


def test_report模块形式和脚本形式给出同一份报告(tmp_path):
    """两种入口必须等价 —— docstring 承诺了两种都可用。"""
    p = tmp_path / "r.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False)
                           for r in _mixed()), encoding="utf-8")
    a = _run(["benchmarks/baselines/report.py", "--bare", str(p)])
    b = _run(["-m", "benchmarks.baselines.report", "--bare", str(p)])
    assert a.returncode == b.returncode == 0, a.stderr[-500:] + b.stderr[-500:]
    assert a.stdout == b.stdout, "两种入口的输出不一致"


# ────────── 变异自测：每条锚点回退都必须被抓 ──────────
#
# 做法：把源码里的守卫换回修复前的写法，然后断言「缺陷确实复活了」。
# 断言的是**变异后的行为**，不是拿变异去跑别的测试 ——
# 这样每个变异点与它的检查器是 1:1 的，不会出现「13 条里只有 5 条
# 能抓到回退」这种覆盖率不明的情况。
#
# 关键约束：变异后的模块用 spec_from_file_location 加载成**另一个名字**，
# 不 reload 共享模块对象，否则会把同一次 pytest 会话里其他用例打穿。
# 崩溃保护用 .bak：task_stop 是 SIGKILL，finally 不会执行。
#
# ⚠ 但 .bak 只是「事后能还原」，救不了「被 kill 之后源码已经变异」这件事：
#   下一次运行时 _mutate 会把**已经变异的源码**当成原文写进 .bak，
#   于是变异被永久固化，而且每一条锚点校验都会照常通过 ——
#   一份带着 bug 的源码从此无人看守。
#   所以这里改成：发现残留 .bak 就**响亮失败**并指出怎么还原，
#   绝不静默地把变异态当原文继续跑。

_SCORER = ROOT / "benchmarks" / "baselines" / "scorer.py"
_REPORT = ROOT / "benchmarks" / "baselines" / "report.py"


def _load_mutant(path, tag):
    import importlib.util
    spec = importlib.util.spec_from_file_location("mutant_" + tag, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mutate(path, old, new, tag, check):
    """把 path 里的 old 换成 new，跑 check(mutated_module) 要求它检出缺陷。"""
    bak = path.with_suffix(path.suffix + ".bak")
    if bak.exists():
        # 上一次运行被 SIGKILL 打断，源码可能已经停在变异态。
        # 绝不能把那份源码当原文 —— 那会把变异固化，且锚点校验照样全绿。
        raise AssertionError(
            "发现残留 %s：上一次变异自测被强杀，%s 可能停在变异态。\n"
            "  先人工 diff 两者确认，再把 .bak 拷回源码并删掉 .bak：\n"
            "    diff %s %s\n"
            "  （本守卫不自动还原：无法判断该还原到哪一版）"
            % (bak.name, path.name, path, bak))
    src = path.read_text(encoding="utf-8")
    assert old in src, "变异锚点失效：%s 里找不到 %r" % (path.name, old[:60])
    mutated = src.replace(old, new, 1)
    assert mutated != src, "变异没有生效：%r" % old[:60]
    bak.write_text(src, encoding="utf-8")
    try:
        path.write_text(mutated, encoding="utf-8")
        check(_load_mutant(path, tag))
    finally:
        path.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
        bak.unlink()
    # 还原必须逐字节一致，否则后面的用例是在变异态上跑的
    assert path.read_text(encoding="utf-8") == src, "还原失败：%s" % path.name


def _defect_is_back(label, cond):
    assert cond, "变异未生效：%s 处退回后缺陷没有复活，这条自测本身失效了" % label


def test_变异_空集又变回0分():
    def check(m):
        _defect_is_back("compute_accuracy 空集", m.compute_accuracy([]) == 0.0)
        _defect_is_back("compute_accuracy 全未评测",
                        m.compute_accuracy(_all_unevaluated()) == 0.0)
    _mutate(_SCORER, "    if not scored:\n        return None\n",
            "    if not scored:\n        return 0.0\n", "acc", check)


def test_变异_gain又变回0():
    def check(m):
        _defect_is_back("compute_gain 零分母",
                        m.compute_gain(0.0, 0.5)[0] == 0.0)
        _defect_is_back("compute_gain None 侧",
                        m.compute_gain(None, 0.5)[0] == 0.0)
    _mutate(_SCORER, '        return None, "N/A"',
            '        return 0.0, "N/A"', "gain", check)


def test_变异_没跑的组又用0充数():
    """C1 复活：generate_report 用 enhanced=0 给从未跑过的组编 -100%。"""
    def check(m):
        out = m.generate_report(_scored([0.5, 0.5]), tools_results=_scored([0.5, 0.5]))
        line = [ln for ln in out.splitlines() if "框架增益" in ln][0]
        _defect_is_back("没跑的组报 -100%", "-100.0%" in line)
    _mutate(_SCORER,
            '            label, "未跑" if rs is None else compute_gain(bare_acc, acc)[1]))',
            '            label, compute_gain(bare_acc, acc if rs is not None else 0)[1]))',
            "unrun", check)


def test_变异_增益又取第一题():
    """C2 复活：tools_results[0]['score'] —— 整组均值被第一题顶替。"""
    def check(m):
        tools = _scored([0.5, 0.0])   # 真实均值 0.25
        out = m.generate_report(_scored([0.5, 0.5]), tools_results=tools)
        line = [ln for ln in out.splitlines() if "框架增益" in ln][0]
        # 增益恰好为 0 时 desc 不带 '+'（f"{0.0:.1f}%"），所以是 "0.0%"
        _defect_is_back("用第一题充数", "+Tools = 0.0%" in line)
    _mutate(_SCORER, "compute_gain(bare_acc, acc)[1]", "compute_gain(bare_acc, tools_results[0]['score'])[1]",
            "first", check)


def test_变异_report又抄一份求平均():
    """B 复活：compute_stats 内联求平均，空集退回 0.0，
    于是「同一份数据两个数」的缺陷也一并回来。"""
    def check(m):
        # 注意只测「有数据但全未评测」这条路径：compute_stats([]) 走的是
        # 函数开头的提前 return，那行不在本变异锚点覆盖范围内
        # （第一版把断言写在 [] 上，守卫立刻报「变异未生效」——
        #  这正是它该做的事：拒绝让一个空操作冒充变异）。
        _defect_is_back("compute_stats 全未评测 0.0",
                        m.compute_stats(_all_unevaluated())["accuracy"] == 0.0)
    _mutate(_REPORT, '        "accuracy": compute_accuracy(results),',
            '        "accuracy": (sum(r["score"] for r in results\n'
            '                         if r.get("score") is not None and not r.get("error"))\n'
            '                     / cov["evaluated"]) if cov["evaluated"] else 0.0,',
            "inline", check)


def test_变异_表格又硬格式化accuracy():
    """渲染点回退成历史的 `accuracy * 100` 配 `%.1f%%` —— None 直接 TypeError。

    ⚠ 第一版把变异写成 `a = stats.get("accuracy") or 0.0`，
    那样**不会崩、只会说谎**（画出 0.0%），而检查器等的是崩溃，
    于是报「变异未生效」。两个都在骗人：变异没还原历史写法，
    检查器也挑了错症状。崩溃才是这里真正要防的回归。
    """
    def check(m):
        try:
            out = m.format_table(m.compute_stats(_all_unevaluated()))
        except TypeError:
            return          # 崩溃就是缺陷复活，符合预期
        raise AssertionError(
            "变异未生效：表格既没崩也没画未评测，输出=%r" % out)
    _mutate(_REPORT, '    a = stats.get("accuracy")\n'
            '    return "未评测" if a is None else "%.1f%%" % (a * 100)',
            '    a = stats.get("accuracy")\n'
            '    return "%.1f%%" % (a * 100)', "fmt", check)


def test_变异_gains退回历史写法():
    """把 compute_gains 整体换回历史实现 —— 它在未评测基线上会崩。

    ⚠ 第一版只删掉 `base is None` 一个条件，期望症状是「编造出 rag 条目」，
    实际症状是 TypeError：`bare.get("accuracy", 0)` 取回的**是 None 而不是
    默认值 0**（键存在、值是 None），于是 `None > 0` 直接炸。
    也就是说，历史实现真正的失效方式是崩，不是编造 ——
    「它会撒谎」这个假设本身就是错的，必须按实际症状写检查器。

    所以这条守的是：谁把 compute_gains 换回 `base > 0` 那种写法，
    未评测的基线就会把整份报告搞崩。
    """
    hist = (
        '    gains = {}\n'
        '    base = bare.get("accuracy", 0)\n'
        '\n'
        '    if rag and base > 0:\n'
        '        gain = (rag["accuracy"] - base) / base * 100\n'
        '        gains["rag"] = f"+{gain:.1f}%" if gain > 0 else f"{gain:.1f}%"\n'
        '\n'
        '    if tools and base > 0:\n'
        '        gain = (tools["accuracy"] - base) / base * 100\n'
        '        gains["tools"] = f"+{gain:.1f}%" if gain > 0 else f"{gain:.1f}%"\n'
        '\n'
        '    return gains\n')
    def check(m):
        try:
            gains = m.compute_gains(m.compute_stats(_all_unevaluated()),
                                    m.compute_stats(_scored([1.0])))
        except TypeError:
            return          # 崩 = 历史写法复活，符合预期
        raise AssertionError(
            "变异未生效：历史写法没有崩，产出了 %r" % (gains,))
    _mutate(_REPORT,
            '    for key, st in (("rag", rag), ("tools", tools)):\n'
            '        if not st:\n'
            '            continue\n'
            '        other = st.get("accuracy")\n'
            '        if base is None or other is None or base <= 0:\n'
            '            continue\n'
            '        gain = (other - base) / base * 100\n'
            '        gains[key] = f"+{gain:.1f}%" if gain > 0 else f"{gain:.1f}%"\n'
            '\n'
            '    return gains\n',
            hist, "gains", check)


def test_变异_又把两种原因混成一句话():
    """把「未提供对比组」分支并回「未评测」分支 —— 两句会变成同一句。

    症状不是崩溃而是**误报**：只跑基线时，报告会说「一题都没被评测过」，
    读者去查 judge/依赖，而真正该做的是补跑 --rag。
    """
    def check(m):
        md = m.generate_markdown(m.compute_stats(_scored([1.0, 1.0])))
        _defect_is_back("只跑基线被说成未评测",
                        "一题都没被评测过" in md and "未提供对比组" not in md)
    # ⚠ 不能把 elif 直接改成 else：那会产出两个 else 的**语法错误**文件，
    # 模块根本加载不了，报出来的是 SyntaxError 而不是「误报」这个症状，
    # 检查器就失去了意义。改成「条件永不成立」才是行为级变异。
    _mutate(_REPORT,
            '    elif not rag and not tools:\n',
            '    elif False:  # 变异：条件永不成立\n', "reason", check)


def test_变异_去掉sys_path注入():
    """D 复活：脚本直跑回到 ModuleNotFoundError。"""
    def check(_m):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "r.jsonl"
            p.write_text("\n".join(json.dumps(r, ensure_ascii=False)
                                   for r in _all_unevaluated(3)), encoding="utf-8")
            r = _run(["benchmarks/baselines/report.py", "--bare", str(p)])
        _defect_is_back("脚本直跑崩了", r.returncode != 0 and
                        "ModuleNotFoundError" in r.stderr)
    _mutate(_REPORT, "if str(_ROOT) not in sys.path:\n    sys.path.insert(0, str(_ROOT))",
            "pass", "path", check)
