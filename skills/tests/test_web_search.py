"""Tests for web_search skill."""
from __future__ import annotations

import pytest

from skills.network.web_search import (
    WebSearchInput, WebSearchOutput, _clean, _real_url, _duckduckgo,
    resolve_order, PROVIDERS, run, to_dict, from_dict, DEFAULT_ORDER,
    _arxiv_terms, _arxiv_looks_relevant, _arxiv, _ARXIV_CACHE,
)


class TestClean:
    def test_removes_html_tags(self):
        assert _clean("<b>Hello</b>") == "Hello"

    def test_unescapes_entities(self):
        assert _clean("Hello&nbsp;World") == "Hello World"

    def test_strips_whitespace(self):
        assert _clean("  Hello  ") == "Hello"


class TestRealUrl:
    def test_passthrough(self):
        assert _real_url("https://example.com/page") == "https://example.com/page"

    def test_unwraps_uddg(self):
        url = "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage"
        assert _real_url(url) == "https://example.com/page"


class TestResolveOrder:
    def test_explicit_provider(self):
        assert resolve_order("duckduckgo") == ["duckduckgo"]

    def test_auto_returns_default(self, monkeypatch):
        monkeypatch.delenv("WEB_SEARCH_PROVIDERS", raising=False)
        # 断言的是 DEFAULT_ORDER 本身，而不是把顺序硬编码一份副本：
        # 历史上就是因为复制了一份字面量，provider 顺序改过之后它一直对不上。
        assert resolve_order("auto") == DEFAULT_ORDER

    def test_arxiv_is_first_in_auto(self, monkeypatch):
        """arXiv 必须排在 auto 最前 —— 它是唯一免 Key 且本机可达的源。"""
        monkeypatch.delenv("WEB_SEARCH_PROVIDERS", raising=False)
        assert resolve_order("auto")[0] == "arxiv"

    def test_explicit_arxiv_pins_to_arxiv_only(self):
        assert resolve_order("arxiv") == ["arxiv"]

    def test_empty_string_is_auto(self):
        """空值必须等价于 auto。历史上 "" 会变成 [""]，静默无结果。"""
        assert resolve_order("") == resolve_order("auto")

    def test_env_overrides(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "bing,searxng")
        assert resolve_order("auto") == ["bing", "searxng"]


class TestDuckDuckGo:
    def test_raises_on_empty_results(self, monkeypatch):
        monkeypatch.setattr(
            "skills.network.web_search.urllib.request.urlopen",
            lambda *a, **kw: __import__("io").BytesIO(b"<html></html>"),
        )
        with pytest.raises(RuntimeError, match="empty"):
            _duckduckgo("test query", 5)


class TestArxivTerms:
    def test_keeps_latin_content_words(self):
        assert _arxiv_terms("Dense Passage Retrieval") == [
            "dense", "passage", "retrieval"]

    def test_drops_stopwords_and_short_tokens(self):
        assert _arxiv_terms("how to use the a an of") == []

    def test_pure_chinese_yields_nothing(self):
        # arXiv 元数据几乎全是英文，中文词元永远匹配不上
        assert _arxiv_terms("帮我写个快速排序") == []

    def test_mixed_query_keeps_only_latin_part(self):
        assert _arxiv_terms("帮我写个 Python 快速排序") == ["python"]

    def test_drops_pure_numbers(self):
        assert _arxiv_terms("transformer 2024 2017") == ["transformer"]


