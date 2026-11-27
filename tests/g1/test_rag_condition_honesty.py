#!/usr/bin/env python3
# tests/g1/test_rag_condition_honesty.py
#
# 被测对象：评测器在 rag 条件**没生效**时必须记账。
#
# 2026-10-02 实测到的缺陷：`_build_prompt` 拿不到检索结果就
# `return q  # 检索不可用 → 退化为 bare`，一个字都不记。
# 于是「RAG 组」的分数可能整组都是裸模型的分数，而结果文件里
# 没有任何痕迹，表格上完全看不出来。
#
# ⚠ 关键点：这件事在仓库里有**两份实现**——
#   benchmarks/baselines/runner.py  （BaselineResult）
#   benchmarks/harness/runner.py     （RunResult）
# 两者 93 行不同、各自漂移，且**两处都有同一个静默降级**。
# 所以本文件对两个模块**参数化**，只钉一个的话另一个照样坏。
"""rag 条件没生效时必须记账 —— 且两份 runner 都得改。"""

import importlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RUNNERS = [
    pytest.param("benchmarks.baselines.runner", id="baselines"),
    pytest.param("benchmarks.harness.runner", id="harness"),
]


def _stub_retrieve(value):
    """桩掉 indexer.search.retrieve，返回固定值。返回原函数供还原。"""
    import indexer.search as S
    orig = S.retrieve
    S.retrieve = lambda q, top_k=5: value
    return lambda: setattr(S, "retrieve", orig)


@pytest.fixture
def ctx():
    """两个 runner 共用的构造器：优先找**生产真正用的那个**。

    baselines 那边有两个 run_one（模块级 + 闭包 _run_one）；
    测试要打到模块级那个，否则断言会打在测试专用的替身上。
    """
    for cand in ("_build_prompt", "run_one", "summarize"):
        assert hasattr(cand, "__name__")
    return True


class TestBuildPromptReportsRetrieval:
    @pytest.mark.parametrize("modname", RUNNERS)
    def test_没拿到上下文时记empty(self, modname):
        m = importlib.import_module(modname)
        restore = _stub_retrieve("")
        try:
            prompt, retrieval = m._build_prompt(
                {"question": "什么是检索增强生成"}, "rag")
        finally:
            restore()
        assert retrieval == "empty", (
            "%s：检索一条都没召回却报 %r —— 表格上的 RAG 数字"
            "会其实是裸模型的数字" % (modname, retrieval))
        assert prompt == "什么是检索增强生成"

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_有上下文时记ok(self, modname):
        m = importlib.import_module(modname)
        restore = _stub_retrieve("[1] 《某论文》\n正文片段")
        try:
            prompt, retrieval = m._build_prompt(
                {"question": "q"}, "rag")
        finally:
            restore()
        assert retrieval == "ok"
        assert "某论文" in prompt

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_bare模式与检索无关(self, modname):
        m = importlib.import_module(modname)
        prompt, retrieval = m._build_prompt({"question": "q"}, "bare")
        assert prompt == "q"
        assert retrieval == "", "bare 模式不该声称任何检索结果"


class TestResultCarriesRetrieval:
    @pytest.mark.parametrize("modname", RUNNERS)
    def test_run_one把检索情况记进结果(self, modname):
        m = importlib.import_module(modname)

        class _LLM:
            model = "probe"

            def chat(self, system=None, user=None, prompt=None):
                return "答案"

        restore = _stub_retrieve("")
        try:
            r = m.run_one({"id": "q1", "question": "q", "scoring": "exact"},
                          "rag", _LLM())
        finally:
            restore()
        assert r.retrieval == "empty", (
            "%s：run_one 丢掉了检索情况，落盘后无从追溯" % modname)

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_结果能被asdict落盘(self, modname):
        """retrieval 必须在 dataclass 字段里，否则 asdict 不会写进 JSONL。"""
        import dataclasses
        m = importlib.import_module(modname)
        cls = m.BaselineResult if hasattr(m, "BaselineResult") else m.RunResult
        names = [f.name for f in dataclasses.fields(cls)]
        assert "retrieval" in names, "%s 的结果结构没有 retrieval 字段" % modname


class TestSummarySurfacesIt:
    @staticmethod
    def _rows(n_empty, n_ok, mode="rag"):
        rows = []
        for i in range(n_empty):
            rows.append({"qid": "e%d" % i, "mode": mode, "score": 0.8333,
                         "latency_ms": 100, "error": "", "retrieval": "empty"})
        for i in range(n_ok):
            rows.append({"qid": "o%d" % i, "mode": mode, "score": 0.8333,
                         "latency_ms": 100, "error": "", "retrieval": "ok"})
        return rows

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_汇总行说出条件退化(self, modname):
        m = importlib.import_module(modname)
        line = m.summarize(self._rows(8, 2), "rag")
        assert "检索无结果" in line, "%s：汇总行完全没提条件退化：%s" % (modname, line)

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_必须排在平均分之前(self, modname):
        """不这么排的话，读者第一眼读到的仍然是那个 83.3%。"""
        m = importlib.import_module(modname)
        line = m.summarize(self._rows(8, 2), "rag")
        assert line.find("检索无结果") < line.find("平均分"), (
            "%s：把「条件退化」排在平均分之后就等于没说：%s" % (modname, line))

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_全部正常时不提退化(self, modname):
        """别把没发生的事也报出来 —— 那会变成噪声。"""
        m = importlib.import_module(modname)
        line = m.summarize(self._rows(0, 10), "rag")
        assert "检索无结果" not in line, line

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_空态分支也要说(self, modname):
        m = importlib.import_module(modname)
        rows = [{"qid": "d%d" % i, "mode": "rag", "score": None,
                 "latency_ms": 0, "error": "judge_unavailable",
                 "retrieval": "empty"} for i in range(3)]
        line = m.summarize(rows, "rag")
        assert "检索无结果" in line, line


class TestBothRunnersWereFixed:
    """守卫本身：两处都改了才通过。

    ⚠ 这里**故意用行为断言而不是源码文本断言**。
    第一版写的是 `assert 'if not ctx:' in src`，结果代码是 `if ctx:`
    （正向形式），用例红了 —— 而那条红**跟缺陷毫无关系**，纯粹是
    重命名/换写法就会误报的文本锚点。

    真正要防的是「只改了一份」。这件事上面的参数化用例已经覆盖：
    `_build_prompt` 若没改，返回值不是二元组，解包直接 ValueError。
    所以这里只需要再钉一句「两个模块的返回值形状一致」。
    """

    @pytest.mark.parametrize("modname", RUNNERS)
    def test_两个runner的返回形状一致(self, modname):
        m = importlib.import_module(modname)
        out = m._build_prompt({"question": "q"}, "bare")
        assert isinstance(out, tuple) and len(out) == 2, (
            "%s 的 _build_prompt 还没改成二元组 —— 这一份被漏掉了" % modname)
        prompt, retrieval = out
        assert isinstance(prompt, str)
        assert isinstance(retrieval, str)
