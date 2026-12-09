"""中文检索式 → arXiv 英文检索式的桥接测试（2026-09-30 新增）。

## 为什么要有这个功能

实测（真实 arXiv，非打桩）：

    query="大模型推理加速"              → HTTP 200，**0 条**
    query="LLM inference acceleration"  → HTTP 200，10 条

也就是说"搜不到论文"的根因**不是网络被墙，而是查询语言不匹配** ——
arXiv 的索引几乎全是英文，而科研人员日常用中文提问。
所以这个文件守的是"中文提问也能搜到"这条主路径，以及三条不许越过的红线：

1. **原文有结果时绝不改写。** 用户写什么就搜什么，不该被偷偷替换。
2. **改写必须可追溯。** 命中的 paper 要带 query_used / query_rewritten_from，
   否则就是"悄悄换词搜索却不说是隐瞒"。
3. **拿不准就不译。** 术语表里没有的（"量子计算"）宁可退回 0 条，
   也不能瞎译出一个跑题的检索式然后返回一批看着像结果的假命中。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from skills.research import arxiv_search as ax

# 真实实现的引用，供下面几例手动 patch / 还原用。
# 必须在用到它之前定义 —— 靠 fixture 的话，这些用例就不该直接改模块全局。
_ORIG_FETCH = ax._fetch_with_retry


# ── 打桩用的一篇最小论文 ────────────────────────────────────────────────
_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
{entries}
</feed>"""

_ENTRY = """  <entry>
    <id>http://arxiv.org/abs/2401.00001v1</id>
    <title>Test Paper {n}</title>
    <summary>Abstract of test paper {n}.</summary>
    <author><name>Author {n}</name></author>
    <published>2024-01-0{n}T00:00:00Z</published>
    <arxiv:category term="cs.AI"/>
    <link href="http://arxiv.org/abs/2401.0000{n}v1" title="pdf"/>
  </entry>"""


def _feed(n: int) -> bytes:
    entries = "\n".join(_ENTRY.format(n=i % 9 + 1) for i in range(n))
    return _FEED.format(entries=entries).encode("utf-8")


@pytest.fixture
def fake_arxiv(monkeypatch):
    """记录每次请求用的 search_query，并按预设脚本返回结果。

    返回一个 controller：`.calls` 看发出去的检索式，`.script` 改返回策略。
    """
    box = {"calls": [], "script": [(_feed(3), None)]}

    def _fake(url, timeout=None, retries=None):
        # 从 URL 里还原 search_query，测试要断言的就是它
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(url).query).get("search_query", [""])[0]
        box["calls"].append(qs)
        idx = min(len(box["calls"]) - 1, len(box["script"]) - 1)
        payload, err = box["script"][idx]
        if err:
            return b"<html>not xml</html>"
        return payload

    monkeypatch.setattr(ax, "_fetch_with_retry", _fake)
    return box


# ══════════════ 1. _rewrite_zh_to_en 纯函数 ══════════════


def test_case_001():
    en, hits = ax._rewrite_zh_to_en("大模型推理加速")
    assert "large language model" in en
    assert "inference acceleration" in en
    assert set(hits) == {"大模型", "推理加速"}


def test_case_002():
    en, hits = ax._rewrite_zh_to_en("人类反馈强化学习")
    assert en == "reinforcement learning from human feedback"
    assert hits == ["人类反馈强化学习"]


def test_query():
    en, hits = ax._rewrite_zh_to_en("speculative decoding")
    assert en == ""
    assert hits == []


def test_case_003():
    en, hits = ax._rewrite_zh_to_en("量子计算")
    assert en == ""
    assert hits == []


def test_case_004():
    en, _ = ax._rewrite_zh_to_en("帮我找几篇关于扩散模型的论文")
    assert en == "diffusion model"
    assert not ax._CJK_RE.search(en), "不该残留中文"


def test_case_005():
    en, _ = ax._rewrite_zh_to_en("KV 缓存优化")
    assert en == "KV cache optimization"


