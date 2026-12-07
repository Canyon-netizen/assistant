"""web_search 的失败契约测试。

为什么单独一个文件：现有 skills/tests/test_web_search.py 主要盯 provider 内部的
解析逻辑（HTML 清洗、arXiv 闸门），**完全没测失败路径的形状**。而失败路径恰恰是
这个模块最危险的地方 —— 它曾经把错误字符串塞进 results 当搜索结果返回
（见 skills/network/web_search.py 里 ERROR_KEY 处的说明），是典型的假绿灯。

这里钉住三件事：
  1. 失败**一定**能被调用方从 ok / error / errors 里读出来，不靠嗅探 results
  2. 失败条目**绝不**和真结果混在同一个 results 里
  3. 每个 provider 无凭据时报的是"缺哪个 key / 哪个 URL"，不是超时也不是空结果

全部用例**不联网**：要么 monkeypatch 掉 urlopen，要么打桩 PROVIDERS。
本机在国内网络环境，实网调用会引入 8s+ 的抖动和不可复现的失败。
"""
from __future__ import annotations

import pytest

from skills.network import web_search as ws
from skills.network.web_search import (
    PROVIDERS, WebSearchInput, WebSearchOutput, ERROR_KEY,
    _bing, _bocha, _duckduckgo, _google_cse, _searxng,
    from_dict, is_error_item, real_results, resolve_order, run, to_dict,
)

# 本模块跑测试期间绝不允许有凭据从环境里漏进来 —— 否则"无凭据"用例全假绿。
CRED_ENV = ("BOCHA_API_KEY", "BING_SEARCH_KEY", "GOOGLE_CSE_KEY",
            "GOOGLE_CSE_CX", "SEARXNG_URL", "WEB_SEARCH_PROVIDERS")

# 设置面板 <select id="settings-web-search-provider"> 提供的可选项（+ auto）。
# 死选项 = 面板能选、PROVIDERS 里没有 → 用户选了必然失败却毫无提示。
UI_PROVIDERS = ("arxiv", "auto", "bocha", "searxng", "duckduckgo",
                "google_cse", "bing")


@pytest.fixture(autouse=True)
def _no_creds(monkeypatch):
    for k in CRED_ENV:
        monkeypatch.delenv(k, raising=False)


def _no_results(**kw):
    """注册一个恒定失败的假 provider（不打网）。"""
    def _fn(query, max_results, **kw2):
        raise RuntimeError(kw.get("msg", "boom"))
    return _fn


# ── 无凭据时的行为 ───────────────────────────────────────────────────────────
#
# 断言的是「错误文本必须点名缺哪个凭据」。不是为了锁死措辞，而是锁死**可读性**：
# 用户在设置里填了 Key 之后搜索还是失败，界面上必须能直接告诉他少填了哪一项。
# 下面每条用例的 match 都是凭据变量名，任何一个改名都会在这里炸出来。

