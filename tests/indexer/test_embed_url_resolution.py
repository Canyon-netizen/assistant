#!/usr/bin/env python3
"""判据：检索侧的 embedding 后端地址必须可配，且默认值不许被顺手改。

## 这次治的病（2026-10-06 实测）

`ollama_url` 原先是构造函数**默认值**，两个真实调用点都不传：

    core/app.py:115        PaperRetriever(db_path=..., embed_model=...)
    app/backend/chat.py:1471  PaperRetriever(db_path=..., embed_model=...)

⇒ 检索永远打 `11434`。而 `11434` 上的 ollama 在本机 Metal 设备
拿不到时会崩（连 4096 字节都分不出来）⇒ `_embed_query` 恒为 None
⇒ `retrieve()` 静默退化成纯 FTS。

⇒ **回填用 `--ollama` 显式传参打通了、库里躺着几万条向量，
而检索侧一次都召不回来**，界面上没有任何降级提示。

这是「能力存在 ≠ 有人在用它」那一族：回填脚本能连上，
检索器连不上，两边各说各话。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import (EMBED_URL_ENV, PaperRetriever,  # noqa: E402
                            resolve_embed_url)


@pytest.fixture
def clean_env():
    old = os.environ.pop(EMBED_URL_ENV, None)
    yield
    if old is None:
        os.environ.pop(EMBED_URL_ENV, None)
    else:
        os.environ[EMBED_URL_ENV] = old


@pytest.fixture()
def 无服务(monkeypatch):
    """假定**本机没有任何嵌入后端在跑**。

    ⚠⚠ 2026-10-07 修：这条判据原先直接调 `resolve_embed_url()`，
    而它内部会**真去探网络** ⇒ 结论取决于「跑测试那一刻 11450 上有没有
    服务」。实测两次相反结果：

        服务活着   → 回退选中 11450 → 本条断言 `== 11434` 会**红**
        服务死了   → 回退不触发      → 本条**绿**

    ⇒ 也就是说它当时测的不是代码，是**机器状态**（本机实测：
    2026-10-07 20:5x 服务活着时红，21:0x 被中止的抓取任务连带杀死后绿）。
    ⇒ 现在把探测打桩成「全不通」，结论只由代码决定。
    """
    import indexer.search as S
    monkeypatch.setattr(S, "_embed_endpoint_alive", lambda url, timeout=1.5: False)
    monkeypatch.setattr(S, "_embed_url_resolved_cache", None, raising=False)


# ─────────────────────────────────────────── resolve_embed_url

def test_默认仍是11434不能被改(clean_env, 无服务):
    """双击 Ollama.app 的装法就在 11434 —— 改默认会让那些环境突然打空。

    变异目标：把 `_DEFAULT_EMBED_URL` 改成 11450 ⇒ 这条要红。
    """
    assert resolve_embed_url() == "http://localhost:11434"
    assert PaperRetriever().ollama_url == "http://localhost:11434"


def test_判据不依赖本机有没有服务(monkeypatch):
    """负控：把探测打桩成「11450 活着」时，结论必须**跟着变**。

    少了它，上一条的绿可能只是「这台机器碰巧没起服务」——
    也就是它压根没在测代码。这条保证桩**真的接进了生产路径**。
    """
    import indexer.search as S
    monkeypatch.setattr(
        S, "_embed_endpoint_alive",
        lambda url, timeout=1.5: url.rstrip("/").endswith(":11450"))
    monkeypatch.setattr(S, "_embed_url_resolved_cache", None, raising=False)
    monkeypatch.delenv(EMBED_URL_ENV, raising=False)
    assert resolve_embed_url() == "http://127.0.0.1:11450", \
        "打桩「11450 活着」却没改变结果 ⇒ 生产路径没用探测函数，判据测不到东西"


def test_环境变量可改地址(clean_env, 无服务):
    """这是本条修复的正面：CPU 那条路终于能对上了。"""
    os.environ[EMBED_URL_ENV] = "http://127.0.0.1:11450"
    assert resolve_embed_url() == "http://127.0.0.1:11450"
    assert PaperRetriever().ollama_url == "http://127.0.0.1:11450"


def test_显式参数压过环境变量(clean_env):
    os.environ[EMBED_URL_ENV] = "http://127.0.0.1:11450"
    assert resolve_embed_url("http://explicit:9/") == "http://explicit:9/"


def test_空串与None都回退默认(clean_env, 无服务):
    """空值不能变成「打空地址」—— 那会让向量腿无声消失。"""
    assert resolve_embed_url("") == "http://localhost:11434"
    assert resolve_embed_url("   ") == "http://localhost:11434"
    assert resolve_embed_url(None) == "http://localhost:11434"


def test_环境变量空值也回退默认(clean_env, 无服务):
    os.environ[EMBED_URL_ENV] = ""
    assert resolve_embed_url() == "http://localhost:11434"


# ─────────────────────── 两个真实调用点不许偷偷写死地址

def _源码(相对路径: str) -> str:
    return (_ROOT / 相对路径).read_text(encoding="utf-8")


def _调用参数(源码: str, 锚点: str) -> str:
    """从锚点起，取**配平括号**内的实参表。

    ⚠⚠ 第一版用 `body.index(")")` 取 —— 而实参里本来就有嵌套括号
    （`db_path=str(db)`），于是截到的是 `str(db)` 的那个 `)`，
    `ollama_url=` 根本没进判定范围 ⇒ **判据全绿而产品是错的**
    （变异台 M3 抓出来的）。这类「用子串切出判定范围」的错误
    与直接漏写等价，且更难看出。
    """
    i = 源码.index(锚点)
    j = 源码.index("(", i)          # 实参表开始
    depth = 0
    for k in range(j, len(源码)):
        if 源码[k] == "(":
            depth += 1
        elif 源码[k] == ")":
            depth -= 1
            if depth == 0:
                return 源码[i:k + 1]
    raise AssertionError("括号没配平：%s" % 锚点)


@pytest.mark.parametrize("rel,锚点", [
    ("core/app.py", "self.retriever = PaperRetriever("),
    ("app/backend/chat.py", "r = PaperRetriever(db_path=str(db)"),
])
def test_真实调用点没有写死ollama_url(rel, 锚点):
    """不许在这两处写死 `ollama_url=...`。

    为什么守这个：地址一旦在这两处被写死，环境变量就**对它们无效**，
    而症状与今天完全一样（回填通了、检索召不回来），
    只不过更难查 —— 因为「有配置项」看起来像已经配过了。
    """
    seg = _调用参数(_源码(rel), 锚点)
    assert "ollama_url" not in seg, \
        "%s 把 ollama_url 写死了，环境变量对它无效：\n%s" % (rel, seg)


def test_调用参数提取_能看见嵌套括号之后的实参():
    """这条守的是判据自己 —— 上面那个假绿就是它没守住。

    变异目标：把 `_调用参数` 退回 `body.index(")")` ⇒ 这条要红。
    """
    src = 'r = PaperRetriever(db_path=str(db), ollama_url="http://h:1/")'
    seg = _调用参数(src, "r = PaperRetriever(db_path=str(db)")
    assert "ollama_url" in seg, \
        "实参表被嵌套括号截断了 ⇒ 写死 ollama_url 也判不出来（假绿）"


def test_判定注释说明了为什么是环境变量():
    """把「为什么不是 config」写进 docstring，下一个改它的人会先读到。"""
    doc = resolve_embed_url.__doc__ or ""
    assert "会成环" in doc, "必须写清为什么不读 FastAPI 配置（循环依赖）"
    assert EMBED_URL_ENV in doc, "必须写出环境变量名，否则没人知道怎么配"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))