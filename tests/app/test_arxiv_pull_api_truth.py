"""守卫：「把订阅的新论文拉进论文库」这个触发口不许撒谎。

## 背景（2026-10-06 接上 `68ce49e` 之后查出来的断点）

每日扫论文接上后，下一个断点立刻暴露：**扫到的论文在应用里读不了全文** ——
`daily_papers` 每条只给 title/abstract/url，界面上只能点开 arxiv.org 网页。

而**能力早就齐了**（实测 `db/arxiv_pull.run_pull`）：
`fetched=1 → fulltext.downloaded=1 → ingest: papers=1, chunks=87`，784 篇实证。
缺的只是一个 HTTP 入口 —— 本模块就是那个入口。

## 本文件钉的五件事

1. **触发口真的存在**（路由注册 + 三个端点）
2. **没有订阅不造订阅** —— 报「当前订阅是哪些」，不静默建一个
3. **进度不撒谎** —— ⚠ `run_pull` **不转发** `progress` 给
   `ingest_arxiv`/`fetch_fulltexts`（`db/arxiv_pull.py:238`），
   而那两处回调是**位置参数**不是事件 dict ⇒ 任何基于回调的进度条
   **永远是 0/0**。所以进度只能从返回值结算
4. **「入库 N 篇」≠「N 篇有全文」** —— 实测 `fulltext_limit=1` 时
   入库 20 篇里 **18 篇只有摘要**（1 块）、只有 2 篇是真全文（多块）。
   `fulltext_limit` 只限**下载**，不限**入库**
5. **两个时区/类型坑**（本轮自己踩的）：
   `papers.added_at` 是 **TEXT `YYYY-MM-DD HH:MM:SS`** 且是 **UTC**。
   按 unix 秒比 → 恒 0；按本地时区比 → 偏 8 小时，恒 0。
   **两个都不报错**，只是把「2 篇有全文」说成「0 篇有全文」

## 跑法
    .venv/bin/python -B -m pytest tests/app/test_arxiv_pull_api_truth.py -q
"""
import ast
from contextlib import closing
import inspect
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def api():
    import importlib
    m = importlib.import_module("app.backend.arxiv_pull_api")
    m.JOB.__init__()          # 每条用例从干净状态开始
    return m


# ============================================================
# 1. 触发口真的存在
# ============================================================

def test_触发口已注册到server():
    src = (ROOT / "app/backend/server.py").read_text(encoding="utf-8")
    assert "arxiv_pull_api" in src, "新模块没有接进 _register_module_routes"
    assert "register_arxiv_pull_routes" in src


def test_三个端点都在():
    src = (ROOT / "app/backend/arxiv_pull_api.py").read_text(encoding="utf-8")
    for path in ("/api/arxiv/pull/status", "/api/arxiv/pull/start",
                 "/api/arxiv/pull/cancel"):
        assert path in src, f"缺端点 {path}"