class TestMissingCredentials:

    def test_bocha_names_the_env_var(self, monkeypatch):
        with pytest.raises(RuntimeError, match="BOCHA_API_KEY"):
            _bocha("q", 5)

    def test_bing_names_the_env_var(self, monkeypatch):
        with pytest.raises(RuntimeError, match="BING_SEARCH_KEY"):
            _bing("q", 5)

    def test_searxng_names_the_env_var(self, monkeypatch):
        """SearXNG 缺的是**地址**不是 Key，报错必须说清是 URL 没配。"""
        with pytest.raises(RuntimeError, match="SEARXNG_URL"):
            _searxng("q", 5)

    def test_google_cse_names_both_env_vars(self, monkeypatch):
        """CSE 要 key + cx 两项，缺任一都不能用 —— 报错要点名两个。"""
        with pytest.raises(RuntimeError, match="GOOGLE_CSE_KEY"):
            _google_cse("q", 5)
        with pytest.raises(RuntimeError, match="GOOGLE_CSE_CX"):
            _google_cse("q", 5)

    def test_google_cse_partial_creds_still_rejected(self, monkeypatch):
        """只填一半（CSE 最常见的半吊子配置）必须仍被拒，不能放行去打网。"""
        monkeypatch.setenv("GOOGLE_CSE_KEY", "k")
        with pytest.raises(RuntimeError, match="GOOGLE_CSE_CX"):
            _google_cse("q", 5)

    def test_searxng_blank_string_is_treated_as_unset(self, monkeypatch):
        """设置里留空会存成 ""，不能被当成"配了个空地址"然后去打网。"""
        monkeypatch.setenv("SEARXNG_URL", "   ")
        with pytest.raises(RuntimeError, match="SEARXNG_URL"):
            _searxng("q", 5)

    def test_bocha_blank_key_is_treated_as_unset(self, monkeypatch):
        monkeypatch.setenv("BOCHA_API_KEY", "  ")
        with pytest.raises(RuntimeError, match="BOCHA_API_KEY"):
            _bocha("q", 5)

    def test_bing_blank_key_is_treated_as_unset(self, monkeypatch):
        """只 rstrip 不 strip 时，"   " 是真值，会带着空 key 去打 Bing 换 401。"""
        monkeypatch.setenv("BING_SEARCH_KEY", "   ")
        with pytest.raises(RuntimeError, match="BING_SEARCH_KEY"):
            _bing("q", 5)

    def test_google_cse_blank_values_are_treated_as_unset(self, monkeypatch):
        """同上：空白凭据必须等价于没配，而不是带着空 key 去打 Google。"""
        monkeypatch.setenv("GOOGLE_CSE_KEY", "   ")
        monkeypatch.setenv("GOOGLE_CSE_CX", "   ")
        with pytest.raises(RuntimeError, match="GOOGLE_CSE_KEY"):
            _google_cse("q", 5)

    def test_no_credential_failure_is_a_runtime_error_not_a_timeout(self, monkeypatch):
        """缺凭据必须**立刻**失败。挂机等 20s 超时是最糟的表现：
        用户什么都没填，却要对着转圈等半分钟。"""
        import time as _t
        t0 = _t.time()
        for fn in (_bocha, _bing, _searxng, _google_cse):
            with pytest.raises(RuntimeError):
                fn("q", 5)
        assert _t.time() - t0 < 1.0, "无凭据时不该有任何等待"

    def test_duckduckgo_needs_no_credentials(self, monkeypatch):
        """DDG 是唯一免 Key 的网页源 —— 这一点必须保持，不能哪天被误加上凭据要求。"""
        import skills.network.web_search as m
        monkeypatch.setattr(
            m.urllib.request, "urlopen",
            lambda *a, **kw: __import__("io").BytesIO(b"<html></html>"))
        with pytest.raises(RuntimeError) as ei:
            _duckduckgo("q", 5)
        # 失败原因必须是"这个源没给东西"，不能是"缺凭据" —— 它压根不需要凭据
        assert "未配置" not in str(ei.value)


# ── 失败绝不能混进 results ───────────────────────────────────────────────────

