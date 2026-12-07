"""Tests for image_format skill.

**为什么要在 tmp_path 里造真图 + chdir：**

2026-10-02 实测，这 3 条用例**只在没装 Pillow 的机器上绿**。它们拿
`"test.png"` / `"test.jpg"` 去调 `convert()`，而这些文件不存在，于是：

- 装了 Pillow（`requirements-app.txt:55` 声明 `pillow>=10.0.0`，
  即**任何符合声明的环境**）→ 走真实分支 → `image_format.py:55` 的
  `os.path.exists` 为假 → 返回 `{"error": "文件不存在"}` → 断言红
- 没装 Pillow → 走 `_mock_convert()` → 返回带 `output_format` 的假数据 → 断言绿

真正干活的转换逻辑从来没被执行过。

`chdir` 是必须的：`convert()` 把结果写到 `DEFAULT_OUTPUT_DIR = "."`，
也就是**当前工作目录**。不 chdir 的话，这几个用例会往仓库根里甩
`photo.jpg` / `photo.webp`。
"""
import os

import pytest

from skills.research.image_format import (
    ImageFormatInput,
    ImageFormatOutput,
    PIL_FORMAT,
    SUPPORTED_FORMATS,
    _has_pil,
    _mock_convert,
    convert,
    run,
    to_dict,
    from_dict,
)

requires_pil = pytest.mark.skipif(not _has_pil(), reason="未装 Pillow，真实路径无法执行")


def _make_image(path, w=64, h=32, mode="RGB"):
    from PIL import Image
    img = Image.new(mode, (w, h), color=(200, 30, 30) if mode == "RGB" else (0, 0, 0, 0))
    img.save(path)
    return str(path)


@pytest.fixture
def 工作目录(tmp_path, monkeypatch):
    """chdir 到 tmp_path —— 转换结果落在 CWD，不 chdir 会污染仓库根。"""
    monkeypatch.chdir(tmp_path)
    return tmp_path


class TestConvertReal:
    """真实路径：装了 Pillow 且输入文件存在。"""

    @requires_pil
    @pytest.mark.parametrize("fmt", ["jpg", "jpeg", "png", "webp"])
    def test_convert(self, 工作目录, fmt):
        """三种格式各转一次，并**真的把产物打开验证**。

        只断言返回 dict 里的 `output_format` 是恒真的 —— 那个字段是函数自己
        回显的输入。打开产物才验到「真的转成了那个格式」。

        比对的是 `PIL_FORMAT[fmt]` 而不是 `fmt`：PIL 打开 `.jpg` 报告的
        `im.format` 是 `"JPEG"`，`jpg`/`jpeg` 是同一格式的两个名字。
        """
        src = _make_image(工作目录 / "photo.png")
        result = convert(src, fmt)
        assert "error" not in result
        assert result["output_format"] == fmt

        out = result["output_path"]
        assert os.path.exists(out), f"产物没落盘：{out}"
        from PIL import Image
        with Image.open(out) as im:
            assert im.format.upper() == PIL_FORMAT[fmt], \
                f"产物真实格式是 {im.format}，不是 {PIL_FORMAT[fmt]}"
            assert im.size == (64, 32), "尺寸不该被改"

    @requires_pil
    def test_jpeg_透明底铺白(self, 工作目录):
        """RGBA → JPEG 这条是真逻辑：JPEG 没有 alpha，要铺白底。

        漏了会直接 `cannot write mode RGBA as JPEG`。
        """
        src = _make_image(工作目录 / "logo.png", mode="RGBA")
        result = convert(src, "jpg")
        assert "error" not in result
        from PIL import Image
        with Image.open(result["output_path"]) as im:
            assert im.format == "JPEG"
            assert im.mode == "RGB", "铺完白底后应是 RGB"

    @requires_pil
    def test_invalid_format(self, 工作目录):
        src = _make_image(工作目录 / "photo.png")
        result = convert(src, "invalid")
        assert "error" in result
        assert "不支持的格式" in result["error"]

    @requires_pil
    def test_missing_file(self, 工作目录):
        missing = str(工作目录 / "nope.png")
        result = convert(missing, "png")
        assert "error" in result
        assert missing in result["error"]

    @requires_pil
    def test_真实路径没有落进_mock(self, 工作目录):
        """负控：证明上面几条真的走了真实分支。

        没有这条，它们某天悄悄退回 mock 也会全绿 —— 症状和当初一模一样。
        """
        src = _make_image(工作目录 / "photo.png")
        result = convert(src, "png")
        assert "mock" not in result["output_path"], "退回了 mock 路径"
        assert os.path.exists(result["output_path"])


