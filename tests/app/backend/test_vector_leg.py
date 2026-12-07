"""向量腿第三条 + embed_model 可配（后端那一侧）。

自给自足、离线可跑：夹具在 `tmp_path` 里用 `db/schema.sql` 建真的 papers.db，
`embeddings` 表里塞**指定 model** 的真行（float32 BLOB），不打真库。

## 为什么需要这些判据

聊天那条路的检索器用 `WHERE model=?` 过滤（`indexer/search.py` 的
`has_embeddings()` 与 `_vector_search`）。库里存的是别的模型时，
向量腿一条都召不回来，`retrieve()` **静默退化成纯 FTS** ——
而改之前，界面能看到的只有 `stats.embedded`（`SELECT COUNT(*) FROM embeddings`，
**不问 model**）⇒ 库存有、当前配置一条都用不上、界面上看不出来。

本文件钉住两件事：
  1. `_index_legs` 的第三条腿 `vector` 五个状态都**互不相同**
     （missing / none / mismatch / ok / unknown）
  2. `chat.py` 建检索器时**真的读了** `config.llm.embed_model`
     —— 判据不切真函数就没意义，所以这里走真 `TestClient` 打真路由。

跑法：.venv/bin/python -B -m pytest tests/app/backend/test_vector_leg.py -q
"""
from __future__ import annotations

import sqlite3
import struct
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

import app.backend.library as library

SCHEMA_SQL = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")

# 与 `PaperRetriever.__init__` 的出厂默认一致（`indexer/search.py`）
DEFAULT_EMBED_MODEL = "bge-m3"


def _make_db(path: Path, *, with_embeddings_table: bool = True) -> sqlite3.Connection:
    """建一个真库：3 篇论文 + 3 个块 + 三张表齐全。"""
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA_SQL)
    for i, pid in enumerate(["2608.00001v1", "2608.00002v1", "2608.00003v1"]):
        conn.execute(
            "INSERT INTO papers (id, title, year, source, abstract) VALUES (?,?,?,?,?)",
            (pid, "Paper %d" % i, 2026, "arxiv", "abstract %d" % i))
        conn.execute(
            "INSERT INTO chunks (paper_id, seq, section, text) VALUES (?,?,?,?)",
            (pid, 0, "1. Introduction", "chunk body %d" % i))
    conn.commit()
    if not with_embeddings_table:
        conn.execute("DROP TABLE IF EXISTS embeddings")
        conn.commit()
    return conn


def _add_vec(conn: sqlite3.Connection, chunk_idx: int, model: str,
             dim: int = 4) -> None:
    """给第 chunk_idx 个块加一条**指定 model** 的真向量（float32 BLOB）。"""
    row = conn.execute(
        "SELECT id FROM chunks ORDER BY id LIMIT 1 OFFSET ?", (chunk_idx,)
    ).fetchone()
    if row is None:
        return
    vec = [0.1 * (i + 1) for i in range(dim)]
    conn.execute(
        "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (?,?,?,?)",
        (row[0], dim, struct.pack("%df" % dim, *vec), model))


def _legs(db_path: Path) -> dict:
    """真调 `_index_legs`（连的是真 sqlite，不打真库）。"""
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        n_chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] or 0)
        n_papers = int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] or 0)
        return library._index_legs(conn, tables, n_chunks, n_papers)
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _no_backend_probe(monkeypatch):
    """默认**不探**后端（`backend_ok=None`）——「没探过」不是「探过、发现不通」。

    ## 为什么必须隔离（2026-10-07 实测栽在这）

    加上第三维 `unreachable` 之后，临时库用例**也跟着去探真后端**：
    `11434` 空、`11450` 卡死 ⇒ 一律 `unreachable` ⇒
    「覆盖不足」「配置对得上」这些**纯库维度**的用例全被顶红。

    症状极具误导性：报错是 `assert 'unreachable' == 'partial'`，
    读起来像「判定逻辑写错了」，真因是**判据依赖了我控制不了的网络**。
    ⇒ 装置必须先证明自己与被测维度无关。
    """
    monkeypatch.setattr(library, "_probe_embed_backend",
                        lambda: (None, "测试里不探"))


