"""Exercise offline project recovery and research skills through the app."""

import hashlib
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.backend import proactive_scheduler, research_projects
from app.backend.server import create_app
from workflows.history import RunHistory


PROJECT_ID = "a" * 32
PROJECT_API = f"/api/research-projects/{PROJECT_ID}"
TASK_API = "/api/proactive/task-reminders"
PAPER_ID = "fixture:project-recovery"
PAPER_TEXT = "控制组使用固定预算。The baseline uses the same budget."
RUN_ID = "project-recovery-smoke"
CRASH_CODE = 17
STEP_OUTPUT = "Offline fixture output persisted before interruption."
LEGACY_PROJECT = {
    "title": "离线验收课题",
    "objective": "升级后核对原文和已有工作流",
    "stage": "literature",
}

INTERRUPTED_RUN = """
import os
import sys

from workflows import run_workflow
from workflows.history import RunHistory

template, task_id, task_title, run_id, output, crash_code = sys.argv[1:]

class OfflineModel:
    calls = 0

    def chat(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 2:
            os._exit(int(crash_code))
        return output

record = RunHistory().start(
    "project-recovery", template, run_id,
    task_context={"id": task_id, "title": task_title, "source": None},
    task_request_hash="c" * 64,
)
run_workflow(template, llm=OfflineModel(), recorder=record, run_id=run_id)
"""


def _seed_offline_data(root):
    with sqlite3.connect(root / "research_projects.db") as db:
        db.execute("""CREATE TABLE research_projects (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL,
            stage TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL, request_hash TEXT NOT NULL
        )""")
        db.execute(
            "INSERT INTO research_projects VALUES (?, ?, ?, ?, 'active', 1, 100, 100, ?)",
            (PROJECT_ID, *LEGACY_PROJECT.values(), research_projects._request_digest(LEGACY_PROJECT)),
        )
    with sqlite3.connect(root / "papers.db") as db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, meta_json TEXT)")
        db.execute(
            "INSERT INTO papers VALUES (?, ?, ?, '{}')",
            (PAPER_ID, "Offline recovery fixture", "A local indexed paper for software acceptance."),
        )
        db.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, text TEXT, section TEXT)")
        db.execute("INSERT INTO chunks VALUES (1, ?, 0, ?, 'Methods')", (PAPER_ID, PAPER_TEXT))


