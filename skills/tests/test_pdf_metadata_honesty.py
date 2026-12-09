r"""pdf_metadata 诚实降级回归测试（A6：不得伪造元数据 + 引擎必须看得见）。

背景（2026-10-01 实测，本机未装 pypdf）：

    get_metadata(".../nope.pdf")  # 文件根本不存在
    -> {"title": "Mock Document - nope.pdf", "author": "Unknown",
        "page_count": 10, "pdf_version": "1.4", "file_size": 1048576,
        "_mock": True, "_warning": "pypdf not available, using mock data"}
    引擎判定: ok（无错误信号）

page_count / file_size / pdf_version 三个字段**全是编的**，唯一的线索
`_warning` 带下划线前缀，而 workflows/engine.py 的 _ERROR_KEYS 是精确匹配，
匹配不上 → 调用方和工作流引擎都把「什么都没读到」当成「成功读到元数据」。

本文件的断言全部落在**可观测后果**上（返回值形状 / 引擎错误信号 / 磁盘无关），
而不是只测新加的辅助函数。
"""
from __future__ import annotations

import sys
import types

import pytest

from skills.media import pdf_metadata
from skills.media.pdf_metadata import (
    PdfMetadataInput,
    get_metadata,
    register,
    run,
    to_dict,
)
from workflows.engine import _result_error_signals

# 伪造元数据里被编造出来的字段，任何一个出现在失败返回值里都是造假
_FABRICATED = ("page_count", "file_size", "pdf_version", "title", "author")


class _FakeRouter:
    """最小 router，只为验证 register() 注册出来的东西能吃 kwargs。"""

    def __init__(self):
        self.fn = None

    def register(self, name, run_fn, metadata=None):
        self.fn = run_fn


@pytest.fixture
def existing_pdf(tmp_path, monkeypatch):
    """一个确实存在的文件（内容无所谓，pypdf 装没装才是变量）。"""
    p = tmp_path / "real.pdf"
    p.write_bytes(b"%PDF-1.4\n%fake body for tests\n")
    return p


@pytest.fixture
def no_pypdf(monkeypatch):
    """强制 pypdf 不可用（不依赖本机装没装）。"""
    monkeypatch.setattr(pdf_metadata, "_has_pypdf", lambda: False)


@pytest.fixture
def fake_pypdf(monkeypatch):
    """注入一个假的 pypdf 模块，走通「依赖可用」的成功路径。"""

    class _Reader:
        def __init__(self, path):
            self.metadata = {"/Title": "Real Title", "/Author": "Real Author"}
            self.pages = [None, None, None]          # 3 页
            self.pdf_version = "1.7"
            self.outline = [{"/Title": "Ch1"}]

    mod = types.ModuleType("pypdf")
    mod.PdfReader = _Reader
    monkeypatch.setitem(sys.modules, "pypdf", mod)
    return mod


# ── 1. 依赖缺失 / 文件不存在 → 顶层 error，绝不伪造 ─────────────────────────────


class TestNoFabricatedMetadata:
    def test_missing_file_returns_error(self, tmp_path, no_pypdf):
        result = get_metadata(str(tmp_path / "nope.pdf"))
        assert "error" in result
        assert "nope.pdf" in result["error"]

    def test_missing_file_has_no_fabricated_fields(self, tmp_path, no_pypdf):
        """不得出现任何编造的元数据字段。"""
        result = get_metadata(str(tmp_path / "nope.pdf"))
        for key in _FABRICATED:
            assert key not in result, f"失败返回值里不该有 {key}={result.get(key)!r}"
        assert "_mock" not in result
        assert "_warning" not in result

    def test_directory_returns_error(self, tmp_path, no_pypdf):
        result = get_metadata(str(tmp_path))
        assert "error" in result
        assert "page_count" not in result

    def test_empty_path_returns_error(self, no_pypdf):
        result = get_metadata("")
        assert "error" in result
        assert "page_count" not in result

    def test_no_pypdf_says_how_to_fix(self, existing_pdf, no_pypdf):
        """文件在、只是缺依赖 → 说清怎么装，不编数据。"""
        result = get_metadata(str(existing_pdf))
        assert "pypdf" in result["error"]
        assert "pip install pypdf" in result["error"]
        for key in ("page_count", "file_size", "pdf_version"):
            assert key not in result

    def test_file_check_precedes_dependency_check(self, tmp_path, monkeypatch):
        """文件不存在时先说文件不存在，不该先抱怨 pypdf 没装。"""
        called = []
        monkeypatch.setattr(pdf_metadata, "_has_pypdf",
                            lambda: called.append(1) or False)
        result = get_metadata(str(tmp_path / "nope.pdf"))
        assert "文件不存在" in result["error"]
        assert "pypdf" not in result["error"]
        assert called == [], "文件都没确认存在就去查依赖了"

    def test_mock_helper_is_gone(self):
        """编造元数据的降级函数已经删除，别被人再加回来。"""
        assert not hasattr(pdf_metadata, "_mock_metadata")


