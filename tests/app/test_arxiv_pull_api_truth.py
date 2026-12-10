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
import inspect
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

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

def test_入库后必须区分全文与摘要(api, tmp_path, monkeypatch):
    """⚠⚠ 本轮最重要的一个发现。

    实测（真打副本库，smoke 订阅 `fulltext_limit=1`）：
        fetched=20  fulltext.downloaded=1  ingest: papers=20, chunks=75
    入库 20 篇里 **18 篇只有 1 块 = 仅摘要**，只有 **2 篇** 是真全文。
    原因：`fulltext_limit` 只限**下载**，而 `ingest_arxiv` 照单全收；
    没有全文时它用**摘要**建 1 块兜底。
    这是**既有行为**（不是本模块引入的），但本模块是第一个把它
    暴露给界面的地方 ⇒ 差异必须由本层报出来。
    """
    db = tmp_path / "papers.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    # 3 篇：2 篇多块（有全文）、1 篇单块（仅摘要）
    for i, n in enumerate(("a", "b", "c")):
        con.execute("INSERT INTO papers VALUES (?,?)", (n, now))
        for s in range(2 if i < 2 else 1):
            con.execute("INSERT INTO chunks VALUES (?,?,?)", (n, s, "x" * 100))
    con.commit()
    con.close()

    from core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: db)

    api.JOB.ingested = 3
    api.JOB.started_at = time.time()
    p = api.JOB.payload()
    assert p["with_fulltext"] == 2, f"全文篇数算错：{p.get('with_fulltext')}"
    assert p["abstract_only"] == 1, f"摘要篇数算错：{p.get('abstract_only')}"
    assert "只有 2 篇拿到全文" in p["notice"]


def test_负控_全是全文时不该说有摘要(api, tmp_path, monkeypatch):
    db = tmp_path / "p2.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    con.execute("INSERT INTO papers VALUES ('a', ?)", (now,))
    for s in range(5):
        con.execute("INSERT INTO chunks VALUES ('a',?,?)", (s, "x"))
    con.commit()
    con.close()
    from core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: db)
    api.JOB.ingested = 1
    api.JOB.started_at = time.time()
    p = api.JOB.payload()
    assert p["with_fulltext"] == 1
    assert p["abstract_only"] == 0
    assert "仅含摘要" not in p.get("notice", "")


def test_没入库时不谎报全文篇数(api):
    """ingested=0 时不该出现 with_fulltext / notice。"""
    p = api.JOB.payload()
    assert "with_fulltext" not in p
    assert "notice" not in p


def test_未做embedding时语义就绪必须说false(api, tmp_path, monkeypatch):
    """`db.arxiv_source._replace_chunks` 是 `except Exception: vecs = None`
    **静默**降级的（只有 stdout 一行）⇒ 这一层必须由本层说出来。"""
    db = tmp_path / "p3.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    con.execute("INSERT INTO papers VALUES ('a', ?)", (now,))
    for s in range(3):
        con.execute("INSERT INTO chunks VALUES ('a',?,?)", (s, "x"))
    con.commit()
    con.close()
    from core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: db)
    api.JOB.ingested = 1
    api.JOB.started_at = time.time()
    p = api.JOB.payload()
    assert p["semantic_ready"] is False
    assert "bge-m3" in p["notice"]


# ============================================================
# 5. 两个时区/类型坑
# ============================================================