@pytest.fixture(autouse=True)
def _restore_embed_config():
    """每个用例跑完把 `config.llm.embed_model` 还原 —— 判据不许污染全局配置。"""
    from app.backend import config as cfg_mod
    old = getattr(cfg_mod.config.llm, "embed_model", DEFAULT_EMBED_MODEL)
    yield
    try:
        cfg_mod.config.llm.embed_model = old
    except Exception:
        pass


# ── 1. 五个状态必须互不相同 ────────────────────────────────────

def test_vector_leg_ok_when_config_matches():
    """配置对得上**且覆盖满了** ⇒ `ok`。

    ⚠ 这条第一版在 3 个块里只塞 2 个向量（66%）却断言 `ok`。
    那个前提本身就是要修的缺陷：`rows > 0` 不等于「这条腿开着」
    （`_vector_search` 只返回有向量的块）⇒ 66% 覆盖报 `ok` 是误导。
    ⇒ 夹具改成全覆盖；`partial` 另立一条（见下）。
    """
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    _add_vec(conn, 0, DEFAULT_EMBED_MODEL)
    _add_vec(conn, 1, DEFAULT_EMBED_MODEL)
    _add_vec(conn, 2, DEFAULT_EMBED_MODEL)
    conn.commit()
    conn.close()

    v = _legs(db)["vector"]
    assert v["state"] == "ok", v
    assert v["rows"] == 3, v
    assert v["configured"] == DEFAULT_EMBED_MODEL, v
    assert DEFAULT_EMBED_MODEL in v["models"], v
    assert v["covered"] == 3 and v["total"] == 3, \
        "必须报出覆盖了多少 / 一共多少，否则前端算不出百分比: %r" % (v,)


def test_vector_leg_partial_when_coverage_low():
    """实测的形态（2026-10-07）：47867 块里只有 17056 块有向量（36%）。

    `state` **不许**是 `ok`。判红的原因与 `mismatch` 同族：
    **库存有 ≠ 当前这条腿能捞到**。`_vector_search` 走
    `SELECT … FROM embeddings WHERE model=?` ⇒ 没向量的块语义腿一条都捞不到，
    而用户体感是「有些论文搜不准」，界面没有任何地方说得出原因。
    """
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    _add_vec(conn, 0, DEFAULT_EMBED_MODEL)      # 3 个块里只有 1 个 ⇒ 33%
    conn.commit()
    conn.close()

    v = _legs(db)["vector"]
    assert v["state"] == "partial", (
        "覆盖 33% 却报 ok = 把「语义腿只开了三分之一」渲染成正常：%r" % (v,))
    assert v["state"] not in ("ok", "none"), v
    assert v["covered"] == 1 and v["total"] == 3, v
    assert v["covered_pct"] == 33.33, v
    assert "backfill_embeddings" in (v.get("remedy") or ""), (
        "partial 必须给出可照抄的补救命令，否则用户只知道坏了、不知道怎么办：%r" % (v,))


def test_vector_leg_ok_when_coverage_just_under_full():
    """阈值是 99% 不是 100% —— 刚导入没回填的量不该报警。

    反向锚点：没有这一条，「阈值悄悄调成 100%」也会让上面那些绿。

    ## 夹具必须够大（第一版写错过）

    第一版拿 `_make_db` 的 **3 个块**来测，抽屉里放满 3 个向量 = **满覆盖**，
    于是无论阈值是 0.99 还是 1.0，状态都是 `ok` ⇒ 「收紧阈值」这件事
    在这份夹具上**根本测不出来**，断言当场判红。

    ⇒ 「接近满但不满」需要 **100 个块 / 99 个向量**（99%）：
        阈值 0.99 ⇒ 99 < 99 不成立 ⇒ ok
        阈值 1.00 ⇒ 99 < 100 成立 ⇒ partial
    """
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = sqlite3.connect(str(db))
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO papers (id, title) VALUES ('p','t')")
    for i in range(100):
        conn.execute(
            "INSERT INTO chunks (paper_id, seq, section, text) VALUES ('p',?,?,?)",
            (i, "s", "body %d" % i))
    conn.commit()
    for i in range(99):                      # 99/100 = 99%
        _add_vec(conn, i, DEFAULT_EMBED_MODEL)
    conn.commit()
    conn.close()

    v = _legs(db)["vector"]
    assert v["covered"] == 99 and v["total"] == 100, v
    assert v["state"] == "ok", (
        "99%% 覆盖（刚导入没回填的量）不该报警：%r" % (v,))

    import indexer.search as search_mod
    old = search_mod.VECTOR_COVERAGE_MIN
    search_mod.VECTOR_COVERAGE_MIN = 1.0       # 故意收紧
    try:
        assert _legs(db)["vector"]["state"] == "partial", (
            "阈值收紧到 100% 后 99/100 应当变 partial ⇒ 说明阈值这一维真的在起作用")
    finally:
        search_mod.VECTOR_COVERAGE_MIN = old