def test_case_006():
    assert ax._rewrite_zh_to_en("") == ("", [])
    assert ax._rewrite_zh_to_en(None) == ("", [])


def test_arXiv():
    # 塞足够多的不同术语，把译后词数顶过上限
    long_zh = " ".join(list(ax._ZH_EN_TERMS)[:40])
    en, _ = ax._rewrite_zh_to_en(long_zh)
    assert en == ""
    assert ax._REWRITE_MAX_WORDS == 25


def test_case_007():
    # 这几个是实测踩过的，不该被漏掉
    for term in ("大模型", "推理加速", "投机解码", "量化", "幻觉", "微调"):
        assert term in ax._ZH_EN_TERMS, f"术语表漏了 {term}"


def test_case_008():
    for zh, en in ax._ZH_EN_TERMS.items():
        assert en and en.isascii(), f"{zh} -> {en!r} 译文应为非空 ASCII"
        assert "  " not in en, f"{zh} 译文有双空格"


# ══════════════ 2. _has_cjk ══════════════


def test_case_009():
    assert ax._has_cjk("大模型")
    assert ax._has_cjk("混合 abc 文本")
    assert not ax._has_cjk("pure english query")
    assert not ax._has_cjk("")
    assert not ax._has_cjk(None)


# ══════════════ 3. run() 的双重检索 ══════════════


def test_query_2(fake_arxiv):
    fake_arxiv["script"] = [(_feed(0), None), (_feed(4), None)]   # 第一次 0 条
    out = ax.run(query="大模型推理加速", max_results=5, retries=0)
    assert len(out) == 4, "改写后应该搜到论文"
    assert len(fake_arxiv["calls"]) == 2, "应该发了两次请求"
    # 第二次必须是英文检索式
    assert "大模型" not in fake_arxiv["calls"][1]
    assert "inference acceleration" in fake_arxiv["calls"][1]


def test_case_010():
    """这是本功能最要紧的一条：改写了就得说出来。"""
    import skills.research.arxiv_search as m
    orig = m._fetch_with_retry
    calls = []

    def _fake(url, timeout=None, retries=None):
        from urllib.parse import urlparse, parse_qs
        calls.append(parse_qs(urlparse(url).query).get("search_query", [""])[0])
        return _feed(0) if len(calls) == 1 else _feed(2)

    m._fetch_with_retry = _fake
    try:
        out = m.run(query="大模型推理加速", max_results=3, retries=0)
    finally:
        m._fetch_with_retry = orig
    assert len(out) == 2
    for p in out:
        assert p["query_rewritten_from"] == "大模型推理加速"
        assert "large language model" in p["query_used"]
        assert p["query_rewrite_terms"]


def test_case_011():
    import skills.research.arxiv_search as m
    calls = []

    def _fake(url, timeout=None, retries=None):
        from urllib.parse import urlparse, parse_qs
        calls.append(parse_qs(urlparse(url).query).get("search_query", [""])[0])
        return _feed(3)

    m._fetch_with_retry = _fake
    try:
        out = m.run(query="transformer", max_results=3, retries=0)
    finally:
        m._fetch_with_retry = _ORIG_FETCH
    assert len(calls) == 1, "英文原文已有结果，不该发第二次请求"
    assert len(out) == 3
    assert "query_used" not in out[0], "没改写就不该挂改写标记"


def test_queryarXiv():
    calls = []

    def _fake(url, timeout=None, retries=None):
        calls.append(url)
        return _feed(3)

    ax._fetch_with_retry = _fake
    try:
        out = ax.run(query="大模型", max_results=3, retries=0)
    finally:
        ax._fetch_with_retry = _ORIG_FETCH
    assert len(calls) == 1
    assert len(out) == 3


def test_auto_zhFalse(fake_arxiv):
    fake_arxiv["script"] = [(_feed(0), None), (_feed(4), None)]
    out = ax.run(query="大模型推理加速", max_results=5, auto_zh=False, retries=0)
    assert out == []
    assert len(fake_arxiv["calls"]) == 1, "关了就不该发第二次"


