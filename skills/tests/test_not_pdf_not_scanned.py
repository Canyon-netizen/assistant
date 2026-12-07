#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""skills/tests/test_not_pdf_not_scanned.py —— 下载到 HTML 限流页不许说成「扫描件，请装 OCR」。

# 缺陷（2026-10-04 实测，`.cache/probe/probe_fulltext_failure_modes.py` 形态 ③）

把一张 arXiv 的限流 HTML 页面喂给 `fitz.open(stream=..., filetype="pdf")`，
**它不报错** —— 它会当成一个 1 页、没有文本层的文档打开。
于是下游 `_detect_scanned` 判 `is_scanned=True`，紧接着给出：

    no OCR engine available; scanned PDFs cannot be parsed.
    Install one of: macOS: brew install ocrmypdf ...

那一档的实测结果：

    判级   partial
    原因   「装 OCR 引擎」
    返回键 ['pages_total', ..., 'warning', 'ocr', 'text', 'text_source', 'char_count']

⇒ 两处坏：
  ① **报错指向的对象错了**：真相是「下载到的根本不是 PDF」，
     而给出的原因是「这是扫描件，请装 OCR」。用户会去装一个他不需要的
     OCR 引擎，真正的问题（限流/404）还在那儿。
  ② **还产出了 `text` 字段**（全是 `--- Page N ---` 空页标记），
     下游 prompt 会拿到一段垃圾当论文正文。

同族：`skills/research/code_reproduce.py::_friendly_git_error` 里那条
「`git clone not-a-url` 报 does not exist，而 "does not exist"
正是 GitHub 分支的关键词 ⇒ 排错顺序错了会说出「GitHub 返回…」，
而对方压根不是 GitHub」。

# 为什么这道检查必须在 PyMuPDF 之前

`%PDF-` 是 PDF 的硬信号。放在 `fitz.open` 之后就没有意义了 ——
它已经把 HTML 当成合法文档打开了。

PDF 规范允许 `%PDF-` 之前有至多 1024 字节的垃圾（有的生成器会塞 BOM/元数据），
所以判据钉的是「前 1024 字节里能找到 `%PDF-`」，不是「偏移 0 就是 PDF」。

