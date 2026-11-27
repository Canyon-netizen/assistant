"""全文获取只访问假 HTTP 和临时文件。"""
import urllib.error

import pytest

from db.arxiv_source import MIN_CACHED_BYTES, fulltext_path
from reading import fulltext
from tests.reading.fakes import FakeHTTP


PAPER_ID = "arxiv:2608.09128v1"


class FakeFetch:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def __call__(self, arxiv_id, *, dest_root):
        self.requests.append((arxiv_id, dest_root))
        return self.result


def test_cache_hit_never_requests(tmp_path):
    cache = fulltext_path(PAPER_ID, tmp_path).with_suffix(".jina.md")
    cache.write_text("中" * MIN_CACHED_BYTES, encoding="utf-8")
    http = FakeHTTP([])
    sleeps = []
    assert fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append) == (
        "中" * MIN_CACHED_BYTES, "jina-cache")
    assert http.requests == sleeps == []


def test_jina_success_writes_separate_cache(tmp_path):
    original = fulltext_path(PAPER_ID, tmp_path)
    original.write_text("A 原全文", encoding="utf-8")
    text = "# 结构化正文\n\n" + "内容" * 200
    http = FakeHTTP([(200, "  " + text + "  ")])
    sleeps = []
    assert fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append) == (
        text, "jina")
    assert original.read_text(encoding="utf-8") == "A 原全文"
    cache = original.with_suffix(".jina.md")
    assert cache.read_text(encoding="utf-8") == text
    assert set(tmp_path.iterdir()) == {original, cache}
    assert http.requests == [("https://r.jina.ai/https://arxiv.org/pdf/2608.09128v1", 60)]
    assert sleeps == []


def test_jina_two_failures_then_success(tmp_path):
    text = "正文" * 200
    http = FakeHTTP([(503, "服务异常"), urllib.error.URLError("连接失败"), (200, text)])
    sleeps = []
    assert fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append) == (text, "jina")
    assert len(http.requests) == 3
    assert sleeps == [2, 4]


def test_fallback_to_pymupdf(tmp_path, monkeypatch):
    path = fulltext_path(PAPER_ID, tmp_path)
    path.write_text("PDF 正文", encoding="utf-8")
    fetch = FakeFetch({"ok": True, "path": str(path), "error": None})
    monkeypatch.setattr(fulltext, "fetch_fulltext", fetch)
    http = FakeHTTP([(200, "  "), (429, "限流"), (503, "不可用")])
    sleeps = []
    assert fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append) == ("PDF 正文", "pymupdf")
    assert sleeps == [2, 4, 6]
    assert fetch.requests == [(PAPER_ID, tmp_path)]
    assert not path.with_suffix(".jina.md").exists()


def test_short_jina_responses_fall_back_without_cache(tmp_path, monkeypatch):
    path = fulltext_path(PAPER_ID, tmp_path)
    path.write_text("PDF 正文", encoding="utf-8")
    fetch = FakeFetch({"ok": True, "path": str(path), "error": None})
    monkeypatch.setattr(fulltext, "fetch_fulltext", fetch)
    http = FakeHTTP([(200, "x" * 500)] * 3)
    sleeps = []
    assert fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append) == (
        "PDF 正文", "pymupdf")
    assert len(http.requests) == 3
    assert sleeps == [2, 4, 6]
    assert fetch.requests == [(PAPER_ID, tmp_path)]
    assert not path.with_suffix(".jina.md").exists()


@pytest.mark.parametrize(("last", "reason"), [
    ((504, "超时"), "HTTP 504"), (TimeoutError("超时细节"), "TimeoutError: 超时细节"),
    ((200, "x" * 500), "HTTP 200（正文只有 500 字节，少于 1000）"),
])
def test_both_fail_report_both_reasons(tmp_path, monkeypatch, last, reason):
    monkeypatch.setattr(fulltext, "fetch_fulltext", FakeFetch({"ok": False, "error": "PDF 无法解析"}))
    http = FakeHTTP([(503, ""), (503, ""), last])
    sleeps = []
    with pytest.raises(fulltext.FulltextError) as raised:
        fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append)
    assert reason in str(raised.value)
    assert "PDF 无法解析" in str(raised.value)
    assert sleeps == [2, 4, 6]


def test_small_cache_is_refetched(tmp_path):
    cache = fulltext_path(PAPER_ID, tmp_path).with_suffix(".jina.md")
    cache.write_text("太短", encoding="utf-8")
    text = "新正文" * 200
    http = FakeHTTP([(200, text)])
    sleeps = []
    assert fulltext.get_text(PAPER_ID, dest_root=tmp_path, http_get=http, sleep=sleeps.append) == (text, "jina")
    assert len(http.requests) == 1
    assert cache.read_text(encoding="utf-8") == text
