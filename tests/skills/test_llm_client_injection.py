#!/usr/bin/env python3
# tests/skills/test_llm_client_injection.py
#
# 被测对象：skills/router.py 的 set_default_client_factory /
#           set_llm_params_provider / get_default_client / LLMClient.__init__
#
# 为什么钉：2026-10-01 真机实测 paper_deep_read 全链，structured_review
# 稳定报 `URLError: <urlopen error timed out>` —— 审稿人视角的 review
# **一次都没跑出来过**，而模板把它设成 on_error: skip，所以界面全绿。
#
# 根因：桌面 app 从不设 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 环境变量
# （用户是在设置界面配的，存 app 配置里）。skills 里 `LLMClient()` 无参
# 构造于是落到硬编码默认值：
#     https://api.openai.com/v1  +  gpt-4o-mini  +  key="ollama"
# 用户没这个服务，国内也不可达 → 30 秒超时。
#
# 修法是 app 侧注入（skills 刻意不依赖 app.*）。这组用例钉住契约：
#   优先级、参数注入的协议边界、以及**注入方坏了不能拖垮 skill**。
"""LLM 客户端注入契约。"""

import socket
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills import router  # noqa: E402
from skills.router import (  # noqa: E402
    AnthropicClient, LLMClient, get_default_client,
    set_default_client_factory, set_llm_params_provider,
)


@pytest.fixture(autouse=True)
def _clean_hooks():
    """每个用例前后都把注入清干净 —— 全局状态不留给下一个用例。"""
    set_default_client_factory(None)
    set_llm_params_provider(None)
    yield
    set_default_client_factory(None)
    set_llm_params_provider(None)


# ────────── 客户端工厂 ──────────

def test_没有注入时退回_LLMClient():
    """保持历史行为：没装 app 的场景（纯 CLI / 单测）照旧。"""
    assert isinstance(get_default_client(), LLMClient)


def test_注入的客户端被原样使用():
    fake = AnthropicClient(base_url="https://x.invalid/anthropic",
                           api_key="k", model="m", max_tokens=16)
    set_default_client_factory(lambda: fake)
    assert get_default_client() is fake


def test_注入的客户端_不要求是_LLMClient():
    """Anthropic 原生协议也是合法注入 —— 两个类接口一致、可互换。"""

    class Duck:
        def chat(self, system, user, temperature=0.0):
            return "ok"

    duck = Duck()
    set_default_client_factory(lambda: duck)
    assert get_default_client() is duck


def test_注入方抛异常时退回旧路径而不是崩掉():
    """注入是 app 的事。app 自己坏了不能让 skill 整体炸。"""
    def boom():
        raise RuntimeError("配置读炸了")
    set_default_client_factory(boom)
    assert isinstance(get_default_client(), LLMClient)


def test_注入方返回_None_时也退回旧路径():
    set_default_client_factory(lambda: None)
    assert isinstance(get_default_client(), LLMClient)


def test_每次都现取_不缓存():
    """用户随时可能在设置里换模型。缓存下来的 client 会拿旧配置继续用。"""
    a, b = object(), object()
    seq = [a, b]
    set_default_client_factory(lambda: seq.pop(0))
    assert get_default_client() is a
    assert get_default_client() is b


# ────────── 连接参数注入 ──────────

def test_参数注入_无参构造不再指向_api_openai(monkeypatch):
    """回归钉（见文件头）：app 侧注入后，无参构造不再落到 api.openai.com。

    delenv 是必需的：本文件的被测层是**注入**，而 LLMClient 的取值顺序里
    环境变量排在注入**前面**。环境变量在场时压根走不到注入，断言的红绿就
    取决于开发机 shell 里有没有 export —— 那不是这条用例想测的东西。
    """
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    set_llm_params_provider(lambda: {
        "base_url": "https://api.minimaxi.com/v1",
        "api_key": "sk-real", "model": "MiniMax-M3"})
    c = LLMClient()
    assert c.base_url == "https://api.minimaxi.com/v1"
    assert c.api_key == "sk-real"
    assert c.model == "MiniMax-M3"


def test_显式入参优先于注入():
    set_llm_params_provider(lambda: {
        "base_url": "https://injected/v1", "api_key": "k-inj", "model": "m-inj"})
    c = LLMClient(base_url="https://explicit/v1", model="m-exp")
    assert c.base_url == "https://explicit/v1"
    assert c.model == "m-exp"


