r"""Tests for latex_templates render action (B-014-2)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from skills.research.latex_templates import (
    _substitute,
    render_template,
    run,
)


# ─── 测试夹具：临时模板目录 + 索引 ──────────────────────────────────────────


@pytest.fixture
def template_lib(tmp_path):
    """构造一个迷你模板库：

    templates_dir/
      index.yaml
      my-paper/
        main.tex        含 {{title}} {{author}} {{venue}}
        refs.bib        含 {{bibstyle}}
        figures/        含 .png 二进制
    """
    tpl_dir = tmp_path / "tpl"
    (tpl_dir / "my-paper" / "figures").mkdir(parents=True)
    (tpl_dir / "my-paper" / "main.tex").write_text(
        "\\title{{{title}}}\n"
        "\\author{{{author}}}\n"
        "\\affiliation{{{venue}}}\n"
        "\\begin{document}\n"
        "\\maketitle\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    (tpl_dir / "my-paper" / "refs.bib").write_text(
        "@string {{bibstyle}}\n@misc{{x, title={{title}}}}\n",
        encoding="utf-8",
    )
    # 二进制模拟：写真字节但文件后缀是 .png
    (tpl_dir / "my-paper" / "figures" / "logo.png").write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    )

    index = {
        "templates_dir": ".",
        "templates": [
            {
                "name": "my-paper",
                "kind": "paper",
                "path": "my-paper",
                "entry": "main.tex",
                "engine": "xelatex",
                "description": "test paper",
                "variables": ["title", "author", "venue", "bibstyle"],
                "files": ["main.tex", "refs.bib"],
            }
        ],
        "placeholder_syntax": "{{var}}",
    }
    index_path = tpl_dir / "index.yaml"
    index_path.write_text(
        yaml.safe_dump(index, allow_unicode=True), encoding="utf-8"
    )
    return {"index_path": str(index_path), "tpl_dir": tpl_dir}


# ─── _substitute ──────────────────────────────────────────────────────────────


class TestSubstitute:
    """占位符替换的核心小函数。"""

    def test_replaces_known_placeholders(self):
        text = "Hello {{name}}, age {{age}}"
        new, missing = _substitute(text, {"name": "Alice", "age": "30"})
        assert new == "Hello Alice, age 30"
        assert missing == []

    def test_preserves_unknown_placeholders(self):
        text = "{{given}} {{unknown}}"
        new, missing = _substitute(text, {"given": "ok"})
        assert new == "ok {{unknown}}"
        assert missing == ["unknown"]

    def test_handles_whitespace_in_braces(self):
        text = "{{ foo }} and {{bar}}"
        new, missing = _substitute(text, {"foo": "X", "bar": "Y"})
        assert new == "X and Y"
        assert missing == []

    def test_deduplicates_missing(self):
        text = "{{x}} {{x}} {{y}} {{x}}"
        new, missing = _substitute(text, {"y": "ok"})
        assert missing == ["x"]

    def test_preserves_brace_variants(self):
        """只匹配 {{var}}，不误吃 {var} 或 {{var extra}}。"""
        text = "{single} {{double}} {{not valid}} {{ok}}"
        new, missing = _substitute(text, {"double": "D", "ok": "O"})
        assert "{single}" in new  # 不替换
        assert "{{not valid}}" in new  # 含空格字符，不在合法变量名里
        assert "D" in new and "O" in new
        assert missing == []

    def test_empty_input(self):
        new, missing = _substitute("", {"a": "b"})
        assert new == ""
        assert missing == []


# ─── render_template ──────────────────────────────────────────────────────────


class TestRenderTemplate:
    """render_template 是 render 的总入口，覆盖复制/替换/拒绝写入三类路径。"""

    def test_substitutes_text_files(self, template_lib, tmp_path):
        out = tmp_path / "out"
        result = render_template(
            "my-paper", str(out),
            variables={"title": "My Paper", "author": "Zhang San",
                       "venue": "MIT", "bibstyle": "abbrv"},
            index_path=template_lib["index_path"],
        )
        assert "error" not in result

        main = (out / "main.tex").read_text(encoding="utf-8")
        assert "\\title{My Paper}" in main
        assert "\\author{Zhang San}" in main
        assert "\\affiliation{MIT}" in main
        # venue 已赋值 → 没有占位符残留
        assert "{{venue}}" not in main

    def test_missing_variables_kept_verbatim(self, template_lib, tmp_path):
        """缺变量时原样保留，便于用户搜索。"""
        out = tmp_path / "out"
        result = render_template(
            "my-paper", str(out),
            variables={"title": "T", "author": "A"},
            index_path=template_lib["index_path"],
        )
        assert "venue" in result["missing_variables"]
        main = (out / "main.tex").read_text(encoding="utf-8")
        assert "{{venue}}" in main

    def test_binary_file_copied_unchanged(self, template_lib, tmp_path):
        out = tmp_path / "out"
        render_template(
            "my-paper", str(out),
            variables={"title": "T", "author": "A", "venue": "V", "bibstyle": "abbrv"},
            index_path=template_lib["index_path"],
        )
        # .png 不在 TEXT_SUFFIXES，原样复制
        logo = out / "figures" / "logo.png"
        assert logo.exists()
        assert logo.read_bytes() == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

    def test_refuses_non_empty_out_dir(self, template_lib, tmp_path):
        """out_dir 已存在且非空时拒绝写入。"""
        out = tmp_path / "out"
        out.mkdir()
        (out / "existing.txt").write_text("user's half-written paper")

        result = render_template(
            "my-paper", str(out), variables={},
            index_path=template_lib["index_path"],
        )
        assert "error" in result
        assert "非空" in result["error"]
        # 原文件未被覆盖
        assert (out / "existing.txt").read_text() == "user's half-written paper"

    def test_overwrite_allows_writing_non_empty_dir(self, template_lib, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        (out / "existing.txt").write_text("will be overwritten")

        result = render_template(
            "my-paper", str(out), variables={},
            index_path=template_lib["index_path"], overwrite=True,
        )
        assert "error" not in result

    def test_dry_run_does_not_create_files(self, template_lib, tmp_path):
        out = tmp_path / "out"
        result = render_template(
            "my-paper", str(out), variables={},
            index_path=template_lib["index_path"], dry_run=True,
        )
        assert "error" not in result
        assert result["dry_run"] is True
        # 列出文件但没真正写
        assert "main.tex" in result["files"]
        assert not out.exists()

    def test_empty_out_dir_works(self, template_lib, tmp_path):
        """out_dir 存在但为空时直接写入。"""
        out = tmp_path / "out"
        out.mkdir()
        result = render_template(
            "my-paper", str(out),
            variables={"title": "T", "author": "A", "venue": "V", "bibstyle": "b"},
            index_path=template_lib["index_path"],
        )
        assert "error" not in result
        assert (out / "main.tex").exists()

    def test_unknown_template_returns_error(self, template_lib, tmp_path):
        result = render_template(
            "nonexistent", str(tmp_path / "out"), variables={},
            index_path=template_lib["index_path"],
        )
        assert "error" in result
        assert "nonexistent" in result["error"]

    def test_returns_entry_and_engine(self, template_lib, tmp_path):
        out = tmp_path / "out"
        result = render_template(
            "my-paper", str(out),
            variables={"title": "T", "author": "A", "venue": "V", "bibstyle": "b"},
            index_path=template_lib["index_path"],
        )
        assert result["entry"] == "main.tex"
        assert result["engine"] == "xelatex"


# ─── run() action=render ──────────────────────────────────────────────────────


class TestRunAction:
    """run() 总入口的 render 分支。"""

    def test_render_requires_template(self, tmp_path):
        result = run(action="render", out_dir=str(tmp_path / "o"))
        assert "error" in result
        assert "template" in result["error"]

    def test_render_requires_out_dir(self):
        result = run(action="render", template="x")
        assert "error" in result
        assert "out-dir" in result["error"]

    def test_render_unknown_template(self, template_lib, tmp_path):
        result = run(
            action="render", template="ghost",
            out_dir=str(tmp_path / "o"), index_path=template_lib["index_path"],
        )
        assert "error" in result

    def test_render_happy_path(self, template_lib, tmp_path):
        result = run(
            action="render", template="my-paper",
            out_dir=str(tmp_path / "o"),
            vars={"title": "T", "author": "A", "venue": "V", "bibstyle": "b"},
            index_path=template_lib["index_path"],
        )
        assert "error" not in result
        assert result["template"] == "my-paper"