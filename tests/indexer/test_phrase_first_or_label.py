"""`is_word_level_or` / `_fts_query_phrase` —— 判定「这批结果是不是 OR 口径」的两个纯函数。

## 要治的缺陷（2026-10-04 实测，真实库 837 篇 / 51958 块，只读副本）

论文库搜索框 `GET /api/papers?q=` 对拉丁词走的是 `_fts_query`，它是**词级 OR**：

    查询                  表达式                            命中    旧档位
    graph neural network  "graph" OR "neural" OR "network"  796    exact
    attention mechanism   "attention" OR "mechanism"        689    exact
    dense retrieval       "dense" OR "retrieval"            464    exact
    BM25                  "BM25"                             13    exact

689 是「**含 attention 这个词**的论文」，不是「讲注意力机制的论文」。
同一个术语打中文走的是**短语**（`indexer/search.py`
`_fts_query_bridged` 的 docstring 里 689 vs 38 那组数就是为它准备的）：

    注意力机制   ("注 意 力 机 制") OR ("attention mechanism")   38

⇒ 同一个概念因为**打字语言不同**给出 18 倍的结果集，两边界面都一个字不显示。

## 为什么判定必须是「逐个操作数看引号里有没有空格」

不能用「表达式里有没有 OR」：中英桥接那条路的**两片都是短语**，
它有 OR，但精度没丢。标成 OR 口径是**冤判**，
而冤判的代价是训练用户忽略这个标记 —— **标记一旦撒谎就没有价值**。

    "attention" OR "mechanism"        松（词级）→ 是 OR 口径
    "注 意 力 机 制"                   紧（逐字短语）→ 不是
    "BM25"                            单词且只有一个操作数 → 不是

## 这两个函数为什么必须是纯函数

它们要同时被三处消费：检索口径判定、界面文案的触发条件、
以及本文件里的形态表。把判定塞进 SQL 分支就没人能单独测它，
而「一个说谎的口径标记」是本项目反复治的那族假绿灯。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from indexer.search import (  # noqa: E402
    _drop_en_stopwords,
    _fts_query,
    _fts_query_bridged,
    _fts_query_phrase,
    is_word_level_or,
)


class TestIsWordLevelOr:
    """形态表 —— 每一行都必须是**生产代码实际会造出来的**表达式。"""

    @pytest.mark.parametrize("expr, want, why", [
        ('"graph" OR "neural" OR "network"', True, "拉丁词级 OR（缺陷本体）"),
        ('"attention" OR "mechanism"', True, "两词也一样是词级"),
        ('"注 意 力 机 制" OR "attention mechanism"', False,
         "桥接两片都是短语 —— 冤判成 OR 会训练用户忽略标记"),
        ('"图 神 经 网 络"', False, "纯中文逐字短语，单操作数"),
        ('"BM25"', False, "单词，没有析取"),
        ('"self-attention"', False, "连字符是一个 token"),
        ('"graph" OR "图 神 经 网 络"', True, "混合：拉丁那片无空格"),
        ('("graph" OR "neural") OR ("graph neural network")', True,
         "括号内那层是词级 OR（⚠ 剥括号那步实测是 no-op，去掉它这条也照样过）"),
        ('', False, "空表达式不是 OR 口径"),
    ])
    def test_形态判定(self, expr, want, why):
        assert is_word_level_or(expr) is want, \
            "%s 判定为 %s（期望 %s）：%s" % (expr, is_word_level_or(expr), want, why)

    def test_判定的是生产代码真实产出的表达式(self):
        """⚠ 形态表里的字面量是**手抄**的，抄错了这张表就整张失效。

        这里让生产函数自己产一遍，断言它落在表里 —— 键名/形态漂了当场红。
        """
        for q, want in [("graph neural network", True),
                        ("attention mechanism", True),
                        ("BM25", False),
                        ("注意力机制", False),
                        ("图神经网络", False),
                        ("扩散模型", False),
                        ("graph 神经网络", True)]:
            expr, _ = _fts_query_bridged(q)
            assert is_word_level_or(expr) is want, \
                "生产表达式 %r（来自查询 %r）判定与预期不符" % (expr, q)

    def test_括号内的词级OR不能漏判(self):
        """单独一条，**不进 parametrize**。

        变异台要按**用例名**引用期望，而 pytest 的 parametrize id 里的
        非 ASCII 会被转义甚至整段丢弃（实测 `--collect-only -q` 输出
        `test_形态判定[...]` 里找不到中文）⇒ 按 id 引用等于把判据的
        可引用性押在 pytest 的编码行为上。这条是纯 ASCII 形态，
        名字稳定。

        不剥括号时 `("graph" OR "neural") OR ("graph neural network")`
        在深度 0 上只有一个操作数 ⇒ 被判成「非 OR 口径」而漏掉里面那层。
        """
        assert is_word_level_or(
            '("graph" OR "neural") OR ("graph neural network")') is True, \
            "括号里那层是词级 OR，不剥括号就漏判成精确"

    def test_桥接两片都是短语时不得冤判成OR(self):
        """同上，单独一条：这是**冤判**，代价是训练用户忽略标记。"""
        assert is_word_level_or('"注 意 力 机 制" OR "attention mechanism"') is False, \
            "桥接两片都是短语，精度没丢，标 OR 是冤判"
        assert is_word_level_or('"图 神 经 网 络" OR ("graph neural network")') is False, \
            "两片都带空格（都是短语），不是词级 OR"

    def test_返回的是布尔而不是真值对象(self):
        """调用方写的是 `if is_word_level_or(fq):`，返回 0/1 也能过；
        但 `is True` 的判据需要它真的是 bool（反之亦然，别混）。"""
        for expr in ('"a" OR "b"', '"a b"', ''):
            assert type(is_word_level_or(expr)) is bool, \
                "返回值类型是 %s，调用方的布尔判断会变成真值判断" % type(
                    is_word_level_or(expr))


class TestFtsQueryPhrase:
    def test_全拉丁多词拼成整串短语(self):
        assert _fts_query_phrase("graph neural network") == '"graph neural network"'

    def test_去停用词之后不足两词就不给短语(self):
        """`BM25` / `transformer` / `self-attention` 本来就是单词。"""
        for q in ("BM25", "transformer", "self-attention", "the"):
            assert _fts_query_phrase(q) == "", \
                "单词查询 %r 不该被拼成短语（拼了就把自己改成空串）" % q

    def test_含汉字一律不给短语(self):
        """`chunks_fts` 的 unicode61 **写入侧不分词**（只有 papers_fts 用
        cjk_segment），连续汉字是一个 token，跨中英的短语必然打不中。

        更要紧的是：只抽拉丁词拼短语会把用户的中文限定**悄悄丢掉**
        （`graph neural 神经网络` → `"graph neural"`），那是拿用户意图换召回。
        """
        for q in ("graph 神经网络", "神经网络 graph neural", "图神经网络",
                  "GPT attention 注意力机制"):
            assert _fts_query_phrase(q) == "", \
                "含汉字的查询 %r 不该给短语（会丢掉中文限定）" % q

    def test_停用词被丢掉再判断词数(self):
        """`how do we study the diffusion of models` 去掉停用词后仍是多词 ⇒ 给短语。"""
        assert _fts_query_phrase("how do we study the diffusion of models") != ""

    def test_词序按原样保留不排序(self):
        """排序等于替用户改写查询 —— 那是另一种「悄悄替你做了一件事」。"""
        assert _fts_query_phrase("network neural graph") == '"network neural graph"'

    def test_与_fts_query_用同一个停用词窗口(self):
        """两边若各自算词元，`[:8]` 的截断会落在不同位置上，
        于是「OR 口径用的是哪 8 个词」与「短语用的是哪 8 个词」对不上，
        回退时用户看到的是一组他没打过的词。"""
        q = "how do i fine tune a large language model with reinforcement learning " \
            "and retrieval augmented generation today"
        or_runs = _drop_en_stopwords(re.findall(r"[A-Za-z0-9_\-]+", q))[:8]
        ph = _fts_query_phrase(q)
        assert ph == '"%s"' % " ".join(or_runs), \
            "短语用的词与 _fts_query 的 OR 词不一致：%r vs %r" % (ph, or_runs)

    def test_不会造出空串或悬空引号(self):
        """FTS5 语法错会让 `_run` 抛 OperationalError ⇒ 整个搜索 500。"""
        for q in ("graph neural network", "a b", "x", "!!! ??? ***",
                  '"quoted"', "graph OR neural", "C++ graph neural"):
            ph = _fts_query_phrase(q)
            assert ph == "" or (ph.startswith('"') and ph.endswith('"')), \
                "表达式 %r 不是合法 FTS 短语" % ph
            if ph:
                assert ph.count('"') == 2, "引号不配对：%r" % ph
                assert "  " not in ph, "短语里有连续空格：%r" % ph


class Test两个函数与生产口径一致:
    """它们**不是**孤立的工具：口径判定和短语生成必须指向同一个查询。"""

    def test_词级OR才可能走短语优先(self):
        """非 OR 口径（单词/中文/桥接短语）时短语优先根本不该启动 ——
        `_query_papers` 里的判据顺序依赖这个性质。"""
        for q in ("BM25", "注意力机制", "图神经网络", "self-attention"):
            expr, _ = _fts_query_bridged(q)
            assert not is_word_level_or(expr), \
                "%r 的表达式 %r 被判成词级 OR，会误启动短语优先" % (q, expr)
            assert _fts_query_phrase(q) == "", \
                "%r 不该拿到短语" % q

    def test_含汉字且被判OR时不给短语(self):
        """`graph 神经网络` 是**必须标 OR 但不给短语**的那一类 ——
        两个判据不是一回事，混起来会漏标。"""
        expr, _ = _fts_query_bridged("graph 神经网络")
        assert is_word_level_or(expr) is True
        assert _fts_query_phrase("graph 神经网络") == ""

    def test_空查询不炸(self):
        assert _fts_query_phrase("") == ""
        assert is_word_level_or(_fts_query("")) is False
