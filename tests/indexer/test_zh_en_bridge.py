"""守卫：本地库检索的中→英桥接。

## 为什么要有这组用例

真实库 837 篇，标题/摘要/正文**几乎全是英文**，用户用**中文**提问。
直接调生产 `_fts_query` 在真库上量到的命中论文数：

    注意力机制     5 篇  （英文对照 attention mechanism    689 篇）
    图神经网络     4 篇  （英文对照 graph neural network    796 篇）
    检索增强生成   3 篇  （英文对照 retrieval augmented    665 篇）
    长短期记忆     0 篇

含中文字符的 chunk 只占 850/51958 = 1.6% —— 中文提问是在 1.6% 的
语料里刨食，98.4% 的英文正文它看不见。

## 这组用例要钉住的三条性质

1. **只增不减**：桥接是「原查询 OR 英文支路」，任何查询都不能因为
   桥接而变差。词表翻错最多是白加一条支路，不该把原来能搜到的弄丢。
2. **英文查询逐位不变**：纯英文查询不得产生任何表达式差异。
   存量用户的英文搜索习惯不能被这次改动影响。
3. **精度不能靠词级 OR 换**：实测同一术语两种写法命中论文数
   （真实库 837 篇）：

       术语            词级 OR      短语
       注意力机制          689        38
       图神经网络          796        33

   词级 OR 的 689~796 是「**含 attention 这个词**的论文」，
   几乎等于整库。喂给一个叫 `_exact` 的入口是拿召回换假精确。
   英文支路必须是**短语**，且与中文支路的逐字短语对称。

## 与联网那条路的关系

`skills/research/arxiv_search.py` 的 `_rewrite_zh_to_en` 早就在做同一件事，
但它面向 arXiv API：要剥虚词、判残留中文、膨胀超限就整个拒绝重查。
本模块面向本地 FTS 表达式，只需要「哪些词换成了英文短语」，
所以另起一份实现，但**术语表是同一个符号**（不复制第二份）。
"""
import re

import pytest

from indexer.search import (
    _bridge_note,
    _bridged_en_phrases,
    _fts_query,
    _fts_query_bridged,
    _fts_query_relaxed,
    _scan_bridge,
    _zh_en_terms,
    rewrite_zh_terms,
)


# ── 1. 原支路必须留着（只增不减的前提）──────────────────────────

def test_桥接是_OR_合并而不是替换():
    """英文支路是**追加**，不是把原查询换掉。"""
    expr, note = _fts_query_bridged("注意力机制")
    base = _fts_query("注意力机制")
    assert note, "中文查询命中了术语却没报改写说明"
    assert expr.startswith("(" + base) or ("(%s)" % base) in expr, \
        "原查询那一支不见了 —— 词表翻错就会把能搜到的弄丢"
    assert " OR " in expr, "桥接没有用 OR 把两支合起来"
    assert '"attention mechanism"' in expr, "英文支路没出去"


def test_命中术语的中文查询_表达式比原式更长():
    q = "图神经网络"
    base = _fts_query(q)
    expr, note = _fts_query_bridged(q)
    assert note
    assert expr != base and len(expr) > len(base)


# ── 2. 英文 / 无术语查询逐位不变 ────────────────────────────────

@pytest.mark.parametrize("q", [
    "attention mechanism",
    "graph neural network",
    "transformer",
    "RAG",
    "",
])
def test_纯英文查询_表达式逐位不变(q):
    """存量用户的英文搜索不能被这次改动碰到一个字节。"""
    assert _fts_query_bridged(q)[0] == _fts_query(q)


def test_查不到术语的中文查询_逐位不变():
    """中文但不在词表里 —— 没有桥接可加，就别动它。"""
    q = "量子拓扑场论"
    expr, note = _fts_query_bridged(q)
    assert note is None
    assert expr == _fts_query(q)


# ── 3. 精度：英文支路必须是短语，不是词级 OR ─────────────────────

def test_英文支路用短语而不是词级_OR():
    """`"graph neural network"` 而不是 `"graph" OR "neural" OR "network"`。

    实测（真实库 837 篇）：词级 OR 命中 796 篇，短语只 33 篇。
    差 24 倍 —— 词级 OR 等于「含 neural 这个词的论文」。
    """
    expr, _ = _fts_query_bridged("图神经网络")
    assert '"graph neural network"' in expr
    # 拆成单词 OR 就不合格了
    for word in ("graph", "neural", "network"):
        assert '"%s"' % word not in expr, \
            "英文支路退化成词级 OR：%s 会把整个文献池捞回来" % word


