"""科研执行→账本→重启读取→产物交付；夹具只写 tmp_path，不访问模型或网络。"""
import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import workflows_api as c7
from workflows import history
from workflows.engine import WorkflowRun, StepRun, run_workflow


class Echo:
    def __init__(self, text="# 真实测试产物\n验证结果", entered=None, release=None):
        self.text, self.entered, self.release = text, entered, release
        self.calls = 0

    def chat(self, *args, **kwargs):
        self.calls += 1
        if self.entered:
            self.entered.set()
            assert self.release.wait(5), "测试未释放模型替身"
        return self.text


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    templates = tmp_path / "templates"
    templates.mkdir()
    path = templates / "probe.yaml"
    path.write_text("name: probe\nsteps:\n  - id: draft\n    prompt: '输入私密正文'\n    accept:\n      output_contains: '验证结果'\n", encoding="utf-8")
    monkeypatch.setattr(c7, "_templates_dir", lambda: templates)
    monkeypatch.setattr(c7, "_registry", lambda: None)
    monkeypatch.setattr(c7, "_hub", lambda: None)
    monkeypatch.setattr(c7, "_llm", lambda: Echo())
    monkeypatch.setattr(c7, "_engine", lambda: run_workflow)
    for key in ("_RUN_PROGRESS", "_RUN_T0", "_RUN_TASK_T0"):
        monkeypatch.setattr(c7, key, {})
    monkeypatch.setattr(c7, "_RUN_ORDER", [])
    app = FastAPI()
    c7.register_workflow_routes(app)
    with TestClient(app) as client:
        yield client, path, tmp_path


