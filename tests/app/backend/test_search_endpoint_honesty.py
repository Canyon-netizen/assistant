#!/usr/bin/env python3
# tests/app/backend/test_search_endpoint_honesty.py
#
# `/search` 端点的诚实性：论文检索失败时不能说成「查了，没有」。
#
# 背景（2026-10-01 实测）：旧实现把检索异常 `print` 到 stderr 就往下走，
# 最后照旧返回 `{"status": "ok"}`。把 `RuntimeError("papers.db 被锁死")`
# 喂进去，拿到的是：
#
#     status=ok  papers=[]  papers_available=true
#
# 「ok」+「有 0 条」+「论文库可用」= 界面读成「我查过库里了，没有」。
# 在科研场景里这会把作者直接推向「这个方向没人做过」的错误结论 ——
# 而真相是库崩了。
#
# 另外旧表达式 `"papers_available": bool(papers) or retriever is not None`
# 的后半句只说明「有那个对象」，检索抛异常时它照样为真。
"""`/search` 端点必须说清这次到底发生了什么。"""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ── 替身：只桩「论文库」，被测的端点逻辑本身一点没桩 ──

class _Retr:
    """按剧本演的 PaperRetriever。

    真实的 PaperRetriever.retrieve() 在库锁住 / 索引没建 / 查询语法错时
    抛异常或返回 []，现象和「真没命中」一样 —— 这正是要区分的。
    """

    def __init__(self, hits=None, boom=False, probe=None):
        self.hits = list(hits or [])
        self.boom = boom
        self._probe = probe or {"ok": True, "state": "ok", "detail": ""}
        # ⚠ 2026-10-03 加：记录端点**实际传进来**的 top_k。
        #   `top_k` 当年从没被夹过，负数原样进 `retrieve()` 的 `[:top_k*2]`
        #   （真库实测 top_k=-1 → 46 条 / 70KB；top_k=-100 → 0 条）。
        self.seen_top_k = None

    def retrieve(self, query, top_k=5):
        self.seen_top_k = top_k
        if self.boom:
            raise RuntimeError("papers.db 被锁死：disk I/O error")
        return list(self.hits)

    def index_status(self):
        return dict(self._probe)


class _Ctx:
    def __init__(self, retriever):
        self.retriever = retriever


def _get(retriever, monkeypatch):
    """装好假 ctx 后打一次 /search，返回响应体。"""
    return _get_with(retriever, monkeypatch)


def _get_with(retriever, monkeypatch, **params):
    p = {"q": "扩散模型 可控生成"}
    p.update(params)
    import core.app as core_app
    from app.backend import server as server_mod

    monkeypatch.setattr(core_app, "build_context",
                        lambda *a, **k: _Ctx(retriever))
    app = server_mod.create_app()
    resp = TestClient(app).get("/search", params=p)
    assert resp.status_code == 200, resp.text
    return resp.json()


ONE_HIT = [{"paper_id": "p1", "title": "可控扩散生成", "text": "…",
            "score": 0.9, "match": "exact", "source": "fts"}]


# ── 故障：检索抛异常 ──

def test_检索抛异常不许报ok(monkeypatch):
    """这是本文件最要紧的一条。

    旧行为：status=ok + papers=[] + papers_available=true。
    """
    d = _get(_Retr(boom=True), monkeypatch)
    assert d["status"] != "ok", "检索炸了却报 ok：%r" % d
    assert d["papers_state"] == "error", d
    assert d["papers_error"] and "disk I/O error" not in d["papers_error"], d
    assert d["papers"] == []


def test_检索抛异常时papers_available必须为假(monkeypatch):
    """旧表达式的后半句 `retriever is not None` 在这里恒为真，
    于是「库崩了」被报成「库可用，只是没命中」。"""
    d = _get(_Retr(boom=True), monkeypatch)
    assert d["papers_available"] is False, (
        "retriever 对象存在 ≠ 这次检索成功了：%r" % d)


# ── 索引不可用 vs 真没命中 ──