def test_时间窗口用utc_不用本地时区(api, tmp_path, monkeypatch):
    """⚠⚠ 两个坑叠在一起，每一个都让全文篇数**静默变 0**：

    实测 `papers.added_at` = TEXT `'2026-10-06 05:52:54'`（`typeof` = 'text'），
    而本机当时本地时间是 13:52 —— **差 8 小时，说明存的是 UTC**。
      ① 当成 unix 秒比 → 恒不匹配
      ② 用 `time.strftime`（本地时区）比 → 窗口偏 8 小时，恒不匹配

    两者都**不报错**，只是把「2 篇有全文」说成「0 篇」，
    而界面照样显示「已入库 20 篇」。
    """
    db = tmp_path / "p4.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    # 故意写一个「本地时区之外」的 UTC 时刻
    con.execute("INSERT INTO papers VALUES ('a', '2026-01-01 03:00:00')")
    for s in range(3):
        con.execute("INSERT INTO chunks VALUES ('a',?,?)", (s, "x"))
    con.commit()
    con.close()
    from core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: db)
    # 固定同一时刻，并让此模块里的本地时间固定比 UTC 快 8 小时。
    # CI 即使使用 UTC，退回本地时间的实现也会把这篇论文排除。
    api.JOB.started_at = datetime(2026, 1, 1, 3, tzinfo=timezone.utc).timestamp()

    def localtime(timestamp=None):
        instant = api.JOB.started_at if timestamp is None else timestamp
        return time.gmtime(instant + 8 * 3600)

    def strftime(format_string, value=None):
        return time.strftime(format_string, localtime() if value is None else value)

    monkeypatch.setattr(api, "time", SimpleNamespace(
        gmtime=time.gmtime, localtime=localtime, strftime=strftime,
    ))
    assert api.JOB._count_with_fulltext() == 1, \
        "UTC/本地时区搞混了：这个数会静默变 0"


def test_added_at若被写成unix整数就会静默漏掉(api, tmp_path, monkeypatch):
    """负控：证明上一条真的在防「把 `added_at` 当 unix 秒」这个错。

    SQLite 的 `>=` 对 TEXT 列走**字符串比较**：`'2026-01-01 03:00:00' >= '1767…'`
    成立（`'2' > '1'`），所以「当 unix 比」在这种数据下**碰巧能用**。
    真正会翻车的是反过来：若哪天有人把 `added_at` 改成存整数时间戳
    （看起来更「规范」），按字符串 cutoff 去比就永远不匹配 ⇒
    全文篇数静默变 0，而界面照样显示「已入库 N 篇」。
    """
    db = tmp_path / "p5.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at INTEGER)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    con.execute("INSERT INTO papers VALUES ('a', ?)", (int(time.time()),))
    for s in range(3):
        con.execute("INSERT INTO chunks VALUES ('a',?,?)", (s, "x"))
    con.commit()
    con.close()
    from core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: db)
    api.JOB.started_at = time.time()
    # 当前实现按 UTC 字符串比 → 与整数列不匹配 → 0。
    # 断言的是「这个口径对整数列会漏」，从而把「列类型」这条依赖钉住。
    assert api.JOB._count_with_fulltext() == 0, \
        "added_at 变成整数列后，这个数不该还返回非 0（否则说明口径已换）"


def test_全库口径不能被当成本轮口径(api, tmp_path, monkeypatch):
    """⚠ 库里本来就有 788 篇多块的；把它们算进来会得出
    「with_fulltext=788 > ingested=20」这种荒谬结果。"""
    db = tmp_path / "p6.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    old = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 86400 * 30))
    new = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    for i in range(5):                      # 5 篇旧的（30 天前）
        con.execute("INSERT INTO papers VALUES (?,?)", (f"old{i}", old))
        for s in range(3):
            con.execute("INSERT INTO chunks VALUES (?,?,?)", (f"old{i}", s, "x"))
    con.execute("INSERT INTO papers VALUES ('new1', ?)", (new,))   # 1 篇本轮
    for s in range(3):
        con.execute("INSERT INTO chunks VALUES ('new1',?,?)", (s, "x"))
    con.commit()
    con.close()
    from core import paths as paths_mod
    monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: db)
    api.JOB.started_at = time.time()
    assert api.JOB._count_with_fulltext() == 1, "把 30 天前的 5 篇也算进本轮了"


# ============================================================
# 6. 库路径不许硬编码
# ============================================================

def test_库路径走data_path不硬编码(api, monkeypatch):
    """⚠ 写死 `memory_store/papers.db` 的话，打包版会写到 .app 里去
    （`data_root()` 在 frozen 时是 `~/Library/Application Support/`）。"""
    src = inspect.getsource(api)
    assert 'data_path("papers.db")' in src
    assert "memory_store/papers.db" not in src
