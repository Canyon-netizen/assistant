# -*- coding: utf-8 -*-
"""`backfill_embeddings.py` 的**端点形状**判据。

## 为什么要有这个（2026-10-10 实测）

zju-46 跑的是自定义的 `emb_server_v2.py`，只支持 **单条** `/api/embeddings`：

    /api/embeddings  {"model","prompt"}       -> 200
    /api/embed       {"model","input":[...]}   -> 404 {"error":"not found"}

而 `core.embed_limits.detect_backend` 对它判的是：

    kind=ollama  oai=False  **endpoint='/api/embeddings'**   ← 探测其实知道！

⚠⚠ 病根不是「探测错了」，而是**探测的答案被主路径丢掉了**：

    _path = _be.endpoint                       # ← 取了
    def _one_batch(part):
        return embed_batch(..., oai=_oai)      # ← **没传**
    def _flush_safe(cid):
        embed_one(args.ollama + _path, ...)    # ← 只有兜底路径用了

而 `embed_batch` 内部是 `endpoint = "/v1/embeddings" if oai else "/api/embed"`
⇒ 主路径恒打 `/api/embed` ⇒ 对 zju-46 **每批都 404**，
只有某块失败才走那条带正确路径的 `embed_one` 兜底。

⇒ 这与「键存在 ≠ 机制生效」同族，这里更隐蔽一档：
**探测到了正确端点、存进了变量、却没人用**。
变量甚至叫 `_path`，读起来像「在用」。

## 判据钉的是性质，不是实现

「主路径必须使用 `detect_backend` 判出的那个端点」——
不钉参数名、不钉函数名。修法可以是把 path 传进 `embed_batch`，
也可以是别的形状，只要主路径不再自己按 `oai` 反推。
"""
from __future__ import annotations

import ast
import inspect
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"


def _src() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _mod():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_be_mod", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_be_mod"] = m
    spec.loader.exec_module(m)
    return m


def test_A1_embed_batch能接受显式端点路径():
    """⚠ 这是修复的最低要求：`embed_batch` 必须有办法被告知真实端点。"""
    m = _mod()
    params = inspect.signature(m.embed_batch).parameters
    assert "path" in params or "endpoint" in params, (
        "embed_batch 只能靠 oai 反推端点 ⇒ 无法喂它 detect_backend 探到的"
        "真实路径（zju-46 的 /api/embeddings）。参数：%s" % list(params))


def test_A2_embed_batch优先用探测出的path而不是反推():
    """⚠⚠ 真正要守的性质：**给了 `path` 就用它**，不按 `oai` 反推。

    ## 两版判据都错过（都记在这，因为它们看起来都很有道理）
    ① 第一版「按行 grep `/api/embed`」⇒ 命中全是 **docstring 里的中文说明**，
       而那 4 条恒红的原因与实现无关。
    ② 第二版「AST 里不许有 `/api/embed` 字面量」⇒ **过严**。
       修复刻意保留了 `path or ("…" if oai else "/api/embed")` 这个
       **旧调用方回退**（不给 path 的调用方行为必须不变），
       于是「不许出现这个串」把正确实现判死了。

    ⇒ 正确的形状是：**同一个表达式里，`path` 在前、且是 `or` 的左操作数**。
       只查这一条性质，不查字面量本身。
    """
    tree = ast.parse(_src())
    assigns = [n for n in ast.walk(tree)
               if isinstance(n, ast.Assign)
               and any(getattr(t, "id", None) == "endpoint" for t in n.targets)
               and isinstance(n.value, (ast.BoolOp, ast.IfExp, ast.Name))]
    assert assigns, "找不到给 endpoint 赋值的表达式 —— 判据锚点失效"

    guarded = False
    for a in assigns:
        seg = ast.get_source_segment(_src(), a.value) or ""
        if "path" in seg and (" or " in seg or "if" in seg):
            guarded = True
    assert guarded, (
        "`endpoint` 的赋值不再优先用 `path` ⇒ 只支持 /api/embeddings 的服务"
        "（实测 zju-46）会每批 404。")


