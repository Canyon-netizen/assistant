"""前端端到端契约判据必须**同时**能被 node 和 JXA 跑（别让它悄悄腐化）。

## 为什么要有这条

⚠ 本机沙箱里**没有 node**（`node`/`npm`/`npx` 都不存在）⇒ `make test-frontend`
在本机跑不了。而 macOS 自带 **JavaScriptCore**（`osascript -l JavaScript`）
⇒ 前端逻辑仍然可以**真执行**。

⚖ `app/frontend/tests/` 下有几份**断言只有一份**的前端判据 —— node 跑法与
JXA 跑法共用同一份代码：

| 判据文件 | 断言的是什么 | 本机 JXA 跑法 | import 行数 |
|---|---|---|---|
| `papers_hit_e2e.test.mjs` | 真后端响应 → 真前端渲染（②「搜到了什么」的四件套） | `.runtime/jxa_papers_hit_e2e.js` | 2 |
| `view_switch.test.mjs` | 点 📚 文献库 → 面板切过去并渲染（视图切换的行为层） | `.runtime/jxa_view_switch.js` | 2 |
| `proactive_papers_seam.test.mjs` | ③「今天新来了什么」的真后端载荷 → 真前端文案 | `.runtime/jxa_proactive_seam.js` | 2 |
| `helpers/mini-dom.mjs` | **共用的 DOM 桩**（前两个判据都从它取） | 同上（跑法先 eval 它） | 0 |

⚠⚠ **共享的那份 DOM 桩也在这张表里** —— 它是**被 eval** 的（不是被 import 的），
⇒ 它**不许有 `export` / `import`**（JXA 解析即语法错）⇒ 它把东西挂到 `globalThis`。

⚠⚠ **代价**：这两份文件必须避开三样东西，否则 JXA 跑法会**静默失效** ——
本机没有 CI 兜底，没人会在提交前发现「本地跑不了了」：

1. `import.meta`（JXA 解析即**语法错** ⇒ 整个文件 eval 失败）
2. `export`（JXA 解析即语法错）
3. **多行 import**（JXA 跑法只剥**单行** import；多行的那行会留下来 ⇒ 语法错）

⇒ 本守卫盯着这三条，外加「import 行数必须与 JXA 跑法期望的一致」。

## 为什么不把 JXA 跑法也入库

⚠ JXA 跑法带**本机绝对路径**（`/Users/zhourui/...`）与 ObjC 桥接
⇒ 入库就绑死了某台机器。它属于**本机工具**，不进仓；
本守卫只保证「它依赖的那份断言文件一直能跑」。

## ⚠⚠ 这条守卫自己有个坑（已在注释里标出）

「扫全仓的守卫」要问**「被扫集合里有没有我自己」** ——
`test_no_replacement_char.py` 那次栽过（U+FFFD 守卫把自己判红）。
本守卫只扫**指定的那几个 .mjs**，不扫自己 ⇒ 没有这个问题。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: (判据文件名, JXA 跑法期望剥掉的 import 行数, 本机跑法路径)
GUARDED = [
    ("papers_hit_e2e.test.mjs", 2, ".runtime/jxa_papers_hit_e2e.js"),
    ("view_switch.test.mjs", 2, ".runtime/jxa_view_switch.js"),
    ("proactive_papers_seam.test.mjs", 2, ".runtime/jxa_proactive_seam.js"),
    ("helpers/mini-dom.mjs", 0, ".runtime/jxa_view_switch.js"),
]


def _test_path(name: str) -> Path:
    """判据文件都在 `app/frontend/tests/` 下（`helpers/` 是它的子目录）。"""
    return ROOT / "app/frontend/tests" / name


def _src(name: str) -> str:
    return _test_path(name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name,expected_imports,jxa_runner", GUARDED)
def test_契约判据文件在(name: str, expected_imports: int, jxa_runner: str) -> None:
    assert _test_path(name).exists(), "找不到 %s —— 端到端契约判据不见了" % _test_path(name)


def _strip_js_comments(src: str) -> str:
    """去掉 JS 的注释与字符串，**只留代码**。

    ⚠⚠ 为什么必须去注释：这些判据的**文件头注释里就写着 `import.meta`**
      （提醒后来人别用它）⇒ 直接搜全文会**把自己判红** ——
      这正是 CLAUDE.md 里记的「U+FFFD 守卫自指」那个坑的同族：
      **扫描型守卫要问「被扫集合里有没有我自己」。**
    """
    out: list[str] = []
    i = 0
    n = len(src)
    state: str | None = None
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if state is None:
            if c == "/" and nxt == "/":
                state = "line"
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block"
                i += 2
                continue
            if c in "'\"`":
                state = c
                out.append(c)
                i += 1
                continue
            out.append(c)
            i += 1
            continue
        if state == "line":
            if c == "\n":
                state = None
                out.append(c)
            i += 1
            continue
        if state == "block":
            if c == "*" and nxt == "/":
                state = None
                i += 2
                continue
            i += 1
            continue
        # 在字符串里
        if c == "\\":
            out.append(src[i:i + 2])
            i += 2
            continue
        if c == state:
            state = None
        out.append(c)
        i += 1
    return "".join(out)


@pytest.mark.parametrize("name,expected_imports,jxa_runner", GUARDED)
def test_不许用_import_meta(name: str, expected_imports: int, jxa_runner: str) -> None:
    """JXA 解析 `import.meta` 直接语法错 ⇒ 整个文件 eval 失败。"""
    assert "import.meta" not in _strip_js_comments(_src(name)), (
        "%s 的**代码**里出现了 `import.meta` ⇒ "
        "JXA 跑法会**语法错**（本机没有 node，这条路是唯一的前端验证途径）。"
        "路径请用相对仓库根目录的相对路径。" % name)


@pytest.mark.parametrize("name,expected_imports,jxa_runner", GUARDED)
def test_不许用_export(name: str, expected_imports: int, jxa_runner: str) -> None:
    assert not re.search(r"^\s*export\s", _strip_js_comments(_src(name)), re.M), (
        "%s 的**代码**里出现了 `export` ⇒ JXA 跑法会**语法错**。" % name)


@pytest.mark.parametrize("name,expected_imports,jxa_runner", GUARDED)
def test_import_必须全是单行(name: str, expected_imports: int, jxa_runner: str) -> None:
    lines = _strip_js_comments(_src(name)).split("\n")
    multi = [ln for ln in lines
             if re.match(r"^\s*import\s", ln) and not re.match(r"^\s*import\s.+;\s*$", ln)]
    assert not multi, (
        "%s 这几行 import 不是单行（末尾没有 `;`）⇒ JXA 跑法剥不掉 ⇒ 语法错：\n"
        % name
        + "\n".join("  " + m.strip() for m in multi))


@pytest.mark.parametrize("name,expected_imports,jxa_runner", GUARDED)
def test_import_行数与本地JXA跑法期望的一致(
    name: str, expected_imports: int, jxa_runner: str,
) -> None:
    """JXA 跑法里写死了「期望剥掉 N 行 import」。

    ⚠ 改了 import 数量却没改本地跑法 ⇒ 本机那条验证途径**静默失效**
    （它会打印「期望剥掉 N 行」然后退出，但那时你已经没在跑它了）。
    """
    lines = _strip_js_comments(_src(name)).split("\n")
    n = len([ln for ln in lines if re.match(r"^\s*import\s.+;\s*$", ln)])
    assert n == expected_imports, (
        "%s 的 import 行数变成 %d 条了（期望 %d）⇒ 本机 JXA 跑法 "
        "`%s` 里的 EXPECTED 要同步改，"
        "否则本机那条验证途径会失效。" % (name, n, expected_imports, jxa_runner))