def test_长术语命中后_短术语不再单独发一次():
    """「图神经网络」整条命中后，「神经网络」不能又单独发一遍。

    这是实测打出来的 bug：不消费的话英文支路变成
        "graph neural network" OR "neural network"
    命中 237 篇（而短语只有 33 篇）—— 用户问 GNN，返回一堆普通神经网络。
    """
    expr, note = _fts_query_bridged("图神经网络")
    assert '"neural network"' not in expr, \
        "「神经网络」被更长的「图神经网络」吃掉后不该再单独发一次"
    assert note == "图神经网络", "说明里把没被替换的子串也报成命中了：%r" % note


def test_说明只报真正被替换的词():
    _, note = _fts_query_bridged("大模型推理加速")
    assert note, "有术语命中却没说明"
    assert "大模型" in note and "推理加速" in note


# ── 4. 词表本身的性质 ───────────────────────────────────────────

def test_词表能取到且非空():
    terms = _zh_en_terms()
    assert terms, "术语表取不到 —— 桥接会静默退化成没有桥接"
    assert len(terms) > 50


def test_最基础的中文术语不再缺():
    """「深度学习」这种最基础的词原来不在表里（2026-10-02 实测确认）。

    原表 85 条里，「投机解码」这种长尾在，「深度学习」反而不在 ——
    说明当初是按 arXiv 命中挑的，不是按用户提问挑的。
    """
    terms = _zh_en_terms() or {}
    for t in ("深度学习", "机器学习", "图神经网络", "注意力机制"):
        assert t in terms, "术语表缺了最基础的 %s" % t


def test_否定句不产生检索式_但正向召回一条都不许丢():
    """「是非监督学习」是否定句式，那几个字不是「监督学习」。

    ## 这条用例改过一次（2026-10-06），因为它钉的是**实现手段**不是性质

    原文是 `assert "监督学习" not in terms` —— 断言**词表里不能有这个词**。
    实测它确实红着，而且量出来的东西比用例名更严重：

        _rewrite_zh_to_en("是非监督学习的方法")
          → ('supervised learning', ['监督学习'])       ← 语义反转
        真库 "supervised learning" 命中 **101 篇**

    但「把词删掉」这个手段**更差**：`监督学习` 本身是个正当查询，
    删了它正向的 101 篇召回一起没了 —— 用一个坏结果换另一个坏结果。

    改用**否定前缀守卫**（`skills/research/arxiv_search.py::negation_precedes`）：
    前面紧挨着 非/无/未 的命中不发。两条性质都成立，且互不牺牲。

    ⇒ 断言必须**成对**，缺一条都会让某个实现蒙混过关：

        只要「非监督学习不桥接」        ⇒ 删词也能过（丢掉 101 篇）
        只要「监督学习仍桥接」          ⇒ 加守卫也能过（但反转没修）
        两条都在                        ⇒ 必须既留词又加守卫

    下面的正控/负控就是这两条。
    """
    # 负控：否定句式一条检索式都不许发（这条同时是 arXiv 闸门的要求）
    from skills.research.arxiv_search import _rewrite_zh_to_en
    for q in ("是非监督学习的方法", "非监督学习"):
        assert _rewrite_zh_to_en(q) == ("", []), \
            "%r 产出了检索式：%r —— 用户说的是相反的概念" % (
                q, _rewrite_zh_to_en(q))
    # 同一条性质在**本地库**那条路上也要成立（两个扫描器各写一遍，最容易只修一处）
    assert _scan_bridge("非监督学习")[1] == [], \
        "本地库桥接仍把否定句当成检索式：%r" % (_scan_bridge("非监督学习")[1],)
    # 正控：正向的「监督学习」一条召回都不许丢
    assert "监督学习" in (_zh_en_terms() or {}), \
        "「监督学习」被从词表里删了 —— 正向查询会丢掉 101 篇真实召回"
    en, hits = _rewrite_zh_to_en("监督学习")
    assert hits == ["监督学习"] and "supervised" in en, \
        "正向的「监督学习」桥接坏了：%r / %r" % (en, hits)
    assert "半监督学习" in (_zh_en_terms() or {}), "无歧义的复合词可以进表"


# ── 5. 否定前缀守卫本身（通用机制，不只监督学习一例）─────────────