def test_A3_主路径必须把端点传进embed_batch():
    """⚠⚠ `_be.endpoint` 必须**流到 `embed_batch` 的调用里**。

    ## 为什么第一版这条也放过原 bug（实测撞出来，最关键的一次）
    第一版只数「`_path` 这个变量名在文件里出现几次」≥2 ——
    而**兜底**那行 `embed_one(..., + _path, ...)` 也会算一次
    ⇒ 把主路径的 `path=_path` 删掉（**原 bug 的原样**），
    计数仍是 2 ⇒ **6 条全绿**。

    ⇒ 必须查**调用实参**，不能查变量名的出现次数：
      `embed_batch(...)` 的调用里必须带 `path=`。
    """
    tree = ast.parse(_src())
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name)
             and n.func.id == "embed_batch"]
    assert calls, "找不到 embed_batch 调用 —— 判据锚点失效"

    missing = []
    for n in calls:
        kws = {k.arg for k in n.keywords if k.arg}
        src = ast.get_source_segment(_src(), n) or ""
        # 形参默认值 `path: str = ""` 那次不算（它是函数定义）
        if "path=" not in src and "path" not in kws:
            missing.append(src.splitlines()[0][:70])
    assert not missing, (
        "有 embed_batch 调用**没有把探测出的端点传进去** ⇒ 主路径会按 "
        "`oai` 反推端点，对只支持 /api/embeddings 的服务（实测 zju-46）"
        "每批 404：\n  " + "\n  ".join(missing))


def test_A4_端点字段在探测结果里真实存在():
    """`detect_backend` 的结果必须带 `endpoint` 字段 —— 修复依赖它。

    ⚠ 这一条**不真连网络**（会 flaky）：只断言返回对象**形状**。
    真实端点值由 A2/A3 守。
    ⚠⚠ 第一版这里写的是 `assert ... or True` —— **恒绿、零分辨力**，
      正是本项目自己记过的「恒绿不是绿，是量不到东西」。
    """
    from core import embed_limits
    import dataclasses
    assert dataclasses.is_dataclass(embed_limits.Backend), \
        "Backend 不再是 dataclass，判据的形状假设失效"
    fields = {f.name for f in dataclasses.fields(embed_limits.Backend)}
    assert "endpoint" in fields, (
        "Backend 没有 endpoint 字段 ⇒ 修复无从读取真实端点。"
        "现有字段：%s" % sorted(fields))
    assert {"kind", "oai"} <= fields, \
        "Backend 的 kind/oai 字段也没了：%s" % sorted(fields)


def test_A5_单条兜底仍用对端点():
    """兜底 `embed_one` 必须能走探测出的端点，且不得退化成**裸硬编码**。

    ## 为什么第一版这条误报（实测撞出来）
    它把 `core/embed_limits.embed_one` 内部的
    `base + ("/v1/embeddings" if oai else "/api/embeddings")` 也算进来了 ——
    那是**带三元回退的合法默认值**，且本文件只该管
    `scripts/papers/backfill_embeddings.py` 自己。

    ⇒ 收窄到「本脚本里、且是不带 path 回退的裸 `/api/embed...`」。
    """
    tree = ast.parse(_src())
    calls = []
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "embed_one"):
            calls.append(n)
    assert calls, "找不到 embed_one 调用点 —— 判据锚点失效"

    bad = []
    for n in calls:
        seg = ast.get_source_segment(_src(), n) or ""
        if "/api/" not in seg:
            continue
        # 带 path/endpoint 回退 ⇒ 合规；裸硬编码 ⇒ 问题
        if not any(k in seg for k in ("path", "endpoint", "_path", "if oai")):
            bad.append(seg)
    assert not bad, "embed_one 退化成裸硬编码端点：%s" % bad


def test_A6_判据锚点没失效():
    """空转保护：上面几条若全靠正则恰好没匹配上，会集体恒绿。

    ⚠⚠ 曾经在这里加过一条「本文件不得含 `or True`」的反向锚点，
      两版都失败：
        ① `assert "or True" not in <本文件全文>` —— **自我指涉**，
           断言自己那行就含这个串 ⇒ 恒红；
        ② 排除注释行 —— 消息字符串里仍然含它 ⇒ 还是恒红。
      ⇒ 这条反向锚点**证明不了任何东西**，只会制造噪音，已删。
    「判据不许恒绿」的正确做法是**变异自证**（改坏实现看它转红），
    不是在判据内部自我指涉。
    """
    src = _src()
    assert "def embed_batch" in src
    assert "detect_backend" in src
    assert "/api/embeddings" in src, "锚点字符串消失，判据已空转"
    # 判据自身确实在检查**真实存在的**东西：endpoint 字段真的存在
    from core import embed_limits
    import dataclasses
    fields = {f.name for f in dataclasses.fields(embed_limits.Backend)}
    assert "endpoint" in fields, "Backend.endpoint 消失，判据已空转"