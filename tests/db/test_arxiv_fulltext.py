"""tests/db/test_arxiv_fulltext.py — 全文落地（db/arxiv_source.py 的 fetch_* 部分）

PDF 用 fitz **现场生成**，不是假的字节串 —— 抽文本这一步必须真的跑，
拿 `b"%PDF-fake"` 去测只会证明「代码不抛异常」，证不了「抽得出字」。

被测对象要防的是三件事：
1. 谎报（说落地了其实没有 / 半截文件被当成完整）
2. 重复下载（每天重下一遍几百篇，把限流打爆）
3. 静默失败（一篇下不到，用户却以为全文已齐）
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from db.arxiv_source import (
    ARXIV_MIN_INTERVAL,
    MIN_CACHED_BYTES,
    MIN_FULLTEXT_BYTES,
    extract_pdf_text,
    fetch_fulltext,
    fetch_fulltexts,
    fulltext_path,
    pdf_url_of,
)

_LOREM = ("Large language model agents trained with reinforcement learning "
          "in multi-agent environments. " * 60)


def _real_pdf(text: str = _LOREM) -> bytes:
    """用 fitz 造一份真 PDF。"""
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    try:
        page = doc.new_page()
        # 分行塞进去，单页放不下会自动截断 —— 但要够长以超过阈值
        for i in range(0, len(text), 90):
            page.insert_text((40, 50 + 14 * (i // 90)), text[i:i + 90])
        return doc.tobytes()
    finally:
        doc.close()


def _not_pdf() -> bytes:
    return b"<html><body>Rate limit exceeded</body></html>"


# ── 纯函数 ────────────────────────────────────────────────────────────────


class TestPdfUrl:
    def test_带版本号(self):
        assert pdf_url_of("2305.16291v2") == "https://arxiv.org/pdf/2305.16291v2"

    def test_无版本号就不带(self):
        assert pdf_url_of("2305.16291") == "https://arxiv.org/pdf/2305.16291"

    def test_路径与dpr命名一致(self, tmp_path):
        """DPR 语料和 arXiv 新拉的论文要落在同一个目录、同一种命名。"""
        from db.dpr_source import _safe_local_name
        p = fulltext_path("2305.16291v2", dest_root=tmp_path)
        assert p.name == _safe_local_name("2305.16291") + ".txt"
        assert p.parent == tmp_path

    def test_版本不同落同一个文件(self, tmp_path):
        """v1 和 v2 是同一篇论文，落地路径必须相同，否则会出现两份正文。"""
        a = fulltext_path("2305.16291v1", dest_root=tmp_path)
        b = fulltext_path("2305.16291v2", dest_root=tmp_path)
        assert a == b


class TestExtract:
    def test_抽得出文字(self):
        out = extract_pdf_text(_real_pdf())
        assert "reinforcement learning" in out
        assert len(out) > MIN_FULLTEXT_BYTES

    def test_缺fitz时抛ImportError而不是返回空串(self, monkeypatch):
        """静默返回空串会让上层记成「这篇没全文」，真相是装不了。

        ⚠ PDF 必须在打补丁**之前**造好：`_real_pdf()` 里是
        `pytest.importorskip("fitz")`，补丁一上它就直接 skip 整条用例 ——
        跳过的用例什么都证明不了，还会伪装成「测过了」。
        """
        pdf = _real_pdf()
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *a, **k):
            if name == "fitz":
                raise ImportError("simulated: no fitz")
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        with pytest.raises(ImportError):
            extract_pdf_text(pdf)

    def test_缺fitz时fetch记为失败而不是崩溃(self, tmp_path, monkeypatch):
        """装不了 PyMuPDF 是一次环境问题，不该让整轮夜间拉取抛异常中断。"""
        pdf = _real_pdf()          # 同上：先造好，再打补丁
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *a, **k):
            if name == "fitz":
                raise ImportError("simulated: no fitz")
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        r = fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                           http_get=lambda url: pdf)
        assert r["ok"] is False
        assert "PyMuPDF" in r["error"]


# ── 单篇下载 ──────────────────────────────────────────────────────────────


class TestFetchFulltext:
    def test_成功落地并抽文本(self, tmp_path):
        r = fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                           http_get=lambda url: _real_pdf())
        assert r["ok"] is True and r["error"] is None
        assert r["cached"] is False
        dest = Path(r["path"])
        assert dest.is_file()
        assert "reinforcement learning" in dest.read_text(encoding="utf-8")
        assert r["bytes"] == dest.stat().st_size

    def test_没有残留tmp文件(self, tmp_path):
        fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                       http_get=lambda url: _real_pdf())
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []

    def test_拿到的不是PDF时报错而不是当成功(self, tmp_path):
        """限流页是 HTML。把它当 PDF 存下去，库里就是一条「有全文」的谎报。"""
        r = fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                           http_get=lambda url: _not_pdf())
        assert r["ok"] is False
        assert "不是 PDF" in r["error"]
        assert not list(tmp_path.glob("*.txt")), "失败却在本地留了文件"

    def test_下载异常不抛出且带原因(self, tmp_path):
        def boom(url):
            raise RuntimeError("HTTP Error 429")
        r = fetch_fulltext("2305.16291v2", dest_root=tmp_path, http_get=boom)
        assert r["ok"] is False and "429" in r["error"]

    def test_抽不出文字时报错(self, tmp_path):
        """扫描件/纯图 PDF 抽出来是空的，不能拿空串冒充全文。"""
        r = fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                           http_get=lambda url: _real_pdf("x"))
        assert r["ok"] is False
        assert "低于" in r["error"] or "扫描件" in r["error"]

    def test_已有全文时不重复下载(self, tmp_path):
        """每天重下一遍几百篇 PDF 是纯浪费，也是限流的来源。"""
        calls = []

        def counting(url):
            calls.append(url)
            return _real_pdf()

        fetch_fulltext("2305.16291v2", dest_root=tmp_path, http_get=counting)
        r2 = fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                            http_get=counting)
        assert r2["cached"] is True
        assert len(calls) == 1, "第二次仍然发了请求"

    def test_force能覆盖缓存(self, tmp_path):
        calls = []

        def counting(url):
            calls.append(url)
            return _real_pdf()

        fetch_fulltext("2305.16291v2", dest_root=tmp_path, http_get=counting)
        fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                       http_get=counting, force=True)
        assert len(calls) == 2

    def test_残缺缓存会被重新下载(self, tmp_path):
        """低于缓存阈值的半截文件必须重下 —— 它是崩溃留下的，不是正文。"""
        dest = fulltext_path("2305.16291v2", dest_root=tmp_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("truncated", encoding="utf-8")
        calls = []

        def counting(url):
            calls.append(url)
            return _real_pdf()

        r = fetch_fulltext("2305.16291v2", dest_root=tmp_path,
                           http_get=counting)
        assert r["ok"] and r["cached"] is False
        assert len(calls) == 1
        assert dest.stat().st_size >= MIN_CACHED_BYTES


# ── 批量 ──────────────────────────────────────────────────────────────────


class TestFetchFulltexts:
    def _papers(self, n=3):
        return [{"arxiv_id": "2601.0000%dv1" % i} for i in range(1, n + 1)]

    def test_返回文本按基id索引(self, tmp_path):
        texts, summary = fetch_fulltexts(
            self._papers(2), dest_root=tmp_path,
            http_get=lambda url: _real_pdf())
        assert set(texts) == {"2601.00001", "2601.00002"}, texts
        assert summary["downloaded"] == 2 and summary["failed"] == 0

    def test_失败逐条报出而不是静默跳过(self, tmp_path):
        """静默跳过 = 用户以为全文已齐。必须能指名道姓。"""
        def sometimes(url):
            return _real_pdf() if "00001" in url else _not_pdf()

        texts, summary = fetch_fulltexts(
            self._papers(2), dest_root=tmp_path, http_get=sometimes)
        assert summary["failed"] == 1
        assert [e["arxiv_id"] for e in summary["errors"]] == ["2601.00002v1"]
        assert "不是 PDF" in summary["errors"][0]["error"]
        assert set(texts) == {"2601.00001"}

    def test_limit生效(self, tmp_path):
        texts, summary = fetch_fulltexts(
            self._papers(5), dest_root=tmp_path, limit=2,
            http_get=lambda url: _real_pdf())
        assert summary["attempted"] == 2
        assert len(texts) == 2

    def test_注入http_get时不节流(self, tmp_path):
        """测试注入的假 fetch 不该被节流拖慢（也不该真的打网络）。"""
        t0 = time.monotonic()
        fetch_fulltexts(self._papers(4), dest_root=tmp_path,
                        http_get=lambda url: _real_pdf())
        assert time.monotonic() - t0 < 3.0, "注入路径仍被节流了"

    def test_默认节流间隔符合arXiv要求(self):
        """arXiv Terms of Use：每 3 秒最多 1 个请求。"""
        assert ARXIV_MIN_INTERVAL >= 3.0

    def test_节流会在请求之间sleep(self, tmp_path, monkeypatch):
        """节流是硬约束，必须真的 sleep，不能只是个没人读的常量。

        ⚠ 必须把 `sleep=` **显式注入**：它是函数签名里的默认参数
        （`sleep: Callable = time.sleep`），默认值在**定义时**就绑定了，
        之后再 monkeypatch `time.sleep` 影响不到它。踩过一次：测试里
        改的是 time.sleep，而被观测的其实是早已绑好的原函数，
        于是「一次都没 sleep」被读成「节流没生效」——其实是没在观测。
        """
        slept = []
        # 走真实节流分支：不给 http_get，但把 _http_get 换掉避免真联网
        import db.arxiv_source as mod
        monkeypatch.setattr(mod, "_http_get",
                            lambda url, timeout, retries, backoff: _real_pdf())
        fetch_fulltexts(self._papers(3), dest_root=tmp_path, min_interval=3.0,
                        sleep=slept.append)
        assert slept, "一次都没 sleep —— 节流没生效"
        # 3 篇论文至少要有 2 次间隔（第一篇之前不用等）
        assert len(slept) >= 2, "只在第一篇前等了一次：%s" % slept
        assert sum(slept) >= 3.0, "累计等待不足一个间隔：%s" % slept

    def test_单篇不sleep(self, tmp_path):
        """第一篇之前没有「上一���」可等，不该白等 3 秒。"""
        import db.arxiv_source as mod
        slept = []
        orig = mod._http_get
        mod._http_get = lambda url, timeout, retries, backoff: _real_pdf()
        try:
            fetch_fulltexts(self._papers(1), dest_root=tmp_path,
                            min_interval=3.0, sleep=slept.append)
        finally:
            mod._http_get = orig
        assert slept == [], "第一篇不该 sleep：%s" % slept
