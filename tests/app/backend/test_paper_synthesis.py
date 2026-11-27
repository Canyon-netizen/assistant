"""论文整合（app/backend/paper_synthesis.py）的判据。

全部离线：临时 papers.db 用真实 schema 建；模型用 FakeClient 注入；
整合库用 tmp_path。2~6 篇、逐篇引句核验、降级、stale、路由顺序。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.backend.paper_digest as digest
import app.backend.paper_synthesis as syn

SCHEMA_SQL = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")

PAPERS = {
    "2607.10001v1": ("Dual Encoder for Grounded Reading",
                     "The first paper uses a dual encoder and a cross-attention fusion layer."),
    "2607.10002v1": ("Sparse Retrieval for Scientific QA",
                     "The second paper uses sparse lexical retrieval with query expansion."),
    "2607.10003v1": ("Long-Context Reading Agents",
                     "The third paper uses a long-context agent with iterative re-reading."),
    "2607.10004v1": ("A Benchmark for Paper QA", "The fourth paper proposes a benchmark suite."),
    "2607.10005v1": ("Citation-Aware Summaries", "The fifth paper aligns summaries to citations."),
    "2607.10006v1": ("Multi-Paper Synthesis", "The sixth paper merges evidence across papers."),
    "2607.10007v1": ("Seventh Paper", "The seventh paper is only used for limit tests."),
}


def _full_text(title: str, method: str) -> str:
    return "\n\n".join([
        title,
        "Abstract\n" + method.split(".")[0] + ".",
        "1 Introduction\nScientific reading needs grounded evidence.",
        "2 Method\n" + method,
        "3 Results\nThe method improves recall by 8.2 points.",
        "4 Conclusion\nLong-document coverage remains an open problem.",
        "References\n[1] Smith et al. A bibliography entry that must be excluded.",
    ])


@pytest.fixture()
def papers_db(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA_SQL)
        for pid, (title, method) in PAPERS.items():
            abstract = method.split(".")[0] + "."
            con.execute("INSERT INTO papers(id,title,abstract,year,source,meta_json) "
                        "VALUES(?,?,?,?,?,?)", (pid, title, abstract, 2026, "arxiv", "{}"))
            sections = [("", title), ("Abstract", "Abstract\n" + abstract),
                        ("1 Introduction", "1 Introduction\nScientific reading needs grounded evidence."),
                        ("2 Method", "2 Method\n" + method),
                        ("3 Results", "3 Results\nThe method improves recall by 8.2 points."),
                        ("4 Conclusion", "4 Conclusion\nLong-document coverage remains an open problem."),
                        ("References", "References\n[1] Smith et al. A bibliography entry that must be excluded.")]
            for seq, (section, body) in enumerate(sections):
                con.execute("INSERT INTO chunks(paper_id,seq,text,section,tokens) "
                            "VALUES(?,?,?,?,?)", (pid, seq, body, section, len(body)))
        con.commit()
    finally:
        con.close()
    monkeypatch.setenv("PAPERS_DB", str(db))
    return db


class FakeClient:
    model = "fake-synthesis-model"

    def __init__(self, payload=None, text=None, truncated=False):
        self.payload = payload
        self.text = text
        self.truncated = truncated
        self.calls = 0
        self.last_user = ""

    def chat_full(self, system=None, user=None, temperature=0.0, thinking=False, max_tokens=0):
        self.calls += 1
        self.last_user = user or ""
        if self.text is not None:
            return {"text": self.text, "truncated": self.truncated}
        return {"text": json.dumps(self.payload, ensure_ascii=False),
                "truncated": self.truncated}


def _payload(ids=None, quote_b=None):
    ids = ids or ["2607.10001v1", "2607.10002v1"]
    entries = []
    for pid in ids:
        method = PAPERS[pid][1]
        quote = quote_b if (quote_b and pid == ids[-1]) else method
        entries.append({"paper_id": pid, "claim": "该方法解决有依据的论文阅读",
                        "quote": quote, "section": "2 Method"})
    return {
        "overview": "两篇论文都在解决有依据的论文阅读，但检索路径不同。",
        "dimensions": [{"name": "方法", "entries": entries}],
        "agreements": ["都强调证据必须来自论文正文"],
        "disagreements": [{"claim": "检索路径不同", "papers": ids[:2],
                           "reason": "一篇用稠密双编码器，一篇用稀疏检索"}],
        "gaps": ["长文档覆盖仍未解决"],
        "reusable": ["双编码器结构"],
        "next_steps": ["在本地库上对比两种检索"],
        "reading_note": "只读了部分小节。",
    }


# ── 输入校验 ─────────────────────────────────────────────────────


def test_id_validation():
    with pytest.raises(syn.SynthesisError):
        syn.clean_paper_ids(["a"])
    with pytest.raises(syn.SynthesisError):
        syn.clean_paper_ids(["a", "a"])
    with pytest.raises(syn.SynthesisError):
        syn.clean_paper_ids(["p%d" % i for i in range(syn.MAX_PAPERS + 1)])
    assert syn.clean_paper_ids(["a", "a", "b"]) == ["a", "b"]
    with pytest.raises(syn.SynthesisError):
        syn.clean_paper_ids("not-a-list")


def test_missing_paper_fails_whole_synthesis(papers_db, tmp_path):
    with pytest.raises(syn.SynthesisNotFound):
        syn.build_scopes(["2607.10001v1", "no-such-paper"])


# ── 生成、核验、落库 ─────────────────────────────────────────────


def test_generate_verifies_each_paper_and_persists(papers_db, tmp_path):
    store = tmp_path / "syn.db"
    ids = ["2607.10001v1", "2607.10002v1"]
    out = syn.generate_synthesis(ids, store_path=str(store), client=FakeClient(_payload(ids)))
    assert out["status"] == "ok", out
    rec = out["record"]
    assert rec["state"] == "ok"
    assert rec["synthesis"]["evidence"] == {"total": 2, "verified": 2, "unverified": 0}
    # 每篇的阅读范围都落库，且 2 篇时预算 = 24000//2 = 12000
    assert len(rec["papers"]) == 2
    assert [p["coverage"]["input_limit"] for p in rec["papers"]] == [12000, 12000]
    assert rec["sources"].keys() == set(ids)
    saved = syn.SynthesisStore(str(store)).load(rec["record_id"])
    assert saved is not None
    assert saved["record"]["paper_ids"] == ids


def test_unverified_quote_is_flagged_not_evidence(papers_db, tmp_path):
    store = tmp_path / "syn.db"
    ids = ["2607.10001v1", "2607.10002v1"]
    out = syn.generate_synthesis(
        ids, store_path=str(store),
        client=FakeClient(_payload(ids, quote_b="This sentence is not in the second paper.")))
    assert out["status"] == "ok"
    rec = out["record"]
    assert rec["state"] == "partial"
    entries = rec["synthesis"]["dimensions"][0]["entries"]
    assert [e["verified"] for e in entries] == [True, False]
    assert "未在" in entries[1]["verify_reason"]
    assert rec["synthesis"]["evidence"]["unverified"] == 1


def test_entry_pointing_to_unknown_paper_fails(papers_db, tmp_path):
    store = tmp_path / "syn.db"
    payload = _payload()
    payload["dimensions"][0]["entries"][0]["paper_id"] = "2607.99999v1"
    out = syn.generate_synthesis(["2607.10001v1", "2607.10002v1"],
                                 store_path=str(store), client=FakeClient(payload))
    assert out["status"] == "error"
    assert out["attempts"] == 2
    assert "未提供的论文" in out["error"]
    assert not syn.SynthesisStore(str(store)).load("0" * 32)


def test_disagreement_needs_two_provided_papers(papers_db, tmp_path):
    payload = _payload()
    payload["disagreements"][0]["papers"] = ["2607.10001v1"]
    out = syn.generate_synthesis(["2607.10001v1", "2607.10002v1"],
                                 store_path=str(tmp_path / "s.db"), client=FakeClient(payload))
    assert out["status"] == "error"
    assert "两篇论文" in out["error"]


def test_model_unavailable_degrades_explicitly(papers_db, tmp_path, monkeypatch):
    monkeypatch.setattr(syn, "_build_client", lambda: (None, "配置里没有模型"))
    out = syn.generate_synthesis(["2607.10001v1", "2607.10002v1"],
                                 store_path=str(tmp_path / "s.db"))
    assert out["status"] == "unavailable"
    assert "配置里没有模型" in out["error"]


def test_invalid_json_not_saved(papers_db, tmp_path):
    store = tmp_path / "s.db"
    out = syn.generate_synthesis(["2607.10001v1", "2607.10002v1"],
                                 store_path=str(store), client=FakeClient(text="not json"))
    assert out["status"] == "error"
    assert out["attempts"] == 2
    # 失败时连库文件都不该被创建（不落半份记录）。
    assert not store.exists()


def test_truncated_output_rejected(papers_db, tmp_path):
    out = syn.generate_synthesis(["2607.10001v1", "2607.10002v1"],
                                 store_path=str(tmp_path / "s.db"),
                                 client=FakeClient(text="{}", truncated=True))
    assert out["status"] == "error"
    assert "截断" in out["error"]


def test_three_papers_work(papers_db, tmp_path):
    ids = ["2607.10001v1", "2607.10002v1", "2607.10003v1"]
    out = syn.generate_synthesis(ids, store_path=str(tmp_path / "s.db"),
                                 client=FakeClient(_payload(ids)))
    assert out["status"] == "ok", out
    assert out["record"]["synthesis"]["evidence"]["verified"] == 3
    assert out["record"]["papers"][0]["coverage"]["input_limit"] == 8000


def test_stale_when_one_paper_changes(papers_db, tmp_path):
    store = tmp_path / "s.db"
    ids = ["2607.10001v1", "2607.10002v1"]
    out = syn.generate_synthesis(ids, store_path=str(store), client=FakeClient(_payload(ids)))
    rid = out["record"]["record_id"]
    con = sqlite3.connect(papers_db)
    try:
        con.execute("UPDATE chunks SET text=? WHERE paper_id=? AND section='2 Method'",
                    ("2 Method\nA completely rewritten method.", ids[1]))
        con.commit()
    finally:
        con.close()
    loaded = syn.load_synthesis(rid, store_path=str(store))
    assert loaded["record"] is not None
    assert loaded["stale"] is True
    assert "正文已变化" in loaded["reason"]


def test_export_markdown_shows_per_paper_verification(papers_db, tmp_path):
    store = tmp_path / "s.db"
    ids = ["2607.10001v1", "2607.10002v1"]
    out = syn.generate_synthesis(ids, store_path=str(store), client=FakeClient(_payload(ids)))
    rec = syn.SynthesisStore(str(store)).load(out["record"]["record_id"])["record"]
    md = syn.markdown_record(rec)
    assert "论文整合" in md
    assert "✅" in md
    assert "参与论文与阅读范围" in md
    assert "不证明论文结论正确" in md


# ── 提示词与路由 ─────────────────────────────────────────────────


def test_prompt_registered_and_renders_payload():
    from prompts import get_prompt
    prompt = get_prompt(syn.PROMPT_KEY)
    assert prompt.version == "v1"
    text = prompt.render(payload='{"papers":[]}')
    assert "JSON" in text and "paper_id" in text


def test_server_registers_synthesis_before_greedy_library_route():
    source = (_ROOT / "app" / "backend" / "server.py").read_text(encoding="utf-8")
    assert source.index('_try("paper_digest"') < source.index('_try("paper_synthesis"')
    assert source.index('_try("paper_synthesis"') < source.index('_try("library"')


@pytest.fixture()
def app(papers_db, tmp_path, monkeypatch):
    store = tmp_path / "s.db"
    application = FastAPI()
    syn.register_synthesis_routes(application, store_path=str(store))
    # 模拟 library 的贪婪详情路由：必须排在 synthesis 之后。
    @application.get("/api/papers/{paper_id:path}")
    async def greedy_detail(paper_id: str):
        return {"status": "detail", "paper_id": paper_id}
    monkeypatch.setattr(
        syn, "_build_client",
        lambda: (FakeClient(_payload(["2607.10001v1", "2607.10002v1"])), ""))
    return application


def test_http_create_read_export(app):
    client = TestClient(app)
    r = client.post("/api/papers/synthesis",
                    json={"paper_ids": ["2607.10001v1", "2607.10002v1"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    rid = body["record"]["record_id"]
    r2 = client.get("/api/papers/synthesis/%s" % rid)
    assert r2.status_code == 200
    assert r2.json()["record"]["record_id"] == rid
    r3 = client.get("/api/papers/synthesis/%s/export" % rid)
    assert r3.status_code == 200
    assert "text/markdown" in r3.headers["content-type"]
    assert "论文整合" in r3.text


def test_http_invalid_ids_422_and_missing_record_404(app):
    client = TestClient(app)
    r = client.post("/api/papers/synthesis", json={"paper_ids": ["2607.10001v1"]})
    assert r.status_code == 422
    r2 = client.get("/api/papers/synthesis/%s" % ("0" * 32))
    assert r2.status_code == 404
    r3 = client.get("/api/papers/synthesis/bad-id")
    assert r3.status_code == 404