def test_索引不可用与真没命中必须能区分(monkeypatch):
    """这两种都是 0 条，但修法完全相反：一个是重建索引，一个是正常结果。

    合并成同一个空数组，就是「把没查说成查了没有」。
    """
    healthy = _get(_Retr(hits=[]), monkeypatch)
    broken = _get(_Retr(hits=[], probe={"ok": False, "state": "stale",
                                        "detail": "有 chunk 但 FTS 一行都没有"}),
                  monkeypatch)
    assert healthy["papers_state"] == "empty", healthy
    assert broken["papers_state"] == "no_index", broken
    # 真没命中是正常结果；索引不可用是故障，不许一起读成 ok
    assert healthy["status"] == "ok"
    assert broken["status"] != "ok"
    assert "FTS" in broken["papers_error"], broken


def test_库空要给可执行的下一步而不是一句存在性判断(monkeypatch):
    """首次运行是正常状态（status 仍是 ok），但必须说清怎么导入。"""
    d = _get(None, monkeypatch)
    assert d["papers_state"] == "no_db", d
    assert d["status"] == "ok", "库还没导入是正常状态，不该报故障：%r" % d
    assert "ingest_dpr.py" in d["papers_error"], d
    assert "papers.db" in d["papers_error"], d


def test_首次运行不报故障但也不能说成查过(monkeypatch):
    """status=ok 只表示「没有东西崩了」，不表示「查过、库里没有」。

    `papers_available` 必须是 False，否则和「真没命中」长得一样。
    """
    d = _get(None, monkeypatch)
    assert d["papers_available"] is False, d


# ── 正常路径不能被改坏 ──

def test_命中时状态正确(monkeypatch):
    d = _get(_Retr(hits=ONE_HIT), monkeypatch)
    assert d["status"] == "ok", d
    assert d["papers_state"] == "ok", d
    assert d["papers_available"] is True, d
    assert len(d["papers"]) == 1
    assert d["papers"][0]["paper_id"] == "p1"


def test_命中时不该带任何错误说明(monkeypatch):
    """出错才给话可说。正常路径塞一句解释性文字就是在制造噪音。"""
    d = _get(_Retr(hits=ONE_HIT), monkeypatch)
    assert d["papers_error"] == "", d


def test_索引探针自己炸了也算不可用而不是空结果(monkeypatch):
    """index_status() 抛异常时不能退回「empty」——那等于没做探测。"""

    class _RetrNoProbe(_Retr):
        def index_status(self):
            raise sqlite_error

    class sqlite_error(Exception):
        pass

    d = _get(_RetrNoProbe(hits=[]), monkeypatch)
    assert d["papers_state"] == "no_index", d
    assert d["status"] != "ok", d


# ── 契约不倒退 ──

def test_状态词与chat的RETR词汇一致(monkeypatch):
    """两套词汇会让前端要写两套判断。钉住取值范围。"""
    from app.backend.chat import (RETR_OK, RETR_EMPTY, RETR_NO_DB,
                                 RETR_NO_INDEX, RETR_ERROR)
    allowed = {RETR_OK, RETR_EMPTY, RETR_NO_DB, RETR_NO_INDEX, RETR_ERROR}
    for retr in (_Retr(hits=ONE_HIT), _Retr(hits=[]), _Retr(boom=True), None):
        d = _get(retr, monkeypatch)
        assert d["papers_state"] in allowed, (
            "papers_state=%r 不在 chat.RETR_* 词汇表里" % d["papers_state"])


def test_空query仍然直接报错(monkeypatch):
    d = _get(_Retr(hits=ONE_HIT), monkeypatch)
    # 端点本身对空 q 的行为由既有测试覆盖；这里只确认没被本轮改坏
    assert d["query"] == "扩散模型 可控生成"


# ── top_k 夹取（2026-10-03）─────────────────────────────────────
#
# 兄弟参数 `max_per_paper` 当年就夹了（负数归 0），`top_k` **从没夹过**
# ⇒ 负数原样进 `retrieve()` 里的 `[:top_k * 2]`，走 Python 负切片语义。
# 真库实测（`q=attention mechanism`）：
#     top_k=5    →   5 条 /  6300 字节
#     top_k=-1   →  46 条 / 70110 字节   9.2 倍越界倾泻
#     top_k=-100 →   0 条 /     2 字节   静默清空
# 静默清空最毒：调用方读到 0 条会当成「我查过了，库里没有」。


