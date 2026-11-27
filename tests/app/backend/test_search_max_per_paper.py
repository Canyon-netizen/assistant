#!/usr/bin/env python3
# tests/app/backend/test_search_max_per_paper.py
#
# `/search` 端点的 `max_per_paper` 透传（2026-10-02 补）。
#
# 为什么值得单独一组用例：这个参数在 `PaperRetriever.retrieve()` 里
# 从 2026-10-01 就存在，但**全仓零调用方** —— 路由、skills、前端都没传它。
# 「每篇最多贡献 N 条」写了但没人调得到，与本轮一直在清的
# 「声明了却没兑现」是同一族失效的另一面。
#
# 而它接出来之前**曾经是有害的**：限额原先跑在 `[:top_k*2]` 截断之后，
# `max_per_paper=1` 时 14 个查询有 3 个凑不满 5 条。同一天修成
# 「截断前」之后才接出来 —— 否则等于把一个已知会饿死的开关交给用户。
#
# 实测差别（真实库 51958 块，14 查询 × top5）：
#     max_per_paper=0（默认）  不同论文数 3.7   凑不满 5 条 0/14
#     max_per_paper=1          不同论文数 5.0   凑不满 5 条 0/14
"""`/search` 的 max_per_paper 真的透传了吗。"""

import inspect
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import server as server_mod  # noqa: E402


class _Ctx:
    def __init__(self, retriever):
        self.retriever = retriever


class _记调用:
    """接受完整签名的替身，记下自己被怎么调用的。"""

    def __init__(self, hits=None, 支持限额=True):
        self.hits = list(hits or [{"paper_id": "p1", "title": "t", "text": "t"}])
        self.calls = []
        self.支持限额 = 支持限额

    def retrieve(self, query, top_k=5, **kw):
        self.calls.append({"query": query, "top_k": top_k, "kw": dict(kw)})
        if "max_per_paper" in kw and not self.支持限额:
            raise TypeError(
                "retrieve() got an unexpected keyword argument 'max_per_paper'")
        return list(self.hits)

    def index_status(self):
        return {"ok": True, "state": "ok", "detail": ""}


class _只有契约那两个参数:
    """严格按 `core.contracts.RetrieverLike` 的形状，不接任何 kwarg。"""

    def __init__(self):
        self.calls = []

    def retrieve(self, query, top_k=5):
        self.calls.append((query, top_k))
        return [{"paper_id": "p1", "title": "t", "text": "t"}]

    def index_status(self):
        return {"ok": True, "state": "ok", "detail": ""}


def _打(retriever, monkeypatch, **params):
    import core.app as core_app
    monkeypatch.setattr(core_app, "build_context", lambda *a, **k: _Ctx(retriever))
    app = server_mod.create_app()
    q = params.pop("q", "注意力机制")
    resp = TestClient(app).get("/search", params=dict(params, q=q))
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── 默认路径：逐位不变，且不传新 kwarg ──

def test_默认不传max_per_paper(monkeypatch):
    """契约 `RetrieverLike.retrieve(query, top_k=5)` 照旧被遵守。

    这不是防御性测试：实测无条件多传一个 kwarg 会让任何鸭子类型的
    检索器抛 TypeError —— `tests/app` 立刻 9 条红（其中 4 条是变异守卫）。
    """
    r = _只有契约那两个参数()
    d = _打(r, monkeypatch, top_k=3)
    assert r.calls == [("注意力机制", 3)], r.calls
    assert d.get("max_per_paper") == 0, "默认应回显 0（= 不限）"


# ── 传了就必须真的透传 ──

def test_传1就透传1(monkeypatch):
    r = _记调用()
    d = _打(r, monkeypatch, max_per_paper=1)
    assert r.calls and r.calls[0]["kw"] == {"max_per_paper": 1}, r.calls
    assert d["max_per_paper"] == 1


def test_传2也透传2(monkeypatch):
    r = _记调用()
    d = _打(r, monkeypatch, max_per_paper=2)
    assert r.calls[0]["kw"] == {"max_per_paper": 2}
    assert d["max_per_paper"] == 2


def test_回显的是实际生效值而不是用户传的值(monkeypatch):
    """传 -3 会被归 0；不说的话调用方无从知道「要 1 篇」是不是真的一篇。"""
    r = _记调用()
    d = _打(r, monkeypatch, max_per_paper=-3)
    assert d["max_per_paper"] == 0
    assert r.calls[0]["kw"] == {}, "归 0 之后不该再传这个 kwarg"


def test_传了但检索器不支持时报的是明确错误而不是静默无效(monkeypatch):
    """静默忽略是最坏的一种：用户以为按篇去重了，其实没有。"""
    r = _记调用(支持限额=False)
    d = _打(r, monkeypatch, max_per_paper=1)
    assert d["papers_state"] == "error", d
    assert "max_per_paper" in d["papers_error"], d["papers_error"]
    assert d["status"] in ("error", "partial"), d["status"]


# ── 结构性：参数得真的在路由签名上 ──

def test_路由签名上真的有这个参数():
    """否则上面几条可能是在测一个被绕过的实现。"""
    端点 = None
    for 路由 in server_mod.app.routes:
        if getattr(路由, "path", "") == "/search":
            端点 = 路由
            break
    assert 端点 is not None, "app.routes 里找不到 /search"
    形参 = inspect.signature(端点.endpoint).parameters
    assert "max_per_paper" in 形参, sorted(形参)
    assert 形参["max_per_paper"].default == 0, "默认值必须是 0（现有行为不变）"
