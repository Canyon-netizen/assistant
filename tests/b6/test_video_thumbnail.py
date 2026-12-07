"""Tests for video_thumbnail skill."""
import os
import subprocess
import types

import pytest

import skills.media.video_thumbnail as vt
from skills.media.video_thumbnail import (
    VideoThumbnailInput,
    VideoThumbnailOutput,
    generate_thumbnail,
    run,
    to_dict,
    from_dict,
)


class TestVideoThumbnail:
    def test_generate_thumbnail(self):
        """Test generating thumbnail."""
        result = generate_thumbnail("test.mp4")
        assert "error" not in result
        assert "output_path" in result

    def test_generate_thumbnail_with_time(self):
        """Test generating thumbnail at specific time."""
        result = generate_thumbnail("test.mp4", time="00:00:30")
        assert "error" not in result
        assert result["time"] == "00:00:30"

    def test_generate_thumbnail_with_size(self):
        """Test generating thumbnail with specific size."""
        result = generate_thumbnail("test.mp4", width=320, height=180)
        assert "error" not in result

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = VideoThumbnailInput(video_path="test.mp4")
        out = run(inp)
        assert isinstance(out, VideoThumbnailOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = VideoThumbnailInput(video_path="test.mp4")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"output_path": "test.jpg", "time": "00:00:01"}
        obj = from_dict(d)
        assert isinstance(obj, VideoThumbnailOutput)


@pytest.fixture
def 工作目录(tmp_path, monkeypatch):
    """chdir 到 tmp_path —— 不指定时产物落 `./`（即当前工作目录）。

    不 chdir 就会往仓库根甩 `*_thumb.jpg`。
    """
    monkeypatch.chdir(tmp_path)
    return tmp_path


class _假FFmpeg:
    """假装 ffmpeg 存在并在命令末尾的路径上落一个文件。

    本机没装 ffmpeg（`which ffmpeg` → exit 1），真实分支永远走不到，
    所以这里替 `_has_ffmpeg()` + `subprocess.run` 造一条可控的「真」路径：
    替身按 ffmpeg 的约定取 `cmd[-1]` 当输出路径并真的写文件，
    这样「产物落在哪儿」才有断言价值。
    """

    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(vt, "_has_ffmpeg", lambda: True)
        # 只替换 video_thumbnail 模块自己看到的那个 subprocess 名字，
        # 不去动全局 subprocess.run（monkeypatch 还原的是全局那份）。
        monkeypatch.setattr(vt, "subprocess",
                            types.SimpleNamespace(run=self._run,
                                                  TimeoutExpired=subprocess.TimeoutExpired))

    def _run(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        out = cmd[-1]
        with open(out, "wb") as f:
            f.write(b"\xff\xd8\xff\xd9")  # 最小 JPEG 头尾，占位即可
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def 假ffmpeg(monkeypatch, 工作目录):
    """启用真实分支（替身 ffmpeg）+ 隔离的工作目录。"""
    return _假FFmpeg(monkeypatch)


def _假视频(工作目录):
    """造一个存在的视频文件 —— 真实分支先查 `os.path.exists(video_path)`。"""
    p = 工作目录 / "clip.mp4"
    p.write_bytes(b"\x00" * 16)
    return str(p)


class TestOutputPath被兑现:
    """`VideoThumbnailInput.output_path` 声明了就必须真的写过去。

    2026-10-02 实测：这个字段声明了但从未被读取 —— `run()` 没往下传，
    `generate_thumbnail()` 也没这个参数，第 62 行另起了一个同名局部变量
    `output_path = os.path.join(".", f"{base}_thumb.{fmt}")`，
    于是产物恒落 CWD，**调用方传什么都不报错，只是静默丢弃**。
    声明一个不兑现的字段比不声明更糟。

    **断言的是「产物真的落在那儿」（`os.path.exists`），不是返回字段等于请求值** ——
    返回的 `output_path` 是函数自己回显的输入，写错地方也可能照样返回请求值，
    那样用例恒真。
    """

    def test_写到指定位置而不是CWD(self, 假ffmpeg, 工作目录):
        """真实分支：产物落到调用方指定的位置，CWD 里不再留一份。"""
        目标 = 工作目录 / "别处" / "t.jpg"
        out = run(VideoThumbnailInput(video_path=_假视频(工作目录),
                                      output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(目标)), f"产物没落到指定位置：{目标}"
        # CWD 里不该再有一份默认命名的产物
        assert not list(工作目录.glob("*_thumb.jpg"))

    def test_写进ffmpeg命令的是指定路径(self, 假ffmpeg, 工作目录):
        """钉住「ffmpeg 命令末尾那个参数」—— 只看存在性会漏掉写到别处又复制一份的情况。"""
        目标 = 工作目录 / "t2.jpg"
        run(VideoThumbnailInput(video_path=_假视频(工作目录),
                                output_path=str(目标)))
        assert 假ffmpeg.calls, "真实分支根本没被执行"
        assert 假ffmpeg.calls[0][-1] == str(目标)

    def test_父目录不存在时自动创建(self, 假ffmpeg, 工作目录):
        """不存在的父目录要被建出来，否则保存失败。"""
        目标 = 工作目录 / "深" / "层" / "t.jpg"
        assert not 目标.parent.exists()
        out = run(VideoThumbnailInput(video_path=_假视频(工作目录),
                                      output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert os.path.exists(str(目标))

    def test_降级路径也照报指定位置(self, 工作目录):
        """负控：mock 分支不得单方面违约、编一个自己的 mock 名字。

        本机没装 ffmpeg（`which ffmpeg` → exit 1），所以下面几条走的正是
        真实机器上的降级分支 —— 它的 `output_path` 曾被无视过。
        """
        目标 = str(工作目录 / "mocked.jpg")
        out = run(VideoThumbnailInput(video_path="clip.mp4",
                                      output_path=目标))
        assert "_mock" in out.result, "本用例假装了 ffmpeg 存在，但它没生效"
        assert out.result["output_path"] == 目标, (
            f"降级分支无视了调用方请求，报的是 {out.result['output_path']}")

    def test_不传时行为与历史一致(self, 假ffmpeg, 工作目录):
        """负控：不传 `output_path` 时仍落 CWD 的 `{base}_thumb.{fmt}`（原行为）。"""
        out = run(VideoThumbnailInput(video_path=_假视频(工作目录)))
        assert "error" not in out.result, out.result.get("error")
        预期 = 工作目录 / "clip_thumb.jpg"
        assert os.path.exists(str(预期)), f"默认产物没落在 {预期}"
        assert not list(工作目录.glob("别处"))

    def test_不传时降级仍是mock名(self, 工作目录):
        """负控：不传时降级分支的返回路径逐位不变（`mock_{base}_thumb.{fmt}`）。"""
        out = run(VideoThumbnailInput(video_path="clip.mp4"))
        assert "_mock" in out.result
        assert out.result["output_path"] == "mock_clip_thumb.jpg"

