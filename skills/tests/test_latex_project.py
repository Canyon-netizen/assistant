"""pytest tests for LaTeX project compile and chapter scaffold (B-007-2).

subprocess is mocked so these run without a TeX installation.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from skills.research import latex_compile
from skills.research.latex_compile import (
    compile_project,
    scaffold_chapter,
    run,
)


def _project(tmp_path: Path, chapters=("intro", "method")):
    """Build a small multi-file paper project and return the root."""
    root = tmp_path / "paper"
    (root / "chapters").mkdir(parents=True)
    body = "\\documentclass{article}\n\\begin{document}\n"
    for c in chapters:
        (root / "chapters" / f"{c}.tex").write_text(f"{c} body\n", encoding="utf-8")
        body += f"\\input{{chapters/{c}}}\n"
    body += "\\end{document}\n"
    (root / "paper.tex").write_text(body, encoding="utf-8")
    return root


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestScaffoldChapter:
    def test_creates_chapter_file(self, tmp_path):
        root = _project(tmp_path)
        result = scaffold_chapter(root, "results")
        chapter = Path(result["chapter_file"])
        assert chapter.exists()
        assert chapter.name == "results.tex"
        text = chapter.read_text(encoding="utf-8")
        assert r"\section{results}" in text
        assert r"\label{sec:results}" in text

    def test_attaches_include_before_end_document(self, tmp_path):
        root = _project(tmp_path)
        result = scaffold_chapter(root, "results")
        assert result["attached"] is True
        assert result["include_line"] == r"\input{chapters/results}"
        main_text = (root / "paper.tex").read_text(encoding="utf-8")
        # the \input must sit BEFORE \end{document}, otherwise the chapter is ignored
        assert main_text.index(r"\input{chapters/results}") < main_text.index(r"\end{document}")

    def test_custom_title(self, tmp_path):
        root = _project(tmp_path)
        result = scaffold_chapter(root, "results", title="Experimental Results")
        text = Path(result["chapter_file"]).read_text(encoding="utf-8")
        assert r"\section{Experimental Results}" in text
        assert r"\label{sec:results}" in text  # label still uses the file name

    def test_name_with_tex_suffix(self, tmp_path):
        root = _project(tmp_path)
        result = scaffold_chapter(root, "results.tex")
        assert Path(result["chapter_file"]).name == "results.tex"

    def test_existing_chapter_raises(self, tmp_path):
        root = _project(tmp_path)
        with pytest.raises(FileExistsError):
            scaffold_chapter(root, "intro")

    def test_existing_chapter_not_overwritten(self, tmp_path):
        root = _project(tmp_path)
        before = (root / "chapters" / "intro.tex").read_text(encoding="utf-8")
        with pytest.raises(FileExistsError):
            scaffold_chapter(root, "intro")
        assert (root / "chapters" / "intro.tex").read_text(encoding="utf-8") == before

    def test_include_already_present_is_not_duplicated(self, tmp_path):
        root = _project(tmp_path)
        main = root / "paper.tex"
        main.write_text(
            main.read_text(encoding="utf-8").replace(
                r"\end{document}", "\\input{chapters/extra}\n\\end{document}"
            ),
            encoding="utf-8",
        )
        result = scaffold_chapter(root, "extra")
        assert result["attached"] is False
        text = main.read_text(encoding="utf-8")
        assert text.count(r"\input{chapters/extra}") == 1

    def test_no_end_document_leaves_unattached(self, tmp_path):
        root = tmp_path / "broken"
        root.mkdir()
        (root / "paper.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        result = scaffold_chapter(root, "results")
        assert result["attached"] is False
        assert Path(result["chapter_file"]).exists()


class TestCompileProject:
    def _patch(self, monkeypatch, returncode=0, make_pdf=True):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if make_pdf and "-outdir=" in " ".join(cmd):
                outdir = [a for a in cmd if a.startswith("-outdir=")][0].split("=", 1)[1]
                Path(outdir, "paper.pdf").write_bytes(b"%PDF-1.4 fake")
            return FakeProc(returncode=returncode)

        monkeypatch.setattr(latex_compile.subprocess, "run", fake_run)
        return calls

    def test_latexmk_uses_cd_and_build_dir(self, tmp_path, monkeypatch):
        root = _project(tmp_path)
        calls = self._patch(monkeypatch)
        result = compile_project(root, engine="latexmk")

        cmd, kwargs = calls[-1]
        assert cmd[0] == "latexmk"
        assert "-cd" in cmd, "latexmk must -cd or \\input paths resolve against the wrong cwd"
        assert any(a.startswith("-outdir=") for a in cmd)
        assert kwargs["cwd"] == (root / "paper.tex").parent
        assert result["project_dir"] == str(root.resolve())
        assert Path(result["pdf_path"]).parent.name == "build"
        assert result["pdf_exists"] is True
        assert result["success"] is True

    def test_main_file_auto_detected(self, tmp_path, monkeypatch):
        root = _project(tmp_path)
        self._patch(monkeypatch)
        result = compile_project(root, engine="latexmk")
        assert Path(result["main_file"]).name == "paper.tex"
        assert len(result["deps"]) == 3  # paper + 2 chapters

    def test_plain_engine_runs_in_main_dir(self, tmp_path, monkeypatch):
        root = _project(tmp_path)
        calls = self._patch(monkeypatch)
        compile_project(root, engine="xelatex")
        cmd, kwargs = calls[-1]
        assert cmd[0] == "xelatex"
        assert "-output-directory" in cmd
        assert kwargs["cwd"] == (root / "paper.tex").parent

    def test_unknown_engine_raises(self, tmp_path):
        root = _project(tmp_path)
        with pytest.raises(ValueError, match="unknown engine"):
            compile_project(root, engine="make")

    def test_missing_pdf_means_not_success(self, tmp_path, monkeypatch):
        root = _project(tmp_path)
        self._patch(monkeypatch, returncode=0, make_pdf=False)
        result = compile_project(root, engine="latexmk")
        assert result["pdf_exists"] is False
        assert result["success"] is False

    def test_nonzero_returncode_means_not_success(self, tmp_path, monkeypatch):
        root = _project(tmp_path)
        self._patch(monkeypatch, returncode=1, make_pdf=True)
        result = compile_project(root, engine="latexmk")
        assert result["returncode"] == 1
        assert result["success"] is False

    def test_timeout_reported(self, tmp_path, monkeypatch):
        root = _project(tmp_path)

        def boom(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 1)

        monkeypatch.setattr(latex_compile.subprocess, "run", boom)
        result = compile_project(root, engine="latexmk", timeout=1)
        assert result["success"] is False
        assert "Timeout" in result["error"]

    def test_no_main_file_propagates(self, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        (empty / "frag.tex").write_text("no documentclass", encoding="utf-8")
        with pytest.raises(RuntimeError):
            compile_project(empty, engine="latexmk")


class TestRunDispatch:
    def test_project_dir_takes_priority(self, tmp_path, monkeypatch):
        root = _project(tmp_path)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            outdir = [a for a in cmd if a.startswith("-outdir=")]
            if outdir:
                Path(outdir[0].split("=", 1)[1], "paper.pdf").write_bytes(b"x")
            return FakeProc()

        monkeypatch.setattr(latex_compile.subprocess, "run", fake_run)
        result = run(source=str(root / "chapters" / "intro.tex"), project_dir=str(root), engine="latexmk")
        assert "project_dir" in result  # took the project branch

    def test_scaffold_runs_alongside_project_compile(self, tmp_path, monkeypatch):
        root = _project(tmp_path)

        def fake_run(cmd, **kwargs):
            outdir = [a for a in cmd if a.startswith("-outdir=")]
            if outdir:
                Path(outdir[0].split("=", 1)[1], "paper.pdf").write_bytes(b"x")
            return FakeProc()

        monkeypatch.setattr(latex_compile.subprocess, "run", fake_run)
        result = run(project_dir=str(root), engine="latexmk", scaffold="conclusion")
        assert result["scaffold"]["attached"] is True
        assert (root / "chapters" / "conclusion.tex").exists()

    def test_neither_source_nor_project_raises(self):
        with pytest.raises(ValueError, match="need either source"):
            run()


_HAS_LATEXMK = shutil.which("latexmk") is not None


@pytest.mark.skipif(not _HAS_LATEXMK, reason="requires a real latexmk installation")
class TestRealCompile:
    """End-to-end against the actual TeX toolchain.

    The mocked tests above pin the command shape; this one proves the shape is
    actually accepted by latexmk and produces a real PDF. Skipped where TeX is
    absent so CI stays green.
    """

    def test_multifile_project_compiles_to_pdf(self, tmp_path):
        root = _project(tmp_path)
        result = compile_project(root, engine="latexmk", timeout=120)
        assert result["success"] is True, result.get("stderr_tail", "")[-800:]
        assert result["pdf_exists"] is True
        assert Path(result["pdf_path"]).stat().st_size > 1000
        assert Path(result["main_file"]).name == "paper.tex"
        assert len(result["deps"]) == 3

    def test_compiled_pdf_contains_section_text(self, tmp_path):
        """The PDF must actually contain the chapters, not just exist."""
        root = _project(tmp_path)
        result = compile_project(root, engine="latexmk", timeout=120)
        assert result["success"] is True, result.get("stderr_tail", "")[-800:]
        import fitz
        doc = fitz.open(result["pdf_path"])
        text = "".join(page.get_text() for page in doc)
        doc.close()
        assert "intro body" in text
        assert "method body" in text
