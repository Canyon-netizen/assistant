# -*- coding: utf-8 -*-
"""判据：前端调 `/api/papers/stats` 时**必须带自己的超时**（⛔ 不许用全局 8 秒）。

## 这道判据钉的是什么

⚠⚠⚖ **账本 D69** 的另一半（另一半是 `test_embed_probe_singleflight.py`）：
**前端那 8 秒的上限**（`app/frontend/js/papers.js` 的 `FETCH_TIMEOUT_MS = 8000`）
对**这个端点**来说**标定依据已经过期了两个数量级**。

⚖⚠ **它当初是怎么定的**（产品自己的注释写着，`papers.js` 的 `fetchJson` docstring）：

    上限 8s 的依据是逐个端点实测（真库 837 篇 / 51958 块）：
        /api/papers/stats      0.57s   ← 最慢
    8s 是最慢那个的 14 倍，正常路径永远碰不到。

⚠⚠⚖ **而现在的库是 18,962 篇 / 1,179,227 块 / 4.3 GB** ⇒ ⇒ **那个标定依据
是 1/2200** ⇒ ⇒ 「正常路径永远碰不到」这句话**已经不成立**：
实测**库在被写的时候**，那一格会显示「⚠ 统计接口失败：请求超时（> 8000ms）」，
而后端那次请求的回应**是 `200 OK`** ⇒ ⇒ **不是后端坏了，是前端先放弃了**。

⚖ **同一份注释里其实已经写好了处置办法**（它自己说的）：

    真要接一个确实很慢的端点，在 opts 里传 `timeoutMs` 覆盖即可。

⇒ ⇒ **这不是新政策，是把产品自己写下的约定落到这一个端点上** ⇒ ⇒
⛔ 而**不**落在「把全局上限调大」上（那会让**所有**端点的挂起保护一起变松）。

## 判据自己的口径（⛔ 不 import 产品的常量）

⚖ **为什么下限取 20 s**：后端那次探针的**最坏耗时**是
`5s（detect）+ 15s（embed_one）＝ 20s`（产品 docstring 实测记录）
⇒ ⇒ 前端的上限必须**大于**它 ⇒ ⇒ 否则**探针正常地慢**也会被判成失败。
⚖ **量于 2026-10-23**（真库 · 本机）⇒ ⇒ 探针那 15 s 若变了，这条判据要跟着复核。

## 三条纪律

⚖ ① **尺子住在产品之外**：本判据**只读前端源码**（不 import 前端、不起浏览器）
   ⇒ ⇒ CI 上稳定、秒级。
⚖ ② **不许只查字符串**：必须**解析出那个调用的实参** ⇒ ⇒
   免得「源码里某处有个 timeoutMs」就算数（**那不是这个端点的**）。
⚖ ③ **每条判据都要有一条对应变异**：末尾那条变异把实参**抠掉**
   ⇒ ⇒ 判据必须报。
"""
from __future__ import annotations

import pathlib
import re

import pytest
from typing import List, Optional, Tuple

_ROOT = pathlib.Path(__file__).resolve().parents[3]
_PAPERS_JS = _ROOT / "app" / "frontend" / "js" / "papers.js"

#: 这个端点在**前端**的调用点
_CALL = "fetchJson('/api/papers/stats'"

#: 判据自己的下限（毫秒）⇒ **探针最坏 20 s**（产品 docstring 实测记录 · 2026-10-23）
#: ⇒ ⇒ 前端上限必须**大于**它 ⇒ ⇒ 否则「探针正常地慢」也会被判成失败
_MIN_TIMEOUT_MS = 20_000

#: 判据自己的上限（毫秒）⇒ ⇒ ⛔ 不是「调多大都行」⇒ ⇒ 挂起保护不能被拿掉
_MAX_TIMEOUT_MS = 120_000


def _call_arguments(source: str, call: str) -> Optional[str]:
    """把那个调用的**实参**抠出来（⛔ 按括号配平，不靠字符串凑）。

    ⚖⚠ **为什么不能只搜字符串**：源码里**别处**也有 `timeoutMs`
    ⇒ ⇒ 「文件里有 timeoutMs」≠「这个端点有」⇒ ⇒ 必须是**这一个调用**的实参。
    """
    start = source.find(call)
    if start < 0:
        return None
    i = start + len(call)
    depth = 1
    quote: Optional[str] = None
    buf: List[str] = []
    while i < len(source):
        ch = source[i]
        if quote:
            if ch == "\\":
                buf.append(ch)
                i += 1
                if i < len(source):
                    buf.append(source[i])
                    i += 1
                continue
            if ch == quote:
                quote = None
            buf.append(ch)
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return "".join(buf)
        buf.append(ch)
        i += 1
    return None