# 全部离线：不联网，不读真库
"""
from __future__ import annotations

import sys
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research.pdf_parser import _dispatch, _sniff_not_pdf  # noqa: E402
from workflows.engine import _classify_result  # noqa: E402

HTML_LIMIT = (b"<!DOCTYPE html><html><head><title>Rate limit</title></head>"
              b"<body>Sorry, too many requests.</body></html>")
HTML_404 = b"<html><body>No such paper</body></html>"
GARBLED = b"this is not a pdf " * 60

# PDF 规范允许 %PDF- 之前有垃圾字节
PDF_WITH_LEADING_JUNK = b"\xef\xbb\xbfsome generator metadata\n" + b"%PDF-1.7\n%%EOF"


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False


def _call_with(payload: bytes, source_value="http://arxiv.org/pdf/1706.03762"):
    """走**生产路径**（registry.call → _dispatch）。

    裸 `run()` 在 fitz 抛异常时是一路冒出来的；`_dispatch` 才有
    `except Exception` 兜底。测「用户会看到什么」必须走生产路径 ——
    否则量到的是装置，不是产品。
    """
    with mock.patch.object(urllib.request, "urlopen", return_value=_Resp(payload)):
        return _dispatch(source="url", source_value=source_value,
                         pages="1-10", extract=["text"])


# ───────────── ① 真正的判据：非 PDF 必须被认出来 ─────────────


class TestNotPdfIsNotScanned:
    @pytest.mark.parametrize("payload,label", [
        (HTML_LIMIT, "限流页"), (HTML_404, "404 页"), (GARBLED, "纯垃圾字节"),
    ])
    def test_非PDF必须判failed且理由指向PDF本身(self, payload, label):
        r = _call_with(payload)
        status, err = _classify_result(r)
        assert status == "failed", (
            "%s 被判成 %s —— 界面上不是失败，就是一份空正文" % (label, status)
        )
        assert "不是 PDF" in err, (
            "%s 的原因里没有「不是 PDF」：%r" % (label, err)
        )

    def test_不许把非PDF说成扫描件或劝人装OCR(self):
        """这条是本文件的核心：**不能出现 OCR 那套话术**。

        ⚠ 禁词表里**不能**放「扫描件」二字 ——
        消息里那句「**它不是扫描件 PDF**」正是要保留的引导语，
        少了它用户还是会往装 OCR 的方向查。
        禁的是「劝人装 OCR」的话术（ocrmypdf / tesseract / scanned PDFs），
        而「不是扫描件」由下面那条独立断言要求存在。
        """
        r = _call_with(HTML_LIMIT)
        err = r.get("error", "")
        for banned in ("scanned PDF", "OCR engine", "ocrmypdf", "tesseract",
                       "no OCR engine"):
            assert banned not in err, (
                "非 PDF 的错误信息里出现了 %r ⇒ 把「不是 PDF」说成了「扫描件」：%r"
                % (banned, err)
            )
        # 反而要**说清**它跟扫描件不是一回事
        assert "不是扫描件" in err, (
            "应该明说「不是扫描件」，否则用户仍然会往装 OCR 的方向查：%r" % err
        )

    def test_非PDF不许产出text字段(self):
        """这一条是另一个独立的坏处：垃圾被当成论文正文喂给下游。"""
        r = _call_with(HTML_LIMIT)
        assert "text" not in r, (
            "非 PDF 却产出了 text=%r —— 它会原样进下游 prompt" % r.get("text")
        )
        assert r.get("char_count") is None
        assert r.get("is_pdf") is False, "返回值里应有 is_pdf=False 供调用方判断"


# ───────────── ② 消息质量：证据要够、指向要对 ─────────────


class TestMessagePointsAtTheRightThing:
    def test_url来源才提arXiv限流(self):
        r = _call_with(HTML_LIMIT)
        assert "arXiv" in r["error"], "url + HTML 正是 arXiv 限流的形态，该点名"

    def test_本地文件不许提arXiv限流(self):
        """同一段话对本地文件说「arXiv 限流」就是**指错了对象**。"""
        msg = _sniff_not_pdf(b"<html><body>x</body></html>", source="file_path")
        assert "arXiv" not in msg, (
            "本地文件不会限流，却建议去查限流：%r" % msg
        )
        assert "路径" in msg or "文件" in msg

    def test_预览不能撑爆一行(self):
        """曾经按 200 字节截，一段重复垃圾把错误信息撑成四行。"""
        msg = _sniff_not_pdf(GARBLED, source="url")
        head = msg.splitlines()[0]
        assert len(head) <= 220, "第一行 %d 字符，太长了" % len(head)
        assert "…" in head, "超长预览应截断并标出来"

    def test_原因里必须带可核对的事实(self):
        """不给事实的报错等于让人猜。"""
        msg = _sniff_not_pdf(HTML_LIMIT, source="url")
        assert str(len(HTML_LIMIT)) in msg, "必须报出字节数（%d）" % len(HTML_LIMIT)
        assert "Rate limit" in msg, "必须带内容开头，让人一眼看出是限流页"


# ───────────── ③ 阴性：真 PDF 不许被这道检查挡下来 ─────────────


class TestRealPdfIsNotBlocked:
    def test_带前导垃圾的真PDF必须放行(self):
        """PDF 规范允许 %PDF- 之前有至多 1024 字节垃圾。"""
        assert _sniff_not_pdf(PDF_WITH_LEADING_JUNK) is None, (
            "带 BOM/前导垃圾的真 PDF 被误判成不是 PDF"
        )

    def test_真PDF走完整条路不挂(self):
        cands = [p for p in sorted(ROOT.glob(
            "pytest-of-zhourui/pytest-*/test_*/papers/*.pdf"))
            if p.stat().st_size > 2000]
        if not cands:
            pytest.skip("仓内没有可用的夹具 PDF")
        payload = cands[0].read_bytes()
        assert payload.startswith(b"%PDF"), "夹具本身就不是 PDF，夹具坏了"
        r = _call_with(payload)
        assert "error" not in r, "真 PDF 被这道检查挡住了：%r" % r.get("error")
        assert r.get("text"), "真 PDF 解析后没有正文"


# ───────────── ④ 404 仍走 HTTP 那条路（别把它也吞成「不是 PDF」）─────────────


def test_下载失败仍报HTTP错误而不是不是PDF():
    """404 是「没下到」，不是「下到了但不是 PDF」——两者的下一步不一样。"""
    exc = urllib.error.HTTPError("u", 404, "Not Found", None, None)
    with mock.patch.object(urllib.request, "urlopen", side_effect=exc):
        r = _dispatch(source="url", source_value="http://arxiv.org/pdf/2401.00001",
                      pages="1-10", extract=["text"])
    status, err = _classify_result(r)
    assert status == "failed"
    assert "404" in err, "应保留 HTTP 状态码：%r" % err
    assert "不是 PDF" not in err, (
        "根本没下到字节，不该被说成「不是 PDF」：%r" % err
    )
