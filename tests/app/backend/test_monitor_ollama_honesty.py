"""ollama 的**健康检查**不许把「探测失败」写成「未运行」。

## 背景（2026-10-03，父会话源码核实）

`app/installer/ollama.py::check_status()` 的 `installed=True, running=False`
有**两种**成因，字段上分不开，只能靠 `error`：

    · daemon 真的没起                 → 处方是 `ollama serve`（对的）
    · `ollama --version` 超时/二进制坏  → 处方完全不是重启（照做只会越错越乱）

`check_status` 在 `ollama --version` 失败时置 `st.error` 后**直接 return**
（`ollama.py:103-105`），此时正是 `installed=True, running=False`。

`app/backend/monitor.py` 的 `health()` 原来**丢掉 `st.error`**，
于是「探不了」被写成「未运行」——
与 `app/frontend/js/model-manager.js` 是同一个错（那边已修，这是第二个消费端）。

## 判据钉的是什么

**不是**「ollama 必须能跑」（那取决于用户装没装，本机也没装）。
钉的是**信息不许被抹掉**：

1. 有 `error` 时 `detail` 必须带上它，且**不能**是一句「未运行」
2. 没有 `error` 但 `installed and not running` ⇒ 仍然是「未运行」（好分支别被治没）
3. `version` / `models` 齐全时仍然照旧渲染

## 为什么抽成纯函数
这段判定内联在 `Monitor.health()` 里，而它的错误恰恰**看起来对**：
`ok=False` 无论如何都成立，只有 `detail` 在撒谎 ⇒ 内联时判据只能去
正则匹配源码，测不到「那句话到底说的是不是真话」。
⇒ 抽成模块级 `_ollama_check(st)`，判据直接喂 `check_status` 的真实形状。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

# 本文件在 tests/app/backend/ 下，仓库根是 parents[3]。
# ⚠ 原先写的是 parents[4] —— 那是仓库根的**上一级**（/Users/zhourui/code），
# 之所以没炸是因为根 conftest.py 早就把真根塞进 sys.path 了，
# 也就是说这条 import 一直靠别人兜着。被
# tests/repo_hygiene/test_syspath_insert_depth.py 当场抓出来的。
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.backend.monitor import _ollama_check  # noqa: E402


@dataclass
class FakeStatus:
    """`app.installer.ollama.OllamaStatus` 的形状（只列用得到的字段）。"""

    installed: bool
    running: bool
    version: Optional[str] = None
    models: List[str] = field(default_factory=list)
    error: Optional[str] = None
    install_hint: Optional[str] = None


# ── ① 探测失败：不许说「未运行」 ──────────────────────────────────

def test_探测失败必须把后端的理由原样报出来():
    st = FakeStatus(installed=True, running=False,
                    error="ollama --version 失败: Command 'ollama' timed out after 10s")
    r = _ollama_check(st)
    assert r["ok"] is False
    assert "探测失败" in r["detail"], r["detail"]
    assert "timed out" in r["detail"], f"后端给的理由被抹掉了：{r['detail']}"
    assert "未运行" not in r["detail"], (
        f"把「探不了」说成「没跑」：{r['detail']} —— "
        "照着它去跑 ollama serve，对一个坏二进制毫无帮助")


def test_探测失败时不许假装有版本号():
    st = FakeStatus(installed=True, running=False, error="ollama list 失败: 段错误")
    r = _ollama_check(st)
    assert not r["detail"].startswith("v"), r["detail"]


# ── ② 好分支不许被一起治没 ────────────────────────────────────────

def test_真_未运行_仍然是未运行():
    st = FakeStatus(installed=True, running=False)
    r = _ollama_check(st)
    assert r["ok"] is False
    assert r["detail"] == "未运行", r["detail"]


def test_未安装_仍然是未安装():
    r = _ollama_check(FakeStatus(installed=False, running=False))
    assert r["ok"] is False
    assert r["detail"] == "未安装", r["detail"]


def test_运行中_仍然报版本号且判定为健康():
    r = _ollama_check(FakeStatus(installed=True, running=True, version="0.5.1"))
    assert r["ok"] is True
    assert r["detail"] == "v0.5.1", r["detail"]


# ── ③ 边界：字段缺失不许崩、不许说谎 ──────────────────────────────

def test_字段全缺也不许崩_老版本或形状异常():
    for st in [object(), FakeStatus(installed=False, running=False)]:
        r = _ollama_check(st)
        assert r["ok"] is False
        assert r["detail"] == "未安装", r["detail"]


def test_error_为空字符串_按没有错误处理():
    """`error=""` 是「没有错误」，不是「错误是空」——
       否则会报成「探测失败：」，比原来的「未运行」更让人困惑。"""
    r = _ollama_check(FakeStatus(installed=True, running=False, error=""))
    assert r["detail"] == "未运行", r["detail"]