def _timeout_of(source: str) -> Optional[int]:
    """这个调用自己带的 `timeoutMs`（毫秒）；没带 ⇒ `None`。"""
    args = _call_arguments(source, _CALL)
    if args is None:
        return None
    m = re.search(r"timeoutMs\s*:\s*(\d+)", args)
    return int(m.group(1)) if m else None


def test_统计端点必须带自己的超时() -> None:
    """⛔ `/api/papers/stats` **必须**带自己的 `timeoutMs`（⛔ 不许吃全局 8 秒）。

    ⚖⚠ **为什么**（账本 D69）：全局上限 8 s 的标定依据是**真库 837 篇 / 51,958 块**
    ⇒ ⇒ 现在这个库是它的 **2,200 倍** ⇒ ⇒ 而这个端点每次都要探一次嵌入后端
    ⇒ ⇒ **库在被写的时候**，实测那一格显示的是
    「⚠ 统计接口失败：请求超时（> 8000ms）：/api/papers/stats」
    ⇒ ⇒ 而后端那次请求的回应**是 200 OK** ⇒ ⇒ **前端自己放弃了**。
    """
    source = _PAPERS_JS.read_text(encoding="utf-8")
    assert _CALL in source, (
        "前端源码里找不到 %s ⇒ ⇒ **要么它改名了、要么它已经不走 fetchJson 了**"
        "⇒ ⇒ 判据得跟着改（⛔ 不许默默放过）" % _CALL)
    timeout = _timeout_of(source)
    assert timeout is not None, (
        "这个端点**没有**自己的 timeoutMs ⇒ ⇒ 它吃的是全局的 8 s"
        "⇒ ⇒ 而那个 8 s 的标定依据是**真库 837 篇 / 51,958 块**"
        "⇒ ⇒ 现在这个库是它的 **2,200 倍**"
        "⇒ ⇒ 库在被写的时候，界面「① 库里有什么」那一格显示的是"
        "「⚠ 统计接口失败：请求超时（> 8000ms）」"
        "⇒ ⇒ **按产品自己写的约定**（fetchJson 的 docstring：「真要接一个确实很慢的"
        "端点，在 opts 里传 timeoutMs 覆盖即可」）给这个端点一个自己的上限")
    assert timeout >= _MIN_TIMEOUT_MS, (
        "这个端点的上限是 %d ms ⇒ ⇒ **小于探针最坏的 20 s**"
        "⇒ ⇒ 探针**正常地慢**也会被判成失败 ⇒ ⇒ 界面会把「慢」说成「坏」" % timeout)
    assert timeout <= _MAX_TIMEOUT_MS, (
        "这个端点的上限是 %d ms ⇒ ⇒ **太大了** ⇒ ⇒ 挂起保护被拿掉了"
        "⇒ ⇒ 产品那个 8 s 上限是为了防「服务器都回了 200 它也不 settle」" % timeout)


def test_变异_抠掉实参必须让判据变红() -> None:
    """⛔ **证明上面那条有牙齿**（⚠ 把实参抠掉 ⇒ 必须报）。

    ⚖⚠ **构造坏情形，不靠运气**：改的是**产品源码的副本**（⛔ 不动真文件）
    ⇒ ⇒ 判据的解析函数必须把它算成「没带 timeoutMs」。
    """
    source = _PAPERS_JS.read_text(encoding="utf-8")
    mutated = re.sub(r"fetchJson\('/api/papers/stats'\s*,\s*\{[^}]*\}\s*\)",
                     "fetchJson('/api/papers/stats')", source, count=1)
    assert mutated != source, (
        "把实参抠掉这一步**没生效** ⇒ ⇒ 变异台自己坏了"
        "（⇒ ⇒ 判据现在可能在测一个**根本不存在的形态**）")
    assert _timeout_of(mutated) is None, (
        "抠掉实参之后判据**竟然没报** ⇒ ⇒ 它没有牙齿")


def test_变异_把上限调太小必须让判据变红() -> None:
    """⛔ **再一条变异**：上限小于探针最坏 20 s ⇒ ⇒ 必须报。

    ⚖⚠ **为什么还要这一条**：上面那条只证明「没带会报」；
    这一条证明「**带了但带小了**」也会报 ⇒ ⇒ 免得有人写个 `timeoutMs: 5000` 就以为完事了。
    """
    source = _PAPERS_JS.read_text(encoding="utf-8")
    mutated = re.sub(r"(fetchJson\('/api/papers/stats'\s*,\s*\{[^}]*timeoutMs\s*:\s*)(\d+)",
                     lambda m: m.group(1) + "5000", source, count=1)
    assert mutated != source, "把上限调小这一步**没生效** ⇒ ⇒ 变异台自己坏了"
    timeout = _timeout_of(mutated)
    assert timeout is not None and timeout < _MIN_TIMEOUT_MS, (
        "把上限调成 5 s 之后判据**竟然没报** ⇒ ⇒ 它没有牙齿（读出来 %r）" % timeout)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
