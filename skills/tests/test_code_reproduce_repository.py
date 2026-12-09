"""真实准备与实验调用：来源或版本不符不能从非空目录继续执行。"""
import json
import shlex
import sys

import pytest

from skills.research.code_reproduce import clone_repo, run
from skills.tests.reproduction_repository_fixture import clone, git, source_repository


@pytest.fixture
def source(tmp_path):
    return source_repository(tmp_path / "source")


@pytest.mark.parametrize("ref", ["main", "legacy", "v1", "full_sha"])
def test_new_clone_binds_requested_branch_tag_or_historical_sha(source, tmp_path, ref):
    repo, commits = source
    requested = commits[0] if ref == "full_sha" else ref
    target = tmp_path / "target with spaces"
    result = clone_repo(repo.as_uri(), str(target), ref=requested, depth=1)
    assert "error" not in result, result
    expected = commits[1] if ref == "main" else commits[0]
    assert result["repository"]["commit"] == expected
    assert git(target, "rev-parse", "HEAD") == expected
    assert result["cloned"] is True


def test_matching_existing_clone_is_reused_without_fetch_or_reset(source, tmp_path):
    repo, commits = source; target = clone(repo, tmp_path / "target")
    (target / ".venv").mkdir(); (target / ".venv/keep.txt").write_text("keep")
    (target / "repro.log").write_text("keep log")
    # 本地 URL 暂时不可达仍可核对；复用不偷偷 fetch。
    hidden = repo.with_name("hidden"); repo.rename(hidden)
    result = clone_repo(str(repo), str(target), ref="main")
    assert "error" not in result and result["cloned"] is False
    assert result["repository"]["commit"] == commits[1]
    assert (target / ".venv/keep.txt").read_text() == "keep" and (target / "repro.log").read_text() == "keep log"


@pytest.mark.parametrize("case", ["other_source", "wrong_version", "dirty", "not_git", "missing_version"])
def test_existing_bad_directory_is_not_overwritten_or_executed(source, tmp_path, case):
    repo, commits = source; target = clone(repo, tmp_path / "target")
    requested = "main"
    if case == "other_source":
        other, _ = source_repository(tmp_path / "other"); git(target, "remote", "set-url", "origin", str(other))
    if case == "wrong_version": requested = commits[0]
    if case == "missing_version": requested = "missing"
    if case == "dirty": (target / "settings.txt").write_text("keep my edits")
    if case == "not_git":
        target = tmp_path / "plain";target.mkdir();(target / "keep.txt").write_text("keep")
    before = {str(p.relative_to(target)): p.read_bytes() for p in target.rglob('*') if p.is_file() and '.git' not in p.relative_to(target).parts}
    prepared = run(action="prepare", repo_url=str(repo), workdir=str(target), ref=requested)
    assert "error" in prepared and prepared["commit"] is None
    execution = run(action="run", repo_url=str(repo), workdir=str(target), ref=requested,
        prepared_repository=prepared.get("repository"), require_repository="true", dry_run="false", venv=False,
        run_command=shlex.quote(sys.executable) + " experiment.py")
    assert execution["repository"]["state"] == "blocked" and execution["executed"] == 0
    assert {str(p.relative_to(target)): p.read_bytes() for p in target.rglob('*') if p.is_file() and '.git' not in p.relative_to(target).parts} == before


def test_prepare_to_execution_commit_change_stops_all_commands(source, tmp_path):
    repo, commits = source;target=tmp_path / "target"
    prepared = run(action="prepare", repo_url=str(repo), workdir=str(target))
    git(target, "checkout", "-q", commits[0])
    execution = run(action="run", repo_url=str(repo), workdir=str(target), require_repository=True,
        prepared_repository=prepared["repository"], env={"kind":"pip", "install_cmd":"touch install-ran"},
        dry_run=False, venv=False, run_command="touch experiment-ran")
    assert execution["executed"] == 0 and "变化" in execution["error"]
    assert not (target / "install-ran").exists() and not (target / "experiment-ran").exists()


def test_install_changed_tracked_files_stops_experiment(source, tmp_path):
    repo, _ = source;target=tmp_path / "target"
    prepared=run(action="prepare",repo_url=str(repo),workdir=str(target))
    execution=run(action="run",repo_url=str(repo),workdir=str(target),require_repository=True,
        prepared_repository=prepared["repository"],env={"kind":"pip","install_cmd":"echo changed > settings.txt"},
        dry_run=False,venv=False,run_command="touch experiment-ran")
    assert execution["executed"] == 1 and execution["failed"]["index"] == 2
    assert "已跟踪文件" in execution["error"] and not (target / "experiment-ran").exists()
    assert execution["metrics_capture"]["state"] == "not_executed"
    assert execution["repository"]["state"] == "blocked"


def test_bound_execution_still_computes_metrics(source, tmp_path):
    repo, commits = source; target=tmp_path / "target"
    prepared=run(action="prepare",repo_url=str(repo),workdir=str(target),ref="v1")
    execution=run(action="run",repo_url=str(repo),workdir=str(target),ref="v1",require_repository=True,
        prepared_repository=prepared["repository"],dry_run=False,venv=False,
        run_command=shlex.quote(sys.executable)+" experiment.py")
    assert "error" not in execution and execution["repository"]["commit"] == commits[0]
    assert execution["metrics_capture"]["data"]["metrics"][0]["value"] == 0.9
    assert json.loads((target/'execution.json').read_text())["version"] == "v1"