class TestArxivGate:
    """相关性闸门：防止 arXiv 对任何 query 都返回东西，从而劫持所有提问。"""

    def _p(self, title, abstract=""):
        return [{"title": title, "abstract": abstract}]

    def test_relevant_english_query_passes(self):
        assert _arxiv_looks_relevant(
            "dense passage retrieval",
            self._p("DPR: Dense Passage Retrieval",
                    "open domain question answering with passage retrieval"),
        )

    def test_pure_chinese_query_always_rejected(self):
        assert not _arxiv_looks_relevant(
            "帮我写个快速排序", self._p("Quicksort", "a sorting algorithm"))

    def test_offtopic_single_token_query_is_admitted(self):
        """**已知局限**，固化在此以免被当成 bug 顺手改掉。

        闸门靠"实义词覆盖率"判定相关性，而 query 只含 1 个拉丁词时覆盖率必然
        是 100%，因此**无法**把它和真正相关的论文区分开。所以
        "帮我写个 Python 快速排序"会捞进一篇标题含 Python 的论文。

        这里选择放行而不是收紧，是因为收紧会误伤"RAG 检索增强"这类
        中英混写、但确实想搜论文的主流 query —— 那是本功能的主用例。
        误纳一篇弱相关论文只是给模型多一段噪声（UI 里 arXiv 标签可见、
        用户能自行判断），误拒则是功能直接不可用。
        """
        assert _arxiv_looks_relevant(
            "帮我写个 Python 快速排序",
            self._p("Python for scientific computing", "numpy tips"))

    def test_multi_term_noise_is_rejected(self):
        """≥2 个实义词时覆盖率才有判别力，此时噪声能被拦住。"""
        assert not _arxiv_looks_relevant(
            "python quicksort implementation",
            self._p("Python for scientific computing", "numpy tips for arrays"))

    def test_most_terms_present_passes_at_threshold(self):
        assert _arxiv_looks_relevant(
            "sparse mixture experts routing",
            self._p("Sparse Mixture-of-Experts", "expert routing and load balancing"),
        )

    def test_empty_result_list_rejected(self):
        assert not _arxiv_looks_relevant("transformer", [])


class TestArxivProvider:
    def _paper(self, **kw):
        p = {
            "arxiv_id": "1706.03762",
            "title": "Attention Is All You Need",
            "abstract": "The dominant sequence transduction models are based on "
                         "complex recurrent or convolutional networks.",
            "arxiv_url": "https://arxiv.org/abs/1706.03762",
        }
        p.update(kw)
        return p

    def _patch_run(self, monkeypatch, value):
        import skills.research.arxiv_search as ax
        monkeypatch.setattr(ax, "run", lambda **kw: value)

    def test_maps_paper_to_web_result_shape(self, monkeypatch):
        _ARXIV_CACHE.clear()
        self._patch_run(monkeypatch, [self._paper()])
        out = _arxiv("attention is all you need", 5)
        assert out[0]["url"] == "https://arxiv.org/abs/1706.03762"
        assert out[0]["source"] == "arXiv"
        assert "dominant sequence transduction" in out[0]["snippet"]

    def test_handles_dict_return_shape(self, monkeypatch):
        """arxiv_search.run() 失败时返回 dict 而不是 list（历史契约）。"""
        _ARXIV_CACHE.clear()
        self._patch_run(monkeypatch, {"papers": [], "error": "限流了"})
        with pytest.raises(RuntimeError, match="限流了"):
            _arxiv("attention is all you need", 5)

    def test_dict_return_with_error_and_papers_raises(self, monkeypatch):
        _ARXIV_CACHE.clear()
        self._patch_run(monkeypatch, {"papers": [self._paper()], "error": "写盘失败"})
        with pytest.raises(RuntimeError, match="写盘失败"):
            _arxiv("attention is all you need", 5)

    def test_gate_rejection_falls_through(self, monkeypatch):
        """闸门不通过要抛出去，让 auto 能顺延到下一个源 —— 而不是硬塞噪声。

        断的是**拒绝原因本身**，不是内部行话。53f3f9b 把文案从「闸门不通���」
        改成了用户能直接执行的「没有英文词元 / 改用英文检索式」，旧断言
        match="闸门" 追的是一个已不在文案里的内部称呼。
        """
        _ARXIV_CACHE.clear()
        self._patch_run(monkeypatch, [self._paper()])
        with pytest.raises(RuntimeError) as ei:
            _arxiv("今天天气怎么样", 5)
        # 拒绝原因必须说得准：纯中文没有英文词元。
        # 53f3f9b 之前这里报的是「命中了但不相关」—— 方向反了，
        # 会诱导用户去调召回阈值，而真正的解法是换检索式。
        assert "没有 arXiv 能匹配的英文词元" in str(ei.value)

    def test_network_error_is_wrapped(self, monkeypatch):
        _ARXIV_CACHE.clear()
        import skills.research.arxiv_search as ax

        def _boom(**kw):
            raise OSError("boom")

        monkeypatch.setattr(ax, "run", _boom)
        with pytest.raises(RuntimeError, match="arxiv 检索失败"):
            _arxiv("attention is all you need", 5)

    def test_cache_avoids_second_call(self, monkeypatch):
        _ARXIV_CACHE.clear()
        calls = []

        def _counting(**kw):
            calls.append(1)
            return [self._paper()]

        self._patch_run(monkeypatch, None)
        import skills.research.arxiv_search as ax
        monkeypatch.setattr(ax, "run", _counting)
        a = _arxiv("attention is all you need", 5)
        b = _arxiv("attention is all you need", 5)
        assert a == b
        assert len(calls) == 1
        _ARXIV_CACHE.clear()

    def test_abstract_is_capped(self, monkeypatch):
        _ARXIV_CACHE.clear()
        self._patch_run(monkeypatch, [self._paper(abstract="x" * 5000)])
        out = _arxiv("attention is all you need", 5)
        assert len(out[0]["snippet"]) <= 1200

    def test_registered_in_providers(self):
        assert "arxiv" in PROVIDERS
        assert PROVIDERS["arxiv"] is _arxiv


