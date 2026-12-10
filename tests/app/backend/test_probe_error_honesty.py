# -*- coding: utf-8 -*-
"""环境/连接探测的三处 except 不得把 `str(e)` 交给界面。

## 缺陷（2026-10-04，子 agent 指出、父会话复现确认）

三处同一族，其中两处是上一笔（`ecfdc5f` 修 monitor.py）**漏掉的邻居**：

| 位置 | 原文 | 出口 |
|---|---|---|
| `app/backend/llm.py` `check_ollama` 泛化 except | `"message": str(e)` | `settings.js:935` 直接渲成 `❌ …` |
| `app/backend/health.py` `check_ollama` 泛化 except | `"message": str(e)` | `health.js:115` 直接 innerHTML |
| `app/backend/health.py` `check_disk_space` except | `f"无法检测: {e}"` + `suggestion: None` | 同上 |

### 实测（原样输出，不是推测；探针 `.cache/probe/mvs_probe_llm_health_msg.py`）

    ConnectionResetError(104) → '[Errno 104] Connection reset by peer'
    OSError(13, '…', '/Users/zhourui/code/assistant/x')
                            → "[Errno 13] Permission denied: '/Users/zhourui/code/assistant/x'"
    asyncio.TimeoutError()  → ''            ← **空串**

⚠ 最后一条比泄漏更隐蔽：`health.js:115` 是 `r.message || ''`，
空串会渲成**一行空白** —— 「读不出来」被渲染成「什么都没说」。
settings.js 那侧靠 `d.message || '连接失败'` 兜住了，health 面板没有。

### 附带更正一处**我自己写错的注释**

`ecfdc5f` 在 `monitor.py` 里写「`llm.py:236-242` 早就有一份正确写法，
本函数是对齐它」。**那句话站不住** —— 236-242 只是 `URLError` 那一支，
紧挨着的 :244-250 当时就是 `str(e)`。本轮一并改掉，并在 monitor.py 里
留了更正记录。

## 本文件守四条
  ① 三个出口都不得出现 `str(e)` 原文 / 绝对路径 / `[Errno …]`
  ② **任何**异常类型都得给出一句**非空**的话（`TimeoutError` 是空串陷阱）
  ③ 磁盘那项必须给**下一步**（原来 `suggestion: None`）
  ④ 三处共用**同一个**映射器，不许各自 new 一句
"""
import asyncio
import http.client
import json
import re
import socket
import sqlite3
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

USER_PATH = "/Users/someone/Library/Application Support/ResearchAssistant"

# 覆盖：网络类 / 编解码类 / 数据库类 / 键缺失 / 权限类
# ⚠ `asyncio.TimeoutError` 必须在里面 —— 它的 `str(e)` 是**空串**，
#   是本文件最容易漏、且漏了最难发现的一个。
EXC_FACTORY = [
    ("json", lambda: json.JSONDecodeError("Expecting value", "<html>", 0)),
    ("timeout", lambda: asyncio.TimeoutError()),
    ("socktimeout", lambda: socket.timeout("timed out")),
    ("remote", lambda: http.client.RemoteDisconnected(
        "Remote end closed connection without response")),
    ("reset", lambda: ConnectionResetError(104, "Connection reset by peer")),
    ("ssl", lambda: ssl.SSLError(1, "[SSL] WRONG_VERSION_NUMBER")),
    ("sqlite", lambda: sqlite3.OperationalError("no such table: models")),
    ("key", lambda: KeyError("models")),
    ("unicode", lambda: UnicodeDecodeError("utf-8", b"\xff\xfe", 0, 2, "bad start")),
    ("perm", lambda: OSError(13, "Permission denied", USER_PATH)),
]


def _boom(exc):
    async def _f(*a, **k):
        raise exc
    return _f


def _assert_clean(where, item):
    msg = str(item.get("message", ""))
    assert msg.strip(), "%s 给了空 message（TimeoutError 的 str(e) 是空串）" % where
    assert USER_PATH not in msg, "%s 泄漏了触发路径：%s" % (where, msg)
    assert "/Users/" not in msg, "%s 泄漏了家目录：%s" % (where, msg)
    assert "[Errno" not in msg, "%s 仍在漏 errno 原文：%s" % (where, msg)
    assert "Expecting value" not in msg, "%s 仍在漏解析器原文：%s" % (where, msg)