def test_parse_failure_does_not_retry_with_rewrite():
    """解析失败时不改写重试：那是网关/限流，跟语言无关，不该再花一次请求。

    ⚠⚠ 2026-10-22（清 F811）：本函数原先叫 `test_case_001`，
    与文件上方那条 `test_case_001`（`_rewrite_zh_to_en` 的改写口径）**同名**
    ⇒ 后者被覆盖 ⇒ **上面那条判据从未执行过**
    （pytest 只收集到最后一份，报告里却数得出来 ⇒ 「恒绿不是绿」）。
    两条判据守的是**不同的东西**（改写口径 vs 解析失败不重试），
    ⇒ 都不能删 ⇒ 把这条**改名**成能说明差别的名字，让两条都跑。
    """
    calls = []

    def _fake(url, timeout=None, retries=None):
        calls.append(url)
        return b"<html>gateway error</html>"

    ax._fetch_with_retry = _fake
    try:
        out = ax.run(query="大模型推理加速", max_results=5, retries=0)
    finally:
        ax._fetch_with_retry = _ORIG_FETCH
    assert isinstance(out, dict) and "error" in out
    assert len(calls) == 1, "解析失败不该再发改写后的请求"


def test_case_012():
    def _fake(url, timeout=None, retries=None):
        return _feed(0)

    ax._fetch_with_retry = _fake
    try:
        out = ax.run(query="大模型", max_results=5, retries=0)
    finally:
        ax._fetch_with_retry = _ORIG_FETCH
    assert out == []


def test_export_bibtex():
    state = {"n": 0}

    def _fake(url, timeout=None, retries=None):
        state["n"] += 1
        return _feed(0) if state["n"] == 1 else _feed(2)

    ax._fetch_with_retry = _fake
    try:
        out = ax.run(query="大模型推理加速", max_results=3,
                     export_bibtex=True, bibtex_out="/nonexistent-dir-xyz/p.bib",
                     retries=0)
    finally:
        ax._fetch_with_retry = _ORIG_FETCH
    assert isinstance(out, dict), "走 export 分支就要返回 dict（历史契约）"


# ══════════════ 4. 注册面 ══════════════


def test_auto_zh_RUN_KEYSMETADATA():
    assert "auto_zh" in ax._RUN_KEYS
    assert "auto_zh" in ax.METADATA["inputs"]
    assert ax.METADATA["inputs"]["auto_zh"]["default"] is True


def test_case_013():
    assert ax.SKILL_VERSION == "1.8.0"


def test_dispatchauto_zh():
    seen = {}

    def _fake(url, timeout=None, retries=None):
        seen["url"] = url
        return _feed(2)

    ax._fetch_with_retry = _fake
    try:
        r = ax._dispatch(query="transformer", max_results=2, auto_zh=False)
    finally:
        ax._fetch_with_retry = _ORIG_FETCH
    assert isinstance(r, list)


# ══════════════ 5. 语义完整性：宁可 0 条也不跑题 ══════════════
#
# 上面那批测试只验了"能改写"。这一批守的是反方向 ——
# 早期实现把没译掉的中文**一律删掉**，于是
#     「扩散模型可控生成」 → "diffusion model"    ← 「可控生成」被静默丢弃
# 返回了一批看着像 diffusion model、实则跟可控生成无关的论文。
# 真实机器上验证过：改前返回 3 条跑题结果，改后返回 0 条。


def test_untranslated_semantic_blocks_rewrite():
    """识别不出的检索语义 → 拒绝改写（不能删掉它装作没这回事）。"""
    en, hits = ax._rewrite_zh_to_en("扩散模型可控生成")
    assert en == "", "「可控生成」被丢弃后就是跑题，必须拒绝"
    assert hits == ["扩散模型"], "应记录命中了什么，便于排查"


def test_filler_phrases_do_not_block_rewrite():
    """句式/虚词不算检索语义，剥掉后照常改写。"""
    en, _ = ax._rewrite_zh_to_en("帮我找几篇关于扩散模型的论文")
    assert en == "diffusion model"


