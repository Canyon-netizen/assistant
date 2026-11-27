"""「点侧边栏文献库 → 论文库面板真的切过去」这条链路的**接线**必须完整。

## 为什么要有这条（2026-10-20 实测逼出来的）

上一轮把「点文献库没反应」当成**产品缺陷**查了整整一轮，最后发现：**证据链本身是工具造成的假象**
（内置 Browser 里同时开着多个指向同一 URL 的标签页，`click` 与 `query` 落在不同标签页上；
而 `cycleTheme()` 写的是跨标签页共享的 `localStorage`，所以「主题变了」也证明不了点击生效）。

⇒ 教训：**界面行为不能靠「我在浏览器里点了一下」下结论**，必须有可复现的判据。
⇒ 这条判据就是那个「可复现」的最小版本：**把链路上每个静态可验的环节钉死**，
哪一环被改坏（哪怕是同事的未提交改动），第 N 条立刻红。

## 钉的是哪些环节

    index.html  #act-papers[onclick="Papers.openPanel()"]
        └→ papers.js  openPanel()  ── 先切视图 ──→ chat.js  window.setActivity('papers')
                     └─ 后渲染 ─────→ papers.js  renderPapersPanel()
        chat.js  Chat.setActivity('papers')
        └→ 摘掉 [data-view-panel="papers"] 的 hidden、藏起其余面板

## 边界（写在前面，别让它悄悄变成别的意思）

- **这是接线判据，不是行为判据。** 它证明「每一环都存在且指对了地方」，
  **不**证明「浏览器里点一下面板会亮」—— 那一层要靠真浏览器或 node 判据
  （`app/frontend/tests/view_switch.test.mjs`，⚠ 本机**没有 node**，跑不了）。
- 所以本条**不**能替「界面是不是坏的」下结论，只能保证「没被改坏」。

## 五条判据（每条都指名它盯的环节）

1. **入口存在**：index.html 里有 `id="act-papers"` 的按钮，且它的 `onclick`
   是 `Papers.openPanel()`。
   ⚠ **不能**是裸 `setActivity('papers')` —— 裸 setActivity 只切视图、**不加载数据**，
   那正是「面板切过去了但列表空」的旧坑。
2. **顺序**：papers.js 的 `openPanel()` 里，切视图必须在 `renderPapersPanel()` **之前**。
3. **全局路由**：chat.js 顶层必须挂 `window.setActivity`，且它把单参形式
   （`setActivity('papers')`）兼容成 `Chat.setActivity('papers')`。
4. **摘 hidden**：chat.js 的 `Chat.setActivity` 必须按 `[data-view-panel="<name>"]`
   找目标并 **摘掉** `hidden`（还必须先给其它面板加上）。
5. **面板存在且唯一**：index.html 里 `data-view-panel="papers"` 恰好一个，
   且它出生时带 `hidden`（否则第 4 条是空转）。

## ⚠ 为什么要第 5 条（一条判据的「前提」也得钉）

第 4 条要在 `[data-view-panel="papers"]` 真的存在时才有意义。
若哪天有人把面板 id 改了、属性也改了，第 4 条会因为「找不到目标」而**空过**
（它只检查源码里有没有那几行，不检查 DOM）。
⇒ 第 5 条把「面板唯一 + 出生带 hidden」钉住，第 4 条才不是恒绿。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: 允许变异台把判据指向**一份副本**（`RA_FRONT_ROOT`），从而在不改真文件的前提下
#: 证明「判据变红」。平时不设这个变量 ⇒ 读的就是仓库里的真文件。
FRONT = Path(os.environ.get("RA_FRONT_ROOT") or (ROOT / "app" / "frontend"))
INDEX_HTML = FRONT / "index.html"
CHAT_JS = FRONT / "js" / "chat.js"
PAPERS_JS = FRONT / "js" / "papers.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _function_body(src: str, header: str) -> str:
    """取 `header` 那个函数的**源码本体**（从大括号开始配平）。

    为什么不用正则去「猜」函数体：正则会跨过嵌套的 `{}`，
    判据就会盯到别的分支上 —— 那种判据一旦上游改排版就变红，
    而红的原因跟被测行为无关。
    """
    idx = src.find(header)
    assert idx != -1, f"源码里找不到 {header!r}"
    start = src.find("{", idx)
    assert start != -1, f"{header!r} 后面没有大括号"
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start + 1 : i]
    raise AssertionError(f"{header!r} 的大括号没配平")


# ── 1. 入口 ─────────────────────────────────────────────────────────────
def test_entry_button_calls_papers_open_panel() -> None:
    html = _read(INDEX_HTML)
    m = re.search(r'<button[^>]*\bid="act-papers"[^>]*>', html)
    assert m, "index.html 里没有 id=act-papers 的侧边栏按钮"
    tag = m.group(0)
    assert "onclick=" in tag, f"#act-papers 没有 onclick：{tag}"
    onclick = re.search(r'onclick="([^"]*)"', tag).group(1)
    assert "Papers.openPanel()" in onclick, (
        f"#act-papers 的 onclick 必须是 Papers.openPanel()，实际是 {onclick!r}。"
        "裸 setActivity('papers') 只会切视图、不加载数据 ⇒ 面板会空着"
    )


# ── 2. 顺序：先切视图、后渲染 ────────────────────────────────────────────
def test_open_panel_switches_view_before_rendering() -> None:
    body = _function_body(_read(PAPERS_JS), "function openPanel()")
    i_switch = body.find("setActivity('papers')")
    i_render = body.find("renderPapersPanel()")
    assert i_switch != -1, "papers.js 的 openPanel() 里没有 setActivity('papers')"
    assert i_render != -1, "papers.js 的 openPanel() 里没有 renderPapersPanel()"
    assert i_switch < i_render, (
        "openPanel() 必须先切视图再渲染：反过来的话，面板会先显示空壳、"
        "再被数据重画，中间那一帧用户看到的是空列表"
    )


# ── 3. 全局路由 ─────────────────────────────────────────────────────────
def test_global_set_activity_is_exported_and_handles_single_arg() -> None:
    src = _read(CHAT_JS)
    assert "window.setActivity = setActivity;" in src, (
        "chat.js 没有把 setActivity 挂到 window 上 ⇒ 别的文件"
        "（papers.js 的 openPanel）调不到它"
    )
    wrapper = _function_body(src, "function setActivity(btn, name)")
    assert "Chat.setActivity" in wrapper, (
        f"顶层包装函数没有转发给 Chat.setActivity：{wrapper[:200]!r}"
    )
    assert re.search(r"typeof\s+btn\s*===\s*'string'", wrapper), (
        "顶层包装函数没有兼容单参形式 setActivity('papers') ⇒ "
        "papers.js 那种调用会把 name 传成 undefined"
    )


# ── 4. 摘 hidden ────────────────────────────────────────────────────────
def test_chat_set_activity_unhides_the_target_panel() -> None:
    body = _function_body(_read(CHAT_JS), "function setActivity(name)")
    assert 'data-view-panel="${name}"' in body, (
        "Chat.setActivity 必须按 [data-view-panel=\"<name>\"] 找目标面板"
    )
    assert "target.classList.remove('hidden')" in body, (
        "Chat.setActivity 没有摘掉目标面板的 hidden ⇒ 点了也看不见"
    )
    assert re.search(r"qsa\('\[data-view-panel\]'\).*classList\.add\('hidden'\)", body), (
        "Chat.setActivity 没有把其它面板藏起来 ⇒ 会出现两个面板同时可见"
    )


# ── 5. 面板存在且唯一（判据 4 的前提）────────────────────────────────────
def test_papers_panel_exists_exactly_once_and_starts_hidden() -> None:
    html = _read(INDEX_HTML)
    hits = re.findall(r'<[^>]*data-view-panel="papers"[^>]*>', html)
    assert len(hits) == 1, (
        f"index.html 里 data-view-panel=\"papers\" 应当恰好一个，实际 {len(hits)} 个：{hits}"
    )
    assert "hidden" in hits[0].split(">")[0], (
        f"论文库面板出生时必须带 hidden（否则「切不过去」检测不出来）：{hits[0]}"
    )
