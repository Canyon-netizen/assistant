"""latex_compile 编译失败必须带顶层 error 键 —— 工作流引擎的三态判定只看它。

回归背景（实跑复现，修复前三种编译失败全被判 ok）：
    workflows/engine.py 的 _classify_result 只看返回 dict **顶层**
    _ERROR_KEYS = ("error", "errors", "write_error", "warning", "warnings")，
    `success` 被 _META_KEYS 显式排除、**根本不算错误信号**。
    latex_compile 的超时分支写了 `error`，但正常编译失败分支漏了，
    于是 returncode=1 + success=False + pdf_exists=False 是一��"ok"。

    pdflatex -interaction=nonstopmode 的诊断在 **stdout** 里（"! ..." 行），
    stderr 恒为空，所以错误文本从 stdout 抓。
"""
from __future__ import annotations

import errno
import os
import shutil

import pytest

from skills.research import latex_compile
from skills.research.latex_compile import _compile_error, compile_project, run
from workflows.engine import _classify_result

ENGINE = "pdflatex"
requires_pdflatex = pytest.mark.skipif(shutil.which(ENGINE) is None, reason="需要真实的 pdflatex 编译器")

# nonstopmode 下只是报错、**仍然产出 PDF**（returncode=1 但 pdf_exists=True）
NONFATAL_TEX = r"""\documentclass{article}
\begin{document}
Hello
\undefinedcommand
\end{document}
"""

# 致命失败：Emergency stop，不产出 PDF
FATAL_TEX = r"""\documentclass{article}
\begin{document}
\input{chapters/does_not_exist}
\end{document}
"""


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


@requires_pdflatex
class TestSingleFileFailureSignals:
    """单文件分支（skills/research/latex_compile.py 的 run()）。"""

    def test_nonfatal_error_has_toplevel_error(self, tmp_path):
        tex = _write(tmp_path / "undef.tex", NONFATAL_TEX)
        result = run(source=str(tex), engine=ENGINE, output_dir=str(tmp_path / "out"), timeout=60)
        assert result["returncode"] != 0
        assert result["success"] is False
        assert "error" in result, f"单文件失败分支缺顶层 error 键: {sorted(result)}"
        assert "! Undefined control sequence." in result["error"]

    def test_fatal_error_has_toplevel_error(self, tmp_path):
        tex = _write(tmp_path / "fatal.tex", FATAL_TEX)
        result = run(source=str(tex), engine=ENGINE, output_dir=str(tmp_path / "out"), timeout=60)
        assert result["success"] is False
        assert result["pdf_exists"] is False
        assert "error" in result
        assert "not found" in result["error"]

    def test_verdict_is_not_ok(self, tmp_path):
        tex = _write(tmp_path / "undef.tex", NONFATAL_TEX)
        result = run(source=str(tex), engine=ENGINE, output_dir=str(tmp_path / "out"), timeout=60)
        assert result["success"] is False
        state, message = _classify_result(result)
        assert state != "ok", f"引擎仍判 ok（编译失败被画成全绿）: {result}"
        assert "Undefined control sequence" in message

    def test_success_has_no_error_key(self, tmp_path):
        tex = _write(tmp_path / "ok.tex",
                     "\\documentclass{article}\\begin{document}Hi\\end{document}")
        result = run(source=str(tex), engine=ENGINE, output_dir=str(tmp_path / "out"), timeout=60)
        assert result["success"] is True
        assert result["pdf_exists"] is True
        assert "error" not in result, "成功路径不该出现 error 键"
        assert _classify_result(result)[0] == "ok"


