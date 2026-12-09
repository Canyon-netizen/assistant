# -*- coding: utf-8 -*-
"""自动入库链路：**扫到的论文必须真的进库**，不能被自己的 seen 跳过。

## 这条判据补的是什么洞（2026-10-17 审计 `.runtime/audit-collection.md` §2.1）

`paper_scans._execute` 在 automatic 扫描后调 `arxiv_pull_api.start_from_scan`
把扫到的论文入库。整条链路上 `run_pull(seen=…)` 的 seen 是**跳过**语义
（`skills/arxiv_daily.fetch_new_detailed`：`known = set(seen or [])` →
`if aid in known: continue`）。

而修复前 `start_from_scan` 把**本次扫到的 id** 当 seen 传进去 ——
自动路径恰好跳过它要入库的那批。审计实测：

    seen=[]            → fetched=1 / 入库 1
    seen=["2601.00001"] → fetched=0 / ingest {} / ok=False

⇒ 自动入库**空转**。原有的 `tests/scripts/test_arxiv_pull_auto_ingest.py`
只断言「seen 传到底」，没有一条要求「扫描到的论文真的入库」⇒ 假绿。

## 本文件钉的是**行为**，不是参数

这里不用桩替掉整条入库链：用**真的** `start_from_scan` → `start_many` →
`_run` → `db.arxiv_pull.run_pull` → `ingest_arxiv`，只把两个外部边界
（arXiv 查询 / PDF 下载）换成假实现，打到**临时论文库**，最后断言
`papers` 表里真有那一行。参数传没传是顺手，**行有没有落库才是判据**。

⚠ 另有一条**反向证明**（`test_把目标当seen就会空转…`）：同一套假边界下，
`seen=[目标]` 时 fetched=0、库里 0 篇。它保证「主判据不是恒绿」——
若哪一天假边界坏掉、seen 根本不起作用，那条会先红。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

_TARGET = "2601.00001"
_HISTORICAL = "2512.00009"
_ABSTRACT = ("This paper studies activation steering for large language "
             "models and reports controlled experiments. " * 4)


def _paper(aid: str) -> dict:
    """`skills/arxiv_search.run` 会返回的那种形状（`ingest_arxiv` 消费它）。"""
    return {
        "arxiv_id": aid,
        "title": "论文 " + aid,
        "abstract": _ABSTRACT,
        "authors": ["Alice Zhang"],
        "published": "2026-01-02T00:00:00Z",
        "categories": ["cs.LG"],
        "pdf_url": "https://arxiv.org/pdf/%s" % aid,
        "arxiv_url": "https://arxiv.org/abs/%s" % aid,
    }


def _write_config(path: Path, seen: dict) -> None:
    """模拟 `daily_papers.scan_once` 收尾后的配置：**本轮 id 已被合并进 seen**。"""
    path.write_text(json.dumps({"version": 1, "subscriptions": {},
                                "seen": seen}, ensure_ascii=False),
                    encoding="utf-8")


def _paper_ids(db_path: Path) -> dict:
    con = sqlite3.connect(str(db_path))
    try:
        return {row[0] for row in con.execute("SELECT id FROM papers")}
    finally:
        con.close()


def _wait(api, timeout: float = 15.0) -> dict:
    """等后台拉取线程结束（`start_from_scan` 只起线程、立即返回）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = api.JOB.payload()
        if payload["status"] not in {"idle", "running"}:
            return payload
        time.sleep(0.01)
    pytest.fail("拉取线程 %.1fs 未结束：%r" % (timeout, api.JOB.payload()))


@pytest.fixture
def env(tmp_path, monkeypatch):
    """把自动入库链路的**外部边界**全部换掉：arXiv 查询、PDF 下载、库路径、单例。"""
    import app.backend.arxiv_pull_api as api
    import app.backend.daily_papers as dp
    import db.arxiv_pull as pull_mod

    db_path = tmp_path / "papers.db"
    from db import connect
    connect(str(db_path)).close()          # 建 schema（真 ingest 要写 papers/chunks）

    cfg = tmp_path / "arxiv_daily.json"
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(cfg))
    # ⚠ 路由到临时库：绝不能让判据写用户真库
    monkeypatch.setattr(api, "_papers_db", lambda: str(db_path))
    # ⚠ 模块级 JOB 单例是跨用例污染源；换一次性的
    monkeypatch.setattr(api, "JOB", api._PullState())

    monkeypatch.setattr(
        dp, "load_subscriptions",
        lambda *a, **k: [{"name": "steering",
                          "keywords": ["activation steering"],
                          "categories": [], "max_results": 5, "enabled": True}],
        raising=True)

    # ⚠ run_pull 内部是 `from db.arxiv_source import fetch_fulltexts`（调用时取），
    #   所以补丁打在模块属性上就生效；否则会自动真下 PDF。
    import db.arxiv_source as source
    monkeypatch.setattr(
        source, "fetch_fulltexts",
        lambda papers, **kw: ({}, {"attempted": 0, "ok": 0,
                                   "cached": 0, "errors": []}),
        raising=True)

    return api, db_path, cfg, pull_mod, tmp_path


def _runner(papers: list, calls: list):
    """假 arXiv 查询：记录检索式，原样返回给定论文。"""
    def run(**kw):
        calls.append(kw.get("query"))
        return [dict(p) for p in papers]
    return run