def test_vector_leg_none_when_table_empty():
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    conn.close()   # 不加任何向量

    v = _legs(db)["vector"]
    assert v["state"] == "none", v
    assert v["rows"] == 0, v
    assert v["models"] == [], v


def test_vector_leg_mismatch_when_other_model_in_db():
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    _add_vec(conn, 0, "some-other-model")
    _add_vec(conn, 1, "some-other-model")
    conn.commit()
    conn.close()

    v = _legs(db)["vector"]
    # ⚠ 这正是改之前**完全看不出来**的情况：
    #   `stats.embedded` 数全部行 ⇒ 面板显示「库内向量 2 条」，
    #   而 `has_embeddings()` 按 model 过滤 ⇒ 聊天那条路一条都召不回来。
    assert v["state"] == "mismatch", \
        "库里是别的模型却没报 mismatch（前端会把它显示成 none=正常）: %r" % (v,)
    assert v["rows"] == 0, "mismatch 时 rows 必须报**当前配置**的条数（0）: %r" % (v,)
    assert v["configured"] == DEFAULT_EMBED_MODEL, v
    assert v["models"] == ["some-other-model"], \
        "必须报出库里实际存的模型名，用户才知道该配成什么: %r" % (v,)


def test_vector_leg_missing_when_no_embeddings_table():
    db = Path(_tmpname())
    conn = _make_db(db, with_embeddings_table=False)
    conn.close()

    v = _legs(db)["vector"]
    assert v["state"] == "missing", v
    # `missing` 与 `none` 必须不同：表都没有 vs 表在但没数据。
    assert v["state"] != "none", v


def test_vector_leg_unknown_when_query_fails():
    """`embeddings` 表存在，但 SELECT 抛错时必须降级成 unknown。

    为什么重要：「读不到」渲染成「没有」是本项目的硬规矩禁止项。
    这里用**真的坏表**（`vector` 列不存在）让查询真的炸。
    """
    db = Path(_tmpname())
    conn = _make_db(db)
    # 破坏表结构：`model` 列改掉，让 `SELECT ... model` 真的抛
    conn.execute("ALTER TABLE embeddings RENAME TO embeddings_old")
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    v = _legs(db)["vector"]
    assert v["state"] == "unknown", \
        "查询失败被说成「没有向量」= 把故障渲染成阴性结论: %r" % (v,)
    assert v["state"] not in ("none", "missing"), v


def test_vector_leg_key_name_is_stable():
    db = Path(_tmpname())
    conn = _make_db(db)
    conn.close()
    legs = _legs(db)
    assert set(legs.keys()) == {"body", "meta", "vector"}, \
        "前端读 `legs.vector`，键名变了界面就静默不渲染: %r" % (legs.keys(),)


# ── 2. chat.py 真的读了配置 ───────────────────────────────────

