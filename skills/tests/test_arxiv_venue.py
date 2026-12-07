"""pytest tests for arxiv_search venue + citation filters (B-001-2)."""
from __future__ import annotations

import pytest
from unittest.mock import patch
from skills.research.arxiv_search import (
    _filter_by_venue,
    _filter_by_citations,
    _enrich_citations,
)


class TestFilterByVenue:
    def _paper(self, venue: str) -> dict:
        return {"arxiv_id": "2301.00001", "title": "Test", "venue": venue}

    def test_no_filter_returns_all(self):
        papers = [self._paper("NeurIPS"), self._paper("ICML"), self._paper("")]
        assert _filter_by_venue(papers, None) == papers

    def test_case_insensitive(self):
        papers = [self._paper("NeurIPS 2024"), self._paper("neurips"), self._paper("ICLR")]
        result = _filter_by_venue(papers, "neurips")
        assert len(result) == 2

    def test_substring_match(self):
        papers = [self._paper("NeurIPS 2024"), self._paper("ICML 2024"), self._paper("CoLLoc 2024")]
        result = _filter_by_venue(papers, "Neur")
        assert len(result) == 1
        assert result[0]["venue"] == "NeurIPS 2024"

    def test_missing_venue_skipped(self):
        papers = [self._paper("NeurIPS"), {"arxiv_id": "2"}, self._paper("ICML")]
        result = _filter_by_venue(papers, "Neur")
        assert len(result) == 1

    def test_whitespace_stripped(self):
        papers = [self._paper(" NeurIPS ")]
        result = _filter_by_venue(papers, "Neur")
        assert len(result) == 1


class TestFilterByCitations:
    def _paper(self, citation_count: int | None) -> dict:
        return {"arxiv_id": "2301.00001", "title": "Test", "citation_count": citation_count}

    def test_no_filter_returns_all(self):
        papers = [self._paper(10), self._paper(0), self._paper(None)]
        assert _filter_by_citations(papers, None) == papers

    def test_threshold(self):
        papers = [self._paper(5), self._paper(50), self._paper(100), self._paper(None)]
        result = _filter_by_citations(papers, min_citations=50)
        assert len(result) == 2
        assert all(p["citation_count"] >= 50 for p in result)

    def test_missing_count_treated_as_zero(self):
        papers = [self._paper(None), self._paper(10)]
        result = _filter_by_citations(papers, min_citations=1)
        assert len(result) == 1
        assert result[0]["citation_count"] == 10

    def test_zero_threshold_includes_all(self):
        papers = [self._paper(None), self._paper(0), self._paper(1)]
        result = _filter_by_citations(papers, min_citations=0)
        assert len(result) == 3