def test_守卫是通用的_不只对监督学习生效():
    """「非/无/未 + 词表词」一律不发，与是哪一条词无关。

    ⚠ 上一条只钉了「监督学习」一例，**那不够**：守卫若写成
    `if zh == "监督学习"` 的特判也能让它全绿。逐条量一遍词表才钉得住。
    """
    from skills.research.arxiv_search import _ZH_EN_TERMS, negation_precedes
    blocked = [zh for zh in _ZH_EN_TERMS
               if negation_precedes("非" + zh, 1)]
    assert len(blocked) == len(_ZH_EN_TERMS), \
        "只有 %d/%d 条被守卫认出来，守卫多半是对某几条特判的" % (
            len(blocked), len(_ZH_EN_TERMS))
    # 三种否定字都要认
    for p in ("非", "无", "未"):
        assert negation_precedes(p + "扩散模型", 1), \
            "否定字「%s」没被认出来" % p


def test_守卫只看紧挨着那一个字_不误伤别的词():
    """「非常训练」里「训练」前面是「常」——不误伤。"""
    from skills.research.arxiv_search import negation_precedes
    assert not negation_precedes("非常训练", 2), \
        "「非常训练」被当成「非」+「常训练」"
    assert not negation_precedes("训练", 0), "句首的词被当成被否定"


def test_不_刻意不在守卫集合里():
    """「不」在「不限于」「不只是」这类**非否定框架**里高频出现。

    把它放进守卫会误伤一大片（实测语料里「不」的出现频率远高于 非/无/未），
    那是拿确定的召回损失换一个不确定的修复 ⇒ 刻意不收。
    判据钉住这个取舍：有人日后手软把「不」加进去，本条立刻红。

    ⚠ 用例必须是「不**紧挨**着词」的那一形态。
      第一版写的是 `negation_precedes("不只是训练", 3)` —— 那个 3 指的是
      「只」的位置（不|只|是|训|练），「不」隔着一个字，**守卫压根没被触发**，
      于是「把守卫扩到『不』」的变异体照样全绿。是变异台把它抓出来的：
      `mut_negation_guard.py` 的 M5 判「没被抓住（判据没牙）」。
    """
    from skills.research.arxiv_search import negation_precedes
    # 「不训练」：不 在 0，训练 在 1 ⇒ 紧挨着，守卫真的会被问到
    assert not negation_precedes("不训练", 1), \
        "「不」被收进守卫了 —— 「不训练」这类会丢掉训练相关的召回"
    from indexer.search import _scan_bridge
    assert "训练" in _scan_bridge("不训练")[1], \
        "「不训练」里的「训练」被误挡"
    # 顺带钉住「只看紧挨的那一个字」：这里的「不」隔着一个「只」，不该算
    assert not negation_precedes("不只是训练", 3), \
        "隔了一个字的「不」被当成立即否定"


# ── 6. 降级：词表拿不到就退回原查询 ─────────────────────────────

def test_词表取不到时_退化成原查询而不是抛异常(monkeypatch):
    """skills 包缺失不该让整个检索模块炸掉。"""
    import indexer.search as S
    monkeypatch.setattr(S, "_zh_en_terms", lambda: None)
    q = "注意力机制"
    assert S._fts_query_bridged(q)[0] == S._fts_query(q)
    assert S.rewrite_zh_terms(q) == ""


def test_skills_包真的导入不了时_取词表返回空而不是抛异常(monkeypatch):
    """上一条是**替换整个函数**，压根走不到 `_zh_en_terms` 的 except。

    把 `sys.modules['skills.research.arxiv_search']` 置成 None 再 import，
    Python 会抛 ImportError —— 这才真的踩到那句 except。
    （只测「函数返回 None 时怎么办」和「导入失败时怎么办」是两件事。）
    """
    import sys

    import indexer.search as S
    monkeypatch.setitem(sys.modules, "skills.research.arxiv_search", None)
    assert S._zh_en_terms() is None, "skills 不可用时应当安静地返回 None"
    # 桥接随之退化成「没有桥接」，而不是把整个检索打挂
    q = "注意力机制"
    assert S._fts_query_bridged(q)[0] == S._fts_query(q)


# ── 6. 改写辅助函数的性质 ───────────────────────────────────────

