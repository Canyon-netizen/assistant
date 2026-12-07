"""pytest tests for the local bibliography audit (B-008-1)."""
from __future__ import annotations

from pathlib import Path

import pytest

from skills.research.latex_compile import (
    _parse_aux,
    _read_bib_keys,
    audit_bib,
    run,
)

AUX_SAMPLE = r"""\relax
\citation{vaswani2017}
\citation{he2016,devlin2019}
\citation{*}
\bibstyle{plain}
\bibdata{refs}
\bibcite{he2016}{1}
"""

BIB_SAMPLE = r"""@article{he2016,
  title = {Deep Residual Learning},
  author = {He, Kaiming},
}

% @misc{commented_out,
%   title = {Should be invisible},
% }

@inproceedings{devlin2019,
  title = {BERT},
}

@misc{never_cited,
  title = {Unused entry},
}

@string{acm = "ACM Press"}

@comment{this is not an entry}
"""


class TestParseAux:
    def test_collects_citations(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(AUX_SAMPLE, encoding="utf-8")
        result = _parse_aux(aux)
        assert result["cited_keys"] == ["devlin2019", "he2016", "vaswani2017"]

    def test_nocite_star_filtered(self, tmp_path):
        """\\nocite{*} emits \\citation{*} which is not a real key."""
        aux = tmp_path / "main.aux"
        aux.write_text(r"\citation{*}" "\n" r"\citation{real}" "\n", encoding="utf-8")
        assert _parse_aux(aux)["cited_keys"] == ["real"]

    def test_dedupes_and_sorts(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(r"\citation{b,a}" "\n" r"\citation{a}" "\n", encoding="utf-8")
        assert _parse_aux(aux)["cited_keys"] == ["a", "b"]

    def test_collects_bibdata(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(AUX_SAMPLE, encoding="utf-8")
        assert _parse_aux(aux)["bibdata"] == ["refs"]

    def test_multiple_bibdata(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(r"\bibdata{refs,extra}" "\n", encoding="utf-8")
        assert _parse_aux(aux)["bibdata"] == ["refs", "extra"]


class TestReadBibKeys:
    def test_reads_keys_and_types(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(BIB_SAMPLE, encoding="utf-8")
        keys = _read_bib_keys(bib)
        assert keys["he2016"] == "article"
        assert keys["devlin2019"] == "inproceedings"
        assert keys["never_cited"] == "misc"

    def test_commented_out_entry_ignored(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(BIB_SAMPLE, encoding="utf-8")
        assert "commented_out" not in _read_bib_keys(bib)

    def test_string_and_comment_directives_ignored(self, tmp_path):
        """@string / @comment are not entries — counting them reports phantom unused keys."""
        bib = tmp_path / "refs.bib"
        bib.write_text(BIB_SAMPLE, encoding="utf-8")
        keys = _read_bib_keys(bib)
        assert "acm" not in keys
        assert "this is not an entry" not in keys

    def test_braces_in_field_values_do_not_break_keys(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            r"@article{nested2020," "\n"
            r"  title = {A {Nested} Title}," "\n"
            r"  note = {with, a comma}," "\n"
            r"}" "\n",
            encoding="utf-8",
        )
        assert _read_bib_keys(bib) == {"nested2020": "article"}

    def test_entry_without_trailing_comma(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("@misc{bare}", encoding="utf-8")
        assert _read_bib_keys(bib) == {"bare": "misc"}

    def test_case_insensitive_type(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("@Article{upper2020, title={x}}", encoding="utf-8")
        assert _read_bib_keys(bib) == {"upper2020": "article"}


class TestAuditBib:
    def _project(self, tmp_path, aux_text=AUX_SAMPLE, bib_text=BIB_SAMPLE):
        aux = tmp_path / "main.aux"
        aux.write_text(aux_text, encoding="utf-8")
        (tmp_path / "refs.bib").write_text(bib_text, encoding="utf-8")
        return aux

    def test_missing_keys(self, tmp_path):
        aux = self._project(tmp_path)
        result = audit_bib(aux)
        assert result["missing_keys"] == ["vaswani2017"]

    def test_unused_keys(self, tmp_path):
        aux = self._project(tmp_path)
        result = audit_bib(aux)
        assert result["unused_keys"] == ["never_cited"]

    def test_entry_count(self, tmp_path):
        aux = self._project(tmp_path)
        result = audit_bib(aux)
        assert result["entry_count"] == 3  # he2016, devlin2019, never_cited

    def test_bib_files_derived_from_bibdata(self, tmp_path):
        aux = self._project(tmp_path)
        result = audit_bib(aux)
        assert result["bib_files"] == [str(tmp_path / "refs.bib")]

    def test_missing_aux_returns_error_not_raise(self, tmp_path):
        result = audit_bib(tmp_path / "nope.aux")
        assert "error" in result
        assert "compile" in result["error"]

    def test_explicit_bib_files(self, tmp_path):
        aux = self._project(tmp_path)
        other = tmp_path / "extra.bib"
        other.write_text("@misc{extra1, title={x}}", encoding="utf-8")
        result = audit_bib(aux, bib_files=[str(other)])
        # only the explicit file counts, so everything cited is missing
        assert result["entry_count"] == 1
        assert set(result["missing_keys"]) == {"vaswani2017", "he2016", "devlin2019"}

    def test_missing_bib_file_tolerated(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(r"\citation{a}" "\n" r"\bibdata{ghost}" "\n", encoding="utf-8")
        result = audit_bib(aux)
        assert result["bib_files"] == []
        assert result["missing_keys"] == ["a"]
        assert result["entry_count"] == 0

    def test_clean_project_has_no_missing(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(r"\citation{he2016}" "\n" r"\bibdata{refs}" "\n", encoding="utf-8")
        (tmp_path / "refs.bib").write_text(BIB_SAMPLE, encoding="utf-8")
        result = audit_bib(aux)
        assert result["missing_keys"] == []
        assert set(result["unused_keys"]) == {"devlin2019", "never_cited"}


class TestRunAuditDispatch:
    def test_action_audit_does_not_compile(self, tmp_path):
        aux = tmp_path / "main.aux"
        aux.write_text(r"\citation{he2016}" "\n" r"\bibdata{refs}" "\n", encoding="utf-8")
        (tmp_path / "refs.bib").write_text(BIB_SAMPLE, encoding="utf-8")
        # no TeX needed, no subprocess: audit is pure local parsing
        result = run(source=str(tmp_path / "main.tex"), action="audit", aux_file=str(aux))
        assert "missing_keys" in result

    def test_aux_defaults_to_source_sibling(self, tmp_path):
        (tmp_path / "paper.aux").write_text(r"\citation{x}" "\n", encoding="utf-8")
        result = run(source=str(tmp_path / "paper.tex"), action="audit")
        assert result["aux"].endswith("paper.aux")
        assert result["missing_keys"] == ["x"]

    def test_audit_without_aux_or_source_raises(self):
        with pytest.raises(ValueError, match="action=audit needs"):
            run(action="audit")


class TestSkillVersionConsistency:
    """The YAML is the LLM-facing contract; a skew between it and the code is a
    silent lie about what the skill does. (This skew was actually introduced
    once while adding project mode — hence the guard.)"""

    def test_latex_compile_versions_match(self):
        import yaml
        from skills.research.latex_compile import SKILL_VERSION
        yaml_path = Path(__file__).resolve().parents[1] / "research" / "latex_compile.yaml"
        declared = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))["version"]
        assert declared == SKILL_VERSION


_HAS_LATEXMK = __import__("shutil").which("latexmk") is not None


@pytest.mark.skipif(not _HAS_LATEXMK, reason="requires a real latexmk installation")
class TestAuditOnRealCompilerOutput:
    """The unit tests above use a hand-written .aux. This one runs the real
    toolchain, because the .aux format is the compiler's, not ours — a change in
    how latexmk records \\citation or \\bibdata would invalidate every fixture."""

    def _compile_with_bib(self, tmp_path):
        from skills.research.latex_compile import compile_project
        (tmp_path / "refs.bib").write_text(
            "@article{he2016,\n  title = {Deep Residual Learning},\n  author = {He, K},\n}\n"
            "@misc{never_cited,\n  title = {Nobody cites this},\n}\n",
            encoding="utf-8",
        )
        (tmp_path / "paper.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\cite{he2016} and \\cite{ghost2019} and again \\cite{he2016}.\n"
            "\\bibliographystyle{plain}\n"
            "\\bibliography{refs}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        return compile_project(tmp_path, engine="latexmk", timeout=120)

    def test_missing_and_unused_from_real_aux(self, tmp_path):
        compiled = self._compile_with_bib(tmp_path)
        assert compiled["success"] is True, compiled.get("stderr_tail", "")[-800:]
        aux = tmp_path / "build" / "paper.aux"
        assert aux.exists(), "latexmk should have written the .aux next to the PDF"

        result = audit_bib(aux)
        assert result["missing_keys"] == ["ghost2019"]
        assert result["unused_keys"] == ["never_cited"]
        assert result["cited_keys"] == ["ghost2019", "he2016"]  # deduped
        assert result["entry_count"] == 2
