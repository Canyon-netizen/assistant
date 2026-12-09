# -*- coding: utf-8 -*-
"""中文提问的联网检索：改写成功了，却被自己的相关性闸门扔掉。

⚠ 本文件只放正向用例。变异自测在 test_web_search_zh_gate_mutant.py
（变异自测自己改源码，与被测用例必须分文件）。

## 缺陷本体（2026-10-02 真机实测）

用户问「大语言模型 检索增强生成」：

    ok=False  墙钟=12010ms（打满整轮预算）  命中=0
    errors=['arxiv: query 里没有 arXiv 能匹配的英文词元（arXiv 只索引英文论文）。…']

而同期单独调 `skills/arxiv_search.run()`：

    → 5 篇论文，query_used='large language model retrieval-augmented generation'
    → 每篇都带着 query_rewritten_from='大语言模型 检索增强生成'

即：**改写器工作正常、论文真取回来了**，
但 `skills/network/web_search.py:_arxiv` 拿**原始中文**去跑自己的相关性闸门，
`state='no_terms'` → `raise` → 好结果全被扔掉，顺延到下一个源。

同一个列表换成改写后的 query 判：`state='ok'`。

**新形态**：不是「能力没被调用」，是「结果被正确生产出来，
然后被一个用了过期输入的下游检查销毁」。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.network import web_search as ws  # noqa: E402

ZH_QUERY = "大语言模型 检索增强生成"
EN_QUERY = "large language model retrieval-augmented generation"

# 一篇「被改写后取回来的」论文。字段照抄 skills/arxiv_search.run()
# 真的会给的形状（query_used / query_rewritten_from 是它既有约定）。
def _rewritten_paper(i):
    return {
        "title": "Paper %d about Retrieval-Augmented Generation" % i,
        "arxiv_id": "2601.0000%d" % i,
        "arxiv_url": "https://arxiv.org/abs/2601.0000%d" % i,
        "abstract": "we study retrieval augmented generation with large "
                    "language models " * 3,
        "query_used": EN_QUERY,
        "query_rewritten_from": ZH_QUERY,
    }


@pytest.fixture
def stub_zh_rewrite(monkeypatch):
    """桩掉 arxiv_search.run：模拟「原文搜不到 → 改写成英文 → 取回论文」。

    桩出来的论文带真实的 query_used —— 因为闸门要判的就是它。
    """
    import skills.research.arxiv_search as arxiv

    seen = {}

    def fake_run(query=None, max_results=None, **kw):
        seen["query"] = query
        return [_rewritten_paper(i) for i in range(1, 6)]

    monkeypatch.setattr(arxiv, "run", fake_run)
    ws._ARXIV_CACHE.clear()
    return seen


@pytest.fixture
def stub_english(monkeypatch):
    """英文查询：论文**不带** query_used（没发生改写）。"""
    import skills.research.arxiv_search as arxiv

    def fake_run(query=None, max_results=None, **kw):
        return [{"title": "English Paper %d" % i,
                 "arxiv_id": "2602.0000%d" % i,
                 "arxiv_url": "https://arxiv.org/abs/2602.0000%d" % i,
                 "abstract": "we study retrieval augmented generation " * 3}
                for i in range(1, 6)]

    monkeypatch.setattr(arxiv, "run", fake_run)
    ws._ARXIV_CACHE.clear()


# ── 闸门判的是实际发出去的 query ───────────────────────────────────────

class TestGateUsesRewrittenQuery:
    def test_中文查询能出结果(self, stub_zh_rewrite):
        """核心回归：改写成功了就不能再被原话判死。"""
        out = ws._arxiv(ZH_QUERY, max_results=5)
        assert len(out) == 5, (
            "中文查询被闸门扔了：%r" % out)

    def test_传给下游的仍是用户原话(self, stub_zh_rewrite):
        ws._arxiv(ZH_QUERY, max_results=5)
        assert stub_zh_rewrite["query"] == ZH_QUERY

    def test_改写这件事必须透出去(self, stub_zh_rewrite):
        """悄悄换词搜索却不说是隐瞒。"""
        out = ws._arxiv(ZH_QUERY, max_results=5)
        for r in out:
            assert r["query_used"] == EN_QUERY
            assert r["query_rewritten_from"] == ZH_QUERY

    def test_没发生改写时不加这两个键(self, stub_english):
        out = ws._arxiv("retrieval augmented generation", max_results=5)
        assert len(out) == 5
        for r in out:
            assert "query_used" not in r
            assert "query_rewritten_from" not in r


# ── 英文查询不许回归 ───────────────────────────────────────────────────

class TestEnglishNoRegression:
    def test_英文查询照常出结果(self, stub_english):
        out = ws._arxiv("retrieval augmented generation", max_results=5)
        assert len(out) == 5
        assert all(r["url"].startswith("https://arxiv.org/abs/") for r in out)

    def test_纯中文无英文词元且改写也没成功时仍然报错(self, monkeypatch):
        """术语表吃不下、又没有可用的英文残留时，必须响亮失败而不是放行。"""
        import skills.research.arxiv_search as arxiv
        monkeypatch.setattr(
            arxiv, "run",
            lambda query=None, max_results=None, **kw: [
                {"title": "Unrelated", "arxiv_id": "2603.00001",
                 "arxiv_url": "https://arxiv.org/abs/2603.00001",
                 "abstract": "x"}])
        ws._ARXIV_CACHE.clear()
        with pytest.raises(RuntimeError) as e:
            ws._arxiv("���控生成 持续学习", max_results=5)
        assert "英文词元" in str(e.value) or "没有匹配" in str(e.value), str(e.value)


# ── 整轮 run() 这一层 ─────────────────────────────────────────────────

class TestRunLevel:
    def test_中文查询整轮不超时也不空(self, stub_zh_rewrite, monkeypatch):
        out = ws.run(ws.WebSearchInput(query=ZH_QUERY, provider="arxiv",
                                      deadline_ms=12000))
        assert out.ok is True, out.errors
        assert len(out.results) == 5
        assert out.provider_used == "arxiv"

    def test_相关度提示也用改写后的query(self, stub_zh_rewrite, monkeypatch):
        """_relevance_note 若拿原话判，会得到 no_terms（压根不匹配）而不是 weak。

        两者严重程度不同，混起来会把「匹配得弱」说成「压根不匹配」。
        """
        # 让论文只含 1 个词元 → 闸门判 weak → 应给出提示
        import skills.research.arxiv_search as arxiv
        monkeypatch.setattr(arxiv, "run", lambda query=None, max_results=None, **kw: [
            {"title": "Only Mentions RAG", "arxiv_id": "2604.00001",
             "arxiv_url": "https://arxiv.org/abs/2604.00001",
             "abstract": "rag rag rag", "query_used": "rag"}])
        ws._ARXIV_CACHE.clear()
        out = ws.run(ws.WebSearchInput(query=ZH_QUERY, provider="arxiv",
                                      deadline_ms=12000))
        assert out.ok is True
        assert out.errors, "只有一个词元时应当如实提示证据薄"
        assert "没有 arXiv 能匹配的英文词元" not in " ".join(out.errors), (
            "提示说成了「压根不匹配」，但改写后的 query 是有词元的：%r" % out.errors)


# ── _gate_query_of 本身 ───────────────────────────────────────────────

class TestGateQueryOf:
    def test_取第一条带query_used的(self):
        assert ws._gate_query_of([{"query_used": " rag "}]) == "rag"

    def test_没有就返回空串(self):
        assert ws._gate_query_of([{"title": "x"}]) == ""
        assert ws._gate_query_of([]) == ""
        assert ws._gate_query_of([{"query_used": "  "}]) == ""