def test_用的是现成能力_而不是另写一条下载链路(api):
    """⚠ 钉住「复用 `run_pull`」这件事。

    本轮第一版准备另写「下载 PDF → `indexer.pipeline.index_pdf` → 入库」，
    技术上**实测能跑通**（真下 2.2MB PDF、真入库 30 块）。
    那是错的：它会写出 `source="manual"` 的论文、走 `chunk_by_section`
    而不是 arxiv 链路自己的 `_replace_chunks` ⇒ 同一份库两套写入路径。

    ⚠ 只扫**代码行**：本文件的 docstring 里就写着 `index_pdf`（解释为什么
      不用它），扫全文会把自己判红 —— 第一版就是这么翻车的。
    """
    code = [ln for ln in inspect.getsource(api).splitlines()
            if not ln.strip().startswith("#")]
    code = [ln for ln in code if "index_pdf" not in ln or "indexer.pipeline" not in ln]
    body = "\n".join(code)
    # 去掉 docstring 段（模块头 + 各函数头）后再查
    tree = ast.parse(inspect.getsource(api))
    called = {n.func.id for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    called |= {n.func.attr for n in ast.walk(tree)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "run_pull" in called, "没有调 run_pull"
    assert "index_pdf" not in called, "另起了一条写入路径（会写 source='manual'）"
    assert body is not None


def test_跑的是真arxiv能力(api):
    import db.arxiv_pull as ap
    assert hasattr(ap, "run_pull")
    assert callable(ap.run_pull)


# ============================================================
# 2. 没有订阅不造订阅
# ============================================================

def test_启动时缺订阅名直接报错(api):
    """⚠ 不静默拿第一个订阅顶替，也不造一个。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    c = TestClient(app)
    r = c.post("/api/arxiv/pull/start", json={})
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "error"
    assert "name" in d["reason"] or "订阅名" in d["reason"]


def test_不存在的订阅名报错并列出当前订阅(api, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import app.backend.daily_papers as dp
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "smoke", "keywords": "transformer",
                                          "categories": [], "max_results": 20}])
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    c = TestClient(app)
    d = c.post("/api/arxiv/pull/start", json={"name": "不存在"}).json()
    assert d["status"] == "error"
    assert "smoke" in d["reason"], "没告诉用户当前有哪些订阅"


def test_负控_存在该订阅时不该报错(api, monkeypatch):
    """正负控成对：状态判据不能对所有输入都返回 error。"""
    import app.backend.daily_papers as dp
    seen = {}

    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "smoke", "keywords": "x",
                                          "categories": [], "max_results": 1}])
    monkeypatch.setattr(api, "start",
                        lambda sub, **kw: seen.update(sub=sub, kw=kw)
                        or {"status": "running"})
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    c = TestClient(app)
    d = c.post("/api/arxiv/pull/start", json={"name": "smoke"}).json()
    assert d["status"] == "running"
    assert seen["sub"]["name"] == "smoke"


def test_同一个任务不允许并发(api):
    """⚠ 两个拉取同时跑会往同一份库写，且限速逻辑互相干扰。"""
    api.JOB.status = "running"
    out = api.start({"name": "x"})
    assert out["status"] == "running"
    assert "在跑" in out["reason"], f"没说明为什么拒绝：{out.get('reason')!r}"


# ============================================================
# 3. 进度不撒谎
# ============================================================

def test_进度只能来自返回值_不能靠progress回调(api):
    """⚠ 本轮自己写出的 bug。

    第一版按「`run_pull` 会转发 progress」写了回调；读完源码才发现
    `run_pull` 调 `ingest_arxiv`/`fetch_fulltexts` 时**两个都没传 progress**
    （`db/arxiv_pull.py:238`），而那两处回调签名是**位置参数**
    （`progress(added, chunks_n, skipped, updated)` /
    `progress(n, ok+cached, len(errors))`），不是事件 dict。
    ⇒ 那个回调**永远不会被调用**，界面会一直显示 0/0
    —— 一个「看起来在跑」的死进度条。
    """
    src = inspect.getsource(api)
    assert "progress=" not in src, "又传了个不会被调用的 progress 回调"
    assert "report = run_pull(" in src, "进度应从 run_pull 的返回值取"


def test_空闲时状态是idle_不是done(api):
    """⚠ `idle`（还没拉过）与 `done + ingested 0`（拉过但没入库）必须不同。"""
    p = api.JOB.payload()
    assert p["status"] == "idle"
    assert p["ingested"] == 0
    assert p["started_at"] is None


def test_状态接口不谎报成功(api):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    c = TestClient(app)
    d = c.get("/api/arxiv/pull/status").json()
    assert d["status"] == "idle"
    assert d.get("ingested", 0) == 0


def test_取消只在有任务时生效(api):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    c = TestClient(app)
    d = c.post("/api/arxiv/pull/cancel").json()
    assert d["status"] == "error", "没任务时不该报取消成功"
    assert d["reason"]


def test_运行中可请求取消(api):
    api.JOB.status = "running"
    assert api.JOB.cancel() is True
    api.JOB.status = "idle"
    assert api.JOB.cancel() is False


# ============================================================
# 4. 「入库 N 篇」≠「N 篇有全文」
# ============================================================

def test_没入库时不谎报全文篇数(api):
    status = api.JOB.payload()
    assert "with_fulltext" not in status
    assert "notice" not in status


def test_missing_receipt_does_not_claim_every_paper_is_abstract_only(api):
    api.JOB.reset("receipt unavailable")
    api.JOB.ingested = 1
    status = api.JOB.payload()
    assert "with_fulltext" not in status
    assert "abstract_only" not in status
    assert "拆分未能确认" in status["notice"]


# ============================================================
# 6. 库路径不许硬编码
# ============================================================

def test_库路径与工作台读取的是同一个库(api, tmp_path, monkeypatch):
    from app.backend.library import db_path

    path = tmp_path / "configured.sqlite3"
    monkeypatch.setenv("PAPERS_DB", str(path))
    assert Path(api._papers_db()) == db_path() == path


def _arxiv_paper(arxiv_id, abstract="An abstract."):
    return {"arxiv_id": arxiv_id, "title": "A study " + arxiv_id, "abstract": abstract,
            "authors": ["A. Author"], "published": "2026-05-01"}


def _run_import(api, tmp_path, monkeypatch, batches, *, path=None):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from db import arxiv_source
    from skills.research import arxiv_daily

    path = path or tmp_path / "papers.db"
    monkeypatch.setattr(api, "_papers_db", lambda: str(path))
    monkeypatch.setattr(api, "state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(api, "_auto_tag_after_ingest", lambda *args: {"state": "skipped"})
    monkeypatch.setattr(arxiv_daily, "fetch_new_detailed", lambda sub, *a, **kw: (batches[sub["name"]][0], []))
    fulltexts = iter(batch[1] for batch in batches.values())
    monkeypatch.setattr(arxiv_source, "fetch_fulltexts", lambda *a, **kw: (next(fulltexts), {}))

    api.JOB.reset("test")
    api._run([{"name": name} for name in batches], fulltext_limit=None, embed=False, db_path=str(path))

    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    with TestClient(app) as client:
        payload = client.get("/api/arxiv/pull/status").json()
        api.JOB.__init__()
        recovered = client.get("/api/arxiv/pull/status").json()
    return payload, recovered["last_run"]


def test_import_counts_indexed_content_for_only_this_job(api, tmp_path, monkeypatch):
    from db import connect
    from db.arxiv_source import ingest_arxiv

    path = tmp_path / "papers ?# receipts.db"
    other = "2605.10401v1"
    short = "2605.10402v1"
    abstract = "2605.10403v1"
    meta = "2605.10404v1"
    with closing(connect(str(path))) as conn:
        ingest_arxiv(conn, [_arxiv_paper(other)],
                     fulltexts={other: "Introduction\n\n" + "Other full text sentence. " * 500})
        count = conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id = ?", (other,)).fetchone()[0]
        assert count > 1

    status, last_run = _run_import(api, tmp_path, monkeypatch, {
        "new": ([_arxiv_paper(short), _arxiv_paper(abstract, "A long abstract. " * 500), _arxiv_paper(meta, "")],
                {short: "A short complete body."}),
    }, path=path)
    with closing(connect(str(path))) as conn:
        per_paper = dict(conn.execute("SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id"))
    assert per_paper[short] == 1
    assert per_paper[abstract] > 1
    assert status["status"] == "done"
    assert status["semantic_ready"] is False
    assert "仅有元数据" in status["notice"]
    for result in (status, last_run):
        assert result["ingested"] == 3
        assert result["with_fulltext"] == 1
        assert result["abstract_only"] == 1
        assert result["metadata_only"] == 1


def test_later_subscription_can_upgrade_new_paper_without_counting_old_update(api, tmp_path, monkeypatch):
    from db import connect
    from db.arxiv_source import ingest_arxiv

    path = tmp_path / "papers.db"
    added, existing = "2605.10501v1", "2605.10502v1"
    with closing(connect(str(path))) as conn:
        ingest_arxiv(conn, [_arxiv_paper(existing)])
    status, last_run = _run_import(api, tmp_path, monkeypatch, {
        "first": ([_arxiv_paper(added)], {}),
        "second": ([_arxiv_paper(added), _arxiv_paper(existing)],
                   {added: "New body.", existing: "Body for an existing paper."}),
    }, path=path)
    assert status["status"] == "done"
    for result in (status, last_run):
        assert result["ingested"] == 1
        assert result["with_fulltext"] == 1
        assert result["abstract_only"] == 0
    assert "仅含摘要" not in status.get("notice", "")