class TestRun:
    def test_returns_web_search_output(self, monkeypatch):
        """⚠ 2026-10-02 改：原来这里**真打 DuckDuckGo**（实测 8.01s），
        却只断言 `isinstance(out, WebSearchOutput)` —— 断网时 run() 返回
        带 error 的结果，isinstance 照样成立。**8 秒网络换来一个恒真的断言。**

        现在注入假 provider，断言反而**更强**（真验字段透传），且毫秒级。
        真网络那一路留在 `test_smoke_v2.py` 那种明确命名的 smoke 里。
        """
        def _fake(query, max_results, **kw):
            return [{"title": "T1", "url": "https://a/1", "snippet": "S1"},
                    {"title": "T2", "url": "https://a/2", "snippet": "S2"}]

        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "fake1")
        monkeypatch.setitem(PROVIDERS, "fake1", _fake)
        out = run(WebSearchInput(query="test", max_results=5, provider="auto"))
        assert isinstance(out, WebSearchOutput)
        assert len(out.results) == 2, out.results
        assert out.results[0]["title"] == "T1"
        assert out.results[0]["url"] == "https://a/1"
        assert out.results[0]["snippet"] == "S1"

    def test_max_results被真限住(self, monkeypatch):
        """上面那条注入返回 2 条而 max_results=5；反过来限到 1 才看得出上限生效。"""
        def _fake(query, max_results, **kw):
            return [{"title": f"T{i}", "url": f"https://a/{i}",
                     "snippet": "s"} for i in range(5)]

        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "fake1")
        monkeypatch.setitem(PROVIDERS, "fake1", _fake)
        out = run(WebSearchInput(query="test", max_results=1, provider="auto"))
        assert len(out.results) == 1, out.results

    def test_auto_provider_all_fail_returns_error(self, monkeypatch):
        """⚠ 同上：原来设 4 个**真** provider（google_cse/bing/searxng/
        duckduckgo），期望它们全失败（实测 8.00s）。那等于
        **断网才过、网络正常时反而可能挂** —— 方向完全反了。

        现在注入会抛异常的假 provider：毫秒级，且结果与网络状态无关。
        """
        def _boom(query, max_results, **kw):
            raise RuntimeError("provider unreachable (fake)")

        for name in ("p1", "p2", "p3"):
            monkeypatch.setitem(PROVIDERS, name, _boom)
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "p1,p2,p3")
        out = run(WebSearchInput(query="test", provider="auto"))
        assert len(out.results) == 1, out.results
        assert "error" in out.results[0]


class TestDeadline:
    """整轮预算：没有它，一串不可达的源能把对话卡住 41 秒（2026-09-29 实测）。"""

    def test_slow_provider_cannot_blow_past_budget(self, monkeypatch):
        import time as _t
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "slow1,slow2")

        def _slow(**kw):
            _t.sleep(30)
            return []

        monkeypatch.setitem(PROVIDERS, "slow1", _slow)
        monkeypatch.setitem(PROVIDERS, "slow2", _slow)

        t0 = _t.time()
        out = run(WebSearchInput(query="q", provider="auto", deadline_ms=2000))
        elapsed = _t.time() - t0
        assert elapsed < 6, f"预算失效：耗了 {elapsed:.1f}s"
        assert "error" in out.results[0]

    def test_remaining_budget_is_reported(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "slow1,slow2,slow3")

        def _slow(**kw):
            import time as _t
            _t.sleep(30)
            return []

        for n in ("slow1", "slow2", "slow3"):
            monkeypatch.setitem(PROVIDERS, n, _slow)
        out = run(WebSearchInput(query="q", provider="auto", deadline_ms=1500))
        assert "预算" in out.results[0]["error"]