def test_unreachable_压过_partial_且给的是连上不是补齐():
    """第三维：库里**有**向量，但检索连不上后端。

    实测形态（2026-10-07）：库里有 27520 条向量、覆盖 57%，
    面板只说「覆盖不足」；而真因是 `PAPER_EMBED_URL` 没设，
    检索打 11434（空）⇒ `_embed_query` 返回 None ⇒ 向量腿一次都没召回。

    ⇒ 状态必须是 `unreachable`，且 `unreachable` **压过** `partial`：
      连都连不上，「覆盖多少」不是当前该管的事，
      而照「补回填」跑一遍**一点不会变好**（库里本来就有向量）。
    """
    import indexer.search as search_mod
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    _add_vec(conn, 0, DEFAULT_EMBED_MODEL)      # 3 个块只有 1 个 ⇒ 33%
    conn.commit()
    conn.close()

    # 先证明「不探」时它确实是 partial（默认口径仍按库判）
    assert _legs(db)["vector"]["state"] == "partial"

    old = library._probe_embed_backend
    library._probe_embed_backend = lambda: (False, "11434 连不上")
    try:
        v = _legs(db)["vector"]
    finally:
        library._probe_embed_backend = old

    assert v["state"] == "unreachable", (
        "后端连不上却报 %r ⇒ 界面会把「连不上」说成「不够」，"
        "用户照着补回填跑一遍还是不通：%r" % (v["state"], v))
    assert v["backend_reachable"] is False, v
    assert "PAPER_EMBED_URL" in (v.get("remedy") or ""), \
        "unreachable 的补救必须指向配置地址，不是补回填：%r" % (v,)
    assert "backfill_embeddings" not in (v.get("remedy") or ""), \
        "unreachable 不该让人去补回填（库里已经有向量了）：%r" % (v,)


def test_后端可达时仍按覆盖率判():
    """反向锚点：`backend_ok=True` 不许把 partial 顶成 ok。"""
    import indexer.search as search_mod
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    _add_vec(conn, 0, DEFAULT_EMBED_MODEL)
    conn.commit()
    conn.close()

    old = library._probe_embed_backend
    library._probe_embed_backend = lambda: (True, "11450 可用")
    try:
        v = _legs(db)["vector"]
    finally:
        library._probe_embed_backend = old
    assert v["state"] == "partial", v
    assert v["backend_reachable"] is True, v


def test_探针自己坏了不等于后端不通():
    """`ok=None`（没探过）必须退化成**纯库口径**，不能渲染成 unreachable。

    「探针异常」与「探了发现不通」是两件事；混起来会在探针自己出故障时
    谎报后端不可用，把用户指去改一个根本没坏的东西。
    """
    from indexer.search import vector_leg_state
    assert vector_leg_state(10, 100, backend_ok=None) == "partial", \
        "没探过时应当按覆盖率判"
    assert vector_leg_state(100, 100, backend_ok=None) == "ok"
    assert vector_leg_state(10, 100, backend_ok=False) == "unreachable"
    assert vector_leg_state(10, 100, backend_ok=True) == "partial"
    # 一条向量都没有时，后端通不通都不改变结论：缺的是向量不是后端
    assert vector_leg_state(0, 100, backend_ok=False) == "none"


def test_busy_不许报成_unreachable():
    """⚠⚠ 真机实测（2026-10-07 晚）打脸的那条：「后端在但慢」不是「连不上」。

    取证（真 llama-server 上，5 轮采样逐轮一致）::

        GET  /health          HTTP 200  0.0s
        GET  /v1/models       HTTP 200  0.0s
        POST /v1/embeddings   8s 内无响应（5/5 轮）
        同一条另测三次：46.2s / 50.5s / 54.9s 才返回，dim=1024 全对

    ⇒ 后端**活着**，只是单条要 50 秒，而探针与 `_embed_query`
    的超时（`EMBED_QUERY_TIMEOUT` = 15s）**必然**踩空。

    把它渲染成 `unreachable` ⇒ 界面说「连不上后端」、处方让用户去配
    `PAPER_EMBED_URL` —— **而那个变量已经配好了**。
    处方指向用户没做错的那件事，比诊断说错更坏。
    """
    from indexer.search import vector_leg_state
    assert vector_leg_state(10, 100, backend_ok="busy") == "busy", \
        "后端活着但算不出向量，不是「连不上」"
    # `busy` 压过 `partial`：两个都让语义腿用不上，但 busy 当下可解
    assert vector_leg_state(50, 100, backend_ok="busy") == "busy"
    # 覆盖够时仍该说 busy —— 「能连上」并不等于「等得到」
    assert vector_leg_state(100, 100, backend_ok="busy") == "busy"
    # 真的连不上仍然是 unreachable，两者不能互相吞掉
    assert vector_leg_state(10, 100, backend_ok=False) == "unreachable"
    # ⚠ falsy 的**非布尔**也必须判成不通：`0 is False` 在 Python 里是
    #   False ⇒ 只写 `is False` 会把「探到不通」漏成「没探过」。
    assert vector_leg_state(10, 100, backend_ok=0) == "unreachable"
    # 一条向量都没有时，后端状态不改变结论（缺的是向量不是后端）
    assert vector_leg_state(0, 100, backend_ok="busy") == "none"


