"""检索读路径（G-006 补全）：混合检索 = 向量余弦 + FTS5 全文，RRF 融合。

用法：
    from indexer.search import PaperRetriever
    r = PaperRetriever()
    hits = r.retrieve("注意力机制", top_k=5)
    # → [{"chunk_id", "paper_id", "title", "text", "section", "score", "source"}]
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import struct
import sys
from pathlib import Path
from urllib.parse import urlparse
from typing import (Any, Dict, Iterable, List, Optional, Sequence, Tuple,
                    Union)

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.pull_state import current_db_path  # noqa: E402
from core.sections import (  # noqa: E402
    REFERENCE_SECTION_LIKE,
    is_reference_section,
    reference_section_like_sql,
)
# ⚠⚠ 2026-10-20 加：内容侧的「纯引文块」判据。
#   ⚖ **同一把尺子**（`core/chunk_quality.py`）⇒ 面板腿
#     （`app/backend/library.py` 的 `assistant_cite` UDF）与聊天腿不分家。
# ⚠⚠ 2026-10-21 加：聊天腿自己的「没有可引正文」闸门（`is_unquotable`）
#   ＋ 展示前**剥掉抽取器留下的 C0 标记**（`strip_extraction_marks`）。
#   ⚖ D14 实测（真库 1,091,555 块）：那批带 `\x00` 标记的块里，
#     **401/407（98.5%）剥掉标记后是正常散文** ⇒ 「见标记就判不可读」是误杀。
from core.chunk_quality import (  # noqa: E402
    CITATION_PREFILTER_GLOB, is_unquotable, looks_like_pure_citation,
    strip_extraction_marks)
# ⚠ 2026-10-09：向量 blob 的**唯一**编解码入口（fp32/fp16 靠长度区分）。
#   放在 core/ 是因为本模块与 `scripts/papers/score_papers.py` 都已依赖 core，
#   而后者刻意**不**在模块级 import 本包（避免拉起整条检索栈）。
import core.embed_codec as _embed_codec  # noqa: E402
# ⚠⚠ 2026-10-20 加：`chunks_fts` 的**形状**助手。
#   external content 形状下 `SELECT COUNT(*) FROM chunks_fts` 数的是
#   **内容表**的行数（实测删掉一行内容后 3→2，而索引条目还在）
#   ⇒ 拿它当「索引大小」会得到一个**看起来正常但答非所问**的数。
#   ⇒ 「索引里有几条」一律走 `fts_index_count()`（问 `chunks_fts_docsize`）。
#   ⚠ `db.fts_shape` 只依赖标准库 ⇒ 这里顶层导入不会成环。
from db import existing_database_uri  # noqa: E402
from db.fts_shape import fts_index_count, fts_is_external  # noqa: E402

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def cjk_segment(text: str) -> str:
    """CJK 按字切分（插入空格），供 FTS5 unicode61 索引/查询中文。

    并入库与查询两侧必须用同一分段，否则短语匹配失效。
    """
    out = []
    for ch in text:
        if _CJK_RE.match(ch):
            out.append(" " + ch + " ")
        else:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


# 英文停用词（仅精确路用；relaxed 路由噪音门控兜住，见下）
#
# ⚠ 2026-10-03 加。实测本机 876 chunk 库的逐块命中数：
#
#     a    826 (94.3%)    the 821    and 830    of 721
#     for  737            with 660  is 581
#
# 精确路是**纯 OR**（`_fts_query`），一个 a 就能把整库捞回来 ——
# 搜 "a survey of transformers" 时，a/the/of 三块把 94% 的库顶到前面，
# 真正有区分度的 transformers 被埋掉。
#
# **为什么不复用通用 NLP 停用词表**：本库是论文摘要，`model` / `data` /
# `method` / `learning` / `network` / `result` / `analysis` 这些在通用语料里
# 算高频虚词，在论文里恰恰是有区分度的检索词。表里只收**功能词**。
#
# **为什么精确路要单独加**：relaxed 路的噪音门控已经会丢它们
# （阈值 `_noise_limit(876)` = 63，a 的 826 > 63 必然丢弃，而 transformer 的
# 23 < 63 保留）。实测确认两张路都加了，relaxed 侧是空操作。
_EN_STOPWORDS = frozenset("""
    a an the and or but nor so yet
    of in on at to for with by from as into onto upon over under about
    across through during within without against among between
    is are was were be been being am do does did doing done
    have has had having can could shall should will would may might must
    that this these those there here it its it's we our ours us you your
    they them their theirs he she his her him i me my mine
    if then than when while where which who whom whose what how why
    not no nor none any some all both each every other others another
    also more most less least very much many few several own same such
    only just even still yet again further furthermore moreover therefore
    however although though whereas since due per via using used use
    based upon whether either neither