def test_time_phrases_are_stripped_not_treated_as_semantics():
    """时间限定是状语，不是检索语义。"""
    for q, want in [
        ("检索近三个月关于扩散模型", "diffusion model"),
        ("检索最近3年关于大模型幻觉的论文", None),      # 只断言非空即可
        ("检索2024年以来的图神经网络论文", None),
        ("2019年以前的注意力机制综述", None),
        ("过去两年多模态大模型研究", "multimodal large language model"),
    ]:
        en, _ = ax._rewrite_zh_to_en(q)
        assert en, f"{q!r} 里的时间状语不该导致拒绝改写"
        if want:
            assert en == want


def test_digits_do_not_split_cjk_segments():
    """数字不能把 CJK 片段劈开。

    踩过的坑：片段正则只匹配汉字，于是「最近3年」被数字劈成
    「最近」+「年」两段，「年」成了孤立残留被当成真语义，
    整句白白拒绝改写。回归钉死这条。
    """
    seg = "2019年以前"
    assert ax._strip_filler(seg) == "", "绝对年份 + 以前 应被剥干净"


def test_filler_strip_prefers_longest_first():
    """虚词剥离必须长词优先。

    踩过的坑：单字「篇」在「几篇」之前被删，「几篇关于」→「几关于」→「几」，
    剩一个孤零零的「几」被当成真语义，「帮我找几篇关于扩散模型的论文」
    本该能改写却整句被拒。
    """
    assert ax._strip_filler("帮我找几篇关于") == ""
    assert ax._strip_filler("的论文") == ""


def test_bare_semantic_word_is_not_stripped():
    """反向：真语义绝不能被当成虚词剥掉。"""
    assert ax._strip_filler("可控生成") == "可控生成"
    assert ax._strip_filler("保护") == "保护"


def test_real_semantic_stays_blocked_end_to_end(fake_arxiv):
    """端到端：语义残缺的句子不该发出第二次请求。"""
    fake_arxiv["script"] = [(_feed(0), None), (_feed(4), None)]
    out = ax.run(query="扩散模型可控生成", max_results=5, retries=0)
    assert out == []
    assert len(fake_arxiv["calls"]) == 1, "识别不出语义时不该拿半截查询去搜"


# ══════════════ 6. LLM 兜底（术语表吃不下的长尾）══════════════
#
# 术语表只有 84 条，覆盖不到的领域词（"可控生成""持续学习"）就退回 0 条。
# LLM 兜底补这一段，但有三个必须守住的点：
#   · 传的是**原始 query**，不是被术语表拒绝的半成品
#   · LLM 拿不到 / 超时 / 返回垃圾 → 只是少一条路径，**绝不让检索失败**
#   · 用了 LLM 必须标出来（query_rewrite_source），不许和术语表混为一谈

@pytest.fixture
def llm_hook(request):
    """把 LLM 改写钩子装上，并还原。"""
    saved = ax._REWRITE_HOOK
    def _set(fn):
        ax.set_rewrite_hook(fn)
    yield _set
    ax._REWRITE_HOOK = saved


def test_hook_interface_exists():
    """skill 侧只提供接口，不自己 import app（保持 skills/ 不依赖 app.*）。"""
    assert callable(ax.set_rewrite_hook)
    assert hasattr(ax, "_REWRITE_HOOK")
    import ast
    tree = ast.parse(open(ax.__file__, encoding="utf-8").read())
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad += [a.name for a in node.names if a.name.split(".")[0] == "app"]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "app":
            bad.append(node.module)
    assert not bad, f"skills/ 不得反向依赖 app.*：{bad}"


def test_llm_fallback_used_when_table_fails(fake_arxiv, llm_hook):
    """术语表处理不了 → 问 LLM。"""
    seen = []

    def _hook(q):
        seen.append(q)
        return "controllable generation diffusion model"

    llm_hook(_hook)
    fake_arxiv["script"] = [(_feed(0), None), (_feed(3), None)]
    out = ax.run(query="扩散模型可控生成", max_results=5, retries=0)
    assert len(out) == 3
    assert seen == ["扩散模型可控生成"], "要传**原始**中文 query，不是被拒绝的半成品"
    assert out[0]["query_rewrite_source"] == "llm"
    assert out[0]["query_used"] == "controllable generation diffusion model"


