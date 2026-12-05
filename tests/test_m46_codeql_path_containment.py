"""路径边界回归：合法访问、穿越与符号链接逃逸。"""
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.backend.agent_hub import _workspace_path
from app.backend.onboarding import scan_folder
from app.backend.paper_scans import contained_path as scan_path
from app.backend.security import validate_agent_workdir
from app.backend.session import SessionStore
from app.backend.submission_rebuttal import _read_manuscript
from app.backend.token_efficiency_api import _quota_path
from reading.latex_citation_audit import _discover_bibs, _read_source
from reading.meeting_pptx_layout import local_path
from workflows.definitions import DefinitionStore
from workflows.history import artifact_path


@pytest.mark.parametrize("helper", [scan_path, lambda root, name: _workspace_path(root, name)])
def test_root_containment(tmp_path, helper):
    root = tmp_path / "root"
    root.mkdir()
    assert helper(root, "valid.json") == root / "valid.json"
    for name in ("../outside", str(tmp_path / "outside")):
        with pytest.raises((ValueError, HTTPException)):
            helper(root, name)
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises((ValueError, HTTPException)):
        helper(root, "escape/outside")


def test_stores(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    assert store.create(session_id="valid")
    assert store.load("valid")
    assert store._path("../escape") is None
    (store.dir / "alias.json").symlink_to(tmp_path / "outside")
    assert store._path("alias") is None
    definitions = DefinitionStore(tmp_path / "definitions")
    assert definitions._path("Valid").name == "Valid.yaml"
    with pytest.raises(ValueError):
        definitions._path("../escape")


def test_selected_documents(tmp_path):
    document = tmp_path / "draft.md"
    document.write_text("稿件", encoding="utf-8")
    assert _read_manuscript(str(document)) == "稿件"
    assert local_path(document, {".md"}) == document
    assert validate_agent_workdir(str(tmp_path)) == tmp_path
    assert _quota_path(str(tmp_path)) == tmp_path
    assert scan_folder(str(tmp_path))["status"] == "ok"
    outside = tmp_path.parent / (tmp_path.name + "-outside.md")
    alias = tmp_path / "alias.md"
    alias.symlink_to(outside)
    with pytest.raises(ValueError):
        local_path(alias, {".md"})
    with pytest.raises(ValueError):
        _read_manuscript(str(alias))
    with pytest.raises(HTTPException):
        validate_agent_workdir("/etc")


def test_latex_and_history(tmp_path):
    tex = tmp_path / "draft.tex"
    tex.write_text("draft")
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{valid}")
    assert _read_source(tex, ".tex") == "draft"
    assert _discover_bibs(r"\bibliography{refs}", tex)[0] == [bib]
    assert not _discover_bibs(r"\bibliography{../escape}", tex)[0]
    runs = tmp_path / "workflow_runs"
    runs.mkdir()
    result = runs / "result.txt"
    result.write_text("ok")
    assert artifact_path(str(result), tmp_path) == result
    with pytest.raises(ValueError):
        artifact_path(str(tex), tmp_path)


def test_library_figures(tmp_path, monkeypatch):
    from app.backend import library

    monkeypatch.setattr(library, "_figure_dir_of", lambda *_: str(tmp_path))
    image = tmp_path / "fig-valid.png"
    image.write_bytes(b"image")
    assert library._figure_resolve(None, "paper", image.name) == str(image)
    assert library._figure_resolve(None, "paper", "../fig-valid.png") is None
    alias = tmp_path / "fig-alias.png"
    alias.symlink_to(tmp_path.parent / "outside.png")
    assert library._figure_resolve(None, "paper", alias.name) is None


def test_missing_latex_terminators_remain_bounded():
    from reading.latex_citation_audit import _strip_comments

    text = r"\begin{verbatim}" * 10000
    assert _strip_comments(text) == text
