"""pytest tests for LaTeX dependency resolution and main-file detection (B-007-1).

All static analysis — no TeX installation needed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from skills.research.latex_compile import (
    _strip_comments,
    _scan_tex_deps,
    find_main_file,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class TestStripComments:
    def test_removes_line_comment(self):
        assert _strip_comments("a % comment\nb") == "a \nb"

    def test_keeps_code_before_comment(self):
        assert _strip_comments(r"\input{intro} % \input{old}") == r"\input{intro} "

    def test_removes_whole_line_comment(self):
        assert _strip_comments("% \\input{gone}\nkept") == "\nkept"

    def test_no_comments_unchanged(self):
        assert _strip_comments("plain text") == "plain text"


class TestScanTexDeps:
    def test_single_file_no_includes(self, tmp_path):
        main = _write(tmp_path / "main.tex", r"\documentclass{article}")
        deps = _scan_tex_deps(main)
        assert deps == [str(main.resolve())]

    def test_direct_include(self, tmp_path):
        _write(tmp_path / "intro.tex", "intro body")
        main = _write(
            tmp_path / "main.tex",
            r"\documentclass{article}" "\n" r"\input{intro}",
        )
        deps = _scan_tex_deps(main)
        assert deps[0] == str(main.resolve())
        assert str((tmp_path / "intro.tex").resolve()) in deps
        assert len(deps) == 2

    def test_suffix_omitted(self, tmp_path):
        """\\input{chapters/intro} must resolve to chapters/intro.tex."""
        _write(tmp_path / "chapters" / "intro.tex", "body")
        main = _write(
            tmp_path / "main.tex",
            r"\documentclass{article}" "\n" r"\input{chapters/intro}",
        )
        deps = _scan_tex_deps(main)
        assert str((tmp_path / "chapters" / "intro.tex").resolve()) in deps

    def test_explicit_suffix_kept(self, tmp_path):
        _write(tmp_path / "intro.tex", "body")
        main = _write(tmp_path / "main.tex", r"\input{intro.tex}")
        deps = _scan_tex_deps(main)
        assert str((tmp_path / "intro.tex").resolve()) in deps

    def test_nested_includes(self, tmp_path):
        _write(tmp_path / "ch" / "sub" / "deep.tex", "deep")
        _write(tmp_path / "ch" / "intro.tex", r"\input{sub/deep}")
        main = _write(tmp_path / "main.tex", r"\input{ch/intro}")
        deps = _scan_tex_deps(main)
        assert len(deps) == 3
        assert str((tmp_path / "ch" / "sub" / "deep.tex").resolve()) in deps

    def test_include_command_also_matched(self, tmp_path):
        _write(tmp_path / "chapter.tex", "body")
        main = _write(tmp_path / "main.tex", r"\include{chapter}")
        deps = _scan_tex_deps(main)
        assert str((tmp_path / "chapter.tex").resolve()) in deps

    def test_circular_includes_terminate(self, tmp_path):
        """a \\input-s b and b \\input-s a — must not recurse forever."""
        a = _write(tmp_path / "a.tex", r"\input{b}")
        _write(tmp_path / "b.tex", r"\input{a}")
        deps = _scan_tex_deps(a)
        assert len(deps) == 2
        assert str(a.resolve()) in deps
        assert str((tmp_path / "b.tex").resolve()) in deps

    def test_self_include_terminates(self, tmp_path):
        a = _write(tmp_path / "a.tex", r"\input{a}")
        deps = _scan_tex_deps(a)
        assert deps == [str(a.resolve())]

    def test_missing_include_recorded(self, tmp_path):
        main = _write(tmp_path / "main.tex", r"\input{does-not-exist}")
        deps = _scan_tex_deps(main)
        assert str((tmp_path / "does-not-exist.tex").resolve()) in deps

    def test_commented_out_input_ignored(self, tmp_path):
        _write(tmp_path / "real.tex", "body")
        main = _write(
            tmp_path / "main.tex",
            r"\input{real}" "\n" r"% \input{ghost}",
        )
        deps = _scan_tex_deps(main)
        assert str((tmp_path / "real.tex").resolve()) in deps
        assert str((tmp_path / "ghost.tex").resolve()) not in deps

    def test_non_tex_input_skipped(self, tmp_path):
        """\\input{figures/plot.pdf} should not become figures/plot.pdf.tex."""
        main = _write(tmp_path / "main.tex", r"\input{figures/plot.pdf}")
        deps = _scan_tex_deps(main)
        assert deps == [str(main.resolve())]


class TestFindMainFile:
    def test_single_main(self, tmp_path):
        main = _write(tmp_path / "paper.tex", r"\documentclass{article}")
        result = find_main_file(tmp_path)
        assert result["main_file"] == str(main.resolve())
        assert result["tex_file_count"] == 1
        assert result["candidates"] == [str(main.resolve())]

    def test_included_documentclass_file_is_excluded(self, tmp_path):
        """The \\input-ed file must not be chosen even though it has \\documentclass.

        The includer is the root of the dependency tree, so it is the main file.
        """
        root_file = _write(tmp_path / "root.tex", r"\documentclass{article}\input{paper}")
        included = _write(tmp_path / "paper.tex", r"\documentclass{article}")
        result = find_main_file(tmp_path)
        assert result["main_file"] == str(root_file.resolve())
        assert str(included.resolve()) not in result["candidates"]

    def test_multi_file_project(self, tmp_path):
        _write(tmp_path / "chapters" / "intro.tex", "intro")
        _write(tmp_path / "chapters" / "method.tex", "method")
        main = _write(
            tmp_path / "paper.tex",
            r"\documentclass{article}" "\n" r"\input{chapters/intro}" "\n" r"\input{chapters/method}",
        )
        result = find_main_file(tmp_path)
        assert result["main_file"] == str(main.resolve())
        assert result["tex_file_count"] == 3
        assert len(result["deps"]) == 3
        assert result["deps"][0] == str(main.resolve())  # main first

    def test_multiple_candidates_shallowest_wins(self, tmp_path):
        """Two \\documentclass files nothing includes (e.g. paper + supplement)."""
        _write(tmp_path / "supp" / "appendix.tex", r"\documentclass{article}")
        main = _write(tmp_path / "paper.tex", r"\documentclass{article}")
        result = find_main_file(tmp_path)
        assert result["main_file"] == str(main.resolve())
        # both candidates reported so the caller can ask the user
        assert len(result["candidates"]) == 2

    def test_no_tex_files_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            find_main_file(tmp_path)

    def test_not_a_directory_raises(self, tmp_path):
        f = _write(tmp_path / "a.tex", "x")
        with pytest.raises(NotADirectoryError):
            find_main_file(f)

    def test_no_candidate_raises(self, tmp_path):
        """Every \\documentclass file is included by another — no main file."""
        _write(tmp_path / "a.tex", r"\documentclass{article}\input{b}")
        _write(tmp_path / "b.tex", r"\documentclass{article}\input{a}")
        with pytest.raises(RuntimeError, match="no main file"):
            find_main_file(tmp_path)

    def test_tex_without_documentclass_is_not_candidate(self, tmp_path):
        _write(tmp_path / "fragment.tex", "just a fragment")
        main = _write(tmp_path / "paper.tex", r"\documentclass{article}")
        result = find_main_file(tmp_path)
        assert result["main_file"] == str(main.resolve())
        assert result["tex_file_count"] == 2

    def test_symlinked_tmp_path_resolved(self, tmp_path):
        """macOS /tmp -> /private/tmp: unresolved paths break the included-set test."""
        _write(tmp_path / "chapters" / "intro.tex", "x")
        _write(tmp_path / "paper.tex", r"\documentclass{article}\input{chapters/intro}")
        result = find_main_file(tmp_path)
        # main must still be identified even though resolve() rewrites the prefix
        assert Path(result["main_file"]).name == "paper.tex"
        assert Path(result["main_file"]).is_absolute()
