"""约定 3（模块级 run()、无 register()）skill 的实跑回归测试。

背景：router_registry 修好 scan() 之后，这 23 个 skill 第一次真正进了注册表。
本文件锁住的不是"函数能调用"，而是本轮实跑审计中真实踩到的几类缺陷：

1. 静默失败      —— 返回成功形状但内容是空的（空矩阵 / 0 曲线图 / converged=True）
2. 契约不匹配    —— 读的字段上游根本不产出（experiment_compare 读 header/rows）
3. 裸异常        —— 缺依赖、奇点、未收敛时抛库内部异常而不是说清原因
4. 参数形态      —— 只吃 dict，LLM 极容易生成的 list 直接 AttributeError

每个用例都对应一个已复现过的真实失败，不是"覆盖率测试"。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ALL_22 = [
    "arxiv_daily", "benchmark_runner", "code_reproduce", "experiment_compare",
    "experiment_viz", "github_search", "hf_dataset_loader", "hf_hub_search",
    "latex_compile", "latex_render", "matrix_calc", "numeric_integrate",
    "numpy_advanced", "ode_solve", "probability_calc", "python_sandbox",
    "report_generator", "scipy_optimize", "statsmodels_analysis",
    "sympy_calculus", "sympy_solve", "unit_convert",
]


def _mod(name: str):
    from tests.skill_discovery import import_skill_module
    return import_skill_module(name)


# ─────────────────────────── 0. 约定 3 全体可调用 ───────────────────────────


@pytest.mark.parametrize("name", ALL_22)
def test_run_style_skill_exposes_callable_run(name):
    """约定 3 的定义：没有 register()，但必须有模块级 run()。"""
    mod = _mod(name)
    assert callable(getattr(mod, "run", None)), f"{name} 缺少模块级 run()"
    assert not callable(getattr(mod, "register", None)), (
        f"{name} 已有 register()，不该再被当约定 3 审计"
    )


# ─────────────────────────── 1. sympy: `^` 当乘方 ───────────────────────────


class TestSympyCaret:
    """`^` 在 Python 里是异或。LLM 和用户都极容易写 x^2，不能因此崩。"""

    @pytest.mark.parametrize("expr,expected", [
        ("x^2", "2*x"),
        ("x^3 + 2*x", "3*x**2 + 2"),
        ("x**2", "2*x"),          # 标准写法不能被改坏
    ])
    def test_calculus_diff_accepts_caret(self, expr, expected):
        m = _mod("sympy_calculus")
        assert m.run(expression=expr, operation="diff")["result"] == expected

    @pytest.mark.parametrize("expr", ["sin(x)^2", "e^(x^2)", "1/(x^2+1)"])
    def test_calculus_nested_caret_parses(self, expr):
        """嵌套 ^（sin(x)^2 / e^(x^2)）是 convert_xor 相对 str.replace 的关键优势。"""
        m = _mod("sympy_calculus")
        assert m.run(expression=expr, operation="diff")["is_exact"] is True

    def test_solve_accepts_caret(self):
        m = _mod("sympy_solve")
        r = m.run(equation="x^2-4", variables=["x"])
        assert r["count"] == 2
        # 解以 sympy Tuple 的字符串形式给出：'(-2,)'（末尾逗号是元组写法）
        assert sorted(s.strip("()").rstrip(",") for s in r["solutions"]) == ["-2", "2"]

    def test_caret_does_not_corrupt_string_literals(self):
        """token 级 convert_xor 不动字符串；朴素的 str.replace("^","**") 会。"""
        from skills.math.sympy_solve import _parse
        import sympy as sp

        x = sp.Symbol("x", real=True)
        assert str(_parse("'a^b'", {"x": x})) == "a^b"

    def test_numeric_flag_returns_floats(self):
        """numeric=True 之前把 sp.N 套在 tuple/dict 上 → AttributeError。"""
        m = _mod("sympy_solve")
        single = m.run(equation="x^2 - 2", numeric=True)
        assert single["count"] == 2
        assert "1.4142136" in " ".join(single["solutions"])
        multi = m.run(equation="2*x + 3*y - 7, x - y",
                      variables=["x", "y"], numeric=True)
        assert multi["count"] == 1
        assert multi["solutions"][0]["x"].startswith("1.4")


# ─────────────────────────── 2. ode_solve 静默算错 ──────────────────────────


class TestOdeSolve:
    """回归：__D1__ → D1 改名后没登记回 local，导致 ode_order 恒为 0，
    dsolve 返回 `y(x) = -D1/2` 这种一眼假的答案，且 verified 还报 True。"""

    @pytest.mark.parametrize("eq,order,expected", [
        ("dy/dx = -2*y", 1, "C1*exp(-2*x)"),
        ("y' = y", 1, "C1*exp(x)"),
        ("y' = y + x", 1, "C1*exp(x) - x - 1"),
        ("y'' = -y", 2, "C1*sin(x) + C2*cos(x)"),
    ])
    def test_symbolic_solution_is_mathematically_correct(self, eq, order, expected):
        m = _mod("ode_solve")
        r = m.run(equation=eq)
        assert r["order"] == order, f"{eq} 阶数判错：{r}"
        assert expected in r["solution"]

    def test_higher_order_is_verified(self):
        """单次 simplify 对高阶方程化不干净，会误报 verified=False。"""
        m = _mod("ode_solve")
        assert m.run(equation="y'' - 2*y' + y = 0")["verified"] is True

    def test_numeric_mode_does_not_require_equation(self):
        """numeric 模式走 system，equation 之前是必填 → 只给 system 直接 TypeError。"""
        m = _mod("ode_solve")
        r = m.run(mode="numeric", system={"y": "-2*y"},
                  t_span=[0, 1], y0=[1.0], samples=5)
        assert r["success"] is True
        assert r["y"][0][-1] == pytest.approx(0.135335, abs=1e-4)

    def test_missing_equation_degrades(self):
        m = _mod("ode_solve")
        r = m.run()
        assert r["solution"] is None and "error" in r


# ─────────────────────────── 3. matrix_calc multiply ───────────────────────


class TestMatrixCalc:
    def test_multiply_is_matmul_alias(self):
        m = _mod("matrix_calc")
        a, b = [[1, 2], [3, 4]], [[5, 6], [7, 8]]
        assert m.run(operation="multiply", a=a, b=b)["result"] == \
               m.run(operation="matmul", a=a, b=b)["result"] == [[19.0, 22.0], [43.0, 50.0]]

    def test_multiply_does_not_collide_with_scalar_mul(self):
        """multiply 是 AB；标量乘矩阵由 scalar_mul 管，两者语义不能混。"""
        m = _mod("matrix_calc")
        assert m.run(operation="scalar_mul", a=[[1, 2]], scalar=3)["result"] == [[3.0, 6.0]]

    def test_multiply_requires_b(self):
        m = _mod("matrix_calc")
        with pytest.raises(ValueError, match="requires matrix 'b'"):
            m.run(operation="multiply", a=[[1, 2]])

    def test_singular_matrix_reports_not_raises(self):
        m = _mod("matrix_calc")
        r = m.run(operation="inverse", a=[[1, 2], [2, 4]])
        assert r["is_invertible"] is False and r["result"] is None


# ─────────────────────────── 4. numeric_integrate 诚实降级 ─────────────────


class TestNumericIntegrate:
    def test_normal_case_still_converges(self):
        m = _mod("numeric_integrate")
        r = m.run(expression="x^2", lower="0", upper="3")
        assert r["value"] == pytest.approx(9.0) and r["converged"] is True

    def test_pole_returns_reason_not_ZeroDivisionError(self):
        """1/(x-1) 在 x=1 有奇点：之前裸抛 ZeroDivisionError。"""
        m = _mod("numeric_integrate")
        r = m.run(expression="1/(x-1)", lower="0", upper="2")
        assert r["converged"] is False
        assert "奇点" in r["error_message"] and r["value"] is None

    def test_divergent_integral_not_claimed_converged(self):
        """发散积分之前照样报 converged=True（只按绝对误差阈值判）。"""
        m = _mod("numeric_integrate")
        r = m.run(expression="1/x**2", lower="0", upper="1")
        assert r["converged"] is False

    def test_unknown_method_rejected_instead_of_silently_using_quad(self):
        """method='trapezoid' 之前照跑 quad 再回显 method='trapezoid'（谎报）。"""
        m = _mod("numeric_integrate")
        with pytest.raises(ValueError, match="unsupported method"):
            m.run(expression="x**2", method="trapezoid")


# ─────────────────────────── 5. scipy_optimize 入参形态 ─────────────────────


class TestScipyOptimize:
    @pytest.mark.parametrize("initial", [{"x": 0.0}, [0.0]])
    def test_initial_accepts_dict_or_list(self, initial):
        """yaml 契约是 dict，但 LLM 极容易按 variables 顺序给 list：
        之前 list 直接 AttributeError: 'list' object has no attribute 'get'。"""
        m = _mod("scipy_optimize")
        r = m.run(objective="x**2 + 3*x + 2", variables=["x"], initial=initial)
        assert r["success"] is True
        # 顺带钉住"真的收敛到最优点"：x^2+3x+2 的极小点是 x=-1.5
        assert r["optimum"]["x"] == pytest.approx(-1.5, abs=1e-6)
        assert r["value"] == pytest.approx(-0.25, abs=1e-6)

    def test_default_initial_is_one_per_variable(self):
        """initial 缺省沿用历史默认 1.0，不是 0。"""
        m = _mod("scipy_optimize")
        r = m.run(objective="x**2", variables=["x"])
        assert r["optimum"]["x"] == pytest.approx(0.0, abs=1e-6)

    def test_mismatched_list_length_is_explained(self):
        m = _mod("scipy_optimize")
        with pytest.raises(ValueError, match="entries but 2 variables"):
            m.run(objective="x**2", variables=["x", "y"], initial=[0.0])

    def test_two_variables_optimal_point(self):
        m = _mod("scipy_optimize")
        r = m.run(objective="(x-2)**2 + (y+1)**2", variables=["x", "y"], initial=[0.0, 0.0])
        assert r["optimum"]["x"] == pytest.approx(2.0, abs=1e-4)
        assert r["optimum"]["y"] == pytest.approx(-1.0, abs=1e-4)

    def test_list_bounds_align_with_variables(self):
        m = _mod("scipy_optimize")
        r = m.run(objective="x**2", variables=["x"], initial=[0.0], bounds=[2, 10])
        assert r["optimum"]["x"] == pytest.approx(2.0, abs=1e-4)

    def test_analytic_gradient_is_not_stubbornly_zero(self):
        """回归：sympify 没绑 locals，diff 恒为 0 → 解析梯度永远是 [0.]，
        SLSQP 拿零梯度在初值处就判定收敛，返回一个假的最优点。"""
        import numpy as np

        m = _mod("scipy_optimize")
        _, jac = m._compile("x**2 + 3*x + 2", ["x"])
        assert jac(np.array([0.0])) == pytest.approx([3.0])
        assert jac(np.array([1.0])) == pytest.approx([5.0])

    def test_maximize_finds_the_maximum(self):
        m = _mod("scipy_optimize")
        r = m.run(objective="-(x-2)**2", variables=["x"], initial={"x": 0.0}, maximize=True)
        assert r["optimum"]["x"] == pytest.approx(2.0, abs=1e-4)


# ─────────────────── 6. experiment_compare 上游契约不匹配 ──────────────────


class TestExperimentCompare:
    """pdf_parser 抽出的表带 `csv`/`markdown`，不带 header/rows。
    之前只读 header/rows → 真实 PDF 实测 table_count=1 但 matrix 恒为 {}。"""

    def test_reads_header_rows_when_present(self):
        m = _mod("experiment_compare")
        matrix = m.normalize_tables([{
            "paper": "p.pdf",
            "header": ["Method", "BLEU"],
            "rows": [["Ours", "32.4"], ["Base", "28.1"]],
        }])
        assert matrix["bleu"]["Ours"]["value"] == 32.4

    def test_reads_csv_emitted_by_pdf_parser(self):
        m = _mod("experiment_compare")
        matrix = m.normalize_tables([{
            "paper": "p.pdf",
            "csv": "Method,BLEU,Accuracy\r\nOurs,32.4,91.2\r\nBase,28.1,87.5\r\n",
        }])
        assert set(matrix) == {"bleu", "accuracy"}
        assert matrix["bleu"]["Ours"]["value"] == 32.4
        assert matrix["accuracy"]["Base"]["value"] == 87.5

    def test_reads_markdown_emitted_by_pdf_parser(self):
        m = _mod("experiment_compare")
        matrix = m.normalize_tables([{
            "paper": "p.pdf",
            "markdown": "| Method | BLEU |\n|---|---|\n| Ours | 32.4 |\n",
        }])
        assert matrix["bleu"]["Ours"]["value"] == 32.4

    def test_empty_result_is_loud(self):
        """抽到表但一个数值都没有：之前返回"成功" + 空表头，无法与真无数据区分。"""
        m = _mod("experiment_compare")
        r = m.run(papers=[str(Path(__file__).parent / "no_such_paper.pdf")])
        assert r["status"] == "no_comparable_tables"
        assert r["hint"] and r["errors"]


# ─────────────────── 7. experiment_viz / report_generator 静默 ────────────


class TestExperimentViz:
    def test_empty_data_does_not_silently_draw_blank_chart(self, tmp_path):
        """空 CSV 之前画出一张 0 曲线 PNG 并返回 series_count=0，看着像成功。"""
        m = _mod("experiment_viz")
        src = tmp_path / "empty.csv"
        src.write_text("")
        with pytest.raises(ValueError, match="没有任何数据行"):
            m.run(input=str(src), x="a", y="b", output=str(tmp_path / "o.png"))

    def test_header_only_does_not_silently_draw_blank_chart(self, tmp_path):
        m = _mod("experiment_viz")
        src = tmp_path / "hdr.csv"
        src.write_text("a,b\n")
        with pytest.raises(ValueError, match="没有任何数据行"):
            m.run(input=str(src), x="a", y="b", output=str(tmp_path / "o.png"))

    def test_real_data_still_renders(self, tmp_path):
        pytest.importorskip("matplotlib")
        m = _mod("experiment_viz")
        src = tmp_path / "d.csv"
        src.write_text("step,loss\n1,2.0\n2,1.0\n")
        out = tmp_path / "c.png"
        r = m.run(input=str(src), x="step", y="loss", output=str(out))
        assert r["points"] == 2 and out.exists()


class TestReportGenerator:
    def test_unrequested_format_is_reported(self, tmp_path):
        """formats=['pdf'] 之前被整个忽略，回 formats_written=['md'] 像是成功了。"""
        m = _mod("report_generator")
        runs = tmp_path / "runs"
        runs.mkdir()
        (runs / "metrics.json").write_text('{"acc": 0.9}')
        outline = m.run(action="outline", root=str(runs), output=str(tmp_path / "o.yaml"))
        assert outline["output"]

        r = m.run(action="render", outline=str(tmp_path / "o.yaml"),
                  output=str(tmp_path / "r.md"), formats=["pdf"])
        assert r["formats_written"] == ["md"]
        assert r["formats_requested"] == ["pdf"]
        assert any("pdf" in w for w in r["warnings"])

    def test_missing_section_marked_not_silently_dropped(self, tmp_path):
        """缺数据源的章节要标 missing，不能从骨架里悄悄删掉。

        ⚠ 夹具 2026-10-01 从"空目录"改成"有文件但都不是产物"的目录：
        run(action="outline") 现在把**空目录**判成调用方传错路径（顶层 error），
        拿空目录当夹具就测不到本用例要测的性质了。「有产物目录但缺章节」才是
        这条规则的适用场景 —— 断言一个字没动，scan_results 直接吃空目录的那条
        同性质用例在 skills/tests/test_report_outline.py 里仍然保留。
        """
        m = _mod("report_generator")
        runs = tmp_path / "runs"
        runs.mkdir()
        (runs / "log.txt").write_text("training log\n", encoding="utf-8")
        r = m.run(action="outline", root=str(runs))
        assert "error" not in r
        assert set(r["missing"]) == {"setup", "results", "figures"}


# ─────────────────── 8. latex_render 相对路径 / 宏支持 ────────────────────


class TestLatexRender:
    def test_relative_out_dir_works(self, tmp_path, monkeypatch):
        """dvipng 以 cwd=临时目录 解析 -o，相对路径写不进去 → cannot open output file。"""
        pytest.importorskip("matplotlib")
        m = _mod("latex_render")
        if not m._has_latex():
            pytest.skip("系统未装 latex/dvipng")
        monkeypatch.chdir(tmp_path)
        r = m.run(latex="E = mc^2", out_dir="cache", engine="latex")
        assert r.get("path") and (tmp_path / "cache").exists()

    def test_mathtext_display_true_does_not_raise(self, tmp_path):
        """display=True 之前注入 \\displaystyle，matplotlib mathtext 不认 → ParseFatalException。"""
        pytest.importorskip("matplotlib")
        m = _mod("latex_render")
        r = m.run(latex=r"\frac{a}{b}", engine="mathtext",
                  out_dir=str(tmp_path), display=True)
        assert r.get("engine") == "mathtext" and r.get("path")

    def test_bad_formula_degrades_to_error_dict(self, tmp_path):
        pytest.importorskip("matplotlib")
        m = _mod("latex_render")
        r = m.run(latex=r"\notacommand{", engine="mathtext", out_dir=str(tmp_path))
        assert r["path"] is None and "error" in r and "hint" in r

    def test_batch_isolates_failures(self, tmp_path):
        pytest.importorskip("matplotlib")
        m = _mod("latex_render")
        r = m.run(formulas=["a^2+b^2=c^2", r"\notacommand{", "x^3"],
                  out_dir=str(tmp_path))
        assert r["rendered"] == 2 and r["failed"] == 1


# ─────────────────── 9. 缺依赖时能 import 且说清怎么装 ────────────────────

_MISSING_DEP = [
    ("probability_calc", ["scipy"], {"distribution": "normal", "params": {"mu": 0, "sigma": 1},
                                     "operation": "cdf", "x": 1.0}),
    ("statsmodels_analysis", ["statsmodels", "pandas"], {"y": [1, 2, 3], "x": [1, 2, 3]}),
    ("matrix_calc", ["numpy"], {"operation": "det", "a": [[1, 2], [3, 4]]}),
    ("numpy_advanced", ["numpy"], {"operation": "det", "a": [[1, 2], [3, 4]]}),
    ("ode_solve", ["scipy"], {"equation": "y' = y"}),
    ("scipy_optimize", ["scipy"], {"objective": "x**2", "variables": ["x"]}),
    ("numeric_integrate", ["scipy"], {"expression": "x**2", "lower": "0", "upper": "1"}),
    ("sympy_calculus", ["sympy"], {"expression": "x**2"}),
    ("sympy_solve", ["sympy"], {"equation": "x**2-4"}),
]


@pytest.mark.parametrize("name,blocked,call", _MISSING_DEP,
                         ids=[c[0] for c in _MISSING_DEP])
def test_missing_dependency_degrades_with_install_hint(name, blocked, call):
    """在子进程里屏蔽依赖：模块必须还能 import，且错误里说清装什么。

    之前 matrix_calc / numpy_advanced / sympy_solve 在模块顶层就解引用
    np.add / np.linalg.det / standard_transformations，缺依赖时 import 阶段
    直接 NameError —— 整个 skill 静默注册不上，连降级提示都执行不到。
    """
    script = f"""