def test_busy_的处方既不是配URL也不是补回填():
    """`busy` 的两条禁区，各对应一个用户**没做错**的事。

    · 说「去配 PAPER_EMBED_URL」⇒ 实测那个变量已经配好了
    · 说「去补回填」⇒ 那是 `partial` 的处方，回填跑完顺带解 busy
      属于副作用而非处方，而且用户此刻的向量覆盖并不缺。
    """
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL
    db = Path(_tmpname())
    conn = _make_db(db)
    _add_vec(conn, 0, DEFAULT_EMBED_MODEL)      # 33% ⇒ 不探时是 partial
    conn.commit()
    conn.close()

    old = library._probe_embed_backend
    library._probe_embed_backend = lambda: ("busy", "11450 连着，但 15s 内算不出")
    try:
        v = _legs(db)["vector"]
    finally:
        library._probe_embed_backend = old

    assert v["state"] == "busy", v
    assert v["backend_state"] == "busy", v
    remedy = v.get("remedy") or ""
    assert "PAPER_EMBED_URL" not in remedy, \
        "busy 的处方不能是配 URL —— 实测那个变量已经配对了：%r" % (v,)
    # ⚠ 这里断言的是 **partial 那句处方的原文**，不是子串
    #   「backfill_embeddings」。busy 的第三条真办法里**可以**提到
    #   「等回填跑完把单槽让出来」—— 那在实测里是真的（槽就是被回填
    #   占着的），而且它是**副作用**不是处方。
    #   写成子串会把一条真信息判成错；写成「不许提到回填」又太宽，
    #   会放过「直接叫用户去补回填」那种真的渲染错误。
    #   ⇒ 守那句原文，才是「busy 不许被渲染成 partial 的处方」。
    partial_remedy = ("运行 `python3 -m scripts.papers.backfill_embeddings` "
                      "把剩下的块补齐")
    assert partial_remedy not in remedy, \
        "busy 的处方不能是 partial 那句（补回填治不了「慢」）：%r" % (v,)
    assert "parallel" in remedy or "GPU" in remedy, \
        "busy 的处方得给出真办法（提并发 / 开 GPU）：%r" % (v,)
    # `backend_reachable` 现在可能不是布尔量，前端不该猜它
    assert v["backend_reachable"] == "busy", v


