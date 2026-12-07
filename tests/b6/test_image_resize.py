"""Tests for image_resize skill.

**为什么要在 tmp_path 里造真图：**

2026-10-02 实测，这 6 条用例**只在没装 Pillow 的机器上绿**。原因是它们拿
`"test.jpg"` 去调 `resize()`，而这个文件根本不存在，于是：

- 装了 Pillow（`requirements-app.txt:55` 声明 `pillow>=10.0.0`，
  即**任何符合声明的环境**）→ 走真实分支 → `image_resize.py:69` 的
  `os.path.exists` 为假 → 返回 `{"error": "文件不存在"}` → 断言红
- 没装 Pillow → 走 `_mock_resize()` → 返回带 `new_size` 的假数据 → 断言绿

也就是说这些用例**从来没测过真正的缩放逻辑**，它只在「依赖缺失」时成立。
`test_resize_no_dimensions` 更糟：它红/绿靠的是同一个「文件不存在」错误，
而不是它声称要验的「必须指定尺寸」。

现在改成在 `tmp_path` 里造一张**已知尺寸的真图**，并同时保留降级方向的用例
（直接调 `_mock_resize()`，不依赖「本机没装 Pillow」这个我控制不了的条件）。
两向都有，环境再怎么变都不会翻。
"""
import os

import pytest

from skills.research.image_resize import (
    ImageResizeInput,
    ImageResizeOutput,
    _mock_resize,
    _has_pil,
    resize,
    run,
    to_dict,
    from_dict,
)

requires_pil = pytest.mark.skipif(not _has_pil(), reason="未装 Pillow，真实路径无法执行")


def _make_image(path, w=1000, h=500):
    """造一张已知尺寸的真图。"""
    from PIL import Image
    img = Image.new("RGB", (w, h), color=(10, 120, 200))
    img.save(path)
    return str(path)


@pytest.fixture
def 工作目录(tmp_path, monkeypatch):
    """chdir 到 tmp_path —— `resize()` 把产物写到 `DEFAULT_OUTPUT_DIR = "."`，
    也就是当前工作目录。不 chdir 就会往仓库根甩 `resized_*.png`。"""
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def 图(工作目录):
    """1000×500 的真图。宽高比 2:1，方便验证等比缩放。"""
    return _make_image(工作目录 / "src.png", 1000, 500)


class TestImageResizeReal:
    """真实路径：装了 Pillow 且文件存在。"""

    @requires_pil
    def test_resize_with_width(self, 图):
        """只给 width → 宽 800，高按 2:1 比例得 400。"""
        result = resize(图, width=800)
        assert "error" not in result
        assert result["new_size"]["width"] == 800
        assert result["new_size"]["height"] == 400
        assert result["original_size"] == {"width": 1000, "height": 500}

    @requires_pil
    def test_resize_with_height(self, 图):
        """只给 height → 高 250，宽按比例得 500。"""
        result = resize(图, height=250)
        assert "error" not in result
        assert result["new_size"]["height"] == 250
        assert result["new_size"]["width"] == 500

    @requires_pil
    def test_resize_with_scale(self, 图):
        """scale=0.5 → 1000×500 变 500×250。"""
        result = resize(图, scale=0.5)
        assert "error" not in result
        assert result["new_size"] == {"width": 500, "height": 250}
        assert result["scale"] == 0.5

    @requires_pil
    def test_真实路径没有落进_mock(self, 图):
        """负控：证明上面几条真的走了真实分支。

        没有这条的话，「真实路径」那几条可能在某天悄悄退回 mock 而全绿 ——
        症状和当初一模一样：断言照样过，只是被测的代码不再被测。
        """
        result = resize(图, width=800)
        assert "_mock" not in result, "退回了 mock 路径，真实缩放逻辑没被执行"
        assert "output_path" in result

    @requires_pil
    def test_no_dimensions(self, 图):
        """不指定任何尺寸 → 明确的业务错误（不是「文件不存在」）。"""
        result = resize(图)
        assert "error" in result
        assert "必须指定" in result["error"]

    @requires_pil
    def test_missing_file(self, tmp_path):
        """文件不存在 → 早退，且错误里要带上那个路径（便于定位）。"""
        missing = str(tmp_path / "nope.png")
        result = resize(missing, width=100)
        assert "error" in result
        assert missing in result["error"]