def finish(client, rid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        data = client.get(f"/api/workflows/runs/{rid}").json()
        if data["status"] in history.TERMINAL:
            return data
        time.sleep(0.01)
    pytest.fail("异步执行未在测试时限内结束")


def test_sync_restart_preserves_acceptance_artifact_and_fingerprint(setup):
    client, path, root = setup
    response = client.post("/api/workflows/probe/run", json={"run_id": "stable", "params": {"secret": "输入参数正文"}})
    assert response.status_code == 200
    run = response.json()["result"]
    assert run["status"] == "ok" and run["acceptance"]["passed"] == 1
    c7._RUN_PROGRESS.clear()  # 读取不能依赖旧进程内存。
    saved = client.get("/api/workflows/runs/stable").json()
    assert saved["steps"] == run["steps"] and saved["acceptance"] == run["acceptance"]
    assert saved["template_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "输入私密正文" not in json.dumps(saved, ensure_ascii=False)
    assert "输入参数正文" not in json.dumps(saved, ensure_ascii=False)
    assert "# 真实测试产物" not in json.dumps(saved, ensure_ascii=False)
    file = saved["steps"][0]["output_path"]
    assert client.get("/api/workflows/output", params={"path": file}).json()["content"] == Path(file).read_text()
    download = client.get("/api/workflows/output/download", params={"path": file})
    assert download.status_code == 200 and download.content == Path(file).read_bytes()
    assert "attachment" in download.headers["content-disposition"]
    listing = client.get("/api/workflows/runs").json()
    assert listing["total"] == 1 and listing["legacy_artifacts"] == []
    assert history.RunHistory(root).get("stable")["run_id"] == "stable"


def test_async_immediate_handle_and_final_artifact(setup, monkeypatch):
    client, _, _ = setup
    entered, release = threading.Event(), threading.Event()
    llm = Echo(entered=entered, release=release)
    monkeypatch.setattr(c7, "_llm", lambda: llm)
    try:
        accepted = client.post("/api/workflows/probe/run", json={"async": True, "run_id": "slow"}).json()
        assert accepted["status"] == "accepted" and accepted["history_status"]["state"] == "ok"
        assert entered.wait(2)
        live = client.get(accepted["poll"]).json()
        assert live["status"] == "running"
        assert live["current_step"] == "draft"
        assert history.RunHistory().get("slow")["status"] == "running"
        duplicate = client.post("/api/workflows/probe/run", json={"async": True, "run_id": "slow"})
        assert duplicate.status_code == 409 and llm.calls == 1
    finally:
        release.set()
    result = finish(client, "slow")
    assert result["status"] == "ok" and result["acceptance"]["passed"] == 1
    assert Path(result["steps"][0]["output_path"]).is_file()
    c7._RUN_PROGRESS.clear()
    assert client.get(accepted["poll"]).json()["status"] == "ok"


def test_duplicate_survives_memory_clear(setup, monkeypatch):
    client, _, _ = setup
    llm = Echo()
    monkeypatch.setattr(c7, "_llm", lambda: llm)
    client.post("/api/workflows/probe/run", json={"run_id": "duplicate"})
    c7._RUN_PROGRESS.clear()
    assert client.post("/api/workflows/probe/run", json={"run_id": "duplicate"}).status_code == 409
    assert llm.calls == 1


@pytest.mark.parametrize("rid", ["../escape", "", "a" * 161, "含空格 id"])
def test_bad_run_ids_are_rejected(setup, rid):
    client, _, _ = setup
    if not rid:  # 未指定 ID 可以由服务端生成。
        assert client.post("/api/workflows/probe/run", json={"run_id": rid}).json()["result"]["run_id"]
    else:
        assert client.post("/api/workflows/probe/run", json={"run_id": rid}).status_code == 422
        assert history.RunHistory().list()["total"] == 0


def test_concurrent_runs_keep_separate_output_bytes(setup):
    _, path, _ = setup
    gate = threading.Barrier(2)
    class ConcurrentEcho(Echo):
        def chat(self, *args, **kwargs):
            gate.wait(timeout=3)
            return self.text
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(run_workflow, str(path), llm=ConcurrentEcho(f"验证结果 {i}")) for i in range(2)]
        runs = [f.result(timeout=5) for f in futures]
    paths = [run.steps[0].output_path for run in runs]
    assert paths[0] != paths[1]
    assert "验证结果 0" in Path(paths[0]).read_text() and "验证结果 1" not in Path(paths[0]).read_text()
    assert "验证结果 1" in Path(paths[1]).read_text() and "验证结果 0" not in Path(paths[1]).read_text()
    assert len({r.run_id for r in runs}) == 2 and history.RunHistory().list()["total"] == 2


def test_callback_exception_cannot_erase_terminal_record(setup):
    _, path, _ = setup
    def broken(_):
        raise RuntimeError("进度回调坏了")
    run = run_workflow(str(path), llm=Echo(), on_step=broken)
    assert run.status == "ok" and history.RunHistory().get(run.run_id)["status"] == "ok"


def test_invalid_template_records_failure(setup):
    client, path, _ = setup
    path.write_text("steps: [", encoding="utf-8")
    response = client.post("/api/workflows/probe/run", json={"async": True, "run_id": "bad-yaml"}).json()
    assert response["status"] == "accepted"
    live = finish(client, "bad-yaml")
    assert live["status"] == "failed"
    assert live["error"] == "工作流模板无法读取。请检查 YAML 格式。"
    c7._RUN_PROGRESS.clear()
    assert client.get(response["poll"]).json()["error"] == live["error"]


def test_async_status_does_not_publish_internal_execution_error(setup, monkeypatch):
    client, _, _ = setup
    private = "synthetic-private-model-path/credential"

    def broken_execution(*args, **kwargs):
        raise RuntimeError(private)

    monkeypatch.setattr(c7, "_run_with_workflow_llm", broken_execution)
    result = client.post("/api/workflows/probe/run", json={"async": True, "run_id": "unsafe"}).json()
    assert result["status"] == "accepted"
    live = finish(client, "unsafe")
    assert live["status"] == "failed"
    assert private not in live["error"]
    c7._RUN_PROGRESS.clear()
    assert client.get(result["poll"]).json()["error"] == live["error"]


@pytest.mark.parametrize(("stored_error", "public_error"), [
    ("legacy-private-model-path/credential", "请求处理失败，请稍后重试"),
    ("模型输出被截断，本次方案或反馈不完整；未当作成功",
     "模型输出被截断，本次方案或反馈不完整；未当作成功"),
])
def test_older_run_error_only_exposes_known_messages(setup, stored_error, public_error):
    client, path, _ = setup
    store = history.RunHistory()
    record = store.start("probe", str(path), "legacy-error")
    record.update(error=stored_error)
    assert store.get("legacy-error")["error"] == stored_error

    display = client.get("/api/workflows/runs/legacy-error").json()
    listing = client.get("/api/workflows/runs").json()["runs"][0]
    assert display["status"] == listing["status"] == "failed"
    assert display["error"] == listing["error"] == public_error


@pytest.mark.parametrize("failure", ["readonly", "readonly_without_code", "unexpected_os_error"])
def test_storage_failure_keeps_actual_execution_and_visible_warning(setup, monkeypatch, failure):
    client, path, _ = setup
    message = (
        "运行历史暂不可用。请检查应用数据目录与本地存储状态。"
        if failure == "unexpected_os_error"
        else "运行历史存储为只读。请检查应用数据目录和数据库的写入权限。"
    )
    expected = {"state": "unavailable", "reason": message}

    def unavailable(*args, **kwargs):
        if failure == "unexpected_os_error":
            raise OSError("fixture-private-storage-diagnostic")
        try:
            with closing(sqlite3.connect(":memory:")) as conn:
                conn.execute("PRAGMA query_only = ON")
                conn.execute("CREATE TABLE history_probe (id INTEGER)")
        except sqlite3.OperationalError as exc:
            if failure == "readonly_without_code":
                # Python 3.10 SQLite exceptions have only their standard args.
                raise sqlite3.OperationalError(*exc.args) from exc
            raise

    monkeypatch.setattr(history.RunHistory, "start", unavailable)
    result = client.post("/api/workflows/probe/run", json={}).json()["result"]
    assert result["status"] == "ok" and Path(result["steps"][0]["output_path"]).is_file()
    assert result["history_status"] == expected

    direct = run_workflow(str(path), llm=Echo())
    assert direct.status == "ok" and direct.history_status == expected
    assert Path(direct.steps[0].output_path).is_file()

    run_id = f"history-unavailable-{failure}"
    submitted = client.post("/api/workflows/probe/run",
                            json={"async": True, "run_id": run_id}).json()
    assert submitted["status"] == "accepted" and submitted["history_status"] == expected
    completed = finish(client, run_id)
    assert completed["status"] == "ok" and completed["history_status"] == expected
    assert Path(completed["steps"][0]["output_path"]).is_file()

    monkeypatch.setattr(history.RunHistory, "list", unavailable)
    response = client.get("/api/workflows/runs")
    assert response.status_code == 503
    assert response.json()["detail"] == message

    c7._RUN_PROGRESS.clear()
    monkeypatch.setattr(history.RunHistory, "get", unavailable)
    status = client.get("/api/workflows/runs/none").json()
    assert status["status"] == "unavailable"
    assert status["reason"] == message


def test_duplicate_run_does_not_depend_on_python_311_sqlite_attributes(setup, monkeypatch):
    _, path, _ = setup
    store = history.RunHistory()
    original_connect = store._connection

    @contextmanager
    def connection_without_error_codes():
        try:
            with original_connect() as conn:
                yield conn
        except sqlite3.IntegrityError as exc:
            raise sqlite3.IntegrityError(*exc.args) from exc

    monkeypatch.setattr(store, "_connection", connection_without_error_codes)
    store.start("original", str(path), "stable-id")
    with pytest.raises(history.RunConflict):
        store.start("duplicate", str(path), "stable-id")
    assert store.get("stable-id")["name"] == "original"
    assert store.list()["total"] == 1


def test_update_failure_is_visible_even_when_start_succeeded(setup, monkeypatch, caplog):
    _, path, _ = setup
    record = history.RunHistory().start("probe", str(path), "update-fails")
    fixture_path = "/private/workflow-fixture/history.sqlite"
    def unavailable(*args, **kwargs):
        raise OSError(f"模拟写入失败：{fixture_path}")
    monkeypatch.setattr(record.store, "_connection", unavailable)
    with caplog.at_level("WARNING", logger="workflows.history"):
        run = run_workflow(str(path), llm=Echo(), recorder=record)
    assert run.status == "ok"
    assert run.history_status == {
        "state": "unavailable",
        "reason": "运行历史暂不可用。请检查应用数据目录与本地存储状态。",
    }
    assert "OSError" in caplog.text and fixture_path not in caplog.text
    assert Path(run.steps[0].output_path).is_file()


def test_restart_marks_only_old_unfinished_without_reexecution(setup, monkeypatch):
    client, path, _ = setup
    completed = run_workflow(str(path), llm=Echo())
    store = history.RunHistory()
    old = store.start("probe", str(path), "old")
    old.begin()
    old.update(WorkflowRun("probe", {}, status="running", steps=[
        StepRun("done", status="ok", output_path=completed.steps[0].output_path), StepRun("unfinished", status="running")]))
    monkeypatch.setattr(history, "OWNER", "next-process")
    current = store.start("probe", str(path), "current")
    assert store.recover_interrupted() == 1
    recovered = store.get("old")
    assert recovered["status"] == "interrupted" and recovered["elapsed_ms"] is None
    assert recovered["interrupted_detected_ts"] == recovered["ended_ts"]
    assert recovered["steps"][0]["status"] == "ok" and recovered["steps"][1]["status"] == "skipped"
    assert Path(recovered["steps"][0]["output_path"]).is_file()
    assert store.get(completed.run_id)["status"] == "ok" and store.get(current.id)["status"] == "pending"

    detail = client.get("/api/workflows/runs/old").json()
    listing = client.get("/api/workflows/runs", params={"status": "interrupted"}).json()["runs"]
    assert len(listing) == 1 and listing[0]["run_id"] == "old"
    assert detail["error"] == listing[0]["error"] == (
        "上次应用退出时运行未结束；本次没有自动重跑，已保存的步骤产物仍可查看"
    )
    assert detail["steps"] == listing[0]["steps"] == recovered["steps"]
    assert store.recover_interrupted() == 0


def test_paging_filters_and_legacy_files_dont_guess_success(setup):
    client, path, root = setup
    run_workflow(str(path), llm=Echo())
    run_workflow(str(path), llm=Echo("验收不符"))
    store = history.RunHistory()
    store.start("other", run_id="pending")
    legacy = root / "workflow_runs" / "early" / "unknown.md"
    legacy.parent.mkdir()
    legacy.write_text("只有文件", encoding="utf-8")
    outside = root / "secret.md"
    outside.write_text("不该显示")
    (legacy.parent / "escape.md").symlink_to(outside)
    listing = client.get("/api/workflows/runs?name=probe&status=partial&limit=1").json()
    assert listing["total"] == 1 and listing["runs"][0]["status"] == "partial"
    assert len(listing["legacy_artifacts"]) == 1 and listing["legacy_artifacts"][0]["path"] == str(legacy)
    assert "status" not in listing["legacy_artifacts"][0]
    first = store.list(limit=1)
    second = store.list(limit=1, offset=1)
    assert first["runs"][0]["run_id"] != second["runs"][0]["run_id"]
    assert first["total"] == 3 and len(first["names"]) == 2
    assert client.get("/api/workflows/runs?status=fake").status_code == 422


@pytest.mark.parametrize("case", ["relative", "outside", "symlink", "missing", "directory", "large"])
def test_preview_and_download_share_file_boundary(setup, case):
    client, _, root = setup
    folder = root / "workflow_runs"
    folder.mkdir()
    outside = root / "secret.txt"
    outside.write_text("机密正文")
    if case == "relative":
        path, expected = "workflow_runs/a.md", 422
    elif case == "outside":
        path, expected = str(outside), 422
    elif case == "symlink":
        path, expected = str(folder / "escape.txt"), 422
        Path(path).symlink_to(outside)
    elif case == "directory":
        path, expected = str(folder), 422
    elif case == "large":
        path, expected = str(folder / "large.txt"), 200
        Path(path).write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    else:
        path, expected = str(folder / "missing.txt"), 404
    preview = client.get("/api/workflows/output", params={"path": path}).json()
    assert preview["status"] == "error" and "content" not in preview
    assert client.get("/api/workflows/output/download", params={"path": path}).status_code == expected
    if case == "large":
        assert "下载" in preview["error"]


def test_corrupt_ledger_is_not_rendered_as_empty(setup):
    client, _, _ = setup
    store = history.RunHistory()
    record = store.start("probe", run_id="corrupt")
    with sqlite3.connect(store.path) as conn:
        conn.execute("UPDATE workflow_runs SET payload=? WHERE id=?", ('{"run_id":"corrupt","status":"ok","name":"x","steps":"broken"}', record.id))
    assert client.get("/api/workflows/runs").status_code == 503
    assert client.get("/api/workflows/runs/corrupt").json()["status"] == "unavailable"
