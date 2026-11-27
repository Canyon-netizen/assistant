#!/usr/bin/env python3
# tests/indexer/test_en_stopwords.py
#
# 被测对象：indexer/search.py 的 _EN_STOPWORDS / _drop_en_stopwords / _fts_query
#
# ── 为什么加这个 ──
# 2026-10-03 实测（876 chunk 真实库）：精确路是纯 OR，英文虚词全部进 FTS。
#     a 826(94.3%)  the 821  and 830  of 721  for 737  with 660  is 581
# 搜 "a survey of transformers" 时，a/the/of 三块把 94% 的库顶到前面，
# 真正有区分度的 transformers 被埋掉 —— 864 命中里有 815 是噪音。
#
# 修法：精确路出口丢英文功能词。**不改 relaxed 路**，因为那边的噪音门控
# 实测已经会丢（阈值 63，a 的 826 > 63 必然丢弃，transformer 的 23 < 63 保留）。
"""英文停用词过滤：只丢功能词，绝不误伤论文术语，也绝不让搜索变空。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from indexer.search import (  # noqa: E402
    _drop_en_stopwords, _EN_STOPWORDS, _fts_query,
)


# ── 1. 丢的就是功能词 ──

@pytest.mark.parametrize("q,expect", [
    ("a survey of transformers", '"survey" OR "transformers"'),
    ("the state of the art in diffusion", '"state" OR "art" OR "diffusion"'),
    ("based on the analysis of data", '"analysis" OR "data"'),
    ("using a deep learning model", '"deep" OR "learning" OR "model"'),
])
def test_虚词被丢掉(q, expect):
    assert _fts_query(q) == expect


# ── 2. 负控：论文术语不能被当成虚词 ──
#
# 这是本文件最重要的一条。通用 NLP 停用词表里 model/data/result/analysis
# 这类词在论文摘要里是高频的**有区分度的检索词**，全收进去会让
# 「检索一下这个 model」这种真实查询归零。
#
# 只断言「该丢的丢了」不够 —— 过滤规则写得太宽时会静默漏掉真检索词，
# 而这在输出里看不出来。所以显式钉住这一组。

@pytest.mark.parametrize("word", [
    "model", "data", "method", "learning", "network", "result",
    "analysis", "attention", "transformer", "diffusion", "retrieval",
    "augmentation", "language", "image", "generation", "training",
    "reinforcement", "large", "neural", "representation", "task",
])
def test_论文术语不被误伤(word):
    assert word not in _EN_STOPWORDS, \
        "%r 被当成停用词了，论文里它是有效检索词" % word
    assert _fts_query(word) == '"%s"' % word, \
        "单查 %r 应该原样透传" % word


# ── 3. 中文完全不受影响 ──

@pytest.mark.parametrize("q", [
    "扩散模型可控生成",
    "基于 transformer 的方法",
    "强化学习",
])
def test_中文查询原样保留(q):
    out = _fts_query(q)
    # 中文按字拆成短语，一个字都不能少
    for ch in q:
        if "一" <= ch <= "鿿":
            assert ch in out, "中文 %r 被停用词逻辑吃掉了" % ch


def test_中文虚词不被当英文停用词():
    """「的」在英文表里没有，但也不能被 CJK 分支误判。"""
    assert _drop_en_stopwords(["的", "of", "方法"]) == ["的", "方法"]


# ── 4. 绝不比改之前更差：全停用词要退回原查询 ──
#
# 若不退回，搜单个 `a` 会返回空 —— 界面上是「库里没有」，
# 而事实是「这个词没有区分度」。前者是谎报，后者只是没帮上忙。

@pytest.mark.parametrize("q", ["a", "the", "of", "and", "the of and"])
def test_全停用词时退回原查询而不是返回空(q):
    out = _fts_query(q)
    assert out.strip(), "全停用词查询返回了空表达式，搜索会直接搜不到"
    # 退回后仍然是原词（可检索，只是没区分度）
    assert out.count('"') >= 2


def test_混合查询只丢虚词不丢实词():
    out = _fts_query("a diffusion model")
    assert out == '"diffusion" OR "model"'


# ── 5. 大小写不敏感 ──

def test_大小写变体同样被丢():
    assert _fts_query("The Diffusion Of The Models") == \
        '"Diffusion" OR "Models"'


# ── 6. 负控：过滤规则本身不能是「把所有拉丁词都丢了」 ──

def test_非停用词不会被丢弃():
    runs = ["diffusion", "of", "transformer", "the", "model"]
    assert _drop_en_stopwords(runs) == ["diffusion", "transformer", "model"]


def test_负控_过宽的过滤器和不过宽的必须表现不同():
    """证明前面的断言有区分力，而不是「怎么改都过」。

    两个真实会发生的写坏方式，各自模拟一遍：

      M1 过宽：把所有拉丁词都丢（等价于「英文一律不算检索词」）
      M2 缺回退：滤光后返回 []，而不是退回原查询

    两者都必须在被测行为上**产生差异**。若这里断言不出差异，
    说明上面的用例（test_虚词被丢掉 / test_全停用词时退回原查询）
    可能在为任意实现兜底。
    """
    runs = ["a", "survey", "of", "transformers"]

    # M1：过宽 —— 拉丁词全丢
    def m1(rs):
        return [r for r in rs if any("一" <= c <= "鿿" for c in r)] or list(rs)
    assert m1(runs) == runs, "M1 因回退而与原实现无差异，这个负控无效"
    assert _drop_en_stopwords(runs) == ["survey", "transformers"], \
        "真实实现应该只丢 a/of，M1 丢得更多 —— 两者必须不同"
    assert _drop_en_stopwords(runs) != m1(runs)

    # M2：缺回退 —— 滤光后返回空
    def m2(rs):
        return [r for r in rs
                if any("一" <= c <= "鿿" for c in r)
                or r.lower() not in _EN_STOPWORDS]
    assert m2(["a", "the"]) == [], "M2 的前提不成立：它应该滤成空"
    # 真实实现在同样输入下**不**返回空（退回原查询）
    assert _drop_en_stopwords(["a", "the"]) == ["a", "the"]
