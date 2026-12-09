"""Tests for audio_extract skill."""
import os
import subprocess
from types import SimpleNamespace

import pytest

from skills.media import audio_extract
from skills.media.audio_extract import (
    AudioExtractInput,
    AudioExtractOutput,
    _mock_extract,
    extract,
    run,
    to_dict,
    from_dict,
)


class TestAudioExtract:
    def test_extract_mp3(self):
        """Test extracting audio as MP3."""
        result = extract("test.mp4", output_format="mp3")
        assert "error" not in result
        assert result["format"] == "mp3"

    def test_extract_wav(self):
        """Test extracting audio as WAV."""
        result = extract("test.mp4", output_format="wav")
        assert "error" not in result
        assert result["format"] == "wav"

    def test_extract_aac(self):
        """Test extracting audio as AAC."""
        result = extract("test.mp4", output_format="aac")
        assert "error" not in result
        assert result["format"] == "aac"

    def test_extract_invalid_format(self):
        """Test error for unsupported format."""
        result = extract("test.mp4", output_format="invalid")
        assert "error" in result

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = AudioExtractInput(video_path="test.mp4")
        out = run(inp)
        assert isinstance(out, AudioExtractOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = AudioExtractInput(video_path="test.mp4")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"output_path": "test.mp3", "format": "mp3"}
        obj = from_dict(d)
        assert isinstance(obj, AudioExtractOutput)


# ---------------------------------------------------------------------------
# 真实 ffmpeg 分支的替身
#
# 本机 ffmpeg 不在 PATH，所以真实分支默认永远走不到。用一个假的 subprocess
# 把 `_has_ffmpeg()` 撬成 True，并让 ffmpeg 调用在 cmd 的末元素（也就是输出
# 路径）处造出产物 —— 这样「产物真的落在那儿」才有东西可断言，而不是拿函数
# 自己回显的 `output_path` 字段凑数。
# ---------------------------------------------------------------------------

假音频字节 = b"FAKE-MP3-PAYLOAD"


class _假Subprocess:
    """`skills.media.audio_extract.subprocess` 的替身。

    整个 swap 只作用在该模块自己的 `subprocess` 名字上（monkeypatch 会还原），
    不碰全局的 subprocess 模块。
    """

    TimeoutExpired = subprocess.TimeoutExpired
    CalledProcessError = subprocess.CalledProcessError

    def __init__(self, 被调用):
        self.被调用 = 被调用

    def run(self, cmd, *args, **kwargs):
        self.被调用.append(cmd)
        if cmd and cmd[0] == "ffmpeg":
            # ffmpeg 的最后一个参数就是输出路径：在那儿落产物
            with open(cmd[-1], "wb") as f:
                f.write(假音频字节)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        # ffprobe：故意拿不到信息，_get_audio_info() 会退回 {}
        return SimpleNamespace(returncode=1, stdout="", stderr="")


@pytest.fixture
def 工作目录(tmp_path, monkeypatch):
    """chdir 到 tmp_path。

    不传 output_path 时产物落 CWD（历史行为），不 chdir 就会往仓库根甩
    `*_audio.mp3`。
    """
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def 视频(工作目录):
    """一个真实存在的视频文件 —— 真实分支有 `os.path.exists` 前置校验。"""
    p = 工作目录 / "lecture.mp4"
    p.write_bytes(b"FAKE-VIDEO")
    return str(p)


@pytest.fixture
def 假ffmpeg(monkeypatch):
    """撬成「ffmpeg 可用」的真实分支，并记录被调用的命令。"""
    被调用 = []
    monkeypatch.setattr(audio_extract, "_has_ffmpeg", lambda: True)
    monkeypatch.setattr(audio_extract, "subprocess", _假Subprocess(被调用))
    return 被调用


@pytest.fixture
def 无ffmpeg(monkeypatch):
    """撬成降级分支。

    本机确实没装 ffmpeg，但用例不该依赖一个我控制不了的环境条件。
    """
    monkeypatch.setattr(audio_extract, "_has_ffmpeg", lambda: False)


