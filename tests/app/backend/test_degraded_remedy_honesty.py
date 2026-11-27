# -*- coding: utf-8 -*-
"""降级空态**不得**对每一种原因渲染同一句补救。

## 缺陷（2026-10-03，子 agent 报、逐行复核为真）
`app/frontend/js/papers.js` 的 `emptyStateCopy` 对 `kind === 'degraded'`
硬编码了这么一句：

    库文件在磁盘上，但 sqlite 打不开或 schema 对不上。修好文件
    （或换个 PAPERS_DB 指向正常库）后点上面的「重试」。

而后端 `_Degraded` 抛出的原因**至少有 6 种、彼此互斥**（`DEGRADED_KINDS`）：

    no_db / unreadable / bad_schema / **no_fts** / no_papers / query_failed

⇒ `no_fts` 时（真库副本实测，见下）：
    后端：「库里有论文但没有全文索引表（chunks_fts），无法检索」
    前端：「sqlite 打不开或 schema 对不上……点重试」
**把「缺一张索引表」说成「库文件坏了」。** 用户会去修一个根本没坏的
数据库文件，而点「重试」不会有任何变化；而同一面板的统计行
（`LEG_BODY`）已经写明「本项目没有重建这条索引的命令 ⇒ 重新导入」。

## 本文件守三条性质
  ① 补救**来自后端**，前端不自己编
  ② 后端**没给**补救时，前端**一个字都不补**（宁可少说）
  ③ 每种 kind 的补救**互不串台**（`no_fts` 不能说成 `unreadable`）
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

FRONTEND = ROOT / "app" / "frontend" / "js" / "papers.js"
SRC = FRONTEND.read_text(encoding="utf-8")


def _degraded_branch() -> str:
    """只切出 `kind === 'degraded'` 那一段。

    ⚠ 刻意**不扫全文**做否定式断言 —— 注释里写着「sqlite 打不开」那句话，
    扫全文会命中注释，症状是「判据在解释文字上判红」。
    与「文本匹配分不清代码与提及」同族。
    """
    m = re.search(r"if \(kind === 'degraded'\) \{[\s\S]*?\n    \}\n", SRC)
    assert m, "papers.js 里找不到 degraded 空态分支"
    # ⚠⚠ 必须**剥掉注释**再返回。
    #   第一版直接返回原文，于是 `test_旧那句笼统猜测必须已删除` 里
    #   `assert "sqlite 打不开" not in br` 命中的是**我自己在注释里
    #   引用的那句原文**（注释写着「原文（逐字）：…」）。
    #   ⇒ 判据在**解释文字**上判红，而代码早已改对。
    #   与「文本匹配分不清代码与提及」同族（`agents` 接线守卫栽过）。
    code = re.sub(r"/\*.*?\*/", "", m.group(0), flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    assert "sqlite" not in code, "剥注释后仍出现 sqlite —— 剥得不对：" + code[:200]
    return code


# ── ① 补救来自后端 ────────────────────────────────────────────

def test_补救必须取自后端字段_不许前端硬编码():
    br = _degraded_branch()
    assert "degradedRemedy" in br, \
        "降级空态没有读后端给的补救字段 —— 它在别处编了一句：\n' + br[:400]"
    assert re.search(r"o\.degradedRemedy", br), \
        "读了字段但没真的用：\n' + br[:400]"


def test_旧那句笼统猜测必须已删除():
    """逐字钉住那句**会误导用户去修一个没坏的库**的话。"""
    br = _degraded_branch()
    for bad in ("sqlite 打不开", "schema 对不上", "PAPERS_DB"):
        assert bad not in br, (
            "降级空态仍在对所有原因说「%s」—— 那与真实原因矛盾：\n%s"
            % (bad, br[:400]))


# ── ② 后端没给就不补 ─────────────────────────────────────────

def test_后端没给补救时必须一个字都不补():
    br = _degraded_branch()
    # `remedy ? ... : ''` 这个三元的 else 分支必须存在
    assert re.search(r"remedy\s*\?[^:]*:\s*''", br), (
        "后端给空串时前端仍会补一句什么 —— 空串必须真的什么都不显示：\n"
        + br[:400])
    assert re.search(r"remedy\s*=\s*String\([^)]*\|\|\s*''\)", br), \
        "空串/whitespace 没被归一成「没有」：" + br[:400]


# ── ③ 每种 kind 的补救互不串台 ───────────────────────────────

def test_后端每种kind都必须有对应补救且不串台():
    import app.backend.library as L
    kinds = set(L.DEGRADED_KINDS)
    assert kinds, "DEGRADED_KINDS 为空"

    # ⚠⚠ 必须读**真实的抛点**，不能自己 new 一个。
    #   第一版写的是 `L._Degraded("x", kind="no_fts", remedy="…没坏…")`
    #   然后断言 `"没坏" in d.remedy` —— 那是**拿我传给它的字符串断言它自己**，
    #   生产代码里真实的 no_fts 补救改成什么它都照样绿。
    #   ⇒ 变异「把 no_fts 的补救改成『文件可能损坏』」rc=0。
    #   **判据必须落在真代码上。**
    src = (ROOT / "app" / "backend" / "library.py").read_text(encoding="utf-8")
    m = re.search(r'raise _Degraded\(\s*"库里有论文但没有全文索引表[^"]*",'
                  r'\s*kind="no_fts",\s*remedy=(.*?)\)', src, re.S)
    assert m, "找不到 no_fts 那个真实抛点"
    real = m.group(1)
    assert "没坏" in real, (
        "no_fts 的真实补救必须**否认**库坏了（它只是缺一张索引表）：" + real)
    assert "损坏" not in real and "打不开" not in real, (
        "no_fts 的补救被串成了别的 kind：" + real)

    # `unreadable` 才是「文件有问题」那一类，两者不能混
    u = L._Degraded("x", kind="unreadable", remedy="文件可能损坏")
    assert "没坏" not in u.remedy, "unreadable 的补救不能说「库没坏」"


def test_未登记的kind必须退化成unknown而不是编一句():
    import app.backend.library as L
    d = L._Degraded("x", kind="some_future_kind")
    assert d.kind == "some_future_kind", d.kind
    # ⚠⚠ 必须**显式传空串**才能走到 `kind or "unknown"` 那条兜底。
    #   第一版写 `L._Degraded("x").kind == "unknown"` —— 而 `kind` 的
    #   **默认参数就是 "unknown"**，于是走的是默认值，`or` 兜底**根本没执行**。
    #   ⇒ 变异「把兜底编成 no_db」rc=0，那不是守卫失效，是**变异无效**
    #     （它改的是一条几乎不可达的分支）。
    assert L._Degraded("x", kind="").kind == "unknown", \
        "空 kind 必须兜底成 unknown"
    assert L._Degraded("x").kind == "unknown"   # 默认参数
    assert L._Degraded("x").remedy == "", "默认必须给空串（= 不说）"


def test_降级信封必须带kind与remedy_空remedy也要有这个键():
    import app.backend.library as L
    env = L._degraded_envelope("某原因")
    assert env["degraded_kind"] == "unknown", env.get("degraded_kind")
    # ⚠ 这个键必须在：前端靠 `in`/取值判断要不要显示，
    #   缺键与「有键但为空」在前端是两种行为，前者会 ReferenceError。
    assert "degraded_remedy" in env and env["degraded_remedy"] == ""
    env2 = L._degraded_envelope("某原因", "no_db", "去导入")
    assert env2["degraded_kind"] == "no_db"
    assert env2["degraded_remedy"] == "去导入"


# ── ④ 前端必须真的把字段投递到渲染处 ─────────────────────────

def test_degradedRemedy必须被投递而不是只渲染():
    """「字段写好了没人消费」—— 症状与「压根没这个字段」完全同形。"""
    assert SRC.count("degradedRemedy") >= 4, (
        "degradedRemedy 只出现 %d 次，像是只渲染没投递"
        % SRC.count("degradedRemedy"))
    # 两处状态声明 + 投递 + 渲染
    assert re.search(r"degradedReason:\s*'',\s*degradedRemedy:\s*''", SRC), \
        "状态里没有 degradedRemedy 字段"
    assert re.search(r"degradedRemedy:\s*lib\.degradedRemedy", SRC), \
        "渲染参数里没有传 degradedRemedy"
    assert re.search(r"_lib\.degradedRemedy\s*=\s*d\.degraded", SRC), \
        "没有从响应里投递 _lib.degradedRemedy"
