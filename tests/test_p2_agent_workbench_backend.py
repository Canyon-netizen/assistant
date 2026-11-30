"""P2 工作台的实时输出、Git 预览和还原边界。"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import agent_hub
from core import cli_agents

JOBS = "/api/cli-agents/jobs"


def _app() -> FastAPI:
    app = FastAPI()
    agent_hub.register_agent_hub_routes(app)
    return app


@pytest.fixture
def hub(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "history"))
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    monkeypatch.setattr(agent_hub, "find_agent_binary", lambda agent: "/bin/fixture")
    monkeypatch.setattr(agent_hub, "run_agent_task", lambda *a, **kw: {"ok": True, "output": "finished"})
    app = _app()
    with TestClient(app) as client:
        yield app, client


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "--initial-branch=main")
    for name in ("a.txt", "deleted.txt", "unrelated.txt", "mask.txt", "other.txt", "star[1].txt", "star1.txt"):
        (root / name).write_text(f"original {name}\n")
    (root / ".gitattributes").write_text("*.txt filter=fixture diff=fixture\n")
    (root / ".gitignore").write_text("ignored/\nnode_modules/\n")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "initial")
    return root


def _start(client, root, **overrides):
    response = client.post(JOBS, json={
        "agent": "codex_cli", "task": "test job", "workdir": str(root), "allow_write": True, **overrides,
    })
    assert response.status_code == 200, response.text
    return f"{JOBS}/{response.json()['job']['job_id']}"


def _finish(client, url, expected="done"):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        job = client.get(url).json()["job"]
        if job["status"] == expected:
            return job
        sleep(0.005)
    pytest.fail(f"任务未进入 {expected}，最后状态：{job['status']}")


def _events(text):
    for frame in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if not line.startswith(":"))
        if fields:
            yield fields["event"], int(fields["id"]) if "id" in fields else None, json.loads(fields["data"])


def test_subprocess_hook_is_live_safe_and_preserves_result(tmp_path, monkeypatch):
    release = tmp_path / "release"
    executable = tmp_path / "fixture"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import sys, time\n"
        "from pathlib import Path\n"
        "print('第一行', flush=True)\n"
        "print('stderr live', file=sys.stderr, flush=True)\n"
        f"release = Path({str(release)!r})\n"
        "while not release.exists(): time.sleep(0.01)\n"
        "print('tail', end='', flush=True)\n"
    )
    executable.chmod(0o755)
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda agent: str(executable))
    arrived = {stream: Event() for stream in ("stdout", "stderr")}
    chunks = {stream: [] for stream in arrived}

    def observe(stream, text):
        chunks[stream].append(text)
        arrived[stream].set()
        raise RuntimeError("observer failed")

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            cli_agents.run_agent_task, "claude_code", "test", workdir=tmp_path, timeout=5,
            track_usage=False, on_chunk=observe,
        )
        try:
            assert all(event.wait(3) for event in arrived.values())
            assert not future.done()
        finally:
            release.touch()
        result = future.result(timeout=4)

    assert chunks == {"stdout": ["第一行\n", "tail"], "stderr": ["stderr live\n"]}
    assert result["ok"] and result["returncode"] == 0 and not result["cancelled"]
    assert result["output"] == "第一行\ntail" and result["stderr"] == "stderr live"
    assert "usage" in result


def test_subprocess_stream_cancel_kills_process_group(tmp_path, monkeypatch):
    cancel = Event()
    groups = []
    kill_group = cli_agents._kill_process_group

    def record(proc):
        groups.append(proc.pid)
        kill_group(proc)

    monkeypatch.setattr(cli_agents, "_kill_process_group", record)
    result = cli_agents._run_subprocess(
        [sys.executable, "-u", "-c", "import time; print('ready'); time.sleep(30)"],
        prompt="", cwd=str(tmp_path), timeout=5, cancel_event=cancel,
        on_chunk=lambda stream, text: cancel.set(),
    )
    assert len(groups) == 1
    assert result[0] != 0 and result[1:] == ("ready", "", True)


def test_subprocess_stream_times_out_when_descendant_holds_pipes(tmp_path, monkeypatch):
    observed, group_leader_codes, signals = [], [], []
    kill_group = cli_agents._kill_process_group
    release = tmp_path / "release"
    descendant = (
        "from pathlib import Path\n"
        "from time import monotonic, sleep\n"
        f"release = Path({str(release)!r})\n"
        "ends = monotonic() + 10\n"
        "while not release.exists() and monotonic() < ends: sleep(0.01)\n"
    )

    def record(proc):
        group_leader_codes.append(proc.poll())
        kill_group(proc)

    def restrict_group_signal(pid, signal):
        signals.append(signal)
        if signal == cli_agents.signal.SIGKILL:
            release.touch()
        raise PermissionError("signal denied by sandbox")

    monkeypatch.setattr(cli_agents, "_kill_process_group", record)
    monkeypatch.setattr(cli_agents.os, "killpg", restrict_group_signal)
    command = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {descendant!r}]); "
        "print('leader finished', flush=True)"
    )
    with pytest.raises(TimeoutError):
        cli_agents._run_subprocess(
            [sys.executable, "-c", command], prompt="", cwd=str(tmp_path), timeout=5,
            on_chunk=lambda stream, text: observed.append((stream, text)),
        )
    assert observed == [("stdout", "leader finished\n")]
    assert group_leader_codes == [0]
    assert signals == [cli_agents.signal.SIGTERM, cli_agents.signal.SIGKILL]


def test_sse_is_live_heartbeats_resumes_and_finishes(hub, tmp_path, monkeypatch):
    app, client = hub
    release = Event()

    def run(*args, on_chunk, **kwargs):
        on_chunk("stdout", "live password=private-stream-value\n")
        on_chunk("stderr", "warning\n")
        assert release.wait(5)
        on_chunk("stdout", "last line\n")
        return {"ok": True, "output": "finished", "stderr": "final stderr"}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    monkeypatch.setattr(agent_hub, "_HEARTBEAT_S", 0.03)
    url = _start(client, tmp_path)

    async def read_live():
        frames = asyncio.Queue()
        response_start = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                response_start.append(message)
            elif message["body"]:
                await frames.put(message["body"].decode())

        task = asyncio.create_task(app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": url + "/stream",
            "query_string": b"", "headers": [], "root_path": "",
        }, receive, send))
        try:
            first = [await asyncio.wait_for(frames.get(), 3) for _ in range(4)]
            assert len(response_start) == 1 and response_start[0]["status"] == 200
            headers = dict(response_start[0]["headers"])
            assert headers[b"content-type"].startswith(b"text/event-stream")
            assert headers[b"cache-control"] == b"no-cache" and headers[b"x-accel-buffering"] == b"no"
            assert first[-1] == ": ping\n\n"
            status, stdout, stderr = list(_events("".join(first)))
            assert status[0] == "status" and status[2]["status"] == "running"
            assert (stdout[1], stdout[2]["stream"], stdout[2]["text"]) == (1, "stdout", "live [REDACTED]\n")
            assert (stderr[1], stderr[2]["stream"], stderr[2]["text"]) == (2, "stderr", "warning\n")
            assert not task.done()
        finally:
            release.set()
            await asyncio.wait_for(task, 5)
        rest = list(_events("".join(frames.get_nowait() for _ in range(frames.qsize()))))
        assert rest[-1][0] == "done" and rest[-1][2]["status"] == "done"
        assert [(event_id, event["text"]) for name, event_id, event in rest if name == "chunk"] == [
            (3, "last line\n")
        ]

    asyncio.run(read_live())
    replay = client.get(url + "/stream", params={"after_seq": 1}, headers={"Last-Event-ID": "2"})
    events = list(_events(replay.text))
    assert [event[0] for event in events] == ["status", "chunk", "done"]
    assert events[1][1] == 3
    assert client.get(JOBS + "/unknown/stream").status_code == 404
    with TestClient(_app()) as restarted:
        replay = restarted.get(url + "/stream", headers={"Last-Event-ID": "3"})
        events = list(_events(replay.text))
        chunks = [event for name, _, event in events if name == "chunk"]
        assert [chunk["text"] for chunk in chunks] == ["finished", "final stderr"]
        assert chunks[0]["seq"] == 4
        assert events[-1][0] == "done"


def test_live_log_is_bounded_and_restart_redacts_legacy_summary(hub, tmp_path, monkeypatch):
    _, client = hub

    def run(*args, on_chunk, **kwargs):
        for i in range(450):
            on_chunk("stdout", f"line {i}\n")
        on_chunk("stderr", "x" * (140 * 1024))
        on_chunk("stderr", "last access_token=stream-fixture-123\n")
        return {"ok": True, "output": "final output"}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    url = _start(client, tmp_path)
    _finish(client, url)
    chunks = [event for name, _, event in _events(client.get(url + "/stream").text) if name == "chunk"]
    assert 0 < len(chunks) <= 400
    assert sum(len(chunk["text"].encode()) for chunk in chunks) <= 128 * 1024
    assert chunks[-1]["seq"] == 452 and chunks[-1]["text"] == "last [REDACTED]\n"

    history_path = tmp_path / "history" / "agent_hub_jobs.json"
    history = json.loads(history_path.read_text())
    history[0].pop("stream_seq")
    history[0].update(output="Bearer legacy.fixture.secret", stderr="password=legacy-password")
    history_path.write_text(json.dumps(history))
    with TestClient(_app()) as restarted:
        events = list(_events(restarted.get(url + "/stream").text))
    assert [(i, event["text"]) for name, i, event in events if name == "chunk"] == [
        (1, "[REDACTED]"), (2, "[REDACTED]")
    ]
    assert events[-1][2]["output"] == "[REDACTED]"


def test_diff_renders_tracked_staged_and_untracked_changes(hub, repo):
    _, client = hub
    (repo / "a.txt").write_text("changed\npassword=diff-password\n")
    (repo / "deleted.txt").unlink()
    (repo / "added.txt").write_text("staged\n")
    _git(repo, "add", "added.txt")
    (repo / "mask.txt").write_text("staged only\n")
    _git(repo, "add", "mask.txt")
    (repo / "mask.txt").write_text("original mask.txt\n")
    (repo / "star[1].txt").write_text("literal filename\n")
    (repo / "star1.txt").write_text("other file\n")
    (repo / "notes").mkdir()
    (repo / "notes" / "new.txt").write_text("one\nBearer diff.secret.fixture")
    (repo / "binary").write_bytes(b"\0abc")
    (repo / "large.txt").write_text("x" * (32 * 1024 + 1))
    (repo / "escape").symlink_to(repo.parent / "outside")
    (repo.parent / "outside").write_text("OUTSIDE")
    url = _start(client, repo)
    _finish(client, url)

    response = client.get(url + "/diff")
    diff = response.json()
    assert response.status_code == 200 and diff["status"] == "ok"
    assert diff["is_git_repo"] and diff["branch"] == "main" and diff["truncated"]
    files = {item["path"]: item for item in diff["files"]}
    modified = files["a.txt"]
    assert (modified["change_type"], modified["additions"], modified["deletions"]) == ("modified", 2, 1)
    assert modified["revertible"] and "-original a.txt\n+changed\n+[REDACTED]\n" in modified["diff_text"]
    assert files["deleted.txt"]["change_type"] == "deleted"
    assert files["added.txt"]["change_type"] == "added"
    assert "+staged only" in files["mask.txt"]["diff_text"]
    new = files["notes/new.txt"]
    assert new["change_type"] == "untracked" and not new["revertible"] and new["additions"] == 2
    assert new["diff_text"].startswith("--- /dev/null\n+++ b/notes/new.txt\n@@ -0,0 +1,2 @@\n+one\n+[REDACTED]\n")
    assert files["binary"]["diff_text"] == ""
    assert files["large.txt"]["truncated"] and files["large.txt"]["diff_text"] == ""
    assert "escape" not in files
    assert all(secret not in response.text for secret in ("diff-password", "diff.secret.fixture", "OUTSIDE"))
    filtered = client.get(url + "/diff", params={"path": "star[1].txt"}).json()
    assert [item["path"] for item in filtered["files"]] == ["star[1].txt"]


def test_diff_payload_stays_below_cap_and_preserves_counts(hub, repo):
    _, client = hub
    (repo / "a.txt").write_text("".join(f"line {i}: " + '"' * 100 + "\n" for i in range(4000)))
    url = _start(client, repo)
    _finish(client, url)
    response = client.get(url + "/diff")
    assert response.status_code == 200 and len(response.content) <= 256 * 1024
    result = response.json()
    assert result["truncated"] and result["files"][0]["truncated"]
    assert result["files"][0]["additions"] == 4000
    assert result["files"][0]["diff_text"].endswith("\n")


def test_files_prioritize_receipt_and_skip_expensive_and_unsafe_paths(hub, repo):
    _, client = hub
    (repo / "a.txt").write_text("changed")
    (repo / "newdir").mkdir()
    (repo / "newdir" / "inside").write_text("new")
    for name in (".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"):
        (repo / name).mkdir()
        (repo / name / "skip").write_text("skip")
    (repo / "loop").symlink_to(repo, target_is_directory=True)
    (repo / "outside").symlink_to(repo.parent, target_is_directory=True)
    url = _start(client, repo)
    _finish(client, url)

    response = client.get(url + "/files", params={"limit": 1}).json()
    assert response["workdir"] == str(repo) and response["truncated"]
    assert response["files"] == [{"path": "a.txt", "size": 7, "changed": True}]
    paths = {item["path"]: item for item in client.get(url + "/files").json()["files"]}
    assert paths["newdir/inside"] == {"path": "newdir/inside", "size": 3, "changed": True}
    assert not paths["unrelated.txt"]["changed"]
    assert all("/" not in path or path.startswith("newdir/") for path in paths)
    assert {"loop", "outside", ".git"}.isdisjoint(paths)
    assert client.get(url + "/files", params={"limit": 501}).status_code == 422


def test_revert_checks_whole_request_and_keeps_original_scope(hub, repo):
    _, client = hub
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    (repo / "a.txt").write_text("unstaged\n")
    (repo / "other.txt").write_text("other edit\n")
    (repo / "deleted.txt").unlink()
    (repo / "added.txt").write_text("staged new\n")
    _git(repo, "add", "added.txt")
    (repo / "untracked").write_text("keep\n")
    (repo / "stage-later").write_text("was untracked")
    url = _start(client, repo)
    _finish(client, url)
    (repo / "unrelated.txt").write_text("edit after the job\n")
    _git(repo, "add", "stage-later")

    for path in (
        "../a.txt", "folder/../a.txt", "/a.txt", r"..\a.txt", "bad\0name",
        "C:/a.txt", ".git/config", "untracked", "unrelated.txt", "stage-later",
    ):
        assert client.post(url + "/revert", json={"paths": ["a.txt", path]}).status_code == 422, path
        assert (repo / "a.txt").read_text() == "unstaged\n"
    for path in ("../a.txt", "folder/../a.txt", "/a.txt", r"..\a.txt", "bad\0name", "C:/a.txt", ".git/config"):
        assert client.get(url + "/diff", params={"path": path}).status_code == 422
    assert client.post(url + "/revert", json={"paths": []}).status_code == 422
    assert client.post(url + "/revert", json={"paths": ["a.txt"] * 51}).status_code == 422

    selected = ["a.txt", "deleted.txt", "added.txt"]
    reverted = client.post(url + "/revert", json={"paths": selected})
    assert reverted.status_code == 200, reverted.text
    body = reverted.json()
    assert body["reverted"] == selected
    assert (repo / "a.txt").read_text() == "original a.txt\n"
    assert (repo / "deleted.txt").read_text() == "original deleted.txt\n"
    assert not (repo / "added.txt").exists()
    assert (repo / "untracked").read_text() == "keep\n"
    assert (repo / "unrelated.txt").read_text() == "edit after the job\n"
    assert _git(repo, "diff", "--cached", "--name-only").splitlines() == [b"stage-later"]
    assert set(body["job"]["git_receipt"]["changed_files"]) >= {"unrelated.txt", "other.txt"}
    with TestClient(_app()) as restarted:
        assert restarted.post(url + "/revert", json={"paths": ["unrelated.txt"]}).status_code == 422
        assert restarted.post(url + "/revert", json={"paths": ["other.txt"]}).status_code == 200


def test_revert_refuses_ignored_untracked_replacement_and_symlink(hub, repo):
    _, client = hub
    (repo / ".gitignore").write_text("a.txt\n")
    _git(repo, "rm", "a.txt")
    (repo / "deleted.txt").write_text("changed")
    url = _start(client, repo)
    _finish(client, url)

    (repo / "a.txt").write_text("untracked ignored")
    outside = repo.parent / "outside"
    outside.write_text("must survive")
    (repo / "deleted.txt").unlink()
    (repo / "deleted.txt").symlink_to(outside)

    assert client.post(url + "/revert", json={"paths": ["a.txt"]}).status_code == 422
    assert client.post(url + "/revert", json={"paths": ["deleted.txt"]}).status_code == 422
    assert client.get(url + "/diff", params={"path": "deleted.txt"}).status_code == 422
    assert (repo / "a.txt").read_text() == "untracked ignored"
    assert outside.read_text() == "must survive"


def test_revert_preserves_intent_to_add_file(hub, repo):
    _, client = hub
    path = repo / "intent.txt"
    path.write_text("not yet staged")
    _git(repo, "add", "-N", "intent.txt")
    url = _start(client, repo)
    _finish(client, url)
    diff = client.get(url + "/diff").json()["files"]
    assert len(diff) == 1 and not diff[0]["revertible"]
    assert client.post(url + "/revert", json={"paths": ["intent.txt"]}).status_code == 422
    assert path.read_text() == "not yet staged"


@pytest.mark.parametrize("from_directory", [False, True])
def test_revert_refuses_implicit_file_directory_replacements(hub, repo, from_directory):
    _, client = hub
    path = repo / "shape"
    if from_directory:
        path.mkdir()
        original = path / "child.txt"
    else:
        original = path
    original.write_text("original\n")
    selected = original.relative_to(repo).as_posix()
    _git(repo, "add", "--", selected)
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "shape")
    _git(repo, "rm", "--", selected)
    url = _start(client, repo)
    _finish(client, url)

    if from_directory:
        if path.is_dir():
            path.rmdir()
        replacement = path
    else:
        path.mkdir()
        replacement = path / "child.txt"
    replacement.write_text("staged replacement\n")
    _git(repo, "add", "--", replacement.relative_to(repo).as_posix())
    replacement.unlink()
    if not from_directory:
        path.rmdir()
    before = _git(repo, "diff", "--cached", "--raw")
    assert client.post(url + "/revert", json={"paths": [selected]}).status_code == 422
    assert _git(repo, "diff", "--cached", "--raw") == before
    assert not path.exists()


def test_revert_does_not_recreate_escaping_symlink_from_head(hub, repo):
    _, client = hub
    outside = repo.parent / "outside"
    outside.write_text("outside")
    path = repo / "link.txt"
    path.symlink_to(outside)
    _git(repo, "add", "link.txt")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "link")
    path.unlink()
    path.write_text("regular file")
    url = _start(client, repo)
    _finish(client, url)
    diff = client.get(url + "/diff", params={"path": "link.txt"}).json()["files"][0]
    assert diff["change_type"] == "modified" and not diff["revertible"]
    assert client.post(url + "/revert", json={"paths": ["link.txt"]}).status_code == 422
    assert not path.is_symlink() and path.read_text() == "regular file"
    assert outside.read_text() == "outside"


def test_open_git_operations_disable_filters_drivers_hooks_and_git_env(hub, repo, monkeypatch):
    _, client = hub
    command = "echo executed > unsafe-marker; cat"
    _git(repo, "config", "filter.fixture.clean", command)
    _git(repo, "config", "filter.fixture.smudge", command)
    _git(repo, "config", "diff.fixture.command", command)
    _git(repo, "config", "diff.fixture.textconv", command)
    _git(repo, "config", "diff.external", command)
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\necho executed > unsafe-marker\n")
    hook.chmod(0o755)
    (repo / "a.txt").write_text("edited\n")
    monkeypatch.setenv("GIT_DIR", str(repo.parent / "fake"))
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", command)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "100")

    url = _start(client, repo)
    _finish(client, url)
    diff = client.get(url + "/diff").json()
    assert "+edited" in diff["files"][0]["diff_text"]
    assert client.post(url + "/revert", json={"paths": ["a.txt"]}).status_code == 200
    assert (repo / "a.txt").read_text() == "original a.txt\n"
    assert not (repo / "unsafe-marker").exists()


def test_nested_workdir_diff_and_revert_stay_in_workspace(hub, repo):
    _, client = hub
    nested = repo / "nested"
    nested.mkdir()
    (nested / "a.txt").write_text("nested original\n")
    _git(repo, "add", "nested/a.txt")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "nested")
    (nested / "a.txt").write_text("nested edit\n")
    (repo / "a.txt").write_text("adjacent edit\n")
    url = _start(client, nested)
    job = _finish(client, url)
    diff = client.get(url + "/diff").json()
    assert job["git_receipt"]["changed_files"] == ["a.txt"]
    assert len(diff["files"]) == 1 and "+nested edit" in diff["files"][0]["diff_text"]
    assert client.post(url + "/revert", json={"paths": ["a.txt"]}).status_code == 200
    assert (nested / "a.txt").read_text() == "nested original\n"
    assert (repo / "a.txt").read_text() == "adjacent edit\n"


def test_non_git_unborn_read_only_and_active_revert_errors(hub, repo, tmp_path, monkeypatch):
    _, client = hub
    non_git = tmp_path / "non-git"
    non_git.mkdir()
    url = _start(client, non_git)
    _finish(client, url)
    diff = client.get(url + "/diff").json()
    assert not diff["is_git_repo"] and diff["files"] == []
    assert client.post(url + "/revert", json={"paths": ["a.txt"]}).status_code == 422

    unborn = tmp_path / "unborn"
    unborn.mkdir()
    _git(unborn, "init", "-q")
    (unborn / "new.txt").write_text("staged\n")
    _git(unborn, "add", "new.txt")
    url = _start(client, unborn)
    _finish(client, url)
    diff = client.get(url + "/diff").json()
    assert diff["is_git_repo"] and diff["files"][0]["change_type"] == "added"
    assert not diff["files"][0]["revertible"]
    assert client.post(url + "/revert", json={"paths": ["new.txt"]}).status_code == 422

    (repo / "a.txt").write_text("changed")
    url = _start(client, repo, allow_write=False)
    _finish(client, url)
    assert client.post(url + "/revert", json={"paths": ["a.txt"]}).status_code == 422

    release = Event()

    def run(*args, **kwargs):
        assert release.wait(4)
        return {"ok": True}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    active = _start(client, repo)
    try:
        assert client.post(active + "/revert", json={"paths": ["a.txt"]}).status_code == 409
        assert client.post(active + "/cancel").status_code == 200
        assert client.post(active + "/revert", json={"paths": ["a.txt"]}).status_code == 409
    finally:
        release.set()
    _finish(client, active, "cancelled")
    for endpoint in ("diff", "files"):
        assert client.get(f"{JOBS}/unknown/{endpoint}").status_code == 404
    assert client.post(f"{JOBS}/unknown/revert", json={"paths": ["a.txt"]}).status_code == 404