# ── ① llm.check_ollama ────────────────────────────────────────────

@pytest.mark.parametrize("name,mk", EXC_FACTORY, ids=[n for n, _ in EXC_FACTORY])
def test_llm_check_ollama不得交出str_e(name, mk, monkeypatch):
    import app.backend.llm as L
    monkeypatch.setattr(L, "_fetch_json", _boom(mk()))
    r = asyncio.run(L.LLMStatus.check_ollama())
    assert r["status"] == "error", r
    _assert_clean("llm.check_ollama[%s]" % name, r)


def test_llm_check_ollama走的是共享映射器(monkeypatch):
    """不许在这一处自己 new 一句 —— 抄一份就会与健康面板那份分家。"""
    import app.backend.llm as L
    from app.backend.monitor import _friendly_check_error
    monkeypatch.setattr(L, "_fetch_json", _boom(ConnectionResetError(104, "x")))
    r = asyncio.run(L.LLMStatus.check_ollama())
    assert r["message"] == _friendly_check_error("ollama", ConnectionResetError(104, "x")), (
        "没有走共享映射器：" + r["message"])


# ── ① health.check_ollama ─────────────────────────────────────────

@pytest.mark.parametrize("name,mk", EXC_FACTORY, ids=[n for n, _ in EXC_FACTORY])
def test_health_check_ollama不得交出str_e(name, mk, monkeypatch):
    import requests

    import app.backend.health as H
    exc = mk()

    def bad_get(*a, **k):
        raise exc
    monkeypatch.setattr(requests, "get", bad_get)
    r = asyncio.run(H.HealthChecker().check_ollama())
    assert r["status"] == "error", r
    _assert_clean("health.check_ollama[%s]" % name, r)


def test_health_check_ollama走的是共享映射器(monkeypatch):
    import requests

    import app.backend.health as H
    from app.backend.monitor import _friendly_check_error

    def bad_get(*a, **k):
        raise ConnectionResetError(104, "x")
    monkeypatch.setattr(requests, "get", bad_get)
    r = asyncio.run(H.HealthChecker().check_ollama())
    assert r["message"] == _friendly_check_error("ollama", ConnectionResetError(104, "x")), (
        "没有走共享映射器：" + r["message"])


# ── ①③ health.check_disk_space ───────────────────────────────────

def test_health_disk不得交出str_e(monkeypatch):
    import os

    import app.backend.health as H

    def bad_sv(p):
        raise OSError(13, "Permission denied", USER_PATH)
    monkeypatch.setattr(os, "statvfs", bad_sv)
    r = H.HealthChecker().check_disk_space()
    _assert_clean("health.check_disk_space", r)


def test_health_disk必须给下一步(monkeypatch):
    """原来这里是 `suggestion: None` —— 报出问题却不告诉用户怎么办。"""
    import os

    import app.backend.health as H

    def bad_sv(p):
        raise OSError(13, "Permission denied", "/")
    monkeypatch.setattr(os, "statvfs", bad_sv)
    r = H.HealthChecker().check_disk_space()
    sug = r.get("suggestion")
    assert sug and str(sug).strip(), "报了问题却没给下一步：" + repr(r)


def test_health_disk正常路径不受影响():
    """改的是 except 分支 —— 正常路径必须逐字不变。"""
    import app.backend.health as H
    r = H.HealthChecker().check_disk_space()
    assert r["status"] in ("ok", "warning"), r
    assert re.match(r"^可用 \d+\.\d GB$", r["message"]), r


def test_health_disk不得把补救指向不存在的按钮():
    """⚠ 这条守着本轮的一个刻意决定。

    磁盘那项**不**复用 `_friendly_check_error("disk", …)` ——
    它那句是给 monitor 面板写的（「应用所在目录」「点『重新探测』」），
    而本项量的是**根分区**、health 面板上也没有「重新探测」这个控件。
    套用过去会让补救指向一个不存在的按钮。
    """
    import app.backend.health as H
    src = Path(H.__file__).read_text(encoding="utf-8")
    body = re.sub(r'"""[\s\S]*?"""', "", src)
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    body = re.sub(r"#[^\n]*", "", body)
    assert "_friendly_check_error(\"disk\"" not in body, (
        "磁盘项复用了 monitor 面板那句，文案指向不存在的控件")
    assert "重新探测" not in body, "健康面板里不该出现「重新探测」这个控件名"


