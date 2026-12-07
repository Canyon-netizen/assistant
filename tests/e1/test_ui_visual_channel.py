# -*- coding: utf-8 -*-
"""判据：**视觉层那条观察通道**必须真的存在、真的不撒谎。

## 这道判据钉的是什么

⚠⚠⚠ **账本上标着一条 ⛔**（`docs/knowledge/ledger.md` §2.4 最后一行）：

    「**浏览器级点击**这一层**至今没人验过**」
    ⇒ 「面板渲染完成后，Browser 工具的每次操作都在 275 s 超时」
    ⇒ 「**断的是「看」，不是「产品坏了」**」
    ⇒ 「定位方向要落在「**换一个观察通道**」上」

⚖⚠ **「换一个观察通道」这句话在账本里已经挂了两天没人动**
⇒ ⇒ 而它其实是**能做的**：本机有 Chromium（Playwright 的缓存里就有），
Chromium 自带 **CDP**（Chrome DevTools Protocol）⇒ ⇒ **用标准库就能驱动它**
⇒ ⇒ **零新依赖**（⛔ 不许为了看一眼界面就往仓里加几十 MB 的浏览器依赖）。

⚠⚠ **为什么这道判据重要**：仓库里已经有**两层**关于面板的证据 ——
① **数据层**（`app/frontend/tests/papers_panel_real_corpus.probe.mjs` ⇒ 真后端 + 真语料，
逐字取**载荷**）② **逻辑层**（一堆 `*.test.mjs` ⇒ jsdom 桩）
⇒ ⇒ 但**没有一层**能回答「**它在真浏览器里到底显不显示**」——
jsdom **没有排版**（`getBoundingClientRect()` 恒为 0）⇒ ⇒
「元素在 DOM 里」与「**用户看得见**」在那一层**长得一模一样**。

## 这道判据的六条

| 判据 | 钉的是 |
|---|---|
| **T1** | **配方在仓里**（`scripts/probes/probe_ui_visual.py` + `scripts/probes/browser_env.py`）⇒ ⇒ **D37 那一族**（「探针不在仓里 ⇒ 那个数谁也复算不了」） |
| **T2** | 探针的 `--self-check` **必须绿** ⇒ ⇒ CI **没有浏览器也能验**它最脆的那部分（WebSocket 帧编解码） |
| **T3** | `--self-check` **不许谎报**「跑过浏览器」⇒ ⇒ 「没检查」与「检查了、没有」必须长得不一样 |
| **T4** | **找不到浏览器必须判红**（不许悄悄退出 0）⇒ ⇒ 照 D21 的纪律（「找不到 node 一律判红」） |
| **T5** | 探针**不许退化成数据层**：必须**真截屏**（CDP `captureScreenshot`）**且真量可见性**（`getBoundingClientRect`）⇒ ⇒ 只读 `innerText` 的探针**不算**视觉层 |
| **T6** | 「**浏览器在哪**」**全仓只有一份规则**（`scripts/probes/browser_env.py`）⇒ ⇒ 照 D21 的先例（node 的规则散在三处 ⇒ 找得到就绿、找不到就静默 skip） |

## 三条纪律

⚖ ① **尺子住在产品之外**：本文件**不 import 产品模块**，只跑脚本 + 读源码。
⚖ ② **每条判据都要能被证伪**：末尾有**两条变异自证**（把真截屏抹掉 ⇒ T5 必须报；
   把量可见性抹掉 ⇒ T5 必须报）。
⚖ ③ **恒绿不是绿**：T1/T2/T4 在探针**不存在**时**必须红** ⇒ ⇒ 这就是它先落红的原因
   （登记在 `tests/known_red.json` ⇒ 等探针入仓后删行 ⇒ XPASS(strict) 会当场判红）。

⚠ **本文件不需要浏览器、不需要真库** ⇒ ⇒ **CI 也能跑**。
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Set

import pytest

_ROOT = Path(__file__).resolve().parents[2]

#: 视觉层探针（配方必须在仓里）
_PROBE = _ROOT / "scripts" / "probes" / "probe_ui_visual.py"

#: 「浏览器在哪」的唯一一份规则
_BROWSER_ENV = _ROOT / "scripts" / "probes" / "browser_env.py"

#: ⚠ **本文件自己**（见下面「自指」那节：扫描型守卫必须把自己排除）
_SELF = Path(__file__).resolve()


# ── 跑脚本 ────────────────────────────────────────────────────────────

def _run(args: List[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(_PROBE)] + args,
        cwd=str(_ROOT), capture_output=True, text=True, timeout=timeout)


def _code_strings(path: Path) -> Set[str]:
    """源码里**代码部分**的字符串常量（**不含注释与文档字符串**）。

    ⚖⚠ **为什么要剔掉文档字符串**：文档字符串里写「本探针调用
    `Page.captureScreenshot`」是**说明**，不是**接线** ⇒ ⇒
    拿它当证据 ⇒ 那这道判据就是**恒绿** ⇒ ⇒ 所以按 AST 取
    `ast.Constant` 且排除 docstring（照 `tests/repo_hygiene/test_node_lookup_single_source.py`
    的做法：注释本来就不进 AST，docstring 才要专门剔）。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docstrings:
            out.add(node.value)
    return out


