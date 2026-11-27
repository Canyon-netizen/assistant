# -*- coding: utf-8 -*-
"""变异自测：把 rag 条件记账退回旧写法，缺陷必须复活。

与 test_rag_condition_honesty.py **分文件**（变异自测自己会改源码）。

只对 `benchmarks/baselines/runner.py` 做变异：
`benchmarks/harness/runner.py` 是同一处逻辑的另一份拷贝，锚点相同。
两个模块的**行为**由正向用例参数化覆盖，不在这里重复。

坏值全部**实测**（.cache/probe/bench_mutant_symptoms.py），不是从代码推的。
"""

import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
SRC = os.path.join(ROOT, "benchmarks", "baselines", "runner.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_bench")

ROWS = ([{"qid": "e%d" % i, "mode": "rag", "score": 0.8333, "latency_ms": 100,
          "error": "", "retrieval": "empty"} for i in range(8)]
        + [{"qid": "o%d" % i, "mode": "rag", "score": 0.8333, "latency_ms": 100,
            "error": "", "retrieval": "ok"} for i in range(2)])

# (tag, [(锚点, 替换)], 取值键, 正常值, 实测坏值)
MUTATIONS = [
    (
        "claims_ok_when_empty",
        [('        return q, "empty"\n    if mode == "tools":',
          '        return q, "ok"\n    if mode == "tools":')],
        "retrieval", "empty", "ok",
    ),
    (
        "summary_omits_count",
        [('    no_ctx = sum(1 for r in results if _field(r, "retrieval") == "empty")\n',
          "    no_ctx = 0\n")],
        "mentions", True, False,
    ),
    (
        # 症状不是「有没有提」，而是「**排在平均分之前**」。
        # 排在后面这条特别阴：读者第一眼读到的仍然是 83.3%。
        "summary_note_after_average",
        [('    if no_ctx:\n'
          '        # 放在**平均分前面**：不这样排，「平均分 83.3%」又会被先读到，\n'
          '        # 而其中大部分题其实没带参考资料。\n'
          '        head += " · 其中 %d 题检索无结果（rag 条件退化为裸模型）" % no_ctx\n',
          ""),
         ('    return "%s · 平均分 %.1f%% · 平均延迟 %dms" % (head, avg * 100, lat)',
          '    tail = " · 平均分 %.1f%% · 平均延迟 %dms" % (avg * 100, lat)\n'
          '    if no_ctx:\n'
          '        tail += " · 其中 %d 题检索无结果（rag 条件退化为裸模型）" % no_ctx\n'
          '    return head + tail')],
        "before_avg", True, False,
    ),
    (
        "field_not_persisted",
        # ⚠ 2026-10-06：第二处锚点补过了两次关键字参数
        #   （`judge=judge_id` → 再加 `corpus=corpus`），原因同上。
        #   ⇒ 变异文本也要把**全部**关键字参数一起去掉，否则多出来的
        #     是「参数个数不对」的 TypeError —— 那测的是「模块加载失败」，
        #     不是「retrieval 字段没落盘」，**变异会测错东西**。
        [('    retrieval: str = ""\n', ""),
         ('                   answer, latency, score, "", retrieval, judge=judge_id, corpus=corpus)',
          "                   answer, latency, score)")],
        "result_has_field", True, False,
    ),
]


def _load(tag, text):
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    path = os.path.join(TMP, "mutant_%s.py" % tag)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    name = "mutant_mod_" + tag
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # 有 @dataclass，必须先注册
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def source():
    with open(SRC, encoding="utf-8") as f:
        return f.read()


def _probe(mod):
    """⚠ 这个探针必须**每条变异都走得到**。

    第一版只调 `_build_prompt` + `summarize`，于是
    `field_not_persisted`（结果结构里没有 retrieval）**毫无症状** ——
    因为从没碰过 `run_one` 和 dataclass。
    「一份探针喂所有变异」的坑，一天之内踩了第三次。
    """
    import dataclasses

    import indexer.search as S
    orig = S.retrieve

    class _LLM:
        model = "probe"

        def chat(self, system=None, user=None, prompt=None):
            return "答案"

    try:
        S.retrieve = lambda q, top_k=5: ""
        _, ret = mod._build_prompt({"question": "q"}, "rag")
        r = mod.run_one({"id": "q1", "question": "q", "scoring": "exact"},
                        "rag", _LLM())
    finally:
        S.retrieve = orig
    line = mod.summarize(ROWS, "rag")
    try:
        has_field = "retrieval" in [f.name for f in dataclasses.fields(type(r))]
    except TypeError:
        has_field = False
    return {
        "retrieval": ret,
        "mentions": "检索无结果" in line,
        "before_avg": 0 <= line.find("检索无结果") < line.find("平均分"),
        "result_has_field": has_field,
    }


@pytest.mark.parametrize("tag, edits, key, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(source, tag, edits, key, good, bad):
    text = source
    for old, new in edits:
        assert old in text, "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag
        text = text.replace(old, new, 1)
    assert text != source, "变异没有生效（替换成了自己？）"

    mut = _load(tag, text)
    base = _load("base_check", source)
    # 负控：原始行为必须是「好」值，否则「变异后是坏值」不说明任何问题
    assert _probe(base)[key] == good, (
        "基线值对不上，变异测了也说明不了问题")
    assert _probe(mut)[key] == bad, (
        "实测症状对不上，重跑 .cache/probe/bench_mutant_symptoms.py")


def test_production_source_untouched(source):
    with open(SRC, encoding="utf-8") as f:
        assert f.read() == source, "变异自测动了生产源码"


def test_no_residual_backup_files():
    """残留备份会让下一次运行把变异态当原文备份 —— 缺陷就此固化。"""
    if not os.path.isdir(TMP):
        return
    stale = [f for f in os.listdir(TMP) if f.endswith((".bak", ".orig"))]
    if stale:
        shutil.rmtree(TMP)
        pytest.fail("变异目录有残留备份 %s：请手动 diff 确认源码后重跑" % stale)