import builtins, json
real = builtins.__import__
BLOCKED = {blocked!r}
def fake(name, *a, **k):
    if any(name == b or name.startswith(b + ".") for b in BLOCKED):
        raise ImportError("blocked for test")
    return real(name, *a, **k)
builtins.__import__ = fake
try:
    from tests.skill_discovery import import_skill_module
    mod = import_skill_module({name!r})
except BaseException as exc:
    print(json.dumps({{"stage": "import", "error": f"{{type(exc).__name__}}: {{exc}}"}}))
    raise SystemExit(0)
try:
    r = mod.run(**{call!r})
    print(json.dumps({{"stage": "run", "error": (r.get("error") if isinstance(r, dict) else None)}}))
except BaseException as exc:
    print(json.dumps({{"stage": "run", "error": f"{{type(exc).__name__}}: {{exc}}"}}))
"""
    proc = subprocess.run([sys.executable, "-c", script],
                          capture_output=True, text=True, cwd=Path(__file__).parents[2])
    assert proc.returncode == 0, proc.stderr[-800:]
    payload = json.loads(proc.stdout.strip().splitlines()[-1])

    assert payload["stage"] == "run", (
        f"{name} 缺依赖时连 import 都过不去：{payload['error']}"
    )
    err = payload["error"]
    assert err, f"{name} 缺依赖时既没报错也没给降级说明：{payload}"
    assert "pip install" in err, f"{name} 的降级文案没说要装什么：{err!r}"


# ─────────────────── 10. 未被本轮改动波及的回归护栏 ───────────────────────


class TestRegressionGuards:
    """这些 skill 本轮没改，但审计时实跑过，钉住行为防止后续回退。"""

    def test_unit_convert(self):
        m = _mod("unit_convert")
        assert m.run(value=1, from_unit="km", to_unit="m")["value"] == 1000.0

    def test_unit_convert_rejects_incompatible_categories(self):
        m = _mod("unit_convert")
        with pytest.raises(ValueError, match="incompatible categories"):
            m.run(value=1, from_unit="m", to_unit="kg")

    def test_python_sandbox_blocks_unsafe(self):
        m = _mod("python_sandbox")
        r = m.run(code="import socket")
        assert r["success"] is False

    def test_latex_compile_requires_source_or_project(self):
        m = _mod("latex_compile")
        with pytest.raises(ValueError, match="need either source"):
            m.run()

    def test_benchmark_runner_validates_config(self, tmp_path):
        m = _mod("benchmark_runner")
        cfg = tmp_path / "b.yaml"
        cfg.write_text("name: x\nmodels: []\ntasks: []\nmetrics: []\n")
        r = m.run(config=str(cfg))
        assert r["valid"] is False and r["errors"]

    def test_code_reproduce_rejects_unknown_action(self):
        m = _mod("code_reproduce")
        r = m.run(action="nope")
        # valid_actions 是与 error 平级的键，不在 error 字符串里
        assert r["valid_actions"] == ["prepare", "run"]

    def test_numpy_advanced_describe(self):
        m = _mod("numpy_advanced")
        assert m.run(operation="describe", a=[[1, 2, 3]])["stats"]["mean"] == 2.0

    def test_probability_calc_bayes(self):
        m = _mod("probability_calc")
        r = m.run(mode="bayes", priors={"h1": 0.6, "h2": 0.4},
                  likelihoods={"h1": 0.9, "h2": 0.1})
        assert r["most_likely"] == "h1"