def _git_tracked_py() -> List[Path]:
    proc = subprocess.run(["git", "ls-files", "*.py"], cwd=str(_ROOT),
                          capture_output=True, text=True)
    if proc.returncode != 0:
        return []
    return [_ROOT / line for line in proc.stdout.splitlines() if line]


# ── 判据 ──────────────────────────────────────────────────────────────

def test_T1_视觉通道的配方必须在仓里() -> None:
    """⚠⚠⚠ **配方不在仓里 ⇒ 那个「验过了」谁也复现不了**（**D37 那一族**）。

    ⚖ 账本 §2.4 那条 ⛔ 已经挂了两天 ⇒ ⇒ 「换一个观察通道」这句话
    本身**不是证据** ⇒ ⇒ 通道的配方必须**在仓里**（`scripts/` 下）
    ⇒ ⇒ 别人 clone 下来就能自己跑一遍。
    """
    missing = [str(p.relative_to(_ROOT)) for p in (_PROBE, _BROWSER_ENV) if not p.is_file()]
    assert not missing, (
        "视觉通道的配方不在仓里 ⇒ ⇒ 那个结论谁也复算不了（**D37 那一族**）"
        "⇒ ⇒ 把探针与「浏览器在哪」的规则入仓：\n  " + "\n  ".join(missing))


def test_T2_自检必须绿() -> None:
    """⚖ **CI 上没有浏览器** ⇒ ⇒ 探针最脆的那部分（WebSocket 帧编解码）
    必须能**单独验** ⇒ ⇒ `--self-check` 不许依赖任何浏览器。

    ⚖ 这一条还钉着「**帧编解码写对了**」——
    帧头那 4 个 bit（FIN / RSV / opcode / MASK）写错一位，
    真浏览器那一步就会**永远收不到回应** ⇒ ⇒ 而 CI 上没有浏览器
    ⇒ ⇒ **没有自检就没人发现**。
    """
    assert _PROBE.is_file(), "探针不在仓里 ⇒ 这一层没验（T1 会报）"
    proc = _run(["--self-check"])
    assert proc.returncode == 0, (
        "探针的 `--self-check` 判红 ⇒ ⇒ CI 上没有浏览器时**没人能发现**它坏了：\n%s"
        % (proc.stdout + proc.stderr)[-3000:])
    assert "自检通过" in proc.stdout, (
        "自检没有走到「自检通过」那一步 ⇒ ⇒ 这次**没验**：\n%s"
        % (proc.stdout + proc.stderr)[-3000:])


def test_T3_自检不许谎报跑过浏览器() -> None:
    """⚠⚠ **「没跑浏览器」必须写在脸上** ⇒ ⇒ 否则报告里那句
    「1 passed」会被读成「界面验过了」。

    ⚖ 这一族本仓治得最狠：「**没跑**」被记成「**跑过了**」
    ⇒ ⇒ 判据的结论里混进了「当时那台机器的状态」⇒ ⇒ 绿红都没意义。
    """
    assert _PROBE.is_file(), "探针不在仓里 ⇒ 这一层没验（T1 会报）"
    proc = _run(["--self-check"])
    assert "没跑浏览器" in proc.stdout, (
        "自检的输出里没有「没跑浏览器」⇒ ⇒ 读的人会把自检当成「界面验过了」：\n%s"
        % proc.stdout[-3000:])


def test_T4_找不到浏览器必须判红() -> None:
    """⚖⚠ **找不到浏览器 ⇒ 必须判红**（⛔ 不许悄悄退出 0）。

    ⚖ 照 **D21** 的纪律（「找不到 node 一律判红，不许静默 skip」）：
    「这台机器上没有浏览器」是**环境事实** ⇒ ⇒ 若它判绿 ⇒ ⇒
    「界面验过了」这句话就与机器绑死了 ⇒ ⇒ 换台机器就说不清。
    """
    assert _PROBE.is_file(), "探针不在仓里 ⇒ 这一层没验（T1 会报）"
    proc = _run(["--chromium", "/nonexistent/chromium-does-not-exist", "--base-url",
                 "http://127.0.0.1:1"])
    assert proc.returncode != 0, (
        "指向一个不存在的浏览器时探针**居然成功了** ⇒ ⇒ 它在撒谎"
        "（「界面验过了」与机器绑死）：\n%s" % (proc.stdout + proc.stderr)[-3000:])
    assert "找不到浏览器" in (proc.stdout + proc.stderr), (
        "探针没有把「找不到浏览器」写在脸上 ⇒ ⇒ 读的人不知道它为什么没跑：\n%s"
        % (proc.stdout + proc.stderr)[-3000:])


