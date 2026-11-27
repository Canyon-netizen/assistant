"""作用域必须先于向量排名；大量外篇候选不能饿死当前论文。"""
import sqlite3
import struct
import sys

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever


@pytest.fixture
def library(tmp_path, monkeypatch):
    path = tmp_path / "papers.db"
    conn = sqlite3.connect(path)
    init_db(conn)
    for pid in ("target", "other", "foreign", "no-vectors"):
        conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (pid, pid))
    ids = {}

    def add(pid, seq, section, text, vector, model="bge-m3"):
        cur = conn.execute("INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)",
                           (pid, seq, section, text))
        cid = cur.lastrowid
        conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)", (text, cid, pid))
        if vector is not None:
            conn.execute("INSERT INTO embeddings(chunk_id,dim,vector,model) VALUES (?,?,?,?)",
                         (cid, len(vector), struct.pack("%df" % len(vector), *vector), model))
        return cid

    ids["method"] = add("target", 0, "Method", "banana procedure evidence", [.8, .6])
    ids["results"] = add("target", 1, "Results", "orange outcome evidence", [.1, .9])
    ids["other"] = add("other", 0, "Method", "apple protocol evidence", [.9, .1])
    ids["wrong-model"] = add("no-vectors", 0, "Method", "banana procedure", [1., 0.], "different-model")
    # 全库 top-30 被外篇占满；先全库截断再过滤会返回空。
    for i in range(70):
        add("foreign", i, "Method", "unrelated high cosine", [1., 0.])
    conn.commit()
    conn.close()
    monkeypatch.delenv("PAPER_RETRIEVAL_LEGS", raising=False)
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda self, q: [1., 0.])
    return path, ids


@pytest.mark.parametrize("without_numpy", [False, True])
def test_scope_is_applied_before_top_one(library, monkeypatch, without_numpy):
    path, ids = library
    if without_numpy:
        monkeypatch.setitem(sys.modules, "numpy", None)
    r = PaperRetriever(str(path))
    assert r._vector_search([1., 0.], limit=1)[0] not in (ids["method"], ids["results"])
    assert r._vector_search([1., 0.], limit=1, paper_scope="target") == [ids["method"]]


def test_public_scoped_retrieve_reaches_vector_and_labels_semantic(library):
    path, ids = library
    r = PaperRetriever(str(path))
    hits = r.retrieve("这是一条没有英文词的细节问题", top_k=1, paper_scope="target", legs=["vector"])
    assert [h["chunk_id"] for h in hits] == [ids["method"]]
    assert hits[0]["paper_id"] == "target" and hits[0]["match"] == "semantic"
    assert hits[0]["source"] == "vector" and r.semantic_status["state"] == "used"


def test_same_section_in_other_papers_cannot_leak(library):
    path, ids = library
    r = PaperRetriever(str(path))
    assert r._vector_search([1., 0.], limit=1, paper_scope="target", section="Results") == [ids["results"]]
    hits = r.retrieve("语义问题", paper_scope="target", section="Results", legs=["vector"])
    assert [h["chunk_id"] for h in hits] == [ids["results"]]


def test_multiple_papers_are_filtered_together_before_ranking(library):
    path, ids = library
    r = PaperRetriever(str(path))
    hits = r.retrieve("语义问题", paper_scope=["target", "other"], legs=["vector"])
    assert {h["paper_id"] for h in hits} == {"target", "other"}
    assert hits[0]["chunk_id"] == ids["other"]


def test_previously_shown_chunks_are_excluded_before_limit(library):
    path, ids = library
    r = PaperRetriever(str(path))
    assert r._vector_search([1., 0.], limit=1, paper_scope="target",
                            exclude_chunks=[ids["method"]]) == [ids["results"]]
    hits = r.retrieve("语义问题", paper_scope="target", legs=["vector"],
                      exclude_chunks=[ids["method"]])
    assert [h["chunk_id"] for h in hits] == [ids["results"]]


@pytest.mark.parametrize("pid,section", [("missing", ""), ("no-vectors", ""), ("target", "Missing")])
def test_no_matching_model_in_scope_does_not_call_backend(library, monkeypatch, pid, section):
    path, _ = library
    def forbidden(*args, **kwargs):
        raise AssertionError("没有作用域内向量时不应请求 embedding")
    monkeypatch.setattr(PaperRetriever, "_embed_query", forbidden)
    r = PaperRetriever(str(path))
    assert r.retrieve("语义问题", paper_scope=pid, section=section, legs=["vector"]) == []
    assert r.semantic_status["state"] == "no_vectors"


@pytest.mark.parametrize("pid,section", [("target' OR 1=1 --", ""), ("target", "Method' OR 1=1 --")])
def test_scope_values_are_bound_parameters(library, pid, section):
    path, _ = library
    assert PaperRetriever(str(path))._vector_search([1., 0.], paper_scope=pid, section=section) == []


@pytest.mark.parametrize("options", [{"use_vector": False}, {"legs": ["fts"]}])
def test_explicit_disable_does_not_embed(library, monkeypatch, options):
    path, _ = library
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda *a, **k: pytest.fail("向量被明确关闭"))
    r = PaperRetriever(str(path))
    hits = r.retrieve("banana", paper_scope="target", **options)
    assert hits and hits[0]["source"] == "fts"
    assert r.semantic_status["state"] == "disabled"


def test_embedding_failure_keeps_keyword_results_and_marks_degradation(library, monkeypatch):
    path, ids = library
    def unavailable(self, query):
        self._vector_error = "local backend unavailable"
        return None
    monkeypatch.setattr(PaperRetriever, "_embed_query", unavailable)
    r = PaperRetriever(str(path))
    hits = r.retrieve("banana", paper_scope="target")
    assert hits[0]["chunk_id"] == ids["method"] and hits[0]["source"] == "fts"
    assert r.semantic_status["state"] == "unavailable"


