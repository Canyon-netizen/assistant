#!/usr/bin/env python3
"""判据：`sort=score` 必须是**数值序 + 分档并列**，且必须**说清覆盖率**。

## 这次治的病（2026-10-07 真库实测 + 生产函数实测）

`app/backend/library.py:653-654` 的 `sort=score` ORDER BY：

    (json_extract(p.meta_json, '$.score') IS NULL) ASC,
    json_extract(p.meta_json, '$.score') DESC, p.id ASC

### 缺陷一：那是**文本序**，不是数值序

真库实测（`mode=ro&immutable=1`）：

    papers 总数        18698
    有 score 的         786 = 4.2%
    json_type 分布     {'text': 786}        ← **全部是文本，无一条 JSON number**

⇒ `json_extract` 返回 TEXT ⇒ `DESC` 是**字典序**：

    文本序前 8 : 9.0 9.0 9.0 9.0 9.0 9.0 9.0 9.0
    数值序前 8 : 10.0 9.0 9.0 9.0 9.0 9.0 9.0 9.0

⇒ **唯一的 10 分制满分 `'10.0'` 落在 rank 430**，排在全部 430 条
十分制之后、紧贴 2 条 `1.0`。
⇒ 而 0-1 档的 **354 条**（含最好的 `0.95`）**整档沉在十分档之下**，
纯粹因为 `'0' < '6'`。

### 缺陷二：两档本就不可比，却当成一列排

`_score_scale_of()`（`library.py:463-473`）把 score 分成 `ratio`(0-1) 与
`ten`(1-10) 两档 —— 而 `9.0/10` 与 `0.95/1` 谁大**没有答案**。
ORDER BY 却把它们当同一列比大小 ⇒ 用户看到榜首是「9 分」，末尾有「0.95」，
**列表在骗人，且比「徽章空白」更隐蔽**。

### 缺陷三：覆盖率 4.2% 却一个字都不说

实测 `list_papers()` 的响应顶层键（本文档附的探针跑出来的）：

    count, db_exists, db_path, degraded, degraded_reason, facets, limit,
    match, offset, papers, status, total, zh_bridge, zh_unbridged

⇒ **没有任何评分覆盖率字段** ⇒ 用户在 95.8% 的空评分行里翻页，
界面一个字都不说。

## 产品决策（本判据把决策钉进契约，改之前先想清楚）

**跨档怎么排 = 分档并列，ratio 档在前。**

- 不选「归一到同一量纲」：那等于**假装 0.95 就是 9.5 分**，而它可能是
  CCF 归一化、也可能是人工打分，两者来源都不同。
- 不选「拒绝跨档排序」：那会丢掉那 786 篇的**全部**信息，用户连
  「我这批里哪篇分高」都问不了。
- 不选「档内排序但档间按首值比大小」：那正是现状在骗人。

⇒ 定为：**先分档，档内按数值 DESC，ratio 档整体排在 ten 档之前**。
  ratio 在前的理由：0-1 档的值**字面上更小**，放前面不会制造
  「榜单头部是 0.9」的错觉；若 ten 在前，榜首 9.0 而末尾 0.95，
  用户会以为 0.95 很差 —— 而它可能在另一个量纲上是最好的。

⚠️ **这是一个决策点，不是实现细节**：若将来要改成 ten 档在前，
  只需改 `test_两档必须分档且档内数值序` 里的 `期望序` 一行，
  并同步更新上面这段理由。判据不会因此假红。

⚠️ 分档并列后**界面还需要一个换档分界标记**（让用户知道跨档了），
  那属于前端 `papers.js`，本笔不碰（并发会话占用中）。

## 本文件钉什么（全部是**行为**判据，不断言源码里有没有某个词）

① ten 档内必须数值序（`'10.0'` 在 `'6.0'` 前）
② 跨档必须分档并列，且档内数值序
③ 响应体必须带 `score_coverage`，形状是 `{total:int, scored:int}` 或 None
④ 覆盖率的分母是**全库 papers 总数**，不是本页 `count`
   （⚠ 本条依赖 ③ 先落地，当前必然红 —— 它是 ③ 之后的下一步）
⑤ 评分覆盖率 0% **不等于**降级：`degraded` 的语义是「这次查询成功了」
⑥ 负控：夹具必须真的调得动生产 `list_papers` 且连调两次不串味

## ⚠ 本判据**只走生产函数**，不平行造路

全部用例调 `library.list_papers()`（`library.py:1272`），
只把 `library.db_path`（`library.py:182`，模块级函数）指向临时库。
⇒ 排序、响应构造、`degraded` 判定全走生产代码。

⚠ 第一版想用 `_order_by()` 拼 SQL 单独测排序，已弃用：那会**绕过**
响应构造，于是「覆盖率在不在返回体里」这类真缺陷根本测不到 ——
测装置而不是测路径，红绿都不可信（与 `test_vector_loss_on_rechunk` 同族）。

## ⚠ 三个夹具坑（都踩过，注释留着给下一个人）

1. `from app.backend import library` 会被 `tests/app/backend/__init__.py`
   遮蔽（它与 app.backend 同名）⇒ 必须 `import app.backend.library as library`。
2. 本目录下的判据，`Path(__file__).resolve().parents[2]` **差一级** ⇒ `parents[3]`。
3. `db/schema.sql` 里的 `papers` 表**没有 `meta_json` 与 `added_at`**（旧版），
   而 `db/indexer/paper_schema.SCHEMA_SQL` 才有 ⇒ 夹具必须用后者。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚠ 必须整包 import —— 见 docstring 的坑 1
import app.backend.library as L  # noqa: E402

#: 跨档夹具：十分制 2 条 + 0-1 制 2 条 + 完全没有 score 1 条。
#: score 一律按**文本**落库，与真库形态一致（实测 786/786 全是 JSON text）。
_夹具行 = (
    ("t10", "10.0"),      # ten 档，最好的一条
    ("t6", "6.0"),        # ten 档
    ("r09", "0.9"),       # ratio 档，最好的一条
    ("r05", "0.5"),       # ratio 档
    ("n1", None),         # 没有 score 键
)

#: 分档并列 + 档内数值 DESC 的期望序（决策理由见 docstring）。
#: ⚠ 当前实现实测给出 ['t6','t10','r09','r05','n1'] —— 两处都错：
#:   ① 档内是字典序（'6.0' > '10.0'）
#:   ② ratio 档整体沉在 ten 档之后
期望序 = ["r09", "r05", "t10", "t6", "n1"]


def _库(tmp_path, 行=_夹具行, name="t.db"):
    """造临时库。⚠ 用**项目真实的** `db.indexer.paper_schema.SCHEMA_SQL`。"""
    p = tmp_path / name
    conn = sqlite3.connect(str(p))
    conn.executescript(__import__(
        "db.indexer.paper_schema", fromlist=["SCHEMA_SQL"]).SCHEMA_SQL)
    for pid, score in 行:
        meta = {} if score is None else {"score": score}
        conn.execute(
            "INSERT OR REPLACE INTO papers (id,title,abstract,added_at,meta_json) "
            "VALUES (?,?,?,?,?)",
            (pid, "T" + pid, "abs", "2026-01-01", json.dumps(meta)))
    conn.commit()
    return conn


def _响应(tmp_path, monkeypatch, 行=_夹具行, name="t.db", **kw):
    """真的调生产 `list_papers`，返回响应 dict。

    ⚠ 只 patch `L.db_path` —— 它是 `library.py:182` 定义的模块级函数，
    `list_papers` 内部按 `db_path()` 取路径（`:1305`）。
    ⚠ 早期版本 patch 的是 `db.db_path`，而 `db` 包**没有**这个符号
    （只有 `data_path`）⇒ AttributeError。
    """
    path = tmp_path / name
    conn = _库(tmp_path, 行, name)
    conn.close()
    monkeypatch.setattr(L, "db_path", lambda *a, **k: path)
    resp = L.list_papers(**kw)
    assert isinstance(resp, dict), (
        "list_papers 没返回 dict ⇒ 本文件全部判据的夹具失效（恒绿风险）")
    return resp


def _序(resp):
    return [x["id"] for x in resp.get("papers", [])]


# ── ① ten 档内必须数值序 ────────────────────────────────────

def test_文本score必须按数值排而不是字典序(tmp_path, monkeypatch):
    """`'10.0'` 必须排在 `'6.0'` 之前。

    ⚠ 真库里 786 条 score **全部是 JSON text**（实测），
    而 `json_extract` 对 text 返回 TEXT ⇒ `DESC` 就是字典序
    （字典序里 `'6.0' > '10.0'`）。

    这条只管**同一档内部**，不碰跨档 —— 跨档是判据②的事。
    """
    resp = _响应(tmp_path, monkeypatch, sort="score", limit=20)
    序 = _序(resp)
    assert 序.index("t10") < 序.index("t6"), (
        f"十分制内部是字典序：实际序 {序}"
        f"（'6.0' > '10.0'）。真库实测该值落在 rank 430，"
        f"0-1 档 354 条整档被压到十分档之下。")


# ── ② 跨档必须分档并列 ──────────────────────────────────────

def test_两档必须分档且档内数值序(tmp_path, monkeypatch):
    """ratio(0-1) 整档在前、ten(1-10) 在后，各自内部数值 DESC。

    ⚠ 这条钉的是**产品决策**（决策理由见模块 docstring），不是实现：
    无论用 SQL CASE 分档、Python 侧排序还是自定义 collation，
    只要输出是这个序就绿。
    ⇒ 若将来决定改档间顺序，**只改 `期望序` 一行 + docstring 里的理由**。
    """
    resp = _响应(tmp_path, monkeypatch, sort="score", limit=20)
    序 = _序(resp)
    assert 序 == 期望序, (
        f"实际 {序} ≠ 期望 {期望序}。\n"
        f"  ratio 档必须整档在 ten 档之前（0-1 档值字面上更小，放前面"
        f"才不会制造「榜首是 0.9」的错觉）；\n"
        f"  档内必须数值 DESC —— 现在十分制里是 '6.0' 在 '10.0' 前，"
        f"那是字典序。")


# ── ③ 覆盖率必须出现在返回体里 ──────────────────────────────

def test_返回体必须带评分覆盖率(tmp_path, monkeypatch):
    """4.2% 覆盖率下排序仍可用，但**必须说破**。

    既有先例（同一文件里就有）：`library.py:1992` 的 `with_fulltext`、
    `zh_unbridged` —— 都是 snake_case 的独立字段。
    ⇒ 这里定名 `score_coverage`，形状 `{total:int, scored:int}` 或 None。

    ⚠ 断的是**响应体里有没有那个键**，不是「有没有某个私有函数」——
    第一版写成 `hasattr(L, "_score_coverage")`，那是给还没写的函数
    下 TDD 规格、根本没碰返回体，任何内联实现的正确修法都会假红。
    """
    resp = _响应(tmp_path, monkeypatch, sort="score", limit=20)
    assert "score_coverage" in resp, (
        f"返回体里没有评分覆盖率 ⇒ 用户在 95.8% 的空评分行里翻页，"
        f"界面一个字都不说。现有顶层键：{sorted(resp.keys())}")
    cov = resp["score_coverage"]
    assert cov is None or isinstance(cov, dict), (
        f"score_coverage 必须是 dict 或 None，实际 {type(cov).__name__} —— "
        f"压成裸数字就丢掉了「分子分母都是什么」")
    if cov is not None:
        assert set(cov) == {"total", "scored"}, (
            f"score_coverage 必须恰好含 total/scored 两个整数，实际 {sorted(cov)}")
        assert all(isinstance(cov[k], int) for k in ("total", "scored")), (
            f"total/scored 必须是整数（可核对的口径），实际 {cov}")


# ── ④ 覆盖率的分母是全库，不是本页 ──────────────────────────

def test_覆盖率的分母是全库papers总数而不是本页count(tmp_path, monkeypatch):
    """翻页时覆盖率不许跟着变。

    ⚠ 这是真陷阱：夹具 5 篇、limit=2 ⇒ 本页 `count` = 2。
    若把分母写成 `len(resp["papers"])`，用户每翻一页覆盖率就跳一次
    （2/2=100% → 2/2=100%），**而底层评分覆盖其实是 4/5**。
    """
    resp = _响应(tmp_path, monkeypatch, sort="score", limit=2)
    assert resp["count"] == 2, (
        f"夹具前提不成立：本页应有 2 篇，实际 {resp['count']} ⇒ 本条判据无效")
    cov = resp.get("score_coverage")
    assert cov is not None, (
        "没有覆盖率字段 ⇒ 分母无从谈起（判据③先落地）")
    assert cov["total"] == 5, (
        f"分母必须是**全库 papers 总数** 5，实际 {cov['total']} —— "
        f"若等于本页 count(2)，覆盖率会随翻页跳动")


# ── ⑤ 覆盖率 0% 不等于降级（护栏） ──────────────────────────

def test_评分覆盖率0不等于降级(tmp_path, monkeypatch):
    """`degraded` 的语义是「这次查询成功了」，**不是**「数据齐不齐」。

    ⚠ 改成 `degraded = (scored < total)` 会污染前端
    `emptyStateKind` 的三分支（`papers.js:1768`，它先判 `degraded`）
    ⇒ 覆盖率必须是**独立字段**。

    这条当前是**绿的** —— 它的作用是护栏：将来谁想把 `degraded`
    改成覆盖率判断，本条会红。
    """
    行 = [("a", None), ("b", None), ("c", None)]      # 一条 score 都没有
    resp = _响应(tmp_path, monkeypatch, 行=行, name="z.db",
                 sort="score", limit=20)
    assert resp["status"] == "ok", f"查询本身应当成功，实际 {resp.get('status')}"
    assert resp["degraded"] is False, (
        "评分覆盖率 0% 不是降级 —— 查询成功了，只是没有评分。"
        "`degraded` 被 `emptyStateKind` 当故障分支读，"
        "改了会把「库里没评分」说成「系统降级了」")


# ── ⑥ 负控：夹具真的站在生产路径上，且连调两次不串味 ──────────

def test_判据走的是生产list_papers且不串味(tmp_path, monkeypatch):
    """负控：若 `list_papers` 对夹具库报错或返回空，本文件其余用例
    会因「排序表是空的」而**全部恒绿**。

    第二段是**串味检测**：`_connect` 若缓存了连接，第二个库的查询
    会读到第一个库的数据 ⇒ 判据会悄悄测错东西。
    """
    r1 = _响应(tmp_path, monkeypatch, sort="score", limit=20)
    assert len(r1["papers"]) == 5, (
        f"夹具库排不出 5 行 ⇒ 本文件其余判据会恒绿（实际 {len(r1['papers'])}）")
    assert r1["total"] == 5

    行2 = [("x1", "3.0"), ("x2", "4.0")]
    r2 = _响应(tmp_path, monkeypatch, 行=行2, name="u.db",
               sort="score", limit=20)
    assert _序(r2) == ["x2", "x1"], (
        f"第二个库返回了 {_序(r2)} ⇒ `db_path` patch 或 `_connect` "
        f"在串味（连接被缓存），后续判据会悄悄测错库")


# ── ⑦ 没有 score 的必须沉底（护栏，docstring 别再瞎说） ──────

def test_缺score的沉底而不是混进来(tmp_path, monkeypatch):
    """护栏。

    ⚠⚠ 第一版的 docstring 写「现在会排在前 2/3 里」—— **那是错的**，
    实测把 `_order_by` 里的 `(… IS NULL) ASC` 整项删掉，结果不变
    （SQLite 在 `DESC` 下本来就把 NULL 放最后）⇒ 这条对「NULL 处理」
    那个机制**没有鉴别力**，它测的其实是「别被 NULL 顶到榜首」。
    ⇒ 保留它当护栏可以，但别再宣称它在杀某个 bug。
    """
    resp = _响应(tmp_path, monkeypatch, sort="score", limit=20)
    序 = _序(resp)
    assert 序[-1] == "n1", f"没有 score 的论文必须沉底，实际 {序}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))