def test_英文支路是纯英文_中文由原支路负责():
    """`rewrite_zh_terms` **按设计**剥掉中文残留，不是漏掉了。

    剥的理由：`_fts_query` 会把残留中文按逐字短语处理，于是
    「注意力机制的效果如何」会产出

        "attention" OR "mechanism" OR "效 果 如 何"

    那个 `效 果 如 何` 是纯噪音 —— 原支路已经逐字覆盖了这几个字。
    剥干净之后英文支路是纯英文词，两支各管一段，不重叠。
    """
    en = rewrite_zh_terms("注意力机制的效果如何")
    assert en == "attention mechanism"
    assert not re.search(r"[一-鿿]", en), "英文支路还混着中文碎片：%r" % en

    # 关键：原查询那一支**逐位保留**（含它的逐字短语）
    base = _fts_query("注意力机制的效果如何")
    expr, _ = _fts_query_bridged("注意力机制的效果如何")
    assert expr.startswith("(" + base), \
        "原支路没被原样保留下来：%r 不以 (%r 开头" % (expr, base)
    # 中文逐字短语确实还在（`_fts_query` 把连续中文当一个 run，
    # 所以这里是「注 意 力 机 制 的 效 果 如 何」而不是逐词切开的）
    assert "注 意 力 机 制" in expr, "原支路的逐字短语不见了 —— 中文命中被牺牲了"


def test_空输入不炸():
    assert rewrite_zh_terms("") == ""
    assert rewrite_zh_terms(None) == ""
    assert _fts_query_bridged("")[0] == _fts_query("")


def test_放宽路也要接桥接():
    """只给高精度那一路加桥接是不够的。

    放宽路有独立的噪音门控，英文支路的词在那条路上照样可能被当成
    「泛用词」丢掉 —— 那样桥接在高精度路有用、放松路没白做。
    """
    en = rewrite_zh_terms("图神经网络")
    assert en == "graph neural network"
    relaxed = _fts_query_relaxed(en, _count=lambda e: 0)
    assert relaxed, "英文改写串在放宽路上构造不出表达式"


# ── 7. 放宽路的英文支路必须按**短语**（2026-10-02 端到端打出来的）──
#
# 下面这条不是设计洁癖，是端到端 A/B 实测出来的：
#   第一版把整个英文改写串丢进 `_fts_query_relaxed`，它按**单词**加前缀：
#       "large" * OR "language" * OR "model" *
#   真实库命中 22442/51958 块 = **43.2%**。而噪音门控是按**占比 7.2%**
#   放行的 —— 门控当初是为中文泛用词标定的，英文常用词**占比低、绝对量巨大**，
#   正好从门控的缝里穿了过去。
#   端到端后果：查「大语言模型」首位返回 "The Open-Strategy Dictator Game"
#   （博弈论论文），查「注意力机制」首位是 BucketKD，都不相关。

def test_英文支路在放宽路是短语_不是单词前缀():
    phrases, hits = _scan_bridge("大语言模型")
    assert phrases == ['"large language model"'], \
        "放宽路要按术语短语走，实际拿到 %r" % phrases
    assert hits == ["大语言模型"]

    # 对照组：**不能**靠 `_fts_query_relaxed` 来做这件事。
    # 它对拉丁词逐词加前缀，会把 `"large language model" *` 拆回
    #   "large" * OR "language" * OR "model" *
    # 这就是第二版修法无效的原因 —— 断言写在这儿，免得以后有人
    # 「顺手」又改回调用它。
    split = _fts_query_relaxed(phrases[0] + " *", _count=lambda e: 0)
    assert '"large" *' in split, \
        "对照组假设变了：_fts_query_relaxed 似乎已经不拆短语了，请重新评估"
    # 真正用的是自己拼的短语前缀
    direct = " OR ".join(p + " *" for p in phrases)
    assert direct == '"large language model" *'
    assert '"large" *' not in direct


def test_放宽路代码必须走短语而非整串():
    """结构守卫：`_fts_relaxed` 迭代的是短语列表，不是整串改写。

    上面那条验的是构件，验不到「`_fts_relaxed` 真的用了它」。
    这一条盯住接线点 —— 变异验证时改这一行会红。
    """
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "indexer" / "search.py").read_text(
        encoding="utf-8")
    body = src.split("def _fts_relaxed", 1)[1].split("\n    def ", 1)[0]
    assert "_bridged_en_phrases" in body, \
        "_fts_relaxed 不再按短语接桥接 —— 英文支路会退化成单词前缀"
    assert "rewrite_zh_terms(query)" not in body, \
        "_fts_relaxed 又把整串英文改写丢进放宽路了"
    assert "_fts_query_relaxed(phrase" not in body and            "_fts_query_relaxed(p + " not in body, \
        "_fts_relaxed 又把英文短语喂给 _fts_query_relaxed —— 它会拆回单词前缀"
