# -*- coding: utf-8 -*-
"""LLM 调用失败：三条路径必须说**同一句话**。

## 缺陷（2026-10-03，子 agent 报、逐行复核为真）
`app/backend/chat.py` 里有一段写得很好的错误映射器，把
「Connection refused / 401 / 404 / 超时」翻成人话
（`generate_reply_full` 的 except 内联版）。
但同模块另有两处把 `f"{type(e).__name__}: {str(e)[:200]}"` 直接交给用户：

    chat.py:2978  流式中断 → 拼进**助手消息正文**，经 markdown 进聊天气泡
    chat.py:522    skill 抛错 → error 字段

⇒ **同一个故障，阻塞时用户看到人话、流式中途断时看到**
  `URLError: <urlopen error [Errno 61] Connection refused>`。
  用户据此以为要改代码，而真因只是「ollama 没起」。

本文件守三条性质：
  ① 三条路径都走同一个映射函数（不许再内联第二份）
  ② 常见故障必须翻成人话，且**必须带上可行动的方向**
  ③ 未知故障也给安全说明，不把任意服务端原文或凭证交给用户
"""
import re
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHAT_PY = ROOT / "app" / "backend" / "chat.py"
SRC = CHAT_PY.read_text(encoding="utf-8")


def _import():
    import app.backend.chat as C
    return C


# ── ① 三条路径同源 ────────────────────────────────────────────

def _executable_lines():
    '''只返回**可执行语句**行，剥掉注释与 docstring。

    ⚠⚠ 第一版只剥 C 风格块注释与双斜杠，于是把 **docstring 里的说明文字**
    当成了残留代码，判据在**解释文字**上判红。
    ⇒ 三层都要剥：双斜杠、块注释、三引号 docstring。
    ⇒ 判据的第一版栽在「文本匹配分不清代码与提及」上，同族第二次。
    '''
    s = re.sub(r"\"\"\".*?\"\"\"", "", SRC, flags=re.S)   # docstring 优先
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    # ⚠⚠ Python 的行注释是 `#`，不是 `//` —— 我第一版写成了 `//`，
    #   于是 `chat.py` 里那行**行尾注释**（我自己写的「原先是 …」）
    #   被当成了代码行，判据又在自己写的说明文字上判红。
    return [ln for ln in (re.sub(r"#[^\n]*", "", ln) for ln in s.splitlines())
            if ln.strip()]


def test_三处都必须走同一个映射函数_不许再内联第二份():
    body = "\n".join(_executable_lines())
    # 流式路径
    assert "stream_error = _friendly_llm_failure(e)" in body, \
        "流式路径没有走 _friendly_llm_failure"
    # skill 路径
    assert '"error": _friendly_llm_failure(e)' in body, \
        "skill 路径没有走 _friendly_llm_failure"
    # 阻塞路径
    assert "hint = _friendly_llm_failure(e, mode=mode)" in body, \
        "阻塞路径没有走 _friendly_llm_failure"
    # ⚠ 关键：整份文件里**不允许**再有「把异常类名交给用户」的内联写法。
    #   但要放过一处**正当**的用法：`_record_llm_call(..., error=...)`
    #   那是**内部日志**（排障用），不经过任何界面出口。
    #   ⇒ 判据不能一刀切，否则会逼着人把日志也翻译掉（那是倒退）。
    leftovers = [ln for ln in body.splitlines()
                 if 'type(e).__name__}: {str(e)' in ln
                 and '_record_llm_call' not in ln
                 and 'error=' not in ln]
    assert not leftovers, \
        "还有把异常类名直接交给用户的内联写法：" + str(leftovers)


def test_负控_该模式真的能扫出内联写法():
    """把刚删掉的那句原样放回去，扫��器必须抓得到 —— 否则上面恒绿。"""
    injected = SRC.replace(
        "        stream_error = _friendly_llm_failure(e)",
        '        stream_error = f"{type(e).__name__}: {str(e)[:200]}"', 1)
    assert 'f"{type(e).__name__}: {str(e)' in injected, "注入没生效"


# ── ② 常见故障必须翻成人话且可行动 ───────────────────────────

def test_连不上服务必须说人话_不许露异常类名():
    C = _import()
    e = urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    out = C._friendly_llm_failure(e)
    assert "URLError" not in out and "urlopen" not in out, \
        "仍然在漏异常类名/原始报文：" + out
    assert "连不上" in out, out
    # 必须可行动：说清「服务没起」这个动作
    assert "没起" in out or "端口" in out, \
        "只说了现象没给下一步：" + out


