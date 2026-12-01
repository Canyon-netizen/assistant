"""M15 配图顾问的统计、矢量文件和本机路由契约。"""

import io
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.backend import paper_figure_api
from core.figure_advisor import (
    MAX_INPUT_BYTES,
    VENUE_SPECS,
    FigureInputError,
    advise_figure,
    parse_tabular_data,
    render_publication_figure,
)

BASE = "/api/paper-studio/figures"
NS = {"s": "http://www.w3.org/2000/svg"}
SMALL = "Method,Score\nBaseline,1\nBaseline,3\nOurs,4\nOurs,6"
LARGE = "Method,Score\n" + "\n".join([f"Baseline,{i}" for i in range(-14, -4)] +
                                     [f"Ours,{i}" for i in range(10, 20)])
TREND = ("step,method,loss\n10,Baseline,4\n0,Baseline,1\n10,Baseline,6\n0,Baseline,3\n"
         "10,Ours,4\n0,Ours,4\n10,Ours,2\n0,Ours,6")
SCATTER = "x,y\n1,2\n2,4\n3,6\n4,8"
MATRIX = "Task,Method,Score\nA,Baseline,1\nA,Baseline,3\nA,Ours,4\nB,Ours,8"
XSS = '<script>alert(7)</script> (x) \\ & " onclick=javascript:alert(9)'


@pytest.mark.parametrize(("raw", "kind"), [
    ("step,method,value\n0,\"A, team\",1\n2,B,3\n5,B,", "csv"),
    ("step\tmethod, label\tvalue\n0\tA, team\t1\n2\tB\t3\n5\tB\t", "tsv"),
    ('[{"step":0,"method":"A, team","value":1},{"step":2,"method":"B","value":3},{"step":5,"method":"B"}]', "json"),
])
def test_profiles_formats_missing_and_sample_statistics(raw, kind):
    profile = parse_tabular_data(raw)
    assert (profile["format"], profile["row_count"], profile["column_count"]) == (kind, 3, 3)
    assert profile["columns"]["step"]["type"] == "step_or_time"
    assert profile["group_sizes"] == {"A, team": 1, "B": 2}
    info = profile["columns"]["value"]
    assert (info["type"], info["non_null_count"], info["mean"], info["median"]) == ("numeric", 2, 2, 2)
    assert info["missing_rate"] == pytest.approx(1/3)
    assert info["std"] == pytest.approx(2**.5)
    assert info["iqr"] == 1
    assert (info["min"], info["max"], info["skewness"], info["outlier_count"]) == (1, 3, None, 0)


def test_profiles_iso_time_and_fisher_skewness():
    p = parse_tabular_data("recorded,loss\n2026-01-01,1\n2026-01-02,1\n2026-01-03,1\n2026-01-04,1\n2026-01-05,21")
    assert p["columns"]["recorded"]["type"] == "step_or_time"
    assert p["columns"]["recorded"]["value_kind"] == "datetime"
    assert p["columns"]["loss"]["skewness"] == pytest.approx(5**.5)
    assert p["columns"]["loss"]["outlier_count"] == 1


def test_quoted_fields_distinguish_record_ending_from_embedded_tabs_and_newlines():
    profile = parse_tabular_data('"group\tlabel",score\r\n"one\r\ntwo ""quotes""",2\r\n')
    assert profile["format"] == "csv"
    assert profile["group_sizes"] == {'one\r\ntwo "quotes"': 1}
    profile = parse_tabular_data('score\n1\n\n""\n3')
    assert profile["row_count"] == 3 and profile["columns"]["score"]["non_null_count"] == 2