class TestSerialization:
    def test_to_dict(self):
        inp = WebSearchInput(query="test", max_results=5)
        out = run(inp)
        d = to_dict(out)
        assert "results" in d
        assert "provider_used" in d
        assert "total_ms" in d

    def test_from_dict(self):
        d = {"results": [], "provider_used": "duckduckgo", "total_ms": 100}
        obj = from_dict(d)
        assert obj.results == []
        assert obj.provider_used == "duckduckgo"
        assert obj.total_ms == 100


class TestSafesearch真被应用:
    """`safesearch` 声明了却从没到过任何 provider（2026-10-02 实测并修复）。

    修复前：`run()` 只传 query / max_results，`_searxng` 写死 `safesearch=1`，
    `_bing` / `_google_cse` 干脆不传。调用方传 `off`，6 个源集体无视，
    且没有任何地方会提示 —— 而且「静默强制严格过滤」比「字段不存在」更糟。

    **断言的是 provider 真正发出的 URL/query，不是映射表本身。**
    只测 `_safesearch_值()` 等于测一张我自己的常量表：表对了但没人调用它，
    或者调用了却没放进请求里，用例照样全绿。撬 `_http_get` 抓 URL
    才能证明那个值真的上了线。
    """

    @pytest.fixture
    def 抓URL(self, monkeypatch):
        """记录每个 provider 实际发出的 URL，并回一个最小合法响应。"""
        记 = []
        import json as _json

        def _假httpget(url, timeout=20):
            记.append(url)
            if "searxng" in url or "/search?" in url:
                return _json.dumps({"results": [
                    {"title": "T", "url": "https://a.example/x", "content": "s"}]}).encode()
            return _json.dumps({"webPages": {"value": [
                {"name": "T", "url": "https://a.example/x", "snippet": "s"}]},
                "items": [{"title": "T", "link": "https://a.example/x",
                           "snippet": "s", "displayLink": "a.example"}]}).encode()

        import skills.network.web_search as ws
        monkeypatch.setattr(ws, "_http_get", _假httpget)
        return 记

    @pytest.mark.parametrize("档,期望", [
        ("off", "0"), ("moderate", "1"), ("on", "2"),
    ])
    def test_searxng三档都进了URL(self, 抓URL, monkeypatch, 档, 期望):
        import skills.network.web_search as ws
        monkeypatch.setenv("SEARXNG_URL", "http://sx.example")
        ws._searxng("q", 5, safesearch=档)
        assert any("safesearch=" + 期望 in u for u in 抓URL), \
            f"档 {档} 期望 safesearch={期望}，实际 URL: {抓URL}"

    @pytest.mark.parametrize("档,期望", [
        ("off", "Off"), ("moderate", "Moderate"), ("on", "Strict"),
    ])
    def test_bing三档都进了URL(self, 抓URL, monkeypatch, 档, 期望):
        import skills.network.web_search as ws
        monkeypatch.setenv("BING_SEARCH_KEY", "k")
        ws._bing("q", 5, safesearch=档)
        assert any("safeSearch=" + 期望.replace("Off", "Off") in u
                   for u in 抓URL), f"档 {档} 期望 safeSearch={期望}，实际: {抓URL}"

    @pytest.mark.parametrize("档,期望", [
        ("off", "off"), ("moderate", "active"), ("on", "active"),
    ])
    def test_google_cse三档都进了URL(self, 抓URL, monkeypatch, 档, 期望):
        import skills.network.web_search as ws
        monkeypatch.setenv("GOOGLE_CSE_KEY", "k")
        monkeypatch.setenv("GOOGLE_CSE_CX", "cx")
        ws._google_cse("q", 5, safesearch=档)
        assert any("safe=" + 期望 in u for u in 抓URL), \
            f"档 {档} 期望 safe={期望}，实际: {抓URL}"

    def test_run真的把字段传下去了(self, 抓URL, monkeypatch):
        """钉住 `run()` 那一环：以前它只传两个参数，字段根本到不了 provider。"""
        import skills.network.web_search as ws
        monkeypatch.setenv("SEARXNG_URL", "http://sx.example")
        收到 = {}
        原 = ws._searxng

        def _记参数(**kw):
            收到.update(kw)
            return 原("q", 5, **kw)

        monkeypatch.setitem(ws.PROVIDERS, "searxng", _记参数)
        monkeypatch.setattr(ws, "resolve_order", lambda p: ["searxng"])
        ws.run(WebSearchInput(query="transformer", safesearch="on"))
        assert 收到.get("safesearch") == "on", \
            f"run() 没把 safesearch 传给 provider，收到的是 {收到}"