class TestImageResizeDegraded:
    """降级方向：不依赖「本机没装 Pillow」这个我控制不了的条件。"""

    def test_mock_按比例缩放(self):
        """直接调 mock 实现：三条分支都验一遍。

        高 600 那条是 `int(1920 * 600/1080)` = `int(1066.67)` = **1066**，
        不是四舍五入的 1067 —— 钉的是 `int()` 截断这个真实行为。
        """
        assert _mock_resize("x", 800, None, None, True)["new_size"] == {
            "width": 800, "height": 450}          # 1920x1080 → 宽 800
        assert _mock_resize("x", None, 600, None, True)["new_size"] == {
            "width": 1066, "height": 600}         # 高 600
        assert _mock_resize("x", None, None, 0.5, True)["new_size"] == {
            "width": 960, "height": 540}          # 半尺寸

    def test_mock_没给尺寸就报错(self):
        result = _mock_resize("x", None, None, None, True)
        assert "error" in result
        assert "必须指定" in result["error"]

    def test_mock_带标记(self):
        assert _mock_resize("x", 800, None, None, True)["_mock"] is True


class TestImageResizeRun:
    def test_run_with_input(self, 图):
        inp = ImageResizeInput(input_path=图, width=100)
        out = run(inp)
        assert isinstance(out, ImageResizeOutput)

    def test_to_dict(self, 图):
        inp = ImageResizeInput(input_path=图, width=100)
        out = run(inp)
        assert isinstance(to_dict(out), dict)

    def test_from_dict(self):
        d = {"output_path": "test.png", "new_size": {"width": 100, "height": 100}}
        obj = from_dict(d)
        assert isinstance(obj, ImageResizeOutput)
        assert obj.result is not None


class TestOutputPath被兑现:
    """`ImageResizeInput.output_path` 声明了就必须真的写过去。

    与 `test_image_format.py` 里同名类是同一个缺陷的两处副本：
    2026-10-02 实测，`run()` 没往下传 `output_path`，`resize()` 也没这个
    参数，输出恒落 `DEFAULT_OUTPUT_DIR = "."`（调用方的工作目录）。
    声明一个不兑现的字段比不声明更糟。

    **断言的是「打开产物」，不是返回字段** —— 返回的 `output_path` 是
    函数自己回显的输入，写错地方也可能照样返回请求值，那样用例恒真。
    """

    def test_写到指定位置而不是CWD(self, 图, 工作目录):
        目标 = 工作目录 / "别处" / "r.png"
        out = run(ImageResizeInput(input_path=图, width=100,
                                   output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(目标)), f"产物没落到指定位置：{目标}"
        # 它不该再在 CWD 里留一份 resized_*.png
        assert not list(工作目录.glob("resized_*.png"))

    def test_父目录不存在时自动创建(self, 图, 工作目录):
        目标 = 工作目录 / "深" / "层" / "r.png"
        assert not 目标.parent.exists()
        out = run(ImageResizeInput(input_path=图, width=100,
                                   output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(目标))

    def test_尺寸真的变了(self, 图, 工作目录):
        """打开产物量尺寸 —— 证明「路径对了」之外内容也对。"""
        目标 = 工作目录 / "r.png"
        run(ImageResizeInput(input_path=图, width=100, output_path=str(目标)))
        from PIL import Image
        with Image.open(str(目标)) as im:
            assert im.size == (100, 50), f"产物尺寸 {im.size}，不是 (100, 50)"

    def test_不传时行为与历史一致(self, 图, 工作目录):
        """负控：不传时仍落 CWD 的 `resized_*.png`（原行为）。"""
        out = run(ImageResizeInput(input_path=图, width=100))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(out.result["output_path"])
        assert list(工作目录.glob("resized_*.png")), "CWD 里没有 resized_*.png"

    def test_降级路径也照报指定位置(self):
        """负控，且是最容易漏的那一侧：PIL 缺失时的 mock 分支。"""
        结果 = _mock_resize("in.png", 100, None, None, True,
                            output_path="/请求/的/位置.png")
        assert 结果["output_path"] == "/请求/的/位置.png"
        # 不指定时才编 mock 名字
        assert "mock_resized_" in _mock_resize("in.png", 100, None, None, True)["output_path"]