class TestOutputPath被兑现:
    """`AudioExtractInput.output_path` 声明了就必须真的写过去。

    2026-10-01 实测：`run()` 只往下传了 video_path / output_format /
    audio_codec / bitrate / sample_rate，唯独漏了 output_path；`extract()`
    里还另起了一个同名局部变量 `output_path = os.path.join(".", ...)`，
    于是传了等于没传，产物恒落当前工作目录 —— 不是报错，是静默丢弃。
    与 `test_image_resize.py` 里的同名类是同一个缺陷的两处副本。

    **断言的是「产物真的落在那儿」**（`os.path.exists` / 打开读内容），
    不是返回字段 —— 返回的 `output_path` 是函数自己回显的输入，
    写错地方也可能照样返回请求值，那样用例恒真。
    """

    def test_run写到指定位置而不是CWD(self, 工作目录, 视频, 假ffmpeg):
        """经 run() 指定 → 产物落在指定位置，且 CWD 里不留副本。"""
        目标 = 工作目录 / "别处" / "out.mp3"
        out = run(AudioExtractInput(video_path=视频, output_path=str(目标)))
        assert "error" not in out.result, out.result.get("error")
        assert out.result["output_path"] == str(目标)
        assert os.path.exists(str(目标)), f"产物没落到指定位置：{目标}"
        # 不该再在 CWD 里留一份 lecture_audio.mp3
        assert not list(工作目录.glob("*_audio.mp3")), "CWD 里多了一份产物"

    def test_extract直接调用也尊重output_path(self, 工作目录, 视频, 假ffmpeg):
        """绕过 run() 直接调 extract() 也得兑现 —— 守住 extract 这一层。"""
        目标 = 工作目录 / "直接调" / "out.mp3"
        result = extract(视频, output_format="mp3", output_path=str(目标))
        assert "error" not in result, result.get("error")
        assert os.path.exists(str(目标))

    def test_父目录不存在时自动创建(self, 工作目录, 视频, 假ffmpeg):
        """父目录不存在时要建出来。

        「输出恒落 CWD」时 CWD 一定存在，这条分支从没被走到过；
        一旦开始尊重调用方，路径带不存在的目录就会从「静默丢弃」变成「保存失败」。
        """
        目标 = 工作目录 / "深" / "层" / "out.mp3"
        assert not 目标.parent.exists()
        result = extract(视频, output_format="mp3", output_path=str(目标))
        assert "error" not in result, result.get("error")
        assert os.path.exists(str(目标)), f"父目录没建出来，产物没落地：{目标}"

    def test_产物内容就是写到那个路径的(self, 工作目录, 视频, 假ffmpeg):
        """打开产物读内容 —— 证明是 ffmpeg 调用在**这个**路径上写的。"""
        目标 = 工作目录 / "out.mp3"
        result = extract(视频, output_format="mp3", output_path=str(目标))
        assert "error" not in result, result.get("error")
        with open(str(目标), "rb") as f:
            assert f.read() == 假音频字节
        # 末元素（ffmpeg 的落盘位置）就是请求的那个路径
        assert 假ffmpeg[0][-1] == str(目标)

    def test_没有退回mock(self, 工作目录, 视频, 假ffmpeg):
        """负控：证明上面几条真的走了真实分支。

        没有这条，「真实分支」那几条可能在某天悄悄退回 mock 而全绿 ——
        症状和当初一模一样：断言照样过，只是被测的代码不再被测。
        """
        目标 = 工作目录 / "out.mp3"
        out = run(AudioExtractInput(video_path=视频, output_path=str(目标)))
        assert "_mock" not in out.result, "退回了 mock 路径，真实提取逻辑没被执行"

    def test_不传时行为与历史一致(self, 工作目录, 视频, 假ffmpeg):
        """负控：不传 output_path 时逐位保持原样 —— `./lecture_audio.mp3` 落 CWD。

        这条挡住「一律要求显式路径」的实现：那样会把既有调用方的行为改掉。
        """
        out = run(AudioExtractInput(video_path=视频))
        assert "error" not in out.result, out.result.get("error")
        assert out.result["output_path"] == os.path.join(".", "lecture_audio.mp3")
        assert os.path.exists(os.path.join(".", "lecture_audio.mp3"))
        # 历史路径不带 mock 前缀
        assert not list(工作目录.glob("mock_*"))

    def test_不传时通过extract也落在CWD(self, 工作目录, 视频, 假ffmpeg):
        """负控（extract 层的同一件事）：默认值不受影响。"""
        result = extract(视频, output_format="mp3")
        assert "error" not in result, result.get("error")
        assert result["output_path"] == os.path.join(".", "lecture_audio.mp3")
        assert os.path.exists(result["output_path"])

    def test_降级路径也照报指定位置(self, 视频, 无ffmpeg):
        """负控，且是最容易漏的那一侧：ffmpeg 缺失时的降级分支。

        mock 不写文件，只报路径；但报的必须是调用方指定的那个，
        不能单方面违约换成自己编的 mock 名字。
        """
        请求 = "/请求/的/位置.mp3"
        out = run(AudioExtractInput(video_path=视频, output_path=请求))
        assert "_mock" in out.result, "这条应该走降级分支"
        assert out.result["output_path"] == 请求

    def test_降级时直接调_mock_extract也照报(self, 无ffmpeg):
        """守住 `_mock_extract()` 这一层，不只靠 run() 透传。"""
        请求 = "/请求/的/位置.wav"
        assert _mock_extract("lecture.mp4", "wav", 请求)["output_path"] == 请求

    def test_降级时不给路径才编mock名字(self, 视频, 无ffmpeg):
        """负控：不指定时才编 mock 名字（历史行为）。"""
        out = run(AudioExtractInput(video_path=视频))
        assert out.result["output_path"] == "mock_lecture_audio.mp3"
        assert _mock_extract("lecture.mp4", "mp3")["output_path"] == "mock_lecture_audio.mp3"