class Test不支持的源必须说实话:
    """**负控 / 诚实性的一半**：3/6 的 provider 没有「安全搜索」这个概念。

    不说 = 调用方以为「我设了 off 就一定生效」。这条钉的是那句实话必须出现。

    对照的另一半在下面那个类：**支持的源不该出现这句话** ——
    少了那半，一个「无论支持与否都报未应用」的实现能让本类全绿。
    """

    @pytest.mark.parametrize("源", ["arxiv", "bocha", "duckduckgo"])
    def test_无此概念的源会报未应用(self, 源):
        from skills.network.web_search import _safesearch_值
        值, 说明 = _safesearch_值(源, "off")
        assert 值 is None
        assert "未被应用" in 说明 and 源 in 说明, f"说明没点名源和后果：{说明!r}"

    def test_非法档位回退且说明(self):
        from skills.network.web_search import _safesearch_值
        值, 说明 = _safesearch_值("bing", "strict")
        assert 值 == "Moderate"
        assert "回退" in 说明

    def test_支持的源不报未应用(self):
        """负控的另一半：searxng / bing / google_cse 不该被说成「未应用」。"""
        from skills.network.web_search import _safesearch_值
        for 源 in ("searxng", "bing", "google_cse"):
            值, 说明 = _safesearch_值(源, "moderate")
            assert 值 is not None, f"{源} 应支持 safesearch"
            assert "未被应用" not in 说明, f"{源} 明明支持，却报「未被应用」：{说明!r}"


class TestRegion已移除:
    """`region` 于 2026-10-02 从 dataclass 和 input_schema 一并删除。

    删它的理由和 safesearch 留着不同：5/6 的源确实有地区参数，但编码互不相同
    （Bing `mkt=zh-CN` / Google `gl` 两字母码 / SearXNG `region` / DDG 走 HTML
    正则抓取压根没有 / bocha·arxiv 无此概念），映射错了极难被发现 ——
    结果照样返回，只是偏了。

    钉住「它不在了」，是为了防止有人看着 schema 少个字段就顺手加回来
    （那正是它当初被加进来的方式：声明了但没人用）。
    """

    def test_dataclass没有region(self):
        import dataclasses
        字段 = {f.name for f in dataclasses.fields(WebSearchInput)}
        assert "region" not in 字段, "region 已删除，不要重新加回"
        assert "safesearch" in 字段

    def test_input_schema没有region(self):
        import pathlib
        import yaml
        d = yaml.safe_load(
            (pathlib.Path(__file__).resolve().parents[2]
             / "skills" / "network" / "web_search.yaml").read_text(encoding="utf-8"))
        属性 = set(d["input_schema"]["properties"])
        assert "region" not in 属性, "input_schema 里不该再有 region"
        # ⚠ 2026-10-02 这条断言从 4 个字段变成 5 个，是**过期**而不是缺陷。
        #   `deadline_ms` 在 e316623 合法补进 yaml：它本来就在 WebSearchInput
        #   里（web_search.py:491）、run() 也真读（:564），只是 yaml 没声明 ——
        #   而 yaml 是 router 唯一告诉 LLM 的参数契约（skills/router.py:59），
        #   不声明等于「没人会想到去用」。
        #   已逐条核实：dataclass 有 / run() 读 / yaml 声明，三处齐。
        #   所以改的是**测试预期**，不是产品 —— 断言的意图（region 不得回来）
        #   由上一行单独守着，集合断言只是附带的「不许悄悄多字段」。
        # ccf_only 已在受版本控制的 YAML 声明，运行输入同样支持；
        # 此处仍逐项守契约，不因一个过期集合误报 region 回归。
        assert 属性 == {"query", "max_results", "provider", "safesearch",
                        "deadline_ms", "ccf_only"}
        assert d['input_schema']['properties']['ccf_only']['type'] == 'boolean'
        assert d['input_schema']['properties']['ccf_only']['default'] is False
        assert WebSearchInput(query="test").ccf_only is False


