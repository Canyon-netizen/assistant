"""对比矩阵 HTTP 闭环，使用临时库和离线模型流。"""
import csv
import io
import json
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import paper_matrix_api as api
from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectStore
from db import connect
from mcp_server.state import open_state
from tests.reading.fakes import StreamClient


API = "/api/papers/compare-matrix"
PROJECT = "a" * 32
OTHER = "b" * 32
IDS = ["2611.26516v1", "2611.26517v1"]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """启动临时 API，保留产品路由与真实状态库行为。"""
    papers_db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(papers_db))
    for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    with closing(connect(str(papers_db))) as conn, conn:
        for n, key in enumerate(IDS, 1):
            conn.execute("INSERT INTO papers (id,title,abstract,year) VALUES (?,?,?,?)",
                         (key, f"Paper {n}", f"Abstract {n}.", 2026))
            conn.execute("INSERT INTO chunks (id,paper_id,seq,section,text) VALUES (?,?,?,?,?)",
                         (n, key, 0, "Method", f"Encoder {n} uses 64 features."))
    for pid in (PROJECT, OTHER):
        ProjectStore().create({"request_id": pid, "title": "课题", "objective": "核对实验"})
    app = FastAPI()
    api.register_paper_matrix_routes(app)

    @app.get("/api/papers/{paper_id:path}")
    def library(paper_id: str) -> dict:
        return {"paper_id": paper_id}

    with TestClient(app) as client:
        yield client, tmp_path


def _model(monkeypatch):
    scripts = []
    for n in (1, 2):
        data = {
            "method": {"summary": f"Encoder {n} 使用 64 维特征", "status": "found",
                       "quote": f"Encoder {n} uses 64 features.", "chunk_ids": [n], "section": "错误的章节"},
            "成本": {"summary": "原文未提及", "status": "not_mentioned", "quote": "",
                   "chunk_ids": [], "section": ""},
        }
        scripts.append({"text": json.dumps(data, ensure_ascii=False)})
    scripts.append({"text": json.dumps([
        "【作者】两篇都使用 64 维特征。",
        "【判断】这些选段未提供可比的成本信息。",
        "【建议】在同一硬件上测量成本。",
    ], ensure_ascii=False)})
    fake = StreamClient(scripts)
    monkeypatch.setattr(api, "_desktop_model", lambda: fake)
    return fake