class TestConvertDegraded:
    """降级方向：不依赖「本机没装 Pillow」这个我控制不了的条件。"""

    def test_mock_回显格式(self):
        assert _mock_convert("/x/photo.png", "webp")["output_format"] == "webp"

    def test_mock_也拒绝非法格式(self):
        """降级不能比真实路径宽松 —— 否则依赖缺失时错误反而被吞掉。"""
        assert "error" in _mock_convert("/x/photo.png", "invalid")

    def test_mock_拒绝未支持但看着像的格式(self):
        assert "error" in _mock_convert("/x/photo.png", "exe")


class TestSupportedFormats:
    def test_集合含三种主流格式(self):
        for f in ("jpg", "jpeg", "png", "webp"):
            assert f in SUPPORTED_FORMATS


class TestImageFormatRun:
    def test_run_with_input(self, 工作目录):
        src = _make_image(工作目录 / "photo.jpg")
        inp = ImageFormatInput(input_path=src, output_format="png")
        out = run(inp)
        assert isinstance(out, ImageFormatOutput)

    def test_to_dict(self, 工作目录):
        src = _make_image(工作目录 / "photo.jpg")
        inp = ImageFormatInput(input_path=src, output_format="png")
        out = run(inp)
        assert isinstance(to_dict(out), dict)

    def test_from_dict(self):
        obj = from_dict({"output_path": "test.png", "output_format": "png"})
        assert isinstance(obj, ImageFormatOutput)
        assert obj.result is not None


class TestOutputPath被兑现:
    """`ImageFormatInput.output_path` 声明了就必须真的写过去。

    2026-10-02 实测的缺陷：`run()` 没把 `output_path` 传给 `convert()`，
    `convert()` 也没有这个参数 —— 传了等于没传，输出恒落
    `DEFAULT_OUTPUT_DIR`（值是 `"."`，即调用方的工作目录）。
    声明一个不兑现的字段比不声明更糟：调用方会以为产物在它指定的位置，
    然后在那个位置找不到文件。

    **断言的是「打开产物」，不是返回字段。** 返回的 `output_path` 是
    函数自己回显的输入，即使写错了地方它也可能照样返回请求值 ——
    那样这条用例就恒真了。所以每条都 `os.path.exists` + 真的打开。
    """

    def test_写到指定位置而不是CWD(self, 工作目录):
        src = _make_image(工作目录 / "photo.png")
        目标 = 工作目录 / "别处" / "out.jpg"
        out = run(ImageFormatInput(input_path=src, output_format="jpg",
                                   output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(目标)), f"产物没落到指定位置：{目标}"
        # 同时确认它**没有**再顺手写一份到 CWD
        assert not os.path.exists(str(工作目录 / "photo.jpg"))

    def test_父目录不存在时自动创建(self, 工作目录):
        """「输出恒落 CWD」时 CWD 一定存在，这个分支从没被走到过。

        一旦开始尊重调用方，路径带不存在的目录就会变成保存失败 ——
        所以这条是「修了 A 之后 B 会不会冒出来」的守卫。
        """
        src = _make_image(工作目录 / "photo.png")
        目标 = 工作目录 / "深" / "层" / "out.png"
        assert not 目标.parent.exists()
        out = run(ImageFormatInput(input_path=src, output_format="png",
                                   output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(目标))

    def test_产物真的是那个格式(self, 工作目录):
        src = _make_image(工作目录 / "photo.png")
        目标 = 工作目录 / "out.webp"
        out = run(ImageFormatInput(input_path=src, output_format="webp",
                                   output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        from PIL import Image
        with Image.open(str(目标)) as im:
            assert im.format.upper() == PIL_FORMAT["webp"]
            assert im.size == (64, 32)

    def test_不传时行为与历史一致(self, 工作目录):
        """负控：不传 `output_path` 仍落 CWD + 原名 + 原扩展名。

        少了这条，一个「一律要求显式路径、否则报错」的实现也能让上面三条全绿。
        """
        src = _make_image(工作目录 / "photo.png")
        out = run(ImageFormatInput(input_path=src, output_format="jpg"))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(工作目录 / "photo.jpg"))
        assert not os.path.exists(str(工作目录 / "out.jpg")), \
            "不该凭空多写一个文件"

    def test_降级路径也照报指定位置(self):
        """**负控，且是最容易漏的那一侧**：PIL 缺失时的 mock 分支。

        mock 不写盘，但它仍然会返回一个 `output_path`。
        如果 mock 分支忽略调用方的请求、编一个 `mock_xxx.jpg` 回去，
        调用方在降级场景下照样拿不到自己要的路径 —— 而报告里
        `output_path` 是唯一能看出产物在哪的字段。
        降级本身由 `_mock` / `_warning` 字段说明，不需要靠路径长相来暗示。
        """
        结果 = _mock_convert("photo.png", "jpg", output_path="/请求/的/位置.jpg")
        assert 结果["output_path"] == "/请求/的/位置.jpg"
        # 不指定时才编 mock 名字
        assert _mock_convert("photo.png", "jpg")["output_path"] == "mock_photo.jpg"