""".split())


def _drop_en_stopwords(runs: List[str]) -> List[str]:
    """从词元序列里去掉英文停用词（中文词元一律保留）。

    保留了「**全被滤光就退回原查询**」：搜单个 `a` 时若返回空，
    用户看到的是「库里没有」，而事实是「这个词没有区分度」——
    前者是谎报，后者只是没帮上忙。这条保证本次改动**不会让任何
    查询变得比改之前更差**。
    """
    kept = [r for r in runs
            if _CJK_RE.match(r) or r.lower() not in _EN_STOPWORDS]
    return kept or list(runs)


def _query_runs(query: str) -> List[str]:
    """把查询拆成检索词元：去英文停用词后取前 8 个。

    ## 为什么要抽出来（2026-10-06）

    `zh_query_unsearchable` 要回答「这次 FTS 手里有没有拉丁词」，
    而它必须和 `_fts_query` 用**同一份**切法：正则、停用词表、`[:8]`
    窗口，三处任何一处不同步，界面就会对一句**实际搜得到**的中英混合
    查询说「没被检索」—— 那是**反方向**的谎报，比原来的谎报更难发现，
    因为它只在混合输入上出现，而混合输入在测试里最少见。

    ⇒ 一处切，两处问。改这里等于同时改检索与判别，这是有意的。
    """
    return _drop_en_stopwords(
        re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9_\-]+", str(query or "")))[:8]


def _fts_query(query: str) -> str:
    """构造 FTS5 查询：中文按字短语，拉丁词独立（去停用词），OR 连接。

    这是**高精度那一路**：中文逐字短语要求字字连续出现，所以
    「扩散模型可控生成」只有摘要里逐字写了全句才命中。
    召回不足由 _fts_query_relaxed 补（两路 RRF 融合）。
    """
    # ⚠⚠ 2026-10-03：`[:8]` 的截断**必须发生在去停用词之后**。
    #   原来先截断再去停用词，于是 8 个名额被 how / do / I / a / with
    #   这些壳子白白占掉，**真正要搜的词反被切在窗口外**：
    #
    #     "How do I fine-tune a large language model with reinforcement
    #      learning?"
    #     旧：前 8 个 = [How, do, I, fine-tune, a, large, language, model]
    #         → 去停用词后只剩 4 个，**reinforcement（原文第 10 个）整个丢了**
    #     新：先去停用词 → [fine-tune, large, language, model,
    #                      reinforcement, learning] → 截到 8 ⇒ 6 个全留
    #
    #   真库实测那条问句放宽命中 48063 块（只打 reinforcement 是 6165 块），
    #   差的 7 倍里相当一部分是 fine-tune / large / model 这类泛用词在凑数。
    #   把意图词放回窗口是**纯增益**：上限仍是 8，表达式不会变长。
    runs = _query_runs(query)
    parts = []
    for run in runs:
        if _CJK_RE.match(run):
            parts.append('"' + " ".join(run) + '"')     # 逐字短语
        else:
            parts.append('"' + run + '"')
    return " OR ".join(parts)


def _fts_query_phrase(query: str) -> str:
    """把**全拉丁查询**整串变成一个短语；不适用时返回 `""`（调用方保持原口径）。

    ## 要修的实测问题（真实库 837 篇，同一端点 `/api/papers?q=`）

        查询                  `_fts_query` 的形态            命中论文
        graph neural network  "graph" OR "neural" OR ...      796
        attention mechanism   "attention" OR "mechanism"      689
        dense retrieval       "dense" OR "retrieval"          464
        large language model  "large" OR "language" OR ...    836
        BM25                  "BM25"                           13

    689~836 是「**含 attention 这个词**的论文」，不是「讲注意力机制的论文」——
    几乎等于把整库捞回来。`library.py` 把这条路标成 `mode="exact"` 呈现给
    用户，界面**一个字都不显示**。

    同一个术语换个语言写法，命中数差 18 倍（这是「不对称」的另一半）：

        注意力机制   ("注 意 力 机 制") OR ("attention mechanism")   38
        attention mechanism   "attention" OR "mechanism"           689

    `_fts_query_bridged` 的 docstring 里早就写着这个数（689 vs 38）并说
    「用词级 OR 去喂一个叫『精确』的入口，是拿召回换了一个没人要的假精确」——
    但那条结论只应用到了**中文支路**。用户直接打英文时走的是 `_fts_query`，
    仍然是词级 OR。同一个概念因为打字语言不同给出 18 倍的结果集。

    短语优先之后两边**逐位相同**（实测 38 = 38、33 = 33）。

    ## 三个不适用的情况，返回 `""`

    1. **含中日韩字符**。`chunks_fts` 的 `unicode61` **写入侧不分词**
       （只有 `papers_fts` 用 `cjk_segment`），连续汉字是一个 token，
       跨中英的短语必然打不中。更要紧的是：只抽拉丁词拼短语会把
       用户的中文限定**悄悄丢掉**（`graph neural 神经网络` → `"graph neural"`），
       那是拿用户的意图换召回。宁可退回 OR 并**如实标出来**。
    2. **去停用词后不足 2 词**。`BM25` / `transformer` / `self-attention`
       本来就是单词，`"BM25"` 就是它最紧的形态，拼短语等于把自己改成空串。
    3. **无拉丁词**（纯中文查询）。

    ## 词序按用户原样保留

    不排序。查 `network neural graph` 拼出来就是这三个词的顺序，
    打不中就说明库里没有这个顺序的写法 —— 排序等于替用户改写查询，
    那是另一种「悄悄替你做了一件事」。
    """
    if _CJK_RE.search(query):
        return ""                       # 含汉字 → 不给（理由见 docstring 第 1 条）
    runs = _drop_en_stopwords(re.findall(r"[A-Za-z0-9_\-]+", query))[:8]
    if len(runs) < 2:
        return ""                       # 单词/无词 → 不给（第 2 条）
    return '"%s"' % " ".join(runs)


def is_word_level_or(expr: str) -> bool:
    """这条 FTS 表达式是不是**词级 OR**（`"a" OR "b"`）而不是短语 OR。

    ## 为什么必须有这个判断

    「要不要说『这批是 OR 口径的』」不能靠数 OR 的个数，也不能靠看
    表达式里有没有 `OR` —— 中英桥接那条路的**两片都是短语**：

        注意力机制 → ("注 意 力 机 制") OR ("attention mechanism")   38 篇

    它有 OR，但两个操作数都是短语，精度没丢。标成「OR 口径」是**冤判**，
    而冤判的代价是训练用户忽略这个标记 —— 一旦标记会撒谎，它就没有价值了。

    正确的规则是**逐个操作数看引号里有没有空格**：

        "attention" OR "mechanism"        松（词级）→ 是 OR 口径
        "注 意 力 机 制"                   紧（逐字短语）→ 不是
        "BM25"                            单词，且只有一个操作数 → 不是
        "图 神 经 网 络"                   紧 → 不是

    ⚠ 关于下面那句「剥括号」：**实测它在所有合法输入上都是 no-op**。
      变异实测（把 `.replace("(", " ").replace(")", " ")` 去掉）**判据一条都不红**，
      因为合法表达式里 `" OR "` 的切分点本来就落在括号外侧的空格上。
      穷举 3900 条结构良好的表达式 + 结构化 fuzz 20 万条（引号与括号都配对、
      操作数只有引号词与分组两种），两个版本**零不一致**。
      ⇒ 保留它是为了让「按顶层析取切分」这件事在结构上成立
      （万一将来加 AND/NEAR 分支，不至于切在组里面），
      **不是**因为它现在在防什么 bug。原 docstring 写的是
      「不剥括号会漏判成 False」—— **那句话是错的，已删**。
    """
    if not expr:
        return False
    flat = expr.replace("(", " ").replace(")", " ")
    frags = [f for f in flat.split(" OR ") if f.strip()]
    if len(frags) < 2:
        return False                     # 没有析取 → 单个操作数，不是 OR 口径
    for frag in frags:
        for term in re.findall(r'"([^"]*)"', frag):
            if " " not in term.strip():
                return True              # 有一个操作数是单词 → 词级 OR
    return False                         # 每个操作数都是短语 → 精确


# ══════════════════════════════════════════════════════════════
# 中→英桥接：本地库检索的第二条支路
# ══════════════════════════════════════════════════════════════
#
# ## 要解决的实测问题
#
# 真实库 837 篇，标题/摘要/正文**几乎全是英文**；用户用**中文**提问。
# 直接调生产 `_fts_query` / `_fts_query_relaxed` 在真库上量到的命中论文数：
#
#     查询(中文)          命中    对照(英文)              命中     差距
#     注意力机制              5    attention mechanism        689    138×
#     图神经网络              4    graph neural network        796    199×
#     检索增强生成            3    retrieval augmented        665    222×
#     强化学习              385    —                          —
#     大语言模型             96    —                          —
#
# 规律很干净：**库里只有英文写法的术语，中文提问几乎打不中**；
# 恰好有中文摘要写法的词（强化学习/大语言模型）才能中。
# 含中文字符的 chunk 只有 850/51958 = 1.6% —— 中文提问是在 1.6% 的
# 语料里刨食，98.4% 的英文正文它看不见。
#
# ## 为什么复用 arXiv 那张表
#
# 联网检索这条路**早就有**中→英桥接：`skills/research/arxiv_search.py` 的
# `_rewrite_zh_to_en` + `_ZH_EN_TERMS`（**149 条** · 2026-10-18 实测）。
# 复制一份到 indexer 是典型的双份漂移源，所以这里惰性引用同一个符号，不复制。
#
# ⚠⚠⚠ 原文这里写的是「85 条」，**已过期 64 条**（2026-10-18 实测 149）。
#   ⛔ **别再照抄这个数**：这张表一直在长（`ff2700b0` 一笔就加了 10 条），
#   ⚖ 任何写死的条数都会在下一笔加词时再次过期，而**没有任何东西会因此变红**。
#   ⚖ 真要用就现量：`len(_ZH_EN_TERMS)`。
#
# 依赖方向不优雅（低层 indexer 引用高层 skills）是明知故犯：
# 词表只有一个来源比「层次漂亮」重要，而惰性 import 让它不拖慢启动
# 也不用在模块加载期建立硬依赖。skills 不可用时降级成原查询 ——
# 这符合项目「所有新功能必须考虑降级」的硬约束。
#
# ## 三条设计红线
#
# 1. **原查询那一支必须留着**。只替换不合并的话，词表翻错一次
#    用户就从「搜得到」变成「搜不到」，而我们没有任何手段知道翻错了。
#    合并（OR）让改写只有增益、没有减益。
# 2. **不改逐条标注语义**。`_matched_exactly` 继续用**原查询**判定
#    「逐字精确命中」：英文支路命中的块确实不是中文逐字命中，
#    标成「≈已放宽」才是诚实的。桥接只加在**取回**路径。
#
#    ⚠ 2026-10-03 修正这条红线的**边界**（原措辞把 `_exact_match_facts`
#    也算在内，那是错的）：`_exact_match_facts` 量的是**门控计数**，
#    职责是「这次检索覆盖了库里多大比例」，
#    它**必须**与实际取回用同一个表达式，否则门控在量另一条查询 ——
#    实测中文查询因此对 diffuse 保护完全免疫（「强化学习」实际覆盖 11.5%，
#    未桥接口径只测到 385 块 = 0.7%，永远不触发）。
#    两条职责不同：**门控用桥接后的，逐条标签用原查询**。
# 3. **纯词表，零 LLM**。本机没装 ollama，LLM 改写现在跑不通；
#    词表方案不依赖任何外部服务，天然满足降级约束。

def _zh_en_terms() -> Optional[Dict[str, str]]:
    """取中英术语表；拿不到就返回 None（调用方退回原查询）。

    惰性 import + try/except：skills 包缺失、或这张表将来改名，
    都不该让整个检索模块炸掉 —— 退化到「没有桥接」即可。
    """
    try:
        from skills.research.arxiv_search import _ZH_EN_TERMS
        return _ZH_EN_TERMS
    except Exception:      # noqa: BLE001 —— 任何导入问题都只降级，不外抛
        return None


def _negation_precedes(text: str, pos: int) -> bool:
    """这个位置的词元前面是不是挨着一个否定字（见 skills 侧的定义与取舍）。

    惰性 import + 兜底：skills 拿不到时**退化成没有守卫**（返回 False），
    也就是回到改动前的行为 —— 而不是把整个检索打成故障。
    与 `_zh_en_terms` 同一套降级纪律。
    """
    try:
        from skills.research.arxiv_search import negation_precedes
    except Exception:      # noqa: BLE001
        return False
    return bool(negation_precedes(text, pos))


def _rewrite_with_hits(query: str) -> Tuple[str, List[str]]:
    """只做术语替换，返回 (英文串, 真正被替换掉的中文词)。

    沿用 arxiv 那条路的「长词优先」顺序，否则「图神经网络」会先被
    「神经网络」吃掉一半。

    第二个返回值是**实际替换**的词，不是「在原串里出现过」的词 ——
    「图神经网络怎么实现的」只该报「图神经网络」，把「神经网络」
    也报上去是在声称一次没有发生的替换。
    """
    terms = _zh_en_terms() or {}
    if not query:
        return "", []
    out = str(query)
    hits: List[str] = []
    for zh in sorted(terms, key=len, reverse=True):
        if zh in out:
            out = out.replace(zh, " %s " % terms[zh])
            hits.append(zh)
    return " ".join(out.split()), hits


def rewrite_zh_terms(query: str) -> str:
    """把中文术语换成英文，**并剥掉剩余中文**。

    为什么要剥：`_fts_query` 会把残留中文按逐字短语处理，于是
    「图神经网络怎么实现的」会产出

        ("graph" OR "neural" OR "network" OR "怎 么 实 现 的")

    那个 `怎 么 实 现 的` 是纯噪音 —— 原支路已经逐字覆盖了这几个字，
    英文支路再放一遍只是让表达式变长、排序变糊。

    剥干净之后英文支路是纯英文词，原支路管中文，两支不重叠。
    """
    en, _ = _rewrite_with_hits(query)
    return re.sub(r"[^A-Za-z0-9_\- ]+", " ", en).strip()


def _scan_bridge(query: str) -> Tuple[List[str], List[str]]:
    """扫一遍查询，返回 (英文短语列表, 真正被替换的中文词列表)。

    精确路（`_fts_query_bridged`）与放宽路（`_fts_relaxed`）共用这一份 ——
    两条路若各自造一遍英文支路，迟早漂移成两套语义。

    ## 「长词命中即消费」

    ⚠ 2026-10-02 实测踩到的：不消费的话，「图神经网络」里还有
      「神经网络」，两条都会发出去，于是英文支路变成
          "graph neural network" OR "neural network"
      实测命中 **237 篇**（而短语 "graph neural network" 只有 33 篇）
      —— 用户问的是图神经网络，返回的却是一堆普通神经网络论文。
      同病还有「预训练/训练」「大语言模型/语言模型」。

      而单发一条并不能救：「图神经网络」整条命中后，「神经网络」
      在原串里已经被消费掉了，再发它就是纯粹的噪声。

    返回的英文短语**已带引号**（`'"graph neural network"'`），
    两路都按短语用，不要再各自加引号。
    """
    terms = _zh_en_terms() or {}
    q = str(query or "")
    if not q or not terms:
        return [], []
    consumed = [False] * len(q)
    phrases: List[str] = []
    hits: List[str] = []
    for zh in sorted(terms, key=len, reverse=True):
        fired = False
        pos = 0
        while True:
            i = q.find(zh, pos)
            if i < 0:
                break
            if (not any(consumed[i:i + len(zh)])      # 这一处还没被更长的词吃掉
                    and not _negation_precedes(q, i)): # 前面是非/无/未 ⇒ 不发
                for k in range(i, i + len(zh)):
                    consumed[k] = True
                fired = True
            pos = i + 1
        if not fired:
            continue
        hits.append(zh)
        phrase = '"%s"' % terms[zh]
        if phrase not in phrases:     # 多个中文词译成同一个英文时去重
            phrases.append(phrase)
    return phrases, hits


def _bridged_en_phrases(query: str) -> List[str]:
    return _scan_bridge(query)[0]


def _bridge_note(query: str) -> Optional[str]:
    return "、".join(_scan_bridge(query)[1]) or None


def zh_query_unsearchable(query: str) -> bool:
    """这条 FTS 查询里**一个拉丁词都没有**，只有逐字短语。

    成立条件三条同时满足：查询含汉字、术语表**一个词都没桥接上**、
    按 `_fts_query` 的切法切完之后**没有任何拉丁词元**。

    ## 它**不等于**「这次不会有结果」

    ⚠ 实测反例（真实库 786 篇 / 46881 块）：

        超参数是怎么搜的   全汉字、桥接为空 ⇒ 本函数 True
                        而 `/api/papers` 实测 total = 5
        超参数             同上，total = 5

    因为库里**确实有中文块**（抽样 20000 条中 3.94% 含汉字），
    逐字短语碰上「超参数」这种短词就可能命中。

    ⇒ 调用方**必须**再拿 `total == 0` 做合取，两者都成立才谈得上
    「这次没搜到不是因为库里有却没有」。

    ## 为什么值得单独算一个信号（2026-10-06 实测）

    31 句真实的科研中文问句（`.cache/probe/measure_zh_unbridged.py`，
    口径 = 打产品真路径 `/api/papers`）：

        桥接为空              22 / 31 (71%)
        0 命中                20 / 31 (65%)
        桥接为空 且 0 命中     20 / 31 (65%)

    也就是说**近三分之二的中文提问根本没能被检索**，而界面上它们与
    「库里真的没有这篇论文」长得一模一样（`emptyStateKind` 判成
    `no-results`，标题「没搜到」）。

    ## 中文在这个库里到底怎么被搜（机制，别再写错）

    `chunks_fts` 的 tokenizer 是 `unicode61`，**写入侧不分词**；
    分字发生在**查询侧**：`_fts_query` 把每个汉字用空格隔开再整体加引号，
    于是

        怎么复现这个结果  →  "怎 么 复 现 这 个 结 果"

    含义是「这 8 个字必须**连续**出现在同一块里」。库里是英文论文，
    整句中文原样出现的概率约等于 0。

    ⚠ 界面 copy 曾写「中文按字分段」——**这句本身是对的**
      （实测 `"超 参 数"` 命中 5 块、单字 `超` 命中 164 块，
      而不插空格的 `"超参数"` 命中 0 块）。
      漏掉的是**后果**：它没告诉用户「分段之后要求整串连续」，
      于是配套建议「换个说法再试」对纯中文**必然无效** ——
      怎么改都是同一个逐字短语。
    """
    q = str(query or "")
    if not _CJK_RE.search(q):
        return False                      # 纯英文：FTS 本来就能搜
    if _scan_bridge(q)[1]:
        return False                      # 桥上了（见 _scan_bridge 的「长词命中即消费」）
    return not any(not _CJK_RE.match(r) for r in _query_runs(q))


def _fts_query_bridged(query: str) -> Tuple[str, Optional[str]]:
    """构造带中→英支路的 FTS 查询，返回 (表达式, 改写说明或 None)。

    ## 为什么英文支路用**短语**而不是词级 OR

    实测（真实库 837 篇，同一术语两种写法命中论文数）：

        术语            词级 OR      短语
        注意力机制          689        38
        图神经网络          796        33
        深度学习            816       140
        大语言模型          836       283

    词级 OR 的 689~836 是「**含 attention 这个词**的论文」，
    不是「讲注意力机制的论文」—— 几乎等于把整库捞回来。
    而这一路的函数名叫 `_fts_exact`，`library.py` 那边还把它
    标成 `mode="exact"` 呈现给用户。用词级 OR 去喂一个叫「精确」
    的入口，是拿召回换了一个没人要的假精确。

    短语与中文支路的「逐字短语」是对称的：查「注意力机制」就要求
    论文里真的出现 attention mechanism 这个词组。

    ## 每个术语各出一个短语

    不是一个长句短语：查「大模型推理加速」若要求
    "large language model inference acceleration" 整串相邻，
    命中率会掉到 0。按术语拆开、各出一个短语、彼此 OR，
    既保精度又保召回。

    说明字符串会一路传到接口响应里（对齐联网检索那条路的
    `query_rewritten_from`），让用户看得见自己的中文被改成了什么。
    """
    base = _fts_query(query)
    parts = _bridged_en_phrases(query)
    if not parts:
        return base, None
    return "(%s) OR (%s)" % (base, " OR ".join(parts)), _bridge_note(query)


def _add_word_level_branch(base: str, phrases: List[str]) -> str:
    r"""给桥接表达式补一条**词级**支路：`… OR ("a" OR "b")`。

    ## 为什么要抽出来（而不是让两处各写一遍）

    `_fts_query_meta_bridged`（标题/摘要腿）与 `_fts_query_body_bridged`
    （正文腿）需要**完全相同**的那条词级支路 —— 只要形状差一个括号，
    两条腿的召回就会悄悄分家，而症状是「同一个词从标题找得到、
    从正文找不到」，排查时看不出是这里。
    ⇒ 一处构造，两处调用。

    ## 它不动中文那一半

    英文查询时 `_scan_bridge` 返回空 `phrases` ⇒ 直接原样返回
    ⇒ **英文路径逐字节不变**（判据 `tests/indexer/test_section_scope_sql.py`
    之外还有 `tests/e1` 钉着英文那串 SQL 与参数）。

    ## 复数支路：只在这一层发，且**只在这里发**（2026-10-05 实测）

    真库 51955 块：

        experiment   1150 块    experiments   **3764 块**（3.3 倍）
        hallucination 235 块    hallucinations   138 块
        graph neural network  57 块   graph neural networks  84 块

    论文正文写的就是 `experiments`，词表里存的是单数 ⇒ 漏掉它是纯损失。
    而且这一族（译成一个 token 的 `experiment` / `pre-training` /
    `multimodal` …）**本来兜底完全失效**（`[A-Za-z0-9\-]+` 把连字符
    整体当一个词，抽不出子词 ⇒ 支路为空 ⇒ `_fts_exact` 第二级
    `body_q == fts_q` 根本不发），实测作用域口径下 6 个术语二级 == 一级。
    复数是这一族里唯一一个**零风险**的补法：不改分支宽度语义。

    ⚠⚠⚠ **为什么不加进第一级**（`docs/experiments/llm-exp-method.md` 1.D）：
      第一级是「精确那一档」，`_exact_match_facts` 的 diffuse 门控量的
      就是它。而 OR 查询里 BM25 rank 由**词频**决定 ⇒ 一条更宽的支路
      进第一级，就可能把逐字短语命中挤出前 N ——
      那正是两级设计要防的事（`test_门控与取回必须用同一条表达式`
      里那两次实测打脸就是它）。而本函数只被 `_fts_query_body_bridged`
      与 `_fts_query_meta_bridged` 调，两者都是**第二级**。
      判据成对：`test_第一级不得带复数` + `test_兜底支路必须带复数`。
    """
    if not phrases:
        return base
    # ⚠ 必须剔掉 `base` 里**已经有的**那个词，否则同一个词会出现两次：
    #   「消融实验结果如何」译成 `experiment`（本身只有一个词），
    #   补出来的词级支路就是 `… OR ("experiment") OR ("experiment")`。
    #   OR 幂等所以不会错，但注释里写过「再放一遍只是让表达式变长、
    #   排序变糊」—— 而这条腿是按 `rank` 排的，表达式越长名次越糊。
    already = set(re.findall(r'"([^"]+)"', base))
    words: List[str] = []
    for ph in phrases:
        for w in re.findall(r"[A-Za-z0-9\-]+", ph.strip('"')):
            if w in already:
                continue
            tok = '"%s"' % w
            if tok not in words:
                words.append(tok)
    tail = " OR ".join(words)
    # ── 复数支路（短语级，不是词级）──
    # ⚠ 只在**末段**加 `s`，不整串加：`graph neural network` 的
    #   `graph neural networks` 实测 84 块（合理）。
    # ⚠ 不处理不规则复数（analysis→analyses）—— 那是词表该做的事，
    #   在这里硬编码一张不规则表等于把一张维护不起的表塞进检索热路径。
    #
    # ⚠⚠⚠ 去重要查 **`tok`（复数自己）**，不能查 `bare`（单数）。
    #   第一版写的是 `if bare in already: continue` ——
    #   而 `already` 装的是 base 里已有的**单数**（`"experiment"` 就在里面），
    #   于是**每一个**桥接短语的复数都被自己的单数挡掉，
    #   实测 L2 与 L1 逐字节相同，等于这段是死代码。
    #   ⇒ 判据 `test_兜底支路必须带复数` 立刻抓住（它要求 L2 必须含复数）。
    plurals: List[str] = []
    for ph in phrases:
        bare = ph.strip('"')
        if not bare or bare.endswith("s"):
            continue
        tok = '"%ss"' % bare
        if tok in already or tok in plurals:
            continue
        plurals.append(tok)
    # ⚠⚠ 复数**单独成组**，不并进词级那个组。
    #   并进去的话 `注意力机制` 会从
    #       … OR ("attention" OR "mechanism")
    #   变成
    #       … OR ("attention" OR "mechanism" OR "attention mechanisms")
    #   而 `test_中文查询必须多出词级支路` 钉的正是**那个组**。
    #   两件事其实语义等价（FTS5 里括号只是分组），
    #   但让复数独立成组就不用动那条判据 ——
    #   **为了让自己的改动通过而放宽既有判据，是这条纪律最典型的破口。**
    #   实测分开后那条判据逐字不变地继续绿。
    groups = [g for g in (tail, " OR ".join(plurals)) if g]
    if not groups:
        return base
    return base + "".join(" OR (%s)" % g for g in groups)


def _fts_query_body_bridged(query: str) -> Tuple[str, Optional[str]]:
    """**正文腿专用**的桥接表达式：比 `_fts_query_bridged` 多一个词级支路。

    ## 为什么正文腿也要放宽（2026-10-04 实测，用户拍板）

    标题腿的这个不对称 2026-10-03 就修了，正文腿一直没动，
    于是**同一个概念因为打字语言不同，正文腿给出 18 倍差距的结果集**：

        中文「注意力机制」 → ("注 意 力 机 制") OR ("attention mechanism")
        英文 attention mechanism → "attention" OR "mechanism"

    真实入口实测（`retrieve_sources_detailed`，10 篇中位数规模论文，
    逐篇带作用域问一次）：

        问句              中文结果       同篇英文对照
        注意力机制          ⚠降级 ×10      正常 ×9
        实验设置            正常 ×6       正常 ×8

    ⚠「注意力机制」是**在 115 条中英词表里的**，桥接也确实命中了，
      仍然 10/10 降级 —— 缺的不是词表，是这条支路的形状。

    ## 修法与标题腿同形：加词级支路，**短语那一半留着**

    留着短语不是为了「精确」，而是为了**排序**：短语命中的块在
    `ORDER BY rank` 里更靠前。集合上它 ⊆ 词级支路，OR 之后
    与英文对照**逐项相同** —— 拿到的候选批次一样，强的排前面。

    ## 为什么不改 `_fts_query_bridged` 本身

    `app/backend/library.py` 两处标着 `mode="exact"` 的**精确入口**依赖
    短语形态，`_fts_query_bridged` 的 docstring 里 689 vs 38 那组数
    就是为它准备的。改成词级 OR 会把那个入口变成高召回低精度。
    ⇒ 精确入口保持不变，只有**聊天/取回**这条路走 body 版本。
    """
    base, note = _fts_query_bridged(query)
    phrases, _hits = _scan_bridge(query)
    return _add_word_level_branch(base, phrases), note


def _fts_query_meta_bridged(query: str) -> Tuple[str, Optional[str]]:
    """**标题/摘要腿专用**的桥接表达式：比 `_fts_query_bridged` 多一个词级支路。

    ## 为什么只有这一条腿要放宽（2026-10-03 实测）

    同一个概念，中英两种写法走的是**两种形状不同**的表达式：

        中文「注意力机制」        → ("注 意 力 机 制") OR ("attention mechanism")
        英文 attention mechanism → "attention" OR "mechanism"

    英文支路一个是**短语**、一个是**析取**。短语要求这几个词**连续出现**，
    于是《Attention Is All You Need》的标题里没有相邻的
    `attention mechanism`（是 Attention / Is / All / You / Need），
    那篇论文被中文支路**直接排除**。
    同理「扩散模型」→`"diffusion model"` 排除掉
    《Denoising Diffusion Probabilistic Models》。

    真库实测（标题腿已重建，837 篇），6 组中英对照：

        top-1 中英一致   1 / 6      ← 修之前

    用户是中文提问，而这一腿决定**最先看到哪篇论文**。同一个概念因为
    打字语言不同而给出不同答案，不是设计取舍，是桥接的副作用。

    ## 为什么不改 `_fts_query_bridged`（它有 5 处生产调用方）

    · `app/backend/library.py` 两处：标着 `mode="exact"` 的精确入口，
      docstring 里 689 vs 38 那组数字就是为它准备的，换词级 OR 是回退
    · `search.py:1266`：注释明写「★ 与 `_fts_exact` 同一个表达式」，
      那条不变式是为了让 diffuse 标签和实际取回量的是同一条查询

    ## 为什么标题腿放开词级是**可控**的

    689 篇那个数字量的是**正文**腿（`chunks_fts`，全文，几万字）。
    标题/摘要是**短文本**，「attention」出现在标题里的选择性远高于
    出现在全文里。实测标题腿加上词级支路后：

        查询              标题腿命中论文数        英文对照
        注意力机制                    5                   5
        图神经网络                   26                  26
        扩散模型                     40                  40
        大语言模型                   75                  75
        强化学习                    324                 324

    与英文对照**逐项相同** —— 也就是说这不是「拿精度换召回」，
    只是让中文问法拿到和英文问法**同一批**候选。
    短语支路仍然保留，BM25 仍然优先给标题命中的那篇。

    ## 留着的已知缺口

    「检索增强生成」在词表里译成 **连字符**形式
    `retrieval-augmented generation`，拆词后是
    `"retrieval-augmented" OR "generation"`，而英文对照拆出来是
    `"retrieval" OR "augmented" OR "generation"` ⇒ 这一组仍未追平
    （实测 top1 16 vs 30 篇）。那是词表里那一项的写法问题，
    改词表会波及 arXiv 检索那条路，不在这里动。
    """
    base, note = _fts_query_bridged(query)
    phrases, _hits = _scan_bridge(query)
    return _add_word_level_branch(base, phrases), note


# 噪音门控：命中数过高 ⇒ 判定为「泛用词」，整块丢出 OR 查询。
#
# ⚠ 2026-10-02 改成**库占比**，不再是单一绝对条数。
#   实测 837 chunk 中文摘要库的逐块命中数（标定依据）：
#       强 化 学 -> 385   反 馈 强 -> 1
#       模 型   -> 437   图 神 经 -> 4
#       生 成   -> 211   可 控   -> 24
#   换算成比例：泛用词 46% / 2.5%，专有词 2.9% / 0.1%。旧阈值 60 正好是
#   全库的 **7.2%** —— 它本来就是比例，写死成绝对条数之后与切块粒度强耦合。
#
#   为什么必须改（实测，.cache/probe/topk_amplify.py + noise_real_db.py）：
#   `chunk_by_section` 把「每篇块数」放大 3.7 倍（实测 6 篇库 3.0 → 11.0 块/篇），
#   同一个词的**逐块命中数**同比例上升，于是合法词越过阈值被丢：
#       词          改前命中   改后约   旧阈值 60
#       latency        29       107    ❌ 被丢
#       attention      41       151    ❌ 被丢
#       transformer    27        99    ❌ 被丢
#       embedding      21        77    ❌ 被丢
#   被丢的后果不是「结果少一点」：那个词整条从 OR 查询里消失，
#   若所有块都被丢则 `_fts_relaxed` 返回 []，查询直接**搜不到** ——
#   界面上看起来像「库里没有这篇」，是典型的假绿灯。
#   而「越多人导入 PDF 越糟」正好与本工具的用途相反。
#
#   现在阈值 = max(下界, 总块数 × 7.2%)，语义回到原标定的比例，
#   且对切块粒度的变化免疫。下界存在的理由：小库里占比会把阈值压到 0，
#   那样连「强化学习」这种该拦的词都拦不住。
_NOISE_CAPTURE = 60            # 下界（小库保护）
_NOISE_CAPTURE_RATIO = 0.072  # 原标定 60/837，卡在 2.9%(专有) 与 46%(泛用) 之间

# 🔴 徽章（`_label_noise_limit`）用的比例 —— **刻意与上面那个分开**（2026-10-18 解耦）
#
# ⚖⚠ **今天两者取值仍然相同，所以这次改动行为等价、结果一个都不会变。**
# ⚗ 解耦的目的**不是**改值，是让**以后**改徽章线时碰不到召回侧的丢弃门控：
#    `_NOISE_CAPTURE_RATIO` 一动，`_noise_limit`（块切分门控）就跟着动，
#    ⛔ 而那会连带改召回 —— 徽章要回答的是「这个词有没有筛选力」，
#    ⚖ 与「要不要把这个块表达式从 OR 里丢掉」**不是同一个问题**。
# ⚖ 下一张相关性金标量出来的线，两个常量会**各自**改，不再互相牵制。
_LABEL_NOISE_CAPTURE_RATIO = 0.072

# ── 一次查多少个 chunk_id（两处共用同一个上限） ──
#
# ⚠⚠ 2026-10-20 加。`chunks_fts` 的 `chunk_id` 是 **UNINDEXED** 列
#   ⇒ `AND chunk_id=?` 过滤不掉任何 posting ⇒ 判一条 = **全索引扫一次**
#   （真库 2.1 GB）。逐条判在生产形状（`retrieve(top_k=48)`）下是
#   **96 次全扫** ⇒ 实测检索整程 **18.850 s**。
#   ⇒ 改成一次 `AND chunk_id IN (...)` ⇒ **一次扫描**。
#
# ⚖ 2026-10-20 起这个常量**被两处共用**：
#   ① 精确判定的批量查询（`_matched_exactly_bulk`）
#   ② 参考段判定的候选级查询（`_reference_ids_among`）
#   （原名 `_EXACT_BATCH` 只描述了①，② 加进来后名字就窄了 ⇒ 改名。）
#
# ⚖ 这个上限只影响「一批要分几次查」，**不影响判定结果**：
#   同一批 id 分成几段查，与一次查完，命中集合完全一样。
#   取 500 是为了稳守 SQLite 的变量上限（老版本是 999；
#   实测 3.53 的 `IN` 列表能绑 32,766 个，但 `WHERE (… OR …)` 链深 1000 就炸）。
_SQL_ID_BATCH = 500

# ── `chunks_fts` 的 rowid 与 chunk_id 对齐的**库版本标记** ──
#
# ⚖⚠ `PRAGMA user_version >= _FTS_ALIGNED_VERSION` ⇒ 这个库的 `chunks_fts`
#   是**按 `rowid == chunk_id` 重建过**的 ⇒ 「按 rowid 过滤」是安全的。
#
# ⚖⚠⚠ **为什么必须有这个门控**（这不是「保险起见」）：
#   `AND rowid IN (...)` 的语义是「取 rowid 等于这些值的行」。
#   若 rowid 与 chunk_id **不是恒等映射** ⇒ 取回的是**别的块**
#   ⇒ 「精确命中」标签会挂到不该挂的块上
#   ⇒ **比慢 20 倍严重得多**（慢只是慢，错是骗人）。
#   ⚖ 真库现状（2026-10-20 实测）：1,091,555 行里只有 **80 行** rowid==chunk_id
#   ⇒ 未迁移的库上这条捷径**取回的是别人的块**。
#
# ⚖ 谁写这个标记：`scripts/papers/align_fts_rowids.py`（重建 + 校验通过后才写）。
# ⚖ 谁保证「迁移之后新写入的块仍然对齐」：**8 个写入路径**全部显式给 rowid
#   （`tests/indexer/test_fts_rowid_alignment.py` 钉住那 8 处）。
# ⚖ 测试夹具**不写**这个标记 ⇒ 走慢路 ⇒ **不假设**。
_FTS_ALIGNED_VERSION = 1


def _fts_rowid_aligned(conn) -> bool:
    """这个库的 `chunks_fts` 是否**按 rowid == chunk_id 建立**。

    ⚖ 读 `PRAGMA user_version`（≈免费）或 DDL（external content 形状下
      SQLite 保证 `rowid == chunks.id == chunk_id`）；均不满足时保守走慢路。
    ⚖ 判据：`tests/indexer/test_fts_rowid_alignment.py`。
    """
    try:
        if int(conn.execute("PRAGMA user_version").fetchone()[0]) >= _FTS_ALIGNED_VERSION:
            return True
    except (sqlite3.Error, TypeError, ValueError, IndexError):
        pass
    try:
        return fts_is_external(conn)
    except (sqlite3.Error, TypeError, ValueError):
        return False

# ── 标题/摘要腿（`papers_fts`）在 RRF 里的权重 ──
#
# 为什么不是 1.0：这一腿命中的块是该篇的**开头**（见 `_fts_meta`），
# 信息量不如「正文真讲了这件事」。权重 1.0 时它被正文腿完全压住 ——
# 真库实测 `attention mechanism` 的 top1 仍是 RING（检索内部化）而不是
# Attention Is All You Need，**这一腿等于没接**。
# 为什么不是更高：权重过大时，一个标题里蒙对一个词的论文会把
# 真正讲了这件事的段落挤下去 —— 那是拿精度换召回，本项目一直守
# 「精度低的词比查不到更坏」。
# 2.0 = 刚好能改变名次，但不压过正文。改这个数之前**先在真库上量**，
# 不要凭手感调。
_META_LEG_WEIGHT = 2.0


# ── 腿开关（2026-10-08，加给向量腿 recall 实验用）────────────────
#
# ## 为什么需要它
# `use_vector=False` 的语义是「**不要向量腿**」，得到的是 **FTS-only**，
# 而 `use_vector=True` 得到的是 hybrid。**「只靠向量腿能召回多少」
# 当前没有任何入口** —— 想量它就只能绕过产品路径直接调 `PaperRetriever`，
# 而那正是 `llm-exp-method.md` §7 陷阱 2 禁止的：
# 「指标必须落在用户走的那条路上，否则量的是没人用的路径」。
#
# ## 五条来源（⚠ 不是三条，漏一条实验结论就错）
#   `vector`      —— 余弦最近邻，进 RRF，权重 1.0
#   `fts`         —— `chunks_fts` 正文块，进 RRF，权重 1.0
#   `meta`        —— `papers_fts` 标题/摘要，进 RRF，权重 `_META_LEG_WEIGHT`
#   `meta_only`   —— 命中但**无正文块**的论文，⚠ **独立来源、不进 RRF**
#   `ref_section` —— 单篇作用域下「它引用了哪些工作」，不进 RRF（顶到最前）
#
# ⚠⚠ `meta_only` 曾是最容易漏的一条 —— ⚠⚠ **2026-10-20 实测更正：那 92.7% 是旧库快照。**
#   **旧**库（18,698 篇）里 17,325 篇（92.7%）只有标题摘要、零正文块，
#   它们**只**从这条腿进来 ⇒ 漏掉它 ⇒「FTS-only 臂」里绝大多数结果来自摘要腿。
#   **当前**真库：**18,962 篇 / 1,091,555 块，零正文块的论文 = 0 篇**（100% 有块）
#   ⇒ 实测 12 条查询 × `top_k=48`，`_fts_meta` 的 `meta_only` **累计产出 0 条**
#   ⇒ 那句「漏掉它 ⇒ 92.7% 的结果来自摘要腿」**现在不成立**。
# ⛔ **代码不许删**：这是**降级路径**（换库 / 库退化 / 导入中断 ⇒ 出现零块论文）。
# ⚖ **真正还活着的「摘要腿」是 `meta`**（`papers_fts` 标题/摘要命中 ⇒ 取该论文前 2 块）
#   ⇒ 而那 2 块对 **15.8% 的摘要级论文**（块数 ≤ 3）**就是摘要本身**
#   ⇒ 那一档现在由 `body_grade`（`app/backend/library.py::_summary`）在卡片上标出来。
#
# `legs` 只开关召回腿，不改变作用域；向量 SQL 在排名前限定论文与小节。
# `legs={"vector"}` 不回退到 FTS，`use_vector=False` 仍然禁止请求嵌入。
_RETRIEVAL_LEGS = ("vector", "fts", "meta", "meta_only", "ref_section")

# ⚠ 每次 `retrieve()` 都重读（不缓存）：评测脚本要在**同一进程内**逐臂切换，
# 缓存会让第二个臂拿到第一个臂的腿集合 —— 与 [[权重/腿必须同步]] 同族。
_LEGS_ENV = "PAPER_RETRIEVAL_LEGS"


def _resolve_legs(legs: Optional[Iterable[str]]) -> Optional[frozenset]:
    """把「要跑哪几条腿」归一化成集合；`None` 表示**全部腿都开**。

    ⚠ 优先级：**显式参数 > 环境变量**。
    环境变量是给「产品路径上切腿」用的（`chat.py` 不透传参数时也能切），
    评测脚本则应当显式传参，免得被外部环境悄悄改掉。

    ## ⚠⚠ 非法腿名**抛异常**，不静默忽略
    静默忽略拼错的腿名 ⇒ 请求了三条腿只跑两条，实验照常出数，
    而那个数的含义与设计的不一样 —— 这正是本项目反复栽的「静默降级」族。
    空串 / 纯逗号 ⇒ 同样是错，不是「全关」。
    """
    if legs is None:
        raw = os.environ.get(_LEGS_ENV, "").strip()
        if not raw:
            return None                      # 默认：全开，行为一字不变
        legs = raw
    if isinstance(legs, str):
        legs = legs.split(",")
    names = []
    for item in legs or ():
        nm = str(item).strip()
        if not nm:
            continue
        if nm not in _RETRIEVAL_LEGS:
            raise ValueError(
                "未知的检索腿 %r；可用的是 %s（%s）"
                % (nm, ", ".join(_RETRIEVAL_LEGS), _LEGS_ENV))
        names.append(nm)
    if not names:
        raise ValueError(
            "腿集合为空：%s 或 legs= 只给了逗号/空白。"
            "要「全开」就**别传**（None），要「全关」传一个不存在的组合再删。"
            % (_LEGS_ENV,))
    return frozenset(names)


# `retrieve(top_k=...)` 的允许区间。**路由层和库层共用这一个常量** ——
# 抄两份就会有「路由夹了、库没夹」或反过来，而这类分家极难发现。
#
# ⚠ 200 这个上界是**实测**的，不是拍的：真库 18 个查询逐个量过去，
#   去重后的候选池是 25~65 条（最大 65 条 / 113KB / 1.57s）
#   ⇒ 200 在本库**永远不会触发**，它只是给更大的库兜底。
#   没有它时 `top_k=10**7` 让 `[:top_k*2]` 变成「全都要」，
#   整库候选都进 `_hydrate`。
# ⚠ 下界 0 才是真修的那个：负数走 Python 负切片语义
#   （`top_k=-1` ⇒ `[:-2]` ＝ 去掉末尾 2 条 ＝ 46 条倾泻；
#    `top_k=-100` ⇒ 0 条静默清空）。两个方向都是把参数错误
#   渲染成「库里的结论」。
TOP_K_MIN = 0
TOP_K_MAX = 200

# ⚠ 负数归**默认值**（5），**不是**归 `TOP_K_MIN`。
#   `max_per_paper` 当年把负数归 0 是安全的 —— 那里 0 的含义是「不限」，
#   是个良性的默认值。而 `top_k` 的 0 含义是「不要结果」：
#   归 0 ⇒ `top_k=-1` 变成「0 条」⇒ 调用方读成「我查过了，库里没有」。
#   ⇒ 夹到下界只把「意外清空」换成了「预期清空」，**病没治好**。
#     负数是非法输入，而这里没有人可以向它解释 ⇒ 走默认值。
TOP_K_DEFAULT = 5


#: 向量腿判 `ok` 所需的最低覆盖率。
#: 99% 而不是 100%：刚导入的论文还没回填嵌入是常态，那种程度不影响召回。
VECTOR_COVERAGE_MIN = 0.99


#: **一次查询**向嵌入后端要向量的超时（秒）。
#:
#: ⚠⚠ 为什么必须是模块级常量、且探针侧也要用它（2026-10-07 实测）：
#:   真机 llama-server（`--device none` 纯 CPU、`--parallel 1`）上，
#:   `/v1/embeddings` 实测 **46~55 秒**才返回一条 1024 维向量
#:   （三次实测，dim 全对），而 `/health` 与 `/v1/models` 是 **0.0 秒**的 200。
#:   ⇒ 「后端活着」与「查询等得到」是**两件事**，本机上前者成立、后者不成立。
#:
#: ⇒ 面板那个健康探针**必须用同一个数**：探针若比查询宽松，它会报「正常」
#:   而用户照样等不到；探针若比查询苛刻，它会报「故障」而查询其实能用。
#:   两种都是拿一个跟用户经历无关的数当结论。
#:   （`app/backend/library.py::_probe_embed_backend` import 这个常量。）
#:
#: ⚠ 15 秒不能调大：聊天是交互入口，等 50 秒是不可接受的。
#:   「查一次要 50 秒」这件事该由 `busy` 状态**说出来**，而不是靠调大超时
#:   把一次提问挂 50 秒 —— 后者是拿可用性换一句好听的诊断。
EMBED_QUERY_TIMEOUT = 15


def vector_leg_state(rows: int, n_chunks: int,
                     coverage_min: Optional[float] = None,
                     backend_ok: Optional[Union[bool, str]] = None) -> str:
    """向量腿状态判定。**全仓唯一实现** —— 唯一理由见下面。

    ## 为什么必须只有一份

    这个判定在库里存在过**两份**：
      · `PaperRetriever.index_status()`（`/health` 与聊天那条路读它）
      · `app/backend/library.py::_index_legs`（论文库面板读它）

    两份最初都写着 `rows > 0 ⇒ ok`。2026-10-07 我**只修了面板那一份**，
    于是在同一个库里、同一时刻，面板说 `partial` 而 `/health` 说 `ok`
    —— **修一半比不修更坏**：用户看到的那一半都会被当成真的。

    `library.py` 是 `import indexer.search`（下层 ⇒ 上层），
    所以定义放这里、由上层 import，不存在循环依赖。

    ## 口径

      none     当前模型一条向量都没有（**不是故障**，不该报警）
      partial  有向量，但覆盖不足 ⇒ 没向量的块语义腿一条都捞不到
      ok       覆盖够了

    `rows > 0` **不等于**「这条腿开着」：`_vector_search` 是
    `SELECT … FROM embeddings WHERE model=?` ⇒ 只有**有向量的那些块**
    能被语义腿召回来。实测 47867 块里 17056 块有向量（36%）时报 `ok`，
    就是把「语义腿只开了三分之一」渲染成正常。

    ## `backend_ok`：第三维（2026-10-07）

    `rows` 只回答「库存有没有」，`n_chunks` 回答「够不够」，
    **两个都不回答「检索这条腿连不连得上后端」**。

    实测：库里有 27520 条向量、覆盖 57%，面板报 `partial` —— 而
    `resolve_embed_url` 默认打 `11434`（空），真实后端在 `11450`，
    `PAPER_EMBED_URL` 没设 ⇒ `_embed_query` 返回 None ⇒ 向量腿
    一次都没召回，检索退化成纯 FTS，**界面上只说「覆盖不足」**。
    那是**另一件事**的成因，用户照着补回填不会好。

    ⇒ `backend_ok=False` 时状态是 `unreachable`，它压过 `partial`：
      连都连不上，「覆盖多少」就不是当前该管的事。

    ⚠⚠⚠ **`backend_ok` 已不是布尔量**（2026-10-07 晚，真机打脸）：
      它还接受字符串 `"busy"`，表示「连上了、也认出后端了，但算不出向量」。
      理由与实测证据见下面代码里的注释 —— 简版：`/health` 与 `/v1/models`
      都是 0.0s 的 200，而 `/v1/embeddings` 要 **46~55 秒**才出向量，
      于是 5s 的探针与 15s 的 `_embed_query` **必然**踩空。
      那个形态报 `unreachable` 是**错的**：它让用户去配一个**已经配对**的
      环境变量。取证与修法见 `app/backend/library.py::_probe_embed_backend`。

    ⚠ `None` = 没探过（默认）⇒ 退化成纯库口径，**不是** `True`。
      把「没探过」当「后端没问题」，又是一次把未知渲染成结论。

    ⚠ `coverage_min` 的默认值是**调用时**读 `VECTOR_COVERAGE_MIN`，
      不是定义时绑定的 —— 否则改那个常量对已经 import 的调用点**无效**，
      判据里「临时收紧阈值看会不会变红」那一招就会恒绿（改了个寂寞）。
    """
    if coverage_min is None:
        coverage_min = VECTOR_COVERAGE_MIN
    if not rows:
        return "none"
    # ⚠⚠⚠ `backend_ok` 不是布尔量（2026-10-07 晚，真机实测打脸）：
    #   真机起好 `PAPER_EMBED_URL=http://127.0.0.1:11450` 之后，面板报
    #   `unreachable`、remedy 让用户「去配 `PAPER_EMBED_URL`」——
    #   **而那个变量我已经配对了**。取证（5 轮采样，一致）：
    #
    #       /health        HTTP 200  0.0s
    #       /v1/models     HTTP 200  0.0s
    #       /v1/embeddings 8s 超时
    #       同一条 46~55s 后确实算出来（dim=1024，三次都成）
    #
    #   ⇒ 后端**活着、清单可读**，只是单条要 50 秒 —— 探针 5s 与
    #   `_embed_query` 15s **必然**踩空。把这个渲染成「连不上」，
    #   等于把「忙」说成「不在」，给的处方治的是用户**没做错**的那件事。
    #
    #   ⇒ 三态，且顺序有意义：`unreachable`（真的连不上）压过
    #     `busy`（连上了但算不出：超时/4xx/5xx，槽被回填占满是本机常态），
    #     两者都压过 `partial`（长期欠账）。
    #     `busy` 压过 `partial` 的理由：它当下可解（提并发 / 等回填跑完 /
    #     上 GPU），而 `partial` 的处方「补回填」**不是** busy 的处方。
    #
    # ⚠ 用「不是 True」而不是 `is False`：探针可能回 `0`（falsy 非布尔），
    #   `is False` 会漏掉它 ⇒ 又一次把「探到不通」当「没探过」。
    if backend_ok is not None and backend_ok is not True:
        return "busy" if backend_ok == "busy" else "unreachable"
    if n_chunks and rows < n_chunks * coverage_min:
        return "partial"
    return "ok"


def _noise_limit(n_chunks: int) -> int:
    """本次查询的噪音门控阈值。

    `n_chunks` 是**全库块数**，不是命中数。库越大阈值越高 ——
    因为门控要表达的是「命中比例过高」而不是「命中条数过多」。
    """
    try:
        n = int(n_chunks)
    except (TypeError, ValueError):
        n = 0
    return max(_NOISE_CAPTURE, int(n * _NOISE_CAPTURE_RATIO))


def _scope_clause(paper_scope: str, section: str = "") -> Tuple[str, Tuple[str, ...]]:
    """把「只看这一篇（这一节）」编译成 SQL 片段 + 参数。

    抽成函数是因为**两路 FTS 都要拼这一段**：精确路和放宽路各写一遍的话，
    迟早漂成"一路径 filters 了、另一路忘了" —— 而那正是本项目最常见的一类
    失效（载荷正确、投递位置漏了）。实测库 837 篇 / 51958 块，
    漏掉的作用是「作用域内 0 命中时全库照样返回 4 条」。

    `paper_scope` 为空 ⇒ 返回 `("", ())`，SQL 与参数都不变，
    **未设作用域的检索路径逐字节等价于改之前**。

    ⚠ 这里刻意**不**校验 paper_id 是否存在：不存在的 id 会让查询命中 0 条，
    而调用方（`retrieve_sources_detailed`）需要从「0 条」里分清
    「这篇不在库里」和「这篇里没有对应段落」两种情况。

    ## `section`（2026-10-04）：为什么用**子查询**而不是 JOIN

    `chunks_fts` 只有 `text / chunk_id / paper_id` **三列，没有 section**
    （schema 就没这一列）⇒ 小节过滤必须回到 `chunks` 表。

    第一版想 JOIN（`FROM chunks_fts f JOIN chunks c ON c.id = f.chunk_id`），
    放弃了，两个原因都是**实测/既有约束**逼出来的：
      ① JOIN 要给两张表起别名，而 `paper_id` **两边都有** ⇒ 未限定的
         `paper_id = ?` 变成**歧义列名**，SQLite 直接报错。
         要修就得让本函数**同时**改写 paper 那一段（`c.paper_id`），
         也就是把返回形状从 2 元组改成 3 元组 ——
         而 `tests/e1/test_paper_scope_qa.py` **钉死了这个 2 元组的形状**。
      ② 排序：`ORDER BY rank` 是 FTS 表的列。JOIN 版本要在别名体系里
         重排一次，收益（省一次子查询）远小于改动面。

    子查询形态把过滤放在 **WHERE 里、ORDER BY/LIMIT 之前** ⇒
    `rank` 仍是**这一节内部**的相关度，名次不失真。
    ⚠ 这与「向量腿融合完再滤」是**不同**的问题：那条腿的问题是多腿 RRF
      融合后名次已全局化；这里只有一路 FTS，过滤即收窄。
    """
    pids = _scope_ids(paper_scope)
    sec = str(section or "").strip()
    if not sec:
        if not pids:
            return "", ()
        if len(pids) == 1:
            # ⚠ 这一支与 2026-10-04 之前**逐字节相同**（e1 判据钉着它）
            return " AND paper_id = ?", (pids[0],)
        return (" AND paper_id IN (%s)" % ",".join("?" * len(pids)),
                tuple(pids))
    if pids:
        if len(pids) == 1:
            # ⚠ 单篇+小节**也**保持原样：e1 判据钉着这串 SQL 与这组参数。
            #   为「统一」把它改成 IN 形态，测试会红，而红的原因不是缺陷。
            return (" AND paper_id = ? AND chunk_id IN "
                    "(SELECT id FROM chunks WHERE paper_id = ? AND section = ?)",
                    (pids[0], pids[0], sec))
        # ⚠ 子查询里也必须带**全部** id —— 只在 `paper_id = ?` 那半过滤的话，
        #   另一篇的同名小节会被收进来（库里确实有两篇共用 "1.2.1 …"）。
        inner = " OR ".join(["paper_id = ?"] * len(pids))
        return (" AND paper_id IN (%s) AND chunk_id IN "
                "(SELECT id FROM chunks WHERE section = ? AND (%s))"
                % (",".join("?" * len(pids)), inner),
                tuple(list(pids) + [sec] + list(pids)))
    return (" AND chunk_id IN (SELECT id FROM chunks WHERE section = ?)",
            (sec,))


def _scope_ids(paper_scope) -> List[str]:
    """把「限定到哪几篇」归一化成**去重保序**的 id 列表。

    ## 为什么收一个列表进来（2026-10-04）

    研究者最常问的一类是横向对比：「对比 A 和 B 的实验设置」——
    那需要**同时**限定两篇。而 `paper_scope` 原来只收字符串，
    传列表进去会走到 `str(paper_scope or "")` ⇒ 变成
    `"['a', 'b']"` 这种**字面量** ⇒ 命中 0 条且**毫无动静**。

    ⚠ 静默 0 命中最坏：它与「库里真没有」在界面上完全一样，
      而用户明明点着两篇论文 id。
    """
    if paper_scope is None:
        return []
    if isinstance(paper_scope, str):
        raw = [paper_scope]
    elif isinstance(paper_scope, (list, tuple, set)):
        raw = list(paper_scope)
    else:
        raw = [paper_scope]
    out: List[str] = []
    for x in raw:
        s = str(x or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _embedding_scope_clause(paper_scope="", section="", exclude_chunks=()) -> Tuple[str, tuple]:
    """在取向量、计算排名之前限定正文；所有用户值只作为 SQL 参数。"""
    conditions, args = [], []
    pids = _scope_ids(paper_scope)
    if pids:
        conditions.append("paper_id IN (%s)" % ",".join("?" for _ in pids))
        args.extend(pids)
    sec = str(section or "").strip()
    if sec:
        conditions.append("section = ?")
        args.append(sec)
    skip = []
    for cid in (exclude_chunks or ()):
        try:
            skip.append(int(cid))
        except (TypeError, ValueError, OverflowError):
            continue
    if skip:
        conditions.append("id NOT IN (%s)" % ",".join("?" for _ in skip))
        args.extend(skip)
    if not conditions:
        return "", ()
    return (" AND chunk_id IN (SELECT id FROM chunks WHERE "
            + " AND ".join(conditions) + ")", tuple(args))


def _label_noise_limit(n_chunks: int) -> int:
    """「精确命中」这个标签还有没有指向性 —— 阈值。

    ⚠ 与 `_noise_limit` **刻意不同**：这里**没有下界**，是纯比例。

    理由：两者问的问题不一样。
      `_noise_limit` 问「要不要把这个块表达式从 OR 里丢掉」——
        丢弃是**破坏性**的，100 块的库里丢掉 7 块就是丢掉 7% 的结果，
        所以需要 60 这个下界兜住小库，宁可多留噪音。
      这里问「这个词有没有筛选力」—— 这是**纯相对**的问题。
        100 块的库里 10 块命中就是 10%，它当然没有筛选力；
        而 `_noise_limit(100) = max(60, 7) = 60` 会把 10 < 60 判成「够好了」，
        于是小库上「命中了十分之一」照样标成「精确命中」——
        标签在小库上**完全失效**，恰好是最需要它的地方失效。

    实测（2026-10-02，800 块库 / 700 块命中 = 87.5%）：两个阈值都判 diffuse。
    实测（2026-10-02，100 块库 / 10 块命中 = 10%）：只有纯比例判 diffuse。
    真库 864 块时两者一致（比例 62 > 下界 60），所以这个区分只在
    小库上起作用 —— 而小库正是本地导入几十篇论文的常态。
    """
    try:
        n = int(n_chunks)
    except (TypeError, ValueError):
        n = 0
    return max(1, int(n * _LABEL_NOISE_CAPTURE_RATIO))

# 切块最短 4 字。3 字块是灾难：「模 型」命中 437 条（占全库一半），
# 4 字块才开始有区分度（「图 神 经」只有 4 条）。
_MIN_BLOCK = 4

# 切块最长 6 字。再长会让两个术语粘成一个需要连续出现的长短语，
# 实测 "扩 散 模 型可 控" * 命中 0 条 —— 而库里明明有「扩散模型」。
_MAX_BLOCK = 6

# FTS5 查询里最多几个切块
_MAX_TERMS = 8

# 正则式一次性拼好（多处复用）
_RUN_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9_\-]+")


def _split_blocks(run: str) -> List[str]:
    """把一段连续中文切成检索块，块长自适应（_MIN_BLOCK ~ _MAX_BLOCK 字）。

    为什么要按块切而不是整句放宽 —— 实测本机 837 chunk 中文摘要库::

        扩散模型可控生成  整句 "扩 散 模 型 可 控 生" *   ->   0 条
                          分块 "扩 散 模 型" * OR ...      ->  13 条

    整句放宽要求 6 个字**连续出现**，而论文摘要里从不这么写；分块后每块
    各自放宽，限定词就不再是硬要求。

    块长自适应（不是固定 4+4）：8 字查询切成「前 4 / 末 4」，
    这样「人类反馈强化学习」保住前 4 字「人类反馈」而不是碎成
    「人类 / 反馈强化 / 学习」—— 后者里「人类」「学习」是泛用词，会被噪音门控丢掉，
    整条查询就只剩 1 块、召回不足。

    ⚠⚠ 2026-10-03 重写。原实现有两处丢字/超长，都已修掉：

        缺陷 1（丢整句）7 字整段原切法返回 `[]`，放宽腿**一条表达式都拼不出来**
        缺陷 2（超长块）9~12 字「并回上一块」⇒ n=13 产出**单块 13 字**，
                而 `_fts_query_relaxed` 把末字交给 `*`、其余逐字加引号
                ⇒ 13 字块要求 12 字连续出现，命中几乎必然为 0

    现在的切法是**均分**（每块不超过 `_MAX_BLOCK` 所需的最少块数，再摊匀）：

        n=4..6   单块            n=7    单块（切不开，见下）
        n=8      4+4            n=13   5+4+4
        n=9      5+4            n=14   5+5+4
        n=12     6+6            n=19   5+5+5+4

    - 7 字是**唯一**切不开的长度：`( _MAX_BLOCK, 2*_MIN_BLOCK ) = (6, 8)`。
      任何切法都有一块越界 ⇒ **整段当一块**。
    - 不变量是 **`''.join(blocks) == run`**：完整、无重叠、无缝隙。
      块之间**不允许**重叠 —— 重叠会产生短前缀，而短前缀正是噪音的来源
      （实测「小样本学习算法」重叠切法召回 16 篇**全是「强化学习算法」**）。
      详细取舍与实测数据见函数体内 `if base < _MIN_BLOCK:` 那一支的注释。

    ⚠⚠ 2026-10-03 修：`n < _MIN_BLOCK` 时**返回 `[]`**，与改造前一致。
      我第一版让这里返回**短块**（「扩散」→ `['扩散']`），理由是「不丢字」。
      那是个**真回归**，被 `tests/indexer/test_search_relaxed.py::
      test_short_term_is_not_split` 当场抓红 —— 而且守卫守得对：
      2 字块会生成 `"扩 散" *`，正是本项目一直在消灭的短前缀噪音
      （实测「模 型」命中 437 条，占全库一半）。
      丢掉那 2 个字不叫「丢字」，**那 2 个字本来就不该进检索**。
      生产路径本来就到不了这里：`_fts_query_relaxed` 先用
      `if len(run) < _MIN_BLOCK` 走精确路。
    """
    n = len(run)
    if n < _MIN_BLOCK:
        return []
    blocks: List[str] = []
    i = 0
    while i < n:
        left = n - i
        # ★ 均分：块数取「每块不超过 _MAX_BLOCK」所需的最少块数，
        #   再把长度尽量摊匀。摊不开（`base < _MIN_BLOCK`）时整段当一块。
        #
        #   为什么不能用「前块吃 _MAX_BLOCK，末块滑动补齐」：
        #   n=13 会切成 6 + 4，而 run[6:9] 三个字**谁都没覆盖** ——
        #   我第一版正是这么写的，被判据的「无缝隙」不变量当场抓出来
        #   （`n=13 出现空洞：['一丁丂七丄丅', '三上下丌']`）。
        #   均分后 n=13 ⇒ 5+4+4，零空洞。
        k = -(-left // _MAX_BLOCK)              # ceil
        base, extra = divmod(left, k)
        if base < _MIN_BLOCK:
            # ★ 切不开的区间：( _MAX_BLOCK, 2*_MIN_BLOCK )，当前常量下**只有 7**。
            #   7 字无论怎么切都有一块越界：4+3 的 3 不够、3+4 的 3 不够、7 整块超 6。
            #   `k = ceil(7/6) = 2` ⇒ `divmod(7,2) = (3, 1)` ⇒ base=3 < 4 ⇒ 落在这里。
            #
            #   ⚠⚠ 2026-10-03 教训：我曾把这一格拆成独立的
            #   `if k == 1 and left > _MAX_BLOCK:` 分支，还给它写了一整段
            #   「7 字怎么切都不行」的注释。**那是个死支** ——
            #   `k == 1` ⟺ `left <= _MAX_BLOCK`，与 `left > _MAX_BLOCK` 互斥，永不可达。
            #   真实路径一直是下面这个 `base < _MIN_BLOCK` 兜底。
            #
            #   代价是**注释与现实分家**：文档写着「7 字走专用分支」，
            #   而那一行 `blocks.append(run[i:i + left])` 从未执行过。
            #   变异测试 S2/S7 打在那行上时**判据全绿** —— 不是判据没牙齿，
            #   是**变异打在死代码上，改了等于没改**（见 .cache/mut_split.py 的
            #   `behavior_changed`：产物没变就不算一次有效变异，直接判失败）。
            #
            #   ⚠⚠ **这里必须整段当一块，不能切成两块重叠**——
            #   我第一版就是切的重叠（4+4），真库 A/B 看着像纯赚：
            #       长序列建模方法  0 → 8
            #       小样本学习算法  0 → 16
            #   **直到去看那 8 篇到底是什么才发现全是噪音**：
            #       小样本学习算法 → 8 篇全是「强化**学习算法**」，与小样本无关
            #       大模型推理加速 → 8 篇全是「大**模型**」，与推理加速无关
            #       完全不存在的词 → 5 篇含「完全/存在的」
            #   3 字前缀 `"学 习 算" *` 在全库 51958 块里到处都有，
            #   而噪音门控阈值 3740 基本不拦（见 `_noise_limit` 的说明）。
            #   ⇒ 「给 8 篇不相关的、标着 ≈已放宽」比「老实说没找到」更坏：
            #     用户会以为这批沾边，翻两篇才发现全不对。本项目一直守
            #     「精度低的词比查不到更坏」，这里不能自己破例。
            #
            #   所以这一格的选择是**整段一块**：表达式要求 6 字连续出现
            #   （`_fts_query_relaxed` 把末字交给 `*`），垃圾词打不中、
            #   真实长查询打不中也不打紧 —— 但它**不再被静默丢弃**，
            #   至少走到了 FTS 这一层，界面能如实说「没命中」。
            blocks.append(run[i:])
            break
        pos = i
        for j in range(k):
            size = base + (1 if j < extra else 0)
            blocks.append(run[pos:pos + size])
            pos += size
        i = pos
    return blocks


def _fts_query_relaxed(query: str,
                       _count=None,
                       _noise_limit: int = _NOISE_CAPTURE) -> str:
    """FTS5 查询（高召回那一路）：按块切分 + 前缀通配 + 噪音门控。

    为什么需要这一路 —— 实测本机 837 chunk 的中文摘要库::

        扩散模型          精确 -> 11 条    切块 -> 12 条   精确本来就够
        扩散模型可控生成  精确 ->  0 条    切块 -> 13 条   <- 只有这条路能救

    论文摘要里几乎只写「扩散模型」，不会写完整的「扩散模型可控生成」，
    于是多加一个限定词就断掉。切块 + 前缀通配后，限定词不再是硬要求。

    这才是「搜不到论文」在**本地库**上的机制。

    ⚠⚠ **2026-10-02 实测推翻了下面这段的立论前提，保留原文并标出。**
    原文写的是：

        「这边库里 99.4% 的 chunk 都带中文 TLDR 摘要，**该做的是放松匹配、
         而不是改写成英文** —— 改写反而会把「可控生成」送去英文库、白跑一趟。」

    那个 99.4% 是**当时**的 837 chunk 中文摘要库。现在真库是 51958 块，
    实测**含中文字符的只有 850 块 = 1.6%**：

        837 张中文知识卡（section 为空的 3200 块）+ 51121 块英文 PDF 全文
        含中文的块            850 / 51958 = 1.6%

    差两个数量级，**方向还是反的**。按原文的立论能推出「放松中文匹配就够」，
    而实际上放松中文匹配只能碰到 1.6% 的库 —— **另外 93.8% 的英文全文，
    中文提问根本命中不了**（中文串永不匹配英文正文）。

    真实库里中文提问召回的是**知识卡**（不是英文原文），实测质量：

        扩散模型可控生成      5 条，1 条相关（Learning Sampling Parameters
                                   for Diffusion Models），4 条沾边
        注意力机制怎么实现的   5 条，0 条相关（全是知识蒸馏 / 多智能体定价 /
                                   任务调度 —— 只因为卡片里都含「机制」二字）

    **所以本条的结论「不该改写成英文」在今天的库上是不成立的**，
    而是否引入中→英桥接（词表 or LLM 改写）是个**产品决定**，本模块不擅自定。
    上面那三条约束（块长 4~6 字、噪音门控）本身仍然有效 ——
    阈值都是**按全库比例**算的（`noise_limit(51958)=3740`），换了库会自动缩放；
    只是它们标定的**样本**（864 块中文库）已经不是今天的库了。

    三条约束缺一不可（每条都来自实测）：
      1. 块长 >= 4 字      —— 3 字块「模 型」命中 437 条，占全库一半
      2. 块长 <= 6 字      —— 8 字整块要求 6 字连续，命中 0 条
      3. 命中数 > 阈值 丢弃  —— 「强 化 学」命中 385 条（占全库 46%），纯噪音
         ⚠ 阈值是 `_noise_limit(全库块数)`，**不是写死的 60**。
            写成绝对条数会让它与切块粒度强耦合，见上面 `_NOISE_CAPTURE` 的说明。
    三者叠加后「人类反馈强化学习」从 385 条压到 2 条，「扩散模型可控生成」
    从 0 条变成 13 条。

    语法坑：前缀通配必须写成 ``"扩 散 模" *``（闭引号 + 空格 + 星号），
    写成 ``"扩 散 模 *`` 会让 FTS5 抛 unterminated string，整条查询静默失败。

    拉丁词同样放宽成前缀（Transformer -> "Transformer" *），缩写与复数变体
    （RL / RLHF、attention / attentional）也是检索不到的另一半原因。
    """
    parts: List[str] = []
    for run in _RUN_RE.findall(query)[:_MAX_TERMS]:
        if not _CJK_RE.match(run):
            parts.append('"%s" *' % run)
            continue
        if len(run) < _MIN_BLOCK:
            # 太短：放宽只会捞回一堆跑题文档，老老实实走精确路
            parts.append('"' + " ".join(run) + '"')
            continue
        for block in _split_blocks(run):
            expr = '"%s" *' % " ".join(block[:-1])      # 末字交给 *
            # 噪音门控：块越泛用越要丢。_count 可注入便于测试
            if _count is not None and _count(expr) > _noise_limit:
                continue
            parts.append(expr)
    return " OR ".join(p for p in parts if p)


def _unpack(blob: bytes, dim: Optional[int] = None) -> List[float]:
    """向量 blob → list[float]（无 numpy 时的回退路径）。

    ⚠⚠ 原来没有 `dim` 参数，靠 `len(blob) // 4` 猜维数 —— 那**只认 fp32**，
    存成 fp16 后维数会算成一半、余弦全错且**不报错**（2026-10-09 修）。
    ⇒ `dim` 由调用方给出（它本来就知道查询向量的维数），
    精度由 `core.embed_codec` 按长度判定。
    """
    if dim is None:                              # 兼容旧调用点：只可能是 fp32
        return list(struct.unpack("%df" % (len(blob) // 4), blob))
    return _embed_codec.unpack(blob, dim)


#: 向量腿的**候选窗口倍数**（D27 · 2026-10-22）：可读性闸门要剔掉
#: 「小节标题碎片」⇒ 窗口必须比 `limit` 深，否则剔完可能凑不满 `limit` 条。
#: ⚖ 实测短块占比约 17% ⇒ 5 倍窗口足够把 30 条补齐。
_VECTOR_CANDIDATE_FACTOR = 5


def _numpy_present() -> bool:
    """这台机器上**装没装 numpy** —— 向量腿快路/慢路的唯一判据。

    ⚠ 不用 `importlib.util.find_spec`（它只查**能不能找到**，
    不查**能不能 import** —— 源码安装路径上「找到了但 import 失败」
    是真出现过的形态），所以直接试 import。

    ⚠ 这是**模块级**函数而不是实例属性：判据要在**任何一次检索之前**
    就能回答「这条腿跑在慢路上吗」，而实例属性要等第一次检索才有值。
    """
    try:
        import numpy  # noqa: F401
        return True
    except Exception:          # noqa: BLE001 —— 缺 numpy 可能抛任何异常
        return False


#: 余弦打分的分块行数（2026-10-22 实测定下，见 `_cosine_scores`）。
#:
#: ⚖ 为什么是 5 万行：块太大 ⇒ `np.linalg.norm` 的临时数组又回到 GB 级；
#: 块太小 ⇒ BLAS 的 gemv 摊不开（实测 96 万行时：不分块 1.48 s，
#: 5 万行一块 0.28 s）。
_COSINE_CHUNK_ROWS = 50_000


def _cosine_scores(mat, q, chunk_rows=_COSINE_CHUNK_ROWS):
    """矩阵每一行与 `q` 的余弦。**零向量记 0，不产生 nan/inf**。

    ⚠ 抽成独立函数是因为「零向量不能变成 nan」这件事**在 top-N 结果上
    看不出来**：numpy 把 nan 排到最后，于是
    `scores = (mat @ q) / norms`（零范数 ⇒ 0/0 = nan）与这里的写法
    **给出同样的名次** —— 差异只在分数本身是不是有限值。
    行为级判据抓不到它（实测：拿掉这个 `where`，6 条用例照样全绿），
    所以要有一处能直接断言「全有限」的地方。

    ## ⚠⚠ 为什么分块，以及**只分块一半**（2026-10-22 实测，本机 16 GB / 真库 96 万向量）

    原实现一次性算**整块矩阵**的范数：

        norms = np.linalg.norm(mat, axis=1)     # ← 这一行

    而 `np.linalg.norm(mat, axis=1)` 内部是 `sqrt(add.reduce(mat*mat, axis=1))`
    ⇒ **`mat*mat` 会再分配一份和 `mat` 一样大的临时数组**。
    真库实测（96 万向量 × 1024 维 float32 = 3.94 GB）：

        步骤                        耗时
        取 blob（1.97 GB）          0.64 s
        逐行 unpack 成 float32      1.62 s
        **np.linalg.norm(整块)**    **3.46 s**   ← 临时数组 3.94 GB
        mat @ q（整块）             0.06 ~ 1.48 s（冷/热缓存）
        合计                        ≈ 7.2 s   ← 与 `_vector_search` 实测吻合

    ⇒ **只把范数分块**（5 万行一块）：

        范数分块                    0.23 s   ← 快 12 倍

    而**点积必须留在整块** —— 这是本轮实测里最要紧的一条：

        分块大小    点积是否逐位相同
        1          ❌ 最大差 1.07e-06
        7          ❌ 最大差 1.67e-06
        1000+      ✅ 逐位相同

    ⇒ **`block @ q` 与 `mat @ q` 不是同一个数**（BLAS 的 gemv 随矩阵形状
    换内核 ⇒ 求和顺序变了 ⇒ 末位差 1e-06）。
    ⚠⚠ 名次在实测里**没有**变（top-30 逐条一致），但「名次没变」是
    **这次数据的运气**，不是保证 —— 而 RRF 按名次融合，名次一跳就是
    检索结果变了 ⇒ **点积不许分块**。

    而范数分块是**可证等价**的：`np.linalg.norm` 沿 axis=1 是**逐行**归约，
    一行之内怎么加与「矩阵有几行」无关 ⇒ 实测 chunk=1/7/1000/1万/5万/
    20 万**全部逐位相同**（最大差 `0.000e+00`）。

    ⇒ 结论：**范数分块、点积整块** —— 两边都逐位不变，
      时间从约 7.2 s 降到约 3.4 s。
      判据见 `tests/indexer/test_cosine_scores_chunked.py`
      （含「点积一旦被分块，判据必须红」这条变异自证）。
    """
    import numpy as _np
    n = int(mat.shape[0])
    if not chunk_rows or chunk_rows <= 0 or n <= chunk_rows:
        return _cosine_scores_block(mat, q)
    # 范数分块 —— 逐行归约 ⇒ 与整块逐位相同（实测 chunk=1 也相同）
    norms = None
    for s in range(0, n, chunk_rows):
        part = _np.linalg.norm(mat[s:s + chunk_rows], axis=1)
        if norms is None:
            norms = _np.empty(n, dtype=part.dtype)
        norms[s:s + part.shape[0]] = part
    # ⚠ 下面三行是 `_cosine_scores_block` 的**逐字照抄**，
    #   唯一区别：范数已经算好、点积**仍在整块上算**。
    norms = norms * _np.linalg.norm(q)
    safe = _np.where(norms > 0, norms, 1.0)
    return _np.where(norms > 0, (mat @ q) / safe, 0.0)


def _cosine_scores_block(mat, q):
    """单块余弦 —— **公式逐字照抄**分块前的实现（分块不许改语义）。"""
    import numpy as _np
    norms = _np.linalg.norm(mat, axis=1) * _np.linalg.norm(q)
    safe = _np.where(norms > 0, norms, 1.0)
    return _np.where(norms > 0, (mat @ q) / safe, 0.0)


def _cosine(a: List[float], b: List[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb + 1e-9)


def rrf_fuse(rankings: List[List[int]], k: int = 60,
             weights: Optional[Sequence[float]] = None) -> Dict[int, float]:
    """Reciprocal Rank Fusion：多路排名融合。

    `weights[i]` 是第 i 条 ranking 的权重，缺省全 1.0（**不传与改造前逐字节等价**）。

    ## 为什么需要权重
    各条腿的**信息量不一样**。`_fts_search` 命中的块是「正文真的讲了这件事」；
    标题/摘要腿命中的篇是「这篇论文很可能讲这个主题」，但它给出的块
    是该篇的**开头**（见 `_fts_meta`）。权重 1.0 时它会被正文腿压住，
    实测 `attention mechanism` 的 top1 仍是 RING 而非 Attention Is All You Need；
    权重 2.0 才能改变名次 —— 够分量，但不压过「正文真命中」。
    """
    scores: Dict[int, float] = {}
    for i, ranking in enumerate(rankings):
        w = 1.0 if (weights is None or i >= len(weights)) else float(weights[i])
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + w / (k + rank)
    return scores


# arXiv ID（可选版本后缀）。用于把 v1/v2/v3 归一到同一篇。
# 分组号很要索：group(1)=基础 ID，group(3)=版本数字。
# 取错组会得 int("v2") 的 ValueError，而它是在检索主路径上抛的 ——
# 实测将整个 /search 打回 0 条。
_ARXIV_ID_RE = re.compile(r"^(\d{4}\.\d{4,5})(v(\d+))?$")
assert _ARXIV_ID_RE.match("2607.12254v2").group(3) == "2"


# 问「这篇引用了哪些工作」时启用参考文献小节腿的触发词。
# ⚠ 中英都要：真实库里 References 段 4608 块**含中文 0 块**，
#   而用户用中文提问，所以中文触发词才是主力那半。
#
# ⚠⚠ 英文侧的边界（都是实测打出来的，不是想当然）：
#   `it cites which works` 必须是触发词 —— 这是作用域下唯一一条
#     原本就能召回的英文问法（它命中 20 块、剔掉 10 块参考文献，
#     返回的 4 条全是 `5 Related work`），不触发就白跑这条腿。
#   但裸 `\breference\b` **会误触发** "reference architecture"
#     这类真正文小节 —— 那种查询该走正常检索，不该被参考文献段灌满。
#     所以英文侧只留动词/名词复数（cite/cited/citation/bibliography），
#     「reference」单数只在**带查询语义**时才算（见下面的搭配限制）。
_WANTS_REFERENCES = re.compile(
    r"参考文献|引用了|被引|引用文献|引用了哪些|"
    r"\bcites?\b|\bcited\b|\bcitations?\b|\bbibliograph|"
    # 复数 `references` 是「参考文献小节」的标准英文说法，
    # 而且它正是中文桥接过去的那个词（`参考文献` → `references`），
    # 不收它的话「它的参考文献有哪些」桥过去了却不触发这条腿。
    # 单数 `reference` 不收 —— 会被 "reference architecture" 误触发。
    r"\breferences\b",
    re.IGNORECASE)

# 「继续」型追问：**不新增检索意图**，只是把上一轮没给完的接着给。
# ⚠ 它不能无条件触发参考文献小节腿 —— 用户第一句若是「继续」
#   而这篇有 57 条引用，直接甩一份引用清单是答非所问。
#   所以真正的触发条件是「用户上一轮读过引用」+「这句是继续」，
#   那个「上一轮」由调用方通过 `exclude_chunks` 传进来。
_WANTS_MORE = re.compile(
    # 主体：只能是「没给完、接着给」这类意思的**短**词组。
    # ⚠ 用 `.*` 兜底会变成「什么都算继续」—— 那会让任何一句带
    #   「部分」的正常提问都跳去读引用清单，方向完全反了。
    r"^\s*(?:继续|接着|还有|再往[后下]|下边|"
    r"下一(?:部|段|节|部分|部分内容|个)?|"
    r"continue|more|next|go on|keep going)\s*"
    r"(?:呢|吗|吧|了|一些|点|部分|内容|[。.!！?？])*\s*$",
    re.IGNORECASE)

# ★「这一篇整体讲什么」型提问（2026-10-03 实测加的）。
#
#   ## 为什么需要它
#   单篇问答里，检索 0 命中时会退回 `paper_overview`（标题/摘要/引言），
#   并打上 `scoped_fallback` 标成**降级**，界面如实说
#   「在这一篇里没找到与问题对应的段落，下面给的是该论文的开篇」。
#
#   但对「**这篇讲了什么 / 摘要 / 总结一下 / 这篇的贡献是什么**」这一类，
#   开篇**恰恰就是正确答案** —— 摘要和贡献本来就写在摘要和引言里。
#   实测（只读真库，2305.16291v1 与 2607.01525v1）：
#       «这篇讲了什么»      4 段 fallback=True   ← 什么都没坏，却被报成降级
#       «摘要»              4 段 fallback=True
#       «总结一下»          4 段 fallback=True
#       «这篇的贡献是什么»   4 段 fallback=True
#   ⇒ 界面在告诉用户「系统没找到」的时候，系统其实完全正常。
#     这是本项目最该消灭的一类含糊：**把正确说成故障**。
#
#   ## 它只改措辞，不改内容
#   命中与否，返回的都是同一批开篇段落。区别只在 status 上挂
#   `scoped_overview`（而不是 `scoped_fallback`），让界面说
#   「下面给的是这篇的开篇」而不是「没找到对应段落」。
#   所以误判的代价很小（措辞略松），但仍要锚定整句，别用 `.*` 兜底。
#
#   ⚠ 绝不能收「结论 / 实验 / 方法 / 局限」这类**具体小节**名：
#     那些题退回开篇是真的降级（实测「结论是什么」3 篇全降级），
#     标成「这就是你要的」就是骗人。
_WANTS_OVERVIEW = re.compile(
    # ⚠ 中英文两支必须在**同一个** `(?:…|…)` 里。第一版把中文支的收尾
    #   `)` 写在了 `|` 前面，于是 `|` 跑到分组外变成「A 或 整条正则」，
    #   末尾那个 `)*` 没人配对 —— `re.error: missing ), unterminated
    #   subpattern at position 4`，而 position 4 指向的是**第一个**左括号，
    #   报得像中文支自己坏了，排查要多绕一圈。
    #
    # ⚠ 句子的成分顺序是 `前缀 主体 后缀 指代`，**不是** `前缀 主体 指代 后缀`。
    #   第一版把「这篇」组紧贴主体，于是「介**绍一下**这篇」漏掉：
    #   引擎在「介绍」之后先试指代组，撞上「一」不匹配；退回去让后缀吃掉
    #   「一下」，后面剩的「这篇」又没人接 ⇒ 整句不命中。
    #   所以后缀组要放在**指代组前后各一次**。
    r"^\s*(?:"
    # 前缀：这篇 / 本文（可带「的」）。⚠ 收「文」而不只收「文章/论文/文献」，
    #   否则「本文摘要」「本文的核心思想」都漏（实测漏 2 句）。
    r"(?:(?:这(?:篇|个)|本)\s*(?:文章|论文|文献|文)?\s*的?\s*)?"
    # 主体
    r"(?:"
    r"(?:大(?:概|致)|主要|核心)?\s*"
    r"讲(?:了)?(?:些|点)?(?:什么|啥)|"
    r"说的是(?:什么|啥)|"
    r"讲的是(?:什么|啥)|"
    r"主要(?:内容|讲什么|说的是什么)|"
    r"大致(?:内容|讲什么)|"
    r"核心(?:内容|思想|想法)|"
    r"内容是什么|"
    r"贡(?:献|献是(?:什么|啥))|"
    # ⚠ 2026-10-04 实测补的缺口：「核心贡献」是中文里最常见的说法，
    #   而主体组只认「贡献」不认「核心」—— 整句在这里**匹配不上**，
    #   于是「这篇的核心贡献是什么」落到降级，而「这篇的贡献是什么」
    #   正常走开篇。真实入口实测：10 篇中位数论文 **10/10 篇降级**。
    #   ⚠ 只放宽「核心」这一个前缀：**「核心结论 / 核心方法」不许进来** ——
    #     上面那条红线（「绝不能收具体小节名，因为退回开篇是真降级」）仍然成立。
    r"核心\s*贡(?:献|献是(?:什么|啥))|"
    r"介绍|摘要|摘要是(?:什么|啥)|"
    r"概(?:括|要)|总结(?:一下|下)?|综(?:述|述一下)?|"
    # 英文支
    r"abstract|overview|summary|summari[sz]e|main idea|"
    r"what (?:is|does) (?:this|the) paper (?:about|do)|contributions?"
    r")"
    r")"
    # 主体之后：合并语气/量词后缀与可选指代后缀为单层非空循环，避免多段可选循环在长重复输入下回溯
    r"(?:\s*(?:呢|吗|吧|啊|了|一下|下|一些|点|是(?:什么|啥)|[。.!！?？]"
    r"|(?:这(?:篇|个)|本|this|paper|it)(?:\s*(?:文章|论文|文献|文))?))*\s*$",
    re.IGNORECASE)


EMBED_URL_ENV = "PAPER_EMBED_URL"
_DEFAULT_EMBED_URL = "http://localhost:11434"

#: 默认端点连不上时，按顺序试这些**本机**端点。
#:
#: ⚠ 2026-10-07 实测：本机 11434（官方 Ollama.app）没在跑，而手动起的
#:   llama-server 在 11450 —— `/health` 200、`/props` 是 llama-server 的输出。
#:   于是「默认端点不对」这件事本身可以**测出来**，不必靠用户手工配。
#:
#: ⚠⚠ 这里**只能放 loopback**。`PAPER_EMBED_URL` 可能指向一台远程机器
#:   （团队共用的嵌入服务），挨个去探那些地址 = 替用户刷别人的服务
#:   （与 `app/backend/degradation.py:375` `embed_probe_target()`
#:   那条约束同源）。
_FALLBACK_EMBED_URLS = (
    "http://127.0.0.1:11450",
    "http://127.0.0.1:11460",
    "http://127.0.0.1:8080",
)

#: 上一次 `resolve_embed_url()` 为什么没用默认端点（空串 = 用了显式/默认）。
#:
#: ⚠ 这是**给诊断看的**，不参与任何逻辑判断。
#:   上一轮里我反复把「探针标志位转空」当成「机制生效」的证据，
#:   而真正决定成败的是「RRF 融合里有没有多出只有向量腿才能产出的候选」。
#:   ⇒ 这里记下**为什么选它**，让 `/api/health` 与 `doctor_papers.py`
#:     能说清「检索侧现在打的是哪个地址、为什么不是 11434」。
_embed_url_choice_reason = ""


def embed_url_choice() -> Tuple[str, str]:
    """``(url, reason)`` —— 这次为什么用这个端点。``reason`` 为空表示用的默认。"""
    return resolve_embed_url(), _embed_url_choice_reason


def _embed_url_is_loopback(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        # ⚠ 白名单必须与 `app/backend/degradation.py:361` 一致。
        #   我第一版只抄了前三个，漏掉 `[::1]` —— 而 `urlparse` 对
        #   `http://[::1]:11450` 解析出的 hostname 就是 `::1`（实测），
        #   于是 IPv6 回环被判成「不是 loopback」⇒ 该回退时不回退。
        #   两个模块的白名单必须一起改。
        return host in ("127.0.0.1", "localhost", "::1", "[::1]")
    except (ValueError, TypeError, AttributeError):
        return False


def _embed_endpoint_alive(url: str, timeout: float = 1.5) -> bool:
    """嵌入后端的健康端点是否返回成功。"""
    import urllib.request
    from core.embed_limits import open_embed_request

    try:
        req = urllib.request.Request(url.rstrip("/") + "/health", method="GET")
        with open_embed_request(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:                                    # noqa: BLE001
        return False


def resolve_embed_url(explicit: Optional[str] = None,
                      probe_fallback: bool = True,
                      stop_event=None) -> str:
    """决定 embedding 后端打哪个地址。

    ## 为什么要它（2026-10-06 实测）

    `ollama_url` 原先是**构造函数默认值**，而两个真实调用点
    （`core/app.py:115`、`app/backend/chat.py:1471`）都**不传**它
    ⇒ 检索永远打 `11434`。

    而 `11434` 上跑的是官方 Ollama.app，在 Metal **设备拿不到**的
    执行上下文里会崩（`failed to allocate Metal buffer of 4096 bytes`
    —— 连 4 KB 都分不出来，所以不是显存不足）。

    ⇒ 于是会出现这个局面：**回填用 `--ollama` 显式传参打通了，
    库里躺着几万条向量，而检索侧一次都召不回来** ——
    `_embed_query` 返回 None，`retrieve()` 静默退化成纯 FTS，
    界面上一个字的降级提示都没有。
    这与「`chunk_basis` 区分不了有无正文」「端点能通 ≠ 有人在听」
    是同一族：**能力存在 ≠ 有人在用它**。

    ## 优先级（2026-10-07 扩）

    显式参数 > 环境变量 `PAPER_EMBED_URL` > **本机探测** > 默认 11434。

    ⚠ 探测**只发生在「用户什么都没配」时**：显式参数与环境变量是用户的
      决定，替他改掉就是擅自做主。默认 11434 连不上时依次试
      `_FALLBACK_EMBED_URLS`，通了就用它。

    ⚠⚠ 只探 **loopback**：环境变量可能指向远程机器，挨个去探那些地址
      等于替用户刷别人的服务（`app/backend/degradation.py:375`
      `embed_probe_target()` 已把这条写死）。

    ⚠ 默认值**仍是 11434**：绝大多数装法（双击 Ollama.app）就在那里，
      而探测只在它**连不上**时才发生 ⇒ 那些环境一个字节都没变。

    ⚠ 默认端点不可用时每次发现最多花 `1.5s × 候选数`。
      检索器只在真正请求查询向量时发现，构造与本地查询不联网。
      `probe_fallback=False` 关掉发现；`stop_event` 在各请求之间取消，
      取消后的结果不缓存。只记住成功的回退，不固化失败。

    ⚠ 只读环境变量、不读 FastAPI 配置：`indexer` 是独立层，
    引 `app.backend.config` 会成环（`core/app.py` 已经是
    `from indexer.search import PaperRetriever`）。要 UI 可配，
    应由 `chat.py` 那一侧把配置显式传进来。
    """
    global _embed_url_choice_reason, _embed_url_resolved_cache
    _embed_url_choice_reason = ""
    if explicit:
        return str(explicit).strip() or _DEFAULT_EMBED_URL
    import os
    env = (os.environ.get(EMBED_URL_ENV) or "").strip()
    if env:
        return env
    if not probe_fallback or not _embed_url_is_loopback(_DEFAULT_EMBED_URL):
        return _DEFAULT_EMBED_URL

    # ⚠ 缓存只在「什么配置都没给」这条路上生效，且**只存成功结果** ——
    #   存失败会让「后端稍后才起来」这件事再也发现不了（与
    #   `mod_not_applicable` 同一个陷阱：不可测状态被当成了「坏」）。
    cached = _embed_url_resolved_cache
    if cached is not None:
        _embed_url_choice_reason = cached[1]
        return cached[0]

    for cand in (_DEFAULT_EMBED_URL, *_FALLBACK_EMBED_URLS):
        if stop_event is not None and stop_event.is_set():
            return _DEFAULT_EMBED_URL
        alive = _embed_endpoint_alive(cand)
        if stop_event is not None and stop_event.is_set():
            return _DEFAULT_EMBED_URL
        if alive:
            if cand == _DEFAULT_EMBED_URL:
                return cand
            reason = ("默认 %s 不可用，已自动改用本机 %s"
                      % (_DEFAULT_EMBED_URL, cand))
            _embed_url_choice_reason = reason
            _embed_url_resolved_cache = (cand, reason)
            return cand
    return _DEFAULT_EMBED_URL


#: 探测成功后的结果缓存。``None`` = 还没探过。**只存成功**（见上）。
_embed_url_resolved_cache: Optional[Tuple[str, str]] = None


class PaperRetriever:
    """论文库检索器（满足 core.contracts.RetrieverLike）。"""

    def __init__(self, db_path: Optional[str] = None, embed_model: str = "bge-m3",
                 ollama_url: Optional[str] = None, *, require_existing: bool = False):
        if db_path is None:
            db_path = str(Path(current_db_path()).absolute())
        self.db_path = str(db_path) if Path(db_path).is_absolute() \
            else str(_ROOT / db_path)
        self._require_existing = require_existing
        self.embed_model = embed_model
        # 本地 FTS/矩阵检索不需要嵌入服务；构造时不承担网络发现的等待。
        self.ollama_url = resolve_embed_url(ollama_url, probe_fallback=False)
        self._discover_embed_url = not ollama_url and not (
            os.environ.get(EMBED_URL_ENV) or "").strip()
        # FTS 查询失败的痕迹。判不出精确命中时不能装作「精确」，
        # 也不该静默消失 —— 调用方可以据此说清「这条是放宽召回的」。
        self._fts_error = ""
        # ⚠ 2026-10-07：向量腿的失败原因。与 `_fts_error` 对称 ——
        #   没有它，「静默退化成纯 FTS」这件事没有任何地方说得出来。
        self._vector_error = ""
        # ⚠ 有没有**真的试过**一次向量检索。必须与 `_vector_error` 分开记：
        #   「没试过」时后者恒为空，而「没试过」与「试过且成功」在只看
        #   后者的时候**长得一模一样** ⇒ 面板会报「ok」。
        self._vector_attempted = False
        # ⚠⚠ 2026-10-22：向量腿跑在**快路**还是**慢路**。
        #
        # 为什么要有这一维：`numpy` 在**打包产物**里本来就有
        # （`dist/ResearchAssistant.app/Contents/Frameworks/numpy`，
        # 2.4.6），但**源码安装路径没有声明它** ⇒ 缺 numpy 时
        # `_vector_search` 静默退回逐条 Python 余弦（每条 ~98 µs）。
        # 真库实测（96 万向量）：快路 **7.2 s/查询** vs 慢路 **约 94 s/查询**。
        #
        # ⇒ 而这件事**界面上一个字都看不到**：面板只报「向量腿 ok/partial」
        # （那是「库里有没有向量」），**不报「这条腿跑在慢路上」**。
        # 这正是本项目反复治的那族假绿灯：后端知道，界面不说。
        # ⇒ 所以这里把它记下来，由 `index_status()` 带出去。
        self._vector_mode = _numpy_present() and "fast" or "slow"
        # 慢路的警告**同一个进程只喊一次**（见 `_vector_search`）。
        self._vector_warned = False
        # ⚠ D27：上一次向量检索里，被可读性闸门剔掉的候选数
        #   （0 = 没剔，或没跑过向量腿）⇒ 由 `retrieve()` 放进
        #   `semantic_status` ⇒ 界面能说清「剔了几个不可读的」。
        self._vector_dropped_unreadable = 0
        # ⚠⚠ D27 补：闸门**剔空**时有没有被放行（见 `_apply_readable_gate`）。
        #   ⚖ 为什么要有这个标记：闸门剔到**一个不剩**时，向量腿会返回空 ⇒
        #   **整次检索归零**（连 FTS 腿也没命中时）⇒ 用户问了一个明明有语义
        #   匹配的问题，界面却显示「没找到」⇒ ⇒ 退路是「宁可给短块，也不要给空」。
        #   ⚖ 但**放行**这件事必须**单独上报** ⇒ 否则界面会把「给的是短块」
        #   说成「给的是筛过的正文」⇒ 那正是这个守卫要防的谎。
        self._vector_gate_relaxed = False
        # 参考文献块的 id 集，惰性填。见 _reference_chunk_ids。
        self._ref_ids = None
        # 该缓存对应的 `MAX(chunks.id)` 哨兵 —— 库新增块就自动重建。
        self._ref_sig = None
        # ⚠ 候选级参考段判定的失败痕迹（热路径用的那个，见
        # `_reference_ids_among`）。空串 = 没失败过。
        self._ref_error = ""
        # ⚠ 纯引文块候选判定的失败痕迹（热路径用的那个，见
        # `_pure_citation_ids_among`）。空串 = 没失败过。
        self._cite_error = ""
        # ⚠ 2026-10-06：认出来的后端（None = 还没认）。见 `_backend`。
        self._backend_cache = None
        self._backend_at = 0.0

    # ── 统一数据库连接 ──

    _BUSY_TIMEOUT_MS = 60_000
    _SEMANTIC_BATCH_ROWS = 16_384

    def _connect(self) -> sqlite3.Connection:
        """统一打开论文库连接：设 `timeout=60.0` 与 `PRAGMA busy_timeout = 60000`。

        不用 `mode=ro` URI：WAL 库只拷 `.db`、缺少 `-shm` 旁文件时，
        `mode=ro` 会直接抛 `OperationalError`（曾导致 `_drop_unreadable_candidates`
        静默跳过可读性闸门）。本类使用 `mode=rw` 打开已有文件，避免检索创建空库。
        """
        path = str(self.db_path)
        file_path = path != ":memory:" and not path.startswith("file:")
        target = existing_database_uri(path) if file_path else path
        conn = sqlite3.connect(
            target,
            timeout=self._BUSY_TIMEOUT_MS / 1000.0,
            uri=file_path or path.startswith("file:"),
        )
        try:
            conn.execute("PRAGMA busy_timeout = %d" % self._BUSY_TIMEOUT_MS)
        except Exception:
            conn.close()
            raise
        return conn

    # ── 后端识别 ──

    def _numpy_or_none(self):
        """拿 numpy；**并把快路/慢路记下来**（慢路出声一次）。

        ⚠⚠ 2026-10-22 加。缺 numpy 时向量腿**结果完全正确**，
        只是**慢 13 倍**（真库 96 万向量：快路 7.2 s/查询 vs 慢路约 94 s）。
        而以前这里是**静默**的 ⇒ 面板报「向量腿 ok」、用户等 1 分半钟。
        ⇒ 慢路必须**自己出声**，且**同一个进程只喊一次**。
        """
        try:
            import numpy as _np
        except Exception:          # noqa: BLE001
            _np = None
        self._vector_mode = "fast" if _np is not None else "slow"
        if _np is None and not self._vector_warned:
            self._vector_warned = True
            print("[search] ⚠ 缺 numpy ⇒ 向量腿退回逐条 Python 余弦"
                  "（慢路：真库 96 万向量实测约 94 秒/查询，"
                  "有 numpy 时约 7 秒）。"
                  "装上：pip install 'numpy>=2.0'")
        return _np

    def vector_leg_mode(self) -> Dict[str, Any]:
        """向量腿跑在**快路**还是**慢路** —— 界面必须能看见这件事。

        返回：
            {"mode": "fast"|"slow", "detail": "…"}
        ⚠ **不许省掉 `detail`**：单看 `mode: "slow"` 没人知道慢在哪、
          更不知道慢多少倍；而「慢 13 倍」这个数字是**实测**的
          （真库 96 万向量 × 1024 维，2026-10-22），
          不是估算 —— 换库/换模型后要重测。
        """
        fast = _numpy_present()
        detail = ("numpy 可用 ⇒ 向量腿走矩阵路径"
                  "（实测真库 96 万向量：冷启动第一次约 2.5 秒，"
                  "热路径约 2.8 秒）") if fast else (
            "**缺 numpy** ⇒ 向量腿退回逐条 Python 余弦"
            "（实测真库 96 万向量约 94 秒/查询，而有 numpy 时约 2.5~7 秒；"
            "**结果完全正确**，但慢一个数量级以上）。"
            "装上：pip install 'numpy>=2.0'")
        return {"mode": "fast" if fast else "slow", "detail": detail}

    def _backend(self, max_age: float = 60.0):
        """认出 `ollama_url` 上跑的是哪一种后端，**带缓存**。

        ## 为什么检索侧也要认（2026-10-06）

        原来只有**探针**认后端，而真正发查询的 `_embed_query` 硬编码
        `self.ollama_url + "/api/embeddings"`。于是：

        · 用户在 Finder 里双击 Ollama.app（官方装法）→ 11434 是 ollama
          → 硬编码恰好对，**一切正常**；
        · 用户跑的是 llama-server（`--device none`，纯 CPU）→ 11434 上是
          llama-server，它的 `/api/embeddings` 回 **404**，
          而 404 **不是「太长」** ⇒ 阶梯降级立刻停止 ⇒
          `_embed_query` 返回 None ⇒ 静默退化成纯 FTS。

        ⇒ 同一个软件，同一个端口，**装法不同 ⇒ 语义检索无声地没了**，
          而界面上一个字的解释都没有。这正是本项目反复治的那族。

        ## 为什么缓存

        `detect_backend` 要发 1~2 次 HTTP。检索是**每条消息一次**的，
        每条多两个来回不可接受 ⇒ 缓存 `max_age` 秒。
        用 TTL 而不是永不失效：后端可能中途被停掉/换掉，
        缓存太久就会一直对着一个死端口说话。
        """
        import time as _time
        now = _time.time()
        if self._backend_cache is not None and now - self._backend_at < max_age:
            return self._backend_cache
        if self._discover_embed_url and self.ollama_url == _DEFAULT_EMBED_URL:
            # 无服务时不固化失败，后端识别缓存过期后仍能发现稍后启动的服务。
            self.ollama_url = resolve_embed_url()
        try:
            from core.embed_limits import detect_backend
            be = detect_backend(self.ollama_url)
        except Exception:                      # noqa: BLE001 —— 探测失败不该让检索崩
            be = None
        self._backend_cache = be
        self._backend_at = now
        return be

    # ── embedding（失败返回 None → 退化为纯 FTS）──

    def has_embeddings(self, paper_scope="", section="") -> bool:
        """库里有没有任何向量。

        为什么要先问：2026-10-01 实测，真实库 `embeddings` 表 **0 行** ——
        向量那条腿从来没建过。但 `retrieve()` 每条查询仍然无条件 POST 一次
        ollama `/api/embeddings`，拿到 embedding 后再查一张空表，
        结果必然是空，白跑一趟。

        后果有两层：
          1. ollama 起着但没拉嵌入模型时，每条消息多一次 15 秒超时的往返；
          2. 明明是纯 FTS 检索，`source` 却会写成 "fts"（这个是对的），
             但系统对外宣称的是「混合检索」—— 名不副实。
        问一句「库里有向量吗」，两种情况都省掉了。
        """
        try:
            if not self.db_path or not Path(self.db_path).exists():
                return False
            conn = self._connect()
            try:
                names = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
                if "embeddings" not in names:
                    return False
                # ⚠ 2026-10-01 修：原来是 `SELECT 1 FROM embeddings LIMIT 1`
                # —— 只问「表里有没有行」，不问 model。
                # 而 `_vector_search` 是 `WHERE model=?` 过滤的：
                # 库里存的是别的模型的向量时，这里照样返回 True，
                # 于是白白多跑一次 ollama 往返，然后 `_vector_search`
                # 返回空 —— 向量腿一条都没召回，source 却写 "vector+fts"。
                scope_sql, scope_args = _embedding_scope_clause(paper_scope, section)
                if scope_sql:
                    return bool(conn.execute(
                        "SELECT 1 FROM embeddings WHERE model=?" + scope_sql + " LIMIT 1",
                        (self.embed_model, *scope_args)).fetchone())
                return bool(conn.execute(
                    "SELECT 1 FROM embeddings WHERE model=? LIMIT 1",
                    (self.embed_model,)).fetchone())
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return False

    def _embed_query(self, query: str, timeout: Optional[float] = None) -> Optional[List[float]]:
        """取查询的向量。**先认后端，再按后端选端点与载荷形状。**

        ⚠ 2026-10-06 改。原来这里硬编码 `/api/embeddings` + `{"prompt"}`
        （ollama 原生形状），于是 llama-server 那条 CPU 路**完全用不上** ——
        它只认 `/v1/embeddings` + `{"input":[...]}`。

        ⚠ 截断口径在 `core.embed_limits`（阶梯降级），
        不再是这里写死的 `[:2000]` —— 那个数在三处各写一份，其中
        `backfill_embeddings.py` 原本**压根没写**。
        """
        from core.embed_limits import embed_one, HARD_INPUT_CHARS
        self._vector_attempted = True     # 「试过」与「结果如何」分开记
        try:
            # 子问题共享本轮已探测的后端；预算内不再探测或阶梯重试。
            be = self._backend_cache if timeout is not None else self._backend()
            if timeout is not None and be is None:
                self._vector_error = "没有本轮可复用的嵌入后端"
                return None
            if be is not None and be.kind not in ("ollama", "llama-server"):
                # ⚠ 2026-10-07：记下**是哪一道不过**，不再静默退化。
                #   紧邻的 FTS 那条腿有 `self._fts_error` 会解释自己，
                #   向量腿原来两个 `return None` 都不出声 ⇒ 同一个类里
                #   一条腿能自证、一条不能。真库实测：`/api/papers/stats`
                #   报 `vector: ok / rows 17008`，而默认配置（打 11434，
                #   本机 ollama 的 Metal 拿不到）下 `retrieve()` 静默
                #   退化成纯 FTS —— 17008 条向量一条都没召回，面板却显示 ok。
                self._vector_error = "embedding 后端 %s 不可用（%s）：%s" % (
                    self.ollama_url, be.kind, (be.error or ""))
                return None
            endpoint = be.endpoint if be is not None else "/api/embeddings"
            oai = be.oai if be is not None else False
            bounded = {"ladder": (HARD_INPUT_CHARS,)} if timeout is not None else {}
            vec, _clipped, err = embed_one(
                self.ollama_url + endpoint, self.embed_model, query,
                timeout=EMBED_QUERY_TIMEOUT if timeout is None else max(0.001, timeout),
                oai=oai, **bounded)
            if vec is None:
                self._vector_error = "查询向量失败（%s%s）：%s" % (
                    self.ollama_url, endpoint, (err or "（后端没给原因）"))
                return None
            self._vector_error = ""      # 成功要清干净，否则一次失败会永久显示
            return vec
        except Exception as e:
            self._vector_error = "查询向量异常（%s）：%s: %s" % (
                self.ollama_url, type(e).__name__, str(e)[:120])
            return None

    def _vector_search(self, qvec: List[float], limit: int = 30,
                       paper_scope="", section="", exclude_chunks=()) -> List[int]:
        """向量余弦 top-N（返回 chunk_id 排名）。

        ## 为什么必须是矩阵乘法而不是 Python 循环（2026-10-03 实测）
        原来是 `SELECT chunk_id, vector FROM embeddings` **全量取出**、
        再逐行 `_unpack` + `_cosine`（纯 Python）。真库实测每条向量约
        **98 微秒**，而真库有 **51958 块 × 1024 维** ⇒

            每次提问光余弦 ≈ 51958 × 98µs ≈ **5.1 秒**
            外加每次把 213 MB blob 读进来、瞬时展开成 51958 个 1024 维
            Python 列表（1 GB 量级的对象）

        换句话说：**回填向量这件事本身是安全的，但配上这条实现就是灾难** ——
        每次提问 +5 秒，而提问是这个 App 的主入口。docstring 里原来那句
        「数据量大后换 sqlite-vss / hnswlib」就是承认了这一点；
        实测表明连「先跑起来」都做不到，所以直接上 numpy（本地与
        打包产物里都已有 numpy 2.4.6，**不新增依赖**）。

        ## 语义**不许**变
        · 维度不同的向量**跳过**而不是记 0 分（2026-10-01 的修复，见下）
        · 分数口径与 `_cosine` 完全一致（两边归一化后点积；零向量记 0）
        · 排序**并列时按原来的行序**（Python 的 sort 稳定；`argsort`
          默认 quicksort 不稳定 ⇒ 必须显式 `kind='stable'`）——
          否则同分 chunk 的名次会随机跳变，而 RRF 是按名次融合的
        · 没有 numpy 时退回原来的 Python 循环（慢，但语义相同）
        """
        conn = self._connect()
        try:
            # ⚠⚠ 必须把**行自己的 `dim`** 一起取出来（2026-10-09）。
            #   我第一版只按**查询向量**的 `qdim` 去 `len(blob)` 反推精度 ——
            #   而「靠长度区分 fp32/fp16」**只在 dim 正确时成立**：
            #   20 字节在 qdim=5 下是合法 fp32、在 qdim=10 下是合法 fp16。
            #   于是「维度不符的向量」被当成了**合法 fp16**，
            #   `test_维度不符的向量被跳过而不是打0分` 当场红 ——
            #   错的不是判据，是我的推理。
            #   ⇒ 正确顺序：**先用行自己的 dim 校验 blob**（这一步无歧义），
            #   再拿它和 qdim 比（这一步判定可比性）。
            scope_sql, scope_args = _embedding_scope_clause(
                paper_scope, section, exclude_chunks)
            rows = conn.execute(
                "SELECT chunk_id, vector, dim FROM embeddings WHERE model=?" + scope_sql,
                (self.embed_model, *scope_args)).fetchall()
        except sqlite3.OperationalError as exc:
            self._vector_error = "读取向量失败：%s" % exc
            return []
        finally:
            conn.close()
        if not rows:
            return []
        # ⚠ 2026-10-01 修：原来无条件对每一行算 `_cosine`，
        # 而 `_cosine` 在维度不等时**返回 0.0**（不是跳过）。
        # 后果比「向量腿空转」更糟：换过嵌入模型但 dim 恰好不同的库，
        # 会返回 30 条全是 0 分的 chunk，它们照样进 rrf_fuse ——
        # 等于往榜单里塞 30 条噪音，把真正的命中挤出去。
        # 维度不同的向量之间**根本不可比**，必须跳过而不是记 0 分。
        qdim = len(qvec)
        _np = self._numpy_or_none()

        if _np is not None:
            # 两道门，顺序不能反：① blob 与**它自己的 dim** 对不对得上
            #   （fp32/fp16 都认，且这一步无歧义）；② 这个 dim 是不是 qdim。
            # ⚠ 原来这里是 `if len(blob) // 4 == qdim` —— **只认 fp32**，
            #   存成 fp16 后全部向量被当成「维度不符」静默跳过。
            keep = [(cid, blob) for cid, blob, rdim in rows
                    if rdim == qdim and _embed_codec.blob_matches_dim(blob, rdim)]
            skipped = len(rows) - len(keep)
            if skipped:
                print(f"[search] 跳过 {skipped} 条维度不符（期望 {qdim}）的向量 —— "
                      f"库里的向量与 {self.embed_model} 不可比")
            if not keep:
                return []
            # ⚠⚠ 解码完就**放掉 blob**（2026-10-22 实测加）。
            #
            # 为什么要放：`rows`（fetchall）与 `keep`（过滤后的列表）**两份**
            # 都握着每个 blob 的引用 ⇒ 真库 96 万条 × 2048 B = **1.97 GB**
            # 在矩阵建好之后**仍然常驻**，而那之后一个字节都用不上了。
            # 本机 16 GB 实测：不放的时候，向量腿一次查询的常驻内存
            # 约 6 GB（2 GB blob + 3.94 GB 矩阵）⇒ 与别的进程抢内存时
            # 直接把机器拖进换页（实测 swap 顶到 15 GB）。
            #
            # ⚠ 只放 blob，**不缩矩阵**：矩阵还要给 `_cosine_scores` 用。
            #   真正的解法是「边解码边打分」（不建整块矩阵），那是另一件事，
            #   本轮没做 —— 别把这一处当成「内存问题解决了」。
            ids = [cid for cid, _ in keep]
            n_keep = len(keep)
            # 预分配再逐行拷贝：比 b''.join(blobs) 少一份 213 MB 的中间副本
            mat = _np.empty((n_keep, qdim), dtype=_np.float32)
            for i, (_cid, blob) in enumerate(keep):
                mat[i] = _embed_codec.unpack_np(blob, qdim, _np)
            del rows, keep
            scores = _cosine_scores(mat, _np.asarray(qvec, dtype=_np.float32))
            # ⚠⚠ **可读性闸门**（D27 · 用户 2026-10-22 拍板）：向量腿的候选里
            #   **「小节标题碎片」不进结果**。
            #   ⚖ 实测（副本 · 15 条查询 · top_k=10）：向量腿召回的块
            #     **只有 81.9% 能直接读**（纯 FTS 96.6%）· 短块 **16.8% vs 0%**
            #     ⇒ `mixture of experts` 那条查询**向量腿 10 块里 0 块能直接读**。
            #   ⇒ ⇒ 先取一个**更深的窗口**，剔掉不可读的，再截到 limit。
            window = min(n_keep, max(int(limit) * _VECTOR_CANDIDATE_FACTOR,
                                      int(limit) + 30))
            order = _np.argsort(-scores, kind="stable")[:window]
            cand = [int(ids[i]) for i in order]
            # stable：并列时保持**行序**，与原来的 `sort(key=-score)` 一致
            return self._apply_readable_gate(cand, int(limit))

        scored = []
        skipped = 0
        for cid, blob, rdim in rows:
            if rdim != qdim or not _embed_codec.blob_matches_dim(blob, rdim):
                skipped += 1
                continue
            scored.append((cid, _cosine(qvec, _unpack(blob, qdim))))
        if skipped:
            print(f"[search] 跳过 {skipped} 条维度不符（期望 {qdim}）的向量 —— "
                  f"库里的向量与 {self.embed_model} 不可比")
        scored.sort(key=lambda x: -x[1])
        # ⚠ 同一条路**也要**过可读性闸门 ⇒ 否则「结果长什么样」会**取决于
        #   装没装 numpy**（快路 7 秒 / 慢路 94 秒 ⇒ 两条路给不同结果）。
        window = min(len(scored), max(int(limit) * _VECTOR_CANDIDATE_FACTOR,
                                      int(limit) + 30))
        cand = [int(cid) for cid, _ in scored[:window]]
        return self._apply_readable_gate(cand, int(limit))

    def _apply_readable_gate(self, cand, limit):
        """过可读性闸门，并保证**剔不空**（D27 · 2026-10-22 补）。

        ## 为什么要有这一层

        ⚠⚠ 闸门只做「剔掉 `short`/`empty`」这一件事 ⇒ 剔到**一个不剩**时，
        向量腿返回空 ⇒ ⇒ **整次检索归零**（FTS 腿也没命中的那次）
        ⇒ ⇒ 用户问了一个明明有语义匹配的问题，界面却显示「没找到」
        ⇒ ⇒ **那比给几个短块糟糕得多**（没有来源的回答等于编）。

        ⚖ 所以这里加一条不变量：**闸门不许把这一腿变成空的**。
        ⚖ 剔到空 ⇒ 放行剔之前那份（按分数序）⇒ 并把 `gate_relaxed` 置真。

        ⚖⚠ **放行必须单独上报**（`semantic_status["gate_relaxed"]`）
        ⇒ 不许把它混进「向量腿 ok」里 ⇒ 否则界面会把「给的是短块」
        说成「给的是筛过的正文」⇒ **这正是这个守卫要防的谎**。

        ⚖ **退路放在这里，不放在 `_drop_unreadable_candidates` 里**
        ⇒ 后者保持一个干净的「剔 short/empty」契约
        ⇒ ⇒ 判据 `test_变异_把math也一起挡掉时判据必须能分辨` 才有牙齿。

        ⚖ 实测（真库）：向量腿候选里短块约 16.8% ⇒ 剔完几乎不会空
        ⇒ ⇒ **这条退路在真库上基本不触发** ⇒ 它是**兜底**，不是常态。
        """
        self._vector_gate_relaxed = False
        kept = self._drop_unreadable_candidates(cand, limit)
        if kept or not self._vector_dropped_unreadable:
            return kept
        # ⚠ 剔空了 ⇒ 放行剔之前那份（**不重跑向量扫描**：快路一次 ~7.2 s）
        self._vector_gate_relaxed = True
        return list(cand)[:int(limit)]

    def _drop_unreadable_candidates(self, chunk_ids, limit):
        """剔掉「**不是可读正文**」的向量腿候选（D27 · 用户 2026-10-22 拍板）。

        ## 为什么

        实测（副本 · 15 条查询 · top_k=10 · 口径 `core.chunk_quality`）：

            能直接读（body）  向量腿 81.9%  vs  纯 FTS 96.6%
            短块（short）     向量腿 16.8%  vs  纯 FTS 0%

        ⇒ 向量腿**拓宽了召回面**，但**排出来的位次里塞着标题碎片**
        ⇒ 而用户要的是「**能直接读下去、能直接引用**的正文段落」。

        ## 三条不许

        1. ⛔ **只剔 `short` / `empty`；`math` 不剔** ——
           账本 D14 实测：全库含 C0 控制字符的块里 **401/407（98.5%）**
           剥掉抽取痕迹后是**正常散文** ⇒ 剔它等于扔好内容。
           （展示侧的判决已经是 `is_unquotable`，**不靠分类**。）
        2. ⛔ **不许**用「长度 < N」当闸门 —— 账本已记：短块里 **3.37%**
           是**有信息量**的小节标题（`## 2 Preliminary`），真残骸只占 **1.29%**
           ⇒ 一刀切会连真标题一起扔 ⇒ 这里用仓里**唯一那份**分类
           （`core/chunk_quality.classify_chunk`）。
        3. ⚠ **读不到块正文 ⇒ 不筛**（而不是「当作已筛过」）⇒
           也不许把读不到说成筛过了。

        ## 可见性

        剔了多少条**记在** `self._vector_dropped_unreadable`
        ⇒ 由 `retrieve()` 放进 `semantic_status` ⇒ 界面能说清
        「向量腿剔掉了 N 个不可读的候选」。
        """
        # ⚠⚠⚠ 2026-10-22 补改：**用精确判据 `is_unquotable`，不用 `classify_chunk`**
        #   ⚖ 原来写的是 `classify_chunk(...) in (KIND_SHORT, KIND_EMPTY)`
        #   ⇒ 而 `KIND_SHORT` 那一档是**长度驱动**的（`len < 40` ⇒ short）
        #   ⇒ ⇒ 闸门实际在做的，是**「长度 < 40 就剔」**
        #   ⇒ ⇒ **这正是账本明令不许的那一刀**：
        #      「⛔ **不许**用「长度 < N」当闸门 …… 一刀切会连真标题一起扔」
        #   ⇒ ⇒ 而且 `core/chunk_quality.py` 自己写着：
        #      「⚖ `KIND_SHORT` 把两件事合在一起：①「太短（< 40 字）」②「像编号小节标题」
        #        …… 目标里点名要剔的是**小节标题碎片**，**不是**「所有短块」——
        #        一句 30 字的真句子（「实验在 ImageNet 上达到 76.1%。」）**是能引用的**」
        #   ⇒ ⇒ **可测证据**：按旧规则，上游 `tests/indexer/` 有 **6 条**判据变红
        #      （实测：`test_question_coverage.py` / `test_parameter_evidence.py`）
        #      ⇒ 被剔掉的正是「Inputs are perturbed observations.」这种**真句子**
        #      ⇒ ⇒ 那 6 条红**不是**判据写错了，**是闸门误伤正文**。
        #   ⚖ `is_unquotable` = 空块 ∨ 剥掉抽取标记后什么都不剩 ∨ **整块就是一行小节标题**
        #   ⇒ 正是用户要的那一刀（「不是小节标题碎片」）
        #   ⇒ 且它**刻意不含 `KIND_REFERENCE`**（混块里有 70.8 万字真正文）
        from core.chunk_quality import is_unquotable
        self._vector_dropped_unreadable = 0
        if not chunk_ids:
            return []
        if not self.db_path or not Path(self.db_path).is_file():
            return list(chunk_ids)[:int(limit)]
        try:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, text, section FROM chunks WHERE id IN (%s)"
                    % ",".join("?" * len(chunk_ids)),
                    [int(c) for c in chunk_ids]).fetchall()
            finally:
                conn.close()
        except (sqlite3.Error, OSError, TypeError, ValueError):
            # ⚠ 读不到 ⇒ **不筛**，也不谎称筛过（上面第 3 条不许）
            return list(chunk_ids)[:int(limit)]
        unquotable = {int(r[0]): is_unquotable(r[1], r[2]) for r in rows}
        kept, dropped = [], 0
        for cid in chunk_ids:
            u = unquotable.get(int(cid))
            # ⚠ 块查不到（u is None）⇒ **保留**（不因读不到就丢结果）
            if u is None or not u:
                kept.append(int(cid))
            else:
                dropped += 1
        self._vector_dropped_unreadable = dropped
        return kept[:int(limit)]

    # ═══════════════════ 语义排序：按**论文**聚合的余弦 ═══════════════════

    def semantic_paper_scores(self, query_text: str
                              ) -> Tuple[Dict[str, float], Dict[str, Any]]:
        """查询文本 → `{paper_id: 该篇最相似块的余弦}`，供界面按语义排序。

        与 `_vector_search` 的区别只有一个，但很关键：
            `_vector_search` → 按**块**排，返回 chunk_id
            本方法        → 按**论文**排，返回 paper_id 与分数

        ## 为什么单独写而不是让 `_vector_search` 多返回个分数
        它是面板排序（`sort=interest`）要的东西，面板天然按论文去重。
        `_vector_search` 上面挂着 4 条变异自测的锚点
        （`tests/indexer/test_mutation_guard.py`），动它就要再重指一次，
        而「两处筛选逻辑写得像就该漂移」—— 所以这里**各写各的**，
        另配一条判据 `test_两条语义腿跳过的行完全一致` 钉住它们不许分叉。

        ## ⚠⚠ 绝不静默返回空 dict
        「后端不可用」和「库里没有相关论文」都表现为空 dict，
        而调用方对二者的处置完全相反（前者要提示去配后端，后者正常显示空列表）。
        ⇒ 一律带上 `status`，`state` 取值：
            ``ok``          拿到了分
            ``no_backend``  嵌入后端不可用（`status["error"]` 有原话）
            ``no_vectors``  后端正常但库里没有这个模型的向量
        """
        status: Dict[str, Any] = {
            "state": "ok",
            "model": self.embed_model,
            "embed_url": resolve_embed_url(),
            "error": None,
            "scored_papers": 0,
        }
        qvec = self._embed_query(query_text)
        if qvec is None:
            status["state"] = "no_backend"
            status["error"] = (self._vector_error
                               or "拿不到查询向量（嵌入后端不可用或超时）")
            return {}, status

        qdim = len(qvec)
        _np = self._numpy_or_none()
        qvec_arr = _np.asarray(qvec, dtype=_np.float32) if _np is not None else None
        batch_size = max(1, int(self._SEMANTIC_BATCH_ROWS))

        best: Dict[str, float] = {}
        total_rows = 0
        kept_total = 0

        # ⚠ 分批拉取并立刻释放 batch/keep/mat，避免百万级库上同时驻留
        #   全量 blob 列表（~2GB）+ 全量 float32 矩阵（~4GB）打爆 6GB 峰值内存。
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT e.chunk_id, c.paper_id, e.dim, e.vector "
                "FROM embeddings e JOIN chunks c ON c.id = e.chunk_id "
                "WHERE e.model=?", (self.embed_model,))
            while True:
                rows = cur.fetchmany(batch_size)
                if not rows:
                    break
                total_rows += len(rows)
                if _np is not None:
                    # ⚠ 逐行 Python 余弦在这套库上是 **6.5 秒**（实测 73447 行），
                    #   而同样的活走 numpy 矩阵是 **0.35 秒** —— 差 19 倍。
                    #   面板每次翻页都要排序，所以这里必须走矩阵，不能图省事写循环。
                    keep = [(pid, blob) for _cid, pid, rdim, blob in rows
                            if rdim == qdim and _embed_codec.blob_matches_dim(blob, rdim)]
                    del rows
                    if not keep:
                        continue
                    kept_total += len(keep)
                    pids = [pid for pid, _ in keep]
                    mat = _np.empty((len(keep), qdim), dtype=_np.float32)
                    for i, (_pid, blob) in enumerate(keep):
                        mat[i] = _embed_codec.unpack_np(blob, qdim, _np)
                    del keep
                    scores = _cosine_scores(mat, qvec_arr)
                    del mat
                    uniq = list(dict.fromkeys(pids))          # 去重且保序
                    # ⚠⚠ 建一张 pid→下标 的表，避免 uniq.index(p) 的 O(n²) 退化。
                    pos = {p: i for i, p in enumerate(uniq)}
                    assert len(pos) == len(uniq), "去重后长度变了，说明 pids 有重复"
                    idx = _np.fromiter((pos[p] for p in pids),
                                       dtype=_np.intp, count=len(pids))
                    out = _np.full(len(uniq), -_np.inf, dtype=_np.float32)
                    # 每篇取**最大**块余弦：`np.maximum.at` 才是「重复下标取最大」，
                    # 直接用 scores.max() 会把不同篇的分数混在一起。
                    _np.maximum.at(out, idx, scores)
                    del pids, idx, scores
                    for p, v in zip(uniq, out):
                        fv = float(v)
                        prev = best.get(p)
                        if prev is None or fv > prev:
                            best[p] = fv
                    del uniq, pos, out
                else:
                    for _cid, paper_id, rdim, blob in rows:
                        # ⚠ 两道门，顺序不能反：先用**行自己的 dim** 校验 blob
                        #   （无歧义），再拿它和 qdim 比。与 `_vector_search` 同序。
                        if rdim != qdim or not _embed_codec.blob_matches_dim(blob, rdim):
                            continue
                        kept_total += 1
                        s = _cosine(qvec, _unpack(blob, qdim))
                        pid = str(paper_id)
                        if pid not in best or s > best[pid]:
                            best[pid] = s
                    del rows
        except sqlite3.OperationalError as e:
            # ⚠⚠ 别把异常一律说成「表不存在」：实测踩过 ——
            #   这里原来写成 `c.chunk_id`（chunks 的主键叫 `id`，没有这一列），
            #   抛的是「no such column」，而我报的是「库里没有 embeddings 表
            #   或 chunks 表」⇒ **报错文案把根因换成了一个更好懂但不相关的说法**，
            #   照着它去查表结构的人会被带偏。把原话带上。
            status["state"] = "no_vectors"
            status["error"] = "读向量失败：%s（检查 embeddings/chunks 表结构）" % e
            return {}, status
        finally:
            conn.close()

        if not total_rows:
            status["state"] = "no_vectors"
            status["error"] = "库里没有 %s 的向量" % self.embed_model
            return {}, status
        if not kept_total:
            status["state"] = "no_vectors"
            status["error"] = ("库里 %d 条向量与查询维度 %d 不可比"
                               % (total_rows, qdim))
            return {}, status
        status["scored_papers"] = len(best)
        return best, status

    def _fts_search(self, query: str, limit: int = 30, paper_scope: str = "",
                    section: str = "", *, bridge_matches: Optional[Dict[int, str]] = None) -> List[int]:
        """FTS5 全文：精确短语 + 放宽前缀两路，按精确优先的顺序拼在一起。

        精确那一路必须排在前面：前缀通配会把「扩散模型可控生成」这类
        长查询救回来，但代价是召回变宽。若放宽路排在前面，原本逐字精确
        命中的强结果会被一堆弱结果挤下去，排序质量反而变差。

        `paper_scope` 透传给**两路**（见 `_scope_clause` 的说明）：
        漏掉任何一路的后果都是"作用域内 0 命中时全库照样返回结果"。
        """
        bridge_options = {"bridge_matches": bridge_matches} if bridge_matches is not None else {}
        exact = self._fts_exact(query, limit, paper_scope, section, **bridge_options)
        relaxed = self._fts_relaxed(query, limit, paper_scope, section, **bridge_options)
        # 放宽路里已经在精确结果中的 chunk 不重复计入（保留精确路的位次）
        return exact + [cid for cid in relaxed if cid not in set(exact)]

    # ── 索引可用性探针 ──
    #
    # 为什么要专门加：`_fts_exact` / `_fts_relaxed` 里的
    # `except Exception: return []` 会把**四种完全不同**的情况
    # 一起吞成同一个空列表 —— 索引表没建、FTS 查询语法错、
    # 数据库锁住、以及真的没命中。现象全一样：搜不到论文。
    # 而「索引没建」的修法是重新导入，「没命中」是正常结果。
    #
    # 这个方法让调用方在 0 命中时能分清是哪一种，不用猜。
    def index_status(self) -> Dict[str, Any]:
        """FTS 索引能不能用。返回 {"ok": bool, "state": str, "detail": str}。

        state 取值：
          ok        索引可用
          no_db     数据库文件打不开
          no_schema chunks 表都没有
          empty     库是空的（0 篇，从没导入）
          no_fts    chunks_fts 表缺失
          stale     有 chunk 但 FTS 一行都没有（导入时没建索引）
          error     探针自己炸了
        """
        import sqlite3

        def _vector_leg(con, names, backend_url) -> Dict[str, Any]:
            """向量腿的状态。**每条返回路径都要带上它** ——
            我第一版只加在 `ok` 那一条上，于是空库/无表等路径
            `ret["vector"]` 直接 KeyError —— 「没有这个键」与
            「这个键说这条路坏了」在消费方眼里长得一样。
            """
            # ⚠⚠⚠ 2026-10-13 实测抓到的：**占位默认值不能当成地址印出去。**
            #
            # `PaperRetriever.__init__` 走的是
            #   `resolve_embed_url(ollama_url, probe_fallback=False)`
            # ⇒ 用户什么都没配时，**这一句先给回占位默认值**；
            #   真正的地址要到**首次查询嵌入**时（`__init__` 之外的那段
            #   惰性发现）才被替换。
            #
            #   真机实测：首次检索前 `localhost:11434`，
            #             一次检索后 `127.0.0.1:11450`。
            #   ⇒ **任何在首次检索之前读 `index_status()` 的消费者
            #     （`/health`、论文库面板）拿到的都是那个占位值**，
            #     而它不是实际会用的地址。
            #
            #   `backend_probed=False` 那一栏提醒的是「**没探**」，
            #   但它管不住 `backend` 这一栏 —— 那一栏**印出了一个
            #   具体的、带端口的、看起来很真的地址**。
            #   ⚠ **「少一个维度而不说」的反面：说了「没探」，
            #     却仍然印了一个会误导的地址。**
            #
            # ⇒ 占位值一律报 `None`：**「还没定下来」与「定成了这个」
            #   在消费方眼里长得一样，而只有后者会被当真。**
            placeholder = (backend_url == _DEFAULT_EMBED_URL)
            out: Dict[str, Any] = {"state": "unknown", "rows": 0,
                                   "backend": None if placeholder else backend_url,
                                   "backend_placeholder": placeholder,
                                   # ⚠⚠ 2026-10-22 加的一维：**这条腿跑在快路
                                   #   还是慢路**。缺 numpy 时向量腿退回逐条
                                   #   Python 余弦（结果对，慢 13 倍），
                                   #   而这一维**每条返回路径都得带上** ——
                                   #   放在初始 `out` 里 ⇒ 不用逐个 return 补。
                                   #   理由同上面「占位地址不能印出去」：
                                   #   **少一个维度而不说，就是把部分结论
                                   #   渲染成完整结论**（面板只报「库里有没有
                                   #   向量」，不报「这条腿慢 13 倍」）。
                                   **self.vector_leg_mode(),
                                   # ⚠⚠⚠ 这一路**刻意不探后端**，
                                   #   而面板那一路探（`library.py::
                                   #   _probe_embed_backend`）⇒ 同一个库
                                   #   两边可以给**不同**的 state。
                                   #   那是 2026-10-07 加第三维时**新引入**的
                                   #   分歧（实测：面板 busy、这里 partial）。
                                   #
                                   #   为什么 `/health` 不探：探针最坏要
                                   #   `5s + 15s`（真的发一次推理请求），
                                   #   而 `/health` 是**进程健康检查**，
                                   #   启动自检与监控每分钟打一次 ——
                                   #   让它为「嵌入后端慢」挂 15 秒，
                                   #   等于用进程健康去表达一条业务诊断。
                                   #
                                   #   ⇒ 代价是这两处**不能**声称同口径。
                                   #   所以必须明说「我没探」：
                                   #   否则 `/health` 的 `partial` 会被读成
                                   #   「向量腿的全部状况」，而它其实只看了库里有多少向量。
                                   #   **少一个维度而不说，就是把部分结论渲染成完整结论。**
                                   "backend_probed": False}
            if con is None or "embeddings" not in (names or set()):
                out["state"] = "missing"
                return out
            try:
                rows = int(con.execute(
                    "SELECT COUNT(*) FROM embeddings WHERE model=?",
                    (self.embed_model,)).fetchone()[0] or 0)
                out["rows"] = rows
                # ⚠⚠ 状态**不许**在这里自己判 —— 2026-10-07 实测：
                #   这一份和 `app/backend/library.py::_index_legs` 曾各写一遍
                #   `rows > 0 ⇒ ok`，我只修了面板那一份，于是同一个库、
                #   同一时刻面板说 partial 而这里说 ok。
                #   ⇒ 两处都必须走 `vector_leg_state`（全仓唯一实现）。
                n_chunks = int(con.execute(
                    "SELECT COUNT(*) FROM chunks").fetchone()[0] or 0)
                # ⚠ 第二个实参是 `backend_ok=None`（没探过）—— 与上面
                #   `backend_probed=False` 是**同一件事的两面**：
                #   不探就不能让判定看见后端维度。
                out["state"] = vector_leg_state(rows, n_chunks)
                out["covered"] = rows
                out["total"] = n_chunks
                if n_chunks:
                    out["covered_pct"] = round(100.0 * rows / n_chunks, 2)
            except Exception:
                out["state"] = "unknown"
            return out

        try:
            if not self.db_path or not Path(self.db_path).exists():
                return {"ok": False, "state": "no_db",
                        "vector": _vector_leg(None, set(), self.ollama_url),
                        "detail": "数据库文件不存在"}
            con = self._connect()
            try:
                names = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type IN "
                    "('table','view')")}
                if "chunks" not in names:
                    return {"ok": False, "state": "no_schema",
                            "vector": _vector_leg(con, names, self.ollama_url),
                            "detail": "库里没有 chunks 表（schema 不对）"}
                n = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                if not n:
                    return {"ok": False, "state": "empty",
                            "vector": _vector_leg(con, names, self.ollama_url),
                            "detail": "库是空的（0 个 chunk）"}
                if "chunks_fts" not in names:
                    return {"ok": False, "state": "no_fts",
                            "vector": _vector_leg(con, names, self.ollama_url),
                            "detail": "chunks_fts 表不存在（导入时没建全文索引）"}
                # ⚠⚠ 2026-10-20：这里问的是**索引里有几条**，不是「内容表有几行」。
                #   external content 形状下这两件事**不是一回事**
                #   （实测：删掉一行内容 ⇒ COUNT(*) 3→2，而索引条目还在）
                #   ⇒ 拿 COUNT 当「索引行数」会让这条「索引是空的」判据**恒绿**。
                m = fts_index_count(con)
                if not m:
                    return {"ok": False, "state": "stale",
                            "vector": _vector_leg(con, names, self.ollama_url),
                            "detail": "有 %d 个 chunk 但全文索引是空的"
                                      "（导入时跳过了索引）" % n}
                # ⚠⚠ 2026-10-03 补：**表在、行数 > 0 ≠ 索引能用。**
                #   原来到上面为止就 return ok 了，可这两件事不是一回事。
                #   实测（真库副本，三场景对照）：
                #     A 表整个删掉        → no_fts   ✓ 如实（:1081 早就接住了）
                #     B 表在但**不是虚表** → ok       ✘ 假（下面这个缺陷）
                #     C 虚表完好          → ok       ✓
                #   B 的触发方式：FTS5 虚表被换成同名普通表（导入中断 / 手工改库 /
                #   从旧 schema 迁移过来）。此时 COUNT(*) 正常返回 500，
                #   而每一次 `... WHERE chunks_fts MATCH ?` 都抛
                #   `OperationalError: no such column: chunks_fts`
                #   ⇒ `retrieve()` 的 FTS 腿**一条都召不回**。
                #   ⇒ 故障被渲染成肯定结论，而且**两处同时**：
                #     `index_status()` 说「索引可用」、结果 `source` 写 `fts`。
                #
                #   探针必须自己真走一遍那条路。FTS5 对「语法合法但不匹配」的词
                #   返回 **0 行**、对「语法错 / 表不是虚表」才抛错 ——
                #   所以 0 行 = 查询跑通了（索引可用），抛错 = 索引坏了。
                #   ⚠ 只查「表在不在」是查不出这一层的，`no_fts` 已经管过了。
                probe_err = ""
                try:
                    con.execute(
                        "SELECT rowid FROM chunks_fts WHERE chunks_fts "
                        "MATCH ? LIMIT 1",
                        ('zzq_no_such_term_9f3a2b',)).fetchone()
                except Exception as pe:
                    probe_err = "%s: %s" % (type(pe).__name__, pe)
                if probe_err:
                    # `self._fts_error`（上一次 `retrieve()` 记下的原因）带上来：
                    # 它本来只写不读，零消费方 ⇒ 失败原因**从来没人看得到**。
                    prev = (getattr(self, "_fts_error", "") or "").strip()
                    detail = ("索引**不可用**（表在、%d 行 > 0，但 FTS 查询失败）"
                              "：%s" % (m, probe_err))
                    if prev:
                        detail += "；上一次检索时的原因：%s" % prev
                    detail += ("。这一条腿是关键词检索**唯一**的入口，"
                               "坏掉时每一次搜索都返回 0 条。"
                               "修复：删除该表后重新导入论文（重建 chunks_fts）。")
                    return {"ok": False, "state": "error", "detail": detail,
                            "vector": _vector_leg(con, names, self.ollama_url),
                            "meta_fts": {"state": "unknown", "rows": 0}}
                # ⚠ 标题/摘要腿的状态**必须一并报出来**。
                #   这条腿没建 ⇒ 检索照样能用（降级成两腿），界面看起来一切正常 ——
                #   而用户拿到的是「Attention Is All You Need 搜不到」这种结果，
                #   **他没有任何办法知道原因在这**。
                #   不报 = 把「能力缺失」说成「库里没有」，本项目一直消灭这种事。
                meta = {"state": "missing", "rows": 0}
                if "papers_fts" in names:
                    mr = con.execute(
                        "SELECT COUNT(*) FROM papers_fts").fetchone()[0]
                    meta = {"state": "ok" if mr == int(
                        con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
                    ) else "stale", "rows": mr}
                detail = "索引可用（%d chunk / %d 索引行）" % (n, m)
                if meta["state"] != "ok":
                    detail += ("；⚠ 标题/摘要索引未建（%s）——"
                               "「哪篇论文讲这个主题」这条腿是关的，"
                               "检索会退化成只查正文。重建："
                               "python3 -m scripts.papers.rebuild_meta_fts"
                               % ("表不存在" if meta["state"] == "missing"
                                  else "行数对不上"))
                # ⚠ 向量腿：**表里有向量** 与 **当前这个地址召得回** 是两件事。
                #   真库实测 2026-10-07：库里有 17008 条 bge-m3 向量、
                #   配置的模型名也对得上 ⇒ 统计端点报 `ok`，
                #   而默认地址（未设 PAPER_EMBED_URL ⇒ 11434）上的
                #   ollama 在本机 Metal 拿不到 ⇒ `_embed_query` 恒 None
                #   ⇒ **静默退化成纯 FTS**，一条向量都没用上。
                # ⇒ 这里报「打到哪个地址」+「上一次为什么没用上」，
                #   让「库存有、用不上」这件事不再只存在于检索内部。
                vector = _vector_leg(con, names, self.ollama_url)
                if vector["state"] == "ok":
                    verr = (getattr(self, "_vector_error", "") or "").strip()
                    if verr:
                        vector["state"] = "degraded"
                        vector["reason"] = verr
                        vector["verified"] = True
                        detail += ("；⚠ 向量腿已降级：库里 %d 条向量召不回来 ——"
                                   "%s。可用 export PAPER_EMBED_URL=<地址> "
                                   "指向真正在跑的后端。" % (vector["rows"], verr))
                    else:
                        # ⚠⚠ 2026-10-07 自纠：上面那段我第一版写成
                        #   「没有 _vector_error ⇒ ok」。而 `_vector_error`
                        #   **只在检索尝试过之后**才有值 —— 从没搜过的
                        #   进程它恒为空 ⇒ 面板会说 `ok`，而那只是
                        #   「表里有向量、模型名对得上」，**没验过后端能不能用**。
                        #   打个补丁自查：调用方刚 new 出来、还没 retrieve 过时，
                        #   实测就是 `{'state':'ok','backend':...11434}`，
                        #   而 11434 上的后端连不上。
                        # ⇒ 「验证过」与「没验证过」必须**分开说**，
                        #   不能把前者默默当成后者。
                        if not getattr(self, "_vector_attempted", False):
                            vector["verified"] = False
                            detail += ("；⚠ 向量腿**未验证**：库里有 %d 条向量，"
                                       "但本次进程还没做过一次检索，无法确认后端 "
                                       "%s 可用（默认地址是 ollama 的 11434）。"
                                       "搜一次即可确认。"
                                       % (vector["rows"], self.ollama_url))
                        else:
                            vector["verified"] = True
                return {"ok": True, "state": "ok", "detail": detail,
                        "meta_fts": meta, "vector": vector}
            finally:
                con.close()
        except Exception as e:
            return {"ok": False, "state": "error",
                    "detail": "%s: %s" % (type(e).__name__, e)}

    def scope_diagnosis(self, paper_id: str) -> Dict[str, Any]:
        r"""「只看这一篇」检索 0 命中时，说清**到底是哪一种 0**。

        ## 为什么单独一个函数（而不是让调用方自己查库）

        `_scope_clause`（:581）的 docstring 把这件事**明确推给调用方**：
        「这里刻意**不**校验 paper_id 是否存在：不存在的 id 会让查询命中 0 条，
        而调用方（`retrieve_sources_detailed`）需要从『0 条』里分清
        『这篇不在库里』和『这篇里没有对应段落』」。

        而调用方**从来没兑现**：两种情况都落进同一个 `RETR_EMPTY`。
        实测（真库只读，2026-10-04）传一个库里不存在的 id：

            来源 0 条 / state='empty'
            reason='本地论文库已检索，没有命中'
            status 的键只有 ['reason', 'state']

        ⇒「**已检索**」三个字是假的：那一篇连检索范围都不存在。
        而 `no_text` 那一档更常见也更隐蔽 —— 论文在 `papers` 表里、
        `chunks` 一行都没有（扫描版 PDF 没有文字层）。
        论文库面板对它有「⚠️ 无正文」徽章，**聊天这条路上没有**。

        ## 三种 0

        | state | 含义 | 界面该说什么 |
        |---|---|---|
        | `missing` | 这个 id 在 `papers` 表里就没有 | 库里没有这一篇（+ 相近 id） |
        | `no_text` | 论文在，但 `chunks` 一行都没有 | 论文在，但读不出正文（多半扫描件） |
        | `ok` | 论文在、也有正文 | 这一档**不该**走到调用方 |
        | `error` | 诊断查询自己炸了 | 库读不出来（别假装知道） |

        ## `near`：顺带报「同一个 base、版本号形态不同」的 id

        `missing` 最常见的形态**不是**用户乱打，而是 arXiv id 的版本号后缀
        对不上，两个方向都有：
            你打了 `2305.16291`    库里有 `2305.16291v1`   （少打了后缀）
            你打了 `2402.12939v9`  库里有 `2402.12939`     （多打了后缀）
        两种文案差一档可用性：
            「库里没有这一篇」          → 用户干瞪眼，不知道自己 id 写错在哪
            「库里有相近的 2305.16291v1」→ 立刻知道是自己少了个后缀
        ⇒ 这个查询值得写。**两个方向都要覆盖** ——
          第一版只认 `base v<数字>`，于是「多打了后缀」那一支返回空候选，
          判据当场抓出来了（`test_多打了后缀时也要能指出真实id`）。

        ⚠ 候选集用 `LIKE 前缀` 取回**再在 Python 里用正则核对**，
          不用 `GLOB`/正则塞进 SQL：arXiv id 里带 `.` 和 `/`（GLOB 里是字面量，
          没事），但保不齐哪天有 `[`/`?`/`*` 混进来 —— 那种 id 会让
          GLOB 模式**静默变成另一个模式**并返回错误候选集。
          `LIKE` 的 `%`/`_`/`\` 走 `ESCAPE` 转义，不受通配符语义影响。
          ⇒ 正则只收两种形态：`base v<数字>` 与**裸 base 本身**；
          `base zzz` / `base vzzz` 这类**不进候选** ——
          把它们说成「你少打了后缀」是在编一个不存在的原因。
        """
        pid = str(paper_id or "").strip()
        if not pid:
            return {"state": "no_scope", "chunks": 0, "near": []}
        import re
        import sqlite3
        # arXiv 的版本号在末尾：`2305.16291v1` → base `2305.16291`。
        # 非 arXiv 形态（bioRxiv 的 `10.1101/2025.11.14.688412v3`）同样适用。
        m = re.search(r"v\d+$", pid)
        base = pid[:m.start()] if m else pid
        try:
            con = self._connect()
        except Exception as e:      # noqa: BLE001 —— 打不开就说打不开
            return {"state": "error", "chunks": 0, "near": [],
                    "detail": "%s: %s" % (type(e).__name__, e)}
        try:
            names = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            if "papers" not in names:
                # 库连 papers 表都没有：这不是「这篇不在库里」，
                # 混成 missing 会把 schema 问题说成用户的 id 打错了。
                return {"state": "error", "chunks": 0, "near": [],
                        "detail": "库里没有 papers 表（schema 不对）"}
            row = con.execute(
                "SELECT COUNT(*) FROM chunks WHERE paper_id = ?", (pid,)).fetchone()
            n = int(row[0]) if row else 0
            if n > 0:
                return {"state": "ok", "chunks": n, "near": []}
            # 论文行在不在？把「没有正文」与「没有这篇」分开。
            exists = con.execute(
                "SELECT 1 FROM papers WHERE id = ? LIMIT 1", (pid,)).fetchone()
            if exists:
                return {"state": "no_text", "chunks": 0, "near": []}
            # 库里没有这个 id ⇒ 找同一个 base 的其它版本形态。
            # 上限 200：arXiv 同 base 的版本通常个位数，
            # 200 足够把「你少打了后缀」这种情形全部捞出来；
            # 真超了就在返回值里说清被截断，不假装是全集。
            esc = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            cands = [r[0] for r in con.execute(
                "SELECT id FROM papers WHERE id LIKE ? ESCAPE '\\' LIMIT 200",
                (esc + "%",))]
            # 只收两种形态：带版本号的，以及**裸 base 本身**。
            # ⚠ 顺序：带版本号的排前面 —— 库里同时有裸 base 与 base vN 时，
            #   问「你打了裸 base」的用户更可能想要带版本号那一条。
            versioned = [c for c in cands
                         if re.fullmatch(re.escape(base) + r"v\d+", c)]
            near = versioned + ([base] if base in cands else [])
            out: Dict[str, Any] = {"state": "missing", "chunks": 0, "near": near[:8]}
            if len(near) > 8:
                out["near_truncated"] = len(near)
            return out
        except Exception as e:      # noqa: BLE001
            return {"state": "error", "chunks": 0, "near": [],
                    "detail": "%s: %s" % (type(e).__name__, e)}
        finally:
            try:
                con.close()
            except (sqlite3.Error, OSError):
                pass

    def _fts_exact(self, query: str, limit: int, paper_scope: str = "",
                   section: str = "", *, bridge_matches: Optional[Dict[int, str]] = None) -> List[int]:
        """FTS5 精确逐字短语查询。

        `paper_scope` 非空时只在这一篇里找。**必须压进 SQL 而不是取回后过滤**：
        `chunks_fts` 里有 `paper_id UNINDEXED` 存储列（实测 schema），
        取回后再滤的话，候选池已经被全库的块占满 ——
        「这篇的核心贡献是什么」正是那种在全库里排不进前 N 的查询，
        取回后过滤会得到 0 条，而那篇论文明明就在库里。
        """
        import sqlite3
        conn = self._connect()
        try:
            # ⚠ 2026-10-02：中→英桥接。库是英文的、用户问的是中文，
            #   原来这里只按原查询查，中文提问在 98.4% 的英文正文里
            #   几乎打不中（实测注意力机制 5 篇 vs 英文 689 篇）。
            #   桥接后是「原查询 OR 英文改写」—— 只增不减。
            # ⚠ 2026-10-04：用 **body** 版本（多一条词级支路）而不是
            #   `_fts_query_bridged`。理由与那条不变式都写在
            #   `_fts_query_body_bridged` 的 docstring 里：中文查询只带短语时，
            #   正文腿的召回与英文对照差 18 倍，实测「注意力机制」
            #   （**在词表里**、桥接也确实命中）10/10 篇全降级。
            #   英文查询时两条函数**逐字节相同**（`_scan_bridge` 返回空）。
            #
            # ⚠⚠⚠ 但**不能只发一条 OR 表达式**（2026-10-04 实测踩到）：
            #   OR 查询里 BM25 的 rank 由「词出现次数与位置」决定，
            #   而 `"graph"` 在英文全文里到处都是 ——
            #   它的 rank 远高于**完整短语** `graph neural network`。
            #   ⇒ 单条 OR 查下来，词级命中的把真正的逐字命中
            #     **挤出前 N**，`_matched_exactly` 于是标不出 exact。
            #   实测后果：`tests/indexer/test_search_relaxed.py::
            #     test_exact_hits_still_marked_exact` 判红
            #     （「一条 exact 都没有」），而那条判据守的是
            #     「用户看到『精确命中』却搜不到自己打的字」这条不变式。
            #   ⇒ 与 `_fts_search` **同形**的分级：短语优先、词级补足，
            #     并且仍然只发一条最终查询给「门控」用。
            fts_q, bridge_note = _fts_query_bridged(query)
            if not fts_q:
                return []
            # ⚠ 2026-10-04：短语优先，**词级只作兜底**。
            #
            # ⚠⚠⚠ 第一版是「一条 OR 表达式」（短语 OR 词级），
            #   那是不行的，实测打出来的：
            #       短语版命中     58 块 (0.11%)
            #       加词级 OR   7229 块 (13.9% 库，噪音阈值 3740)
            #   OR 查询里 BM25 rank 由**词频**决定，而 `"graph"` 在英文
            #   全文里到处都是 ⇒ 宽支路把**逐字短语命中挤出前 N**，
            #   `_matched_exactly` 于是标不出 exact。
            #   再加上 7229 越过门控 ⇒ diffuse 保护丢掉**全部**结果 ——
            #   中文查询的可用性反而下降。
            #
            #   ⇒ 所以词级支路**只在短语一条打不中时才用**：
            #       短语有结果 ⇒ 原样返回（门控量它，不会 diffuse）
            #       短语 0 命中 ⇒ 用词级兜底去捞
            #   「注意力机制」在作用域内短语 0 命中（实测 10/10 篇），
            #   正好走兜底 ⇒ 那个改善一条不少地保住。
            scope_sql, scope_args = _scope_clause(paper_scope, section)
            sql = ("SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?" +
                   scope_sql + " ORDER BY rank LIMIT ?")
            rows = conn.execute(sql, (fts_q, *scope_args, limit)).fetchall()
            if not rows:
                body_q, bridge_note = _fts_query_body_bridged(query)
                if not body_q or body_q == fts_q:
                    return []
                rows = conn.execute(sql, (body_q, *scope_args, limit)).fetchall()
            chunk_ids = [row[0] for row in rows]
            if bridge_matches is not None and bridge_note:
                bridge_matches.update(dict.fromkeys(chunk_ids, bridge_note))
            return chunk_ids
        except Exception:
            return []
        finally:
            conn.close()

    def _fts_meta(self, query: str, limit: int = 12):
        """**第三条腿**：标题 + 摘要（`papers_fts`）。

        返回 ``(chunk_ids, meta_only)``：
          · ``chunk_ids`` —— 该论文**有正文块**时取前 2 块（原有行为，一字未改）
          · ``meta_only`` —— 命中了但**一条正文块都没有**的论文，
            形如 ``[{"paper_id":…, "title":…, "abstract":…}, …]``

        ## 为什么必须有 `meta_only`（2026-10-06）
        原来这个函数命中 `papers_fts` 后**只**去 `chunks` 取块。
        而库里有一批论文**只有标题和摘要、一条块都没有**
        （arXiv 摘要批量导入的那种）—— 于是：

            命中论文 1 -> 交出 chunk 0

        **索引建好了、状态报 `ok`、这条腿在跑，产出恒为空。**
        真库实测：`papers` 2931 篇、可检索 786 篇（26.8%），
        而 `papers_fts` 重建到 2931 行后召回率**完全没变**（前后都 1/12）。
        拿 4 个真实标题词验（修好的副本上）：

            MoCAR 命中论文 1 -> 交出 chunk 0
            BrainTRACE 命中论文 1 -> 交出 chunk 0
            DP-ES 命中论文 1 -> 交出 chunk 0
            ColdDDI 命中论文 1 -> 交出 chunk 0

        标题里有它、正文块里没有它 ⇒ 用户**看得见这篇论文、搜不到它**。
        而 `papers.abstract` 是 `TEXT`（无约束）且**那批论文摘要 100% 有内容**
        （实测 2145/2145 篇摘要 >100 字符，均上千字）
        ⇒ 载荷本来就在库里，**丢的是投递**。

        ## 为什么不给它们造 chunk_id
        `rankings` 里的每个 id 都要经 `_hydrate()` 的
        `WHERE c.id IN (...)` 回 `chunks` 表取文本，**合成 id 不在那张表里
        会被 SQL 直接丢掉**。而造一批真 chunk 落库是**写生产库**。
        ⇒ `meta_only` 走**独立来源**（不进 RRF），在 `retrieve` 里单独组装。

        ## 为什么必须有这一腿
        `chunks_fts` **只有 `text` 一列**。真库 837/837 有标题、833/837 有摘要，
        而这些**一个字都搜不到**。BM25 只能按正文块排序，于是
        「正文里顺带提了一次 attention mechanism 的论文」必然排得比
        「标题就叫 Attention Is All You Need 的论文」高。

        真库实测（同一查询 `attention mechanism`，两腿 → 三腿）：
            现状 top1  RING: Retrieval-Internalized Generation …
            加腿 top1  **Attention Is All You Need**

        ## 为什么要把 `meta_only` 单独返回，而不是混进 `chunk_ids`
        融合发生在 chunk 粒度（`rankings` 里全是 chunk_id），
        每一篇取 `seq` 最小的 2 块 —— 实测 `chunk_by_section` 下
        `seq=0` 通常就是 Abstract，对「这篇讲了什么」这类问题
        恰恰是最该先给的一段。

        ⚠ 而下面那批「有标题摘要、没正文块」的论文**连 1 块都取不到**。

        ## 降级
        老库没重建过 `papers_fts`（表不存在）⇒ 返回 `([], [])`，
        检索退化成原来的两腿，**不报错、不影响既有用法**。
        这是本项目的硬约束：任何新功能都得能降级。
        """
        try:
            conn = self._connect()
        except (sqlite3.Error, OSError):
            return [], []
        try:
            expr, _zh = _fts_query_meta_bridged(query)
            if not expr:
                return [], []
            papers = conn.execute(
                "SELECT paper_id FROM papers_fts WHERE papers_fts MATCH ? "
                "ORDER BY bm25(papers_fts) LIMIT ?", (expr, int(limit))).fetchall()
            if not papers:
                return [], []
            out: List[int] = []
            meta_only: List[Dict[str, Any]] = []
            for (pid,) in papers:
                rows = conn.execute(
                    "SELECT id FROM chunks WHERE paper_id = ? ORDER BY seq LIMIT 2",
                    (pid,)).fetchall()
                if rows:
                    out.extend(r[0] for r in rows)
                    continue
                # ⚠ 命中了却一条块都没有 ⇒ 不能就这么丢掉。
                #   `p.abstract` 是 `TEXT` 且这批论文摘要齐全；
                #   拿不到内容时给 `None`，由调用方**跳过而不是编空文本**
                #   （空文本进结果里 = 又一次「标签说它能检索而实际不能」）。
                mrow = conn.execute(
                    "SELECT title, abstract FROM papers WHERE id = ?",
                    (pid,)).fetchone()
                if mrow is None:
                    continue
                title, abstract = mrow
                # ⚠⚠⚠ 2026-10-06 修：原来是
                #     `if not (abstract.strip() or title.strip()): continue`
                #   那个 `or` 让**只有标题、根本没有摘要**的论文也放行 ——
                #   而 `match=abstract_only` / 界面标签写的是「仅标题/摘要」，
                #   **摘要那一半是假的**。
                #
                #   实测（2026-10-06 真库）：
                #       查「OctoTools」→ 1 条, text 78 字（就是标题本身）
                #       match=abstract_only · source=meta_abstract
                #   而那篇**连摘要都没有** ⇒ 界面在说谎，
                #   用户点开得到的也只有那个标题 —— 零信息量。
                #
                #   ⚠ 这批是并发会话导入的**会议录用清单**：
                #       official_proceedings 15207 篇 · 有标题 15206 ·
                #       **有摘要 0** · 有 pdf_path 0
                #   （`meta_json` 里有 venue_status 收录证据，但那是元数据，
                #     不是论文内容。）
                #
                #   ⇒ 判定必须**只认摘要**：没有摘要就没有可投递的载荷，
                #     宁可这条腿交出空，也不要交出一条「假装有摘要」的结果。
                if not str(abstract or "").strip():
                    continue        # 没有摘要 ⇒ 只有标题，交出去是零信息量
                meta_only.append({
                    "paper_id": pid,
                    "title": str(title or ""),
                    "abstract": str(abstract or ""),
                })
            return out, meta_only
        except Exception:
            return [], []      # 表不存在 / 索引损坏 / SQL 语法错 → 退化成两腿
        finally:
            conn.close()

    def _count_fts(self, conn, expr: str) -> int:
        """某条 FTS 表达式命中多少 chunk —— 噪音门控的依据。"""
        try:
            return conn.execute(
                "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                (expr,)).fetchone()[0]
        except (sqlite3.Error, TypeError, IndexError):
            return 0

    def _total_chunks(self, conn) -> int:
        """全库块数 —— 噪音门控阈值的分母。

        为什么每次查询都要数：FTS 里没有「表有多大」的元信息，
        而阈值必须是**比例**（见 `_NOISE_CAPTURE` 的说明）。
        `count(*)` 走 SQLite 的元数据优化，实测 864 行的库上是个位数毫秒。
        出错时返回 0 —— 那会退回下界 60，是保守方向（宁可多留结果）。
        """
        try:
            return conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
        except (sqlite3.Error, TypeError, IndexError):
            return 0

    def _fts_relaxed(self, query: str, limit: int, paper_scope: str = "",
                     section: str = "", *, bridge_matches: Optional[Dict[int, str]] = None) -> List[int]:
        """FTS5 切块前缀查询（高召回那一路）。

        每块构造完先数一次命中数，超过噪音门控阈值就丢弃该块 ——
        「强化学习」这种泛用词会捞回 385 条几乎全无关的 chunk，
        混进结果里比搜不到更糟（那是假绿灯）。

        ⚠ 噪音门控**刻意用全库口径**，不跟着 `paper_scope` 走。
        门控问的是「这个词在本库里有没有指向性」，作用域不改变这个问题；
        跟着作用域走会让「attention」在一篇小论文里变成"有指向性"，
        而 `match` 标签（`diffuse`）那一侧本来就是按全库口径算的 ——
        两边口径分裂的话，标签和召回会对不上。
        """
        import sqlite3
        conn = self._connect()
        try:
            counter = lambda e: self._count_fts(conn, e)   # noqa: E731
            limit_n = _noise_limit(self._total_chunks(conn))
            fts_q = _fts_query_relaxed(query, _count=counter, _noise_limit=limit_n)
            # 中→英桥接在放宽路也要有，但**必须按短语**（见
            # _scan_bridge）。第一版把整个英文改写串丢进
            # `_fts_query_relaxed`，它对拉丁词是**逐词**加前缀的，于是
            #     "large" * OR "language" * OR "model" *
            # 命中 22442/51958 块 = **43.2%**。而噪音门控按占比 7.2%
            # 放行了它 —— 门控是为中文泛用词标定的，英文常用词
            # **占比低、绝对量巨大**，正好从门控的缝里穿过去。
            # 端到端后果实测：查「大语言模型」首位返回
            #   "The Open-Strategy Dictator Game"（博弈论论文），
            # 查「注意力机制」首位是 BucketKD，都不相关。
            #
            # ⚠ 第二版把短语喂给 `_fts_query_relaxed` 也**没用** ——
            #   它会把 `"large language model" *` 再拆回
            #   `"large" * OR "language" * OR "model" *`。
            #   所以这里**不走它**，直接构造 FTS5 的短语前缀表达式
            #   （`"整串" *` 要求这些词相邻且末词可续）。
            #   实测（真实库 51958 块）：
            #       大语言模型  22442 → 2262 块（43.2% → 4.4%）
            #       注意力机制   4598 →  128 块（ 8.8% → 0.2%）
            #       图神经网络   8204 →  133 块（15.8% → 0.3%）
            en_phrases = _bridged_en_phrases(query)
            bridge_note = None
            if en_phrases:
                alt = " OR ".join(p + " *" for p in en_phrases)
                # 同样过一遍噪音门控：万一某个译名在库里是泛用词，
                # 与其放它进来冲淡排序，不如丢掉。
                if not counter(alt) <= limit_n:
                    alt = None
                if alt and alt != fts_q:
                    fts_q = ("(%s) OR (%s)" % (fts_q, alt)) if fts_q else alt
                    if bridge_matches is not None:
                        bridge_note = _bridge_note(query)
            if not fts_q:
                return []
            scope_sql, scope_args = _scope_clause(paper_scope, section)
            rows = conn.execute(
                "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?" +
                scope_sql + " ORDER BY rank LIMIT ?",
                (fts_q, *scope_args, limit)).fetchall()
            chunk_ids = [row[0] for row in rows]
            if bridge_matches is not None and bridge_note:
                bridge_matches.update(dict.fromkeys(chunk_ids, bridge_note))
            return chunk_ids
        except Exception:
            return []
        finally:
            conn.close()

    def _exact_match_facts(self, query: str) -> Tuple[int, int]:
        """本次查询的精确路：(命中数, 区分度阈值)。

        为什么精确路也要数命中数 —— 2026-10-02 实测（真库 864 chunk）：

            查询 "a"        精确路命中 826/864 块（95.3%）
            查询 "的"       精确路命中 823/864 块（94.9%）
            查询 "是"       精确路命中 199/864 块（23.0%）
            查询 "强化学习"  精确路命中 385/864 块（44.4%）

        这些查询**逐字精确命中**是真的（库里确实写着 "a"），所以
        `_matched_exactly` 返回 True 一点错都没有。但它标的是
        「精确命中」—— 而 95% 的块都命中时，这个标签没有传递任何信息，
        用户只会以为「库里就这一篇写了 a」。**不是悄悄放宽，是谎报高精度。**

        所以精确路也要过一遍门控：命中比例过高时，这个「精确」不带信息。
        比例走**自己的** `_LABEL_NOISE_CAPTURE_RATIO`，**既不共用**
        `_NOISE_CAPTURE_RATIO` 那个 0.072，**也不共用** `_noise_limit` 的 60 下界
        —— 丢弃结果与打标签是两件不同的事，见 `_label_noise_limit` 的说明。
        ⚖ 2026-10-18 解耦**前**这里写的是「比例复用 `_NOISE_CAPTURE_RATIO`」，
        ⚗ 于是改徽章线会连带改召回侧的丢弃门控，而两者问的问题根本不同。
        不是新写一个绝对条数：写死条数会与切块粒度耦合，
        那是 816c2a7 刚修掉的问题，不能在隔壁再犯一次。

        命中数与阈值合成一个出口而不是两个方法：`retrieve()` 两个都要，
        拆成两个方法会让同一条 FTS 计数语句在一轮检索里跑两遍。

        ⚠ `hits == 0` 有两种含义，别混：查询真的 0 命中，或统计失败。
        调用方据此**不改标签**（保守：统计失败不该反过来变成「无区分度」）。

        ⚠⚠ 2026-10-03 修：这里原来用 `_fts_query(query)`（**未桥接**），
        而取回走的是 `_fts_exact()` 里的 `_fts_query_bridged(query)`（**已桥接**）。
        门控在量一条**比实际召回窄得多**的表达式 ——
        库里只有 1.6% 的块含中文字符，所以中文查询的未桥接命中几乎恒为个位数，
        `discriminating` 恒为 True ⇒ **桥接功能对 diffuse 保护完全免疫**。

        真库实测（51958 块，阈值 3740）：

            查询        原来报出   桥接后真实命中   占比   diffuse
            强化学习        385        5958       11.5%   ❌ 不置位
            多模态           41        1089        2.1%   ❌ 不置位
            大语言模型       96         712        1.4%   ❌ 不置位
            （对照）a      38641       38641       74.4%   ✅ 置位

        英文查询两侧同一条表达式，所以一直是对的；**只有中文查询中招**。
        「强化学习」实际命中全库 11.5%，远超 7.2% 的标定线，
        界面却给 4 个「精确命中」徽标、**一个字都不说** ——
        正是本函数 docstring 里写着要消灭的「谎报高精度」，被桥接留了后门。

        ⚠ 只改**门控这一处**。`_matched_exactly`（逐条 exact/relaxed 标签）
          **继续用原查询** —— 那是有意的（见本文件顶部「三条设计红线」第 2 条：
          英文支路命中的块确实不是中文逐字命中，标「≈已放宽」才是诚实的）。
          两条的职责不同：门控问「这次检索覆盖了库里多大比例」，
          逐条标签问「这条是不是你原话的字面命中」。
        """
        import sqlite3
        fts_q, _terms = _fts_query_bridged(query)
        # ★ 与 `_fts_exact` 的**第一级**是同一条表达式（逐字节相同）。
        #   ⚠ `_fts_exact` 现在有两级：短语（主）+ 词级（**兜底**，
        #     只在短语 0 命中时才走）。门控量的是**第一级** ——
        #     diffuse 保护的是「精确」那一档，而兜底那档本来就不精确
        #     （它就是词级 OR），不该再被 diffuse 二次否决。
        #   ⚠ 若这里改成 body 版：命中 58 → 7229，越过噪音阈值
        #     （`noise_limit(51955)=3740`）⇒ diffuse 丢掉**全部**结果，
        #     连 58 块里那些**真的逐字命中**的块也一起丢 ——
        #     实测 `test_exact_hits_still_marked_exact` 就是这么红的。
        if not fts_q:
            return 0, 0
        conn = self._connect()
        try:
            limit = _label_noise_limit(self._total_chunks(conn))
            hits = conn.execute(
                "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                (fts_q,)).fetchone()[0]
            return int(hits), limit
        except Exception as e:
            self._fts_error = "精确路命中数统计失败（%s）：%s: %s" % (
                self.db_path, type(e).__name__, e)
            return 0, 0
        finally:
            conn.close()

    def _matched_exactly_bulk(self, query: str,
                              chunk_ids: Sequence[int]) -> set:
        """一批 chunk 里，哪些被**精确路表达式**命中（返回命中的 chunk_id 集）。

        ## ⚠⚠ 为什么要「一批」而不是逐条（2026-10-20 实测，真库 6.5 GB）

        `chunks_fts` 的 schema 是
        `fts5(text, chunk_id UNINDEXED, paper_id UNINDEXED)`
        ⇒ ⚠ `chunk_id` 是 **UNINDEXED** ⇒ `AND chunk_id=?` 只能当过滤器，
        **过滤不掉任何 posting** ⇒ 判一条 = **全索引扫一次**（2.1 GB）。

        实测（`top_k=10`、20 个 id）：

            逐条（20 次）    8.221 s
            一次 IN 列表     0.344 s        ⇒ **24×**

        ⚠⚠ **生产形状更狠**：`app/backend/chat.py` 的
          `fetch_n = min(max(top_k * 5, 48), 64)`、`RAG_TOP_K = 4`
          ⇒ `retrieve(top_k=48)` ⇒ 标注循环最多 **96** 条结果
          ⇒ 逐条判 = 96 次全扫 ⇒ 实测检索整程 **18.850 s**
          ⇒ 用户每问一句先等 19 秒，才看到「精确命中 / ≈已放宽」徽标。

        ⇒ 一次 `AND chunk_id IN (...)` ⇒ **一次扫描**，
          判定结果与逐条**逐条一致**
          （`tests/indexer/test_matched_exactly_batching.py` 钉住）。

        ## ⚠⚠ `rowid` 捷径：**前提已修好，但要有门控**（2026-10-20）

        ⚖⚠ **以前这条路走不通**（实测，别再按旧结论想）：
        `chunks_fts` 的 rowid 与 chunk_id **不相等**（真库 1,091,555 行里只有
        80 行相同，差值有 8 种以上：-639 / -636 / -735 / …）⇒
        `WHERE rowid IN (...)` 实测 **20 个里只命中 7 个** ⇒ 静默漏判。

        ⚖ **现在的前提修好了**：写入路径 8 处全部显式给 `rowid = chunk_id`，
        存量库用 `scripts/papers/align_fts_rowids.py` 重建一次
        ⇒ 真库实测（96 个候选）：

            AND chunk_id IN (96)（慢路）  0.392 s
            AND rowid   IN (96)（快路）  **0.020 s**   ⇒ **19.5×**
            逐条 AND chunk_id=? × 96      **47.007 s**  ⇒ **2330×**

        ⚖⚠ **快路有门控**：`PRAGMA user_version >= 1` 才开
        （`_fts_rowid_aligned`）⇒ 未迁移的库 / 测试夹具**走慢路**
        ⇒ **不假设**对齐 ⇒ 不会取回别的块。
        ⚖ 判据：`tests/indexer/test_fts_rowid_alignment.py`。

        ## 判不出来时**不谎报**

        查不了 ⇒ 返回空集（= 都不算精确命中）并记 `_fts_error`
        ⇒ 标签退成 relaxed（保守）⇒ 与逐条版的 `except: return False` 同向。

        ## 本函数的历史（从 `_matched_exactly` 搬过来，别删）

        ⚠⚠ **2026-10-04 订正**：这两个函数的 docstring 从 2026-10-02 起就写着
        「精确**短语**」，而它用的是 `_fts_query(query)` —— 对拉丁词
        那是**词级 OR**。名字、注释、意图三者都说了短语，代码没做。
        「整串短语」那道判据在 `retrieve()` 的标签循环里，**不在这里**
        —— 原因见那里（「只在 exact 那一档收紧」）。

        ⚠ **2026-10-02 修**：原来 `except Exception: return True`。
        查询失败时返回 True = **谎报「精确命中」**，而它唯一的用途就是
        给命中打 exact/relaxed 标签（见 retrieve_sources_detailed）。
        实测（库里根本没有 chunks_fts 表，查询必然抛错）：

            _matched_exactly("retrieval", 1) -> True     ← 宣称精确命中

        而这条 chunk 是靠**放宽**规则才被召回的。方向是反的：判不出精确
        就该按不确定处理，标 relaxed 只会让用户多看一眼，标 exact 会让
        用户以为这条是精确命中的。

        打不开数据库时让调用方处理基础设施故障。已连接但精确查询失败时记录 `_fts_error`。
        """
        import sqlite3
        ids: List[int] = []
        for cid in (chunk_ids or ()):
            try:
                ids.append(int(cid))
            except (TypeError, ValueError):
                self._fts_error = "精确判定：chunk_id 不是整数（%r）" % (cid,)
                continue
        if not ids:
            return set()
        fts_q = _fts_query(query)
        if not fts_q:
            # 查询本来就空，别标成放宽
            return set(ids)
        out = set()
        conn = self._connect()
        try:
            # ⚖⚠ 快路有门控：对齐的库走 `AND rowid IN (...)`（索引查找），
            #   没对齐的库走 `AND chunk_id IN (...)`（全索引扫）。
            #   ⚖ 两条路的**语义完全相同**（对齐库上 rowid == chunk_id）。
            aligned = _fts_rowid_aligned(conn)
            for i in range(0, len(ids), _SQL_ID_BATCH):
                batch = ids[i:i + _SQL_ID_BATCH]
                marks = ",".join("?" * len(batch))
                if aligned:
                    rows = conn.execute(
                        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                        "AND rowid IN (%s)" % marks, (fts_q, *batch)).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ? "
                        "AND chunk_id IN (%s)" % marks, (fts_q, *batch)).fetchall()
                out.update(int(r[0]) for r in rows)
        except Exception as e:
            # 判不出来 —— 标成 relaxed（保守），并留下痕迹便于排查。
            self._fts_error = "chunks_fts 查询失败（%s）：%s: %s" % (
                self.db_path, type(e).__name__, e)
            return set()
        finally:
            conn.close()
        return out

    def _matched_exactly(self, query: str, chunk_id: int) -> bool:
        """该 chunk 是否被**精确路表达式**命中（用于把放宽命中标出来）。

        ⚠ 2026-10-20 起这是**批量版的薄封装** —— 判定逻辑只有一份
          （`_matched_exactly_bulk`）⇒ 两边不会各自漂。
        ⚠⚠ **别再在这里写逐条 SQL**：`chunks_fts` 的 `chunk_id` 是 UNINDEXED
          ⇒ 逐条判 = 每条全扫 2.1 GB 索引（实测 20 条 = 8.221 s，
          生产形状 96 条 = 检索整程 18.850 s）。理由见批量版的 docstring。
        """
        return bool(self._matched_exactly_bulk(query, [chunk_id]))

    @staticmethod
    def _base_paper_id(paper_id: str) -> str:
        """arXiv ID 去掉版本后缀：2607.12254v2 → 2607.12254。非 arXiv ID 原样返回。"""
        m = _ARXIV_ID_RE.match(str(paper_id or ""))
        return m.group(1) if m else str(paper_id or "")

    def _dedup_versions(self, results: List[Dict[str, Any]],
                        top_k: int) -> List[Dict[str, Any]]:
        """同一篇论文的多个 arXiv 版本只留最新的那个，**但那一版的每个块都留**。

        为什么要去：DPR 数据源里同一篇论文的 v1/v2/v3 是**三行独立记录**。
        实测（2026-10-01，真实库 838 篇）：查「Meta-Learning Preferences for Multilingual」
        返回 5 条，其中 4 条是两篇论文各两个版本。
        意思是 top-3 的引用列表里可能出现同一篇文章两次 ——
        用户点开两个几乎一样的引用，白占了 1/3 的位子。

        保留**版本号最大**的那个（最新），而不是排序分最高的那个 ——
        两者在实际数据里可能不一样，取「最新版本」语义上清晰。

        非 arXiv ID（本地 PDF 的路径哈希、S2 的 paperId）不去重 ——
        采样本来就不会有版本重复，去重只会平白损失结果。

        ⚠ 2026-10-02 修：这里原本把「同一篇的**不同版本**」和
          「同一篇的**不同 chunk**」混成了一件事。
          原实现每个 base id 只留**一条**记录，key 只看 `paper_id`。
          在「1 篇 = 1 块」的语料上恰好正确，可一旦某篇论文有多个块
          （`index_pdf` 早就用 `chunk_by_section` 了；全文回填后 arXiv 论文
          平均 61 块/篇），同一篇的 61 个块会被折成 **1 条** ——
          用户搜一篇长论文，top_k=5 里只有 1 条是它，其余 4 条被白扔。
          实测口径：这会让长论文的命中段全部挤不进引用列表。
          现在改成：先按 base id 选出**最新版本**，再把该版本的**所有块**留下。
        """
        groups: Dict[str, List[Dict[str, Any]]] = {}
        order: List[str] = []
        best_ver: Dict[str, int] = {}
        for r in results:
            raw_id = str(r.get("paper_id", ""))
            m = _ARXIV_ID_RE.match(raw_id)
            # ⚠ 2026-10-01 修：这段的 docstring 上面写着「非 arXiv ID
            # **不去重** —— 采样本来就不会有版本重复，去重只会平白损失
            # 结果」，但代码对**所有**结果都按 _base_paper_id 建 key，
            # 而该函数对非 arXiv 原样返回 id。于是本地 PDF 库
            # （一篇论文 = 多个 chunk = 同一个 paper_id）整篇被折成
            # **一条**：实测 2 篇各 5 个 chunk 全命中同一关键词，
            # top_k=5 只回来 2 条。文档和实现正好相反。
            # 现在按 docstring 的原意办：非 arXiv 的按 chunk_id 独立成条。
            key = self._base_paper_id(raw_id) if m else "#chunk#%s" % r.get("chunk_id")
            ver = int(m.group(3)) if (m and m.group(3)) else 0
            if key not in groups:
                groups[key] = []
                best_ver[key] = ver
                order.append(key)
            elif ver > best_ver[key]:
                # 更高版本出现了：先前那一版的块全部作废（不是"再收一条"）
                best_ver[key] = ver
                groups[key] = []
            if ver == best_ver[key]:
                groups[key].append(r)
                r["_ver"] = ver
        out = [r for k in order for r in groups[k]]
        for r in out:
            r.pop("_ver", None)          # 不把内部字段泄漏给下游
        # ⚠⚠ 2026-10-03 修：分组保住了「同篇所有块都留」，却**打乱了分数序**。
        #
        #   `order` 保的是「哪篇先出现」，而组内保的是「该篇块之间的顺序」。
        #   两者**从不互相比较** ⇒ 一篇论文的第 2 块（分低）会紧跟它的
        #   第 1 块，哪怕别篇的第 1 块分数高得多。
        #
        #   活证据（真库 837 篇 + 刚重建的 papers_fts，生产 retrieve()）：
        #       1  0.04866  chunk 4997   2608.148 (BRAID)
        #       2  0.042567 chunk 52601  2608.148 ← 同一篇
        #       3  0.045379 chunk 4572   2607.237 (GNN) ← 比第 2 位高
        #   `score 严格降序? False`。
        #
        #   ⇒ 返回顺序 = 聊天里 `[n]` 引用编号的顺序 = 论文库结果展示顺序。
        #     用户看到「第 3 条更相关却排在后面」；前端若改按 score 排，
        #     会得到**另一个顺序**。
        #
        #   为什么以前没人看见：`papers_fts` 0 行时**所有查询的 top1 分数
        #   完全相同**（0.01639，无区分度 ⇒ 顺序任意 ⇒ 看着像降序）。
        #   标题腿把分数拉开 2.6–3 倍，这个旧缺陷才显形 ——
        #   **不是标题腿引入的，别误判成「重建索引搞坏了排序」。**
        #
        #   `sorted` 是稳定排序 ⇒ 同分时保持上面的相对顺序，
        #   不引入「随机但稳定」这种不可预测行为。
        out.sort(key=lambda r: -float(r.get("score") or 0.0))
        return out[:top_k] if len(out) > top_k else out

    def _reference_chunks_of(self, paper_id: str, limit: int) -> List[int]:
        """**按文档顺序**取某篇的参考文献块（没有作用域就取全库的）。

        为什么需要它（2026-10-03）：纯 FTS 只命中参考文献的**第 1 块** ——
        因为「references」这个词只出现在小节标题 `## References` 里，
        其余 56 块是「作者 + 标题 + 会议 + 年份」，一个词都不含。
        实测 2305.16291v1 的 References 段 57 块，
        `_fts_exact('references', 20, paper_scope=...)` 只回 **1 块**。

        按 `seq` 排序而不是按分数：参考文献是**清单**，
        「第 3 条引用」只有在清单的原始顺序下才有意义，
        而 RRF 给不出这个顺序。
        """
        if not paper_id or limit <= 0:
            return []
        import sqlite3
        try:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, section FROM chunks "
                    "WHERE paper_id = ? AND section IS NOT NULL AND section <> '' "
                    "AND (section LIKE '%eference%' OR section LIKE '%ibliograph%' "
                    "  OR section LIKE '%参考文献%')",
                    (paper_id,),
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            return []      # 查不了就当没有这一腿，不影响其余检索
        ids = [cid for cid, sec in rows if is_reference_section(sec)]
        if not ids:
            return []
        # 恢复成 seq 顺序（上面那条 SQL 没排 seq）
        try:
            conn = self._connect()
            try:
                q = ("SELECT id FROM chunks WHERE paper_id = ? AND section IS NOT NULL"
                     " AND section <> '' AND (section LIKE '%eference%'"
                     " OR section LIKE '%ibliograph%' OR section LIKE '%参考文献%')"
                     " ORDER BY seq")
                ordered = [r[0] for r in conn.execute(q, (paper_id,)).fetchall()]
            finally:
                conn.close()
        except sqlite3.Error:
            ordered = ids
        return ordered[:limit]

    def _reference_chunk_ids(self) -> set:
        """库里哪些 chunk 落在参考文献小节里。

        ⚠ 2026-10-02 加。参考文献块答不了问题却命中极高（实测占全文块
          9.10%、占 top5 召回的 18%），从融合后的排名里剔掉。

        为什么用「SQL 粗筛 + Python 精判」两段：
        - 精判必须在 Python 里做。`is_reference_section` 是**整名**匹配
          （前缀匹配会误杀 'Reference Architecture' 这类真正文小节，
          实测误杀 27 块），而 SQLite 没有正则。
        - 粗筛只是为了不把 5 万行全拉进 Python。`LIKE '%reference%'`
          会把上面那些误杀项也捞进来，**由精判挡掉** —— 粗筛只负责
          少读，不是判据。
        精确 + 粗筛命中数不一致是预期内的（见上），别把它当 bug 去"修"。

        实例内缓存 + **自动失效哨兵**：同一进程内反复 retrieve 不重复查，
        而库一旦新增块（`MAX(chunks.id)` 变大）就自动重建。

        ⚠⚠ 为什么哨兵只用 `MAX(id)`、且**不会误判成「没变」**：
          `chunks.id` 是 AUTOINCREMENT（schema 实测），新块 id 严格递增
          ⇒ 任何新插入都会抬高 MAX。唯一测不到的是「只删不加」，
          而那种情况下旧 id 集只是**多**了几个已不存在的 id ——
          多出来的 id 过滤不到任何返回项 ⇒ **无害**。
        ⇒ 哨兵可能「白重建」（假变），不可能「漏放行」（假不变）。

        ⚠⚠ **哨兵查不到时（`None`）继续用旧缓存，而不是重建**：
          重建要再扫一遍 `chunks`，哨兵失败的原因（库被锁/损坏）多半会让
          它**也失败** ⇒ 退化成「当作没有参考文献块」⇒ 这道过滤静默失效，
          噪声直接漏回结果。**用一份可能过期的过滤，好过没有过滤。**
        """
        sig = self._chunk_id_watermark()
        if self._ref_ids is not None and (
                sig is None or sig == getattr(self, "_ref_sig", None)):
            return self._ref_ids
        import sqlite3
        ids = set()
        try:
            conn = self._connect()
            try:
                # ⚖⚠ 粗筛模式**只有一份**（`core/sections.py::REFERENCE_SECTION_LIKE`）
                #   ⇒ 以前这里抄过一份、`scripts/papers/backfill_embeddings.py` 又抄过一份
                #   ⇒ 而「两处各写一套段名判据必然漂 —— 实测正是这么漂的」
                #   ⇒ ⇒ 现在三处（检索腿 · 回填脚本 · 欠账面板）都读同一份。
                rows = conn.execute(
                    "SELECT id, section FROM chunks "
                    "WHERE section IS NOT NULL AND section <> '' AND "
                    # ⚠⚠⚠ 别名必须是 **`chunks`**（这张表在这条 SQL 里**没有别名**）
                    #   ⇒ 写成 "c" ⇒ `c.section` 不是合法列名 ⇒ sqlite3.Error
                    #   ⇒ ⇒ 而下面那个 `except sqlite3.Error` 会把它**吞掉**
                    #   ⇒ ⇒ 参考文献过滤**静默失效**（噪声直接漏回结果）
                    #   ⇒ ⇒ 判据 `test_reference_filter.py` 当场抓住。
                    + reference_section_like_sql("chunks"),
                    list(REFERENCE_SECTION_LIKE)).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            # 查不了就当「没有参考文献块」—— 不能因为一个附加过滤
            # 把整条检索打挂。那样等于从 18% 噪声变成 0 结果。
            rows = []
        ids = {cid for cid, sec in rows if is_reference_section(sec)}
        self._ref_ids = ids
        self._ref_sig = sig
        return ids

    def _reference_ids_among(self, chunk_ids: Sequence[int]) -> set:
        """**候选里**哪些块落在参考文献小节里（**只查候选**，不扫全表）。

        ## ⚠⚠ 为什么不用全表 id 集（2026-10-20 实测，真库 6.5 GB）

        `_reference_chunk_ids()` 要扫 `chunks` 全表（1,091,555 行）：

            实测 **0.542 s**（热页缓存）· **11.4 s**（冷页缓存，账上那个数）

        而 `app/backend/chat.py` **每次查询都新建一个 `PaperRetriever`**
        ⇒ 那份「实例内缓存 + `MAX(chunks.id)` 哨兵」**永远命中不了**
        ⇒ 每条聊天查询都白付一次全表扫。
        ⚠ 与本项目记过的「缓存开着，但没人从同一个门进来」同族。

        ⇒ 只查**候选**（几十到几百个 id）⇒ 主键查表 ⇒ 实测 **0.0002 s**
        ⇒ **与库大小、页缓存状态都无关**（真库 6.5 GB 上量）。

        ## 语义等价（**按构造就成立**，不只是实测碰巧一致）

        ⚖ 旧路：SQL 粗筛 `LIKE '%eference%' OR '%ibliograph%' OR '%参考文献%'`
          ⇒ Python 精判 `is_reference_section`。
        ⚖ 新路：按候选 id **直接取** `section` ⇒ **同一把**精判。
        ⇒ 粗筛是精判的**超集**（精判只认
          `references? / bibliography / 参考文献`，每个都含粗筛的三个子串之一
          ⇒ 见 `core/sections.py::REFERENCE_SECTION_RE`）
        ⇒ 两条路对**同一批候选**的答案**逐条一致**。
        ⚖ 实测（真库 6.5 GB，6 条查询 × 265 个候选）：**0 条不一致**。

        ## 查不出来时**不留白**

        旧路是「查不了就当没有参考文献块」⇒ 过滤静默失效（噪声漏回结果）。
        本路**同样退化成空集**（语义不变），但**留下痕迹** `self._ref_error`
        ⇒ 静默失效不再无迹可寻。

        ⚠ `_reference_chunk_ids()` **保留**（诊断口 + 既有判据在用），
          但它**不在热路径上**了 —— 它的缓存与哨兵也就不再是「正确性前提」。
        """
        import sqlite3
        ids: List[int] = []
        for cid in (chunk_ids or ()):
            try:
                ids.append(int(cid))
            except (TypeError, ValueError):
                continue
        if not ids:
            return set()
        out = set()
        try:
            conn = self._connect()
            try:
                for i in range(0, len(ids), _SQL_ID_BATCH):
                    batch = ids[i:i + _SQL_ID_BATCH]
                    marks = ",".join("?" * len(batch))
                    rows = conn.execute(
                        "SELECT id, section FROM chunks WHERE id IN (%s)" % marks,
                        batch).fetchall()
                    for cid, sec in rows:
                        if is_reference_section(sec):
                            out.add(int(cid))
            finally:
                conn.close()
        except sqlite3.Error as e:
            # 查不了就当「没有参考文献块」—— 与旧路同向（不能因为一个附加
            # 过滤把整条检索打挂）。⚠ 但**留下痕迹**：过滤静默失效是最难查的
            # 一类问题（结果里混进文献清单，而界面一个字都不说）。
            self._ref_error = "参考文献候选查询失败（%s）：%s: %s" % (
                self.db_path, type(e).__name__, e)
            return set()
        return out

    def _pure_citation_ids_among(self, chunk_ids: Sequence[int]) -> set:
        """**候选里**哪些块是「纯引文块」（整块都是文献列表）。

        ## 为什么聊天腿需要这一档（2026-10-20 实测，真库 6.5 GB）

        ⚠⚠ 参考段过滤**只按小节名**判 ⇒ 抽取器把小节名写坏时结构上抓不到：

            论文 `2610.01936v2` 共 163 块，REFERENCES 段是 seq 108~162
            ⇒ **55 块是文献列表**，而它们的小节名是：

                'REFERENCES'  1 块  ← 只有这块认得出来
                'Methods'    49 块  ← 引文里的会议名被当成了小节名
                'evaluation'  5 块

            ⇒ `is_reference_section` 对那 54 块一律返回 False
            ⇒ **参考段过滤完全失效**。

        ⚖ 后果实测（单篇作用域 = 用户点开一篇论文问）：

            「retrieval augmented generation」  29 条命中，**26 条（89.7%）**
                是引文条目，且**排在 rank 0/1** ⇒ 用户第一眼看到的是文献清单
            「what does this paper contribute」 30 条命中，10 条（33.3%）

        ⚖ 而**全库场景没问题**：用户看到的 4 段里 **0** 条脏
            ⇒ 脏块全排在第 24 名之后，所属论文也排在第 5、6 位。

        ## 口径：只剔「纯引文块」，混块保留

        ⚖⚠ **「剔除」不等于「清洗」**：
          · 混块（前面是正文、后面接引文列表）整块剔掉 ⇒ **丢掉里面的正文**
            （真库实测：全库 842 个混块 ⇒ 连带丢 **70.8 万字**）
          · 纯引文块剔掉 ⇒ 只剔掉本来就读不下去的东西
        ⇒ 用 `core.chunk_quality.looks_like_pure_citation` 区分
          （判据 = 首个「作者-首字母对」的位置 < 150，**量出来的**边界）。
        ⚖ 实测（单篇作用域真实候选）：剔掉 17 条污染块，**连带丢正文 0 字**。

        ## 成本

        ⚖ 只查**候选**（同 `_reference_ids_among` 的思路）⇒ 主键查表。
        ⚖⚠ 取 `text` 会把正文搬到 Python ⇒ 用 **GLOB 预筛**先在 SQL 里缩到
          必要条件（`core/chunk_quality.CITATION_PREFILTER_GLOB`，
          它是判据的**超集**）⇒ 实测真库一次 top_k=30 的召回
          **1,035,309 B → 38,026 B**（3.7%）。
        """
        import sqlite3
        ids: List[int] = []
        for cid in (chunk_ids or ()):
            try:
                ids.append(int(cid))
            except (TypeError, ValueError):
                continue
        if not ids:
            return set()
        out = set()
        try:
            conn = self._connect()
            try:
                for i in range(0, len(ids), _SQL_ID_BATCH):
                    batch = ids[i:i + _SQL_ID_BATCH]
                    marks = ",".join("?" * len(batch))
                    rows = conn.execute(
                        "SELECT id, text FROM chunks "
                        "WHERE id IN (%s) AND text GLOB ?" % marks,
                        batch + [CITATION_PREFILTER_GLOB]).fetchall()
                    for cid, text in rows:
                        if looks_like_pure_citation(text):
                            out.add(int(cid))
            finally:
                conn.close()
        except sqlite3.Error as e:
            # 查不了就当「没有纯引文块」—— 与参考段那档同向
            #（不能因为一个附加过滤把整条检索打挂）。⚠ 但**留下痕迹**。
            self._cite_error = "纯引文候选查询失败（%s）：%s: %s" % (
                self.db_path, type(e).__name__, e)
            return set()
        return out

    def _unquotable_ids_among(self, chunk_ids: Sequence[int]) -> set:
        """**候选里**哪些块「里没有能引用的正文」。

        ## 为什么聊天腿需要这一档（2026-10-21，账本 D13/D14）

        ⚖ 目标里明写：「检索返回的必须是**能直接读下去、能直接引用**的正文段落，
          而不是**小节标题碎片**、参考文献或公式区标记」。
        ⚖ 面板腿（`app/backend/library.py`）那道闸一直都在（`core/chunk_quality`），
          而**聊天腿**（本文件）只剔了两种：参考段（按小节名）+ 纯引文块（按正文内容）
          ⇒ **小节标题碎片与公式区标记仍会进用户看到的段**。
        ⚖ 真库实测（`scripts/probes/probe_readable_exposure.py`，账本 D13 第一轮）：
          展示面 6/162 = 3.70% 的段不可读 —— 其中 **5 条是公式区标记**、1 条是标题碎片。

        ## 判据是**同一把尺子**（`core/chunk_quality.py::is_unquotable`）

        ⚖⚠ **与参考段/纯引文那两档不重叠**（这是刻意的）：
          · 混块（「正文 + 引文尾巴」，真库 842 块 / **70.8 万字正文**）
            ⇒ `is_unquotable` 对它返回 **False** ⇒ **留着**
            ⇒ 不会被这道闸顺手剔掉（`is_readable` 对混块返回 False —— 那是**分类**，
              面板腿用它挑「可读的 context」；这里是**策略**，两者不能混）
          · 参考文献由 `dropped_refs` / `dropped_cites` 两档各自记账 ⇒ 本档不碰
            ⇒ 用户明说「它引用了哪些工作」时（`keep_references`）清单不会被打散

        ## 成本

        ⚖ **只查候选**（同 `_reference_ids_among` / `_pure_citation_ids_among`）
          ⇒ 主键查表，**与库大小无关**（真库实测同款路径 0.0002 s）。
        ⚠ 这里**不能**用 GLOB 预筛（像纯引文那档那样）——
          「整块就是一行标题」没有可预筛的字面形状（编号式 / 具名 / markdown 三种）
          ⇒ 只能把候选的 `text` 取回 Python 判 ⇒ 候选数是**几十到几百**，
          不是全库 ⇒ 可接受。
        """
        import sqlite3
        ids: List[int] = []
        for cid in (chunk_ids or ()):
            try:
                ids.append(int(cid))
            except (TypeError, ValueError):
                continue
        if not ids:
            return set()
        out = set()
        try:
            conn = self._connect()
            try:
                for i in range(0, len(ids), _SQL_ID_BATCH):
                    batch = ids[i:i + _SQL_ID_BATCH]
                    marks = ",".join("?" * len(batch))
                    rows = conn.execute(
                        "SELECT id, text, section FROM chunks "
                        "WHERE id IN (%s)" % marks, batch).fetchall()
                    for cid, text, section in rows:
                        if is_unquotable(text or "", section or ""):
                            out.add(int(cid))
            finally:
                conn.close()
        except sqlite3.Error as e:
            # 查不了就当「没有碎片」—— 与那两档同向
            #（不能因为一个附加过滤把整条检索打挂）。⚠ 但**留下痕迹**。
            self._frag_error = "不可引用候选查询失败（%s）：%s: %s" % (
                self.db_path, type(e).__name__, e)
            return set()
        return out

    def invalidate_reference_cache(self) -> None:
        """库内容变了（导入/回填/重建索引）之后必须调用，否则用的是旧 id 集。

        ⚠⚠ 2026-10-12：这句话现在**只当兜底**，不再是正确性前提 ——
        `_reference_chunk_ids` 自己会按 `MAX(chunks.id)` 自动重建（见那里的哨兵）。

        原来的理由是「`chunks.id` 是 AUTOINCREMENT，回填后新块的 id 与旧集合
        可能重叠，靠时间戳猜反而更危险 —— 宁可要求显式调用」。
        ⚠⚠ **那个前提经查库 schema 是不成立的**：`chunks` 的定义就是
        `id INTEGER PRIMARY KEY AUTOINCREMENT`，AUTOINCREMENT 保证新 id
        **永远严格大于**历史最大值 ⇒ 不存在重叠，`MAX(id)` 是单调哨兵。
        实测 `SELECT MAX(id) FROM chunks` **0.0 ms**（`COUNT(*)` 要 14~21 ms，
        而它还更弱 —— 纯删除时不变）。

        而「要求显式调用」这条契约**全仓只有测试在调**
        （`grep invalidate_reference_cache` 仅 `search.py` 定义 + 一处判据），
        一旦有人为省下每次 2.17 GB 向量矩阵加载而做长驻实例，
        参考文献块就会**静默漏回**结果里 —— 而那正是这道过滤存在的理由。
        """
        self._ref_ids = None
        self._ref_sig = None

    def _chunk_id_watermark(self) -> Optional[int]:
        """`MAX(chunks.id)` —— 用作参考文献 id 集缓存的失效哨兵。

        ⚠⚠ 查不了就返回 `None`，而调用方**据此继续用旧缓存**、不重建
        （理由见 `_reference_chunk_ids`）。⚠ 这里**不是**「不复用旧缓存」——
        我第一版写成了那样，与实现相反：哨兵失败时重建多半也会失败，
        退化成「当作没有参考文献块」⇒ 过滤静默失效，比过期更坏。
        """
        try:
            conn = self._connect()
            try:
                row = conn.execute("SELECT MAX(id) FROM chunks").fetchone()
            finally:
                conn.close()
            return None if row is None else int(row[0])
        except (sqlite3.Error, OSError, TypeError, ValueError, IndexError):
            return None

    def _hydrate(self, chunk_ids: List[int],
                 scores: Dict[int, float]) -> List[Dict[str, Any]]:
        """chunk_id → 完整结果（带论文标题）。

        ⚠⚠⚠ **这里返回的必须是**原文**（带抽取器留下的 C0 标记），不许剥。**

        ⚖ **为什么**（2026-10-21 实测踩到）：
          `indexer/formula_evidence.py` / `parameter_evidence.py` /
          `symbol_evidence.py` / `named_parameters.py` 都用**原文的字符偏移**
          去定位公式与参数 ⇒ 标记是**偏移的一部分**（实测：参数片段是
          `'prefix\\x00 a batch size of 19 and a learning rate of 3e-5.'`）
          ⇒ 在这里剥 ⇒ 偏移全错 ⇒ 那几条判据当场变红
          （实测 8 条：formula_evidence ×3 / named_parameters / parameter_evidence /
          symbol_evidence / formula_evidence_delivery / papers_hit_blocks）。
        ⚖⇒ **剥标记的位置是「展示层」，不是「取数层」**：
          · 面板腿：`app/backend/library.py`（用
            `core/chunk_quality.py::strip_extraction_marks`，早就有）
          · 聊天腿：`app/backend/chat.py` 造**来源载荷**时（见那里的注释）
        ⚖ 而**判据**（能不能被引用）在 `core/chunk_quality.py::is_unquotable`
          ⇒ **按剥完的内容判**（D14 实测：那批块剥完是正常散文）。
        """
        if not chunk_ids:
            return []
        import sqlite3
        conn = self._connect()
        try:
            marks = ",".join("?" * len(chunk_ids))
            rows = conn.execute(
                "SELECT c.id, c.paper_id, c.text, c.section, p.title "
                "FROM chunks c LEFT JOIN papers p ON p.id = c.paper_id "
                "WHERE c.id IN (%s)" % marks, chunk_ids).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()
        out = []
        for cid, pid, text, section, title in rows:
            out.append({
                "chunk_id": cid, "paper_id": pid,
                # ⚠⚠ 原样返回（见上面的 docstring：偏移是负荷的）
                "text": text,
                "section": section or "", "title": title or "",
                "score": round(scores.get(cid, 0.0), 6),
            })
        out.sort(key=lambda x: -x["score"])
        return out

    def _select_distinct_papers(self, results: List[Dict[str, Any]],
                                top_k: int, max_per_paper: int = 0,
                                ) -> List[Dict[str, Any]]:
        """同一篇论文最多贡献 `max_per_paper` 条，top_k 保持「N 篇不同论文」。

        为什么需要它：`_dedup_versions` 解决的是「同一篇的**不同版本**」，
        解决不了「同一篇的**不同 chunk**」—— 那正是切分器换成
        `chunk_by_section` 之后必然出现的形态。

        实测（2026-10-02，真实库 837 篇知识卡）：
            chunk_text        →  837 块，1 篇 = 1 块
            chunk_by_section  → 3514 块，平均 4.2 块/篇，小节名 4 种
                                  （前言/方法/结果/结论），section 覆盖率 0% → 100%
        也就是说换了切分器之后，**不设这道闸，top_k=4 会变成同一篇的 4 个小节** ——
        用户点开 4 个引用，结果是同一篇文章的「方法/结果/结论/前言」。

        `max_per_paper` 是参数，而且**默认 0 = 不限**：
        ⚠ 默认值改成 1 会把 2026-10-01 修好的那个回归原样请回来 ——
        `test_本地PDF一篇多chunk不该被折成一条` 实测「2 篇各 5 chunk、
        top_k=5 应当回 5 条」，限定 1 条就只剩 2 条，召回损失 60%。
        本地导入 PDF 的用户要的正是「最相关的几段」，不是「几篇不同的」。

        ⚠⚠ **2026-10-07 更正**：当年给出的**量化**理由（「=1 收益最大却饿死
        3/14 个查询」）**已经过期**。`_cap_per_paper` docstring 里的重测表显示
        当前语料下 `=1` **零代价**（凑不满 0/50，不同论文数反而拉满）。
        ⚠ 也就是说：**保留默认 0 的理由现在只剩「上面那条单篇 PDF 的回归」，
          与本表无关** —— 单篇精读走 `paper_scope`，那时每篇只有 1 篇，
          `cap=1` 天然不生效。
        ⇒ 「有哪些论文」型调用方（`/search`）默认 0 是**可以改**的，
          且是 +0.7 篇/次（top5：4.30 → 5.00）的零代价收益 ——
          **但那是产品默认值决策，本轮没替人做**，只把依据摆出来。

        什么时候该调成 1：库里**每篇多块**且用户问的是「有哪些论文」而不是
        「哪一段」—— 例如 3514 块 / 837 篇（平均 4.2 块/篇）那种形态。
        这不是能靠默认值定死的：两种形态要的东西不一样，
        判据是「每篇块数」和「用户在问什么」，所以做成旋钮交给调用方。

        0 = 不限（保留全部块，只按分数截 top_k）；n = 每篇最多 n 条。

        ⚠ 必须在**分数序**上截断，不能在去重后再截一次 ——
          否则「先取 top_k 全是同一篇 → 再去重」会把结果砍到远少于 top_k。
          所以调用方传的池子要留余量（本方法不吃 `top_k` 截断，
          由 `ranked` 的 `top_k * 2` 和去重后的额度共同保证）。
        """
        if max_per_paper <= 0:            # 0 = 不限（保留全部块）
            return results[:top_k]
        seen: Dict[str, int] = {}
        out: List[Dict[str, Any]] = []
        for r in results:
            key = self._base_paper_id(str(r.get("paper_id", "")))
            n = seen.get(key, 0)
            if n >= max_per_paper:
                continue
            seen[key] = n + 1
            out.append(r)
            if len(out) >= top_k:
                break
        return out

    def _cap_per_paper(self, fused: Dict[int, float], cap: int,
                       limit: int) -> Dict[int, float]:
        """按篇限额，**在排名上**做，然后截到 `limit`。

        ## 为什么要单独有这个方法（2026-10-02）

        原来 `max_per_paper` 是在 `_select_distinct_papers` 里生效的，而那一步
        跑在 `ranked = sorted(...)[:top_k * 2]` **之后**。截断后再过滤，
        被剔掉的位子就空着 —— 不会从更深的排名里回填。

        实测（**2026-10-07 重测**，真库 18142 篇 / 47867 块 / 799 篇有正文，
        平均 **59.9 块/篇**；50 条真实问句 × top_k 4/5/10，`cap` 0~3）：

            top_k=4   cap=0  不同论文 3.34  同篇最多 1.4  凑不满 0/50
                      cap=1  不同论文 4.00  同篇最多 1.0  凑不满 **0/50**
                      cap=2  不同论文 3.34  同篇最多 1.4  凑不满 0/50
            top_k=5   cap=0  不同论文 4.30  同篇最多 1.5  凑不满 0/50
                      cap=1  不同论文 5.00  同篇最多 1.0  凑不满 **0/50**
            top_k=10  cap=0  不同论文 7.58  同篇最多 **5**  凑不满 0/50
                      cap=1  不同论文 10.00 同篇最多 1.0  凑不满 **0/50**
                      cap=2  不同论文 7.88  同篇最多 1.9  凑不满 0/50

        ⇒ **`=1` 在 9 个格子里全是纯收益、零代价**：不同论文数一律**拉满到
          top_k**、同篇最多占一律 1 格、**没有一次凑不满**。
        ⇒ `=2/=3` 只在 top10 有微弱效果，top4/top5 与 `=0` 几乎相同
          （这个语料下 top4/top5 取不到同一篇的第二块）。

        ## ⚠⚠ 这张表把下面两件事一起改变了（2026-10-07）

        ① **「=1 会饿死查询」这个反对理由已不成立。** 它来自 2026-10-02 的
           3/14，而那张表量的是**51958 块 / 837 篇 / 平均 4.2 块/篇、
           还没有摘要腿**的语料。现在平均 **59.9 块/篇**、且 95.55% 的论文
           是**仅摘要** —— 一篇正文论文贡献不了第二块时，位子自然由摘要腿补上。
           实测摘要腿条数不降反升（top4: 0.84 → 1.32）。
        ② **但聊天主路径根本走不到这里。** `chat.py` 的
           `fetch_n = min(max(top_k*5, 24), 40) = 24` 条 + 按 paper_id 去重，
           实测生产路径 top4 已经是 **4.00 篇不同 / 同篇最多 1 格 /
           凑不满 0/50** —— **与 `cap=1` 那格逐位相同**。
           ⇒ 真正会受益的是**没有那层去重的调用方**（如 `/search` 端点
           直接 `retr.retrieve(q, top_k=tk)`）。

        ⇒ 结论：`max_per_paper` 的默认值**保持 0 不动**（本地导入 PDF 的
          单篇精读要的是「最相关的几段」，那是 `paper_scope` 场景，与本表无关）；
          但「默认 0 因为 =1 会饿死查询」这个**理由已经过期**，换成上面
          「生产路径已等价，`/search` 那类无去重的调用方才有收益」。

        `limit` 仍留 `top_k * 2` 的余量给 `_dedup_versions`。
        """
        if cap <= 0 or not fused:
            return fused
        order = sorted(fused, key=lambda cid: -fused[cid])
        ids = self._paper_ids_of(order)
        seen: Dict[str, int] = {}
        kept: Dict[int, float] = {}
        for cid in order:
            key = self._base_paper_id(str(ids.get(cid, "")))
            n = seen.get(key, 0)
            if n >= cap:
                continue
            seen[key] = n + 1
            kept[cid] = fused[cid]
            if len(kept) >= limit:
                break
        # ⚠ 这里**不需要**「全被限掉就退回原排名」的兜底。
        #   cap >= 1 时排名第一名必然入选（`seen.get(key, 0) < cap`），
        #   所以只要 `fused` 非空，`kept` 就非空 —— 那个分支不可达。
        #   初版写了 `return kept or fused` 并配了一条名叫
        #   「全被限掉时退回原排名」的用例，而那条用例其实测的是
        #   「cap=1 时第一名能活下来」——**测试名与它测的东西不符**。
        #   不可达的防御分支比没有更糟：它让人以为这条路径被覆盖过。
        return kept

    def _paper_ids_of(self, chunk_ids: List[int]) -> Dict[int, str]:
        """chunk_id → paper_id。查不到就当空串（分组时各自独立）。"""
        if not chunk_ids:
            return {}
        import sqlite3
        try:
            conn = self._connect()
            try:
                marks = ",".join("?" * len(chunk_ids))
                rows = conn.execute(
                    "SELECT id, paper_id FROM chunks WHERE id IN (%s)" % marks,
                    chunk_ids).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            return {}
        return {cid: (pid or "") for cid, pid in rows}

    # ── 主入口 ──

    def retrieve(self, query: str, top_k: int = 5, use_vector: bool = True,
                 max_per_paper: int = 0, paper_scope: str = "",
                 exclude_chunks: Optional[Iterable[int]] = None,
                 section: str = "",
                 legs: Optional[Iterable[str]] = None,
                 *, include_bridge: bool = False,
                 ) -> List[Dict[str, Any]]:
        """`include_bridge` 为正文 FTS 命中补充实际采用英文扩展的中文术语。

        `exclude_chunks`：**已经展示给用户、不要再来一遍**的 chunk_id。

        ⚠ 2026-10-03 加。原先只有 `paper_overview`（降级路径）认这个集合，
        `retrieve` 完全不知道 —— 于是多轮阅读里有两类重复：
          · 参考文献小节腿每轮都从头给（第一轮 seq 40~43，第二轮又是 40~43）
          · 检索腿命中的块被再次返回
        实测（2305.16291v1，References 57 块）：
            第1轮「这篇引用了哪些工作」  ids=[5245,5246,5247,5248]  seq 40~43 ✅
            第2轮「继续」               ids=[4227,5207,5208,5209]  seq **0,2,3,4**
            第3~5轮                     继续在 5207~5221 里走
        第 2 轮跳回**开篇**而不是接着读剩下的 53 条引用 ——
        清单读不完，而用户问的正是清单。

        ## `top_k` 会被夹到 `[TOP_K_MIN, TOP_K_MAX]`，负数归默认值

        ⚠ 2026-10-03 补。负数原先原样进 `[:top_k * 2]`，走的是
        **Python 负切片语义**：`top_k=-1` 时 `top_k*2 = -2`，
        `[:-2]` 意思是「去掉末尾 2 条」⇒ 实测 `top_k=-1` 返 46 条 / 70KB，
        `top_k=-100` 返 **0 条**。后者最毒：调用方读到空会当成「库里没有」。
        ⇒ 夹取放在**这一层**（库）而不只是路由：这是绕过 HTTP 直接调
          `retrieve()` 的最后一道，而 skills/ 与 chat.py 正是这么调的。

        ⚠⚠ 归**默认值**（5）而不是归下界（0）—— 这一点我第一版就写错了，
        判据当场抓出来（`test_retrieval_leg_honesty.py` 的负 top_k 那组）：
        夹到 0 只是把「意外清空」换成「预期清空」，**病没治好**；
        而 `top_k=0` 自身的含义是「不要结果」，不是「没填」。
        ⇒ 负数是**非法输入**，库层又没有人可以向它解释 ⇒ 走默认值。
          端点层另用 `top_k_clamped` 明确告诉调用方「你要的值没生效」。

        ## `legs`：只跑指定的几条召回腿（2026-10-08 加）

        `None`（默认）= **全开，行为与加这个参数之前逐字节一致**。
        取值见 `_RETRIEVAL_LEGS`：`vector` / `fts` / `meta` /
        `meta_only` / `ref_section`。不传 `legs` 时也可由环境变量
        `PAPER_RETRIEVAL_LEGS=vector,fts` 指定（显式参数优先）。

        ⚠ 关掉的腿**连查询都不发**，不只是「不参与 RRF」——
        `*_hits` 变量因此天然为空，而下面 `source` 标注正是按这些变量生成的
        ⇒ 标注与实际自动一致。若只从 `rankings` 里排除，查询照发、
        `fts_hits` 非空，`source` 仍写着 `fts` ⇒ 又一次「宣称没发生的检索」
        （与 :3147 那条注释是同一个病）。
        """
        # ⚠ 非法腿名在这里就炸 —— 早于任何 SQL。
        want = _resolve_legs(legs)
        db_path = getattr(self, "db_path", None)
        if (db_path and db_path != ":memory:"
                and not str(db_path).startswith("file:")
                and not Path(db_path).exists()):
            self._fts_error = "论文库文件当前不可用"
            self.semantic_status = {"state": "unavailable", "reason": self._fts_error}
            return []

        def leg_on(name: str) -> bool:
            return want is None or name in want
        try:
            top_k = int(top_k)
        except (TypeError, ValueError):
            top_k = TOP_K_DEFAULT
        if top_k < 0:
            top_k = TOP_K_DEFAULT
        top_k = max(TOP_K_MIN, min(top_k, TOP_K_MAX))
        skip: set = set()
        for cid in (exclude_chunks or ()):
            try:
                skip.add(int(cid))
            except (TypeError, ValueError):
                continue
        rankings: List[List[int]] = []
        # 与 `rankings` 平行的权重表；缺省按 1.0 算。
        # ⚠ 必须与 `rankings` 同步增删 —— 漏一条就会出现「权重错位到别的腿」，
        #   而错位不报错、只会让结果悄悄变差。
        weights: List[float] = []
        # 库里根本没有向量时，连 ollama 都不用问。
        # 2026-10-01 实测真实库 embeddings 表 0 行，原来每条查询都白跑一次
        # HTTP（ollama 起着时是 15 秒超时）。用户也明确说过「先不要使用
        # 本地的模型」，这条腿本来就是空的。
        #
        # 作用域先进入向量 SQL，再计算余弦与名次；不能在全库 top-N 后过滤。
        # ⚠ 2026-10-04：归一化成**列表**（`_scope_ids`）。原来这里是
        #   `str(paper_scope or "").strip()`，传列表进去会变成
        #   `"['a', 'b']"` 这种字面量 ⇒ 静默 0 命中。
        scope_ids = _scope_ids(paper_scope)
        scoped = scope_ids[0] if len(scope_ids) == 1 else ""
        # 「有没有限定」与「限定的是哪一篇」从此**分开**：
        # `scoped` 只在单篇时有值（`_reference_chunks_of` 只收一个 id），
        # `scope_ids` 才是过滤用的全集。⚠ 两者不能混用 ——
        # 混用的后果是「限定了两篇，参考文献那条腿只查了其中一篇」。
        sec = str(section or "").strip()
        vector_leg = use_vector and leg_on("vector")
        self.semantic_status = {"state": "disabled" if not vector_leg else "no_vectors"}
        vector_scope = bool(scope_ids or sec)
        has_vectors = (self.has_embeddings(paper_scope=scope_ids, section=sec)
                       if vector_scope else self.has_embeddings()) if vector_leg else False
        qvec = self._embed_query(query) \
            if has_vectors else None
        # 向量腿召回到了几条，要**真的拿到排名之后**才知道。
        # `qvec` 只说明「查询嵌入调通了」，不说明「召回到了东西」。
        vector_hits: List[int] = []
        if qvec:
            vector_hits = (self._vector_search(qvec, paper_scope=scope_ids, section=sec,
                                                exclude_chunks=skip)
                           if vector_scope else self._vector_search(qvec))
            dropped = int(self._vector_dropped_unreadable)
            # ⚠⚠ D27 补：闸门剔空时向量腿**自己**放行了剔之前那份
            #   （见 `_apply_readable_gate`）⇒ 这里只**读那个标记**，
            #   不再自己兜底 ⇒ 免得两处各放行一次。
            gate_relaxed = bool(self._vector_gate_relaxed)
            if vector_hits:
                rankings.append(vector_hits)
                weights.append(1.0)
                self.semantic_status = {
                    "state": "used", "candidate_chunks": len(vector_hits),
                    # ⚠ D27：可读性闸门剔掉了多少条（0 = 没剔）
                    #   ⇒ 界面能说清「剔了几个不可读的候选」，
                    #   而不是一个**只说一半**的「向量腿 ok」。
                    "dropped_unreadable": dropped,
                    # ⚠⚠ 「闸门被放行了」必须**单独说**，不许混进
                    #   「向量腿 ok」里 ⇒ 否则界面会把「给的是短块」说成
                    #   「给的是筛过的正文」⇒ 那正是这个守卫要防的谎。
                    "gate_relaxed": gate_relaxed,
                }
            elif self._vector_error:
                self.semantic_status = {"state": "unavailable", "reason": self._vector_error}
            elif dropped:
                # ⚠ 剔空了**且**没有退路（留底也是空）⇒ 说清楚为什么空
                self.semantic_status = {
                    "state": "empty",
                    "reason": "可读性闸门把候选全剔了，退路也是空",
                    "dropped_unreadable": dropped,
                    "gate_relaxed": False,
                }
            else:
                # ⚠⚠ **不要再说「no_vectors」**：走到这里说明**向量是有的**
                #   （`has_vectors` 为真、查询向量也拿到了）⇒ 只是没命中
                #   ⇒ 原来的写法会把「没命中」说成「库里没有向量」
                #   ⇒ 那是一句**会误导人的假话**（真库 98 万条向量）。
                self.semantic_status = {
                    "state": "empty",
                    "reason": "向量腿没命中任何块（库里是有向量的）",
                    "dropped_unreadable": 0,
                    "gate_relaxed": False,
                }
        elif has_vectors:
            self.semantic_status = {"state": "unavailable", "reason": self._vector_error
                                    or "嵌入后端没有返回查询向量"}
        # FTS 与向量腿都在候选排名前应用同一论文/小节限定。
        bridge_matches: Dict[int, str] = {}
        bridge_options = {"bridge_matches": bridge_matches} if include_bridge else {}
        fts_hits = self._fts_search(query, paper_scope=scope_ids, section=sec, **bridge_options) \
            if leg_on("fts") else []
        # FTS 总在（向量挂了也能用）
        rankings.append(fts_hits)
        weights.append(1.0)
        # ── 标题/摘要腿（2026-10-03）────────────────────────────
        # ⚠ 这是**第三条腿**，不取代前两条：
        #   `chunks_fts` 回答「哪一段讲了它」，`papers_fts` 回答
        #   「这篇论文是不是讲这个主题」。两者被压在一起时，
        #   正文里的一次顺带提及就能压过标题里的大字。
        #   真库实测 `attention mechanism`：两腿 top1 = RING（检索内部化），
        #   三腿 top1 = **Attention Is All You Need**。
        #   权重 2.0：这一腿要给够分量才能改变名次，但不能压过「正文真命中」。
        #   老库没重建 papers_fts 时它是空列表 ⇒ 退化成原来的两腿，零影响。
        # ⚠ `meta_hits` 必须在 `if not scoped:` **外面**初始化：
        #   `scoped`（单篇作用域）时这一支整块跳过，变量压根不存在，
        #   而下面 :1979 拼 `source` 时要读它。
        #   （这与「组装成一条腿的列表才能安全配对」是同一条纪律。）
        meta_hits: List[int] = []
        # ⚠⚠ 2026-10-06 新增：命中了但**无正文块**的论文（`meta_only`）。
        #   这批论文在 `papers` 表里有标题+摘要、在 `chunks` 表里一条都没有
        #   （arXiv 摘要批量导入的那种，真库 2145 篇）。
        #   ⚠ 它**不进 RRF**：RRF 的 id 都要过 `_hydrate()` 的
        #   `WHERE c.id IN (...)`，合成 id 不在 `chunks` 里会被 SQL 丢掉；
        #   而造真 chunk 落库是写生产库。
        #   ⇒ 走独立来源，在 `_hydrate` 之后按 `bm25` 名次追加。
        meta_only: List[Dict[str, Any]] = []
        # ⚠ 2026-10-08：`meta` 与 `meta_only` **是两个独立开关**，
        #   但来自**同一次** `_fts_meta()` 调用 ⇒ 只在至少要一条时才查库。
        #   ⚠⚠ **2026-10-20 实测更正**：上面那句「真库里 92.7% 论文的唯一入口
        #   （18698 篇里 17325 篇零正文块）」是**旧库快照，现在是错的**：
        #   当前真库 **18,962 篇 / 1,091,555 块 ⇒ 零正文块的论文 = 0 篇**，
        #   实测 12 条查询 × `top_k=48` 的 `meta_only` **累计 0 条**。
        #   ⛔ 但这条分支**不许删**（换库 / 库退化时的降级路径）。
        #   ⚖ 还活着的「摘要腿」是 `meta_hits`（标题/摘要命中 ⇒ 取前 2 块），
        #   而那 2 块对 **15.8% 的摘要级论文**就是摘要本身。
        if not scope_ids and (leg_on("meta") or leg_on("meta_only")):
            _mh, _mo = self._fts_meta(query, limit=12)
            meta_hits = _mh if leg_on("meta") else []
            meta_only = _mo if leg_on("meta_only") else []
            if meta_hits:
                rankings.append(meta_hits)
                weights.append(_META_LEG_WEIGHT)

        # ⚠⚠ 2026-10-03 修：原来只过滤 `rankings`，`weights` 没跟着过滤。
        #
        #   上面 :1745 的注释**自己写着**「必须与 `rankings` 同步增删 ——
        #   漏一条就会出现『权重错位到别的腿』」，而下一行就踩了。
        #   这正是本项目反复治的那族：**注释里的论证只在推理层面成立**。
        #
        #   实测（真库，FTS 腿空而 meta 腿有召回时）：
        #       rankings = [fts(空), meta(9 条)]   weights = [1.0, 2.0]
        #       过滤后 rankings = [meta]           weights 仍是 [1.0, 2.0]
        #   ⇒ `rrf_fuse` 里 `weights[0] = 1.0` 被配给 **meta 腿** ——
        #     那条腿的 2.0 分量**静默消失**，标题腿的优先级退回 1.0。
        #   而「标题腿给够分量才能改变名次」正是 :1780 那条注释的目的。
        #
        #   ⚠ 修法不能是「各自按真假过滤」：权重都是浮点数，
        #     真值过滤会把 0.0 权重的腿留下、却丢 0.0 之外的 falsy 语义。
        #     只能**成对**过滤，然后拆回去。
        _kept_pairs = [(r, w) for r, w in zip(rankings, weights) if r]
        rankings = [r for r, _w in _kept_pairs]
        weights = [w for _r, w in _kept_pairs]
        # ── 参考文献小节腿（2026-10-03）────────────────────────────
        # ⚠⚠ **必须在 `if not rankings: return []` 之前**。
        #   参考文献块的正文全是「作者+标题+会议+年份」，一个检索词都不含
        #   （实测 2305.16291v1 的 References 段 57 块里，**只有第 1 块**
        #   含 "references" 字样，因为那行是小节标题 `## References`）。
        #   所以「它引用了哪些工作」很可能让 FTS **一条都召不回** ——
        #   而那恰恰是最该由这条腿接住的查询。
        #   放在早退之后，这条腿就成了「搭 FTS 便车的」：真库能跑通只因为
        #   别的词碰巧命中了几块，换一篇论文/换个问法就静默失效。
        #   合成库 8 块里 FTS 召回 0 条时，这条腿独立给出 5 条 —— 那才是它该有的样子。
        #
        # ⚠ 纯 FTS 打不中参考文献的**正文**，这是语料的真实形态：
        #   既然 References 是个**可识别的小节**，就直接按小节取，
        #   不指望关键词能命中它。
        ref_section_hits: List[int] = []
        # 触发条件：明说要看引用，**或者**在纯「继续」型追问下
        # 这一篇还有没给过的参考文献块。后者不是无条件生效 ——
        # 用户第一句若是「继续」而这篇有 57 条引用，直接给他引用是答非所问。
        # 所以要求 skip 里有**参考文献块**：那说明用户上一轮就在读引用清单，
        # 「继续」自然指继续读清单。
        ref_pool: List[int] = []
        if leg_on("ref_section") and scoped and (
                _WANTS_REFERENCES.search(query or "")
                or _WANTS_MORE.search(query or "")):
            ref_pool = self._reference_chunks_of(scoped, limit=top_k * 4)
            ref_skip = [cid for cid in skip if cid in ref_pool]
            # 「继续」只有在**上一轮读过引用**时才延续清单
            if _WANTS_MORE.search(query or "") and not ref_skip:
                ref_pool = []
        if ref_pool:
            ref_section_hits = [cid for cid in ref_pool if cid not in skip]
            if ref_section_hits:
                rankings.append(ref_section_hits)
                weights.append(1.0)
        # ⚠⚠⚠ 早退条件必须**把 `meta_only` 算进去**（2026-10-06 修）。
        #   原来只有 `if not rankings`，而 `meta_only` **不进 `rankings`**
        #   （它不是 chunk，见上面「为什么不给它们造 chunk_id」）。
        #   ⇒ 「只有摘要论文」命中时 `rankings` 恒空
        #     ⇒ 这里 `return []` 把它们**全部丢掉**。
        #   实测（修好后立刻验）：`_fts_meta('MoCAR')` 明明返回了
        #   `([MoCAR 论文], [摘要])`，而 `retrieve('MoCAR')` 返回 **0 条**。
        #
        #   ⇒ 「早退」与「这条腿产出了东西」是两件事。
        #     只看 `rankings` 的话，**产出恒被早退吞掉** ——
        #     与改动前「命中了但交不出块」是同一个病的两种表现。
        if not rankings and not meta_only:
            return []
        fused = rrf_fuse(rankings, weights=weights)
        if ref_section_hits:
            # ⚠ 这里**不并进 RRF**，而是直接把参考文献块顶到结果最前。
            #   用户问「它引用了哪些工作」时，要的就是那份**清单**，
            #   顺序有意义（第 3 条就是第 3 条）—— 而 RRF 按各腿排名
            #   融合，**给不出这个顺序**。实测 `it cites which works`
            #   走 RRF 时返回的是 `pages 4819–4825. ijcai.org, 2020`
            #   这种半句、还夹着 JSON 残渣（第 88 块像是抓取噪声），
            #   顺序也是乱的。清单被排序噪声打乱，就不是清单了。
            #   其余腿仍然参与（`dropped_refs` 等统计要看它们），
            #   只是排名让位给小节腿。
            fused = {cid: 1.0 / (60.0 + i) for i, cid in enumerate(ref_section_hits)}
            kept_idx = [i for i, r in enumerate(rankings)
                        if r is not ref_section_hits]
            for cid, sc in rrf_fuse([rankings[i] for i in kept_idx],
                                    weights=[weights[i] for i in kept_idx]).items():
                fused.setdefault(cid, sc * 0.001)   # 保留但排在后面
        # ── 剔掉参考文献块 ──
        # ⚠ 位置是关键：**必须在 `top_k * 2` 截断之前**。
        #   截断之后再剔，就等于把候选池里的位置空着不补 ——
        #   那正是 `_select_distinct_papers` 的 `max_per_paper` 一直在犯的错
        #   （实测 top_k=5 时 10 个查询有 3 个凑不满 5 条）。
        #   剔在融合之后，RRF 排名里更深的候选自然顶上，位子不会空。
        #   向量腿和 FTS 腿都过 `fused`，所以两条腿都被覆盖。
        #
        # 单篇不能一律过滤，也不能一律保留：文献清单问答需要真 References，
        # 普通正文问答中它们却会挤占证据（实测群体觅食概述为 2/4 段）。
        # 明确读文献、指定文献小节或延续上一轮清单时保留它；
        # 沿用上面参考文献腿的意图与续读判定，不另写一套规则。
        keep_references = bool(scope_ids) and bool(
            _WANTS_REFERENCES.search(query or "")
            or is_reference_section(section)
            or ref_pool)
        # ⚠⚠ 2026-10-20 改：**只查候选**，不扫全表。
        #   旧路 `self._reference_chunk_ids()` 要扫 `chunks` 全表
        #   （真库 1,091,555 行 ⇒ 实测 0.542 s 热 / 11.4 s 冷），
        #   而 `app/backend/chat.py` **每次查询都新建一个 Retriever**
        #   ⇒ 那份实例内缓存**永远命中不了** ⇒ 每条聊天查询都白付一次。
        #   新路按候选 id 主键查表 ⇒ 实测 **0.0002 s**，
        #   **与库大小、页缓存状态都无关**。
        #   ⚖ 语义**逐条不变**：同一把精判 `is_reference_section`，
        #     旧的粗筛是精判的超集 ⇒ 两条路对同一批候选答案一致
        #     （真库 265 个候选实测 0 条不一致）。
        #   ⚖ `_reference_chunk_ids()` 保留为诊断口，但**不在热路径上**了。
        ref_ids = ([] if keep_references
                   else self._reference_ids_among(fused.keys()))
        dropped_ref = 0
        if ref_ids:
            kept = {cid: sc for cid, sc in fused.items() if cid not in ref_ids}
            dropped_ref = len(fused) - len(kept)
            if not kept:
                # 这次召回**全是**参考文献。与其返回空，不如退回未过滤的结果
                # 并说清 —— 返回空列表会让调用方以为「库里没有」。
                kept, dropped_ref = fused, 0
            fused = kept
        # ── 剔掉「纯引文块」（2026-10-20 加）────────────────────────
        # ⚠⚠ 为什么参考段过滤之后**还要**这一档：
        #   参考段过滤**只按小节名**判 ⇒ 抽取器把小节名写坏时结构上抓不到。
        #   真库实测：论文 `2610.01936v2` 的 REFERENCES 段 55 块里，
        #   只有 **1** 块的小节名叫 `'REFERENCES'`，另外 54 块被写成
        #   `'Methods'`(49) / `'evaluation'`(5) ⇒ 那一档对它们完全失效
        #   ⇒ 单篇作用域下「用户点开一篇论文问」，**89.7%** 的命中是文献条目，
        #   而且**排在 rank 0/1** ⇒ 用户第一眼看到的是文献清单。
        #
        # ⚖ 为什么**只剔纯引文块**、不剔混块：
        #   「剔除」不等于「清洗」—— 混块（前面是正文、后面接引文列表）
        #   整块剔掉会**丢掉里面的正文**（真库：842 个混块 ⇒ 70.8 万字）。
        #   口径见 `core/chunk_quality.looks_like_pure_citation`。
        #   实测（单篇作用域真实候选）：剔掉 17 条污染块，**连带丢正文 0 字**。
        #
        # ⚖ 位置：**参考段过滤之后**（两档判的是不同的东西，叠加才完整）、
        #   **截断之前**（否则位子空着不回填 —— 与上面同理）。
        # ⚖ `keep_references` 时**不剔**：用户明说要看引用清单时，
        #   那份清单正是他要的（沿用上面参考文献腿的意图，不另写一套规则）。
        dropped_cite = 0
        if not keep_references:
            cite_ids = self._pure_citation_ids_among(fused.keys())
            if cite_ids:
                kept = {cid: sc for cid, sc in fused.items()
                        if cid not in cite_ids}
                dropped_cite = len(fused) - len(kept)
                if not kept:
                    # 全是纯引文块 ⇒ 与参考段那档同向：退回未过滤的结果，
                    # 不返回空（返回空会让调用方以为「库里没有」）。
                    kept, dropped_cite = fused, 0
                fused = kept
        # ── 剔掉「没有可引正文」的碎片（2026-10-21 加）────────────────
        # ⚖ 目标里明写：「检索返回的必须是**能直接读下去、能直接引用**的正文段落，
        #   而不是**小节标题碎片**、参考文献或公式区标记」。
        #   参考文献由上面两档管（`dropped_refs` / `dropped_cites`），
        #   公式区标记**不该剔**（D14 实测：那批块剥掉标记就是可读散文）
        #   ⇒ 这一档只管**整块就是一行标题/标签**的碎片。
        #
        # ⚖ 位置：**参考段与纯引文那两档之后**、**截断之前**
        #   ⇒ 剔掉的位子会被 RRF 里更深的候选顶上（与那两档同一个道理）。
        # ⚖⚠ **与 `keep_references` 同一个闸**：
        #   用户明说「它引用了哪些工作」时，那份清单**正是他要的**
        #   ⇒ 清单里的条目天生就是短行（一条引文一行）⇒ 剔了就把清单打散。
        dropped_frag = 0
        if not keep_references:
            frag_ids = self._unquotable_ids_among(fused.keys())
            if frag_ids:
                kept = {cid: sc for cid, sc in fused.items()
                        if cid not in frag_ids}
                dropped_frag = len(fused) - len(kept)
                if not kept:
                    # 全是碎片 ⇒ 与那两档同向：退回未过滤的结果，不返回空
                    #（返回空会让调用方以为「库里没有」）。
                    kept, dropped_frag = fused, 0
                fused = kept
        # ⚠ 已展示过的块在这里踢掉，**且必须在 `top_k * 2` 截断之前** ——
        #   截断之后踢等于把位子空着不回填，候选池里的下一名顶不上来。
        if skip:
            before = len(fused)
            fused = {cid: sc for cid, sc in fused.items() if cid not in skip}
            if before and not fused:
                # 全是「已经给过了」—— 返回空比重复给一遍好，
                # 调用方看到空结果会说「读完了」而不是原地打转。
                return []
        # 每篇限额也要在**截断之前**。原来它在 `_select_distinct_papers` 里生效，
        # 而那一步跑在下面 `[:top_k * 2]` 之后 ⇒ 位子空着不回填，
        # 实测 max_per_paper=1 时 14 个查询有 3 个凑不满 5 条。详见
        # `_cap_per_paper` 的 docstring（含三种取值的完整实测表）。
        if max_per_paper > 0:
            fused = self._cap_per_paper(fused, max_per_paper, top_k * 2)
        ranked = sorted(fused, key=lambda cid: -fused[cid])[:top_k * 2]
        results = self._hydrate(ranked, fused)
        srcs = []
        # ⚠ 2026-10-01 修：判据从 `if qvec` 改成 `if vector_hits`。
        # 向量腿一条都没召回（模型对不上 / 维度不符 / 库锁住）时，
        # 写 "vector+fts" 是在宣称一次没有发生的混合检索 ——
        # 用户据此判断「语义检索开着但没召回」，方向就完全反了。
        if vector_hits:
            srcs.append("vector")
        # ⚠ 2026-10-03 修：原来**无条件** `srcs.append("fts")`，
        #   与上面 :1771 那个 `if vector_hits` 是同一个病 —— 2026-10-01
        #   修了向量那条（"vector+fts" 宣称了一次没有发生的混合检索），
        #   FTS 这条没修。实测：`chunks_fts` 变成非虚表时 MATCH 必炸，
        #   FTS 腿**一条都召不回**，而每条结果的 `source` 仍写着 `fts`。
        #   ⇒ 用户据此判断「关键词检索开着、就是库里没有」，
        #     而真相是「那条腿炸了」。方向反了。
        #   同一条修法：宣称某条腿参与了，它就得**真的召回过**。
        if fts_hits:
            srcs.append("fts")
        # ⚠ 2026-10-03 补：原来 `srcs` 只声明 vector / fts 两条腿，
        #   而 :1856 的 **meta 腿**和 :1909 的 **ref 腿**同样进了 RRF 融合 ——
        #   「这批结果由哪些腿贡献」漏报了它们。
        #   ⇒ 这与上面「无条件 append fts」是**同一个病的两面**：
        #     不该有的写上（宣称没发生的），该有的漏掉（真的发生了却不说）。
        #     只修前一半，等于把「说谎」换成了「漏说」。
        #   实测（`chunks_fts` 非虚表、FTS 腿全炸时）：修完无条件 append 后
        #   `source` 变成空串 `''`，而那 5 条**确实**来自 meta 腿 ——
        #   空串读起来像「这批结果没有出处」，比写错腿更让人困惑。
        if meta_hits:
            srcs.append("meta")
        if ref_section_hits:
            srcs.append("ref")
        # ⚠ 一条腿都没召回 ⇒ 不许留空串。空 `source` 会被前端/调用方
        #   当成「这条结果没有来源」，而真相是「有腿参与了但都空」——
        #   那是故障，不是「无出处」。给它一个能被读懂的名字。
        if not srcs:
            srcs.append("no_leg")
        # 先去重同一篇论文的多个版本，最后才截 top_k。顺序不能换：
        # 先去重再截会把 top_k 全留给同一篇。
        # `ranked` 已经是 `top_k * 2`，这里给去重留了余量。
        #
        # ⚠ 这里传 0（不限），**不是忘了传**。每篇限额已经在上面
        #   `_cap_per_paper` 里、于截断**之前**做完了；这一层再传一次
        #   只会造成「限额好像是在这里生效」的错觉，而真正的生效点
        #   恰恰是必须放在截断前的那一层。
        pool = self._dedup_versions(results, top_k * 2)
        # ⚠ 额度是 `top_k * 2` 而**不是** `top_k`。诚实标注它的状态：
        #
        #   **变异台实测：这一半目前没有任何支撑。** 把 `* 2` 改回 `top_k`
        #   （变异 V3），真库 35 条判据**一条不变、全绿** —— 因为真库实测
        #   「正文腿分数 > 1/60 的命中有 **0** 条」，正文腿压根抢不过摘要腿，
        #   给多少额度结果都一样。合成库里也造不出这个场景（摘要腿分数
        #   天花板 0.0167 < 正文腿地板 0.025）。
        #
        #   ⇒ 保留它的理由是**前瞻**不是**实测**：正文腿一旦出现高分命中
        #     （补更多 PDF 全文就会），`top_k` 会让正文先占满额度、
        #     摘要腿挤不进来，而截断之后追加的东西没法回填。
        #   ⇒ 但在能测它之前，它就是一句**没有判据守着的话**。
        #     哪天真库出现「正文腿分数 > 1/60 的命中 ≥ top_k 条」，
        #     V3 就会从绿变红，那时才轮得到它。
        top = self._select_distinct_papers(pool, top_k * 2, 0)
        for r in top:
            r["source"] = "+".join(srcs)
        # 命中方式必须透出：用户搜「扩散模型可控生成」拿到 3 条时，
        # 得能看出是库里真写了全句（精确），还是只命中了「扩散模型」的前缀
        # （放宽）。悄悄放宽却不说是隐瞒 —— 那正是 arXiv 改写那轮定下的规矩。
        #
        # ⚠ 2026-10-02 加第三种标签 diffuse（无区分度）。
        #   实测：搜 "a" 时精确路命中 826/864 块，5 条结果全被标成
        #   「精确命中」。逐字命中是真的，但 95% 的块都命中时这个标签
        #   等于没说话 —— 用户据此判断「库里有这几篇写了 a」，
        #   而事实是几乎每篇都写了。**这是谎报高精度，比谎报放宽更坏。**
        #   修法只改标签，**不拒绝检索**：召回照旧，保留能力，
        #   只是不再宣称一个有 95% 命中面的匹配是「精确」。
        # 一次查出精确路命中数与阈值，避免同一条计数语句跑两遍
        exact_hits, exact_limit = self._exact_match_facts(query)
        # 统计失败时 exact_hits == 0，此时**不**改标签（保守）
        discriminating = exact_hits <= exact_limit if exact_hits else True
        # ⚠⚠⚠ 2026-10-20 改：**精确判定一次算完**，别逐条扫 2.1 GB 索引。
        #
        #   原来这个循环里逐条调 `_matched_exactly(query, chunk_id)`，
        #   而 `chunks_fts` 的 `chunk_id` 是 **UNINDEXED** 列
        #   ⇒ `AND chunk_id=?` 过滤不掉任何 posting
        #   ⇒ **判一条 = 全索引扫一次**。
        #   实测（真库 6.5 GB / `chunks_fts` 2.1 GB）：
        #       top_k=10  → 10 次 →  8.221 s
        #       top_k=48  → 96 次 → **18.850 s**（← 生产形状：
        #                    `chat.py` 的 `fetch_n = max(top_k*5, 48)`）
        #   ⇒ 用户每问一句先等 19 秒，才看到「精确命中 / ≈已放宽」徽标。
        #
        #   改成一次 `AND chunk_id IN (...)` ⇒ **一次扫描**，
        #   判定结果与逐条**逐条一致**
        #   （`tests/indexer/test_matched_exactly_batching.py` 钉住）。
        #
        #   ⚠ 只算**真的要走那条分支**的块：走 `semantic` 那一档的不需要
        #     精确判定（原循环里那个分支同样不会调它）。
        #   ⚠ 用集合而不是列表查 `in`：`vector_hits` / `fts_hits` 是列表，
        #     96 条结果 × 列表长 = 上万次比较 —— 没必要。
        _vset = set(vector_hits)
        _fset = set(fts_hits)
        _need_exact = [r["chunk_id"] for r in top
                       if not (r["chunk_id"] in _vset and r["chunk_id"] not in _fset)]
        _exact_set = (self._matched_exactly_bulk(query, _need_exact)
                      if _need_exact else set())
        for r in top:
            if r["chunk_id"] in _vset and r["chunk_id"] not in _fset:
                r["match"] = "semantic"
            elif r["chunk_id"] not in _exact_set:
                r["match"] = "relaxed"
            elif discriminating:
                r["match"] = "exact"
            else:
                r["match"] = "diffuse"
            # 命中面一起透出：「无区分度」不说数字就只是个玄学标签，
            # 用户无法判断是该换个词还是该接受这个结果。
            r["exact_hits"] = exact_hits
            # ⚠⚠⚠ 2026-10-17 补：**把查询级判定逐条透出**，别只靠 `match`。
            #
            # 🔴 病根：`match` 把**两件正交的事**混成了一个字段 ——
            #   ① 这块**怎么被找到的**（exact / relaxed / semantic / references_section）
            #   ② 这个**查询泛不泛**（`discriminating`）
            #   上面那个 elif 链里，`not _matched_exactly(...)` **先**命中就标
            #   `relaxed` ⇒ 对一个**本身就被判 diffuse 的查询**（如 `the`），
            #   凡是走宽松腿的结果都拿不到 diffuse 标记。
            #
            # ⚖⚠ 实测（真库，`the`，top_k=20）：20 条 `exact_hits` 全是 910,103
            #   （同一个查询、同一个判定），⚠ 却是 `diffuse 16 + relaxed 4`。
            # ⇒ ⚖ `app/backend/chat.py:2204` 的 `n_diffuse == len(out)`
            #   **永远不成立** ⇒ `status["diffuse"]` 不置位 ⇒
            #   `needs_local_search_notice` 判 False ⇒
            #   **用户搜 "the" 永远收不到「本次检索没有筛选力」**。
            # ⚖ `top_k` 扫 4/10/20/50/100/200/400，占比封顶 **83%**，永不到 100%。
            #
            # ✅ 修法：**照摘要腿已有的写法**（`search.py` 里摘要腿
            #    `"diffuse": not discriminating` 早就在做这件事），
            #    在主循环里对**每一条**结果都补上这个布尔。
            # ⚖ 修完之后 `n_diffuse == len(out)` **真的**等价于
            #    「这个查询没有筛选力」——⚖ 那本来就是那个条件想表达的东西。
            #
            # ⚖⚠ 为什么这算**修缺陷**而不是改产品：
            #   ① 摘要腿早就这么做了 ⇒ 两条腿**不一致** ⇒ 明显是漏了；
            #   ② `chat.py:1979` 的计数口径本来就同时看 `match` 与 `diffuse`
            #      ⇒ 它**期待**每条结果都带这个布尔；
            #   ③ `tests/e1/test_chat_citation_loop_e2e.py::
            #      test_检索过泛时_local_search_status_带_diffuse`
            #      **就是断言这个行为**，⚖ 它红着。
            #
            # ⚠ `exact_hits == 0` 时 `discriminating` 为 True（保守，
            #   见上面那行）⇒ 这里自然是 False，⛔ 不会把「统计失败」
            #   反过来标成「无区分度」。
            r["diffuse"] = not discriminating

        # ── ⚠⚠ 2026-10-04：让 `exact` 名副其实（只在这一档收紧）──────
        #
        # `_matched_exactly` 判的是「这个 chunk 命中了精确路**表达式**」，
        # 而对拉丁词那个表达式是**词级 OR**（`"attention" OR "mechanism"`）
        # ⇒ 「只含其中一个词」也过 ⇒ 标成 `exact`。界面上 `chat.js` 的
        # `SOURCE_MATCH_LABEL` 写着「精确命中」，而这条引用与用户问的概念
        # 无关。**这不是静默放宽，是谎报高精度**，而且这些命中会变成
        # **答案里的引用**。
        #
        # 真库 837 篇实测（把 chunk 原文抽出来，逐条看用户打的词在不在）：
        #
        #     查询                  表达式                        标 exact 的命中
        #     attention mechanism   "attention" OR "mechanism"   4/4 **不含整串**
        #     dense retrieval       "dense" OR "retrieval"       4/4 **不含整串**
        #     image segmentation    "image" OR "segmentation"    4/4 **不含整串**
        #     speech recognition    "speech" OR "recognition"    4 条里 1 条不含
        #     BM25                  "BM25"                       4/4 含（单词查询）
        #
        # **为什么不用新造一个 match 枚举值**：`relaxed` 在 `chat.js` 里的
        # 文案**已经**是「宽放命中（只命中部分词）」—— 字面上正是这批命中
        # 该有的标签。本项目加枚举值的历史成本不小（`chat.js:288` 记着
        # `overview` / `references_section` 曾因漏改渲染分支而直接在中文
        # 界面上露出英文）。⇒ 让 `exact` 名副其实，不动枚举、不动界面。
        #
        # ⚠⚠ **为什么只收紧 `exact`、放过 `diffuse`**：
        #   两个值说的是**不同层级**的事 ——
        #     relaxed/exact 说的是「**这一条**命中到什么程度」（块级）
        #     diffuse        说的是「**这个查询**有没有区分度」（查询级）
        #   两者同时成立时（`graph neural network` 实测 796/837 篇都含），
        #   先改 `_matched_exactly` 会让 4 条 diffuse 全掉成 relaxed，
        #   于是 `chat.js:1619` 那个「该词在库里过于常见」的横幅不再出现 ——
        #   而**那才是更可操作的提示**（用户该换个更具体的词）。
        #   实测两种写法：
        #       只在 exact 收紧：graph neural network 仍是 diffuse 4/4  ✓
        #       改 _matched_exactly：graph neural network 掉成 relaxed 4/4 ✗
        #   一次查询只能带一个值，所以必须挑**用户更能据以行动**的那个。
        #
        # `_fts_query_phrase` 在不该收紧的三种情况下返回 `""`
        # （含汉字 / 去停用词后不足 2 词 / 无拉丁词）—— 中文那条逐字短语、
        # 单词查询、桥接两片都是短语的情形**逐位不变**。
        # 与 `app/backend/library.py::_query_papers` 的「短语优先」同源：
        # 两处问的是同一个问题，所以复用同一个函数而不是各写一份。
        _need = _fts_query_phrase(query)
        if _need:
            _need = _need.strip('"').lower()
            for r in top:
                # `r["text"]` 由 `_hydrate` 顺带带出来（它本来就 SELECT 了
                # c.text）⇒ 这道判据**零额外查询**。
                if r.get("match") == "exact" and _need not in (r.get("text") or "").lower():
                    r["match"] = "relaxed"
        # ⚠ 小节腿的标记必须放在**这里**（标签判定之后）。
        #   放前面会被上面那个无条件赋值覆盖掉 —— 症状是判据里
        #   `match == "references_section"` 恒不成立，看起来像
        #   「全库路径没触发小节腿」，其实只是标记被冲掉了。
        #   这类「写对了但没生效」最难查：代码在、顺序看着也对。
        for r in top:
            if r.get("chunk_id") in ref_section_hits:
                # 这不是关键词命中 —— 是「用户问参考文献，于是按小节整段取」，
                # 两者含义完全不同：前者的分数有意义，后者的分数是
                # 人工造的 `1/(60+i)`。界面上分不出这两者，
                # 用户会以为系统「精确命中了 references 这个词」。
                r["match"] = "references_section"
        # 剔掉多少参考文献块必须透出。静默过滤等于让用户以为
        # 「库里就没有这段」——实测这一项占 top5 召回的 18%，
        # 数字必须能对照。`dropped_ref` 为 0 时也带这个键，
        # 调用方不必写 `if "..." in r`。
        for r in top:
            r["dropped_refs"] = dropped_ref
            # ⚠ 剔掉多少**纯引文块**也要透出（同上：静默过滤是骗用户）。
            #   这是与 `dropped_refs` **不同的两档**：
            #     dropped_refs  = 按**小节名**判出来的参考段
            #     dropped_cites = 按**正文内容**判出来的纯引文块
            #   （真库实测：抽取器把小节名写坏时，前者是 0、后者是 17
            #     ⇒ 只报一个数会让人以为「没剔掉任何东西」。）
            r["dropped_cites"] = dropped_cite
            # ⚠⚠ 2026-10-21 加：**第三档** —— 剔掉多少「没有可引正文」的碎片
            #   （整块就是一行小节标题/标签的那种）。
            #   ⚖ 与上面两档**互不重叠**（各管各的），三档都要透出：
            #     dropped_refs      = 按**小节名**判出来的参考段
            #     dropped_cites     = 按**正文内容**判出来的纯引文块
            #     dropped_fragments = 整块就是一行标题的碎片（**没有正文可引**）
            #   ⚠ 静默过滤等于让用户以为「库里就这些」⇒ 必须能对照。
            r["dropped_fragments"] = dropped_frag
        # ── ⚠⚠ 追加「只有摘要、没有任何正文块」的论文（2026-10-06）──
        #
        # 位置**必须在上面所有标签判定之后**：它们没有 `chunk_id`，
        # 过不了 `_matched_exactly`，也不该被套用正文的 match 标签。
        #
        # ⚠ 为什么放在 `top` 之后而不是并进 RRF：
        #   RRF 的每个 id 都要过 `_hydrate()` 的 `WHERE c.id IN (...)`，
        #   合成 id 不在 `chunks` 表里会被 SQL **直接丢掉**；
        #   而造真 chunk 落库是**写生产库**。
        #   ⇒ 它们走独立通道，**分数不与 RRF 同尺度**。
        #
        # ⚠⚠ 分数必须**自己算**而不是沿用 `top[0]["score"]` 之类：
        #   那会把 RRF 的分复制给一篇内容完全不同的论文。
        #   这里用 `bm25` 名次的名次分（与 ref 腿同一形态：人工造的名次分，
        #   但至少**单调且可解释**），并在 `score_basis` 里说清它是名次分。
        if meta_only:
            # ⚠ 与已有结果**去重**：同一篇论文不该既以正文块出现、
            #   又以摘要再出现一次。
            have = {str(r.get("paper_id")) for r in top}
            extra = []
            for i, m in enumerate(meta_only):
                pid = str(m.get("paper_id") or "")
                if not pid or pid in have:
                    continue
                have.add(pid)
                extra.append({
                    # ⚠ `chunk_id` 给 **None**，不给 0：
                    #   0 是一个真实存在的块 id（`chunks.id` 是
                    #   AUTOINCREMENT，0 不会是），给 0 会被下游
                    #   「先判 chunk_id 非空」当成真块处理。
                    "chunk_id": None,
                    "paper_id": pid,
                    # ⚠ 载荷是「标题 + 摘要」，**不是正文**。
                    #   标明来源是摘要，才能让「这条引用只到摘要为止」
                    #   这件事在界面上说得出口。
                    "text": ("%s\n\n%s" % (m.get("title") or "",
                                          m.get("abstract") or "")).strip(),
                    "section": "abstract",
                    "title": m.get("title") or "",
                    "score": round(1.0 / (60.0 + i), 6),
                    "score_basis": "meta_rank",
                    # ⚠⚠⚠ `meta_rank` 显式给出**这条腿内的名次**（1 起）。
                    #
                    #   为什么必须给：`score` = 1/(60+i) 落在 0.0167→0.0139，
                    #   而 RRF 融合分也恰好在这个区间 ⇒ **两套不同量纲的数
                    #   看起来像同一个量纲**。实测（2026-10-06，PMLR 补完摘要后）：
                    #   `pmlr:larsen26a` 分数 0.0167 是全场最高，却排在
                    #   0.0137 的下面第 12 位（meta 腿是**追加**在融合结果之后的，
                    #   `top = top + extra`，不按分数重排）。
                    #   ⇒ 界面上那个「评分 0.0167」的徽章在**说谎**。
                    #
                    #   ⇒ `score` 原值**不改**（本项目约定：量纲用并列标记表达，
                    #     不动 `score`），另给 `meta_rank` 让界面能说人话。
                    "meta_rank": i + 1,
                    "source": "meta_abstract",
                    # ⚠ 这不是关键词精确命中，也不是放宽命中：
                    #   它是「标题/摘要这条腿按 bm25 排名命中」。
                    #   复用 `exact`/`relaxed` 会谎报匹配方式。
                    "match": "abstract_only",
                    # ⚠⚠⚠ 「有没有筛选力」是**这条腿自己的事**，
                    #   而 `match` 这个字段被「只到摘要」占着、放不进去。
                    #
                    #   不带它的后果实测（2026-10-07）：查 "the" 时
                    #       精确命中 40539 块（≈全库）⇒ 正文腿标 `diffuse`
                    #       摘要腿标 `abstract_only`（从不说筛选力）
                    #   ⇒ 下游 `chat.py` 的 `n_diffuse == len(out)`
                    #     只要混进一条摘要命中就**永远不成立**
                    #     ⇒ 「搜 the 时提示『结果没筛选力』」会静默失效。
                    #
                    #   ⇒ 判定与正文腿**同一个来源**（上面 `discriminating`，
                    #     查询级、不是逐条的）：同一个词对正文没筛选力，
                    #     对摘要也不会有。
                    "diffuse": not discriminating,
                    "exact_hits": exact_hits,
                    "dropped_refs": dropped_ref,
                    "dropped_cites": dropped_cite,
                    "dropped_fragments": dropped_frag,
                })
            if extra:
                top = top + extra
        # ── ⚠⚠⚠ 全局重排 + 按 `top_k` 截断（2026-10-07 修）────────────
        #
        # 原来这里是 `top = top + extra` 之后直接 `return top`，两件事都错：
        #
        # ① **追加不重排** ⇒ 摘要腿被系统性压到最后。真库 18142 篇实测：
        #       仅摘要 17335 篇 (95.55%) · 有正文块 799 篇 (4.40%)
        #       └─ 那 799 篇里 787 篇 source=arxiv；official_proceedings
        #          15207 篇里**只有 6 篇**有正文块
        #    ⇒ 「有正文支撑的排在前面」实际执行的是「**arXiv 那个子集排在前面**」，
        #      这是采集偏斜伪装成排序政策。
        #    实测（「查那篇论文」，标准答案 = 那一篇自己，50 条真库标题）：
        #       目标在 top10 里找得到   追加末尾 **0/50** → 全局重排 **50/50**
        #       目标排名中位            39.0 → 1.0
        #
        # ② **截断早于追加**（截断在 `:2268` 的 `ranked` 里）⇒ `:2970`
        #    直接 `return top`，追加之后没有再截。实测 50 条真实问句：
        #       top_k=10 → 实返中位 20 · 超预算 **50/50**
        #       top_k=40 → 实返中位 45 · 超预算 45/50
        #
        # ⚠⚠⚠ **别拿「按分数排会挤掉正文命中」否决这一步** ——
        #   那是个装置缺陷。`probe_meta_rank_policy.py` 曾报
        #   「top10 正文命中 A=10.0 / B=7.0」，看着像有代价；
        #   **10.0 是平凡值**：政策 A 的构造就是「meta 追加末尾」，
        #   `hits[:10]` 定义上必然全是正文命中（实测 `n≥10` 的查询占 50/50、
        #   `n_meta` 中位 10~12 全堆末尾）⇒ 那一端是构造出来的。
        #
        #   逐条差异对照露出的真相是「**重复块 vs 新论文**」：
        #       问 BatchNorm → 旧政策 top10 里同一篇占 **11 格**，问 MoE 占 **6 格**
        #   实测量：top10 不同论文数 中位 7.0 → 9.0；同篇最多占 10 → 5。
        #
        # 变异台（`.cache/probe/mutate_meta_rank.py`，3 个变异）：
        #   V1 退回「追加末尾、不重排不截断」 → **22 条红** ✓
        #   V2 只重排、不按 top_k 截断         → **9 条红**，且红的**只有
        #      top_k 违约**，排序判据仍绿 ⇒ 负控成立，说明这批判据不是
        #      一把梭全红（否则它们证明不了自己盯的是哪一条）
        #   V3 正文腿额度退回 top_k           → **实得绿**，见上面那段
        #
        # `list.sort` 是**稳定**排序 ⇒ 同分保持原有相对顺序，
        # 正文腿在本就是先放进来的，同分时仍然优先，且两次检索结果可复现。
        top.sort(key=lambda r: -float(r.get("score") or 0.0))
        del top[top_k:]
        if bridge_matches:
            for hit in top:
                bridge_note = bridge_matches.get(hit["chunk_id"])
                if bridge_note:
                    hit["zh_bridge"] = bridge_note
        return top


    # 单篇问答的降级路径。⚠ 下面每个常数/标记都来自实测，不是拍脑袋。

    # 块长下限：实测 2607.00083v1 的 seq 3/5/7 分别是作者名(20 字)、
    # 邮箱(22 字)、小节标题(17 字)，全是切块噪声 —— 塞进上下文是在
    # 拿预算赌模型能不能自己跳过。seq 0(1338 字 TLDR) / 6(882 字摘要) /
    # 8(2387 字引言) 才是有内容的。全库有 5375/51958 = 10.3% 的块短于 80 字。
    OVERVIEW_MIN_CHARS = 80
    # ⚠ 前言区要**单独**判，不能指望长度下限滤掉它。
    #   实测 2607.00083v1 的 seq 1 是 235 字的「（前言）」块，内容是
    #   `Title: … URL Source: … Published Time: … Num Pages: …` 的
    #   抓取元信息 —— 远高于 80 字下限，靠长度是滤不掉的。
    #
    #   两个标记一起判，因为它们覆盖的块不完全重合：
    #     section == "（前言）"  916 块
    #     含 "URL Source:"      822 块
    #     两者交集              752 块   ← 差 164 块，只判一个会漏
    #   抽查「有前言标记但没 URL Source」的 94 块：全是标题/作者/脚注
    #   （如 "Denotes equal contribution.Work done during internship…"），
    #   **没有一块是正文** —— 跳过是安全的。
    OVERVIEW_FRONT_MATTER_SECTION = "（前言）"
    OVERVIEW_FRONT_MATTER_MARK = "URL Source:"
    OVERVIEW_MAX_CHARS = 4000

    def paper_overview(self, paper_id: str, top_k: int = 4,
                       skip_ids: Optional[Iterable[int]] = None) -> List[Dict[str, Any]]:
        """取某一篇的**开篇**若干块（标题+TLDR → 摘要 → 引言）。

        ## 什么时候才走这条路

        `paper_scope` 检索 0 命中时。典型触发就是读论文时最自然的提问：
        「这篇的核心贡献是什么」「它的实验是怎么做的」「作者用了什么方法」
        —— 真库实测这三条**全库和单篇都是 0 条**（98.4% 的正文是英文，
        这些中文串检索不到任何东西）。返回空会让界面说"库里没有"，
        而那篇论文就在库里、就在用户眼前。

        ## `skip_ids`：多轮追问时往下读

        ⚠ 没有它时同一篇论文的多轮阅读是**死的**（2026-10-03 实测）：
            第1轮「这篇讲了什么」        4 段 新增 4
            第2轮「它的核心贡献是什么」  4 段 **新增 0**  ← 一模一样的 4 段
            第3轮「实验是怎么做的」      4 段 **新增 0**
            第5轮「有哪些局限」          4 段 **新增 0**
        5 轮只出现 8 个不同段落，而提示词要求"只依据这些片段回答" ——
        模型**物理上**无法回答"实验怎么做"，它手里只有开篇。

        所以调用方把已展示过的 chunk_id 传进来，这里**继续往下取**。
        读者问三遍，就真的读到了论文的三分之一。

        ## 为什么是「按文档顺序往下」而不是「按相关度」

        没有定位信号可依据 —— 查询里根本没有能检索的词。
        硬造一个（比如按块长排序）会拿到随机中段，用户以为那是答案。
        文档顺序是**唯一**有依据的猜测：它回答不了"实验结果是什么"，
        但它是一篇论文被读的正常顺序。

        ## 所以调用方**必须**如实标注

        返回值里 `match = "overview"`。这不是"命中"，是"没能定位"，
        界面要照实说「这是论文开头，不是按你的问题定位的段落」。
        悄悄把它当命中渲染 = 在一篇刚被点开的论文上给出一段
        与问题无关的原文，比显示 0 条更糟。
        """
        import sqlite3
        skipped = set()
        for cid in (skip_ids or ()):
            try:
                skipped.add(int(cid))
            except (TypeError, ValueError):
                continue
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT c.id, c.paper_id, c.text, c.section, p.title "
                "FROM chunks c LEFT JOIN papers p ON p.id = c.paper_id "
                "WHERE c.paper_id = ? ORDER BY c.seq", (paper_id,)).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        out: List[Dict[str, Any]] = []
        for cid, pid, text, section, title in rows:
            if cid in skipped:
                continue        # 上一轮已经给用户看过了，再给一次就是原地打转
            t = (text or "").strip()
            sec = (section or "").strip()
            if len(t) < self.OVERVIEW_MIN_CHARS:
                continue        # 作者名 / 邮箱 / 小节标题
            if sec == self.OVERVIEW_FRONT_MATTER_SECTION or \
                    self.OVERVIEW_FRONT_MATTER_MARK in t:
                continue        # 抓取元信息（URL / Published Time / Num Pages）
            if is_reference_section(sec):
                # ⚠ 2026-10-03 补。参考文献块**长度足够**（都是完整的
                #   「作者+标题+会议+年份」条目），所以上面那两条长度/前言
                #   过滤都拦不住它 —— 于是问「这篇的核心贡献是什么」时，
                #   降级开篇返回的 4 段里**最后一段是参考文献**。
                #   实测（合成库 8 块：3 正 + 5 References）4 段全中，
                #   第 4 段就是 `## References - (1) Eric Kolve...`。
                #   用户问的是贡献，拿到的是别人的论文列表 ——
                #   答非所问，而且模型会顺着引用列表编答案。
                continue
            if len(t) > self.OVERVIEW_MAX_CHARS:
                t = t[:self.OVERVIEW_MAX_CHARS]
            out.append({
                "chunk_id": cid, "paper_id": pid or paper_id, "text": t,
                "section": section or "", "title": title or "",
                # 分数恒为 0：这是"按位置取"不是"按相关度排"，
                # 写一个看似有意义的分数会让人以为排过序。
                "score": 0.0,
                "match": "overview",
                "source": "chunks",
                "exact_hits": 0,
                "dropped_refs": 0,
                "dropped_cites": 0,
                "dropped_fragments": 0,
            })
            if len(out) >= max(1, top_k):
                break
        return out

    def section_overview(self, paper_id: str, section: str, top_k: int = 4,
                         skip_ids: Optional[Iterable[int]] = None
                         ) -> List[Dict[str, Any]]:
        """取**某一小节**自己的若干块（`paper_overview` 的小节版兄弟）。

        ## 为什么必须有它（2026-10-04）

        用户在全文面板里读着 `3.1 Problem Formulation`，问「这个符号 μ 是什么意思」，
        而检索在这一节里 0 命中。此时降级路径原来会跳到**论文开篇**
        （`paper_overview`）—— 那是**摘要 + 引言**，
        对「这个符号」这个问题**最不可能有答案**，却长得像在回答。

        ⚠ 这是本项目最该消灭的一类：**把「答不上来」渲染成「答了点别的」**。
          而它比 0 条更糟：0 条用户会换个说法，
          给了摘要他就会以为「这篇没讲这个」。

        ⇒ 降级到**他正在读的那一节**，而不是整篇的开篇。
          方向仍是**文档顺序**（与 `paper_overview` 同一个理由：
          查询里根本没有可定位的词，文档顺序是唯一有依据的猜测）。

        ## 为什么不直接用 FTS 那一腿

        0 命中已经说明这一节里没有匹配段；再在同一节里重查一次是空转。

        ## ⚠ 返回值 `match = "section_overview"`，调用方**必须**如实标注

        这不是「命中」，是「没能在这一节里定位，但这一节在这儿」。
        界面照实说「下面给的是你正在读的这一节的原文」。

        ## `section` 不存在时返回空 —— **不**退回整篇

        小节名对不上（用户从旧会话恢复、论文重导过）时，
        退到整篇开篇正是「答了点别的」那一族 ⇒ 返回空，
        由调用方决定说什么。
        """
        import sqlite3
        sec = str(section or "").strip()
        pid = str(paper_id or "").strip()
        if not sec or not pid:
            return []
        skipped = set()
        for cid in (skip_ids or ()):
            try:
                skipped.add(int(cid))
            except (TypeError, ValueError):
                continue
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT c.id, c.paper_id, c.text, c.section, p.title "
                "FROM chunks c LEFT JOIN papers p ON p.id = c.paper_id "
                "WHERE c.paper_id = ? AND c.section = ? ORDER BY c.seq",
                (pid, sec)).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        out: List[Dict[str, Any]] = []
        for cid, p_id, text, _sec, title in rows:
            if cid in skipped:
                continue
            t = (text or "").strip()
            if len(t) < self.OVERVIEW_MIN_CHARS:
                continue        # 长度下限与 paper_overview 一致（作者名/标题行）
            out.append({
                "chunk_id": cid, "paper_id": p_id, "title": title,
                "section": sec, "text": t, "score": 0.0,
                "match": "section_overview", "source": "chunks",
                "exact_hits": 0, "dropped_refs": 0, "dropped_cites": 0,
                "dropped_fragments": 0,
            })
            if len(out) >= max(1, top_k):
                break
        return out

    def has_section(self, paper_id: str, section: str) -> Optional[bool]:
        """这个小节在这篇论文里**有没有正文块**。

        返回三态，与 `scope_diagnosis` 的降级纪律一致：

            True   有（`> 0` 块）
            False  这篇论文里**没有**这个小节 —— 否定结论
            None   **查不到**（库打不开 / 表缺列）—— 故障，不是否定结论

        ## 为什么需要它（2026-10-04）

        用户从**上一个会话**恢复作用域时，论文可能已经重导过、
        小节名可能变了。此时若不说，界面会说「下面给的是这一节的原文」
        而其实**这一节不存在** ⇒ 那比说「没有这一节」糟得多：
        它会让用户以为论文里真有一段他在读的东西。
        （与 `scope_diagnosis` / `paper_exists` 是同一族的三态纪律。）
        """
        import sqlite3
        sec = str(section or "").strip()
        pid = str(paper_id or "").strip()
        if not sec or not pid:
            return None
        try:
            conn = self._connect()
        except (sqlite3.Error, OSError):
            return None
        try:
            names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            if "chunks" not in names:
                return None
            n = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE paper_id = ? AND section = ?",
                (pid, sec)).fetchone()[0]
            return int(n) > 0
        except (sqlite3.Error, TypeError, ValueError, IndexError):
            return None
        finally:
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass


def retrieve(query: str, top_k: int = 5) -> str:
    """便捷函数（给 harness/rag 模式用）：返回拼接好的参考文本。"""
    r = PaperRetriever()
    hits = r.retrieve(query, top_k=top_k)
    if not hits:
        return ""
    parts = []
    for i, h in enumerate(hits, 1):
        head = ("[%d] 《%s》" % (i, h["title"][:60])) if h["title"] else "[%d]" % i
        parts.append("%s\n%s" % (head, h["text"][:1500]))
    return "\n\n".join(parts)
