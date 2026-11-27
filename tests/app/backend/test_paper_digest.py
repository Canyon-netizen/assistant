"""论文解读（app/backend/paper_digest.py）的判据。

全部离线：临时 papers.db 用真实 schema 建；模型用 FakeClient 注入；
解读库用 tmp_path。不联网、不读真库、不写用户数据目录。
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

SCHEMA_SQL = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")

PAPER_ID = "2607.00083v1"
TITLE = "Dual Encoding for Grounded Paper Reading"

METHOD_TEXT = ("The proposed method uses a dual encoder and a cross-attention fusion layer. "
               "We train the model on 12 scientific domains with 64 GPUs.")
INTRO_TEXT = ("Scientific reading assistants must ground every answer in the paper text. "
              "Existing systems often retrieve unrelated passages.")
RESULTS_TEXT = ("Our system improves recall by 8.2 points over the dense baseline. "
                "Ablations show the fusion layer contributes 3.1 points.")
CONCLUSION_TEXT = ("We conclude that dual encoding is effective for paper question answering, "
                   "while long-document coverage remains an open problem.")
ABSTRACT = ("We study grounded paper reading and propose a dual encoder with cross-attention. "
            "Experiments show +8.2 recall over dense retrieval.")


def _full_text() -> str:
    return "\n\n".join([
        "Dual Encoding for Grounded Paper Reading",
        "Abstract\n" + ABSTRACT,
        "1 Introduction\n" + INTRO_TEXT,
        "2 Method\n" + METHOD_TEXT,
        "3 Results\n" + RESULTS_TEXT,
        "4 Conclusion\n" + CONCLUSION_TEXT,
        "References\n[1] Smith et al. A very large bibliography entry that should be excluded.",
    ])


@pytest.fixture()
def papers_db(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA_SQL)
        con.execute(
            "INSERT INTO papers(id,title,abstract,year,source,meta_json) VALUES(?,?,?,?,?,?)",
            (PAPER_ID, TITLE, ABSTRACT, 2026, "arxiv", "{}"))
        # ⚠ 小节标题必须写在 chunk 正文里：chunks 表只有 section 字段，
        #   而 get_fulltext() 是从 chunk 文本重建全文的（标题行不会自动补）。
        #   不这样构造，测试量到的是「标题识别不到」的兜底路径，
        #   参考文献排除也就永远不会被触发。
        sections = [("", "Dual Encoding for Grounded Paper Reading"),
                    ("Abstract", "Abstract\n" + ABSTRACT),
                    ("1 Introduction", "1 Introduction\n" + INTRO_TEXT),
                    ("2 Method", "2 Method\n" + METHOD_TEXT),
                    ("3 Results", "3 Results\n" + RESULTS_TEXT),
                    ("4 Conclusion", "4 Conclusion\n" + CONCLUSION_TEXT),
                    ("References", "References\n[1] Smith et al. A very large bibliography entry that should be excluded.")]
        for seq, (section, body) in enumerate(sections):
            con.execute("INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES(?,?,?,?,?)",
                        (PAPER_ID, seq, body, section, len(body)))
        # 局部全文路径：没有 meta_json 的 .txt 指针，只能从 chunks 重建。
        con.commit()
    finally:
        con.close()
    monkeypatch.setenv("PAPERS_DB", str(db))
    return db


@pytest.fixture()
def empty_abstract_db(tmp_path, monkeypatch):
    """只有摘要、没有 chunks 的论文：走 abstract 退化分支。"""
    db = tmp_path / "papers.db"
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA_SQL)
        con.execute("INSERT INTO papers(id,title,abstract,year,source,meta_json) VALUES(?,?,?,?,?,?)",
                    ("2607.99999v1", "Abstract Only Paper", ABSTRACT, 2026, "arxiv", "{}"))
        con.commit()
    finally:
        con.close()
    monkeypatch.setenv("PAPERS_DB", str(db))
    return db


class FakeClient:
    model = "fake-digest-model"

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
        return {"text": json.dumps(self.payload, ensure_ascii=False), "truncated": self.truncated}


def _payload(quote=METHOD_TEXT, section="2 Method"):
    return {
        "tldr": "提出双编码器与交叉注意力融合，用于有依据的论文阅读。",
        "problem": "现有系统常检索到无关段落，答案缺少原文依据。",
        "method": "双编码器 + 交叉注意力融合层，在 12 个领域训练。",
        "findings": [{"claim": "方法使用双编码器与交叉注意力融合层", "quote": quote, "section": section}],
        "contributions": ["提出融合层并报告 8.2 点召回提升"],
        "limitations": ["长文档覆盖仍是开放问题"],
        "reusable": ["双编码器结构"],
        "open_questions": ["附录与图表是否也需要覆盖"],
        "reading_note": "只读了部分章节。",
    }


# ── 范围选取 ─────────────────────────────────────────────────────


def test_scope_excludes_references_and_reports_honest_coverage(papers_db):
    scope = digest.build_scope(PAPER_ID)
    assert scope["source_kind"] == "fulltext"
    cov = scope["coverage"]
    assert cov["references_excluded_chars"] > 0
    assert "References" not in cov["sections_included"]
    assert "Bibliography" not in scope["excerpt"]
    assert "very large bibliography entry" not in scope["excerpt"]
    assert 0 < cov["selected_ratio"] <= 1
    assert cov["selected_chars"] > 0
    assert cov["fulltext_available"] is True


def test_scope_falls_back_to_abstract_when_no_chunks(empty_abstract_db):
    scope = digest.build_scope("2607.99999v1")
    assert scope["source_kind"] == "abstract"
    assert scope["coverage"]["selection"] == "abstract_only"
    assert scope["coverage"]["selected_ratio"] == 1.0
    assert "dual encoder" in scope["excerpt"]


def test_scope_missing_paper_is_404(papers_db):
    with pytest.raises(digest.DigestNotFound):
        digest.build_scope("missing-paper")


def test_many_small_sections_are_not_reported_as_100_percent():
    """小节数 > 上限且正文超预算时，比例的分母必须是**全部正文**。

    2026-10-17 实测真库时抓到：抽样 12 个小节后，corpus 只算这 12 个
    ⇒ selected == corpus ⇒ selected_ratio=1.0，而 sections_omitted 非空。
    自相矛盾的数字会被用户读成「整篇都读过了」。
    """
    sections = ["%d Section %s\n%s" % (i, "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[i], "x" * 100)
                for i in range(20)]
    text = "\n\n".join(sections)
    pieces, cov = digest._select_pieces(text, 400)
    assert pieces, "应当至少选出一些片段"
    assert cov["corpus_chars"] >= 2000, "分母必须覆盖全部非参考文献正文"
    assert cov["corpus_chars"] > cov["selected_chars"]
    assert cov["selected_chars"] <= 400
    assert cov["selected_ratio"] == round(cov["selected_chars"] / cov["corpus_chars"], 6)
    assert cov["selected_ratio"] < 1.0, "抽样后 ratio 仍是 1.0 ⇒ 分母算错了"
    assert cov["sections_omitted"], "被抽掉的小节必须列出来"
    assert cov["selection"] == "section_excerpts"


# ── 生成、核验、落库 ─────────────────────────────────────────────


def test_generate_verifies_quote_and_persists(papers_db, tmp_path):
    store = tmp_path / "digests.db"
    client = FakeClient(_payload())
    out = digest.generate_digest(PAPER_ID, store_path=str(store), client=client)
    assert out["status"] == "ok", out
    record = out["record"]
    assert record["state"] == "ok"
    assert record["digest"]["evidence"] == {"total": 1, "verified": 1, "unverified": 0}
    assert record["digest"]["findings"][0]["verified"] is True
    assert record["revision"] == 1
    saved = digest.DigestStore(str(store)).load(PAPER_ID)
    assert saved is not None
    assert saved["record"]["digest"]["tldr"] == record["digest"]["tldr"]
    # 第二次生成：revision 递增，不覆盖成新论文
    out2 = digest.generate_digest(PAPER_ID, store_path=str(store), client=FakeClient(_payload()))
    assert out2["record"]["revision"] == 2


def test_unverified_quote_is_flagged_and_not_called_evidence(papers_db, tmp_path):
    store = tmp_path / "digests.db"
    client = FakeClient(_payload(quote="This sentence is definitely not in the paper."))
    out = digest.generate_digest(PAPER_ID, store_path=str(store), client=client)
    assert out["status"] == "ok"
    rec = out["record"]
    assert rec["state"] == "partial"
    finding = rec["digest"]["findings"][0]
    assert finding["verified"] is False
    assert "未在本次" in finding["verify_reason"]
    assert rec["digest"]["evidence"]["unverified"] == 1
    assert "未核验" in rec["reason"]


def test_quote_whitespace_normalized_counts_as_verified(papers_db, tmp_path):
    quote = METHOD_TEXT.replace(" ", "\n  ", 3)
    out = digest.generate_digest(PAPER_ID, store_path=str(tmp_path / "d.db"),
                                 client=FakeClient(_payload(quote=quote)))
    assert out["record"]["digest"]["findings"][0]["verified"] is True


def test_model_unavailable_returns_explicitly_and_saves_nothing(papers_db, tmp_path, monkeypatch):
    store = tmp_path / "digests.db"
    monkeypatch.setattr(digest, "_build_client", lambda: (None, "配置里没有模型"))
    out = digest.generate_digest(PAPER_ID, store_path=str(store))
    assert out["status"] == "unavailable"
    assert "配置里没有模型" in out["error"]
    assert digest.DigestStore(str(store)).load(PAPER_ID) is None


def test_invalid_json_is_not_saved(papers_db, tmp_path):
    store = tmp_path / "digests.db"
    client = FakeClient(text="这不是 JSON")
    out = digest.generate_digest(PAPER_ID, store_path=str(store), client=client)
    assert out["status"] == "error"
    assert out["attempts"] == 2
    assert "未通过校验" in out["error"]
    assert digest.DigestStore(str(store)).load(PAPER_ID) is None


def test_truncated_model_output_rejected(papers_db, tmp_path):
    store = tmp_path / "digests.db"
    out = digest.generate_digest(PAPER_ID, store_path=str(store),
                                 client=FakeClient(text="{}", truncated=True))
    assert out["status"] == "error"
    assert "截断" in out["error"]
    assert digest.DigestStore(str(store)).load(PAPER_ID) is None


def test_stale_when_paper_text_changes(papers_db, tmp_path):
    store = tmp_path / "digests.db"
    digest.generate_digest(PAPER_ID, store_path=str(store), client=FakeClient(_payload()))
    con = sqlite3.connect(papers_db)
    try:
        con.execute("UPDATE chunks SET text=? WHERE paper_id=? AND section='2 Method'",
                    ("Completely rewritten method section with a different encoder.", PAPER_ID))
        con.commit()
    finally:
        con.close()
    loaded = digest.load_digest(PAPER_ID, store_path=str(store))
    assert loaded["record"] is not None
    assert loaded["stale"] is True


def test_export_markdown_shows_verification(papers_db, tmp_path):
    store = tmp_path / "digests.db"
    digest.generate_digest(PAPER_ID, store_path=str(store), client=FakeClient(_payload()))
    rec = digest.DigestStore(str(store)).load(PAPER_ID)["record"]
    md = digest.markdown_record(rec)
    assert "论文解读" in md
    assert "✅" in md
    assert "阅读范围" in md
    assert "不证明论文结论正确" in md


# ── 输出校验 ─────────────────────────────────────────────────────


def test_duplicate_json_keys_rejected():
    with pytest.raises(digest.DigestError):
        digest._parse_raw('{"tldr":"a","tldr":"b"}')


def test_missing_tldr_rejected():
    with pytest.raises(digest.DigestError):
        digest.normalize_digest({"problem": "p", "method": "m"}, "excerpt")


def test_findings_limit_rejected():
    data = {"tldr": "t", "method": "m", "findings": [
        {"claim": "c", "quote": "q" * 10, "section": "s"}] * (digest.MAX_FINDINGS + 1)}
    with pytest.raises(digest.DigestError):
        digest.normalize_digest(data, "q" * 10)


def test_prompt_is_registered_and_renders_payload():
    from prompts import get_prompt
    prompt = get_prompt(digest.PROMPT_KEY)
    assert prompt.version == "v1"
    text = prompt.render(payload='{"title":"T"}')
    assert "JSON" in text
    assert '{"title":"T"}' in text
    # 提示词要求逐字引句 + 禁止把未报告写成没做（边界必须进提示词，不靠模型自觉）
    assert "逐字" in text
    assert "摘要没有报告" in text


# ── HTTP 路由 ───────────────────────────────────────────────────


@pytest.fixture()
def app(papers_db, tmp_path, monkeypatch):
    store = tmp_path / "digests.db"
    application = FastAPI()
    digest.register_digest_routes(application, store_path=str(store))
    # 模拟 library 的贪婪详情路由：它**必须**排在 digest 之后，
    # 否则 /digest 会被吞成 paper_id（本项目踩过的形状）。
    @application.get("/api/papers/{paper_id:path}")
    async def greedy_detail(paper_id: str):
        return {"status": "detail", "paper_id": paper_id}
    monkeypatch.setattr(digest, "_build_client", lambda: (FakeClient(_payload()), ""))
    return application


def test_http_get_digest_is_not_swallowed_by_greedy_route(app):
    client = TestClient(app)
    r = client.get("/api/papers/%s/digest" % PAPER_ID)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["record"] is None  # 还没生成


def test_http_post_generates_and_get_reads_plus_export(app):
    client = TestClient(app)
    r = client.post("/api/papers/%s/digest" % PAPER_ID)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    r2 = client.get("/api/papers/%s/digest" % PAPER_ID)
    assert r2.status_code == 200
    assert r2.json()["record"]["paper_id"] == PAPER_ID
    r3 = client.get("/api/papers/%s/digest/export" % PAPER_ID)
    assert r3.status_code == 200
    assert "text/markdown" in r3.headers["content-type"]
    assert "论文解读" in r3.text


def test_http_missing_paper_404(app):
    client = TestClient(app)
    r = client.get("/api/papers/no-such-paper/digest")
    assert r.status_code == 404


def test_http_export_404_when_no_record(app):
    client = TestClient(app)
    r = client.get("/api/papers/%s/digest/export" % PAPER_ID)
    assert r.status_code == 404


def test_server_registers_digest_before_greedy_library_route():
    source = (_ROOT / "app" / "backend" / "server.py").read_text(encoding="utf-8")
    assert source.index('_try("paper_digest"') < source.index('_try("library"'), (
        "paper_digest 必须在 library 之前注册，否则 /digest 会被贪婪详情路由吞掉")
