"""「LLM 通道可用吗」必须**探过**才能答，不能只问「客户端能不能构造」。

## 缺陷（2026-10-03 真机实测，本机**没装** ollama）

    /api/llm/status    → 无法连接: [Errno 61] Connection refused
    /api/chat/status   → available: true            ← 谎报
    monitor.health()   → {"llm":    {"ok": true,  "detail": "MiniMax-M3"},
                          "ollama": {"ok": false, "detail": "未安装"}}
                          ↑ 同一份 JSON 里自己打自己的脸

根因：`llm_status()` 判的是 `build_llm_client()` 成功与否，而
`LLMClient(base_url=…, api_key=…, model=…)` 的构造**完全不碰网络** ——
端口是死的照样构造成功。

**项目里已经有对的机制**：`/api/llm/status` 走 `LLMStatus.check_all`，
真发请求 + 90 秒 TTL 缓存。错的只是**第二条路径**（`/api/chat/status`
与 `monitor.health()`）没去读那份探测结论。

## 三态，不是两态

    reachable = True   探到了，且通
    reachable = False  探到了，不通
    reachable = None   **还没探过**

`None` 是这一族里最容易被漏掉的一态：没有探测结果时，
「构造成功」与「能用」之间没有任何关系，如实说未探测。
"""
from __future__ import annotations

import asyncio
import sys
import urllib.error
from http.client import HTTPMessage
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import llm as llm_mod          # noqa: E402
from app.backend.llm import LLMStatus, read_cached_status  # noqa: E402

BASE = "https://api.example.invalid/v1"
KEY = "sk-test-not-real"
MODEL = "test-model"
# provider 也要进指纹（`_status_fingerprint` 明确把它算进去了）——
# 探测侧与读取侧必须用**同一个** provider，否则永远读不到缓存。
PROVIDER = "openai"


class _Fetch:
    """替换 `llm._fetch_json`：按 URL 子串决定通/不通。"""

    def __init__(self, ollama_ok: bool = False, openai_ok: bool = False):
        self.ollama_ok = ollama_ok
        self.openai_ok = openai_ok
        self.calls: list = []

    async def __call__(self, url: str, headers: Optional[Dict[str, str]] = None,
                       timeout: float = 5.0) -> Dict[str, Any]:
        self.calls.append(url)
        is_ollama = url.endswith("/api/tags")
        ok = self.ollama_ok if is_ollama else self.openai_ok
        if ok:
            if is_ollama:
                return {"models": [{"name": "qwen3:8b"}]}
            return {"data": [{"id": MODEL}]}
        headers_m = HTTPMessage()
        headers_m["Content-Type"] = "application/json"
        raise urllib.error.HTTPError(url=url, code=503, msg="Boom",
                                     hdrs=headers_m, fp=None)


@pytest.fixture(autouse=True)
def _clean_cache():
    from app.backend.llm_runtime import clear_observations
    llm_mod.invalidate_llm_status_cache()
    clear_observations()
    yield
    llm_mod.invalidate_llm_status_cache()
    clear_observations()


def _probe(monkeypatch, ollama_ok: bool = False, openai_ok: bool = False, **over):
    """真跑一次 `check_all` 把结论**热进缓存**。

    ⚠ 两个坑都在这里踩过（第一版 6 条用例全红，症状像产品坏了）：
      ① `use_cache=False` 那条路（`/api/llm/test` 专用的「永远拿实时结果」）
         **根本不写缓存** —— `check_all` 里只有持锁的慢路径才调
         `_store_entry`。于是读缓存的一直读到 `None`。
      ② 只 `rec = _Fetch(...)` 而**没装上去**，打桩等于没打 ——
         真去连 `api.example.invalid`，DNS 失败，结论自然是「不通」。
         症状同样是「读不到 / 探不通」，但根因完全不同。
    ⇒ 正确顺序：`monkeypatch.setattr(llm_mod, "_fetch_json", rec)` →
      `check_all()`（默认 use_cache=True，冷缓存会真探一次并写入）。
    """
    rec = _Fetch(ollama_ok, openai_ok)
    monkeypatch.setattr(llm_mod, "_fetch_json", rec)
    kw = {"llm_base_url": BASE, "llm_api_key": KEY, "llm_model": MODEL,
          "provider": PROVIDER}
    kw.update(over)
    asyncio.run(LLMStatus.check_all(**kw))
    return rec