class TestEnrichCitations:
    def _paper(self, arxiv_id: str) -> dict:
        return {"arxiv_id": arxiv_id, "title": "Test"}

    def test_empty_list(self):
        assert _enrich_citations([]) == {"enriched": 0, "requested": 0}

    @patch("skills.research.arxiv_search._post_json")
    def test_enrich_success(self, mock_post):
        mock_post.return_value = [
            {"citationCount": 100, "venue": "NeurIPS", "year": 2024},
            {"citationCount": 50, "venue": "ICML", "year": 2023},
        ]
        papers = [self._paper("2301.00001"), self._paper("2301.00002")]
        result = _enrich_citations(papers)
        assert result["enriched"] == 2
        assert papers[0]["citation_count"] == 100
        assert papers[0]["venue"] == "NeurIPS"
        assert papers[1]["citation_count"] == 50
        assert papers[1]["venue"] == "ICML"

    @patch("skills.research.arxiv_search._post_json")
    def test_version_stripped_from_arxiv_id(self, mock_post):
        mock_post.return_value = [{"citationCount": 10, "venue": "", "year": 2024}]
        papers = [self._paper("2301.00001v2")]
        _enrich_citations(papers)
        # Should call with arXiv:2301.00001 (no v2)
        called_ids = mock_post.call_args[0][1]["ids"]
        assert "v2" not in called_ids[0]
        assert called_ids[0] == "arXiv:2301.00001"

    @patch("skills.research.arxiv_search._post_json")
    def test_fields_goes_in_query_string_not_body(self, mock_post):
        """REGRESSION: S2's `fields` is a URL-level projection parameter.

        Passing it in the POST body makes S2 silently return the default
        projection — every paper looks like it has no citation data, which is
        indistinguishable from "S2 doesn't index these papers". A response-only
        mock cannot catch this, so assert the request contract itself.
        """
        mock_post.return_value = [{"citationCount": 7, "venue": "ICML", "year": 2024}]
        papers = [self._paper("2301.00001")]
        _enrich_citations(papers)

        url, body = mock_post.call_args[0][0], mock_post.call_args[0][1]
        assert "fields=citationCount" in url, "fields must be a query-string param"
        assert "fields" not in body, "fields must NOT be in the POST body"
        assert body == {"ids": ["arXiv:2301.00001"]}

    @patch("skills.research.arxiv_search._post_json")
    def test_enrichment_writes_back_real_values(self, mock_post):
        """Guard against the silent-default-projection failure mode end to end."""
        mock_post.return_value = [{"citationCount": 193208, "venue": "NeurIPS", "year": 2017}]
        papers = [self._paper("1706.03762")]
        _enrich_citations(papers)
        assert papers[0]["citation_count"] == 193208
        assert papers[0]["venue"] == "NeurIPS"

    @patch("skills.research.arxiv_search._post_json")
    def test_network_error_degrades_gracefully(self, mock_post):
        mock_post.side_effect = RuntimeError("network error")
        papers = [self._paper("2301.00001")]
        result = _enrich_citations(papers)
        assert result["enriched"] == 0
        assert "error" in result
        assert papers[0].get("citation_count") is None

    @patch("skills.research.arxiv_search._post_json")
    def test_non_list_response_degrades(self, mock_post):
        mock_post.return_value = {"error": "bad request"}
        papers = [self._paper("2301.00001")]
        result = _enrich_citations(papers)
        assert result["enriched"] == 0
        assert "error" in result

    @patch("skills.research.arxiv_search._post_json")
    def test_null_item_in_batch(self, mock_post):
        mock_post.return_value = [{"citationCount": 10, "venue": "", "year": 2024}, None]
        papers = [self._paper("2301.00001"), self._paper("2301.00002")]
        result = _enrich_citations(papers)
        assert result["enriched"] == 1
        assert papers[0]["citation_count"] == 10
        assert papers[1].get("citation_count") is None


# ⚠⚠ 2026-10-04 整类重写。
#
# 原来这一条**在测试里把 run() 的逻辑重写了一遍**（原注释：
# "Simulate what run() does after enrichment"）—— 那是**副本**。
# ⇒ run() 里挂告警的那段被删掉 / 挪到过滤之后，这条照样绿。
#   而缺陷恰恰就在那儿：实测（.cache/probe/mvs_probe_s2_order.py，
#   arXiv 返回 3 篇、S2 假失败、min_citations=100）旧代码给出
#     **0 篇 / 零告警**  —— 用户看到「没有结果」，
#     而 arXiv 其实返回了 3 篇、S2 只是被限流了。
#
# ⇒ 下面每条都**真跑 run()**。
#
# ⚠ 夹具的关键形状：arXiv Atom 的条目里**没有 citation_count**。
#   全仓只在一处写它（`_enrich_citations`）。第一版夹具给每篇预置了
#   citation_count，于是 `_filter_by_citations` 成了空操作，
#   探针当场没复现出缺陷 —— 我差点据此写下「子 agent 说错了」。
#   夹具必须照真实形状造。

from skills.research.arxiv_search import run as arxiv_run  # noqa: E402

_ARXIV_RAW = [
    {"arxiv_id": "2301.00001v1", "title": "Paper A"},
    {"arxiv_id": "2301.00002v1", "title": "Paper B"},
    {"arxiv_id": "2301.00003v1", "title": "Paper C"},
]


def _patched_search(papers=None):
    """把 _search_once 打桩成返回固定条目（不联网、不解析 Atom）。"""
    raw = [dict(p) for p in (papers or _ARXIV_RAW)]

    def _fake(query, categories, limit, sort_by, timeout, retries):
        return raw[:limit], None

    return patch("skills.research.arxiv_search._search_once", _fake)


