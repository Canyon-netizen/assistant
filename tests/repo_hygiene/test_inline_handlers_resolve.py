"""**inline handler 指向的函数必须真实可达** —— 「点了没反应」的第一道静态门。

## 为什么要有这条（2026-10-20 实测发现）

上一轮「面板卡片在真浏览器里点不出来」追了两小时，最后查清是**工具假象**
（内置 Browser 工具的 `click` 根本不派发事件）⇒ 真浏览器那一步至今没人验过。
⚠⚠ 而**不用浏览器就能判死**一类缺陷：inline handler 调的函数**根本不存在**。

本守卫上线时**当场测出 5 处死 handler**（不是假设），其中一处**当天已修**：

| 位置 | 调用的名字 | 状态 |
|---|---|---|
| `index.html:710` | `toggleCcfOnly()` | ✅ **已修**（本轮）。函数只作为 `Chat` 的**成员**存在（`chat.js:4840`），**不是全局** ⇒ inline handler 找的是全局名字 ⇒ 点一下必抛 `ReferenceError`。这个按钮在**聊天输入框**上（`research-shell.js:108` 会把它搬进侧栏），**是用户能看见的按钮** ——「🏅 只看A」过滤对用户完全不可用。修法：照 `chat.js` 末尾那套 `window.X = X` 的模式把顶层 wrapper 挂成全局。 |
| `components/profile-manager.html` | `showCreateProfile()` / `createProfile()` / `hideCreateProfile()` / `closeProfileManager()` | ⛔ 登记在 `KNOWN_DEAD_HANDLERS` 里。只定义在 `profile-manager.js`，而那个文件**没有任何页面加载**（已登记在 `test_frontend_files_are_loaded.py::EXPECTED_UNLOADED`），且该组件壳**一个 `<script>` 标签都没有** ⇒ 壳被 `assembler.js:49` 挂进 DOM，逻辑却永不加载。⚠ 该弹层 `.pm-bg` 默认 `display:none`，唯一开启者本身就是死函数 ⇒ **今天用户点不到**（潜在，不是可见故障）。处置待产品拍板。 |

## 这条守卫钉什么

1. 每个 inline handler 调用的**应用函数**必须**全局可达**：
   要么是某个**被页面加载**的 JS 文件（或 HTML inline script）里的全局名，
   要么是某个全局对象的成员。
2. 已知的例外必须**登记在册**（`KNOWN_DEAD_HANDLERS`）——
   ⛔ 删登记 = 把「没交付」藏起来，**不许**。
3. 登记不许删空、每条要写清理由。
4. **负控**：检测器必须真的扫到了 handler，而且必须能把
   「已加载的文件」与「未加载的文件」分开 —— 否则路径写错时它会**恒绿**。

## 口径要说清（别把它当浏览器）

⚠ 本守卫是**静态可达性**，不是「点下去有反应」：
- 它管的是「函数存不存在、能不能被 inline handler 找到」；
- 它**不管**函数内部逻辑对不对，也不管事件有没有绑上。
⚠ 覆盖面：**静态 HTML**（`app/frontend/**/*.html`）。
⛔ **不覆盖** JS 里用模板串生成的 handler（含 `${}` 插值与注释里的示例，
静态不可靠 ⇒ 宁可不判，也不误判）。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONT = ROOT / "app" / "frontend"
JS = FRONT / "js"

#: inline handler 属性。
HANDLER_ATTR = re.compile(
    r'\bon(?:click|change|keydown|keyup|input|submit|focus|blur)\s*=\s*"([^"]*)"'
    r"|\bon(?:click|change|keydown|keyup|input|submit|focus|blur)\s*=\s*'([^']*)'")

#: 全局对象的别名（`global.` 也要算 —— `papers.js` 用的是它）。
GLOBAL_ALIAS = r"(?:window|globalThis|global|self)"

#: 平台内建 / DOM 接收者 —— 它们不是「应用函数」，不参与判死。
PLATFORM_NAMES = {
    "event", "this", "window", "document", "location", "navigator", "history",
    "console", "arguments", "globalThis", "global", "self",
    "JSON", "Math", "Object", "Array", "String", "Number", "Boolean", "Date",
    "RegExp", "Promise", "Set", "Map", "parseInt", "parseFloat", "isNaN",
    "setTimeout", "clearTimeout", "setInterval", "clearInterval",
    "requestAnimationFrame", "fetch", "encodeURIComponent", "decodeURIComponent",
    "alert", "confirm", "prompt",
}

#: JS 关键字（`if (`、`for (` 之类不是函数调用）。
KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "typeof", "function",
    "else", "do", "new", "void", "delete", "await", "yield", "case", "in", "of",
}

#: 已登记的死 handler —— 登记式（照 `test_md_links.py` 的 `KNOWN_MISSING` 先例）。
#:
#: ⚠⚠ **每条都要写清「为什么修不了 / 谁来修」**——
#:   只列名字不写理由，登记就变成「大家都知道但没人管」的目录。
KNOWN_DEAD_HANDLERS: dict[str, str] = {
    "profile-manager.html:showCreateProfile": (
        "profile-manager.js 没有被任何页面加载（已登记在 "
        "test_frontend_files_are_loaded.py::EXPECTED_UNLOADED）；"
        "组件壳被 assembler.js:49 挂进 DOM 却没有 <script> 标签。"
        "该弹层 .pm-bg 默认 display:none，唯一开启者就是这个死函数 ⇒ "
        "**今天用户点不到**（潜在，不是可见故障）。"
        "处置待产品拍板：接进页面，还是删掉这个组件壳。"
    ),
    "profile-manager.html:createProfile": (
        "同上：只在 profile-manager.js 里定义，而那个文件没被加载。"
        "今天不可达（弹层默认隐藏）。处置同上。"
    ),
    "profile-manager.html:hideCreateProfile": (
        "同上：只在 profile-manager.js 里定义，而那个文件没被加载。"
        "今天不可达（弹层默认隐藏）。处置同上。"
    ),
    "profile-manager.html:closeProfileManager": (
        "同上：只在 profile-manager.js 里定义，而那个文件没被加载。"
        "今天不可达（弹层默认隐藏）。处置同上。"
    ),
}

#: 负控用的对照：**确实**没被任何页面加载的文件（口径同
#: `test_frontend_files_are_loaded.py`）—— 拿它验「检测器能把已加载/未加载分开」。
CONTROL_UNLOADED_JS = "multi_window.js"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def _html_files() -> list[Path]:
    return sorted(FRONT.rglob("*.html"))


def _html_blob() -> str:
    return "\n".join(_read(h) for h in _html_files())


def _loaded_js_names() -> set[str]:
    """被某个 HTML 引用过的 js 文件名（口径同 `test_frontend_files_are_loaded.py`）。"""
    blob = _html_blob()
    return {f.name for f in sorted(JS.glob("*.js")) if f.name in blob}


def _js_global_names(src: str) -> set[str]:
    """一个 JS 文件暴露的**全局名**。

    ⚠ 只认两种：
      ① 显式挂到全局对象上的（`window.X =` / `global.X =` / `globalThis.X =` / `self.X =`）
      ② **列 0** 的顶层声明（`function X(` / `var|let|const X =`）
    ⛔ 写在对象字面量里的（`const Chat = { toggleCcfOnly() {} }`）**不是**全局 ——
       这正是本守卫要抓的那类漏。
    """
    names = set()
    names |= set(re.findall(GLOBAL_ALIAS + r"\.([A-Za-z_$][\w$]*)\s*=", src))
    names |= set(re.findall(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", src, re.M))
    names |= set(re.findall(r"^(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=", src, re.M))
    return names


def _html_global_names(src: str) -> set[str]:
    """HTML 里的 inline `<script>` 定义的全局名（缩进不限）。"""
    names = set()
    names |= set(re.findall(GLOBAL_ALIAS + r"\.([A-Za-z_$][\w$]*)\s*=", src))
    names |= set(re.findall(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", src))
    names |= set(re.findall(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=", src))
    return names


def _called_names(expr: str) -> tuple[list[str], list[tuple[str, str]]]:
    """从 handler 表达式里取出「被调用的裸函数名」与「被调用的成员」。

    ⚠ 只取**紧跟 `(`** 的标识符 —— `typeof x === 'function'` 里的 `x` 不是调用。
    """
    bare: list[str] = []
    members: list[tuple[str, str]] = []
    for m in re.finditer(r"([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*\(", expr):
        path = m.group(1)
        parts = path.split(".")
        if parts[0] in KEYWORDS or parts[0] in PLATFORM_NAMES:
            continue
        if len(parts) == 1:
            bare.append(parts[0])
        elif len(parts) == 2:
            if parts[0] in PLATFORM_NAMES:
                continue
            members.append((parts[0], parts[1]))
    return bare, members


def _reachable_bare(name: str, js_globals: dict[str, set[str]],
                    html_globals: set[str], loaded: set[str]) -> bool:
    """这个**裸名**能不能被 inline handler 找到。

    规则：它必须是某个**被页面加载**的 JS 文件里的全局名，
    或某个 HTML inline script 里的全局名。
    """
    owners = [fn for fn, names in js_globals.items() if name in names]
    if name in html_globals:
        owners.append("<html inline>")
    if not owners:
        return False
    return any(o == "<html inline>" or o in loaded for o in owners)


def _measured_dead() -> dict[str, str]:
    """实测：哪些 inline handler 调用的函数**不可达**。

    返回 `{位置: 目标}`（位置形如 `文件名:函数名`）。
    """
    loaded = _loaded_js_names()
    js_globals: dict[str, set[str]] = {}
    js_sources: dict[str, str] = {}
    for f in sorted(JS.glob("*.js")):
        src = _read(f)
        js_sources[f.name] = src
        js_globals[f.name] = _js_global_names(src)

    html_globals: set[str] = set()
    html_sources: dict[str, str] = {}
    for h in _html_files():
        src = _read(h)
        html_sources[h.name] = src
        html_globals |= _html_global_names(src)

    def global_owners(name: str) -> list[str]:
        owners = [fn for fn, names in js_globals.items() if name in names]
        if name in html_globals:
            owners.append("<html inline>")
        return owners

    dead: dict[str, str] = {}
    for h in _html_files():
        src = html_sources[h.name]
        for m in HANDLER_ATTR.finditer(src):
            expr = m.group(1) or m.group(2) or ""
            bare, members = _called_names(expr)

            for name in bare:
                if not _reachable_bare(name, js_globals, html_globals, loaded):
                    dead[f"{h.name}:{name}"] = name

            for obj, meth in members:
                owners = global_owners(obj)
                if not owners:
                    dead[f"{h.name}:{obj}.{meth}"] = f"{obj}.{meth}"
                    continue
                # 成员必须能在**定义该对象的那份文件**里找到
                found = False
                for o in owners:
                    if o == "<html inline>":
                        if re.search(r"(?<![\w$])" + re.escape(meth) + r"(?![\w$])",
                                     "\n".join(html_sources.values())):
                            found = True
                    else:
                        if re.search(r"(?<![\w$])" + re.escape(meth) + r"(?![\w$])",
                                     js_sources.get(o, "")):
                            found = True
                if not found:
                    dead[f"{h.name}:{obj}.{meth}"] = f"{obj}.{meth}"
    return dead


def test_inline_handler_指向的函数必须可达():
    dead = _measured_dead()
    new = sorted(set(dead) - set(KNOWN_DEAD_HANDLERS))
    assert not new, (
        "这些 inline handler 调用的函数**全局不可达** ⇒ 点下去必然抛 "
        "ReferenceError（界面表现为「点了没反应」）：\n"
        + "\n".join("  - %s（调用 %s）" % (k, dead[k]) for k in new)
        + "\n  修法二选一：把函数挂到全局（照 chat.js 末尾 `window.X = X` 那一段），"
          "或者把 handler 改成 `对象.方法()`。"
    )


def test_登记的死handler集合与实测一致():
    dead = _measured_dead()
    assert set(dead) == set(KNOWN_DEAD_HANDLERS), (
        "登记的死 handler 集合与实测不一致。\n"
        "  新出现: %s\n"
        "  不见了: %s\n"
        "  「不见了」= 有人把它修好了 ⇒ 请把登记删掉并在本文件里写一句为什么。"
        % (sorted(set(dead) - set(KNOWN_DEAD_HANDLERS)),
           sorted(set(KNOWN_DEAD_HANDLERS) - set(dead))))


def test_登记不许被删空():
    assert len(KNOWN_DEAD_HANDLERS) >= 1, (
        "KNOWN_DEAD_HANDLERS 被清空了 ⇒ 这条守卫会**恒绿**："
        "以后新增死 handler 谁都拦不住。"
    )


def test_每条登记都要写清理由():
    missing = sorted(k for k, v in KNOWN_DEAD_HANDLERS.items() if not (v or "").strip())
    assert not missing, "这些登记没有写理由：%s" % missing


def test_负控_检测器必须真的扫到了handler():
    exprs = 0
    for h in _html_files():
        for m in HANDLER_ATTR.finditer(_read(h)):
            exprs += 1
    assert exprs >= 40, (
        "只扫到 %d 个 inline handler —— 路径写错或正则坏了，"
        "上面几条会**恒绿**。" % exprs)


def test_负控_检测器必须能分清已加载与未加载():
    """拿一个**确实没被加载**的文件做对照。

    `multi_window.js` 没有被任何页面加载（已登记在
    `test_frontend_files_are_loaded.py::EXPECTED_UNLOADED`）⇒
    它里面定义的全局名必须被判成「**不可达**」；
    而 `chat.js`（已加载）里的全局名必须被判成「**可达**」。

    ⚠ 少了这条，上面几条会**恒绿**：路径写错 / 加载口径写错时，
    「不可达」会变成「全都可达」，而那时没有任何东西会红。
    """
    loaded = _loaded_js_names()
    assert CONTROL_UNLOADED_JS not in loaded, (
        "%s 现在被加载了 ⇒ 这条负控失效，换一个对照文件" % CONTROL_UNLOADED_JS)

    js_globals = {f.name: _js_global_names(_read(f)) for f in sorted(JS.glob("*.js"))}
    html_globals: set[str] = set()
    for h in _html_files():
        html_globals |= _html_global_names(_read(h))

    # ① 已加载文件里的全局名 ⇒ 可达
    control_loaded = "chat.js"
    assert control_loaded in loaded, "%s 没被加载，对照失效" % control_loaded
    loaded_names = js_globals[control_loaded]
    assert "setActivity" in loaded_names, "chat.js 里没解析出 setActivity —— 解析口径坏了"
    assert _reachable_bare("setActivity", js_globals, html_globals, loaded), (
        "已加载文件里的全局名被判成不可达 —— 加载口径坏了")

    # ② 未加载文件里的全局名 ⇒ 不可达
    unloaded_names = js_globals[CONTROL_UNLOADED_JS]
    assert unloaded_names, (
        "%s 里一个全局名都没解析出来 —— 解析口径坏了" % CONTROL_UNLOADED_JS)
    for name in sorted(unloaded_names):
        assert not _reachable_bare(name, js_globals, html_globals, loaded), (
            "%s 没被任何页面加载，它定义的 %s 却被判成可达 —— "
            "『已加载/未加载』这条分界线失效了" % (CONTROL_UNLOADED_JS, name))
