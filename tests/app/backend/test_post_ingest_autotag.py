"""入库后自动打标 + 向量决策 + 状态报告的判据（离线）。

覆盖：
- scripts.tag_papers.apply_tags 只处理给定 id、清理旧轴、返回计数；
- ingest_arxiv 返回本轮 ids；
- run_pull 的 post_ingest 钩子：成功/异常不连累入库；
- app 的 _auto_tag_after_ingest 真打标；
- _embed_decision 显式/自动四态；
- JOB.payload 把 embedding/autotag 与原因写进状态。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from db import connect
from db.arxiv_pull import run_pull
from scripts.papers.tag_papers import apply_tags
from app.backend import arxiv_pull_api as api


def _conn(tmp_path):
    return connect(str(tmp_path / "p.db"))


def _paper(aid="2607.00001v1", title="Large Language Model Reasoning with Chain of Thought"):
    return {"arxiv_id": aid, "title": title,
            "abstract": "We study reasoning in large language models with chain of thought.",
            "authors": ["A"], "published": "2026-10-01T00:00:00Z",
            "categories": ["cs.LG"], "arxiv_url": "u", "pdf_url": "p"}


def _add(conn, pid="p1", title="Large Language Model Reasoning with Chain of Thought",
         meta="{}"):
    conn.execute("INSERT INTO papers(id,title,abstract,source,meta_json) VALUES(?,?,?,?,?)",
                 (pid, title, "abstract text", "arxiv", meta))
    conn.commit()


class TestApplyTags:
    def test_only_given_ids_are_touched(self, tmp_path):
        conn = _conn(tmp_path)
        _add(conn, "p1")
        _add(conn, "p2", meta=json.dumps({"categories": {"task": ["keep_me"]}}))
        out = apply_tags(conn, ["p1"])
        assert out["state"] == "ok" and out["papers"] == 1 and out["tagged"] == 1
        m1 = json.loads(conn.execute("SELECT meta_json FROM papers WHERE id='p1'").fetchone()[0])
        m2 = json.loads(conn.execute("SELECT meta_json FROM papers WHERE id='p2'").fetchone()[0])
        assert m1["tagger_version"] and m1["categories"]["task"]
        assert m2["categories"]["task"] == ["keep_me"], "未指定的论文被改了"

    def test_clears_own_old_axes_but_not_foreign_method(self, tmp_path):
        conn = _conn(tmp_path)
        meta = {"categories": {"task": ["old"], "type": ["old"], "method": ["m1"]},
                "tagger_version": "controlled_vocab_v3"}
        _add(conn, "p1", meta=json.dumps(meta))
        apply_tags(conn, ["p1"])
        m = json.loads(conn.execute("SELECT meta_json FROM papers WHERE id='p1'").fetchone()[0])
        assert "old" not in m["categories"]["task"] and "old" not in m["categories"]["type"]
        assert m["categories"]["method"] == []  # 打过本脚本标记 ⇒ method 清掉

    def test_unknown_id_is_zero_not_error(self, tmp_path):
        conn = _conn(tmp_path)
        out = apply_tags(conn, ["nope"])
        assert out["state"] == "ok" and out["papers"] == 0


class TestIngestIds:
    def test_ingest_returns_ids(self, tmp_path):
        from db.arxiv_source import ingest_arxiv
        conn = _conn(tmp_path)
        stats = ingest_arxiv(conn, [_paper()], embed=False)
        assert stats["papers"] == 1
        assert stats["ids"] == ["2607.00001v1"]


class TestPostIngestHook:
    def test_run_pull_calls_post_ingest_with_ids(self, tmp_path, monkeypatch):
        import skills.research.arxiv_daily as daily
        monkeypatch.setattr(daily, "fetch_new_detailed",
                            lambda sub, seen, arxiv_runner=None: ([_paper()], []))
        conn = _conn(tmp_path)
        seen = []
        report = run_pull(conn, {"name": "t", "keywords": [], "categories": [],
                                 "max_results": 5},
                          download_fulltext=False, embed=False,
                          post_ingest=lambda c, ids: (seen.append(list(ids)) or
                                                      {"state": "ok", "papers": len(ids)}))
        assert report["ok"] is True
        assert seen == [["2607.00001v1"]]
        assert report["post_ingest"]["state"] == "ok"

    def test_hook_exception_does_not_fail_ingest(self, tmp_path, monkeypatch):
        import skills.research.arxiv_daily as daily
        monkeypatch.setattr(daily, "fetch_new_detailed",
                            lambda sub, seen, arxiv_runner=None: ([_paper()], []))
        conn = _conn(tmp_path)
        report = run_pull(conn, {"name": "t", "keywords": [], "categories": [],
                                 "max_results": 5},
                          download_fulltext=False, embed=False,
                          post_ingest=lambda c, ids: (_ for _ in ()).throw(RuntimeError("boom")))
        assert report["ok"] is True, "后处理失败不该把已入库判成失败"
        assert report["post_ingest"]["state"] == "error"
        assert "boom" in report["post_ingest"]["reason"]

    def test_auto_tag_hook_really_tags_new_paper(self, tmp_path, monkeypatch):
        import skills.research.arxiv_daily as daily
        monkeypatch.setattr(daily, "fetch_new_detailed",
                            lambda sub, seen, arxiv_runner=None: ([_paper()], []))
        conn = _conn(tmp_path)
        report = run_pull(conn, {"name": "t", "keywords": [], "categories": [],
                                 "max_results": 5},
                          download_fulltext=False, embed=False,
                          post_ingest=api._auto_tag_after_ingest)
        assert report["ok"] is True
        assert report["post_ingest"]["state"] == "ok", report["post_ingest"]
        row = conn.execute("SELECT meta_json FROM papers WHERE id='2607.00001v1'").fetchone()
        meta = json.loads(row[0])
        assert meta.get("tagger_version")
        assert meta["categories"].get("task"), "新论文没有被打上 task 标签"


class TestEmbedDecision:
    @pytest.mark.parametrize("probe,flag,state", [
        (True, True, "ok"),
        (False, False, "unavailable"),
        ("busy", False, "busy"),
        (None, False, "unknown"),
    ])
    def test_auto_probe_states(self, probe, flag, state, monkeypatch):
        from app.backend import library
        monkeypatch.setattr(library, "_probe_embed_backend", lambda: (probe, "detail"))
        f, s, d = api._embed_decision(None)
        assert (f, s) == (flag, state) and d

    def test_explicit_value_wins(self, monkeypatch):
        from app.backend import library
        monkeypatch.setattr(library, "_probe_embed_backend",
                            lambda: pytest.fail("显式值不该再探针"))
        assert api._embed_decision(True)[:2] == (True, "ok")
        assert api._embed_decision(False)[:2] == (False, "disabled")


class TestPayloadReporting:
    @pytest.fixture(autouse=True)
    def reset_job(self):
        api.JOB.reset("test")
        yield
        api.JOB.reset("test")

    def _db(self, tmp_path, monkeypatch, chunks=2):
        dbp = tmp_path / "status.db"
        con = sqlite3.connect(str(dbp))
        con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
        con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
        now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        con.execute("INSERT INTO papers VALUES ('a', ?)", (now,))
        for i in range(chunks):
            con.execute("INSERT INTO chunks VALUES ('a',?,?)", (i, "x"))
        con.commit(); con.close()
        from core import paths as paths_mod
        monkeypatch.setattr(paths_mod, "data_path", lambda *a, **k: dbp)

    def test_payload_exposes_embedding_and_autotag(self, tmp_path, monkeypatch):
        self._db(tmp_path, monkeypatch)
        api.JOB.ingested = 1
        api.JOB.started_at = time.time()
        api.JOB.report = {
            "embed_done": False,
            "embedding": {"requested": False, "state": "unavailable",
                          "detail": "后端没起", "vectors": 0},
            "post_ingest": {"state": "ok", "papers": 1, "tagged": 1},
        }
        p = api.JOB.payload()
        assert p["semantic_ready"] is False
        assert p["embedding"]["state"] == "unavailable"
        assert p["autotag"]["tagged"] == 1
        assert "嵌入后端不可用" in p["notice"]
        assert "自动打标 1 篇" in p["notice"]

    def test_payload_says_autotag_unavailable(self, tmp_path, monkeypatch):
        self._db(tmp_path, monkeypatch)
        api.JOB.ingested = 1
        api.JOB.started_at = time.time()
        api.JOB.report = {"post_ingest": {"state": "unavailable",
                                          "reason": "未随应用打包"}}
        p = api.JOB.payload()
        assert "自动打标未执行" in p["notice"] and "未随应用打包" in p["notice"]
