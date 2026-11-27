"""守卫：中→英桥接的改写必须**可追溯**（项目规则第 2 条）。

## 要害在哪

`skills/tests/test_arxiv_zh_bridge.py:15` 把这条写成了规则：
「**改写必须可追溯**。命中的 paper 要带 query_used / query_rewritten_from」，
联网检索那条路照做了。

本地库这条路一度**算出来就扔**：`library.py` 写的是

    fq, _zh_note = _fts_query_bridged(...)

下划线开头 = 从此没人用它。后果是具体的：用户搜「注意力机制」，
命中从 5 篇变成 38 篇，界面零解释地看上去像库有问题。
而它和 `match` 字段是**同一类义务** —— 都在说「我们悄悄替你做了一件事」。

## 这组用例钉三件事

1. 后端两个端点都回传 `zh_bridge`（`/search` 用空串、`/api/papers` 用 None，
   各有各的既有约定，但**键必须恒在**，调用方不用「键不存在」去推断）
2. 降级信封里也有这个键（否则一进降级分支，前端就开始猜）
3. 前端把它显示出来，且用本文件的 `esc()` 而不是 `window.escapeHtml`
   （`papers.js:147` 明确警告过同名覆盖事故）
"""
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REAL_DB = Path(os.environ.get("ASSISTANT_TEST_REAL_PAPERS_DB", str(ROOT / "memory_store" / "papers.db")))
LIBRARY = (ROOT / "app/backend/library.py").read_text(encoding="utf-8")
SERVER = (ROOT / "app/backend/server.py").read_text(encoding="utf-8")
PAPERS_JS = (ROOT / "app/frontend/js/papers.js").read_text(encoding="utf-8")
PAPERS_CSS = (ROOT / "app/frontend/css/papers.css").read_text(encoding="utf-8")


# ── 1. 桥接说明不再被下划线吃掉 ──────────────────────────────────

def test_library_不再把桥接说明丢掉():
    # ⚠ 只扫**代码行**，不扫注释/文档串。
    #   本文件自己的说明里就写着那个下划线写法的字面量，全文搜会
    #   把自己判红 —— 断言范围必须正好等于它声称的范围。
    code = "\n".join(ln for ln in LIBRARY.splitlines()
                     if not ln.lstrip().startswith("#"))
    assert re.search(r"fq,\s*_zh_note\s*=", code) is None, \
        "又写回了带下划线的取法 —— 算出来就扔，没人看得见"
    assert re.search(r"fq,\s*zh_note\s*=\s*_fts_query_bridged", code), \
        "library.py 不再接收桥接说明"


def test_server_也回传桥接说明():
    """`/search` 是聊天侧真正的检索入口，面板那条路不够。"""
    assert "zh_bridge" in SERVER, "/search 响应里没有 zh_bridge"
    assert re.search(r'"zh_bridge":\s*zh_bridge', SERVER), \
        "/search 响应体里没把 zh_bridge 带出去"
    assert "_bridge_note" in SERVER, "/search 没有去问「这次改写了哪些词」"


# ── 2. 键恒在：正常路径与降级路径都要有 ──────────────────────────

def test_列表响应带_zh_bridge():
    assert '"zh_bridge": zh_bridge' in LIBRARY, \
        "GET /api/papers 的响应体里没有 zh_bridge"


def test_降级信封也带_zh_bridge():
    """一进降级分支前端就开始猜「没这个键 = 没桥接」—— 那也是猜。"""
    degraded = [ln for ln in LIBRARY.splitlines() if "match=None" in ln]
    assert degraded, "找不到降级信封的构造点"
    for ln in degraded:
        assert "zh_bridge=None" in ln, \
            "降级信封少了 zh_bridge 键：%s" % ln.strip()[:70]


# ── 3. 前端真的显示出来了 ────────────────────────────────────────

def _bridge_render_block() -> str:
    """取「渲染 zh_bridge」那一小段代码。

    不能用 `split("lib.zh_bridge")[1]`：第一个出现就在 `if (...)` 里，
    切完 `if` 已经在窗口左边；而 `esc(lib.zh_bridge)` 又被换行拆开，
    连不上。两次都让我误判成「前端没写」。
    """
    i = PAPERS_JS.find("if (lib.zh_bridge)")
    assert i >= 0, "面板没有读 zh_bridge 的分支"
    return PAPERS_JS[i:i + 600]


def test_前端渲染_zh_bridge():
    assert "已按英文检索" in PAPERS_JS, "面板没有把「按英文检索过」告诉用户"