# ── ④ 源码扫描：三处都不许再有 message: str(e) ────────────────────

def test_源码里三处都不许再写message_str_e():
    for rel in ("app/backend/llm.py", "app/backend/health.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        body = re.sub(r'"""[\s\S]*?"""', "", src)
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        body = re.sub(r"#[^\n]*", "", body)
        hits = re.findall(r'"message"\s*:\s*str\(e\)', body)
        assert not hits, "%s 里还有 message 直接取 str(e)：%s" % (rel, hits)
        hits2 = re.findall(r'"message"\s*:\s*f"[^"]*\{e\}"', body)
        assert not hits2, "%s 里还有 message 插值 {e}：%s" % (rel, hits2)


def test_monitor的更正记录还在():
    """`ecfdc5f` 那句错陈述必须留着更正痕迹，不能悄悄删掉。"""
    src = (ROOT / "app" / "backend" / "monitor.py").read_text(encoding="utf-8")
    assert "更正本函数 docstring 的第一版说法" in src, (
        "monitor.py 里那句『llm.py 早就有一份正确写法』是错的，更正记录被删了")
    assert "236-242" in src, "更正记录里应指明错的是哪几行"


# ── ①② 云端两条通道（判据的源码扫描替我抓到的，行为用例一开始只覆盖 ollama）──

@pytest.mark.parametrize("fn", ["check_openai", "check_anthropic"])
@pytest.mark.parametrize("name,mk", EXC_FACTORY, ids=[n for n, _ in EXC_FACTORY])
def test_云端两条通道也不得交出str_e(fn, name, mk, monkeypatch):
    import app.backend.llm as L
    monkeypatch.setattr(L, "_fetch_json", _boom(mk()))
    r = asyncio.run(getattr(L.LLMStatus, fn)("k" * 8, "https://example.invalid"))
    assert r["status"] == "error", r
    _assert_clean("LLMStatus.%s[%s]" % (fn, name), r)


# ── ⑤ 补救文案不许指向不存在的控件 ──────────────────────────────────

def test_模型目录探测失败时说明如何排查(monkeypatch):
    import app.backend.llm as L

    monkeypatch.setattr(L, "_fetch_json", _boom(ConnectionResetError()))
    result = asyncio.run(L.LLMStatus.check_openai("fixture-key", "https://example.invalid"))
    assert result["status"] == "error"
    _assert_clean("LLMStatus.check_openai", result)
    message = result["message"]
    assert all(word in message for word in ("服务地址", "凭证", "网络"))
    assert "测试当前填写" not in message


def test_连接测试缺少已保存密钥时说明如何补齐():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend.llm import register_llm_routes

    app = FastAPI()
    endpoint = "https://example.invalid/v1"
    register_llm_routes(app, state_getter=lambda: {
        "provider": "openai", "llm_base_url": endpoint, "llm_api_key": "",
    })
    response = TestClient(app).post("/api/llm/test", json={
        "provider": "openai", "base_url": endpoint, "api_key": "__SAVED__",
    })
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "error"
    assert "没有保存过 API Key" in result["message"]
    assert "填写该服务的 API Key" in result["suggestion"]
    assert "重试连接" in result["suggestion"]


# ── ⑥ `URLError.reason` 常常是**异常对象**而不是字符串 ──────────────

@pytest.mark.parametrize("mk,expect_sub", [
    (lambda: urllib.error.URLError(
        ConnectionRefusedError(61, "Connection refused")), "Connection refused"),
    (lambda: urllib.error.URLError(
        socket.gaierror(-2, "Name or service not known")), "Name or service not known"),
    (lambda: urllib.error.URLError(socket.timeout("timed out")), "timed out"),
])
def test_reason必须剥掉errno前缀(mk, expect_sub):
    """`f"{e.reason}"` 走的是 `__str__`，所以漏的是 **`[Errno 61]` 前缀**。

    ⚠ 第一版这条断言写的是「不许出现 Python repr」——**那是错的**：
      那是用 `%r` 打印量出来的。实测 `str(ConnectionRefusedError(61, '…'))`
      = `'[Errno 61] Connection refused'`，不是 repr。
      ⇒ 判据按**真正漏的东西**写：errno 前缀。
    """
    from app.backend.llm import _reason_text
    out = _reason_text(mk())
    assert "[Errno" not in out, "泄漏了 errno 前缀：" + out
    assert expect_sub in out, ("诊断信息被归一化时弄丢了：" + out)
    assert len(out) <= 80, out


def test_reason拿不到内容时只留类型名():
    from app.backend.llm import _reason_text
    out = _reason_text(urllib.error.URLError(""))          # reason 是空串
    assert out.strip(), "空串会被渲成一行空白"
    assert "[Errno" not in out, out


def test_URLError那一支的调用点也不得露errno(monkeypatch):
    """⚠ 这条是为了补上一个**已经实测到**的判据漏洞。

    `test_reason必须剥掉errno前缀` 是**直接调 `_reason_text`** 的，
    所以它只测得动 helper 本身。变异台实测：把调用点
    （`llm.py` 的 `"message": f"无法连接：{_reason_text(e)}"`）
    退回成 `f"无法连接: {e.reason}"`，那条判据 **rc=0** ——
    它压根没走到调用点。

    ⇒ 这条走**真实路径**：造一个真 `URLError` 打进去，看返回体。
    """
    import app.backend.llm as L
    monkeypatch.setattr(L, "_fetch_json", _boom(urllib.error.URLError(
        ConnectionRefusedError(61, "Connection refused"))))
    r = asyncio.run(L.LLMStatus.check_ollama())
    msg = str(r.get("message", ""))
    assert "[Errno" not in msg, "调用点把 errno 前缀交给界面了：" + msg
    assert "Connection refused" in msg, "诊断信息被弄丢了：" + msg


def test_空reason不得渲成一行空白(monkeypatch):
    """`URLError('')` 的 reason 是空串 —— 直接插值会让那行**什么都没有**。"""
    import app.backend.llm as L
    monkeypatch.setattr(L, "_fetch_json", _boom(urllib.error.URLError("")))
    r = asyncio.run(L.LLMStatus.check_ollama())
    msg = str(r.get("message", ""))
    assert msg.strip(), "空 reason 被渲成了一行空白"
    assert "None" not in msg, "把字面量 None 交给界面了：" + msg


def test_monitor记录诊断信息并移除凭证(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend import monitor

    monkeypatch.setattr(monitor, "MONITOR_FILE", tmp_path / "monitor.json")
    monkeypatch.setattr(monitor, "_monitor", None)
    app = FastAPI()
    monitor.register_monitor_routes(app)

    @app.get("/api/fixture-failure")
    async def fixture_failure():
        raise RuntimeError(
            "upstream interrupted https://fixture-user:fixture-pass@example.invalid"
            "?api_key=fixture-query-secret"
        )

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/api/fixture-failure").status_code == 500
        response = client.get("/api/monitor/errors")

    assert response.status_code == 200
    (error,) = response.json()["errors"]
    assert error["type"] == "RuntimeError"
    assert error["context"] == "GET /api/fixture-failure"
    assert "upstream interrupted" in error["message"]
    for secret in ("fixture-user", "fixture-pass", "fixture-query-secret"):
        assert secret not in response.text


def test_那个不存在的按钮名不许再出现():
    """点名版：把这个具体词钉死，防止它从别的分支绕回来。"""
    for rel in ("app/backend/monitor.py", "app/backend/llm.py",
                "app/backend/health.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        body = re.sub(r'"""[\s\S]*?"""', "", src)
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        body = re.sub(r"#[^\n]*", "", body)
        # 剥掉注释后仍出现 ⇒ 它在会被交付给用户的文案里
        assert "重新探测" not in body, (
            "%s 的可执行语句里还有「重新探测」—— 全仓没有这个控件" % rel)
