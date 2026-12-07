"""D-024-1-verifier-code-quality 测试用例。

测试目标：skills/code/code_metrics.py（代码质量指标分析器）

⚠⚠ **为什么它算「Verifier · Code Quality」**：
规格名是「verifier · code quality」= **评估代码质量的组件**。
仓库里唯一做这件事的就是 `code_metrics`：逐文件量出
行数 / 代码行 / 注释行 / 空行 / 函数数 / 类数 / **圈复杂度**。
⚠ 它是**度量器**（只报数、不给通过/不通过），⛔ 不是「判合格」的闸门
⇒ 这是**语义近似**，引用时要说清。

⚠⚠⚠ **本文件是 D2 十二个 per-spec 里「主覆盖完全没有」的两个之一**
（另一个是 D-033 的 `agents/bridge/channels.py`）：
`skills/tests/` 下**没有** `test_code_metrics.py`
⇒ 这里的每一条断言都是**真·新增覆盖**。

⚠⚠ **测到的一个真缺陷（已钉住当前行为，不是钉住「对」）**：
`_count_python_lines` 用「以 **三引号** 开头」来切换多行字符串状态
⇒ **单行 docstring（三引号包一句话、同行闭合）永远不关闭那个状态**
⇒ **该文件之后的所有行都被算成注释** ⇒ `code_lines` 变 0。
⚖ 对一个「代码质量工具」来说，这意味着**恰好在最常见的文件形态下报错数**。
⚗ 见 `test_one_line_docstring_swallows_the_rest_of_the_file`。

⚠⚠ **本文件里一律用「三引号」这三个字指代那个分隔符** ——
⛔ **在 docstring 里直接写三引号会让 docstring 提前结束** ⇒ SyntaxError。
⚠⚠ **这是本仓已记过的事故**（CLAUDE.md：「docstring 里写 `],\n` ⇒ `\\n` 被执行掉
⇒ docstring 提前结束」）⇒ **别在 docstring 里引用三引号本身**。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from skills.code.code_metrics import (
    FileMetrics,
    _analyze_file,
    _analyze_js_file,
    _analyze_python_file,
    _calculate_js_complexity,
    _calculate_python_complexity,
    _count_js_lines,
    _count_python_lines,
    register,
    run,
)

_HAS_CM = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


def _skip():
    pytest.skip("skills.code.code_metrics not available")


class TestFileMetrics:
    """FileMetrics 数据结构。"""

    def test_defaults(self):
        """默认全是 0（路径必填）。"""
        if not _HAS_CM:
            _skip()
        m = FileMetrics(path="a.py")
        assert m.path == "a.py"
        assert m.lines == 0
        assert m.code_lines == 0
        assert m.comment_lines == 0
        assert m.blank_lines == 0
        assert m.functions == 0
        assert m.classes == 0
        assert m.complexity == 0

    def test_to_dict_shape(self):
        """to_dict() 的键齐全。"""
        if not _HAS_CM:
            _skip()
        d = FileMetrics(path="a.py", lines=3, complexity=7).to_dict()
        for key in ("path", "lines", "code_lines", "comment_lines", "blank_lines",
                    "functions", "classes", "complexity"):
            assert key in d, f"to_dict() should have '{key}'"
        assert d["complexity"] == 7


class TestCountPythonLines:
    """_count_python_lines 的行分类。"""

    def test_empty_content(self):
        """⚠ 空串 ⇒ total=1（`"".split("\\n")` 是 `['']`），那一行算空行。"""
        if not _HAS_CM:
            _skip()
        got = _count_python_lines("")
        assert got["total"] == 1
        assert got["blank"] == 1
        assert got["code"] == 0
        assert got["comments"] == 0

    def test_code_and_blank(self):
        """代码行与空行分开数。"""
        if not _HAS_CM:
            _skip()
        got = _count_python_lines("x = 1\n\ny = 2\n")
        assert got["total"] == 4          # 末尾那个换行切出空串
        assert got["code"] == 2
        assert got["blank"] == 2
        assert got["comments"] == 0

    def test_hash_comments(self):
        """`#` 开头的行算注释。"""
        if not _HAS_CM:
            _skip()
        got = _count_python_lines("# note\nx = 1\n")
        assert got["comments"] == 1
        assert got["code"] == 1

    def test_multiline_docstring_is_comments(self):
        """⚠ 多行 docstring 的**每一行**都算注释（含收尾那行）。"""
        if not _HAS_CM:
            _skip()
        got = _count_python_lines('"""head\nbody\n"""\nx = 1\n')
        assert got["comments"] == 3
        assert got["code"] == 1

    def test_one_line_docstring_swallows_the_rest_of_the_file(self):
        """🔴🔴 **单行 docstring 会把后面所有行都算成注释**（真缺陷，当前行为）。

        ⚠ 机制：状态是靠「**以三引号开头**」切换的
        ⇒ 一行内写完的三引号 docstring **开启了**多行状态却**永不关闭**
        ⇒ 之后的 `x = 1` 被算成注释 ⇒ **`code_lines` 变 0**。

        ⚖ 后果：一个「代码质量工具」在**最常见的文件形态**下报出 0 行代码。
        ⚗ 本条**钉住当前行为**（不是钉住「对」）：
        将来若修好（识别同行闭合），**这条会红** ⇒ 那正是要改的时候。
        """
        if not _HAS_CM:
            _skip()
        got = _count_python_lines('"""一句话。"""\nx = 1\ny = 2\n')
        assert got["code"] == 0, (
            "current behavior: a one-line docstring leaves the multiline "
            "state open, so every following line counts as a comment"
        )
        assert got["comments"] == 3


class TestPythonComplexity:
    """_calculate_python_complexity 的圈复杂度。"""

    def test_empty_is_one(self):
        """空内容 ⇒ 1（基线）。"""
        if not _HAS_CM:
            _skip()
        assert _calculate_python_complexity("") == 1

    def test_if_adds_one(self):
        """一个 if ⇒ +1。"""
        if not _HAS_CM:
            _skip()
        assert _calculate_python_complexity("if a:\n    pass\n") == 2

    def test_boolean_operators_count(self):
        """⚠ `and` / `or` **也算**分支点（⇒ 复杂度比传统圈复杂度高）。"""
        if not _HAS_CM:
            _skip()
        got = _calculate_python_complexity("def f():\n    if a and b:\n        pass\n")
        assert got == 3      # 1 + if + and

    def test_with_and_except_count(self):
        """`with` / `except` 也计入。"""
        if not _HAS_CM:
            _skip()
        got = _calculate_python_complexity("try:\n    pass\nexcept E:\n    pass\n")
        assert got == 2      # 1 + except

    def test_words_in_strings_are_counted(self):
        """⚠ 这是**裸正则**扫全文 ⇒ 字符串里的 'if' 也会被算进去。"""
        if not _HAS_CM:
            _skip()
        assert _calculate_python_complexity("s = 'if'") == 2


class TestAnalyzePythonFile:
    """_analyze_python_file 的 AST 统计。"""

    def test_functions_and_classes(self, tmp_path):
        """函数与类按 AST 统计。"""
        if not _HAS_CM:
            _skip()
        p = tmp_path / "m.py"
        p.write_text(
            "class A:\n    def m(self):\n        pass\n\ndef top():\n    pass\n",
            encoding="utf-8",
        )
        m = _analyze_python_file(p)
        assert m.functions == 2
        assert m.classes == 1
        assert m.path == str(p)

    def test_async_function_is_not_counted(self, tmp_path):
        """⚠⚠ **`async def` 不算函数**（AST 里是 `AsyncFunctionDef`，不是 `FunctionDef`）。

        ⚖ 后果：一个全 async 的项目会报 `functions: 0`。
        ⚗ 本条钉住当前行为。
        """
        if not _HAS_CM:
            _skip()
        p = tmp_path / "a.py"
        p.write_text("async def go():\n    pass\n", encoding="utf-8")
        assert _analyze_python_file(p).functions == 0

    def test_syntax_error_does_not_raise(self, tmp_path):
        """⚠ 语法错 ⇒ **不抛异常**，只是函数/类数为 0（行数照常统计）。"""
        if not _HAS_CM:
            _skip()
        p = tmp_path / "bad.py"
        p.write_text("def broken(:\n    pass\n", encoding="utf-8")
        m = _analyze_python_file(p)
        assert m.functions == 0
        assert m.classes == 0
        assert m.lines > 0


class TestJsMetrics:
    """JS/TS 的行统计与复杂度。"""

    def test_line_comments(self):
        """`//` 算注释。"""
        if not _HAS_CM:
            _skip()
        got = _count_js_lines("// c\nconst a = 1;\n")
        assert got["comments"] == 1
        assert got["code"] == 1

    def test_block_comments(self):
        """`/* ... */` 整块算注释。"""
        if not _HAS_CM:
            _skip()
        got = _count_js_lines("/*\na\nb\n*/\nconst c = 1;\n")
        assert got["comments"] == 4
        assert got["code"] == 1

    def test_complexity_counts_js_operators(self):
        """`??` / `&&` / `||` 都计入复杂度。"""
        if not _HAS_CM:
            _skip()
        assert _calculate_js_complexity("a ?? b") == 2
        assert _calculate_js_complexity("a && b") == 2
        assert _calculate_js_complexity("a || b") == 2

    def test_arrow_functions_counted(self, tmp_path):
        """⚠ `const f = () => {}` 这种箭头函数**也算函数**（靠正则认）。"""
        if not _HAS_CM:
            _skip()
        p = tmp_path / "a.js"
        p.write_text("function a() {}\nconst b = () => {};\nclass C {}\n", encoding="utf-8")
        m = _analyze_js_file(p)
        assert m.functions == 2
        assert m.classes == 1


class TestAnalyzeFile:
    """_analyze_file 的按扩展名分派。"""

    def test_python_suffix(self, tmp_path):
        """.py ⇒ Python 分析。"""
        if not _HAS_CM:
            _skip()
        p = tmp_path / "x.py"
        p.write_text("def f():\n    pass\n", encoding="utf-8")
        assert _analyze_file(p).functions == 1

    def test_unknown_suffix_is_plain_text(self, tmp_path):
        """⚠ 未知扩展名 ⇒ **纯文本处理**：不数函数/类，复杂度恒 0，注释恒 0。"""
        if not _HAS_CM:
            _skip()
        p = tmp_path / "x.txt"
        p.write_text("hello\n\nworld\n", encoding="utf-8")
        m = _analyze_file(p)
        assert m.functions == 0
        assert m.classes == 0
        assert m.complexity == 0
        assert m.comment_lines == 0
        assert m.code_lines == 2


class TestRun:
    """run() 的入口行为。"""

    def test_missing_target_returns_error(self):
        """⚠ 目标不存在 ⇒ 返回错误 dict（**不抛异常**）。"""
        if not _HAS_CM:
            _skip()
        out = run(target="/definitely/not/here/xyz")
        assert out["success"] is False
        assert "error" in out

    def test_single_file_target(self, tmp_path):
        """目标是文件 ⇒ 只分析那一个文件。"""
        if not _HAS_CM:
            _skip()
        p = tmp_path / "only.py"
        p.write_text("x = 1\n", encoding="utf-8")
        out = run(target=str(p))
        assert out["success"] is True
        assert out["summary"]["file_count"] == 1
        assert len(out["files"]) == 1

    def test_directory_scan_and_summary(self, tmp_path):
        """目录 ⇒ 递归扫描并汇总。"""
        if not _HAS_CM:
            _skip()
        (tmp_path / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "b.py").write_text("class B:\n    pass\n", encoding="utf-8")
        out = run(target=str(tmp_path))
        assert out["summary"]["file_count"] == 2
        assert out["summary"]["functions"] == 1
        assert out["summary"]["classes"] == 1
        assert out["summary"]["total_lines"] > 0

    def test_extensions_filter(self, tmp_path):
        """extensions 只保留列出的扩展名。"""
        if not _HAS_CM:
            _skip()
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "b.js").write_text("const a = 1;\n", encoding="utf-8")
        out = run(target=str(tmp_path), extensions=[".py"])
        assert out["summary"]["file_count"] == 1

    def test_non_recursive_skips_subdirs(self, tmp_path):
        """recursive=False ⇒ 只看顶层。"""
        if not _HAS_CM:
            _skip()
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "b.py").write_text("y = 2\n", encoding="utf-8")
        out = run(target=str(tmp_path), recursive=False, extensions=[".py"])
        assert out["summary"]["file_count"] == 1

    def test_exclude_by_directory_name(self, tmp_path):
        """⚠ 排除是**按路径分段精确匹配**（`ex in f.parts`）。"""
        if not _HAS_CM:
            _skip()
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "skipme").mkdir()
        (tmp_path / "skipme" / "b.py").write_text("y = 2\n", encoding="utf-8")
        out = run(target=str(tmp_path), extensions=[".py"], exclude=["skipme"])
        assert out["summary"]["file_count"] == 1

    def test_exclude_is_exact_part_not_substring(self, tmp_path):
        """⚠⚠ 排除名必须是**完整的一段**（`ex in f.parts`）⇒ 排 "cache" **排不掉** ".cache"。

        ⚖ 默认排除表里写的是 **".cache"**（带点）⇒ 与目录名 ".cache" 同名
        ⇒ 排得掉；但若有人写 "cache" ⇒ **排不掉**。
        ⚗ 本条钉住「按分段精确匹配」这条语义。
        """
        if not _HAS_CM:
            _skip()
        (tmp_path / ".cache").mkdir()
        (tmp_path / ".cache" / "a.py").write_text("x = 1\n", encoding="utf-8")
        out = run(target=str(tmp_path), extensions=[".py"], exclude=["cache"])
        assert out["summary"]["file_count"] == 1, (
            "'cache' must not exclude the '.cache' directory: "
            "exclusion matches whole path parts, not substrings"
        )

    def test_default_exclude_skips_dot_cache(self, tmp_path):
        """✅ 默认排除表含 ".cache" ⇒ `.cache/` 下的文件**不计入**。"""
        if not _HAS_CM:
            _skip()
        (tmp_path / ".cache").mkdir()
        (tmp_path / ".cache" / "junk.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "real.py").write_text("y = 2\n", encoding="utf-8")
        out = run(target=str(tmp_path), extensions=[".py"])
        assert out["summary"]["file_count"] == 1

    def test_empty_dir_summary(self, tmp_path):
        """空目录 ⇒ file_count 0，avg_complexity 0（**不是除零**）。"""
        if not _HAS_CM:
            _skip()
        out = run(target=str(tmp_path))
        assert out["success"] is True
        assert out["summary"]["file_count"] == 0
        assert out["summary"]["avg_complexity"] == 0

    def test_avg_complexity_is_rounded(self, tmp_path):
        """avg_complexity 保留两位小数。"""
        if not _HAS_CM:
            _skip()
        (tmp_path / "a.py").write_text("if a:\n    pass\n", encoding="utf-8")
        (tmp_path / "b.py").write_text("x = 1\n", encoding="utf-8")
        out = run(target=str(tmp_path), extensions=[".py"])
        avg = out["summary"]["avg_complexity"]
        assert isinstance(avg, float)
        assert avg == round(avg, 2)

    def test_files_are_sorted(self, tmp_path):
        """文件列表按路径排序（可复现的输出顺序）。"""
        if not _HAS_CM:
            _skip()
        for name in ("c.py", "a.py", "b.py"):
            (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
        out = run(target=str(tmp_path), extensions=[".py"])
        paths = [f["path"] for f in out["files"]]
        assert paths == sorted(paths)


class TestRegister:
    """register() 的 skill 契约。"""

    def test_register_shape(self):
        """返回 name / version / run。"""
        if not _HAS_CM:
            _skip()
        reg = register()
        assert reg["name"] == "code_metrics"
        assert reg["version"]
        assert callable(reg["run"])