# ──────────────── 读缓存那一侧用的同一套参数（指纹必须对得上）───────────────
_CACHE_KW = {"llm_base_url": BASE, "llm_api_key": KEY, "llm_model": MODEL,
             "provider": PROVIDER}
# 写进 config 的那一份（`llm_status()` 是从 config 读出来算指纹的）
_BASE_CFG = {"provider": PROVIDER, "llm_base_url": BASE,
             "llm_api_key": KEY, "llm_model": MODEL}


def _read(**over):
    kw = dict(_CACHE_KW)
    kw.update(over)
    return read_cached_status(**kw)


# ──────────────── ① read_cached_status：只读、没缓存就说没缓存 ────────────────

def test_没有缓存时read返回None而不是编一个结论():
    assert _read() is None, \
        "没有探测过却返回了一份结论 —— 那正是要治的谎报"


def test_探过之后read能拿到结论且不发任何请求(monkeypatch):
    rec = _probe(monkeypatch, ollama_ok=True)
    n = len(rec.calls)
    got = _read()
    assert got is not None and got["active"] is None and got["runtime"]["status"] == "unknown", got
    # ⚠ 关键：只读缓存**不许**再发请求。monitor 与 /api/chat/status
    #   都被高频调用，一处发请求就变成每分钟几十次外部调用。
    assert len(rec.calls) == n, "read_cached_status 发了网络请求：%d→%d" % (n, len(rec.calls))


def test_配置指纹变了就当没探过(monkeypatch):
    """换了 base_url 却复用上一份「连通」的结论 = 谎报。"""
    _probe(monkeypatch, ollama_ok=True)
    assert _read()["active"] is None
    assert _read(llm_base_url="http://别处:1234/v1") is None, \
        "换了地址还复用旧结论"
    assert _read(provider="anthropic") is None, \
        "换了 provider 还复用旧结论（同一 base_url 在两种协议下探的是两个端点）"


# ──────────────── ② llm_status：available 只在探到「通」时才是 true ────────────────

def _llm_status(monkeypatch, **cfg):
    """在**真实**的 `config.llm` 上临时换配置，跑完原样还原。

    ⚠ 还原别写成 `setattr(real, k, getattr(real, k, ""))` —— 那是**空操作**
    （getattr 拿到的就是刚写进去的值），配置会漏给后面的用例。
    第一版就是这么写的。
    """
    from app.backend import config as cfg_mod
    from app.backend import chat as chat_mod

    real = cfg_mod.config.llm
    saved = {k: getattr(real, k, None) for k in cfg}
    for k, v in cfg.items():
        setattr(real, k, v)
    try:
        return chat_mod.llm_status()
    finally:
        for k, v in saved.items():
            setattr(real, k, v)


def test_目录探测失败也不能冒充生成失败(monkeypatch):
    _probe(monkeypatch, ollama_ok=False, openai_ok=False)
    st = _llm_status(monkeypatch, **_BASE_CFG)
    assert st["configured"] is True, "配置是齐的，构造成功"
    assert st["reachable"] is None, st
    assert st["available"] is False, \
        "探测明确失败却报 available=true —— 假绿灯又回来了：%s" % st


def test_目录可达仍不证明当前模型能生成(monkeypatch):
    _probe(monkeypatch, openai_ok=True)
    st = _llm_status(monkeypatch, **_BASE_CFG)
    assert st['reachable'] is None and st['available'] is False
    assert st['runtime']['evidence'] == 'directory'


def test_没探过时reachable是None而不是True(monkeypatch):
    """⚠ 最容易被漏掉的一态。

    没有探测结果时，「客户端构造成功」与「能用」之间没有任何关系。
    报 `reachable=True` 等于把「我准备好了」说成「我通了」。
    """
    st = _llm_status(monkeypatch, **_BASE_CFG)
    assert st["reachable"] is None, \
        "没探过却给了确定结论：%s" % st["reachable"]
    assert st["available"] is False, \
        "没探过时 available 必须是 False（而不是 True）"
    assert "尚未观测" in st["reason"], st["reason"]