def test_扫描到的论文真的入库_且不被seen跳过(env, monkeypatch):
    """核心判据：automatic 扫描到的论文 → `papers` 表里真有它。

    同时钉住 seen 的**正确语义**：
      * 本轮目标不得出现在 seen 里（否则 fetched=0 / 空转）；
      * 历史上的 id 仍然在 seen 里（否则每天重抓同一批）。
    """
    api, db_path, cfg, pull_mod, _tmp = env
    # scan_once 收尾会把本轮扫到的 id 合并进历史 ⇒ 配置里目标**已经在** seen 了。
    # 这正是最容易修错的地方：直接拿订阅历史当 seen，目标又会被跳过。
    _write_config(cfg, {"steering": [_HISTORICAL, _TARGET]})

    queries = []
    monkeypatch.setattr("skills.research.arxiv_search.run",
                        _runner([_paper(_HISTORICAL), _paper(_TARGET)], queries),
                        raising=True)

    seen_passed = []
    real_run_pull = pull_mod.run_pull

    def spy_run_pull(conn, subscription, **kw):
        seen_passed.append(kw.get("seen"))
        return real_run_pull(conn, subscription, **kw)

    monkeypatch.setattr(pull_mod, "run_pull", spy_run_pull, raising=True)

    out = api.start_from_scan({"papers": [{"id": "arxiv:" + _TARGET,
                                           "title": "论文 " + _TARGET}]})
    assert out["status"] == "ok", out
    payload = _wait(api)

    # ① 行为：拉取任务真的成功、真的入库了 1 篇
    assert payload["status"] == "done", payload
    assert payload["ingested"] == 1, (
        "本轮扫描到 1 篇，自动入库却报告 ingesting=%r —— 空转" % payload["ingested"])

    # ② 行为：临时库里**真有**这篇论文
    ids = _paper_ids(db_path)
    assert _TARGET in ids, (
        "扫描到的论文没有进 papers 表（actual ids=%r）—— "
        "自动入库空转，扫描结果停在通知里" % (ids,))
    # ③ 历史 seen 仍然生效：上一轮已告知过的论文不再抓/入库
    assert _HISTORICAL not in ids, (
        "历史 seen 里的论文又被入库了 ⇒ 去重没生效（每天重抓同一批）")

    # ④ seen 语义：目标被减掉，历史保留
    assert len(seen_passed) == 1, "run_pull 调用次数不对：%r" % (seen_passed,)
    seen = seen_passed[0] or []
    assert _TARGET not in seen, (
        "本轮目标被当成 seen 传给 run_pull ⇒ fetch_new_detailed 会跳过它，"
        "自动入库空转（seen=%r）" % (seen,))
    assert _HISTORICAL in seen, (
        "历史 seen 没有传下去 ⇒ 去重失效（seen=%r）" % (seen,))
    # ⑤ 真的查过 arXiv（不是空跑）：假 runner 至少被调用一次
    assert queries, "假 arXiv runner 一次都没被调用 —— 拉取根本没发生"


def test_把目标当seen就会空转_证明判据真的能抓到这个洞(env, monkeypatch):
    """**反向证明**：同一套假边界下，seen 含本轮目标 ⇒ fetched=0、0 篇入库。

    ⚠ 没有这一条，「扫描到的论文真的入库」可能在**假边界根本不看 seen** 时
    也全绿 —— 那就又变成一条测不到东西的判据。
    """
    _api, db_path, _cfg, pull_mod, _tmp = env
    queries = []
    runner = _runner([_paper(_TARGET)], queries)

    from db import connect
    conn = connect(str(db_path))
    try:
        report = pull_mod.run_pull(
            conn, {"name": "steering", "keywords": ["activation steering"],
                   "max_results": 5},
            seen=[_TARGET],                 # ← 修复前的错误语义
            download_fulltext=False, embed=False,
            arxiv_runner=runner, min_interval=0)
    finally:
        conn.close()

    assert report["fetched"] == 0, (
        "把目标放进 seen 后仍 fetched=%r —— 说明这套假边界没走 seen 跳过语义，"
        "主判据会假绿" % report["fetched"])
    assert report["ok"] is False, report
    assert _paper_ids(db_path) == set(), (
        "目标在 seen 里却被入库了：seen 跳过语义没生效，反向证明失效")


def test_订阅历史里的目标也必须被减掉(env):
    """单元级护栏：无论历史里有没有目标，`_seen_history_excluding` 都要减掉它。"""
    api, _db_path, cfg, _pull_mod, _tmp = env
    _write_config(cfg, {"steering": [_HISTORICAL, _TARGET]})
    assert api._seen_history_excluding([_TARGET]) == [_HISTORICAL]

    # 配置损坏 ⇒ 宁可不去重，也不能把本轮目标当历史（原 bug 的方向）
    cfg.write_text("{broken", encoding="utf-8")
    assert api._seen_history_excluding([_TARGET]) is None


def test_本轮没有目标时历史照常保留(env):
    """扫描结果为空/无 id 时 seen 不应被清空（历史去重仍在）。"""
    api, _db_path, cfg, _pull_mod, _tmp = env
    _write_config(cfg, {"steering": [_HISTORICAL]})
    assert api._seen_history_excluding([]) == [_HISTORICAL]