def test_前端用本文件的_esc_而不是_window_escapeHtml():
    """papers.js:147 自己写着「不碰 window.escapeHtml（避免同名覆盖事故）」。

    这条看着像吹毛求疵：写错名字在浏览器里是 ReferenceError，
    整段渲染函数直接抛，面板从这一刻起全白。
    """
    seg = _bridge_render_block()
    assert "escapeHtml(" not in seg, \
        "这里用了不存在的 escapeHtml —— papers.js 里的转义函数叫 esc()"
    # 换行会把这个调用拆开，所以按「esc( 后面跟着 lib.zh_bridge」来匹配
    assert re.search(r"esc\(\s*lib\.zh_bridge\s*\)", seg), \
        "桥接说明没走 HTML 转义就拼进 innerHTML"


def test_样式存在():
    # ⚠ 必须带 `{` 收尾。只查子串的话，把选择器改成
    #   `.papers-zh-bridge-removed` 照样能通过 —— 那是子串包含，
    #   不是「样式在」。实测踩过：这样写的断言被变异体活了下来。
    assert re.search(r"\.papers-zh-bridge\s*\{", PAPERS_CSS), \
        "papers.css 里没有 .papers-zh-bridge 的规则块"


def test_没有桥接时不显示():
    """**真值判断必须是 `lib.zh_bridge` 本身**，空值什么都不渲染。

    否则每个英文查询都会挂一条「已按英文检索」。

    这一条同时守住「守卫是真的」：把 `if (lib.zh_bridge)` 换成
    `if (false)`（整段永不执行）或 `if (typeof ... !== 'undefined')`
    （空串也算真）都必须变红。
    """
    seg = _bridge_render_block()
    assert re.match(r"if\s*\(\s*lib\.zh_bridge\s*\)", seg), \
        "真值判断被换成了别的东西 —— 空桥接说明会上屏，或这段根本不执行"
    assert "esc(lib.zh_bridge)" in seg or re.search(
            r"esc\(\s*lib\.zh_bridge\s*\)", seg), \
        "这一段里没有把 lib.zh_bridge 渲染出来"


# ── 4. 端到端：真起后端，字段真的出现在响应里 ─────────────────────

def _list_papers_real_db(q):
    """打生产路由函数，但把库显式指到**真库**。

    根 conftest.py 把 `ASSISTANT_DATA_DIR` 指到沙箱目录（这正是 b2bfe77
    那一笔的目的），所以默认路径下 `db_path()` 指向空沙箱 →
    `total` 恒为 0。这里显式覆盖，和 tests/indexer 里那几条真库用例同一手法。
    """
    import app.backend.library as lib
    real = REAL_DB
    orig = lib.db_path
    lib.db_path = lambda: real
    try:
        r = lib.list_papers(q=q, limit=3)
    finally:
        lib.db_path = orig
    if hasattr(r, "body"):                       # JSONResponse 分支
        r = json.loads(bytes(r.body).decode("utf-8"))
    return r


@pytest.mark.skipif(
    not REAL_DB.exists(),
    reason="需要 memory_store/papers.db")
def test_端到端_面板响应真的带桥接说明():
    """层级说明：这一条验「路由把字段带出来了」；
    「用户看得到」由上面第 3 组的前端用例守住。"""
    r = _list_papers_real_db("注意力机制")
    assert "zh_bridge" in r, "响应体里没有 zh_bridge 键"
    assert r["zh_bridge"] == "注意力机制", \
        "中文术语查询没报出桥接说明，实际 %r" % r.get("zh_bridge")
    assert r["total"] > 5, \
        "真库上「注意力机制」只命中 %s 篇，桥接看起来没生效" % r["total"]


@pytest.mark.skipif(
    not REAL_DB.exists(),
    reason="需要 memory_store/papers.db")
def test_端到端_英文查询不报桥接():
    r = _list_papers_real_db("attention mechanism")
    assert "zh_bridge" in r
    assert not r["zh_bridge"], "英文查询不该报桥接，实际 %r" % r["zh_bridge"]


@pytest.mark.skipif(
    not REAL_DB.exists(),
    reason="需要 memory_store/papers.db")
def test_端到端_查不到术语的中文不报桥接():
    """「量子拓扑场论」不在词表里 ⇒ 不该出现「已按英文检索」。

    这条挡的是最恶心的那种误报：界面对着一个根本没桥接的查询
    宣称「已按英文检索」。
    """
    r = _list_papers_real_db("量子拓扑场论")
    assert "zh_bridge" in r
    assert not r["zh_bridge"], \
        "没命中任何术语却报了桥接，实际 %r" % r["zh_bridge"]