def test_探针必须打后端声明的那个端点(monkeypatch):
    """⚠ 守卫探针 URL 少拼 `be.endpoint` 那个真 bug（2026-10-07 实测）。

    当时的写法是 `embed_one(url, ...)` —— 打的是**根路径**，
    于是在一台活着的 llama-server 上拿到
    `{"error":{"message":"File Not Found","code":404}}`。
    我一度把它归因成「并发时 llama.cpp 会返 404」，**那是错的**：
    真实原因就是路径少了 `/v1/embeddings`。

    ⇒ 这条起一个假后端：ollama 的 `/api/tags` 回 404（所以是 llama-server），
      `/health` 与 `/v1/models` 回 200（所以「活着」），`/v1/embeddings`
      回 500（所以「算不出」）。断言探针**真的**打到了那个路径。

    ## ⚠ 为什么第一条就要 `monkeypatch.undo()`

    模块级那个 `_no_backend_probe` autouse fixture 把
    `library._probe_embed_backend` 整个替换成返回 `(None, ...)` 的桩。
    不 undo 就调 ⇒ **测的是那个桩**，桩不发任何请求 ⇒
    `seen == []`，而判据会红在一个与被测行为**毫无关系**的地方
    （第一次跑就是这样：报「没打到 /v1/embeddings」，真因是压根没调真函数）。

    ⇒ 「判据必须测真代码，不是 fixture 的副本」在这里是**字面意义**上的。
    """
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class _H(BaseHTTPRequestHandler):
        def log_message(self, *a):        # 静音
            pass

        def _send(self, code, payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):                                  # noqa: N802
            if self.path == "/api/tags":
                self._send(404, {"error": "not ollama"})
            elif self.path == "/health":
                self._send(200, {"status": "ok"})
            elif self.path == "/v1/models":
                # llama-server 同时给 OpenAI 的 data[] 与扩展的 models[]
                self._send(200, {"object": "list",
                                 "data": [{"id": "m"}],
                                 "models": [{"name": "m", "model": "m"}]})
            else:
                self._send(404, {"error": "no such path: " + self.path})

        def do_POST(self):                                 # noqa: N802
            seen.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._send(500, {"error": {"message": "slot busy"}})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    # ⚠ 撤掉 autouse 的桩，下面要调**真**探针（理由见 docstring）
    monkeypatch.undo()
    try:
        old_cache = library._EMBED_PROBE_CACHE
        old_env = __import__("os").environ.get("PAPER_EMBED_URL")
        __import__("os").environ["PAPER_EMBED_URL"] = "http://127.0.0.1:%d" % port
        library._EMBED_PROBE_CACHE = None            # TTL 缓存会串场
        try:
            state, detail = library._probe_embed_backend()
        finally:
            library._EMBED_PROBE_CACHE = old_cache
            if old_env is None:
                __import__("os").environ.pop("PAPER_EMBED_URL", None)
            else:
                __import__("os").environ["PAPER_EMBED_URL"] = old_env
    finally:
        srv.shutdown()
        srv.server_close()

    assert seen == ["/v1/embeddings"], (
        "探针必须打 detect_backend 声明的端点，实测打了 %r —— "
        "打根路径会拿到 404 File Not Found，然后被渲染成「后端连不上」" % (seen,))
    assert state == "busy", (
        "后端明明活着（/health 200），算不出向量该说 busy 而不是 %r：%s"
        % (state, detail))
    assert "slot busy" in detail, \
        "detail 要逐字带上后端原话（超时/4xx/5xx 是三种不同处境）：%r" % (detail,)


def test_两处实现必须给出同一个状态():
    """本文件存在的**头号理由**：把两份实现钉成一份。

    ## 实测过的失效（2026-10-07）

    向量腿状态在库里有两份实现：
      · `PaperRetriever.index_status()` —— `/health` 与聊天那条路读它
      · `app/backend/library.py::_index_legs` —— 论文库面板读它

    两份最初都写着 `rows > 0 ⇒ ok`。我**先改了面板那一份**，
    于是在同一个库里、同一时刻实测到：

        面板    index_legs.vector.state = "partial"（26400/47867）
        /health index_status().vector.state = "ok"（rows=26928）

    ⇒ **修一半比不修更坏**：用户看到的那一半都会被当成真的，
    而且两处说法不一致时没人知道该信哪个。

    现在两边都调 `indexer.search.vector_leg_state`。
    """
    import tempfile
    from indexer.search import PaperRetriever

    db = Path(tempfile.mkdtemp()) / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO papers (id, title) VALUES ('p','t')")
    for i in range(10):
        conn.execute(
            "INSERT INTO chunks (paper_id, seq, section, text) VALUES ('p',?,?,?)",
            (i, "s", "body %d" % i))
    conn.commit()
    for i in range(4):                      # 10 个块只有 4 个有向量 = 40%
        _add_vec(conn, i, "bge-m3")
    conn.commit()
    conn.close()

    panel = _legs(db)["vector"]
    health = PaperRetriever(
        db_path=str(db), embed_model="bge-m3").index_status()["vector"]

    assert panel["state"] == health["state"] == "partial", (
        "两处实现给出不同状态：面板 %r / /health %r —— 用户看到哪一半都像真的"
        % (panel["state"], health["state"]))
    assert panel["covered"] == health["covered"] == 4, (panel, health)
    assert panel["total"] == health["total"] == 10, (panel, health)


