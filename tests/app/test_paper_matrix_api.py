"""对比矩阵 HTTP 闭环，使用临时库和离线模型流。"""
import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from time import monotonic, sleep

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
JOBS = API + "/jobs"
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


def test_matrix_history_survives_corrupt_snapshot_and_opens_legacy_preview(setup):
    client, root = setup
    body = {"project_id": PROJECT, "paper_ids": IDS, "use_llm": False}
    legacy, broken = [client.post(API, json=body).json() for _ in range(2)]
    for key in ("markdown", "mode", "synthesis", "synthesis_note"):
        legacy.pop(key)
    with closing(open_state(root / "assistant_state.db")) as conn, conn:
        conn.executemany("UPDATE paper_matrices SET matrix_json=? WHERE matrix_id=?", [
            (json.dumps(legacy), legacy["matrix_id"]),
            (json.dumps(dict(broken, mode="\ud800")), broken["matrix_id"]),
        ])
    history = client.get(API, params={"project_id": PROJECT})
    assert history.status_code == 200, history.text
    items = {item["matrix_id"]: item for item in history.json()["items"]}
    assert items[broken["matrix_id"]]["mode"] == ""
    assert items[legacy["matrix_id"]]["mode"] == "extractive_preview"
    path = API + "/" + legacy["matrix_id"]
    detail = client.get(path)
    assert detail.status_code == 200, detail.text
    assert detail.json()["mode"] == "extractive_preview" and detail.json()["synthesis"] == []
    assert "章节原文预览" in detail.json()["markdown"]
    assert client.get(path + "/export", params={"format": "md"}).text == detail.json()["markdown"]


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


def _wait_for_job(client, path, predicate):
    deadline = monotonic() + 5
    while True:
        response = client.get(path)
        assert response.status_code == 200, response.text
        job = response.json()
        if predicate(job):
            return job
        assert monotonic() < deadline, job
        sleep(0.01)


def test_matrix_jobs_enforce_and_release_the_concurrent_limit(setup, monkeypatch):
    client, _ = setup
    release = Event()
    build_matrix = api.matrix.build_matrix

    def build(*args, **kwargs):
        assert release.wait(5)
        return build_matrix(*args, **kwargs)

    monkeypatch.setattr(api.matrix, "build_matrix", build)
    body = {"paper_ids": IDS, "use_llm": False}
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(lambda pid: client.post(JOBS, json=dict(body, project_id=pid)),
                                      (PROJECT, OTHER, PROJECT)))
        assert sorted(response.status_code for response in responses) == [202, 202, 429]
        rejected, = (response for response in responses if response.status_code == 429)
        assert "等待" in rejected.json()["detail"] and "取消" in rejected.json()["detail"]
        admitted = {response.json()["job_id"] for response in responses if response.status_code == 202}
        assert {job["job_id"] for job in client.get(JOBS, params={"active_only": True}).json()["items"]} == admitted
        cancelled = next(iter(admitted))
        assert client.post(JOBS + "/" + cancelled + "/cancel").json()["status"] == "cancelled"
        assert client.post(JOBS, json=body).status_code == 429
    finally:
        release.set()
    still_running, = admitted - {cancelled}
    _wait_for_job(client, JOBS + "/" + still_running, lambda job: job["status"] == "done")
    next_job = client.post(JOBS, json=body)
    assert next_job.status_code == 202, next_job.text
    _wait_for_job(client, JOBS + "/" + next_job.json()["job_id"], lambda job: job["status"] == "done")


def test_matrix_job_reports_progress_and_saves_the_completed_result(setup, monkeypatch):
    client, _ = setup
    release_second, release_synthesis = Event(), Event()
    monkeypatch.setattr(api, "_desktop_model", lambda: StreamClient([]))

    def extract(caller, paper, keys, *args):
        if paper["paper_id"] == IDS[1]:
            assert release_second.wait(5)
        return {key: dict(summary="原文未提及", status="not_mentioned", chunk_ids=[], section="",
                          quote="", evidence_verified=True) for key in keys}

    def synthesize(*args):
        assert release_synthesis.wait(5)
        return ["【判断】可核对实际开销。"], "ok", ""

    monkeypatch.setattr(api.matrix, "_extract", extract)
    monkeypatch.setattr(api.matrix, "_synthesize", synthesize)
    try:
        assert client.get(JOBS).json() == {"items": []}
        response = client.post(JOBS, json={
            "project_id": PROJECT, "paper_ids": ["arxiv:2611.26516", IDS[1]], "title": " 实验对比 ",
        })
        assert response.status_code == 202, response.text
        receipt = response.json()
        assert receipt == dict(job_id=receipt["job_id"], project_id=PROJECT, title="实验对比", status="running",
                               total=2, completed=0, phase="queued", current_paper_id="", current_title="",
                               elapsed_s=0.0, created_at=receipt["created_at"])
        path = JOBS + "/" + receipt["job_id"]
        progress = _wait_for_job(client, path, lambda job: job["completed"] == 1)
        assert progress["phase"] == "extracting" and progress["current_paper_id"] in IDS
        assert progress["current_title"] in ("Paper 1", "Paper 2") and progress["status"] == "running"
        assert client.get(JOBS, params={"project_id": OTHER, "active_only": True}).json() == {"items": []}
        assert client.get(JOBS, params={"project_id": PROJECT, "active_only": True}).json()["items"][0]["job_id"] == receipt["job_id"]
        assert client.get(API).json() == {"items": []}
        release_second.set()
        progress = _wait_for_job(client, path, lambda job: job["phase"] == "synthesizing")
        assert progress["completed"] == 2 and progress["current_title"] == ""
        assert client.get(API).json() == {"items": []}
        release_synthesis.set()
        done = _wait_for_job(client, path, lambda job: job["status"] == "done")
        assert done["matrix"]["paper_ids"] == IDS and "横向洞察" in done["matrix"]["markdown"]
        assert client.get(API + "/" + done["matrix_id"]).json() == done["matrix"]
        assert client.get(JOBS, params={"project_id": PROJECT, "active_only": True}).json() == {"items": []}
        assert client.post(path + "/cancel").json() == done
    finally:
        release_second.set()
        release_synthesis.set()