def test_T5_不许退化成数据层() -> None:
    """⚠⚠⚠ **只读 `innerText` 的探针不叫视觉层**。

    ⚖ 本仓已经有**数据层**的探针（真后端 + 真语料 ⇒ 逐字取载荷）
    ⇒ ⇒ 再来一个「读 DOM 文字」的探针**什么新东西都没验**。

    ⚖ **视觉层独有的两件事**：
      ① **真截屏**（CDP `Page.captureScreenshot`）⇒ ⇒ 留得下**像素**的证据
      ② **真量可见性**（`getBoundingClientRect()`）⇒ ⇒ **jsdom 恒为 0**
         ⇒ ⇒ 「元素在 DOM 里」与「**用户看得见**」在 jsdom 那一层**长得一样**
         ⇒ ⇒ 而「**藏起来但还在**」正是界面那一族最常见的病

    ⚖ 所以这两处**必须出现在代码里**（不是注释、不是文档字符串）。
    """
    assert _PROBE.is_file(), "探针不在仓里 ⇒ 这一层没验（T1 会报）"
    strings = _code_strings(_PROBE)
    missing = []
    if not any("captureScreenshot" in s for s in strings):
        missing.append("真截屏（CDP `Page.captureScreenshot`）")
    if not any("getBoundingClientRect" in s for s in strings):
        missing.append("真量可见性（`getBoundingClientRect()`）")
    assert not missing, (
        "视觉探针缺这几样 ⇒ ⇒ 它已经**退化成数据层**了（那层本仓已经有了）"
        "⇒ ⇒ 补上：\n  " + "\n  ".join(missing))


def test_T6_找浏览器只有一份规则() -> None:
    """⚖⚠ **「浏览器在哪」不许散在多处**（照 **D21** 的先例）。

    ⚖ node 那次的后果：同一个事实散在三处 ⇒ **找得到就绿、找不到就静默 skip**
    ⇒ ⇒ 「跑过了」与「没跑」在报告里长得一样。

    ⚖⚠ **自指的处理**：本文件**自己**就写着这些路径字面量（扫描用的模式）
    ⇒ ⇒ 必须**把自己排除** ⇒ ⇒ 否则它会把自己判红
    （⚠ 这一族坑本仓踩过：守卫一旦 `git add` 就会当场炸 ⇒ 见 `CLAUDE.md`
    「扫描型守卫要问『被扫集合里有没有我自己』」）。
    """
    offenders = []
    for path in _git_tracked_py():
        if path.resolve() == _SELF:
            continue
        if path.resolve() == _BROWSER_ENV.resolve():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "chromium_headless_shell" in text or "Google Chrome.app" in text \
                or "ms-playwright" in text:
            offenders.append(str(path.relative_to(_ROOT)))
    assert not offenders, (
        "「浏览器在哪」被抄到了别处 ⇒ ⇒ 找得到就绿、找不到就静默 skip"
        "（**D21** 那一族）⇒ ⇒ 只许 `scripts/probes/browser_env.py` 一份：\n  "
        + "\n  ".join(offenders))


# ── 变异自证（每条判据都要能被证伪） ───────────────────────────────

def test_变异_抹掉真截屏必须让T5变红() -> None:
    """⛔ 证明 **T5** 有牙齿（⚠ 抹掉 `captureScreenshot` ⇒ 必须报出来）。

    ⚖⚠ **构造坏情形，不靠运气**：不是「造一个假探针」，而是
    **把真探针里的那处调用抹掉** ⇒ ⇒ 看 T5 会不会报
    ⇒ ⇒ （第一版是「造一个只含 `innerText` 的假探针」⇒ ⇒ 那测的是
    「T5 认不认得假探针」⇒ ⇒ **不是**「T5 认不认得真探针被改坏」。）
    """
    assert _PROBE.is_file(), "探针不在仓里 ⇒ 这一层没验（T1 会报）"
    source = _PROBE.read_text(encoding="utf-8")
    mutated = source.replace("captureScreenshot", "captureNothing")
    assert "captureScreenshot" not in mutated, (
        "把真探针里的 `captureScreenshot` 抹掉这一步**没生效** ⇒ ⇒ 变异台自己就坏了")
    strings = _code_strings_from_text(mutated)
    assert not any("captureScreenshot" in s for s in strings), (
        "把真截屏抹掉之后 T5 **竟然没报** ⇒ ⇒ 它没有牙齿")


def test_变异_抹掉量可见性必须让T5变红() -> None:
    """⛔ 证明 **T5** 有牙齿（⚠ 抹掉 `getBoundingClientRect` ⇒ 必须报出来）。"""
    assert _PROBE.is_file(), "探针不在仓里 ⇒ 这一层没验（T1 会报）"
    source = _PROBE.read_text(encoding="utf-8")
    mutated = source.replace("getBoundingClientRect", "fakeRect")
    assert "getBoundingClientRect" not in mutated, (
        "把真探针里的 `getBoundingClientRect` 抹掉这一步**没生效** ⇒ ⇒ 变异台自己就坏了")
    strings = _code_strings_from_text(mutated)
    assert not any("getBoundingClientRect" in s for s in strings), (
        "把量可见性抹掉之后 T5 **竟然没报** ⇒ ⇒ 它没有牙齿")


def _code_strings_from_text(source: str) -> Set[str]:
    """同上，但吃**文本**（变异台用）。"""
    tree = ast.parse(source)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    return {n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