class TestProjectFailureSignals:
    """项目分支（compile_project）—— 与单文件是两处独立修复点。"""

    def _project(self, tmp_path):
        (tmp_path / "chapters").mkdir()
        _write(tmp_path / "main.tex", NONFATAL_TEX)
        _write(tmp_path / "chapters" / "intro.tex", "\\section{Intro}\n")
        return tmp_path

    @requires_pdflatex
    def test_project_error_has_toplevel_error(self, tmp_path):
        root = self._project(tmp_path)
        result = compile_project(root, engine=ENGINE, timeout=60)
        assert result["returncode"] != 0
        assert result["success"] is False
        assert "error" in result, f"项目失败分支缺顶层 error 键: {sorted(result)}"
        assert "! Undefined control sequence." in result["error"]

    @requires_pdflatex
    def test_project_verdict_is_not_ok(self, tmp_path):
        root = self._project(tmp_path)
        result = compile_project(root, engine=ENGINE, timeout=60)
        assert result["success"] is False
        assert _classify_result(result)[0] != "ok"

    @requires_pdflatex
    def test_project_success_has_no_error_key(self, tmp_path):
        (tmp_path / "chapters").mkdir()
        _write(tmp_path / "main.tex",
               "\\documentclass{article}\\begin{document}Hi\\end{document}")
        _write(tmp_path / "chapters" / "intro.tex", "\\section{Intro}\n")
        result = compile_project(tmp_path, engine=ENGINE, timeout=60)
        assert result["success"] is True
        assert "error" not in result
        assert _classify_result(result)[0] == "ok"

    def test_project_missing_pdf_reports_error(self, tmp_path, monkeypatch):
        """returncode=0 但没产出 PDF 同样是失败（引擎视角：不能是 ok）。"""
        (tmp_path / "chapters").mkdir()
        _write(tmp_path / "main.tex", "\\documentclass{article}\\begin{document}\\end{document}")
        _write(tmp_path / "chapters" / "intro.tex", "\\section{Intro}\n")

        class _Ok:
            returncode = 0
            stdout = ""
            stderr = ""

        monkeypatch.setattr(latex_compile.subprocess, "run", lambda *a, **k: _Ok())
        result = compile_project(tmp_path, engine=ENGINE, timeout=60)
        assert result["success"] is False
        assert result["error"] == "returncode=0", "无 PDF 且 returncode=0：只剩这一条可写的错误线索"
        assert _classify_result(result)[0] != "ok"


@pytest.mark.parametrize("project_mode", [False, True])
@pytest.mark.parametrize(("engine", "clean"), [("auto", False), ("pdflatex", False), ("latexmk", True)])
def test_missing_compiler_reports_actionable_failure(tmp_path, monkeypatch, project_mode, engine, clean):
    tex = _write(tmp_path / "main.tex", NONFATAL_TEX)
    monkeypatch.setattr(latex_compile.shutil, "which", lambda _: None)

    def missing_executable(command, **kwargs):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), command[0])

    monkeypatch.setattr(latex_compile.subprocess, "run", missing_executable)
    location = {"project_dir": str(tmp_path)} if project_mode else {
        "source": str(tex), "output_dir": str(tmp_path / "out"),
    }
    result = run(engine=engine, clean=clean, **location)

    assert result["engine"] == engine
    assert result["success"] is False
    assert result["pdf_exists"] is False
    assert result["pdf_path"] is None
    assert "PATH" in result["error"]
    assert (engine if engine != "auto" else "编译器") in result["error"]
    assert _classify_result(result)[0] != "ok"


class TestCompileErrorHelper:
    """只测新 helper 本身 —— 抓不住"忘记在 run()/compile_project() 里接线"的回退。"""

    def test_prefers_bang_lines_from_stdout(self):
        assert _compile_error("noise\n! Undefined control sequence.\nl.4", "", 1) == (
            "! Undefined control sequence."
        )

    def test_joins_multiple_bang_lines(self):
        out = "! First.\n! Second.\n! Third.\n! Fourth.\n"
        assert _compile_error(out, "", 1) == "! First. | ! Second. | ! Third."

    def test_falls_back_to_stderr_then_returncode(self):
        assert _compile_error("", "some stderr", 1) == "some stderr"
        assert _compile_error("", "", 127) == "returncode=127"
        assert _compile_error("no bang line here", "", 1) == "returncode=1"

    def test_truncates_long_error(self):
        out = "\n".join("! " + "y" * 300 for _ in range(10))
        assert len(_compile_error(out, "", 1)) <= latex_compile._ERROR_TEXT_LIMIT