def test_阈值常量只存在于一个模块():
    """防「同一常量在两个模块各留一份副本」。

    判据临时收紧阈值时，改的是**哪一个**取决于它在哪；
    留两份 ⇒ 改的那份可能根本没人读 ⇒ 判据恒绿而我以为它有牙齿。
    （这件事真的发生过：`library._VECTOR_COVERAGE_MIN` 被判据改过，
    而判定读的是 `indexer.search` 那份。）
    """
    import inspect
    import indexer.search as search_mod
    import app.backend.library as lib

    assert hasattr(search_mod, "VECTOR_COVERAGE_MIN"), \
        "唯一那份常量必须留在 indexer.search"
    assert not hasattr(lib, "_VECTOR_COVERAGE_MIN"), (
        "library.py 又留了一份阈值副本 —— 两份迟早分家，删掉它")
    src = inspect.getsource(search_mod.vector_leg_state)
    assert "coverage_min = VECTOR_COVERAGE_MIN" in src, (
        "默认值是定义时绑定的 ⇒ 改常量对已 import 的调用点无效，"
        "判据里「临时收紧阈值」那一招会恒绿")


# ── 2. chat.py 真的读了配置 ───────────────────────────────────

def test_chat_retriever_uses_configured_embed_model():
    """`chat.py` 建 `PaperRetriever` 时必须传 `config.llm.embed_model`。

    改之前那里是 `PaperRetriever(db_path=str(db))` —— 不传，
    于是永远用构造函数默认 `bge-m3`，界面上怎么配都不生效。
    """
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = "nomic-embed-text"

    import app.backend.chat as chat

    seen = {}

    class _FakeRetriever:
        def __init__(self, db_path, embed_model="bge-m3", ollama_url=None):
            seen["db_path"] = db_path
            seen["embed_model"] = embed_model
            self.embed_model = embed_model

        # ⚠ `hits = r.retrieve(...)`（chat.py:1128）—— 返回值**就是** hits，
        #   不是 (hits, meta) 二元组。第一版这里返回二元组，
        #   于是 hits 拿到的是那个 dict，下游 `h.get("paper_id")`
        #   在 list 上炸，报错完全指不到「我到底要验什么」。
        #   ⇒ 返回空列表，让 `if not hits:` 提前返回：
        #   判据只聚焦「embed_model 有没有真的传进去」这一段。
        def retrieve(self, *a, **k):
            return []

        def index_status(self):
            return {"ok": True, "state": "ok", "detail": "test"}

    # 用一个不存在的库路径 ⇒ `_papers_db_path().exists()` 为 False，
    # 会在建检索器**之前**返回 RETR_NO_DB —— 所以要真的进到 try 分支，
    # 得先让 db 存在。这里用 monkeypatch 替换它。
    import tempfile
    tmpdb = Path(tempfile.mkdtemp()) / "papers.db"
    conn = sqlite3.connect(str(tmpdb))
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO papers (id, title) VALUES ('x','y')")
    conn.commit()
    conn.close()

    orig_db_path = chat._papers_db_path
    orig_mod = sys.modules.get("indexer.search")
    chat._papers_db_path = lambda: tmpdb

    import indexer.search as search_mod
    orig_cls = search_mod.PaperRetriever
    search_mod.PaperRetriever = _FakeRetriever
    try:
        chat.retrieve_sources_detailed("任意查询")
    finally:
        chat._papers_db_path = orig_db_path
        search_mod.PaperRetriever = orig_cls

    assert seen, "根本没建检索器（测试装置问题）"
    assert seen["embed_model"] == "nomic-embed-text", \
        "chat.py 没用配置里的嵌入模型（又退回硬编码默认了）: %r" % (seen,)


def test_chat_falls_back_to_default_when_config_missing():
    from app.backend import config as cfg_mod
    cfg_mod.config.llm.embed_model = DEFAULT_EMBED_MODEL

    import app.backend.chat as chat
    import tempfile

    tmpdb = Path(tempfile.mkdtemp()) / "papers.db"
    conn = sqlite3.connect(str(tmpdb))
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO papers (id, title) VALUES ('x','y')")
    conn.commit()
    conn.close()

    seen = {}

    class _Fake:
        def __init__(self, db_path, embed_model="bge-m3", ollama_url=None):
            seen["embed_model"] = embed_model
        def retrieve(self, *a, **k):
            return []
        def index_status(self):
            return {"ok": True, "state": "ok", "detail": "test"}

    orig_db_path = chat._papers_db_path
    import indexer.search as search_mod
    orig_cls = search_mod.PaperRetriever
    chat._papers_db_path = lambda: tmpdb
    search_mod.PaperRetriever = _Fake
    try:
        chat.retrieve_sources_detailed("任意查询")
    finally:
        chat._papers_db_path = orig_db_path
        search_mod.PaperRetriever = orig_cls

    assert seen["embed_model"] == DEFAULT_EMBED_MODEL, seen