def test_chat_delivers_semantic_sources_and_degradation_notice(library, monkeypatch):
    from app.backend import chat
    path, ids = library
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    sources, status = chat.retrieve_sources_detailed("中文语义细节", paper_id="target")
    assert sources[0]["chunk_id"] == ids["method"] and sources[0]["match"] == "semantic"
    assert status["semantic"]["state"] == "used" and not status.get("semantic_degraded")
    assert sources[0]["snippet"] in chat.build_context_text(sources, scoped=True)
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda self, q: None)
    sources, status = chat.retrieve_sources_detailed("banana", paper_id="target")
    assert sources and status["semantic"]["state"] == "unavailable"
    notice = chat.local_search_notice(status)
    assert notice["semantic_degraded"] == status["semantic_degraded"]


def test_notice_predicate_delivers_semantic_warning_without_other_flags():
    from app.backend import chat
    assert chat.needs_local_search_notice({"state": "ok", "semantic_degraded": "仅关键词"})


def test_raw_backend_error_does_not_enter_chat_payload(library, monkeypatch):
    import json
    from app.backend import chat
    path, _ = library
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    def failed(self, query):
        self._vector_error = "http://user:unit_test_secret@localhost backend failed"
        return None
    monkeypatch.setattr(PaperRetriever, "_embed_query", failed)
    sources, status = chat.retrieve_sources_detailed("banana", paper_id="target")
    assert sources and status["semantic"]["state"] == "unavailable"
    assert "unit_test_secret" not in json.dumps(chat.local_search_notice(status))


# ─────────────────────────────────────────────────────────────────────
# ⚠⚠⚠ 2026-10-17 新增：**无作用域**那一侧的降级投递
#
# 🔴 上面那些用例**全部**带 `paper_id="target"`，⚖ 而生产代码原先把
#    `semantic` / `semantic_degraded` 的计算圈在 `if scoped_paper:` 里
#    ⇒ **无作用域（默认全库检索）时这两个键压根不存在**，
#    ⚠⚠ 而向量腿是**全局**的（`search.py` 的 `semantic_status` 不受 `paper_scope` 约束）
#    ⇒ 嵌入后端不可用时，**每一条默认查询都丢了向量腿而界面一个字都不说**。
#
# ⚠⚠ 这几条用例存在的理由是：**整个文件原本只有 scoped 侧的覆盖**，
#    ⚖ 那个洞因此在测试里**按构造就是隐形的**。
#
# ⛔ 装置纪律：本节每一条在「把 `semantic` 那段放回 `if scoped_paper:` 里」的
#    代码上**必须红** —— ⚖ 否则它们就是又一道恒绿判据。
# ─────────────────────────────────────────────────────────────────────


def test_unscoped_path_also_reports_semantic_degradation(library, monkeypatch):
    """⚠ 默认的全库检索也必须报降级（原来只有 scoped 报）。"""
    from app.backend import chat
    path, ids = library
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)

    def unavailable(self, query):
        self._vector_error = "local backend unavailable"
        return None
    monkeypatch.setattr(PaperRetriever, "_embed_query", unavailable)

    # ⛔ 注意这里**不传 paper_id** —— 这就是修之前静默的那条路。
    sources, status = chat.retrieve_sources_detailed("banana")

    assert sources, "先确认检索本身有结果，否则这条用例测不到降级"
    assert status.get("semantic"), (
        "无作用域时 status 里没有 semantic —— 降级标记被 `if scoped_paper` 圈住了")
    assert status["semantic"]["state"] == "unavailable"
    assert status.get("semantic_degraded"), (
        "无作用域时没有 semantic_degraded ⇒ 用户看不到「本地语义检索不可用」")


def test_unscoped_degradation_reaches_the_notice(library, monkeypatch):
    """⚠ 载荷里算了还不够，`needs_local_search_notice` 必须把它投递出去。"""
    from app.backend import chat
    path, ids = library
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, q: None)   # → unavailable

    _sources, status = chat.retrieve_sources_detailed("banana")
    assert chat.needs_local_search_notice(status), (
        "无作用域 + 向量腿不可用 ⇒ 这条必须对用户说话")
    notice = chat.local_search_notice(status)
    assert notice.get("semantic_degraded") == status["semantic_degraded"]


def test_scoped_and_unscoped_deliver_the_same_degradation(library, monkeypatch):
    """⚠⚠ 同一个失效的后端，两条路径必须**一致**——不一致就是「有的路报有的路不报」。"""
    from app.backend import chat
    path, ids = library
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda self, q: None)

    _s1, scoped = chat.retrieve_sources_detailed("banana", paper_id="target")
    _s2, unscoped = chat.retrieve_sources_detailed("banana")

    assert scoped["semantic"]["state"] == unscoped["semantic"]["state"] == "unavailable"
    assert scoped.get("semantic_degraded") == unscoped.get("semantic_degraded"), (
        "两条路径给出的降级文案不一致 —— 之前正是 scoped 有、unscoped 没有")


def test_unscoped_healthy_path_reports_used_and_no_degradation(library, monkeypatch):
    """⚠ 反向：向量腿**正常**时，无作用域路径也不该误报降级。"""
    from app.backend import chat
    path, ids = library
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda self, q: [1., 0.])

    sources, status = chat.retrieve_sources_detailed("这是一条没有英文词的细节问题")
    assert sources
    assert status["semantic"]["state"] == "used", "向量腿正常时 state 应为 used"
    assert not status.get("semantic_degraded"), (
        "向量腿正常时不该报降级 —— 否则等于每次都显示「已降级」")
