"""本地真实 Git 证据；不靠 mock git 输出替仓库状态作证。"""
import copy
import json

import pytest

from core.reproduction_repository import (artifact_parameters, inspect_repository,
                                         normalize_ref, safe_source_url, source_identity, verify_binding)
from skills.tests.reproduction_repository_fixture import clone, git, source_repository


@pytest.fixture
def repository(tmp_path):
    source, commits = source_repository(tmp_path / "source")
    target = clone(source, tmp_path / "clone with spaces")
    return source, target, commits


def test_matching_repository_full_commit_and_local_scope(repository):
    source, target, commits = repository
    result = inspect_repository(target, source.as_uri(), "main")
    assert result["state"] == "bound" and result["commit"] == commits[1]
    assert result["ref_commit"] == commits[1] and result["tracked_clean"] is True
    assert result["remote_freshness"] == "not_checked" and result["untracked_verified"] is False
    assert verify_binding(target, result)["commit"] == commits[1]
    (target / "untracked.txt").write_text("不在验证范围内")
    assert verify_binding(target, result)["untracked_verified"] is False


@pytest.mark.parametrize("case", ["origin", "commit", "tracked", "staged", "root", "outside", "assume", "skip"])
def test_source_or_version_or_tracked_changes_are_rejected(repository, tmp_path, case):
    source, target, commits = repository
    binding = inspect_repository(target, str(source))
    if case == "origin": git(target, "remote", "set-url", "origin", str(tmp_path / "different"))
    if case == "commit": git(target, "checkout", "-q", commits[0])
    if case in ("tracked", "staged", "assume", "skip"):
        if case in ("assume", "skip"):
            git(target, "update-index", "--assume-unchanged" if case == "assume" else "--skip-worktree", "settings.txt")
        (target / "settings.txt").write_text("seed=99")
        if case == "staged": git(target, "add", "settings.txt")
    if case == "root":
        target = target / "inner"; target.mkdir()
    if case == "outside": target = tmp_path
    with pytest.raises(ValueError): verify_binding(target, binding)


@pytest.mark.parametrize("ref", ["legacy", "v1", "missing-ref", "--help", " -n", 42])
def test_requested_version_must_match_head(repository, ref):
    source, target, _ = repository
    with pytest.raises(ValueError): inspect_repository(target, str(source), ref)


def test_full_sha_cannot_be_shadowed_by_same_named_branch(repository):
    source, target, commits = repository
    git(target, "branch", commits[0], commits[1])
    with pytest.raises(ValueError, match="请求版本"):
        inspect_repository(target, str(source), commits[0])


def test_git_transport_alias_uses_same_resolution_for_request_and_origin(repository):
    source, target, commits = repository
    alias = "https://alias.invalid/repo.git"
    git(target, "config", "url." + str(source) + ".insteadOf", alias)
    git(target, "remote", "set-url", "origin", alias)
    binding = inspect_repository(target, alias)
    assert binding["commit"] == commits[1] and binding["source_url"] == alias
    assert binding["transport_url"] == str(source)
    assert verify_binding(target, binding)["commit"] == commits[1]


def test_requested_source_must_match_origin_even_when_commit_is_clean(repository, tmp_path):
    _, target, _ = repository
    with pytest.raises(ValueError, match="origin"):
        inspect_repository(target, str(tmp_path / "different source"))


def test_origin_missing_does_not_get_a_binding(repository):
    source, target, _ = repository
    git(target, "remote", "remove", "origin")
    with pytest.raises(ValueError): inspect_repository(target, str(source))


@pytest.mark.parametrize("binding", [None, "«未解析:steps.prepare.result.repository»", {},
    {"state": "bound", "schema_version": True, "commit": "a" * 40, "tracked_clean": True}])
def test_missing_or_invalid_binding_is_not_replaced_by_current_state(repository, binding):
    _, target, _ = repository
    with pytest.raises(ValueError, match="绑定"): verify_binding(target, binding)


def test_source_identity_is_exact_without_credentials(tmp_path):
    assert source_identity(str(tmp_path)) == source_identity(tmp_path.as_uri())
    assert source_identity("https://user:secret@EXAMPLE.org/team/r.git") == source_identity("https://example.org/team/r/")
    assert source_identity("https://example.org/team/r?a=1") != source_identity("https://example.org/team/r?a=2")
    assert source_identity("https://example.org/team/r") != source_identity("https://example.org/other/r")


def test_url_display_and_artifact_headers_remove_credentials_without_mutating_inputs():
    url = "https://alice:secret-password@example.org/team/repo.git?access_token=secret-query#secret-fragment"
    params = {"repo_url": url, "run_command": "explicit command", "reference_metrics": "/reference.json"}
    original = copy.deepcopy(params)
    safe = artifact_parameters(params)
    assert safe["repo_url"] == "https://example.org/team/repo.git"
    assert safe_source_url(url) == safe["repo_url"] and params == original
    assert "secret" not in json.dumps(safe) and safe["run_command"] == params["run_command"]


@pytest.mark.parametrize("value", ["", "--upload-pack=evil", None, "bad\nurl"])
def test_invalid_source_has_no_identity(value):
    with pytest.raises(ValueError): source_identity(value)