@pytest.mark.parametrize("raw", [
    "x\n" + "你" * (MAX_INPUT_BYTES // 3 + 1),
    "x\n" + "1\n" * 2001,
    ",".join(f"c{i}" for i in range(25)) + "\n" + ",".join("1" for _ in range(25)),
    json.dumps([{f"c{i}": i} for i in range(25)]),
    "x\n\ud800",
    '[{"column":"\\ud800"}]',
    '[{"x":1,"x":2}]',
    '[{"x":[1]}]',
    'x,x\n1,2',
    ',x\n1,2',
    'x,y\n1,2,3',
    '[{"number": 1e900}]',
])
def test_rejects_unbounded_or_invalid_data(raw):
    with pytest.raises(FigureInputError):
        parse_tabular_data(raw)


def test_accepts_inclusive_bounds():
    size_boundary = "value\n" + "a" * (MAX_INPUT_BYTES - len("value\n"))
    assert parse_tabular_data(size_boundary)["row_count"] == 1
    raw = ",".join(f"c{i}" for i in range(24)) + "\n" + ("0," * 23 + "0\n") * 2000
    profile = parse_tabular_data(raw)
    assert (profile["row_count"], profile["column_count"]) == (2000, 24)


@pytest.mark.parametrize(("options", "raw", "code", "severity", "recommended"), [
    ({"requested_chart": "bar_horizontal"}, SMALL, "SMALL_N_BAR_FORBIDDEN", "block", "strip_dot"),
    ({"requested_chart": "pie"}, SMALL, "PIE_CHART_FORBIDDEN", "block", "strip_dot"),
    ({"requested_chart": "3d_pie"}, SMALL, "PIE_CHART_FORBIDDEN", "block", "strip_dot"),
    ({"requested_chart": "pie"}, LARGE, "PIE_CHART_FORBIDDEN", "block", "bar_horizontal"),
    ({"palette": "rainbow"}, SMALL, "RAINBOW_COLORMAP_FORBIDDEN", "block", "strip_dot"),
    ({"palette": "Jet"}, SMALL, "RAINBOW_COLORMAP_FORBIDDEN", "block", "strip_dot"),
    ({"dual_y": True}, SMALL, "DUAL_Y_AXIS_WARN", "warn", "strip_dot"),
    ({"requested_chart": "bar_horizontal", "y_truncated": True}, LARGE, "BAR_TRUNCATED_Y_BLOCK", "block", "strip_dot"),
    ({"requested_chart": "line_band"}, SMALL, "CATEGORICAL_LINE_WARN", "warn", "strip_dot"),
    ({}, "Method,Score\n" + "\n".join(f"Group {i},{i}" for i in range(13)), "TOO_MANY_GROUPS_WARN", "warn", "strip_dot"),
])
def test_scientific_pitfalls(options, raw, code, severity, recommended):
    result = advise_figure(parse_tabular_data(raw), "compare_groups", **options)
    assert result["recommended_chart"] == recommended
    assert result["alternatives"] and all(item["chart"] != recommended and item["reason"] for item in result["alternatives"])
    finding = next(item for item in result["pitfalls"] if item["code"] == code)
    assert finding["severity"] == severity and finding["message"] and finding["fix"]


def test_samples_are_counted_on_selected_columns_and_missing_outcomes():
    raw = "method,setting,value,error\n" + "\n".join(
        [f"A,{i % 3},{i},0.3" for i in range(10)] + ["B,0,5,0.3", "B,0,,0.3"])
    profile = parse_tabular_data(raw)
    advice = advise_figure(profile, "ablation", "bar_horizontal")
    assert advice["recommended_columns"] == {"x_col": "method", "y_col": "setting", "group_col": None, "error_col": "error"}
    advice = advise_figure(profile, "ablation", "bar_horizontal", columns={"y_col": "value"})
    assert advice["min_group_n"] == 1
    assert {item["code"] for item in advice["pitfalls"]} == {"SMALL_N_BAR_FORBIDDEN"}
    render = render_publication_figure({"raw_text": raw, "goal": "ablation", "chart": "bar_horizontal", "y_col": "value"})
    assert "error" in render and "svg" not in render
    override = render_publication_figure({"raw_text": raw, "goal": "ablation", "chart": "bar_horizontal",
                                          "y_col": "value", "allow_override": True})
    assert override["computed_stats"]["min_group_n"] == 1
    assert override["pitfalls"] == render["pitfalls"]


def svg_tree(svg):
    root = ET.fromstring(svg)
    assert root.tag == f"{{{NS['s']}}}svg"
    assert root.attrib["version"] == "1.1"
    assert {node.tag.rsplit("}", 1)[-1] for node in root.iter()} <= {"svg", "title", "g", "path", "text", "circle"}
    for node in root.iter():
        assert all(not key.lower().startswith("on") and not key.lower().endswith("href") for key in node.attrib)
    return root


def pdf_page(data):
    assert data.startswith(b"%PDF-1.4\n") and data.endswith(b"%%EOF\n")
    page = PdfReader(io.BytesIO(data), strict=True).pages[0]
    assert "/XObject" not in page["/Resources"]
    ops = {operator for _, operator in page.get_contents().operations}
    assert {b"m", b"l", b"f", b"BT", b"Tj"} <= ops
    return page


@pytest.mark.parametrize(("chart", "goal", "raw", "observations"), [
    ("strip_dot", "compare_groups", SMALL, 4),
    ("box_strip", "distribution", SMALL, 4),
    ("bar_horizontal", "ablation", LARGE, 20),
    ("line_band", "trend_over_steps", TREND, 8),
    ("scatter_reg", "correlation", SCATTER, 4),
    ("heatmap", "matrix_heatmap", MATRIX, 4),
])
def test_vector_formats_and_grayscale(chart, goal, raw, observations):
    options = dict(raw_text=raw, goal=goal, chart=chart, venue="icml", title="实验与复现 (Figure)")
    result = render_publication_figure(options)
    root = svg_tree(result["svg"])
    assert root.get("width") == "3.25in"
    page = pdf_page(result["pdf_bytes"])
    assert page.mediabox.width == pytest.approx(3.25 * 72)
    assert "实验与复现" in page.extract_text()
    assert result["computed_stats"]["n"] == observations
    assert f"n = {observations}" in result["latex_snippet"]
    assert "\\begin{figure}[t]" in result["latex_snippet"]
    assert "\\includegraphics[width=\\linewidth]{paper_figure.pdf}" in result["latex_snippet"]
    assert "\\label{fig:paper_figure}" in result["latex_snippet"]
    assert "OKABE_ITO" in result["matplotlib_script"] and "luminance_gray" in result["matplotlib_script"]
    compile(result["matplotlib_script"], "figure.py", "exec")

    mono = render_publication_figure({**options, "grayscale_preview": True})
    gray = svg_tree(mono["svg"])
    for node in gray.iter():
        for value in (node.get("fill", ""), node.get("stroke", "")):
            if value.startswith("#"):
                assert value[1:3] == value[3:5] == value[5:7]
    for args, operator in pdf_page(mono["pdf_bytes"]).get_contents().operations:
        if operator in {b"rg", b"RG"}:
            assert args[0] == args[1] == args[2]
    assert result["svg"] != mono["svg"]
    if chart == "line_band":
        assert gray.findall(".//s:path[@stroke-dasharray]", NS)
        assert len(gray.findall(".//s:path[@fill-opacity]", NS)) == 2
        assert pdf_page(mono["pdf_bytes"])["/Resources"]["/ExtGState"]["/A0"]["/ca"] == pytest.approx(.2)
        groups = mono["computed_stats"]["groups"]
        assert [item["x"] for item in groups] == [0, 10, 0, 10]


def test_intervals_regression_and_cell_means():
    def draw(raw, goal, **spec):
        return render_publication_figure({"raw_text": raw, "goal": goal, **spec})["computed_stats"]

    group = draw(SMALL, "compare_groups", error_mode="sem")["groups"][0]
    assert group["interval"] == pytest.approx([1, 3])
    group = draw(SMALL, "compare_groups", error_mode="ci95")["groups"][0]
    assert group["error_halfwidth"] == pytest.approx(12.706205)
    result = draw("method,score,sd\nA,10,1\nB,20,", "compare_groups", error_mode="provided")
    assert result["interval_count"] == 1 and "only where" in result["caption"]
    assert result["groups"][0]["interval"] == [9, 11]
    with pytest.raises(FigureInputError, match="不能为负"):
        draw("method,score,sd\nA,10,-1", "compare_groups", error_mode="provided")
    result = draw(SCATTER, "correlation")
    assert [result[key] for key in ("pearson_r", "r_squared", "slope", "intercept")] == pytest.approx([1, 1, 2, 0])
    long = draw(MATRIX, "matrix_heatmap")
    assert long["row_labels"] == ["Baseline", "Ours"]
    assert long["col_labels"] == ["A", "B"]
    assert {"row": 0, "col": 0, "value": 2, "count": 2} in long["cells"]
    wide = draw("row,Metric 1,Metric 2\nα,1,2\nβ,3,4", "matrix_heatmap")
    assert [item["value"] for item in wide["cells"]] == [1, 2, 3, 4]


@pytest.mark.parametrize("raw", ["x,y\n0.1,1\n0.1,2\n0.1,3", "x,y\n1,0.3\n2,0.3\n3,0.3"])
def test_constant_correlation_has_no_fit_or_parameters(raw):
    figure = render_publication_figure({"raw_text": raw, "goal": "correlation"})
    result = figure["computed_stats"]
    assert result["pearson_r"] is None and result["r_squared"] is None
    assert "slope" not in result and "intercept" not in result
    assert "常量列无法计算相关系数" in result["takeaway"]
    assert "constant column" in result["caption"] and "omits the OLS fit" in figure["latex_snippet"]
    assert not svg_tree(figure["svg"]).findall(".//s:path[@stroke-dasharray]", NS)
    assert b"[4 2] 0 d" not in figure["pdf_bytes"]


def test_correlation_centers_shifted_observations():
    base = 1e15
    raw = "x,y\n" + "\n".join(f"{base + step/8!r},{1 + 2*step}" for step in [0, 1, 3])
    computed = render_publication_figure({"raw_text": raw, "goal": "correlation"})["computed_stats"]
    assert computed["pearson_r"] == pytest.approx(1)
    assert computed["r_squared"] == pytest.approx(1)
    assert computed["slope"] == pytest.approx(16)


@pytest.mark.parametrize("chart", ["strip_dot", "box_strip", "bar_horizontal"])
def test_numeric_x_and_group_remain_joint_keys(chart):
    raw = "step,method,score\n" + "\n".join(
        f"{step},{method},{score}" for step in (0, 10) for method, score in (("A", step+1), ("B", step+2))
        for _ in range(10))
    columns = {"x_col": "step", "group_col": "method", "y_col": "score"}
    advice = advise_figure(parse_tabular_data(raw), "compare_groups", chart, columns=columns)
    assert advice["min_group_n"] == 10
    assert len(advice["group_sizes"]) == 4
    result = render_publication_figure({"raw_text": raw, "chart": chart, **columns})
    groups = result["computed_stats"]["groups"]
    assert {(item["x"], item["group"]): (item["n"], item["mean"]) for item in groups} == {
        ("0", "A"): (10, 1), ("0", "B"): (10, 2), ("10", "A"): (10, 11), ("10", "B"): (10, 12),
    }


def test_icml_single_column_legend_contains_all_ten_series():
    names = [f"method-{index}" for index in range(10)]
    raw = "step,method,score\n" + "\n".join(f"{step},{name},{index+step}" for index, name in enumerate(names)
                                             for step in (0, 1))
    spec = {"raw_text": raw, "goal": "trend_over_steps", "venue": "icml"}
    result = render_publication_figure(spec)
    root = svg_tree(result["svg"])
    pdf = pdf_page(result["pdf_bytes"]).extract_text()
    labels = {node.text: float(node.get("y")) for node in root.findall(".//s:text", NS)}
    assert all(name in labels and name in pdf for name in names)
    assert max(labels[name] for name in names) < float(root.get("viewBox").split()[-1])
    assert root.get("width") == "3.25in"
    assert result["computed_stats"]["height_in"] > render_publication_figure(
        {**spec, "raw_text": "step,method,score\n0,method-0,0\n1,method-0,1"})["computed_stats"]["height_in"]


@pytest.mark.parametrize(("goal", "chart"), [
    ("correlation", "scatter_reg"), ("trend_over_steps", "line_band"),
    ("compare_groups", "strip_dot"), ("distribution", "box_strip"), ("ablation", "bar_horizontal"),
])
def test_close_numeric_group_labels_are_distinct_in_every_series_legend(goal, chart):
    raw = "step,score,group\n" + "\n".join(
        f"{step},{(step+1)*3+group_index},{group}" for group_index, group in enumerate(("0.12341", "0.12342"))
        for step in (0, 1) for _ in range(10))
    result = render_publication_figure({
        "raw_text": raw, "goal": goal, "chart": chart, "venue": "icml",
        "x_col": "step", "y_col": "score", "group_col": "group",
    })
    root = svg_tree(result["svg"])
    pdf = pdf_page(result["pdf_bytes"]).extract_text()
    labels = [node.text for node in root.findall(".//s:text", NS)]
    assert labels.count("0.12341") == labels.count("0.12342") == 1
    assert "0.12341" in pdf and "0.12342" in pdf


def test_heatmap_color_bar_and_cells_distinguish_close_values():
    result = render_publication_figure({
        "raw_text": "row,c1,c2\nA,1.0001,1.0002\nB,1.0003,1.0004", "goal": "matrix_heatmap",
    })
    texts = svg_tree(result["svg"]).findall(".//s:text", NS)
    ticks = {node.text for node in texts if node.get("font-size") == "6.800"}
    assert ticks == {"1.0001", "1.00025", "1.0004"}
    assert {node.text for node in texts if node.get("text-anchor") == "middle"} >= {
        "1.0001", "1.0002", "1.0003", "1.0004",
    }
    assert "1.00025" in pdf_page(result["pdf_bytes"]).extract_text()


def test_subnormal_data_has_renderable_axes():
    raw = "step,score\n1.5e-323,1.5e-323"
    profiled = parse_tabular_data(raw)
    assert profiled["columns"]["score"]["min"] == 1.5e-323
    result = render_publication_figure({"raw_text": raw, "goal": "trend_over_steps"})
    root = svg_tree(result["svg"])
    assert any(node.tag.endswith("circle") for node in root.iter())
    assert result["computed_stats"]["n"] == 1
    pdf_page(result["pdf_bytes"])


@pytest.mark.parametrize(("venue", "single", "double"), [
    ("neurips", 5.5, 5.5), ("icml", 3.25, 6.75), ("cvpr", 3.25, 6.875),
    ("ieee", 3.5, 7.16), ("nature", 3.5, 7.2), ("chinese_core", 3.15, 6.5),
])
def test_venue_column_widths(venue, single, double):
    assert (VENUE_SPECS[venue]["single"], VENUE_SPECS[venue]["double"]) == (single, double)
    figure = render_publication_figure(dict(raw_text=SMALL, venue=venue, column="double"))
    assert figure["computed_stats"]["width_in"] == double
    environment = "figure" if venue == "neurips" else "figure*"
    assert f"\\begin{{{environment}}}[t]" in figure["latex_snippet"]
    if venue == "chinese_core":
        assert figure["computed_stats"]["typography"] == "宋体正文 + Times New Roman 数字"


@pytest.mark.parametrize(("title", "requires_xelatex"), [("Figure 1", False), ("中文图注", True), ("Café", True)])
def test_latex_reports_unicode_caption_requirements(title, requires_xelatex):
    result = render_publication_figure({"raw_text": SMALL, "title": title})
    assert result["computed_stats"]["requires_xelatex"] is requires_xelatex
    latex = result["latex_snippet"]
    if requires_xelatex:
        assert latex.startswith("% Unicode/CJK caption: compile with XeLaTeX + ctex")
    else:
        assert latex.startswith(r"\begin{figure}[t]")
    assert title in latex


_XELATEX = Path("/Library/TeX/texbin/xelatex")


@pytest.mark.skipif(not _XELATEX.is_file(), reason="本机未安装指定的 XeLaTeX")
@pytest.mark.parametrize(("title", "latex_class"), [
    ("English figure (run #1)", r"\documentclass{article}"),
    ("中文图注与图形", r"\documentclass[fontset=fandol]{ctexart}"),
])
def test_latex_snippet_compiles_with_real_vector_pdf(tmp_path, title, latex_class):
    result = render_publication_figure({"raw_text": SMALL, "title": title, "figure_id": "check_figure"})
    (tmp_path / "check_figure.pdf").write_bytes(result["pdf_bytes"])
    main = tmp_path / "main.tex"
    main.write_text("\n".join([latex_class, r"\usepackage{graphicx}", r"\begin{document}",
                               result["latex_snippet"], r"\end{document}"]), encoding="utf-8")
    process = subprocess.run([str(_XELATEX), "-halt-on-error", "-no-shell-escape", "-interaction=nonstopmode", main.name],
                             cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert process.returncode == 0, process.stdout + process.stderr
    assert "Missing character:" not in process.stdout
    page = PdfReader(tmp_path / "main.pdf", strict=True).pages[0]
    assert "/XObject" in page["/Resources"]


def test_untrusted_labels_are_text_in_every_export():
    result = render_publication_figure({"raw_text": json.dumps([{"method": XSS, "measure": 1}]),
                                        "title": XSS, "error_mode": "none"})
    svg = result["svg"]
    assert "&lt;script&gt;" in svg and "&#61;" in svg
    assert not re.search(r"<script|foreignObject|javascript:|\son\w+\s*=", svg, re.I)
    assert svg_tree(svg).find("s:title", NS).text == XSS
    pdf = result["pdf_bytes"]
    page = pdf_page(pdf)
    assert b"\\050x\\051" in pdf and b"\\134" in pdf
    assert "/Annots" not in page
    assert "(x)" in page.extract_text()
    latex = result["latex_snippet"]
    assert "\\textbackslash{}" in latex and "\\&" in latex
    compile(result["matplotlib_script"], "figure.py", "exec")


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(paper_figure_api, "data_root", lambda: tmp_path)
    app = FastAPI()
    paper_figure_api.register_paper_figure_routes(app)

    @app.get("/unrelated")
    def unrelated():
        return {"ok": True}

    return TestClient(app)


def test_api_advice_render_and_download(client, tmp_path):
    options = {"goal": "compare_groups", "raw_text": SMALL, "venue": "cvpr"}
    advice = client.post(BASE + "/advise", json={**options, "requested_chart": "pie"})
    assert advice.status_code == 200 and advice.headers["cache-control"] == "no-store"
    report = advice.json()
    assert report["profile"]["row_count"] == 4 and report["width_in"] == 3.25
    assert report["pitfalls"][0]["code"] == "PIE_CHART_FORBIDDEN"
    assert report["recommended_chart"] == "strip_dot"
    assert "rows" not in report["profile"]

    error = client.post(BASE + "/render", json={**options, "chart": "bar_horizontal"})
    assert error.status_code == 422 and error.headers["cache-control"] == "no-store"
    assert error.json()["pitfalls"][0]["code"] == "SMALL_N_BAR_FORBIDDEN"
    assert not (tmp_path / "paper_studio").exists()

    render = client.post(BASE + "/render", json={**options, "chart": report["recommended_chart"],
                                                **report["recommended_columns"], "title": XSS})
    assert render.status_code == 200 and render.headers["cache-control"] == "no-store"
    result = render.json()
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", result["figure_id"])
    assert svg_tree(result["svg"]).find("s:title", NS).text == XSS
    assert result["figure_id"] + ".pdf" in result["latex_snippet"]
    folder = tmp_path / "paper_studio" / "figures"
    for ext, kind in {"svg": "image/svg+xml", "pdf": "application/pdf", "py": "text/x-python"}.items():
        path = f"{BASE}/{result['figure_id']}.{ext}"
        assert result["download_urls"][ext] == path
        response = client.get(path)
        assert response.status_code == 200
        assert response.content == (folder / f"{result['figure_id']}.{ext}").read_bytes()
        assert response.headers["content-type"].startswith(kind)
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        if ext == "svg":
            assert "sandbox" in response.headers["content-security-policy"]
            assert response.text == result["svg"]
        elif ext == "pdf":
            pdf_page(response.content)
        else:
            assert response.text == result["matplotlib_script"]


def test_wide_heatmap_response_references_long_labels_only_once(client):
    column_names = [f"metric_{i}_" + chr(ord("a")+i)*12000 for i in range(3)]
    raw = ",".join(column_names) + "\n" + "1,2,3\n"*170
    result = client.post(BASE + "/render", json={"raw_text": raw, "goal": "matrix_heatmap"})
    assert result.status_code == 200, result.text
    payload = result.json()["computed_stats"]
    assert payload["col_labels"] == column_names
    assert payload["row_labels"] == [str(i) for i in range(1, 171)]
    assert len(payload["cells"]) == 510
    assert payload["cells"][3:6] == [
        {"row": 1, "col": i, "value": i+1, "count": 1} for i in range(3)
    ]
    for name in column_names:
        assert result.content.count(name.encode("ascii")) == 1
    assert len(result.content) < 12 * len(raw.encode("utf-8"))


@pytest.mark.parametrize("raw", [
    "row,column,score\n" + "\n".join(f"row_{i},column_{i},{i}" for i in range(65)),
    ",".join(f"m{i}" for i in range(24)) + "\n" + (",".join(["1"]*24) + "\n")*180,
])
def test_oversize_heatmap_grid_rejects_sparse_and_dense_input(client, tmp_path, raw):
    result = client.post(BASE + "/render", json={"raw_text": raw, "goal": "matrix_heatmap"})
    assert result.status_code == 422 and "热力图网格" in result.json()["detail"]
    assert result.headers["cache-control"] == "no-store"
    assert not (tmp_path / "paper_studio").exists()


def test_render_response_measures_encoded_bytes_before_publishing(client, tmp_path, monkeypatch):
    options = {"raw_text": SMALL, "goal": "compare_groups", "title": "中文向量图"}
    good = client.post(BASE + "/render", json=options)
    assert good.status_code == 200
    files = set((tmp_path / "paper_studio" / "figures").iterdir())
    assert len(files) == 3
    # UTF-8 字节数少一个即拒绝，即使字符数仍在上限内。
    monkeypatch.setattr(paper_figure_api, "_MAX_RENDER_RESPONSE_BYTES", len(good.content)-1)
    result = client.post(BASE + "/render", json=options)
    assert result.status_code == 422 and "响应超出大小上限" in result.json()["detail"]
    assert result.headers["cache-control"] == "no-store"
    assert set((tmp_path / "paper_studio" / "figures").iterdir()) == files


def test_legend_overflow_prompts_to_split_without_publishing(client, tmp_path):
    raw = "step,method,score\n" + "\n".join(f"0,method-{index},{index}" for index in range(25))
    result = client.post(BASE + "/render", json={"raw_text": raw, "goal": "trend_over_steps", "venue": "icml"})
    assert result.status_code == 422 and "分成子图" in result.json()["detail"]
    assert not (tmp_path / "paper_studio").exists()


@pytest.mark.parametrize("unsupported", ["𠮷", "𝛼", "א"])
def test_pdf_rejects_unsupported_characters_without_replacing_or_publishing(client, tmp_path, unsupported):
    # 字符位于会被裁短的标题尾部，也应在生成 PDF 前报错。
    title = "Extended result " * 8 + unsupported
    options = {"raw_text": SMALL, "goal": "compare_groups", "title": title}
    with pytest.raises(FigureInputError, match="PDF 字体无法无损"):
        render_publication_figure(options)
    result = client.post(BASE + "/render", json=options)
    assert result.status_code == 422 and "PDF 字体无法无损" in result.json()["detail"]
    assert unsupported not in result.text
    assert not (tmp_path / "paper_studio").exists()


@pytest.mark.parametrize("raw", [
    "method,score\n𠮷,1\nA,2", "method,score𝛼\nA,1\nB,2",
])
def test_pdf_rejects_unsupported_axis_and_category_text(raw):
    with pytest.raises(FigureInputError, match="PDF 字体无法无损"):
        render_publication_figure({"raw_text": raw})


def test_pdf_retains_supported_latin_cjk_and_greek_text():
    title = "Café 中文 カナ 한글 α"
    result = render_publication_figure({"raw_text": SMALL, "title": title})
    assert title in pdf_page(result["pdf_bytes"]).extract_text()


@pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59.999999Z"])
def test_time_columns_reject_utc_overflow_before_ticks(client, stamp):
    raw = f"date,loss\n{stamp},1\n2026-01-02T01:23:45Z,2"
    options = {"raw_text": raw, "goal": "trend_over_steps", "x_col": "date"}
    advice = client.post(BASE + "/advise", json={**options, "requested_chart": "line_band"})
    assert advice.status_code == 200 and advice.json()["profile"]["columns"]["date"]["type"] == "categorical"
    assert any(finding["code"] == "CATEGORICAL_LINE_WARN" for finding in advice.json()["pitfalls"])
    result = client.post(BASE + "/render", json={**options, "chart": "line_band"})
    assert result.status_code == 200 and result.json()["computed_stats"]["n"] == 2


def test_api_errors_hide_inputs_and_are_never_cached(client):
    queries = [
        client.post(BASE + "/advise", content=b'{"goal":"compare_groups","raw_text":"secret\xff"}',
                    headers={"content-type": "application/json"}),
        client.post(BASE + "/advise", content=b'{"goal":"compare_groups","raw_text":"secret\\ud800"}',
                    headers={"content-type": "application/json"}),
        client.post(BASE + "/advise", json={"goal": "private", "raw_text": "secret", "secret": "secret"}),
        client.post(BASE + "/advise", content=b'{"raw_text":"secret"',
                    headers={"content-type": "application/json"}),
    ]
    for rejected in queries:
        assert rejected.status_code == 422 and rejected.headers["cache-control"] == "no-store"
        assert "secret" not in rejected.text
    invalid_method = client.get(BASE + "/advise")
    assert invalid_method.status_code == 405 and invalid_method.headers["cache-control"] == "no-store"
    for path in ("missing.svg", "name.xlsx", "foo%2F..%2Fsecret.pdf", "..%2Fsecret.pdf", ("a" * 65) + ".pdf",
                 "unknown/nested"):
        response = client.get(f"{BASE}/{path}")
        assert response.status_code in {404, 422}
        assert response.headers["cache-control"] == "no-store"
    assert "cache-control" not in client.get("/unrelated").headers


@pytest.mark.parametrize("headers", [
    {"origin": "http://attacker.local"}, {"sec-fetch-site": "cross-site"}, {"x-forwarded-for": "127.0.0.1"},
    {"host": "evil.test"}, {"origin": "null"},
])
def test_guard_runs_before_body_validation(client, headers):
    result = client.post(BASE + "/advise", content=b"\xff", headers=headers)
    assert result.status_code == 403 and result.headers["cache-control"] == "no-store"


def test_atomic_publication_and_symlink_download_rejection(client, tmp_path, monkeypatch):
    store = tmp_path / "paper_studio" / "figures"
    options = {"goal": "compare_groups", "raw_text": SMALL}
    replace = paper_figure_api.os.replace

    def fail_pdf(source, destination):
        if destination.suffix == ".pdf":
            raise OSError("disk full")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(paper_figure_api.os, "replace", fail_pdf)
        rejected = client.post(BASE + "/render", json=options)
        assert rejected.status_code == 503
        assert not list(store.iterdir())

    result = client.post(BASE + "/render", json=options).json()
    target = store / f"{result['figure_id']}.pdf"
    target.unlink()
    outside = tmp_path / "private.pdf"
    outside.write_bytes(b"private")
    target.symlink_to(outside)
    blocked = client.get(result["download_urls"]["pdf"])
    assert blocked.status_code == 404 and b"private" not in blocked.content