def test_build_list_get_and_export(setup, monkeypatch):
    """完成 POST、课题历史、详情与三种下载，并验证 Caller 写入同一个状态库。"""
    client, root = setup
    fake = _model(monkeypatch)
    assert client.get(API, params={"project_id": PROJECT}).json() == {"items": []}
    response = client.post(API, json={
        "project_id": PROJECT, "paper_ids": ["arxiv:2611.26516", IDS[1]],
        "dimensions": ["method", "成本"], "title": "方法对比",
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["paper_ids"] == IDS and result["model"] == fake.model
    assert result["stats"]["verified_cells"] == 2 and result["stats"]["not_mentioned_cells"] == 2
    assert result["papers"][0]["cells"]["method"]["section"] == "Method"
    assert result["synthesis"][0].startswith("【作者】")
    assert "Encoder 1 uses 64 features." in result["markdown"]
    path = API + "/" + result["matrix_id"]
    history = client.get(API, params={"project_id": PROJECT, "limit": 1}).json()["items"]
    assert len(history) == 1 and history[0]["title"] == "方法对比"
    assert history[0]["matrix_id"] == result["matrix_id"] and "papers" not in history[0]
    assert client.get(API, params={"project_id": OTHER}).json() == {"items": []}
    assert client.get(path).json() == result
    for fmt, media, extension in (("md", "text/markdown", "md"),
                                   ("latex", "application/x-latex", "tex"),
                                   ("csv", "text/csv", "csv")):
        export = client.get(path + "/export", params={"format": fmt})
        assert export.status_code == 200
        assert export.headers["content-type"].startswith(media)
        assert export.headers["content-disposition"] == f'attachment; filename="paper-matrix-{result["matrix_id"]}.{extension}"'
        if fmt == "md":
            assert export.text == result["markdown"]
        if fmt == "latex":
            assert r"\toprule" in export.text
        if fmt == "csv":
            rows = list(csv.DictReader(io.StringIO(export.text)))
            assert list(rows[0])[-2:] == ["成本", "成本_evidence"]
            assert "§Method #1" in rows[0]["method_evidence"]
    with closing(open_state(root / "assistant_state.db")) as conn:
        names = conn.execute("SELECT name FROM run_events ORDER BY rowid").fetchall()
    assert names == [("matrix-extract",), ("matrix-extract",), ("matrix-synthesis",)]
    assert len(fake.requests) == 3 and all(kwargs["thinking"] is False for _, _, kwargs in fake.requests)


def test_project_autoselect_reads_first_ten_active_in_shelf_order(setup):
    """只有 project_id 时复用真实文献架，验证移出过滤和前十顺序。"""
    client, root = setup
    shelf = PaperShelfStore()
    papers = [f"extra:{i:02}" for i in range(12)]
    with closing(connect(str(root / "papers.db"), ensure_schema=False)) as conn, conn:
        conn.executemany("INSERT INTO papers (id,title) VALUES (?,?)", [(key, key) for key in papers])
    with shelf.connection() as conn:
        conn.executemany("INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)", [
            (PROJECT, key, key, "", "unread", "removed" if i == 11 else "active", i + 1, i + 1)
            for i, key in enumerate(papers)
        ])
    response = client.post(API, json={"project_id": PROJECT, "use_llm": False})
    assert response.status_code == 200, response.text
    assert response.json()["paper_ids"] == papers[1:11][::-1]
    assert response.json()["mode"] == "extractive_preview"


def test_explicit_environment_model_target(setup, monkeypatch):
    """环境目标沿用 LLMClient，且只使用该目标对应的凭据。"""
    from skills import router

    client, _ = setup
    fake = _model(monkeypatch)
    config = {}

    def from_environment(**kwargs):
        config.update(kwargs)
        return fake

    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "matrix-test")
    monkeypatch.setattr(router, "LLMClient", from_environment)
    response = client.post(API, json={"paper_ids": IDS, "dimensions": ["method", "成本"]})
    assert response.status_code == 200, response.text
    assert config == {"base_url": "http://127.0.0.1:11434/v1", "model": "matrix-test", "api_key": "ollama"}


@pytest.mark.parametrize("body", [
    {}, {"paper_ids": [IDS[0]]}, {"paper_ids": IDS, "dimensions": ["method"]},
    {"paper_ids": IDS, "use_llm": "false"}, {"project_id": "not-a-project"},
    {"paper_ids": IDS, "dimensions": ["method", "method"]},
    {"paper_ids": IDS, "use_lllm": False},
])
def test_invalid_request_returns_422(setup, body):
    """无效参数在进入模型前报 422。"""
    client, _ = setup
    assert client.post(API, json=body).status_code == 422


def test_not_found_and_query_validation(setup):
    """论文、课题、矩阵不存在时明确报 404，非法查询报 422。"""
    client, _ = setup
    assert client.post(API, json={"paper_ids": [IDS[0], "missing"], "use_llm": False}).status_code == 404
    assert client.post(API, json={"project_id": "c" * 32, "use_llm": False}).status_code == 404
    assert client.get(API + "/missing").status_code == 404
    assert client.get(API + "/missing/export?format=csv").status_code == 404
    assert client.get(API + "/missing/export?format=json").status_code == 422
    assert client.get(API + "?limit=0").status_code == 422


def test_unavailable_model_and_databases_return_503(setup, monkeypatch):
    """模型或 SQLite 不可用时显式报错，失败生成不留下快照。"""
    client, root = setup
    fake = StreamClient([RuntimeError("provider offline")])
    monkeypatch.setattr(api, "_desktop_model", lambda: fake)
    result = client.post(API, json={"paper_ids": IDS})
    assert result.status_code == 503 and IDS[0] in result.json()["detail"]
    assert client.get(API).json() == {"items": []}
    monkeypatch.setattr(api, "_desktop_model", lambda: None)
    assert client.post(API, json={"paper_ids": IDS}).status_code == 503
    monkeypatch.setenv("PAPERS_DB", str(root / "missing.db"))
    assert client.post(API, json={"paper_ids": IDS, "use_llm": False}).status_code == 503
    assert not (root / "missing.db").exists()
    broken = root / "broken-state"
    broken.mkdir()
    (broken / "assistant_state.db").mkdir()
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(broken))
    assert client.get(API).status_code == 503