def test_table_hit_does_not_call_llm(fake_arxiv, llm_hook):
    """术语表能处理就别浪费 LLM 调用（成本 + 延迟 + 不确定性）。"""
    called = []
    llm_hook(lambda q: called.append(q) or "should not be used")
    fake_arxiv["script"] = [(_feed(0), None), (_feed(2), None)]
    out = ax.run(query="大模型推理加速", max_results=5, retries=0)
    assert len(out) == 2
    assert called == [], "术语表命中时不该调 LLM"
    assert out[0]["query_rewrite_source"] == "table"


def test_original_hit_never_rewrites(fake_arxiv, llm_hook):
    """原文就有结果 —— 术语表和 LLM 都不该碰。"""
    called = []
    llm_hook(lambda q: called.append(q) or "x")
    fake_arxiv["script"] = [(_feed(3), None)]
    out = ax.run(query="speculative decoding", max_results=5, retries=0)
    assert len(out) == 3
    assert called == []
    assert len(fake_arxiv["calls"]) == 1


def test_llm_unavailable_degrades_gracefully(fake_arxiv, llm_hook):
    """LLM 抛异常 → 只少一条兜底路径，检索照常返回空，不炸。"""
    def _boom(q):
        raise RuntimeError("LLM 超时")
    llm_hook(_boom)
    fake_arxiv["script"] = [(_feed(0), None), (_feed(3), None)]
    out = ax.run(query="扩散模型可控生成", max_results=5, retries=0)
    assert out == [], "LLM 挂了应该退回 0 条，而不是抛异常"


def test_llm_garbage_output_is_rejected(fake_arxiv, llm_hook):
    """LLM 返回废话/超长文本时不该拿去搜（省请求 + 防污染）。"""
    for junk in ["", "   ", "Sorry, I cannot help with that.",
               "Here is the translated query:\ncontrollable generation",
               "x" * 500]:
        llm_hook(lambda q, j=junk: j)
        fake_arxiv["calls"].clear()
        fake_arxiv["script"] = [(_feed(0), None), (_feed(3), None)]
        out = ax.run(query="扩散模型可控生成", max_results=5, retries=0)
        assert out == [], f"垃圾输出 {junk[:20]!r} 不该被采用"
        assert len(fake_arxiv["calls"]) == 1, "不该为垃圾输出再发一次请求"


def test_no_hook_installed_is_fine(fake_arxiv):
    """没注入 hook（纯 skill 单跑）也能正常工作。"""
    saved = ax._REWRITE_HOOK
    ax._REWRITE_HOOK = None
    try:
        fake_arxiv["script"] = [(_feed(0), None), (_feed(3), None)]
        out = ax.run(query="扩散模型可控生成", max_results=5, retries=0)
        assert out == []
        assert len(fake_arxiv["calls"]) == 1
    finally:
        ax._REWRITE_HOOK = saved


def test_auto_zh_llm_false_disables_fallback(fake_arxiv, llm_hook):
    called = []
    llm_hook(lambda q: called.append(q) or "x")
    fake_arxiv["script"] = [(_feed(0), None), (_feed(3), None)]
    out = ax.run(query="扩散模型可控生成", max_results=5, auto_zh_llm=False, retries=0)
    assert out == []
    assert called == [], "关了就不该调 LLM"


def test_auto_zh_llm_in_registry_surface():
    assert "auto_zh_llm" in ax._RUN_KEYS
    assert "auto_zh_llm" in ax.METADATA["inputs"]


