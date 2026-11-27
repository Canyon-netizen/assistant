"""向量腿的降级必须**自报**（2026-10-07）。

## 缺口

`PaperRetriever` 里有 `self._fts_error`：FTS 那条腿失败会**记下原因**，
并由 `index_status()` 带出来给界面。同一个类里的**向量腿没有**：

    if be is not None and be.kind not in ("ollama", "llama-server"):
        return None            # ← 静默
    ...
    except Exception:
        return None            # ← 静默

## 后果（真库实测，不是推断）

`/api/papers/stats` 报：

    vector: {"state": "ok", "rows": 17008, "models": ["bge-m3"],
             "configured": "bge-m3"}

而默认配置（未设 `PAPER_EMBED_URL` ⇒ 打 `11434`，本机那个 ollama 在
Metal 设备上拿不到）下，`retrieve()` **静默退化成纯 FTS** ——
**17008 条向量一条都没被召回**，而面板显示 `ok`。

⚠ `_vector_leg()` 已经存在（missing/none/mismatch/ok/unknown），但它问的是
「**库存**的向量对不对得上**配置里的模型名**」。而
「库存有」与「当前这个地址召得回」是**两件事**，它只报了前者。

⇒ 与本项目反复治的那族同源：后端知道，界面不说。
  更糟的一层：不是没人看，是**看了也看不出**。

## 判据

| 判据 | 守什么 | 变异 |
|---|---|---|
| **D1** | 后端不可用时**记下是哪一道不过** | 还原成裸 `return None` ⇒ 红 |
| **D2** | 记下的原因要带**地址** | 只报类型不带地址 ⇒ 红 |
| **D3（承重）** | **库存有向量 + 后端不可达 ⇒ `degraded`** | 不看 `_vector_error` ⇒ 红 |
| D4 | 后端正常时**不许**误报降级 | 无条件报 degraded ⇒ 红 |
| D5 | **一次失败不许永久显示** | 成功时不清 ⇒ 红 |
| D6 | `missing` / `none` / `ok` 三态可区分 | 全部塌成 `none` ⇒ 红 |
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.embed_limits import Backend  # noqa: E402
import indexer.search as S  # noqa: E402


@pytest.fixture()
def dbp(tmp_path, monkeypatch):
    """一个有向量的库：5 个块、5 条 bge-m3 向量。

    ⚠⚠ 2026-10-08 补：这里顺手把 `PAPER_EMBED_URL` **钉死**。

    原来这份判据一根钉环境都没有，于是 `D3b` 断言
    `"11434" in v["backend"]` —— 隐含假设「`resolve_embed_url()` 的
    自动发现不会触发」。而它**会**：本机 11450 上跑着一个 llama-server 时，
    默认地址被判不可用后自动改用 11450 ⇒ **有服务的机器红、没有的绿**。

    ⚠ 那不是「机器不同」，是判据依赖了我控制不了的环境
      （与 `test_vector_leg.py::_no_backend_probe` 那次同一族：
      报错读起来像「判定逻辑写错了」，真因是装置依赖了环境）。

    ⚠ 修法**不是**把断言改成「等于 `resolve_embed_url()` 的返回值」——
      那是恒绿、零鉴别力；而是把环境**显式钉住**，再断言报的是那个地址。
    """
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:11434")
    from db import connect
    conn = connect(str(tmp_path / "p.db"))
    conn.execute("INSERT INTO papers (id, title, source) VALUES "
                 "('p1','T','arxiv')")
    for i in range(5):
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES ('p1',?,?,?,?)", (i, "正文 %d" % i, "S", 4))
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                     "VALUES (?,?,?)", ("正文 %d" % i, cur.lastrowid, "p1"))
        conn.execute("INSERT INTO embeddings (chunk_id, dim, vector, model) "
                     "VALUES (?,?,?,?)",
                     (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))
    conn.commit()
    conn.close()
    return str(tmp_path / "p.db")


def _retriever(dbp, monkeypatch, backend_kind):
    """造一个「后端不可用/可用」的 retriever。"""
    monkeypatch.setattr(S, "_DEFAULT_DB", dbp, raising=False)
    r = S.PaperRetriever(db_path=dbp)
    monkeypatch.setattr(r, "_backend", lambda: backend_kind)
    return r


# ── D1 / D2：失败要记下「是哪一道不过」 ──────────────────────────
def test_D1_backend_unavailable_is_recorded(dbp, monkeypatch):
    r = _retriever(dbp, monkeypatch,
                   Backend("unavailable", error="连不上：Connection refused"))
    assert r._embed_query("q") is None
    assert r._vector_error, "后端不可用却一个字都不记 ⇒ 降级零痕迹"
    assert "unavailable" in r._vector_error, r._vector_error


def test_D2_reason_carries_the_address(dbp, monkeypatch):
    """「哪个地址不行」是排查的第一步；只报「unavailable」等于没报。"""
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:19999")
    r = S.PaperRetriever(db_path=dbp)
    monkeypatch.setattr(r, "_backend", lambda: Backend(
        "unavailable", error="连不上"))
    assert r._embed_query("q") is None
    assert "19999" in r._vector_error, \
        f"没带地址，用户不知道该改哪个：{r._vector_error!r}"


def test_D2b_exception_is_recorded_too(dbp, monkeypatch):
    r = S.PaperRetriever(db_path=dbp)

    def boom():
        raise ValueError("炸了")

    monkeypatch.setattr(r, "_backend", boom)
    assert r._embed_query("q") is None
    assert "炸了" in r._vector_error, r._vector_error


# ── D3（承重）：库存有向量但召不回 ⇒ 必须变可见 ──────────────────
def test_D3_stored_vectors_but_unreachable_backend_is_degraded(dbp, monkeypatch):
    r = _retriever(dbp, monkeypatch, Backend("unavailable", error="连不上"))
    r._embed_query("q")                      # 触发一次降级
    st = r.index_status()
    v = st["vector"]
    assert v["rows"] > 0, "前提不成立：库里没有向量"
    assert v["state"] == "degraded", \
        f"库存有 {v['rows']} 条向量却报 {v['state']} —— 面板在骗人"
    assert v.get("reason"), "degraded 却没有原因"
    assert "降级" in st["detail"], \
        f"detail 里没说降级，界面看不到：{st['detail'][-120:]!r}"


def test_D3b_vector_leg_reports_backend_address(dbp, monkeypatch):
    """「库存有」与「当前地址召得回」是两件事 —— 地址必须摆出来。"""
    r = _retriever(dbp, monkeypatch, Backend("unavailable", error="x"))
    v = r.index_status()["vector"]
    assert v.get("backend"), "vector 腿没报打到哪个地址"
    assert "11434" in v["backend"], v["backend"]


# ── D4 / D5：不许误报、不许粘住 ───────────────────────────────────
def test_D4_healthy_backend_does_not_report_degraded(dbp, monkeypatch):
    r = _retriever(dbp, monkeypatch, Backend("llama-server",
                                             "/v1/embeddings", True))
    monkeypatch.setattr("core.embed_limits.embed_one",
                        lambda *a, **kw: ([0.1] * 4, 0, ""))
    assert r._embed_query("q") is not None
    st = r.index_status()
    assert st["vector"]["state"] == "ok", st["vector"]
    assert "降级" not in st["detail"], st["detail"][-150:]


def test_D5_one_failure_does_not_stick_forever(dbp, monkeypatch):
    """后端恢复后必须回到 ok —— 否则一次抖动变成永久误报。"""
    r = _retriever(dbp, monkeypatch, Backend("unavailable", error="x"))
    r._embed_query("q")
    assert r._vector_error

    ok = Backend("llama-server", "/v1/embeddings", True)
    monkeypatch.setattr(r, "_backend", lambda: ok)
    monkeypatch.setattr("core.embed_limits.embed_one",
                        lambda *a, **kw: ([0.1] * 4, 0, ""))
    assert r._embed_query("q") is not None
    assert r._vector_error == "", \
        f"成功了却还留着旧错误 ⇒ 永久误报：{r._vector_error!r}"
    assert r.index_status()["vector"]["state"] == "ok"


def test_D5b_embed_one_returning_none_is_recorded(dbp, monkeypatch):
    """`embed_one` 返回 `(None, ..)` 也是失败 —— 不是「返回了所以成功」。"""
    r = _retriever(dbp, monkeypatch, Backend("llama-server",
                                             "/v1/embeddings", True))
    monkeypatch.setattr("core.embed_limits.embed_one",
                        lambda *a, **kw: (None, 0, "HTTP 500"))
    assert r._embed_query("q") is None
    assert "500" in r._vector_error, r._vector_error


# ── D6：三态可区分 ───────────────────────────────────────────────
def test_D6_states_are_distinguishable(tmp_path, monkeypatch):
    """missing（没表）≠ none（表在但当前模型没向量）≠ ok。"""
    from db import connect
    p = str(tmp_path / "e.db")
    conn = connect(p)
    conn.execute("INSERT INTO papers (id, title, source) VALUES ('p','T','arxiv')")
    conn.commit()
    conn.close()
    r = S.PaperRetriever(db_path=p)
    assert r.index_status()["vector"]["state"] == "none", \
        "当前模型没向量时应报 none（表在、只是没这个模型的）"

    # 换个模型名 ⇒ 仍然 none，但 rows 变 0
    r2 = S.PaperRetriever(db_path=p, embed_model="别的模型")
    v2 = r2.index_status()["vector"]
    assert v2["state"] == "none" and v2["rows"] == 0, v2


# ── D7：「没试过」不许说成「能用」 ────────────────────────────────
def test_D7_never_attempted_is_not_reported_as_ok(dbp, monkeypatch):
    """⚠ 自纠：这一条是在我做完上面全部之后才发现的。

    我第一版写的是「没有 `_vector_error` ⇒ ok」。而 `_vector_error`
    **只在检索试过之后**才有值 —— 一个刚 new 出来、还没 `retrieve()` 过
    的进程它恒为空。实测那种情况下拿到的是：

        {'state': 'ok', 'rows': 17840, 'backend': '...11434'}

    而 11434 上的后端**连不上** ⇒ 面板在说 ok，实际上零向量被召回。
    ⇒ 「验证过」与「没验证过」必须分开说。
    """
    r = _retriever(dbp, monkeypatch, Backend("unavailable", error="连不上"))
    st = r.index_status()          # ⚠ 故意**不**先检索
    v = st["vector"]
    assert v["state"] == "ok", "前提变了：库存状态口径被改动"
    assert v.get("verified") is False, \
        f"从没检索过却报 verified=True ⇒ 面板在声称它没验过的事：{v}"
    assert "未验证" in st["detail"], \
        f"detail 没说明「还没验证过」：{st['detail'][-160:]!r}"


def test_D7b_after_success_verified_is_true(dbp, monkeypatch):
    r = _retriever(dbp, monkeypatch, Backend("llama-server",
                                             "/v1/embeddings", True))
    monkeypatch.setattr("core.embed_limits.embed_one",
                        lambda *a, **kw: ([0.1] * 4, 0, ""))
    r.retrieve("q", top_k=1) if callable(getattr(r, "retrieve", None)) \
        else r._embed_query("q")
    v = r.index_status()["vector"]
    assert v.get("verified") is True, \
        f"成功之后仍是未验证：{v}"
    assert "未验证" not in r.index_status()["detail"]


def test_D7c_failed_then_recovered_flips_verified(dbp, monkeypatch):
    """失败过一次之后真的成功过 ⇒ `verified` 回到 True，不是永久 degraded。"""
    r = _retriever(dbp, monkeypatch, Backend("unavailable", error="x"))
    r._embed_query("q")
    assert r.index_status()["vector"]["state"] == "degraded"

    monkeypatch.setattr(r, "_backend",
                        lambda: Backend("llama-server", "/v1/embeddings", True))
    monkeypatch.setattr("core.embed_limits.embed_one",
                        lambda *a, **kw: ([0.1] * 4, 0, ""))
    r._embed_query("q")
    v = r.index_status()["vector"]
    assert v["state"] == "ok" and v.get("verified") is True, v


def test_D7d_every_return_path_carries_vector_key(tmp_path):
    """⚠ 又一次自纠：`vector` 我第一版只加在 `ok` 那一条返回上，
    空库 / 无表等路径 `ret["vector"]` 直接 **KeyError** ——
    而「没有这个键」与「这个键说这条路坏了」在消费方眼里长得一样。

    下面逐条走一遍所有提前返回。
    """
    from db import connect
    p = str(tmp_path / "e.db")
    r = S.PaperRetriever(db_path=p)
    assert "vector" in r.index_status(), "连空库都不带 vector 键"

    conn = connect(p)
    conn.execute("INSERT INTO papers (id, title, source) VALUES ('p','T','arxiv')")
    conn.commit()
    conn.close()
    # ⚠ 有 papers 但 **0 个 chunk** ⇒ 走的是 `empty` 那条提前返回，
    #   与上面「文件不存在」（no_db）**不是同一条**。
    #   我第一版只测了 no_db / no_fts，把 empty 漏了 —— 于是那条路径上
    #   `ret["vector"]` 一直 KeyError，而本用例照样绿。
    #   变异台架 M3（只从 empty 那条拿掉 vector 键）打红的是 D6 不是本条，
    #   就是这个漏测暴露的。
    assert S.PaperRetriever(db_path=p).index_status()["state"] == "empty"
    assert "vector" in S.PaperRetriever(db_path=p).index_status(), \
        "empty 那条返回路径丢了 vector 键"

    conn = connect(p)
    for i in range(2):
        conn.execute("INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                     " VALUES ('p',?,?,?,?)", (i, "t", "S", 1))
    conn.commit()
    conn.close()
    st = S.PaperRetriever(db_path=p).index_status()
    assert "vector" in st, f"有 chunk 但没有 chunks_fts 的路径丢了 vector：{st['state']}"

    r2 = S.PaperRetriever(db_path=str(tmp_path / "nope.db"))
    assert "vector" in r2.index_status(), "db 不存在的路径丢了 vector"

# ── 2026-10-13 加：占位地址不许被当成地址印出去 ───────────────────
#
# ⚠⚠ 这条接在同一个文件的病根上：**降级要自报**。
#
# 真机实测抓到的形态：`index_status()["vector"]["backend"]` 在
# **首次检索之前**印的是 `http://localhost:11434`，
# 而实际会用的是 `http://127.0.0.1:11450`。
#
#   PaperRetriever.__init__ → resolve_embed_url(u, probe_fallback=False)
#     ⇒ 用户什么都没配时先给回**占位默认值**
#   真正的地址要到**首次查询嵌入**时的惰性发现才替换
#   ⇒ **任何先读 index_status() 的消费者（/health、论文库面板）
#     拿到的都是那个占位值。**
#
#   `backend_probed=False` 提醒的是「没探」，但它管不住 `backend` ——
#   那一栏**印出了一个具体的、带端口的、看起来很真的地址**。
# ⚠ **「少一个维度而不说」的反面：说了「没探」，却仍印了一个会误导的地址。**

def _lib(tmp_path, n_vec=3, n_chunk=5):
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import sqlite3`（第 46 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    p = tmp_path / "papers.db"
    c = sqlite3.connect(str(p))
    c.executescript("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT);"
                    "CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER,"
                    " vector BLOB, model TEXT);")
    c.executemany("INSERT INTO chunks VALUES (?,?)", [(i, "t%d" % i) for i in range(n_chunk)])
    c.executemany("INSERT INTO embeddings VALUES (?,?,?,?)",
                  [(i, 4, b"x" * 16, "bge-m3") for i in range(n_vec)])
    c.commit()
    c.close()
    return p


def test_z1_占位默认值不许出现在backend里(tmp_path):
    """⚠ 正向：默认配置下 `backend` 必须是 `None`，不是那个占位 URL。

    ⚠ 判据不写成「等于 None」而是**双侧**都查：
    一边查「占位 URL 不许出现」，一边查「显式配的地址必须照实出现」
    —— 只钉前者的话，一句 `backend` 恒为 `None` 也能过。
    """
    st = S.PaperRetriever(db_path=_lib(tmp_path)).index_status()
    v = st["vector"]
    assert v["backend"] != S._DEFAULT_EMBED_URL, \
        "占位默认值被当成真实地址印出去了：%r" % v["backend"]
    assert v["backend"] is None, "占位时应报 None（还没定下来），实得 %r" % (v["backend"],)
    assert v.get("backend_placeholder") is True, \
        "没有把「这是占位值」标出来：%r" % v


def test_z2_显式配的地址必须照实印(tmp_path):
    """⚠ 负对照：一律报 `None` 也是错的 —— 用户配了地址就该看见。"""
    url = "http://10.0.0.9:9999"
    st = S.PaperRetriever(db_path=_lib(tmp_path), ollama_url=url).index_status()
    assert st["vector"]["backend"] == url, \
        "显式配置的地址被吞了：%r" % (st["vector"]["backend"],)
    assert st["vector"].get("backend_placeholder") is False


def test_z3_环境变量配的地址也照实印(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_EMBED_URL", "http://10.0.0.8:8888")
    st = S.PaperRetriever(db_path=_lib(tmp_path)).index_status()
    assert st["vector"]["backend"] == "http://10.0.0.8:8888", \
        "环境变量配的地址被当成占位吞了：%r" % (st["vector"]["backend"],)


def test_z4_占位标记不能替代backend_probed(tmp_path):
    """⚠ 两个标记**各说各的**，不许互相顶替。

    `backend_probed` 说「我没探过后端」；
    `backend_placeholder` 说「这个地址是占位、不是实际会用的」。
    ⚠ 后者是 2026-10-13 新增的 —— 它存在之前，
    消费方只有 `backend_probed` 可看，而那一栏**管不住 `backend`**。
    """
    v = S.PaperRetriever(db_path=_lib(tmp_path)).index_status()["vector"]
    assert v.get("backend_probed") is False, "backend_probed 的语义被改了"
    assert "backend_placeholder" in v, "缺 backend_placeholder 标记"
