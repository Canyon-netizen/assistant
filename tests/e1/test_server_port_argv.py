"""server._resolve_port() 的行为守卫。

缺陷本体（2026-10-02 撞到）：`app/backend/server.py` 的 main() 只读
环境变量 `APP_PORT`，`sys.argv` 被**整个忽略**。于是

    python3 -m app.backend.server --port 7899

会去抢 7860，失败信息是

    ERROR: [Errno 48] error while attempting to bind on address
           ('127.0.0.1', 7860): address already in use

—— 一个和真实原因毫无关系的错误。用户以为自己指定了端口，
实际根本没指定。同一族的还有别的参数：以前**传什么都不报错**，
只是被丢掉，错误信息也永远不会提「你不认识这个参数」。

这三类都要有判据：
  1. 端口优先级   --port > APP_PORT > 7860
  2. 两种写法     `--port N` 与 `--port=N`
  3. 垃圾输入必须**报错**，不能静默回落 7860
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.server import _resolve_port  # noqa: E402


@pytest.fixture(autouse=True)
def _no_ambient_port(monkeypatch, tmp_path):
    """清掉环境里可能存在的 APP_PORT/APP_AUTO_PORT 并隔离数据目录，避免被本机配置污染。"""
    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.delenv("APP_AUTO_PORT", raising=False)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))


def test_没有任何输入时用默认端口():
    assert _resolve_port([]) == 7860


def test_环境变量能定端口():
    os.environ["APP_PORT"] = "7999"
    try:
        assert _resolve_port([]) == 7999
    finally:
        del os.environ["APP_PORT"]


def test_命令行优先于环境变量():
    """★ 本缺陷的正例：以前 --port 根本不生效，环境变量也不会被提。"""
    os.environ["APP_PORT"] = "7999"
    try:
        assert _resolve_port(["--port", "7899"]) == 7899
    finally:
        del os.environ["APP_PORT"]


def test_等号写法也认():
    assert _resolve_port(["--port=7899"]) == 7899


def test_多个参数按最后一个定端口():
    assert _resolve_port(["--port", "8001", "--port", "8002"]) == 8002


def test_旧行为对照_传了参数也必须换端口():
    """负控：修复前这一条会拿到 7860（参数被丢掉）。"""
    assert _resolve_port(["--port", "9123"]) == 9123
    assert _resolve_port(["--port", "9123"]) != 7860


# ── 垃圾输入必须报错，不能静默回落 ──────────────────────────────

@pytest.mark.parametrize("argv", [
    ["--port"],                    # 后面没跟数字
    ["--port", "abc"],             # 非整数
    ["--port="],                   # 等号后面空
    ["--port", "0"],               # 越界
    ["--port", "70000"],           # 越界
    ["--port", "8080.5"],          # 小数
])
def test_非法端口必须报错(argv):
    with pytest.raises(SystemExit):
        _resolve_port(argv)


@pytest.mark.parametrize("argv", [
    ["--workers", "4"],            # uvicorn 的参数本模块不转发
    ["-p", "8080"],                # 短选项也不认（不猜）
    ["--host", "0.0.0.0"],         # 绑地址本模块固定 127.0.0.1
    ["--reload"],                  # 同上
    ["随便什么"],                   # 纯垃圾
])
def test_不认识的参数必须报错而不是静默忽略(argv):
    """★ 缺陷的另一半：以前传什么都不报错，只是被丢掉。

    静默忽略比报错难查得多 —— 用户会以为参数生效了。
    """
    with pytest.raises(SystemExit) as ei:
        _resolve_port(argv)
    # 报错信息要指名那个参数，不能只说「用法错误」
    assert argv[0] in str(ei.value), f"报错没指出是哪个参数：{ei.value}"


def test_环境变量是垃圾时报错而不是回落默认():
    os.environ["APP_PORT"] = "not-a-port"
    try:
        with pytest.raises(SystemExit):
            _resolve_port([])
    finally:
        del os.environ["APP_PORT"]


def test_环境变量留空时用默认端口():
    os.environ["APP_PORT"] = "   "
    try:
        assert _resolve_port([]) == 7860
    finally:
        del os.environ["APP_PORT"]


def test_报错信息要给出替代办法():
    """"不认识的参数"必须说清还能怎么办，否则用户只能猜。"""
    with pytest.raises(SystemExit) as ei:
        _resolve_port(["--workers", "4"])
    msg = str(ei.value)
    assert "APP_PORT" in msg or "--port" in msg, f"没给替代方案：{msg}"