# ──────────────────────────────────────────────────────────────────
# 疑问句式这一族（2026-10-02 补）
#
# 起因实测：`_rewrite_zh_to_en` 直接调用，11 条真实科研提问里只过 3 条，
# 失败的全是「<术语> + 疑问后缀」这一种形状：
#     注意力机制                  → 'attention mechanism'   通过
#     帮我找几篇关于注意力机制的论文     → 'attention mechanism'   通过
#     注意力机制怎么实现的           → ''   认出术语却吐空串
#     注意力机制是什么              → ''
#     注意力机制是如何实现的          → ''
# 而「注意力机制是什么」几乎是最基础的一句提问。
#
# 这不是推翻 ecc0cd8「宁可搜不到也不要查错」的规矩 —— 恰恰是照它执行：
# 那边把残留中文分成「句式/虚词→丢掉」和「真检索语义→拒绝改写」，
# 疑问词属前者（不承载检索语义），只是枚举时漏了「怎么/如何/为什么/是什么」这一族。
# 上表本来就有「有哪些/有没有/是多少」三个疑问句式。
# ──────────────────────────────────────────────────────────────────


def test_interrogative_suffix_does_not_block_rewrite():
    """<术语> + 疑问后缀 → 照常改写（疑问词是句式，不是检索语义）。"""
    cases = [
        ("注意力机制怎么实现的", "attention mechanism"),
        ("注意力机制怎么实现", "attention mechanism"),
        ("注意力机制是怎么实现的", "attention mechanism"),
        ("注意力机制是如何实现的", "attention mechanism"),
        ("注意力机制是什么", "attention mechanism"),
        ("注意力机制有什么", "attention mechanism"),
        ("注意力机制是哪些", "attention mechanism"),
        ("注意力机制怎么样的", "attention mechanism"),
    ]
    for q, want in cases:
        en, _ = ax._rewrite_zh_to_en(q)
        assert en == want, f"{q!r} 里的疑问句式不该导致拒绝改写，实际 {en!r}"


def test_copula_is_filler_not_unknown_semantics():
    """系词「是」是句式。

    成因实测（第一版补错了地方）：`_strip_filler` 按长度降序剥，
    「是如何实现的」会先命中更长的「如何实现的」，剥完剩下孤零零的「是」——
    它不在表里，于是被当成「识别不出的检索语义」，整句拒绝。
    补「是如何」没用，因为那条路径根本走不到。
    """
    assert ax._strip_filler("是如何实现的") == ""
    assert ax._strip_filler("是什么") == ""


def test_adding_interrogatives_does_not_weaken_semantic_gate():
    """**反向钉住**：疑问词补进去了，但真检索语义必须**仍然**被拒。

    这是本组测试里最重要的一条。补虚词表最危险的失败模式是
    「为了让它通，把闸门拆了」——那会退回到 ecc0cd8 之前的版本，
    拿一批跑题的假命中骗用户。
    """
    # 命中了术语表、但剥完还剩真检索语义 ⇒ 卡在**第二道**闸门
    for q in [
        "扩散模型可控生成",
        "注意力机制为什么有效",      # 「有效」是用户真要的限定
        "注意力机制的实现在哪",
        "注意力机制的效果如何",      # 「效果」是真语义
    ]:
        en, hits = ax._rewrite_zh_to_en(q)
        assert en == "", f"{q!r} 里的真检索语义被丢弃了就是跑题，实际 {en!r}"
        assert hits, f"{q!r} 应记录命中了什么"

    # 「是非监督学习」整个不在术语表里 ⇒ 卡在**第一道**闸门（没命中任何术语）。
    # 所以这里不能断言 hits 非空 —— 它返回 ("", []) 是正确的。
    # 本文件第一版把它和上面混在一起断言 hits，被这条真实行为打红。
    en, hits = ax._rewrite_zh_to_en("是非监督学习的方法")
    assert en == "" and hits == []


def test_filler_table_still_has_no_bare_implement():
    """守住「不收裸『实现』」这条线。

    「可控实现」「实现方法」里的「实现」是用户要的限定词；
    一旦把裸「实现」加进虚词表，这两句就会退化成跑题查询。
    """
    for bad in ("实现", "原理", "方法", "应用", "有效"):
        assert bad not in ax._ZH_FILLER, f"裸「{bad}」不该进虚词表，它是可能的检索语义"