class TestErrorNeverLooksLikeAResult:

    def test_is_error_item_definition(self):
        assert is_error_item({"error": "炸了"})
        assert not is_error_item({"url": "https://x", "error": "部分失败"})
        assert not is_error_item({"url": "https://x"})
        assert not is_error_item("不是 dict")
        assert not is_error_item(None)

    def test_real_results_strips_error_items(self):
        got = real_results([
            {"title": "a", "url": "https://a"},
            {"error": "炸了"},
            {"title": "b", "url": "https://b"},
        ])
        assert [r["url"] for r in got] == ["https://a", "https://b"]

    def test_total_failure_sets_ok_false(self, monkeypatch):
        """核心回归：全失败时 ok 必须是 False，不能靠嗅探 results。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "fake1")
        monkeypatch.setitem(PROVIDERS, "fake1", _no_results(msg="连不上"))
        out = run(WebSearchInput(query="q", provider="auto"))
        assert out.ok is False
        assert out.error
        assert "连不上" in out.error

    def test_total_failure_exposes_per_provider_reasons(self, monkeypatch):
        """每个源分别为什么失败要能拿到 —— 这是唯一有排查价值的信息。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "p_a,p_b")
        monkeypatch.setitem(PROVIDERS, "p_a", _no_results(msg="A炸"))
        monkeypatch.setitem(PROVIDERS, "p_b", _no_results(msg="B炸"))
        out = run(WebSearchInput(query="q", provider="auto"))
        joined = " | ".join(out.errors)
        assert "p_a: A炸" in joined and "p_b: B炸" in joined

    def test_unknown_provider_is_reported_not_silently_empty(self, monkeypatch):
        """provider 传了个不存在的名字，必须明确说"未知搜索源"。"""
        out = run(WebSearchInput(query="q", provider="does_not_exist"))
        assert out.ok is False
        assert "未知搜索源" in out.error

    def test_error_item_never_stands_alone_as_a_result(self, monkeypatch):
        """失败时 results 里那个 error 条目是给 chat.py 的兼容垫片，
        但它绝不能被当成一条搜索结果 —— real_results() 对它必须返回空。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "fake1")
        monkeypatch.setitem(PROVIDERS, "fake1", _no_results())
        out = run(WebSearchInput(query="q", provider="auto"))
        assert real_results(out.results) == []

    def test_mixed_results_get_split_not_merged(self, monkeypatch):
        """provider 返回「真结果 + 失败条目」混在一起时，必须拆开。

        这是"失败伪装成成功"最隐蔽的一种：调用方拿到非空 results 就当成功，
        而那条失败条目会一路混进提示词。
        """
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "mixed")
        monkeypatch.setitem(PROVIDERS, "mixed", lambda query, max_results, **kw: [
            {"title": "真结果", "url": "https://example.com/1"},
            {"error": "后半段检索失败"},
        ])
        out = run(WebSearchInput(query="q", provider="auto"))
        assert out.ok is True
        assert [r["url"] for r in out.results] == ["https://example.com/1"]
        assert not any(is_error_item(r) for r in out.results), "失败条目漏进 results 了"
        assert any("后半段检索失败" in e for e in out.errors), "失败原因被丢弃了"

    def test_all_error_items_means_failure(self, monkeypatch):
        """provider 只返回失败条目时，整轮必须判失败 —— 不能因为
        「results 非空」就当成功（旧实现正是栽在这里）。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "onlyerr")
        monkeypatch.setitem(PROVIDERS, "onlyerr", lambda query, max_results, **kw: [
            {"error": "全是错误"},
        ])
        out = run(WebSearchInput(query="q", provider="auto"))
        assert out.ok is False
        assert "全是错误" in out.error
        assert real_results(out.results) == []

    def test_empty_result_list_is_failure_not_success(self, monkeypatch):
        """搜到 0 条 = 没搜到，不等于成功。ok 必须是 False。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "empty1")
        monkeypatch.setitem(PROVIDERS, "empty1", lambda query, max_results, **kw: [])
        out = run(WebSearchInput(query="q", provider="auto"))
        assert out.ok is False
        assert out.results == [] or all(is_error_item(r) for r in out.results)


# ── 与调用方（app/backend/chat.py）的契约一致 ───────────────────────────────
#
# chat.py 靠 `if web_payload.get("status") == "ok"` 分流，而 status 是它自己
# 根据 out 推出来的。推得对不对，全看 skill 侧给的信号够不够用。
# 这里模拟 chat.py 的判定逻辑，证明它不再需要"嗅探 results"也能判对。

class TestCallerContract:

    @staticmethod
    def _chat_py_judges(out: WebSearchOutput) -> str:
        """复刻 chat.py search_web() 的判定：优先看 ok，其次回退到嗅探。"""
        if not getattr(out, "ok", None):
            return "error"
        return "ok" if real_results(out.results) else "error"

    def test_success_judged_ok(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "good")
        monkeypatch.setitem(PROVIDERS, "good", lambda query, max_results, **kw: [
            {"title": "t", "url": "https://example.com/1"},
        ])
        out = run(WebSearchInput(query="q", provider="auto"))
        assert self._chat_py_judges(out) == "ok"

    def test_failure_judged_error(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "bad")
        monkeypatch.setitem(PROVIDERS, "bad", _no_results())
        out = run(WebSearchInput(query="q", provider="auto"))
        assert self._chat_py_judges(out) == "error"

    def test_to_dict_carries_ok_and_error(self, monkeypatch):
        """to_dict 是 router.register 暴露给上层的形状，必须带上 ok/error，
        否则 HTTP 端点那层又只能靠嗅探 results。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "bad")
        monkeypatch.setitem(PROVIDERS, "bad", _no_results())
        d = to_dict(run(WebSearchInput(query="q", provider="auto")))
        assert d["ok"] is False
        assert d["error"]
        assert isinstance(d["errors"], list)

    def test_to_dict_keeps_legacy_keys(self, monkeypatch):
        """加字段不能删字段 —— 旧消费者还在读这三个键。"""
        d = to_dict(WebSearchOutput(results=[], provider_used="x", total_ms=1))
        for k in ("results", "provider_used", "total_ms"):
            assert k in d

    def test_from_dict_roundtrip_preserves_failure(self, monkeypatch):
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "bad")
        monkeypatch.setitem(PROVIDERS, "bad", _no_results())
        out = run(WebSearchInput(query="q", provider="auto"))
        back = from_dict(to_dict(out))
        assert back.ok is False
        assert back.error == out.error
        assert back.errors == out.errors

    def test_from_dict_legacy_payload_without_ok_fails_closed(self):
        """旧 payload 没有 ok 字段时，判据退化成「剥掉失败条目后还剩不剩东西」。
        残留的失败条目必须被判成失败，而不是被当成搜索结果。"""
        back = from_dict({"results": [{"error": "炸了"}], "provider_used": "",
                          "total_ms": 5})
        assert back.ok is False

    def test_from_dict_legacy_success_payload_still_ok(self):
        back = from_dict({"results": [{"title": "t", "url": "https://x"}],
                          "provider_used": "arxiv", "total_ms": 5})
        assert back.ok is True

    def test_default_constructed_output_is_not_ok(self):
        """fail-closed：默认构造的对象不能默认是成功。"""
        assert WebSearchOutput().ok is False

    def test_legacy_error_item_in_results_still_readable_by_chat_py(self, monkeypatch):
        """chat.py 的 err_items 分支是 `r.get("error") and not r.get("url")`。
        skill 侧塞的兼容条目必须仍然满足它，否则 chat.py 会丢掉全部排查信息
        退化成「没有搜到结果」。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "bad")
        monkeypatch.setitem(PROVIDERS, "bad", _no_results())
        out = run(WebSearchInput(query="q", provider="auto"))
        err_items = [r for r in out.results
                     if isinstance(r, dict) and r.get("error") and not r.get("url")]
        assert err_items, "chat.py 嗅探不到失败条目，排查信息会全丢"


# ── 死选项 ──────────────────────────────────────────────────────────────────
#
# 设置面板能选 = 用户能选。选了却没实现 / 拼错名字 = 静默失败的死选项。

class TestNoDeadOptions:

    def test_every_ui_provider_is_implemented(self):
        for p in UI_PROVIDERS:
            if p == "auto":
                continue
            assert p in PROVIDERS, f"设置面板能选 {p}，但 PROVIDERS 里没有"

    def test_no_phantom_in_default_order(self):
        """auto 顺序里的每个源都必须真的实现了。"""
        for p in ws.DEFAULT_ORDER:
            assert p in PROVIDERS, f"DEFAULT_ORDER 里的 {p} 没实现，永远白等一轮"

    def test_explicit_provider_does_not_silently_fall_back_to_auto(self):
        """显式指定 provider 时不能偷偷换成 auto —— 那会让用户选了
        博查却拿到 arXiv 的结果，且毫无提示。"""
        assert resolve_order("bocha") == ["bocha"]

    def test_arxiv_still_first_in_auto(self, monkeypatch):
        """arXiv 免 Key 且本机可达，必须仍排最前。"""
        assert resolve_order("auto")[0] == "arxiv"


# ── 输入校验 ────────────────────────────────────────────────────────────────

class TestQueryValidation:

    def test_empty_query_fails_fast_with_clear_reason(self, monkeypatch):
        """空 query 以前会丢给 arXiv，换来一句莫名其妙的 HTTP 400。
        现在必须在入口就挡掉，并说清是关键词为空。"""
        out = run(WebSearchInput(query="", provider="arxiv"))
        assert out.ok is False
        assert "关键词" in out.error or "query" in out.error
        assert real_results(out.results) == []

    def test_whitespace_only_query_fails_fast(self):
        out = run(WebSearchInput(query="   \n\t ", provider="arxiv"))
        assert out.ok is False
        assert "关键词" in out.error or "query" in out.error

    def test_empty_query_does_not_reach_any_provider(self, monkeypatch):
        """空 query 不能触发任何一次真实网络调用。"""
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "spy")
        called = []

        def _spy(query, max_results, **kw):
            called.append(query)
            return []

        monkeypatch.setitem(PROVIDERS, "spy", _spy)
        run(WebSearchInput(query="", provider="auto"))
        assert called == [], "空 query 竟然打到了 provider"


# ── 降级矩阵：无 LLM / 无网络时不得静默假装成功 ─────────────────────────────

class TestDegradation:

    @pytest.mark.parametrize("provider", sorted(UI_PROVIDERS))
    def test_every_provider_unconfigured_yields_readable_error(self, provider, monkeypatch):
        """对每个 provider：无凭据 / 不可达都必须给出可读错误，
        绝不能是超时、绝不能是空结果、绝不能是假结果。"""
        if provider == "auto":
            monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "p1,p2")
            monkeypatch.setitem(PROVIDERS, "p1", _no_results(msg="源1失败"))
            monkeypatch.setitem(PROVIDERS, "p2", _no_results(msg="源2失败"))
            out = run(WebSearchInput(query="q", provider="auto"))
        elif provider == "arxiv":
            # arxiv 免 Key，只有"不相关"和"检索失败"两种失败
            import skills.research.arxiv_search as ax
            monkeypatch.setattr(ax, "run", lambda **kw: {"papers": [], "error": "限流"})
            ws._ARXIV_CACHE.clear()
            out = run(WebSearchInput(query="q", provider="arxiv"))
        elif provider == "duckduckgo":
            # 免 Key 的源不能用「没凭据」模拟失败；显式注入不可达，
            # 避免本机网络恰好可用时这条失败合同反而真搜到结果。
            monkeypatch.setitem(PROVIDERS, "duckduckgo", _no_results(msg="搜索源不可达"))
            out = run(WebSearchInput(query="q", provider=provider))
        else:
            out = run(WebSearchInput(query="q", provider=provider))
        assert out.ok is False
        assert out.error, f"{provider} 失败时没给出任何错误说明"
        assert real_results(out.results) == [], f"{provider} 失败却给出了结果"

    def test_deadline_exhaustion_is_reported(self, monkeypatch):
        import time as _t
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", "s1,s2,s3")

        def _slow(**kw):
            _t.sleep(30)
            return []

        for n in ("s1", "s2", "s3"):
            monkeypatch.setitem(PROVIDERS, n, _slow)
        out = run(WebSearchInput(query="q", provider="auto", deadline_ms=1500))
        assert out.ok is False
        assert "预算" in out.error
        assert out.errors


# ── 拒收原因必须说对（2026-10-01）──
#
# 三种拒收情况以前共用一句「命中了但与 query 不太相关」。
# 但纯中文提问的真实原因根本不是「命中了不相关」，而是
# 「query 里一个英文词元都没有，arXiv 只索引英文论文」。
# 用户看到那句话会去调阈值，而真正该做的是配一个能读中文的搜索源。

class TestRejectionReasonIsAccurate:

    def test_纯中文_理由是_没有英文词元(self):
        from skills.network.web_search import _arxiv_relevance
        state, why = _arxiv_relevance("扩散模型可控生成有哪些代表工作",
                                      [{"title": "Controllable Generation",
                                        "abstract": "diffusion model"}])
        assert state == "no_terms"
        assert "英文词元" in why
        assert "arXiv 只索引英文论文" in why
        # 必须给可操作的下一步，不能只说「不相关」
        assert "英文检索式" in why or "搜索源" in why

    def test_有词元但没命中_理由是_不相关(self):
        from skills.network.web_search import _arxiv_relevance
        state, why = _arxiv_relevance("RAG 检索增强",
                                      [{"title": "Scaling Laws", "abstract": "x"}])
        assert state == "no_match"
        assert "词元" in why and "相关性闸门" in why

    def test_只有一个词元_必须说清闸门没有判别力(self):
        """覆盖率 = 1/1 = 100%，阈值在这里完全没起作用。
        不说 = 把一个碰运气说成有依据。"""
        from skills.network.web_search import _arxiv_relevance
        state, why = _arxiv_relevance("RAG 检索增强有哪些代表论文",
                                      [{"title": "RAG systems", "abstract": "rag"}])
        assert state == "weak"
        assert "没有判别力" in why or "恒为" in why

    def test_多词元命中_正常通过(self):
        from skills.network.web_search import _arxiv_relevance
        state, why = _arxiv_relevance(
            "diffusion controllable generation survey",
            [{"title": "diffusion controllable generation",
              "abstract": "a survey"}])
        assert state == "ok"
        assert why == ""

    def test_布尔视图保持向后兼容(self):
        from skills.network.web_search import _arxiv_looks_relevant
        papers = [{"title": "RAG systems", "abstract": "retrieval"}]
        # 1 词元命中：以前放行，现在也必须放行（误伤主用例是不可接受的）
        assert _arxiv_looks_relevant("RAG 检索增强", papers) is True
        assert _arxiv_looks_relevant("扩散模型有哪些工作", papers) is False

    def test_放行但会附上说明(self):
        """不改是否返回结果（那是产品取舍），但要说清证据薄。"""
        from skills.network.web_search import _relevance_note
        hits = [{"title": "RAG systems", "snippet": "retrieval augmented"}]
        note = _relevance_note("arxiv", "RAG 检索增强", hits)
        assert "判别力" in note or "恒为" in note
        # 非 arxiv 源不该被这个逻辑波及
        assert _relevance_note("bocha", "RAG 检索增强", hits) == ""
        # 多词元充分命中时不该多嘴
        assert _relevance_note("arxiv", "diffusion controllable generation",
                               [{"title": "diffusion controllable generation",
                                 "snippet": "survey"}]) == ""

    def test_不使用模块级可变状态传递说明(self):
        """并发下会串味，而且会一直涨。用模块全局传提示是错的做法。"""
        from pathlib import Path
        src = (Path(__file__).resolve().parents[2]
               / "skills" / "network" / "web_search.py").read_text(encoding="utf-8")
        assert "_WEAK_NOTES" not in src
        assert "_relevance_note" in src