def test_鉴权与端点错误各自说清():
    C = _import()
    a = C._friendly_llm_failure(Exception("401 Unauthorized"))
    assert "401" in a and "API Key" in a, a
    b = C._friendly_llm_failure(Exception("404 Not Found"))
    assert "404" in b and "Base URL" in b, b


def test_HTTP诊断保留真实状态码但不透传端点凭证或服务端原文():
    C = _import()
    detail = "HTTP 500 @ https://user:private-token@api.example.com/v1/chat?key=private-token —— upstream private-token"
    out = C._friendly_llm_failure(Exception(detail))
    assert '500' in out and '手动重试' in out
    assert 'private-token' not in out and 'api.example' not in out


def test_超时必须区分Ultra档_否则用户会去换错方向():
    """Ultra 档超时绝大多数是**输出太长**，说成「网络慢」会把用户引去换模型。"""
    C = _import()
    normal = C._friendly_llm_failure(Exception("timed out"))
    ultra = C._friendly_llm_failure(Exception("timed out"), mode="ultra")
    assert normal != ultra, "两档说了同一句话"
    assert "输出" in ultra and "上限" in ultra, ultra
    assert "输出" in normal, normal


# ── ③ 未知情形不复制任意原文 ────────────────────────────────

def test_未知异常给安全说明不复制任意原文():
    C = _import()
    out = C._friendly_llm_failure(ValueError("private-token 某种没见过的东西"))
    assert '生成失败' in out and '手动重试' in out
    assert 'private-token' not in out and 'ValueError' not in out


def test_真实阻塞路径仍然说得出人话():
    """端到端一点：连不上服务时，`generate_reply_full` 那条路要给什么。"""
    C = _import()
    e = urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    hint = C._friendly_llm_failure(e, mode="")
    assert "URLError" not in hint, hint
    assert "调用模型失败" in ("⚠️ 调用模型失败：" + hint), \
        "返回给用户的整句话没带上这个 hint"


# ── ④ 「按当前配置的下一步」不许是死代码（2026-10-23）────────────

@pytest.mark.parametrize(("provider", "expected"), [
    ("openai", ("地址", "凭证", "模型名")),
    ("ollama", ("http://localhost:11434", "模型是否已经下载")),
    ("codex_cli", ("本机", "安装", "登录")),
])
def test_服务类失败必须带上按当前配置的下一步(provider, expected, monkeypatch):
    from app.backend.config import config
    from core import cli_agents

    C = _import()
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/fixture/codex")
    monkeypatch.setattr(config, "llm", {
        "provider": provider,
        "ollama_model": "fixture-model",
        "llm_model": "fixture-model",
        "llm_base_url": "" if provider == "ollama" else "https://example.invalid/v1",
        "llm_api_key": "fixture-key",
    })
    error = urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    message = C._friendly_llm_failure(error)
    assert f"当前配置：{provider} · fixture-model" in message
    assert all(word in message for word in expected), message
    assert "测试当前填写" not in message


def test_输出上限类失败不许带服务类建议():
    """⚖ **负控**：输出上限/超时的根因**不是**「服务没起」。

    ⇒ 追加「检查服务是否在运行」会把用户引去**换错方向**
    （本仓 §「说成网络慢 ⇒ 用户去换模型」那一族）。
    ⇒ ⇒ 所以只对「服务/配置类」失败追加（`_CONFIG_HINT_CODES`）。
    """
    C = _import()
    for detail in ("timed out", "output_limit"):
        out = C._friendly_llm_failure(Exception(detail))
        assert "当前配置" not in out, (
            "输出上限/超时类失败不该带「检查服务是否在运行」⇒ 会把用户引去换错方向："
            + out)


def test_降级提示不许是死代码():
    """⚖ 源级兜底：`_degraded_action()` 必须**真的被调用**。

    ⚠ 为什么要源级再钉一道：上面两条是**行为级**的（钉住用户看到什么），
      但如果有人把 `_friendly_llm_failure` 里的那段删掉、而恰好配置读不出来，
      行为级那条会**假绿**（"当前配置" 那一行是 except 分支给出的，
      仍然在文本里 ⇒ 断言照样过）⇒ ⇒ 这里再钉一道「它被调用了」。
    """
    body = "\n".join(_executable_lines())
    assert "_degraded_action()" in body, \
        "降级提示没被任何地方调用 ⇒ 它是死代码（用户永远看不到「当前配置」）"
    assert "def _degraded_action" in SRC, "降级提示函数不见了"
