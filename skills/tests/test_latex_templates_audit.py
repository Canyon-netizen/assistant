r"""latex_templates 模板库审计测试（B-014 修复轮）。

背景：``skills/templates/index.yaml`` 声明了 6 个 LaTeX 模板，但模板目录一度全部缺失，
导致 ``load_index`` 给每个条目打上 ``_invalid``、``find_templates`` 全部过滤掉，
``dispatch("latex_templates", {"action": "list"})`` 只返回 ``{"count": 0}``——
对外表现是「模板库是空的」，而不是「索引声明了 6 个但目录丢了」。

本文件覆盖三件事：
1. 索引声明的 6 个模板目录和文件真实存在（防止再次静默丢失）
2. 模板骨架里的占位符与 index.yaml 声明的 variables 完全一致（不多不少）
3. ``list_templates`` 能区分索引不可用 / 空索引 / 全无效 / 部分无效 四种状态

注意：本文件只做静态与文本层断言，不依赖本机是否装了 LaTeX。
真实编译验证是人工步骤（见提交说明），因为 CI 环境通常没有 TeX Live。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from skills.research.latex_templates import (
    list_templates,
    load_index,
    render_template,
    PLACEHOLDER_RE,
    SKILL_DIR,
)

TEMPLATES_DIR = SKILL_DIR / "templates"
INDEX_PATH = TEMPLATES_DIR / "index.yaml"


def _index() -> dict:
    return yaml.safe_load(INDEX_PATH.read_text(encoding="utf-8"))


def _strip_tex_comments(src: str) -> str:
    """去掉 LaTeX 注释行内容，只留真正会被排版的文本。

    为什么必须剥：TeX 把 ``%`` 到行尾整段丢弃，所以注释里写什么都不影响编译。
    模板里保留中文注释是有意为之（`% 本模板正文为纯英文，注释是中文的`），
    断言 pdflatex 模板"不含中文"时若不剥注释就会误判。
    同理，被注释掉的 ``\\bibliography{refs}`` 也不该被当成"声明了参考文献"。
    """
    out = []
    for line in src.splitlines():
        # 跳过转义百分号 \% 的那一段，避免把它后面的内容误删
        cut = len(line)
        i = 0
        while True:
            j = line.find("%", i)
            if j < 0:
                break
            if j > 0 and line[j - 1] == "\\":
                i = j + 1
                continue
            cut = j
            break
        out.append(line[:cut])
    return "\n".join(out)


def _tpls() -> list:
    return _index()["templates"]


# ─── 1. 目录与文件真实存在 ───────────────────────────────────────────────────


class TestTemplateFilesExist:
    """index.yaml 声明的每个模板目录/文件都必须真实存在。"""

    def test_index_declares_six_templates(self):
        names = [t["name"] for t in _tpls()]
        assert len(names) == 6
        assert set(names) == {
            "article-basic", "ieee-conference", "neurips",
            "tech-report", "resume", "beamer-slides",
        }

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_template_dir_exists(self, tpl):
        assert (TEMPLATES_DIR / tpl["path"]).is_dir(), (
            f"模板目录缺失: {tpl['path']}"
        )

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_entry_and_declared_files_exist(self, tpl):
        d = TEMPLATES_DIR / tpl["path"]
        assert (d / tpl["entry"]).is_file(), f"入口文件缺失: {tpl['entry']}"
        for f in tpl.get("files", []):
            assert (d / f).is_file(), f"声明的文件缺失: {f}"

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_load_index_marks_nothing_invalid(self, tpl):
        """回归防线：任何 _invalid 都会让模板对用户不可见。"""
        data = load_index()
        assert "error" not in data
        bad = [t["name"] for t in data["templates"] if "_invalid" in t]
        assert bad == [], f"以下模板被判为无效: {bad}"


# ─── 2. 占位符与 variables 严格一致 ──────────────────────────────────────────


class TestPlaceholdersMatchVariables:
    """模板正文里的占位符集合必须与 index.yaml 的 variables 完全一致。"""

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_no_extra_or_missing_placeholders(self, tpl):
        d = TEMPLATES_DIR / tpl["path"]
        declared = set(tpl["variables"])

        found: set[str] = set()
        for f in sorted(d.rglob("*")):
            if f.is_file() and f.suffix.lower() in {".tex", ".bib"}:
                text = f.read_text(encoding="utf-8")
                found |= set(PLACEHOLDER_RE.findall(text))

        assert found == declared, (
            f"{tpl['name']} 占位符与 variables 不一致 | "
            f"多出: {sorted(found - declared)} | "
            f"缺失: {sorted(declared - found)}"
        )

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_bib_files_have_no_placeholder_collision(self, tpl):
        r"""refs.bib 里不能出现裸的 ``{{``。

        BibTeX 保护大小写惯用双花括号，但它和本库 ``{{var}}`` 占位符语法冲突：
        渲染后双花括号会原样残留，破坏 .bib。这是实测踩到的坑。
        """
        d = TEMPLATES_DIR / tpl["path"]
        for bib in d.rglob("*.bib"):
            text = bib.read_text(encoding="utf-8")
            assert "{{" not in text, (
                f"{bib.relative_to(TEMPLATES_DIR)} 含有裸的 '{{{{'，"
                f"请改用单花括号分组或直接去掉大小写保护"
            )

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_uses_declared_engine_families(self, tpl):
        """xelatex 模板面向中文应用 ctex 类；pdflatex 模板正文应为 ASCII。"""
        d = TEMPLATES_DIR / tpl["path"]
        main = (d / tpl["entry"]).read_text(encoding="utf-8")
        body = _strip_tex_comments(main)
        if tpl["engine"] == "xelatex":
            assert re.search(r"\\documentclass.*ctex(art|rep|beamer)", main), (
                f"{tpl['name']} 是 xelatex 模板，documentclass 应使用 ctex 系"
            )
        else:
            assert not re.search(r"[\u4e00-\u9fff]", body), (
                f"{tpl['name']} 用 pdflatex 编译，正文不应含中文"
            )


# ─── 3. list_templates 的四种状态 ────────────────────────────────────────────


class TestListTemplatesStates:
    """空态必须如实区分，不能一律报 count=0。"""

    def test_all_valid_status_ok(self):
        res = list_templates()
        assert res["count"] == 6
        assert res["status"] == "ok"
        assert res["invalid"] == []
        assert "error" not in res
        assert "warning" not in res
        # 既有契约：count 恒等于 templates 长度
        assert res["count"] == len(res["templates"])

    def test_kind_filter_still_works(self):
        res = list_templates(kind="paper")
        assert res["count"] == 3
        assert all(t["kind"] == "paper" for t in res["templates"])

    def test_missing_index_reports_error(self):
        res = list_templates(index_path="/nonexistent/index.yaml")
        assert res["status"] == "index_unavailable"
        assert "error" in res
        assert res["count"] == 0

    def test_partial_invalid_lists_reasons(self, tmp_path):
        """部分无效：既报可用数量，也列出每个失效原因，且不置 error。"""
        idx = tmp_path / "index.yaml"
        idx.write_text(
            "templates:\n"
            "  - name: ok-one\n"
            "    kind: paper\n"
            "    path: ok-one\n"
            "    engine: xelatex\n"
            "    variables: [title]\n"
            "  - name: gone\n"
            "    kind: paper\n"
            "    path: gone\n"
            "    engine: xelatex\n"
            "    variables: [title]\n",
            encoding="utf-8",
        )
        (tmp_path / "ok-one").mkdir()

        res = list_templates(index_path=str(idx))
        assert res["status"] == "partial_invalid"
        assert res["count"] == 1
        assert res["declared_count"] == 2
        assert "error" not in res
        assert "gone" in res["warning"]
        assert [i["name"] for i in res["invalid"]] == ["gone"]
        assert "模板目录不存在" in res["invalid"][0]["reason"]

    def test_all_invalid_reports_error(self, tmp_path):
        """全部无效：置 error，避免用户以为模板库本来就是空的。"""
        idx = tmp_path / "index.yaml"
        idx.write_text(
            "templates:\n"
            "  - name: ghost\n"
            "    kind: paper\n"
            "    path: ghost\n"
            "    engine: xelatex\n"
            "    variables: [title]\n",
            encoding="utf-8",
        )
        res = list_templates(index_path=str(idx))
        assert res["status"] == "all_invalid"
        assert res["count"] == 0
        assert "error" in res
        assert "ghost" in res["error"]

    def test_empty_index_distinguished(self, tmp_path):
        """索引可读但没声明模板，与目录丢失是两回事。"""
        idx = tmp_path / "index.yaml"
        idx.write_text("templates: []\n", encoding="utf-8")
        res = list_templates(index_path=str(idx))
        assert res["status"] == "empty_index"
        assert res["count"] == 0
        assert "error" not in res


# ─── 4. render：全量变量渲染后不留占位符 ─────────────────────────────────────


ALL_VARS = {
    "article-basic": {
        "title": "低资源场景下的跨模态检索", "author": "张三",
        "affiliation": "某某大学 计算机学院", "email": "zs@example.edu",
        "abstract": "本文研究低资源场景下的跨模态检索。", "keywords": "检索; 自监督",
    },
    "ieee-conference": {
        "title": "Efficient Retrieval", "author": "San Zhang",
        "affiliation": "X University", "email": "sz@example.edu",
        "abstract": "We study cross-modal retrieval.", "keywords": "retrieval",
    },
    "neurips": {
        "title": "On Generalization", "author": "San Zhang",
        "affiliation": "X University", "abstract": "We analyze generalization.",
    },
    "tech-report": {
        "title": "消融记录", "author": "李四", "date": "2026-09-30",
        "summary": "本文档记录消融实验。",
    },
    "resume": {
        "name": "王五", "email": "ww@example.edu", "phone": "13800000000",
        "github": "wangwu", "summary": "计算机视觉方向博士生。",
    },
    "beamer-slides": {
        "title": "进展与挑战", "author": "赵六", "institute": "某某大学",
        "date": "2026年9月30日",
    },
}


class TestRenderNoLeftover:
    """全量变量渲染后，任何输出文件都不得再含 ``{{``。"""

    @pytest.mark.parametrize("name,vars_", sorted(ALL_VARS.items()))
    def test_render_is_clean(self, name, vars_, tmp_path):
        out = tmp_path / name
        res = render_template(name, str(out), variables=vars_)
        assert "error" not in res
        assert res["missing_variables"] == []

        for f in out.rglob("*"):
            if f.is_file():
                text = f.read_text(encoding="utf-8")
                assert "{{" not in text, (
                    f"{f.relative_to(out)} 渲染后仍有未替换的占位符"
                )

    def test_missing_vars_are_preserved_not_blanked(self, tmp_path):
        """少传变量时保留占位符 + 回报缺失名，而不是替换成空串。"""
        out = tmp_path / "partial"
        res = render_template(
            "neurips", str(out), variables={"title": "T"},
        )
        assert "error" not in res
        assert set(res["missing_variables"]) == {"author", "affiliation", "abstract"}
        main = (out / "main.tex").read_text(encoding="utf-8")
        assert "{{author}}" in main
        assert "\\title{ T }" in main or "T" in main


# ─── 5. 静态自洽性：documentclass / 引用文件 ──────────────────────────────────


class TestStaticSelfConsistency:
    """不依赖 LaTeX 安装的自洽性检查。"""

    def _main(self, tpl: dict) -> str:
        return (TEMPLATES_DIR / tpl["path"] / tpl["entry"]).read_text(encoding="utf-8")

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_has_documentclass_and_begin_end_document(self, tpl):
        main = self._main(tpl)
        assert "\\documentclass" in main
        assert "\\begin{document}" in main
        assert "\\end{document}" in main

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_latex_environments_balanced(self, tpl):
        r"""\begin{...} / \end{...} 必须配对。

        这是真实编译才发现的 bug：beamer-slides 曾经写成
        ``\begin{frame{标题}``（少一个右花括号），正则扫不出来、
        xelatex 报 "Paragraph ended before \begin was complete"。
        """
        main = self._main(tpl)
        stack: list[str] = []
        for lineno, line in enumerate(main.splitlines(), 1):
            code = line.split("%")[0]  # 注释里的 begin/end 不参与排版
            for m in re.finditer(r"\\(begin|end)\{([^}]*)\}", code):
                kind, env = m.group(1), m.group(2)
                if kind == "begin":
                    stack.append(f"{env} (line {lineno})")
                else:
                    assert stack, f"{tpl['name']}:{lineno} 出现多余的 \\end{{{env}}}"
                    top = stack.pop()
                    assert top.startswith(f"{env} "), (
                        f"{tpl['name']}:{lineno} \\end{{{env}}} 与未闭合的 "
                        f"\\begin{{{top}}} 不匹配"
                    )
        assert not stack, f"{tpl['name']} 存在未闭合环境: {stack}"

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_cited_keys_exist_in_bib(self, tpl):
        r"""正文 \cite 的每个 key 都必须能在 .bib 里找到。

        悬空 key 会让参考文献静默丢失（bibtex 不报错，只是不渲染该条）。
        """
        d = TEMPLATES_DIR / tpl["path"]
        main = self._main(tpl)
        keys = set()
        for m in re.findall(r"\\cite\{([^}]+)\}", main):
            keys |= {k.strip() for k in m.split(",")}
        if not keys:
            return
        bib = "\n".join(
            f.read_text(encoding="utf-8") for f in sorted(d.rglob("*.bib"))
        )
        declared = set(re.findall(r"@\w+\{\s*([^,\s]+)\s*,", bib))
        assert keys <= declared, (
            f"{tpl['name']} 正文引用了 .bib 中不存在的 key: {sorted(keys - declared)}"
        )

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_bib_present_implies_real_citation(self, tpl):
        r"""带 refs.bib 就必须有真实（非注释）的 \cite。

        只有 .bib 却没有 \citation 时，bibtex 会以退出码 2 失败并报
        "I found no \citation commands"，参考文献区为空。
        """
        d = TEMPLATES_DIR / tpl["path"]
        if not list(d.rglob("*.bib")):
            return
        main = self._main(tpl)
        code_only = "\n".join(l.split("%")[0] for l in main.splitlines())
        assert re.search(r"\\cite\{[^}]+\}", code_only), (
            f"{tpl['name']} 带了 .bib 但正文没有真实 \\cite，"
            f"bibtex 会报 no \\citation commands"
        )

    @pytest.mark.parametrize("tpl", _tpls(), ids=lambda t: t["name"])
    def test_bibliography_references_existing_bib(self, tpl):
        """声明了 refs.bib 就必须有 \\bibliography 引用，反之亦然。"""
        d = TEMPLATES_DIR / tpl["path"]
        main = self._main(tpl)
        has_bib_cmd = bool(re.search(r"\\bibliography\{([^}]+)\}",
                                     _strip_tex_comments(main)))
        has_bib_file = bool(list(d.rglob("*.bib")))
        assert has_bib_cmd == has_bib_file, (
            f"{tpl['name']}}}: \\bibliography 存在={has_bib_cmd}，"
            f".bib 文件存在={has_bib_file}，两者应一致"
        )
        for m in re.findall(r"\\bibliography\{([^}]+)\}",
                            _strip_tex_comments(main)):
            for name in m.split(","):
                assert (d / f"{name.strip()}.bib").is_file(), (
                    f"{tpl['name']} 引用了不存在的 {name.strip()}.bib"
                )

    def test_paper_templates_have_core_sections(self):
        """论文类模板要有 Abstract/Intro/Related/Method/Experiments/Conclusion。"""
        for name in ("article-basic", "ieee-conference", "neurips"):
            tpl = next(t for t in _tpls() if t["name"] == name)
            main = self._main(tpl)
            for kw in ("Introduction", "Related Work", "Method",
                       "Experiments", "Conclusion"):
                assert f"\\section{{{kw}}}" in main, f"{name} 缺少 section: {kw}"
            assert "\\begin{abstract}" in main

    def test_slides_template_has_outline(self):
        tpl = next(t for t in _tpls() if t["name"] == "beamer-slides")
        main = self._main(tpl)
        assert "\\begin{frame}" in main
        assert "\\tableofcontents" in main
        assert "ctexbeamer" in main

    def test_resume_has_sections(self):
        tpl = next(t for t in _tpls() if t["name"] == "resume")
        main = self._main(tpl)
        for kw in ("教育背景", "研究经历"):
            assert f"\\section{{{kw}}}" in main