def test_目录故障原因仍可查看且不转成生成故障(monkeypatch):
    _probe(monkeypatch, ollama_ok=False, openai_ok=False)
    st = _llm_status(monkeypatch, **_BASE_CFG)
    assert st['runtime']['status'] == 'unknown'
    assert st['probe']['openai'] == 'error'
    assert _read()['openai']['http_status'] == 503
    assert st['provider'] == PROVIDER


# ──────────────── ③ monitor：不许和自己的 ollama 检查打架 ────────────────

def test_monitor不许在探测失败时把llm报成ok(monkeypatch):
    from app.backend import config as cfg_mod
    from app.backend.monitor import get_monitor

    real = cfg_mod.config.llm
    saved = {k: getattr(real, k, None) for k in _BASE_CFG}
    for k, v in _BASE_CFG.items():
        setattr(real, k, v)
    try:
        _probe(monkeypatch, ollama_ok=False, openai_ok=False)
        checks = get_monitor().health()["checks"]
    finally:
        for k, v in saved.items():
            setattr(real, k, v)
    assert checks["llm"]["ok"] is False, \
        "探测失败却报 ok：%s" % checks["llm"]
    assert checks["llm"]["state"] == "unprobed", checks["llm"]


def test_monitor未探过时说未探测而不是ok(monkeypatch):
    from app.backend import config as cfg_mod
    from app.backend.monitor import get_monitor

    real = cfg_mod.config.llm
    saved = {k: getattr(real, k, None) for k in _BASE_CFG}
    for k, v in _BASE_CFG.items():
        setattr(real, k, v)
    try:
        checks = get_monitor().health()["checks"]
    finally:
        for k, v in saved.items():
            setattr(real, k, v)
    assert checks["llm"]["state"] == "unprobed", checks["llm"]
    assert "尚未观测" in checks["llm"]["detail"], checks["llm"]


def test_llm_status_includes_detected_cli_agents(monkeypatch):
    import asyncio
    from app.backend.llm import LLMStatus

    monkeypatch.setattr(
        "core.cli_agents.find_agent_binary",
        lambda p: f"/usr/local/bin/{p}" if p == "codex_cli" else None,
    )
    _probe(monkeypatch, ollama_ok=False, openai_ok=False)
    res = asyncio.run(LLMStatus.check_all(use_cache=False, provider="ollama"))
    detected = res.get("detected_cli_agents")
    assert isinstance(detected, list) and len(detected) >= 6
    by_p = {item["provider"]: item for item in detected}
    assert by_p["codex_cli"]["installed"] is True
    assert by_p["minimax_code"]["installed"] is False
    assert all(isinstance(item["installed"], bool) for item in detected)


def test_monitor的llm结论不许和自己的ollama检查矛盾(monkeypatch):
    """本缺陷最刺眼的表现：同一份 JSON 里 `llm.ok` 与 `ollama.ok` 打架。

    真实场景（本机没装 ollama）实测拿到过：

        {"llm": {"ok": true,  "detail": "MiniMax-M3"},
         "ollama": {"ok": false, "detail": "未安装"}}
    """
    from app.backend import config as cfg_mod
    from app.backend.monitor import get_monitor

    real = cfg_mod.config.llm
    saved = {k: getattr(real, k, None) for k in _BASE_CFG}
    for k, v in _BASE_CFG.items():
        setattr(real, k, v)
    try:
        _probe(monkeypatch, ollama_ok=False, openai_ok=False)
        checks = get_monitor().health()["checks"]
    finally:
        for k, v in saved.items():
            setattr(real, k, v)
    # ollama 没装/没起时，llm 通道**不可能**是通的
    if checks.get("ollama", {}).get("ok") is False:
        assert checks["llm"]["ok"] is False, \
            "ollama 不可用却报 LLM 通道通：%s" % checks["llm"]
