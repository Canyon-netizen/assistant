"""Exercise offline project recovery in the source and packaged backends."""

import hashlib
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import closing, contextmanager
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
    with log.open("wb") as output, httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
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
    return response.json()[field]


def _read_excerpt(client):
    excerpts = _json(client.get(f"{PROJECT_API}/papers/excerpts", params={"paper_id": PAPER_ID}), "excerpts")
    assert excerpts["total"] == 1
    return excerpts["items"][0]


def _set_up_offline_project(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    monkeypatch.setenv("ASSISTANT_OFFLINE", "1")
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    monkeypatch.setattr(proactive_scheduler, "_SCHEDULER_ENABLED", False)
    _seed_offline_data(tmp_path)


def test_offline_project_restores_excerpt_task_and_completed_step_after_process_exit(tmp_path, monkeypatch):
    _set_up_offline_project(tmp_path, monkeypatch)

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


def _seed_pilot_assessment():
    from mcp_server.state import connect_state
    from reading.topic_explorer import HISTORY

    pilot_id = "c" * 32
    with closing(connect_state()) as state:
        HISTORY.save(state, {
            "exploration_id": pilot_id, "title": "Fixed-budget evaluation", "status": "pilot",
            "analysis": "complete", "online_search": False, "topic": "Fixed-budget evaluation",
            "constraints": "At most one CPU minute.", "queries": ["fixed budget evaluation"], "source_warnings": [],
            "papers": [{"evidence_id": "P1", "paper_id": PAPER_ID, "title": "Offline recovery fixture"}],
            "findings": [{"evidence_id": "P1", "quote": PAPER_TEXT, "section": "Methods",
                          "excerpt_type": "body", "scope": "direct", "observation": "The two arms share a budget."}],
            "directions": [
                {"question": "How does stratification change the measured gap?",
                 "hypothesis": "Stratification narrows the gap.", "competing_explanation": "Sampling variation.",
                 "why_now": "The fixed split isolates the intervention.", "evidence_ids": ["P1"]},
                {"question": "Does the measured gap vary with the evaluation budget?",
                 "hypothesis": "A smaller budget increases variance.", "competing_explanation": "Group size explains it.",
                 "why_now": "A budget sweep identifies the method's limits.", "evidence_ids": []},
            ],
            "gaps": ["Repeat the test on a second dataset."],
            "experiment": {
                "data_and_split": "Freeze the split before running either arm.",
                "baseline_and_controls": "Use the same budget for both arms.",
                "primary_metric": "Measure the absolute gap in percentage points.",
                "steps": ["Re-run the baseline.", "Compare the variant."],
                "budget": "At most one CPU minute.", "advance": "Repeat if the gap falls.",
                "stop": "Stop when the baseline has zero gap.", "inconclusive": "Repeat when the split changes.",
                "follow_up": "Repeat on a second dataset.",
            },
        })
    return pilot_id


def test_offline_reopened_project_keeps_indexed_note_and_pilot_evidence(tmp_path, monkeypatch):
    from pptx import Presentation

    _set_up_offline_project(tmp_path, monkeypatch)
    pilot_id = _seed_pilot_assessment()
    card_id, export_id = "d" * 32, "e" * 32
    experiments = f"{PROJECT_API}/experiments"
    exports = f"{PROJECT_API}/evidence-exports"
    notes = "/api/paper-reading/project-notes"
    scope = {"project_id": PROJECT_ID, "paper_id": PAPER_ID}
    note_content = "The fixed compute budget is the basis for this comparison."

    with _app_client(tmp_path, "evidence-initial") as client:
        project = _json(client.get(PROJECT_API), "project")
        _json(client.post(f"{PROJECT_API}/papers/changes", json={
            "action": "add", "revision": project["revision"], "request_id": "b" * 32, "paper_id": PAPER_ID,
        }), "receipt")
        source = _json(client.get("/api/paper-reading/fulltext", params={**scope, "section": "Methods"}), "text_ref")
        assert source == {"kind": "indexed", "section": "Methods",
                          "sha256": hashlib.sha256(PAPER_TEXT.encode()).hexdigest()}
        saved = client.post(notes, json={
            **scope, "kind": "deep-dive", "content": note_content, "source": source, "base_version": None,
        })
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 1
        assert _json(client.get(f"/api/discovery/topic-explorations/{pilot_id}"), "status") == "pilot"

        created = client.post(experiments, json={"exploration_id": pilot_id, "request_id": card_id})
        assert created.status_code == 201, created.text
        card = created.json()
        assert card["evidence"][0]["quote"] == PAPER_TEXT
        confirmed = client.patch(f"{experiments}/{card_id}", json={
            "revision": card["revision"], "state": "confirmed",
            "protocol": {**card["protocol"], "data_version": "fixture-v1", "code_version": "fixture-commit",
                         "baseline_command": "python baseline.py", "variant_command": "python variant.py",
                         "metric_name": "label_gap", "metric_unit": "pp", "repetitions": 2},
        })
        assert confirmed.status_code == 200, confirmed.text
        manuscript = _json(client.post("/api/paper-studio/manuscripts", json={
            "project_id": PROJECT_ID, "title": "Fixed-budget evidence",
            "sections": {"abstract": "The pilot uses the same fixed compute budget."},
        }), "manuscript")
        selection = {
            "card_id": card_id, "card_revision": confirmed.json()["revision"], "run_ids": [],
            "manuscript": {"id": manuscript["id"], "revision": manuscript["revision"]},
            "reading_notes": [{"paper_id": PAPER_ID, "kind": "deep-dive", "version": 1}],
        }
        preview = client.post(f"{exports}/preview", json=selection)
        manifest = _json(preview, "manifest")
        assert manifest["reading_notes"][0]["state"] == "verified"
        digest = preview.json()["digest"]
        assert client.post(exports, json={
            "id": export_id, "expected_digest": digest, "selection": selection,
        }).status_code == 201

    with _app_client(tmp_path, "evidence-restart") as client:
        assert _json(client.get(notes, params=scope), "notes")[0]["source"] == source
        assert _json(client.get(experiments), "cards")[0]["state"] == "confirmed"
        stored, = _json(client.get(exports), "exports")
        assert stored["id"] == export_id and stored["digest"] == digest
        progress = client.get(f"{exports}/{export_id}/progress")
        assert progress.status_code == 200 and note_content in progress.text
        writing = client.get(f"{exports}/{export_id}/writing")
        assert writing.status_code == 200
        with zipfile.ZipFile(io.BytesIO(writing.content)) as bundle:
            exported = json.loads(bundle.read("evidence.json"))
            assert exported["manifest"] == manifest
            assert note_content in bundle.read("main.tex").decode()
        meeting = client.get(f"{exports}/{export_id}/meeting")
        assert meeting.status_code == 200
        slides = Presentation(io.BytesIO(meeting.content)).slides
        text = "\n".join(shape.text for slide in slides for shape in slide.shapes if shape.has_text_frame)
        assert note_content in text and source["sha256"] in text