def test_环境变量优先于注入(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://from-env/v1")
    monkeypatch.setenv("LLM_MODEL", "m-env")
    set_llm_params_provider(lambda: {
        "base_url": "https://injected/v1", "model": "m-inj"})
    c = LLMClient()
    assert c.base_url == "https://from-env/v1"
    assert c.model == "m-env"


def test_注入返回空时退回硬编码_不崩(monkeypatch):
    """Anthropic 原生协议下 app 就是返回空 —— 这时必须安静退回旧路径。"""
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    set_llm_params_provider(lambda: {})
    c = LLMClient()
    assert c.base_url == "https://api.openai.com/v1"


def test_注入方抛异常时退回硬编码(monkeypatch):
    """monkeypatch.delenv 是**必需**的，不是洁癖。

    这条断言的是「注入方坏了 → 退回硬编码默认值」，而 LLMClient 的取值顺序是
    显式入参 > 环境变量 > 注入 > 硬编码。只要 shell 里 export 了 LLM_BASE_URL，
    环境变量这一层就先赢，压根走不到注入 —— 断言就会红，而红的原因跟被测逻辑无关。

    同文件里 `test_注入返回空时退回硬编码_不崩` 早就写了 delenv，
    这两条是漏网的：它们此前只是**碰巧**绿（开发机没导出那个变量）。
    期望值一个字没改，补的只是把隐含前提写显式。
    """
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    def boom():
        raise RuntimeError("配置读炸了")
    set_llm_params_provider(boom)
    assert LLMClient().base_url == "https://api.openai.com/v1"


def test_注入值里的空串不算配置(monkeypatch):
    """设置里留空存成 "" 不等于配了。前提同上：环境变量必须不存在。"""
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    set_llm_params_provider(lambda: {"base_url": "  ", "model": "m"})
    c = LLMClient()
    assert c.base_url == "https://api.openai.com/v1"
    assert c.model == "m"


# ────────── paper_review 必须走注入 ──────────

def test_paper_review_不再直接构造_LLMClient():
    """回归钉：改回 LLMClient() 就等于把 30 秒超时放回来。

    刻意**先剥掉注释**再断言：`LLMClient()` 这个串在解释「为什么不用它」
    的注释里也出现，直接子串匹配会误判（这条用例第一次跑就是这么红的 ——
    红的是断言，不是代码）。
    """
    src = (ROOT / "skills" / "research" / "paper_review.py").read_text(encoding="utf-8")
    code = "\n".join(
        ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert "get_default_client" in code, "paper_review 没用注入客户端"
    assert "LLMClient()" not in code, \
        "paper_review 还在无参构造 LLMClient()，会退回 api.openai.com"


def test_app_侧装了注入():
    """app 侧不装，注入就是空的 —— 钉住装配点没被删。"""
    src = (ROOT / "app" / "backend"
           / "workflows_api.py").read_text(encoding="utf-8")
    assert "_install_llm_client_hook" in src
    assert "set_default_client_factory" in src


def test_anthropic_provider_不注入连接参数():
    """协议不同：Anthropic 的路径和认证头与 OpenAI 兼容不一样，
    喂给 LLMClient 只会换一种错。必须返回空。"""
    src = (ROOT / "app" / "backend"
           / "workflows_api.py").read_text(encoding="utf-8")
    code = "\n".join(
        ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert 'provider == "anthropic"' in code, \
        "Anthropic provider 下必须 return {}，否则协议错配"


# ────────── 断网闸门本身 ──────────

def test_未注入的_LLMClient_在测试里秒失败():
    """钉住 `tests/conftest.py` 的断网闸门没被删。

    背景：2026-10-02 实测 `tests/b2/test_email_draft.py` 单文件 60 秒，
    拆开是两个用例各一次 `LLMClient().chat()`，每次卡满 30 秒
    （当时 router.py 里 `self.timeout = 30` 是写死的，DNS + TLS 一起等；
    2026-10-03 起它会按本次请求的 max_tokens 缩放，但**基值仍是 30s**，
    而无参构造根本传不进 max_tokens ⇒ 这条闸门依然必要）。
    根因是无参构造落到硬编码的 `https://api.openai.com/v1`，本机无出网，
    于是靠一次真实的网络等待才换到「LLM 不可用」这个降级结果。

    闸门拦在 socket 层（回环放行、其余拒），失败是即时的。
    ⚠ 这里**刻意不用**「把 LLM_BASE_URL 指向闭口端口」的方案 ——
      试过，它把 tests/g9 打挂 3 条：core/config.py 的 llm_enabled()
      拿「LLM_BASE_URL 存不存在」当「用户配没配 LLM」的信号，一符两职。

    阈值取 2.0 秒：实测快态 0.002s；闸门撤掉后的慢态见下方负控。
    """
    t0 = time.time()
    with pytest.raises(Exception, match="测试里禁止"):
        LLMClient().chat("hi", "hi")
    assert time.time() - t0 < 2.0, \
        "未注入的 LLMClient 又开始等真实网络超时了 —— conftest 的断网闸门被删了？"


def test_断网闸门_回环仍然放行():
    """负控的反面：闸门不能连本机服务一起打死。

    本仓大量测试要起真端口（uvicorn 线程、后台探活）。只测「外网被拒」
    而不测「回环能通」的闸门，很容易哪天就把整个 app 后端测试打死，
    而且症状是「一堆用例莫名其妙连不上」，很难往闸门上想。
    """
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    cli = socket.socket()
    try:
        cli.settimeout(5)
        cli.connect(("127.0.0.1", port))  # 不抛 = 放行了
        assert cli.getpeername()[1] == port
    finally:
        cli.close()
        srv.close()


def test_断网闸门_拦得住外网():
    """正向：非回环地址必须被拒，且拒得快。

    这是闸门的**行为契约**，比「conftest 里有没有那几行」更耐改写：
    实现换成别的库，只要行为对，这两条就还成立。
    """
    t0 = time.time()
    with pytest.raises(OSError):
        socket.create_connection(("example.com", 80), timeout=5)
    assert time.time() - t0 < 2.0, "拦外网也要即时，不能变成另一种慢"