class TestEnrichDegradation:
    """S2 补全失败时的降级：宁可真多、标清楚，也不给一个编造的空结果。"""

    def test_S2失败时不得因为引用数过滤而清空结果(self):
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json",
                   side_effect=RuntimeError("429 rate limit")):
            out = arxiv_run(query="transformer", max_results=10, min_citations=100)
        assert out, (
            "S2 限流导致 min_citations 把结果清空了 —— "
            "citation_count 根本没拿到，那是在**没拿到的字段**上过滤")
        assert len(out) == 3

    def test_S2失败时每篇都挂上告警且说清没过滤(self):
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json",
                   side_effect=RuntimeError("429 rate limit")):
            out = arxiv_run(query="transformer", max_results=10, min_citations=100)
        for p in out:
            w = p.get("enrichment_warning")
            assert w, "有一篇没挂告警 —— 用户会以为这就是按引用数筛过的结果"
            assert "429" in w, "告警里没有真实原因：%r" % w
            assert "没有" in w and "过滤" in w, (
                "告警必须说清**没有**做过滤，否则用户以为过滤生效了：%r" % w)

    def test_S2失败时venue过滤同样不该清空(self):
        # venue 也只由 S2 补（arXiv 侧没有），所以是同一个坑
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json",
                   side_effect=RuntimeError("429 rate limit")):
            out = arxiv_run(query="transformer", max_results=10, venue="NeurIPS")
        assert len(out) == 3, "S2 限流导致 venue 过滤清空了结果"

    def test_S2失败时citation_count必须没有这个键而不是编一个数(self):
        # ⚠ 判据第一版写的是 `not p.get("citation_count")` ——
        #   而变异「编一个 citation_count=0」照样全绿（not 0 is True）。
        #   **0 与「没有」在界面上长得一样**：都会被渲染成「被引 0」，
        #   而真值是「这次压根没拿到引用数」。这正是本项目反复治的那族。
        # ⇒ 断的是**键是否存在**，不是值真不真。
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json",
                   side_effect=RuntimeError("429 rate limit")):
            out = arxiv_run(query="transformer", max_results=10, min_citations=100)
        for p in out:
            assert "citation_count" not in p, (
                "没补到引用数却填了 %r —— 那会被渲染成「被引 0」"
                % p.get("citation_count"))

    def test_S2正常时过滤照旧生效且不挂告警(self):
        """反向：对照组。补全成功 ⇒ 过滤真的做、且没有理由报警。"""
        payload = [{"citationCount": 5000, "venue": "NeurIPS", "year": 2024},
                   {"citationCount": 900, "venue": "ICML", "year": 2023},
                   {"citationCount": 3, "venue": "ICML", "year": 2022}]
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json", return_value=payload):
            out = arxiv_run(query="transformer", max_results=10, min_citations=100)
        # 5000 与 900 都 ≥100 ⇒ 活 2 篇；被丢掉的是 3 那篇。
        # （第一版这里写 len==1，被 900 那个数打脸了 —— 阈值是 >= 不是 >，
        #   而「900 >= 100」这种事只有把数真算一遍才发现得了。）
        assert len(out) == 2, "S2 正常时 min_citations 应当照常过滤（3 引用那篇该被丢）"
        assert {p["citation_count"] for p in out} == {5000, 900}
        assert not out[0].get("enrichment_warning"), (
            "补全成功却报了降级告警 —— 那是无中生有的噪音")

    def test_S2正常时venue过滤照旧生效(self):
        """对照组之二：修失败支**不许**把成功支的 venue 过滤一起修掉。

        ⚠ 这条是给「变异 3」留的牙齿的。修失败支时很容易顺手把
          `else:` 分支里的过滤也挪走 —— 那时候结果集变大，看起来像"更好了"，
          而用户要的过滤悄悄失效了。
        """
        payload = [{"citationCount": 5000, "venue": "NeurIPS", "year": 2024},
                   {"citationCount": 900, "venue": "ICML", "year": 2023},
                   {"citationCount": 3, "venue": "ICML", "year": 2022}]
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json", return_value=payload):
            out = arxiv_run(query="transformer", max_results=10, venue="neurips")
        assert len(out) == 1, "S2 正常时 venue 过滤应当照常生效"
        assert out[0]["venue"] == "NeurIPS"

    def test_S2部分成功时不误报(self):
        """S2 回了非 list 载荷时算失败；这里测「成功但有 null 项」不算失败。"""
        payload = [{"citationCount": 5000, "venue": "NeurIPS", "year": 2024}, None, None]
        with _patched_search(), \
             patch("skills.research.arxiv_search._post_json", return_value=payload):
            out = arxiv_run(query="transformer", max_results=10, min_citations=100)
        # 两篇没补到 ⇒ 按 0 处理 ⇒ 被阈值丢掉。这是**如实**的：
        # S2 确实没给它们的引用数。
        assert len(out) == 1
        assert not out[0].get("enrichment_warning")