def _wait_for_backend(process, client, log):
    deadline = time.monotonic() + 60
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if client.get("/api/startup_metrics", timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    details = log.read_text(encoding="utf-8", errors="replace")[-4000:]
    raise AssertionError(f"Packaged backend failed to start ({process.poll()}): {details}")


@contextmanager
def _app_client(root, launch):
    packaged = os.environ.get("NEXUS_PACKAGED_RECOVERY_BINARY")
    if not packaged:
        with TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
            yield client
        return

    executable = Path(packaged).resolve(strict=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    log = root / f"backend-{launch}.log"
    with log.open("wb") as output, httpx.Client(
        base_url=f"http://127.0.0.1:{port}", timeout=30, trust_env=False,
    ) as client:
        process = subprocess.Popen(
            [str(executable), "--backend-only", "--port", str(port)],
            cwd=executable.parent,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_for_backend(process, client, log)
            yield client
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def _json(response, field, status=200):
    assert response.status_code == status, response.text
    payload = response.json()
    assert field in payload, payload
    return payload[field]


def _read_excerpt(client):
    excerpts = _json(client.get(f"{PROJECT_API}/papers/excerpts", params={"paper_id": PAPER_ID}), "excerpts")
    assert excerpts["total"] == 1
    return excerpts["items"][0]


def test_offline_project_restores_excerpt_task_and_completed_step_after_process_exit(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    monkeypatch.setattr(proactive_scheduler, "_SCHEDULER_ENABLED", False)
    _seed_offline_data(tmp_path)

    with _app_client(tmp_path, "initial") as client:
        project = _json(client.get(PROJECT_API), "project")
        assert {field: project[field] for field in LEGACY_PROJECT} == LEGACY_PROJECT
        assert project["workspace_dir"] == ""
        assert project["revision"] == 1
        _json(
            client.post(f"{PROJECT_API}/papers/changes", json={
                "action": "add", "revision": project["revision"], "request_id": "b" * 32, "paper_id": PAPER_ID,
            }),
            "receipt",
        )
        excerpt = _read_excerpt(client)
        assert excerpt["text"] == PAPER_TEXT
        assert excerpt["selection"]["source_sha256"] == hashlib.sha256(PAPER_TEXT.encode()).hexdigest()

        task = _json(client.post(TASK_API, json={
            "title": "检查中断恢复",
            "due_at": 4100000000,
            "status": "in_progress",
        }), "task", status=201)
        project = _json(client.get(PROJECT_API), "project")
        linked = _json(client.put(f"{PROJECT_API}/tasks", json={
            "task_id": task["id"], "revision": project["revision"],
        }), "project")

    template = tmp_path / "project-recovery.yaml"
    template.write_text(
        "name: project-recovery\n"
        "steps:\n"
        "  - id: saved\n"
        "    prompt: Save the offline fixture.\n"
        "  - id: interrupted\n"
        "    prompt: Stop the process before this step returns.\n",
        encoding="utf-8",
    )
    process = subprocess.run(
        [sys.executable, "-c", INTERRUPTED_RUN, str(template), task["id"], task["title"],
         RUN_ID, STEP_OUTPUT, str(CRASH_CODE)],
        capture_output=True,
        timeout=45,
    )
    assert process.returncode == CRASH_CODE, (process.stdout, process.stderr)
    before_restart = RunHistory().get(RUN_ID)
    assert before_restart["status"] == "running"
    assert before_restart["steps"][0]["status"] == "ok"
    saved_path = before_restart["steps"][0]["output_path"]
    saved_output = Path(saved_path).read_text(encoding="utf-8")
    assert saved_output.splitlines()[-1] == STEP_OUTPUT

    with _app_client(tmp_path, "restart") as client:
        recovered = _json(client.get(PROJECT_API), "project")
        assert {field: recovered[field] for field in LEGACY_PROJECT} == LEGACY_PROJECT
        assert recovered["revision"] == linked["revision"]
        assert _read_excerpt(client) == excerpt
        assert len(recovered["tasks"]) == 1
        item = recovered["tasks"][0]
        assert item["task_id"] == task["id"]
        assert item["task"]["task_status"] == "in_progress"
        assert item["run_count"] == 1
        run = item["latest_run"]
        assert run["run_id"] == RUN_ID
        assert run["status"] == "interrupted"
        assert run["steps"][0]["status"] == "ok"
        assert run["steps"][1]["status"] == "skipped"
        output_path = run["steps"][0]["output_path"]
        assert output_path == saved_path
        output = _json(client.get("/api/workflows/output", params={"path": output_path}), "content")
        assert output == saved_output

    assert RunHistory().get(RUN_ID)["status"] == "interrupted"

def test_built_in_community_comparison_runs_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    monkeypatch.setattr(proactive_scheduler, "_SCHEDULER_ENABLED", False)
    workflow = "clawsgo_compare_communities"
    endpoint = f"/api/skills/run/{workflow}"
    with _app_client(tmp_path, "community-comparison") as client:
        skills = _json(client.get("/api/assets/clawsgo-skills"), "skills")
        entry = next((skill for skill in skills if skill["name"] == workflow), None)
        assert entry is not None, skills
        assert entry["available"] is True, entry

        info = client.get(f"/api/skills/info/{workflow}")
        assert info.status_code == 200, info.text
        assert info.json()["required_params"] == []

        request = {"seed": 42}
        result = _json(client.post(endpoint, json=request), "result")
        assert _json(client.post(endpoint, json=request), "result") == result

    rows = result["tables"][0]["rows"]
    assert [row[0] for row in rows] == ["Louvain", "Leiden"]
    for _algorithm, count, modularity, sizes in rows:
        communities = [int(size) for size in sizes.split(" / ")]
        assert len(communities) == count
        assert sum(communities) == 34
        assert 0 < modularity < 1
    assert any(f"Leiden 由 {backend} 计算" in result["summary"]
               for backend in ("NetworkX", "graspologic-native"))