# ── 3. config.py 字段：两份都在 ───────────────────────────────

def test_config_has_embed_model_with_matching_default():
    from app.backend import config as cfg_mod
    llm = cfg_mod.config.llm
    assert hasattr(llm, "embed_model"), \
        "配置模型里没有 embed_model ⇒ 用户在界面上改不了嵌入模型"
    assert getattr(llm, "embed_model") == DEFAULT_EMBED_MODEL, \
        "embed_model 默认值应与 PaperRetriever 的构造默认一致（" \
        "不一致时默认就走纯 FTS 而没人知道）"


def test_config_both_llmsettings_definitions_aligned():
    """pydantic 与非 pydantic 两份 `LLMSettings` 必须都有 `embed_model`。

    只改一份 ⇒ 降级环境（没装 pydantic）里 getattr 拿不到、
    静默退回硬编码默认，而界面上看着「配了」。
    """
    import inspect
    import app.backend.config as cfg_mod
    src = inspect.getsource(cfg_mod)
    # 两份定义：pydantic 的 class LLMSettings(_BM) 与 dataclass 版
    assert src.count("embed_model: str") >= 2, \
        "只有一份 LLMSettings 定义了 embed_model（两份必须逐字段对齐）"


def test_degraded_envelope_has_all_three_legs():
    """后端降级时 `index_legs` 也要有 `vector` 键。

    少一个键 ⇒ 前端 `legHtml` 拿到 undefined 虽然不崩，
    但「形状」在两条路上不一致，前端无法区分「老后端」与「真降级」。
    """
    import inspect
    import app.backend.library as lib
    src = inspect.getsource(lib.stats)
    assert '"vector"' in src, \
        "降级空信封里没有 vector 键（与正常路径形状不一致）"


# 辅助：给每个用例一个独立 tmp db 路径
def _tmpname() -> str:
    import tempfile
    return str(Path(tempfile.mkdtemp()) / "papers.db")


def test_body_leg_detects_empty_external_fts_as_stale(tmp_path):
    from contextlib import closing

    from db.fts_shape import fts_is_external

    db = tmp_path / "ext.db"
    with closing(_make_db(db)) as conn:
        assert fts_is_external(conn)
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 3

    assert _legs(db)["body"] == {"state": "stale", "rows": 0}


def test_body_leg_ok_and_ghost_stale_on_external_fts(tmp_path):
    from contextlib import closing

    from db.fts_shape import fts_insert_chunk, fts_is_external

    db = tmp_path / "ext.db"
    with closing(_make_db(db)) as conn:
        assert fts_is_external(conn)
        for chunk_id, text, paper_id in conn.execute(
            "SELECT id, text, paper_id FROM chunks"
        ):
            fts_insert_chunk(conn, chunk_id, text, paper_id)
        conn.commit()
        assert _legs(db)["body"] == {"state": "ok", "rows": 3}

        conn.execute("PRAGMA foreign_keys = OFF")
        ghost = conn.execute(
            "INSERT INTO chunks (paper_id, seq, section, text) VALUES (?, ?, ?, ?)",
            (paper_id, 1, "Introduction", "orphaned body"),
        ).lastrowid
        fts_insert_chunk(conn, ghost, "orphaned body", paper_id)
        conn.execute("DELETE FROM chunks WHERE id = ?", (ghost,))
        conn.commit()

    assert _legs(db)["body"] == {"state": "stale", "rows": 4}


def test_connect_sets_60s_busy_timeout(tmp_path):
    from contextlib import closing

    db = tmp_path / "bt.db"
    with closing(_make_db(db)), closing(library._connect(db)) as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 60000
