"""Tests for pdf_to_image skill."""
import pytest

from skills.media.pdf_to_image import (
    PdfToImageInput,
    PdfToImageOutput,
    convert,
    run,
    to_dict,
    from_dict,
)


@pytest.fixture
def sample_pdf(tmp_path):
    """**真造一个 3 页 PDF**。

    ⚠⚠ 2026-10-23 更正：原来这两条用例直接写 `convert("test.pdf")` ⇒
      而仓库里**从来没有** `test.pdf` 这个文件 ⇒ ⇒ 产品如实返回
      `{"error": "文件不存在: test.pdf"}` ⇒ ⇒ 两条用例**恒红**，
      而且红的理由与这条判据想测的东西（转换有没有真的产出图片）**毫无关系**。
      ⇒ 这是「**判据过期**」不是「产品有缺陷」—— 它引用了一个不存在的输入。

    ⚖ 为什么不能靠 mock 分支糊过去：技能在 `pypdf` / `PIL` 缺失时以前走
      `_mock_convert`（返回**假的**结果）⇒ 那时这两条断言**会绿**，
      但绿的是**编造出来的**东西 ⇒ ⇒ **恒绿比恒红更坏**
      （它让人以为这一层测过了）。
      ⇒ 而且 2026-10-23 起那条分支已改成**如实失败**（照 `pdf_metadata` 的先例）
      ⇒ ⇒ 这里 `importorskip("pypdf")`：没有 pypdf 就**显式跳过**，
      报告里写明「没测」，而不是含混地绿掉。
    """
    pypdf = pytest.importorskip(
        "pypdf", reason="pypdf 未安装 ⇒ 技能走**失败分支**，这条判据测不到真转换")
    path = tmp_path / "sample.pdf"
    writer = pypdf.PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=200, height=200)
    with open(path, "wb") as fh:
        writer.write(fh)
    return path


class TestPdfToImage:
    def test_convert(self, sample_pdf, tmp_path):
        """Test converting PDF to images."""
        result = convert(str(sample_pdf), output_dir=str(tmp_path))
        assert "error" not in result
        assert "output_paths" in result

    def test_convert_with_page_range(self, sample_pdf, tmp_path):
        """Test converting with page range."""
        result = convert(str(sample_pdf), output_dir=str(tmp_path),
                         start_page=1, end_page=3)
        assert "error" not in result
        assert result["page_range"] == [1, 3]

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = PdfToImageInput(pdf_path="test.pdf")
        out = run(inp)
        assert isinstance(out, PdfToImageOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = PdfToImageInput(pdf_path="test.pdf")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"output_paths": ["test.png"], "total_pages": 10}
        obj = from_dict(d)
        assert isinstance(obj, PdfToImageOutput)


# ── 2026-10-23：降级必须**带标记**，缺依赖必须**如实失败** ──────────

def test_缺依赖时如实失败不编造结果(monkeypatch):
    """⚠⚠ 缺 `pypdf` / `Pillow` 时**不许**返回编造的结果。

    ⇒ 旧实现返回的是 `mock_xxx_page0001.png` 这种**根本不存在的路径**
    ⇒ ⇒ 调用方拿到「转出了 3 张图」，而**一张都不存在** ⇒ ⇒ **假成功**。

    ⚖ 仓内**同一个先例**：`skills/media/pdf_metadata.py` 当初就是因此被改的
    （它自己的 docstring 记着「旧实现返回一个伪造的 mock 字典 ……」）
    ⇒ ⇒ 这里照它办：**如实返回 error**。
    """
    import skills.media.pdf_to_image as mod
    monkeypatch.setattr(mod, "_has_pypdf", lambda: False)
    monkeypatch.setattr(mod, "_has_pil", lambda: False)

    out = mod.convert("whatever.pdf")
    assert "error" in out, "缺依赖时居然没报错：" + str(out)
    assert "output_paths" not in out, (
        "缺依赖时还编造了 output_paths ⇒ 假成功：" + str(out))
    # 如实说清缺的是哪个包 + 怎么装
    assert "pypdf" in out["error"], out
    assert "pip install" in out["error"], out


def test_真路径必须标成降级不许装成功(sample_pdf, tmp_path):
    """⚠⚠ 真路径产出的是**空白占位图**（不是 PDF 的画面）⇒ ⇒ 必须标出来。

    ⇒ 代码里自己写着「简化处理：创建空白图片 / 完整实现需要 pixmap 渲染」
    ⇒ ⇒ 以前它**装成成功**（`output_paths` 里确实有文件）⇒ ⇒ 界面/模型
      会把一张白图当成「PDF 第 1 页」⇒ ⇒ **假成功**。
    ⇒ ⇒ 现在 `status.state = "degraded"`，并说清「图不是 PDF 的画面」。
    """
    out = convert(str(sample_pdf), output_dir=str(tmp_path))
    assert "error" not in out, out
    assert out.get("status", {}).get("state") == "degraded", (
        "真路径没标成降级 ⇒ 调用方会把空白占位图当成 PDF 的内容：" + str(out))
    assert "占位" in out["status"]["reason"], out


def test_三条路径的形状恒定都带_status(monkeypatch, sample_pdf, tmp_path):
    """失败 / 降级 / 真转换 —— 三条路径**都**带 `status` ⇒ 消费方不用分支两套形状。"""
    import skills.media.pdf_to_image as mod

    # ① 失败（文件不存在）
    bad = mod.convert(str(tmp_path / "nope.pdf"), output_dir=str(tmp_path))
    assert bad.get("status", {}).get("state") == "error", bad

    # ② 缺依赖
    monkeypatch.setattr(mod, "_has_pypdf", lambda: False)
    missing = mod.convert(str(sample_pdf), output_dir=str(tmp_path))
    assert missing.get("status", {}).get("state") == "error", missing
    monkeypatch.undo()

    # ③ 真转换
    ok = mod.convert(str(sample_pdf), output_dir=str(tmp_path))
    assert ok.get("status", {}).get("state") == "degraded", ok


def test_yaml_必须声明_status():
    """⚖ 形状里加了 `status`，**契约里也得声明** ⇒ 否则消费方看不见它。

    ⚠ 这也是 `tests/repo_hygiene/test_schema_drift.py` 那一族
    （实现有、声明无 ⇒ 调用方按 schema 写代码就拿不到这个字段）。
    """
    from pathlib import Path
    import yaml

    y = Path(__file__).resolve().parents[2] / "skills" / "media" / "pdf_to_image.yaml"
    doc = yaml.safe_load(y.read_text(encoding="utf8")) or {}
    props = (doc.get("output_schema") or {}).get("properties") or {}
    assert "status" in props, (
        "skills/media/pdf_to_image.yaml 的 output_schema 没声明 status ⇒ "
        "调用方按 schema 写代码就拿不到降级标记")
