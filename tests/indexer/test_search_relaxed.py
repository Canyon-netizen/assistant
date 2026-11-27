"""中文切块检索：修「多加一个限定词就搜不到」。

缺陷（修复前实测，本机 837 chunk 中文摘要库）::

    扩散模型          精确 -> 11 条
    扩散模型可控生成  精确 ->  0 条   <- 库里明明有扩散模型的论文

机制：`_fts_query()` 对中文做**逐字短语**匹配，要求字字连续出现。
论文摘要里几乎只写「扩散模型」，不会写完整的「扩散模型可控生成」，
于是多加一个限定词就断掉。

**这里不能套用 arXiv 那套中→英词表桥接** —— 本地库 99.4% 的 chunk
都带中文 TLDR 摘要，库里本来就有中文。该做的是放松匹配，不是改写语言。

本文件锁住三条约束（每条都有实测依据，见 indexer/search.py 注释）：

  1. 块长 >= 4 字     3 字块「模 型」命中 437 条（占全库一半）
  2. 块长 <= 6 字     8 字整块要求 6 字连续，命中 0 条
  3. 命中数 > 阈值 丢弃 「强 化 学」命中 385 条（占全库 46%），纯噪音
     ⚠ 阈值是 `_noise_limit(全库块数)`，**不是写死的 60**。
        写成绝对条数会让它与切块粒度强耦合：
        每篇块数一放大，同一个词的逐块命中数同比例上升，合法词就被误杀。
        实测（.cache/probe/noise_controlled.py，受控构造）：
          2200 块库 / 词命中 100 块（4.5%）→ 旧阈值 60 丢弃，新阈值 158 放行
        4.5% 正是原标定里「可 控 -> 24 / 837 = 2.9%」那一档，属于合法词。
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import (  # noqa: E402
    _MAX_BLOCK, _MIN_BLOCK, _NOISE_CAPTURE, _NOISE_CAPTURE_RATIO,
    _fts_query, _fts_query_relaxed, _noise_limit, _split_blocks,
)


# ────────── 语法：前缀通配必须闭引号后再加 * ──────────

def test_prefix_wildcard_syntax_is_valid():
    """``"扩 散 模" *`` 才是合法语法。

    写成 ``"扩 散 模 *``（星号在引号内）会让 FTS5 抛
    ``unterminated string``，整条查询静默失败 —— 表现为「搜不到」，
    而根因是自己的语法错。这是本轮实测踩到的真坑。
    """
    q = _fts_query_relaxed("扩散模型可控生成")
    assert q.count('"') % 2 == 0, "引号必须成对: %r" % q
    for block in q.split(" OR "):
        assert block.endswith("*"), "每块都该以 * 结尾: %r" % block
        assert '" *' in block or block.count('"') == 2, \
            "星号必须在闭引号之后: %r" % block


def test_never_puts_wildcard_inside_quotes():
    """逐块检查：引号里不能出现裸的 ``*``。"""
    for query in ["扩散模型可控生成", "图神经网络", "人类反馈强化学习"]:
        q = _fts_query_relaxed(query)
        for block in q.split(" OR "):
            quoted = block.split('"')
            for i in range(1, len(quoted), 2):        # 奇数段 = 引号内部
                assert "*" not in quoted[i], \
                    "引号内不能有 *（会触发 unterminated string）: %r" % block


# ────────── 切块：块长上下界 ──────────

@pytest.mark.parametrize("run", [
    "扩散模型可控生成", "人类反馈强化学习", "图神经网络", "检索增强生成",
    "大模型推理加速", "可控生成",
])
def test_block_size_within_bounds(run):
    """每个块都在 [_MIN_BLOCK, _MAX_BLOCK] 字之间 —— 太短噪音，太长召不回。

    ⚠⚠ 2026-10-03：**唯一**的例外是**不可切区间** `( _MAX_BLOCK, 2*_MIN_BLOCK )`
    = (6, 8)，当前常量下只有 7 字：任何切法都有一块越界
    （4+3 的 3 不够、3+4 的 3 不够、7 整块超 6）⇒ 整段当一块。

    这不是把守卫放宽，而是把**例外钉死**：
      · 例外区间**只允许存在一个块**，且长度必须等于原串长度
        —— 切成两块重叠会引入 3 字前缀噪音（真库实测「小样本学习算法」
        召回 16 篇全是「强化学习算法」），那是**本项目明确拒绝**的修法；
      · 区间**之外**必须全部守界。
    改之前是「7 字这一格静默越界、没人说」，改之后是「越界只允许发生在这里」。
    """
    blocks = _split_blocks(run)
    n = len(run)
    unsplittable = _MAX_BLOCK < n < 2 * _MIN_BLOCK
    if unsplittable:
        assert len(blocks) == 1, (
            f"{n} 字属不可切区间，必须整段一块（切多块会引入短前缀噪音）：{blocks}")
        assert len(blocks[0]) == n, \
            f"不可切区间的整段长度必须等于原串长度：{blocks}"
        return
    for block in blocks:
        assert len(block) >= _MIN_BLOCK, \
            "块 %r 只有 %d 字，太短（3 字块能命中 437 条）" % (block, len(block))
        assert len(block) <= _MAX_BLOCK, \
            "块 %r 有 %d 字，太长（要求连续出现，库里没这么写）" % (block, len(block))


def test_all_chars_are_preserved():
    """切块不能丢字：所有块拼起来必须等于原串。"""
    for run in ["扩散模型可控生成", "人类反馈强化学习", "图神经网络"]:
        assert "".join(_split_blocks(run)) == run, \
            "切块丢字: %r -> %r" % (run, _split_blocks(run))


def test_eight_char_query_splits_into_two_blocks():
    """8 字查询必须切开 —— 整块要求 8 字连续，实测命中 0 条。"""
    blocks = _split_blocks("扩散模型可控生成")
    assert len(blocks) >= 2, "8 字不该整块吞: %r" % blocks
    assert blocks[0] == "扩散模型"
    assert "可控生成" in blocks[1]


def test_short_term_is_not_split():
    """短于下界的词不该被硬切（切了必产生噪音块）。"""
    for run in ["扩散", "可控", "图"]:
        assert _split_blocks(run) == [] or all(
            len(b) >= _MIN_BLOCK for b in _split_blocks(run))


# ────────── 噪音门控 ──────────

def test_noise_gate_drops_generic_terms():
    """「强化学习」命中 385 条属泛用词，必须被门控丢掉。"""
    generic = '"强 化 学" *'
    hot = '"图 神 经 网" *'

    def fake_count(expr):
        return {generic: 385, hot: 4}.get(expr, 1)

    q = _fts_query_relaxed("人类反馈强化学习", _count=fake_count)
    assert generic not in q, "385 条的泛用词不该进查询: %r" % q
    assert hot in q or q, "其余块要保留: %r" % q


def test_noise_gate_keeps_specific_terms():
    """低频专有词必须保留 —— 门控不能误伤。"""
    specific = '"图 神 经 网" *'
    q = _fts_query_relaxed("图神经网络", _count=lambda e: 4)
    assert specific in q, "4 条的专有词不该被丢: %r" % q


def test_noise_gate_threshold_is_between_generic_and_specific():
    """**下界**必须卡在「泛用词」和「专有词」量级之间。

    实测：强化学习 385 / 生成 211 / 模型 437（泛用）
          图神经 4 / 人类反馈强 1 / 扩散模型 12（专有）

    ⚠ 这条现在断的是**下界** `_NOISE_CAPTURE`（小库时生效的那个），
      不是全部库的阈值。全部库阈值 = `_noise_limit(总块数)`，见下面几组用例。
      下界必须仍在 12~211 之间，否则小库上要么拦不住泛用词、要么误杀专有词。
    """
    assert 12 < _NOISE_CAPTURE < 211, \
        "下界 %d 卡在实测专有词(12)与泛用词(211)之间才对" % _NOISE_CAPTURE


# ────────── 阈值是「占全库的比例」，不是绝对条数 ──────────

def test_noise_limit_小库时下界生效():
    """小库不能让比例把阈值压到 0 —— 那样连泛用词都拦不住。"""
    assert _noise_limit(0) >= _NOISE_CAPTURE
    assert _noise_limit(3) == _NOISE_CAPTURE
    assert _noise_limit(100) == _NOISE_CAPTURE


def test_noise_limit_大库时按比例放大():
    assert _noise_limit(2160) == int(2160 * _NOISE_CAPTURE_RATIO)
    assert _noise_limit(20000) == int(20000 * _NOISE_CAPTURE_RATIO)
    # 比例项要能在某个规模上真正压过下界，否则等于没改
    assert _noise_limit(20000) > _NOISE_CAPTURE


def test_noise_limit_等于原标定的比例():
    """原标定 60 块 / 837 块 = 7.2% —— 现在那个 60 必须仍然是 7.2%。

    这条锁的是**语义**：门控要表达「命中比例过高 = 泛用词」，
    不是「命中条数超过 60」。
    """
    assert abs(_NOISE_CAPTURE / 837.0 - _NOISE_CAPTURE_RATIO) < 0.001, \
        "下界 %d / 837 = %.4f 与比例 %.4f 对不上，改一个会静默改变另一个" % (
            _NOISE_CAPTURE, _NOISE_CAPTURE / 837.0, _NOISE_CAPTURE_RATIO)


def test_同一命中数_大库不该被误杀():
    """判别用例：命中 100 块，旧阈值在 2200 块的库里会误杀。

    100 / 2200 = 4.5%，落在原标定的「合法」档（可 控 = 24/837 = 2.9%）
    与「泛用」档（强 化 学 = 385/837 = 46%）之间，属于该放行的。
    写死 60 的话 100 > 60 → 整条丢出 OR 查询 → 查询直接搜不到。
    """
    hit = 100
    big = 2200
    assert hit > _NOISE_CAPTURE, "本用例的前提是命中数已超过旧的下界"
    assert _noise_limit(big) > hit, "新阈值应当放行"
    q = _fts_query_relaxed("学术语料评测", _count=lambda e: hit,
                           _noise_limit=_noise_limit(big))
    assert q, "命中数 %d 落在库的 %.1f%%，不该被门控丢弃" % (hit, 100.0 * hit / big)


def test_真泛用词仍然被拦():
    """修阈值不能把「泛用词」也放进来 —— 那是另一个方向的退化。"""
    hit = 1000                       # 1000/2200 = 45%，正对原标定的泛用档
    q = _fts_query_relaxed("深度学习模型", _count=lambda e: hit,
                           _noise_limit=_noise_limit(2200))
    assert not q, "占库 45%% 的词必须被拦（实测原标定：强 化 学 46%% 被拦）"


def test_count_zero_block_is_kept():
    """命中 0 条的块保留无害（合并后不影响结果），但不应因 0 被丢。"""
    q = _fts_query_relaxed("扩散模型可控生成", _count=lambda e: 0)
    assert q, "count=0 不该把所有块都丢掉"


# ────────── 拉丁词 ──────────

def test_latin_terms_use_prefix_wildcard():
    """缩写/复数变体（RL/RLHF、attention/attentional）也要能召回。"""
    q = _fts_query_relaxed("Transformer")
    assert q == '"Transformer" *', q
    q2 = _fts_query_relaxed("retrieval augmented generation")
    assert q2.count(" OR ") == 2, "空格分词的拉丁词应各自放宽: %r" % q2


# ────────── 短查询走精确路 ──────────

def test_short_query_falls_back_to_exact_phrase():
    """2 字查询放宽只会捞回跑题文档（实测「扩散」前缀命中 30 条）。"""
    q = _fts_query_relaxed("扩散")
    assert q == '"扩 散"', "2 字查询应保持精确: %r" % q
    assert "*" not in q


# ────────── 两路关系：relaxed 必须比 exact 宽 ──────────

def test_relaxed_query_is_a_superset_of_exact_terms():
    """切块放宽后，每个切块的前缀都在 exact 的字序列里。

    不是严格集合包含（exact 要求整串连续，relaxed 只要块前缀连续），
    但**字面字**必须都在原查询里 —— 不能凭空造出库里没有的字。
    """
    q = "扩散模型可控生成"
    for block in _fts_query_relaxed(q).split(" OR "):
        chars = block.replace('"', "").replace("*", "").replace(" ", "")
        assert chars in q, "切块造出了原查询里没有的字: %r <- %r" % (chars, q)


def test_exact_query_unchanged_by_this_feature():
    """精确路必须保持原语义 —— 它是高精度那一路，不能被这次修复带偏。"""
    assert _fts_query("扩散模型可控生成") == '"扩 散 模 型 可 控 生 成"'
    assert _fts_query("图神经网络") == '"图 神 经 网 络"'
    assert _fts_query("扩散") == '"扩 散"'


# ────────── 端到端（需要真库） ──────────

@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / "memory_store" / "papers.db").exists(),
    reason="需要 memory_store/papers.db（837 chunk 中文摘要库）")
def test_real_db_recall_limited_by_qualifier():
    """**核心回归**：本地库上，加限定词不该从 11 条掉到 0 条。

    这是本轮要修的真缺陷，不是构造出来的场景。
    """
    from indexer.search import PaperRetriever
    r = PaperRetriever(str(_ROOT / "memory_store" / "papers.db"))

    base = r.retrieve("扩散模型", top_k=10)
    qualified = r.retrieve("扩散模型可控生成", top_k=10)

    assert base, "库里应该有扩散模型相关论文"
    assert qualified, "扩散模型可控生成 不该是 0 条（库里明明有扩散模型论文）"
    # 放宽命中的结果要标出来，不能让用户以为库里真写了全句
    assert any(h["match"] == "relaxed" for h in qualified), \
        "放宽命中必须标 relaxed: %s" % [h["match"] for h in qualified]


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / "memory_store" / "papers.db").exists(),
    reason="需要 memory_store/papers.db")
def test_real_db_never_returns_noise_flood():
    """「人类反馈强化学习」修前会捞回 385 条噪音，门控后必须收敛。"""
    from indexer.search import PaperRetriever
    r = PaperRetriever(str(_ROOT / "memory_store" / "papers.db"))
    hits = r.retrieve("人类反馈强化学习", top_k=5)
    # 精确库里没这个主题，返回少量或 0 都算对，但不能是几百条
    assert len(hits) <= 10, "噪音门控失效，捞回了 %d 条" % len(hits)


def test_exact_hits_still_marked_exact(tmp_path):
    """标成 `exact` 的必须**真的是**逐字精确命中 —— 标签是给用户的承诺。

    ⚠ 2026-10-02 前提变了，断言跟着换向（不是把测试改松，是改严）。

    原来断言的是「查「图神经网络」返回的**每一条**都是 exact」。
    当时成立是因为检索只用原查询，命中的论文必然含这五个字。

    接入中→英桥接后不成立了：库里正文是英文的，中文提问会额外走一条
    `"graph neural network"` 的英文支路，那些论文**根本不含中文字符**。
    旧断言于是把「诚实标成 relaxed 的翻译命中」和「被错标成 relaxed 的
    真精确命中」混为一谈了。

    现在的断言是**更强**的那个方向 ——
      · 标 exact 的，文本里必须真的有「图神经网络」
      · 不含中文的，只能是 relaxed（不许混上 exact）
      · 且两个分支**都要真的被走到**（防空转）
    这条不变式正是桥接最容易破坏的地方：桥接一旦顺手把标注也改成用
    英文支路判定，翻译命中就会被标成 exact，用户看到「精确命中」却
    在全文里搜不到自己打的字 —— 那是在骗用户。

    ## ⚠⚠ 2026-10-09 改成构造库：原来查的是**真库**，因此这条红了很久

    原来 `top_k=3` + 真库，于是它的「防空转」断言
    `assert exact, "库里明明有含「图神经网络」的 chunk…"` 依赖的是
    **语料密度**，不是被测行为：

        真库实测（2026-10-09，18698+ 篇）
          top_k=3  → 3 条全是 relaxed，exact=0  ⇒ 红
          top_k=60 → 54 条，exact=3 / relaxed=51 ⇒ 不变式完全成立
                    （0 条「标 exact 却不含中文」、0 条「含中文却标 relaxed」）

    英文桥接命中（seed.py 注释实测 796 篇，且随抓取只增不减）把中文逐字
    命中压出了 top3 ⇒ 断言失败，而**产品没有任何问题**。

    ⇒ 这不是「把断言改松」，是**把判据的输入从活库换成构造库**：
      同一批不变式、两个分支都验，而且**不再随语料增长而漂移**。
      ⚠ 判据的输入若与被测对象共用「会变的真库」，它迟早会因为
        语料长胖而红，而红的原因与被测行为无关。
    """
    import sqlite3
    from indexer.search import PaperRetriever, cjk_segment
    from db.indexer.paper_schema import init_db

    p = tmp_path / "bridge.db"
    conn = sqlite3.connect(str(p))
    init_db(conn)

    def _add(pid, body):
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json)"
                     " VALUES (?,?,?)", (pid, "论文 %s" % pid, "{}"))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id,seq,section,text,tokens) VALUES (?,?,?,?,?)",
            (pid, 0, "S", body, len(body) // 4))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(body), cur.lastrowid, pid))

    # 一篇正文含中文原词（该被标 exact），两篇只有英文（该被标 relaxed）。
    # 三篇都按生产入库的方式写 FTS（cjk_segment 后逐字入库）。
    _add("cn", "我们提出了一种图神经网络架构，用于交通流预测。")
    _add("en1", "We propose a graph neural network for traffic forecasting.")
    _add("en2", "A graph neural network baseline for molecular property prediction.")
    # ⚠ 填充块**不是为了凑数好看**，是门控的硬要求：
    #   `_label_noise_limit(n) = max(1, int(n*0.072))` —— **纯比例、无下界**
    #   （search.py 里刻意如此：小库上「精确」这个标签没有指向性）。
    #   3 块库的阈值是 1，而桥接后的命中数是 3 ⇒ 3 > 1 ⇒ 标签被降成
    #   `diffuse`，`exact` 分支根本走不到 —— 第一版夹具就栽在这里，
    #   症状是「assert exact 失败」，看着像标注坏了，其实是库太小。
    #   200 块 ⇒ 阈值 14 ≥ 命中 3 ⇒ 稳定落在 `exact`。
    filler = "本段讨论实验设置与消融分析的细节，不涉及具体术语。"
    for i in range(200):
        _add("f%d" % i, filler + "第 %d 段。" % i)
    conn.commit()
    conn.close()

    r = PaperRetriever(str(p))
    hits = r.retrieve("图神经网络", top_k=10)
    assert hits, "连一条都没返回，测不出标注对不对"

    exact = [h for h in hits if h["match"] == "exact"]
    relaxed = [h for h in hits if h["match"] != "exact"]
    # ⚠ 两个分支都要防空转：只断言 exact 的话，`for h in relaxed` 那圈
    #   在「一条 relaxed 都没有」时会空转，判据看着在跑、其实没验。
    assert exact, "含中文原词的 chunk 必须被标成 exact：%s" % [h["match"] for h in hits]
    assert relaxed, "只有英文的命中必须出现（否则 relaxed 分支空转）：%s" % [h["match"] for h in hits]
    for h in exact:
        assert "图神经网络" in (h.get("text") or ""), \
            "标成 exact 却没有逐字命中：%r" % (h.get("text") or "")[:60]
    for h in relaxed:
        assert "图神经网络" not in (h.get("text") or ""), \
            "不含中文却被标成 %s：%r" % (h["match"], (h.get("text") or "")[:60])


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))


# ── 没有向量时不要白跑一次 ollama（2026-10-01）──
#
# 真实库 embeddings 表 0 行 —— 向量那条腿从来没建过。
# 原来每条查询仍然 POST 一次 /api/embeddings，拿到 embedding
# 再查一张空表，结果必然是空。ollama 起着时那是 15 秒超时。
#
# 用户也明确说过「先不要使用本地的模型」，这条腿本来就是空的。


def test_库里没向量_就不去问_ollama(tmp_path):
    from indexer.search import PaperRetriever
    r = PaperRetriever(db_path=str(tmp_path / "nov.db"))
    called = []
    r._embed_query = lambda q: called.append(q) or [0.0] * 768
    r.retrieve("可控性", top_k=3, use_vector=True)
    assert called == [], "库里没有向量，还去调 ollama 是白跑"


def test_没有embeddings表_也算没向量(tmp_path):
    from indexer.search import PaperRetriever
    r = PaperRetriever(db_path=str(tmp_path / "nodb.db"))
    assert r.has_embeddings() is False


def test_库文件不存在_不抛异常(tmp_path):
    from indexer.search import PaperRetriever
    r = PaperRetriever(db_path=str(tmp_path / "nope.db"))
    assert r.has_embeddings() is False, "探针炸了不能把检索带崩"


def test_有向量时仍然走向量腿(tmp_path):
    """别把这条路也一起关掉 —— 库里有**能用**的向量就该走。

    ⚠ 2026-10-01 修：这条用例原来插入的是 `model='m'` 的向量，而
    `PaperRetriever` 的默认 `embed_model` 是 `'bge-m3'`。
    也就是说这个「有向量的库」里，**没有一条是检索器会问的模型** ——
    `_vector_search` 的 `WHERE model=?` 永远匹配不上，召回恒为 0。
    它当时能过，靠的正是 `has_embeddings()` 不看 model：
    「表里有行」就算「有向量」。

    那正是本次修掉的缺陷：探针说有向量、正文却写 `vector+fts`，
    而向量腿一条都没召回。fixture 改成检索器真正会问的模型，
    本用例要守的东西（别把向量腿关掉）才真正成立。
    配套的「别的模型的向量不算数」由下一条用例钉住。
    """
    import sqlite3
    from indexer.search import PaperRetriever
    p = tmp_path / "vec.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    con.execute("INSERT INTO embeddings VALUES (1, 3, ?, ?)", (b"\x00" * 12, "bge-m3"))
    con.commit(); con.close()
    r = PaperRetriever(db_path=str(p))
    assert r.has_embeddings() is True, "有本模型可用的向量时必须仍然走向量腿"


def test_别的模型的向量不算数(tmp_path):
    """库里全是**别的模型**的向量时，不得声称「有向量」。

    否则会白跑一次 ollama 往返（用户明确说过先不用本地模型），
    然后 `_vector_search` 返回空，而 source 照样写 "vector+fts" ——
    对外宣称了一次没有发生的混合检索。
    """
    import sqlite3
    from indexer.search import PaperRetriever
    p = tmp_path / "other.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    con.execute("INSERT INTO embeddings VALUES (1, 3, ?, ?)", (b"\x00" * 12, "text-embedding-v3"))
    con.commit(); con.close()
    assert PaperRetriever(db_path=str(p)).has_embeddings() is False, \
        "表里有行不等于有**这个模型**的向量"


def test_维度不符的向量被跳过而不是打0分(tmp_path):
    """维度不同的向量之间根本不可比，必须跳过。

    旧实现无条件调 `_cosine`，而它在维度不等时返回 0.0 ——
    于是 30 条全 0 分的 chunk 照样进 rrf_fuse，等于往榜单里塞噪音，
    把真正的命中挤出去。那比「没有向量腿」更糟。
    """
    import sqlite3, struct
    from indexer.search import PaperRetriever
    p = tmp_path / "dim.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    for i in range(1, 6):
        v = struct.pack("<4f", 0.1, 0.2, 0.3, 0.4)     # dim=4
        con.execute("INSERT INTO embeddings VALUES (?, 4, ?, 'bge-m3')", (i, v))
    con.commit(); con.close()
    r = PaperRetriever(db_path=str(p))
    assert r.has_embeddings() is True, "模型对得上，探针应说有向量"
    hits = r._vector_search([0.5] * 8, limit=30)        # 查询向量 dim=8
    assert hits == [], "维度不符的向量必须跳过，实际返回 %r" % (hits,)


def test_fp16的向量不被当成维度不符而跳过(tmp_path):
    """**维度和查询一致**的 fp16 行必须能被召回。

    2026-10-09 加 fp16 之前，向量腿用 `len(blob) // 4 == qdim` 判维度 ——
    那个式子**只认 fp32**：一条 dim=8 的 fp16 行（16 字节）算出来是
    `16 // 4 = 4 ≠ 8` ⇒ 被当成「维度不符」**静默跳过**，不报错、不提示。

    ⚠ 症状与上面那条正好相反：上面守的是「不该进来的别进来」，
       这条守的是「该进来的别被赶出去」。迁移期两种精度同库共存，
       任何一处仍用 `len(blob) // 4` 都会让 fp16 行**无声消失** ——
       检索照常返回结果，只是永远少了 fp16 那部分候选。

    这条与 `tests/core/test_embed_codec.py::test_检索向量腿在混存库上一条都不丢`
    是同一性质的两个尺度：那条走真 `PaperRetriever` 的端到端召回，
       这条只钉 `_vector_search` 这一层，变异自测打的就是它。
    """
    import sqlite3
    from indexer.search import PaperRetriever
    import core.embed_codec as codec

    p = tmp_path / "fp16.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY,"
                " dim INTEGER, vector BLOB, model TEXT)")
    # 查询向量只沿第一轴 ⇒ 排名就是「各行在第一轴上的投影大小」，
    # 刻意**不用平行向量**：余弦对平行向量恒为 1.0，三行会全平局，
    # 那样这条判据就只验得下「有没有被跳过」，验不出排序（踩过一次）。
    q = [1.0] + [0.0] * 7
    con.execute("INSERT INTO embeddings VALUES (?, 8, ?, 'bge-m3')",
                (1, codec.pack([1.0] + [0.0] * 7, codec.FP32)))
    con.execute("INSERT INTO embeddings VALUES (?, 8, ?, 'bge-m3')",
                (2, codec.pack([0.9, 0.1] + [0.0] * 6, codec.FP16)))
    con.execute("INSERT INTO embeddings VALUES (?, 8, ?, 'bge-m3')",
                (3, codec.pack([0.5, 0.5] + [0.0] * 6, codec.FP32)))
    con.commit(); con.close()

    hits = PaperRetriever(db_path=str(p))._vector_search(q, limit=10)
    assert hits == [1, 2, 3], (
        "三条 dim 都对得上的向量（含 fp16 那条）必须全部召回且按余弦降序，"
        "实际 %r" % (hits,))


def test_跳过向量腿不改变检索结果(tmp_path):
    """最重要的一条：这是性能优化，不能顺手改掉检索行为。"""
    import sqlite3
    from indexer.pipeline import cjk_segment
    from indexer.search import PaperRetriever
    p = tmp_path / "same.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INTEGER, venue TEXT, url TEXT, pdf_path TEXT, citation_count INTEGER, source TEXT, meta_json TEXT)")
    con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    # FTS 表**只建一次** —— 建在插入循环里，第二轮就撞 "table already exists"。
    # 这个坑本轮已经踩了三次，注释留在这儿免得第四次。
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "tokenize='unicode61')")
    for i in range(3):
        con.execute("INSERT INTO papers (id,title) VALUES (?,?)", ("p%d" % i, "可控生成"))
        cur = con.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
                          ("p%d" % i, i, "可控生成 chunk %d" % i, "方法", 4))
        con.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)",
                    (cjk_segment("可控生成 chunk %d" % i), cur.lastrowid, "p%d" % i))
    con.commit(); con.close()
    r = PaperRetriever(db_path=str(p))
    with_vec = r.retrieve("可控生成", top_k=3, use_vector=True)
    without = r.retrieve("可控生成", top_k=3, use_vector=False)
    assert [h["chunk_id"] for h in with_vec] == [h["chunk_id"] for h in without], \
        "库里没有向量时，走不走向量腿结果必须一样"


# ────────── 端到端：_fts_relaxed 必须真的把库大小传进去 ──────────

def _lib_with(n_chunks, hit_chunks, term="学术语料评测"):
    """造一个真库：n_chunks 个块，其中 hit_chunks 个含 term。

    为什么要走真库而不是直接调 `_fts_query_relaxed`：
    「调用方有没有把真实库大小传进阈值」这件事，
    **只有真跑一次 `_fts_relaxed` 才看得见** ——
    直接调查询构造器的话，无论调用方写没写对，测的都是同一个东西。
    """
    import sqlite3
    import tempfile
    from indexer.search import cjk_segment
    from db.indexer.paper_schema import init_db

    # ⚠ 2026-10-02 补 makedirs。
    #   `tempfile.mkdtemp(dir=X)` **不会**自建 X（只建 X 下面的一层），
    #   而 `.cache/probe` 从未入库（`git ls-files .cache` 实测 0 条），
    #   所以全新 clone 上这个目录不存在 → 两条端到端用例必红。
    #   实测复现：把 .cache/probe 改名后跑 → 2 failed, 34 passed。
    #   之前一直绿是因为本机那个目录被历次探针建出来了，属于**碰巧**。
    _probe_dir = Path(__file__).resolve().parents[2] / ".cache" / "probe"
    _probe_dir.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.mkdtemp(dir=str(_probe_dir))
    db = os.path.join(tmp, "n%d_h%d.db" % (n_chunks, hit_chunks))
    conn = sqlite3.connect(db)
    init_db(conn)
    conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) VALUES (?,?,?)",
                 ("p0", "测试论文", "{}"))
    filler = "这是一段与查询无关的中文正文，用来把库撑到目标块数。" * 3
    for i in range(n_chunks):
        body = (("这一段提到了%s。" % term) + filler) if i < hit_chunks else filler
        cur = conn.execute(
            "INSERT INTO chunks (paper_id,seq,section,text,tokens) VALUES (?,?,?,?,?)",
            ("p0", i, "S", body, len(body) // 4))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(body), cur.lastrowid, "p0"))
    conn.commit()
    return db, conn


def test_端到端_大库上合法词不被_fts_relaxed误杀():
    """2200 块 / 词命中 100 块（4.5%）：`_fts_relaxed` 必须真的放行。

    若调用方仍写死下界 60，100 > 60 → 该块被丢；本例只有一个块表达式，
    于是整条查询变空 → **检索返回 0 条**。
    """
    from indexer.search import PaperRetriever
    db, conn = _lib_with(2200, 100)
    try:
        r = PaperRetriever(db)
        assert r._total_chunks(conn) == 2200
        assert _noise_limit(r._total_chunks(conn)) > 100
        got = r._fts_relaxed("学术语料评测", limit=10)
        assert got, ("2200 块库里一个 4.5%% 命中率的词被门控丢弃 —— "
                     "调用方多半没把库大小传进阈值")
    finally:
        conn.close()
        shutil.rmtree(os.path.dirname(db), ignore_errors=True)


def test_端到端_真泛用词仍被_fts_relaxed拦掉():
    """反向：占库 45% 的词必须仍然被拦，否则门控等于没装。"""
    from indexer.search import PaperRetriever
    db, conn = _lib_with(2200, 1000)
    try:
        r = PaperRetriever(db)
        assert r._fts_relaxed("学术语料评测", limit=10) == []
    finally:
        conn.close()
        shutil.rmtree(os.path.dirname(db), ignore_errors=True)