def test_matrix_job_cancel_mid_extraction_prevents_synthesis_and_save(setup, monkeypatch):
    client, _ = setup
    extracting, release, ended = Event(), Event(), Event()
    build_matrix = api.matrix.build_matrix
    monkeypatch.setattr(api, "_desktop_model", lambda: StreamClient([]))

    def build(*args, **kwargs):
        try:
            return build_matrix(*args, **kwargs)
        finally:
            ended.set()

    def extract(caller, paper, keys, *args):
        extracting.set()
        assert release.wait(5)
        return {key: {"chunk_ids": []} for key in keys}

    def unexpected_synthesis(*args):
        pytest.fail("取消的任务不得综合")

    monkeypatch.setattr(api.matrix, "build_matrix", build)
    monkeypatch.setattr(api.matrix, "_extract", extract)
    monkeypatch.setattr(api.matrix, "_synthesize", unexpected_synthesis)
    try:
        response = client.post(JOBS, json={"paper_ids": IDS})
        assert response.status_code == 202 and extracting.wait(5)
        path = JOBS + "/" + response.json()["job_id"]
        cancelled = client.post(path + "/cancel").json()
        assert cancelled["status"] == "cancelled"
        assert client.get(path).json() == cancelled
    finally:
        release.set()
    assert ended.wait(5)
    assert client.get(JOBS, params={"active_only": True}).json() == {"items": []}
    assert client.get(API).json() == {"items": []}


@pytest.mark.parametrize(("body", "status"), [
    ({"paper_ids": [IDS[0]]}, 422),
    ({"paper_ids": IDS, "dimensions": ["method", " method "]}, 422),
    ({"paper_ids": IDS, "project_id": "invalid"}, 422),
    ({"paper_ids": IDS, "project_id": "c" * 32}, 404),
    ({"paper_ids": [IDS[0], "missing"]}, 404),
])
def test_matrix_job_rejects_invalid_input_before_registration(setup, body, status):
    client, _ = setup
    assert client.post(JOBS, json=body).status_code == status
    assert client.get(JOBS).json() == {"items": []}


def test_matrix_job_preflights_databases_before_registration(setup, monkeypatch):
    client, root = setup
    body = {"paper_ids": IDS, "use_llm": False}
    with monkeypatch.context() as config:
        config.setenv("PAPERS_DB", str(root / "missing.db"))
        assert client.post(JOBS, json=body).status_code == 503
    with monkeypatch.context() as config:
        broken = root / "broken-state"
        broken.mkdir()
        (broken / "assistant_state.db").mkdir()
        config.setenv("ASSISTANT_DATA_DIR", str(broken))
        assert client.post(JOBS, json=body).status_code == 503
    with closing(connect(str(root / "papers.db"), ensure_schema=False)) as conn, conn:
        conn.execute("DROP TABLE chunks")
    assert client.post(JOBS, json=body).status_code == 503
    assert client.get(JOBS).json() == {"items": []}


def test_matrix_job_reports_model_failure_without_saving(setup, monkeypatch):
    client, _ = setup
    monkeypatch.setattr(api, "_desktop_model", lambda: None)
    response = client.post(JOBS, json={"paper_ids": IDS})
    assert response.status_code == 202
    path = JOBS + "/" + response.json()["job_id"]
    failed = _wait_for_job(client, path, lambda job: job["status"] == "failed")
    assert "未配置" in failed["error"]
    assert client.post(path + "/cancel").json() == failed
    assert client.get(JOBS + "/missing").status_code == 404
    assert client.get(API).json() == {"items": []}


def test_matrix_jobs_keep_fifty_recent_receipts_and_saved_history(setup):
    client, _ = setup
    finished = []
    for _ in range(52):
        response = client.post(JOBS, json={"paper_ids": IDS, "use_llm": False})
        assert response.status_code == 202, response.text
        path = JOBS + "/" + response.json()["job_id"]
        finished.append(_wait_for_job(client, path, lambda job: job["status"] == "done"))
    listed = client.get(JOBS).json()["items"]
    assert [item["job_id"] for item in listed] == [job["job_id"] for job in reversed(finished[-50:])]
    assert client.get(JOBS + "/" + finished[0]["job_id"]).status_code == 404
    assert client.get(API + "/" + finished[0]["matrix_id"]).status_code == 200