@pytest.mark.parametrize("value",["true", 1, None])
def test_non_boolean_ccf_option_never_silently_searches(value,monkeypatch):
    """⚖ `ccf_only` 传**非布尔** ⇒ 必须**明确失败**、**不许搜索**。

    ⚖⚠ 这条判据的前身叫 `test_unimplemented_ccf_option_never_silently_searches`，
    它把 **`True` 也列进了「未实现 ⇒ 不许搜索」**那一档。
    ⚠⚠ **那条前提已经过期了**：写它的时候（上游 `cbbb6b3b`，在一条**隔离分支**上）
    本仓**还没有 CCF 分类器**；后来 `core/ccf_venues.py` 落地了
    ⇒ `ccf_only=True` **变成了真能用的功能**
    ⇒ 判据还在要求「不许搜索」，而产品已经会搜 ⇒ **4 条红**（origin/main 上同样红）。

    ⚖⚖ 拆分后的分工：
      · `True` ⇒ **现在允许搜索并真过滤** ⇒ 由 `test_boolean_ccf_option_really_filters`
        与 `tests/app/backend/test_ccf_rank.py` 守着；
      · **非布尔** ⇒ 仍然必须明确失败、不许搜索 ⇒ **本条**。
    ⇒ 保留的是上游当初那条**意图里仍然成立的那一半**：
      「一个选项不许被静默忽略」—— 静默强转 `"true"` 当成 True
      = 把「调用方传错了」说成「按你说的做了」。
    """
    import skills.network.web_search as ws
    monkeypatch.setattr(ws,'PROVIDERS',{'arxiv':lambda **kw:pytest.fail('不能执行未筛选搜索')})
    out=ws.run(ws.WebSearchInput(query='test',provider='arxiv',ccf_only=value))
    assert not out.ok and out.error and out.ccf_note==out.error
    assert ws.real_results(out.results)==[] and out.ccf_filtered_out==0
    assert ws.from_dict(ws.to_dict(out))==out


def test_boolean_ccf_option_really_filters(monkeypatch):
    """⚖ `ccf_only=True` ⇒ **必须真的搜、也真的筛**。

    ⚖⚠ 这是上面那条过期判据的**另一半**（`True` 那一档）。
    ⚖ 判据的方向是反的：**不许静默忽略这个选项**
      ⇒ 打开它，就必须看得见**筛掉了多少**、**留下的是不是 A 类**。
    ⚠ 断言「搜索确实发生了」是这道判据的**锐处**：
      旧判据断言的是「搜索**不许**发生」—— 那在功能未实现时是对的，
      现在功能实现了，方向必须跟着翻，否则它守的是一个已经不存在的契约。
    """
    import skills.network.web_search as ws

    搜过 = []

    def fake(query, max_results, **kw):
        搜过.append(query)
        return [
            {"title": "A", "url": "https://arxiv.org/abs/1", "snippet": "",
             "source": "arXiv", "comment": "CVPR 2024", "journal_ref": ""},
            {"title": "B", "url": "https://arxiv.org/abs/2", "snippet": "",
             "source": "arXiv", "comment": "some tech report", "journal_ref": ""},
        ]

    monkeypatch.setattr(ws, 'PROVIDERS', {'arxiv': fake})
    out = ws.run(ws.WebSearchInput(query='test', provider='arxiv', ccf_only=True))
    assert 搜过, "ccf_only=True 却没有执行搜索 ⇒ 这个选项被静默忽略了"
    assert out.ok
    assert [r["title"] for r in ws.real_results(out.results)] == ["A"], (
        "ccf_only=True 却没有真过滤：%r" % (out.results,))
    assert out.ccf_filtered_out == 1, (
        "筛掉了 1 条却没报数 ⇒ 用户会把「2 条里只剩 1 条」读成「只搜到 1 篇」")


def test_ccf_default_and_old_payload_are_compatible():
    import skills.network.web_search as ws
    assert ws.WebSearchInput(query='test').ccf_only is False
    out=ws.from_dict({'results':[{'title':'test','url':'https://example.org'}]})
    assert out.ok and out.ccf_note=='' and out.ccf_filtered_out==0