# ── 2. 返回值形状：必须是 dict，工作流引擎才看得见 ─────────────────────────────


class TestEngineCanSeeFailures:
    def test_run_returns_dict(self, tmp_path):
        """run() 返回 dict 而不是 dataclass。"""
        out = run(pdf_path=str(tmp_path / "nope.pdf"))
        assert isinstance(out, dict)
        assert "error" in out

    def test_engine_reports_error_signal(self, tmp_path):
        """**核心契约**：工作流引擎必须能从返回值里读出错误信号。"""
        out = run(pdf_path=str(tmp_path / "nope.pdf"))
        signals = _result_error_signals(out)
        assert signals, "引擎没看到任何错误信号 → 这条 skill 失败时会被判成 ok"
        assert "nope.pdf" in signals[0]

    def test_engine_sees_missing_pypdf_signal(self, existing_pdf, no_pypdf):
        out = run(pdf_path=str(existing_pdf))
        signals = _result_error_signals(out)
        assert signals and "pypdf" in signals[0]

    def test_run_accepts_dataclass_input(self, tmp_path):
        """兼容旧的 PdfMetadataInput 入口。"""
        out = run(PdfMetadataInput(pdf_path=str(tmp_path / "nope.pdf")))
        assert isinstance(out, dict)
        assert "error" in out

    def test_run_accepts_bare_dict_input(self, tmp_path):
        """老调用方把整个输入 dict 塞进来：给 error，不抛 AttributeError。"""
        out = run({"pdf_path": str(tmp_path / "nope.pdf")})
        assert isinstance(out, dict)
        assert "error" in out and "nope.pdf" in out["error"]

    def test_run_rejects_dict_without_pdf_path(self):
        out = run({"path": "x.pdf"})
        assert isinstance(out, dict)
        assert "error" in out

    def test_run_rejects_non_string_path(self):
        out = run(["a.pdf"])
        assert isinstance(out, dict)
        assert "error" in out

    def test_to_dict_passes_dict_through(self, tmp_path):
        out = run(pdf_path=str(tmp_path / "nope.pdf"))
        assert to_dict(out) == out

    def test_to_dict_still_handles_dataclass(self):
        """旧的 PdfMetadataOutput 也要能序列化（对外 API 兼容）。"""
        out = pdf_metadata.PdfMetadataOutput(result=None, metadata={"error": "boom"})
        assert to_dict(out)["error"] == "boom"

    def test_register_exposes_kwargs_callable(self, tmp_path):
        """注册进 router 的东西必须能用 kwargs 调（引擎就是这么调的）。"""
        router = _FakeRouter()
        register(router)
        assert callable(router.fn)
        out = router.fn(pdf_path=str(tmp_path / "nope.pdf"))
        assert isinstance(out, dict)
        assert _result_error_signals(out)


# ── 3. 成功路径没被改坏（防「一律返回 error」的过度修正） ──────────────────────


class TestHappyPathStillWorks:
    def test_real_metadata_extracted(self, existing_pdf, fake_pypdf):
        result = get_metadata(str(existing_pdf))
        assert "error" not in result
        assert result["title"] == "Real Title"
        assert result["page_count"] == 3
        assert result["file_size"] == existing_pdf.stat().st_size
        assert "_result_error_signals" not in result
        assert _result_error_signals(result) == []

    def test_outline_requested(self, existing_pdf, fake_pypdf):
        result = get_metadata(str(existing_pdf), include_outline=True)
        assert result["outline"] == [{"title": "Ch1", "level": 0}]

    def test_run_happy_path_returns_dict(self, existing_pdf, fake_pypdf):
        out = run(pdf_path=str(existing_pdf))
        assert isinstance(out, dict)
        assert "error" not in out
        assert out["page_count"] == 3

    def test_unopenable_pdf_returns_error(self, existing_pdf, fake_pypdf, monkeypatch):
        def _boom(self, path):
            raise ValueError("not a pdf")
        monkeypatch.setattr(fake_pypdf.PdfReader, "__init__", _boom)
        result = get_metadata(str(existing_pdf))
        assert "无法打开 PDF" in result["error"]
        assert "page_count" not in result