def test_负top_k不许原样进检索器(monkeypatch):
    r = _Retr(hits=ONE_HIT)
    _get_with(r, monkeypatch, top_k=-1)
    assert r.seen_top_k is not None and r.seen_top_k >= 0, \
        "top_k=-1 原样传给了检索器（真库实测会返 46 条 / 70KB）：%r" \
        % r.seen_top_k


def test_负top_k归默认值而不是归零(monkeypatch):
    """⚠ 这一条钉的是**本轮改错过的那次**。

    第一版夹到 `TOP_K_MIN`（=0）—— 以为「负数就是超下界，夹到下界」。
    判据当场判红，因为 `top_k=0` 的含义是「不要结果」：
    ⇒ 夹到 0 只是把「意外清空」换成「预期清空」，**病没治好**，
      而调用方拿到 0 条照样会读成「库里没有」。
    ⇒ 负数是非法输入，归**默认值**（5）。
    """
    r = _Retr(hits=ONE_HIT)
    _get_with(r, monkeypatch, top_k=-100)
    assert r.seen_top_k == 5, \
        "top_k=-100 应当归默认 5（不是 0 —— 0 的含义是「不要结果」），实测 %r" \
        % r.seen_top_k


def test_超大top_k被夹到上限(monkeypatch):
    from indexer.search import TOP_K_MAX
    r = _Retr(hits=ONE_HIT)
    _get_with(r, monkeypatch, top_k=10 ** 7)
    assert r.seen_top_k == TOP_K_MAX, \
        "top_k=10**7 未被夹到上限 %d：%r" % (TOP_K_MAX, r.seen_top_k)


def test_夹取必须被说出来而不是静默(monkeypatch):
    """不回报的话，调用方无从知道自己那次「要 200 条」是不是真给了 200 条。"""
    d = _get_with(_Retr(hits=ONE_HIT), monkeypatch, top_k=-1)
    assert d.get("top_k_clamped") is True, \
        "top_k=-1 被夹了却没说：%r" % d.get("top_k_clamped")
    assert d.get("top_k") == 5, d.get("top_k")


def test_没夹的时候不许谎报被夹过(monkeypatch):
    d = _get_with(_Retr(hits=ONE_HIT), monkeypatch, top_k=5)
    assert d.get("top_k") == 5, d.get("top_k")
    assert d.get("top_k_clamped") is False, \
        "top_k=5 根本没夹，却报 clamped=True：%r" % d.get("top_k_clamped")


def test_响应里必须同时有生效值和被夹标志(monkeypatch):
    """`max_per_paper` 只回显生效值；`top_k` 多了个 clamped 标志。

    ⚠ 键不许缺：调用方用 `.get()` 拿不到时会把「没这个键」读成「没被夹」。
    """
    d = _get_with(_Retr(hits=ONE_HIT), monkeypatch)
    assert "top_k" in d, "响应里没有 top_k 键：%r" % sorted(d)
    assert "top_k_clamped" in d, "响应里没有 top_k_clamped 键：%r" % sorted(d)


@pytest.mark.parametrize(
    "query, bridge, unbridged",
    [
        ("注意力机制", "注意力机制", False),
        ("attention mechanism", "", False),
        ("怎么复现这个结果", "", True),
    ],
)
def test_search_reports_query_translation(monkeypatch, query, bridge, unbridged):
    response = _get_with(_Retr(hits=[]), monkeypatch, q=query)
    assert response["papers_state"] == "empty"
    assert response["zh_bridge"] == bridge
    assert response["zh_unbridged"] is unbridged


def test_search_reports_no_translation_without_retriever(monkeypatch):
    response = _get_with(None, monkeypatch, q="注意力机制")
    assert response["papers_state"] == "no_db"
    assert response["zh_bridge"] == ""
    assert response["zh_unbridged"] is False
