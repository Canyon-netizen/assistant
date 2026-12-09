"""验证打包环境缺少 matplotlib 时仍可生成图表。"""

import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from skills.research.experiment_viz import run


@pytest.fixture(autouse=True)
def no_matplotlib(monkeypatch):
    monkeypatch.setitem(sys.modules, "matplotlib", None)
    monkeypatch.setitem(sys.modules, "matplotlib.pyplot", None)


def assert_png(path):
    from PIL import Image

    assert path.stat().st_size >= 2000
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.width >= 1000 and image.height >= 600
        image.load()


def test_single_series_bar(tmp_path):
    data = tmp_path / "benchmark.csv"
    data.write_text("setting,accuracy\nbaseline,0.84\ntuned,0.92\n", encoding="utf-8")
    output = tmp_path / "reports" / "charts" / "accuracy.png"

    result = run(input=str(data), x="setting", y="accuracy", kind="bar", output=str(output))

    assert result == {
        "output": str(output.resolve()),
        "format": "png",
        "kind": "bar",
        "series_count": 1,
        "points": 2,
        "renderer": "pillow",
    }
    assert_png(output)


def test_matplotlib_stays_primary(tmp_path, monkeypatch):
    matplotlib = ModuleType("matplotlib")
    matplotlib.use = Mock()
    matplotlib.pyplot = ModuleType("matplotlib.pyplot")
    figure, axes = Mock(), Mock()
    matplotlib.pyplot.subplots = Mock(return_value=(figure, axes))
    matplotlib.pyplot.close = Mock()
    monkeypatch.setitem(sys.modules, "matplotlib", matplotlib)
    monkeypatch.setitem(sys.modules, "matplotlib.pyplot", matplotlib.pyplot)
    data = tmp_path / "benchmark.csv"
    data.write_text("setting,accuracy\nbaseline,0.84\n", encoding="utf-8")
    output = tmp_path / "accuracy.png"

    result = run(input=str(data), x="setting", y="accuracy", kind="bar", output=str(output))

    matplotlib.use.assert_called_once_with("Agg")
    figure.savefig.assert_called_once_with(str(output))
    assert "renderer" not in result


@pytest.mark.parametrize("kind", ["bar", "line", "unknown"])
def test_multiple_series(tmp_path, kind):
    data = tmp_path / "grouped.csv"
    data.write_text(
        "setting,accuracy,model\n"
        "baseline,0.84,model A\ntuned,0.92,model A\n"
        "baseline,0.85,model B\ntuned,0.95,model B\n",
        encoding="utf-8",
    )
    output = tmp_path / f"{kind}.png"

    result = run(
        input=str(data), x="setting", y="accuracy", group_by="model",
        kind=kind, output=str(output),
    )

    assert result["renderer"] == "pillow"
    assert result["kind"] == kind
    assert result["series_count"] == 2
    assert result["points"] == 4
    assert_png(output)


@pytest.mark.parametrize("system_fonts", [True, False])
def test_chinese_title_and_labels(tmp_path, monkeypatch, system_fonts):
    from PIL import ImageFont

    if not system_fonts:
        if hasattr(ImageFont, "load_default_imagefont"):
            default_font = ImageFont.load_default_imagefont()
        else:
            default_font = ImageFont.load_default()

        def missing_font(*args, **kwargs):
            raise OSError("找不到系统字体")

        monkeypatch.setattr(ImageFont, "truetype", missing_font)
        monkeypatch.setattr(ImageFont, "load_default", lambda **kwargs: default_font)

    data = tmp_path / "chinese.csv"
    data.write_text("设置,准确率\n基线模型,0.84\n微调模型,0.92\n", encoding="utf-8")
    output = tmp_path / "unicode.png"

    result = run(
        input=str(data), x="设置", y="准确率", kind="bar", output=str(output),
        title="准确率对比 · café", xlabel="实验设置", ylabel="准确率",
    )

    assert result["renderer"] == "pillow"
    assert_png(output)


def test_no_renderer_available(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)
    data = tmp_path / "benchmark.csv"
    data.write_text("setting,accuracy\nbaseline,0.84\n", encoding="utf-8")
    output = tmp_path / "missing.png"

    result = run(input=str(data), x="setting", y="accuracy", output=str(output))

    assert result.keys() == {"error"}
    assert "matplotlib 不可用" in result["error"]
    assert "Pillow 不可用" in result["error"]
    assert not output.exists()


def test_unsupported_output_format(tmp_path):
    data = tmp_path / "benchmark.csv"
    data.write_text("setting,accuracy\nbaseline,0.84\n", encoding="utf-8")
    output = tmp_path / "unsupported.svg"

    result = run(input=str(data), x="setting", y="accuracy", output=str(output))

    assert result.keys() == {"error"}
    assert ".svg" in result["error"]
    assert not output.exists()
