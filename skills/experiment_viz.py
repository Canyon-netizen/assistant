r"""experiment_viz skill — 从 CSV/JSON 生成图表 / LaTeX 表格。

依赖 matplotlib（pip install matplotlib）用于图表。使用 Agg 后端，无显示器也能跑。

v1.1.0: 添加 LaTeX 表格导出（booktabs + pgfplots）
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_NAME = "experiment_viz"
SKILL_VERSION = "1.1.0"

# LaTeX 特殊字符转义表（必须反斜杠第一个替换）
_LATEX_ESCAPES: Dict[str, str] = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def load_rows(path: str) -> List[Dict[str, Any]]:
    """读 CSV / JSON / JSONL，统一成 list[dict]。"""
    # ⚠ 与 benchmark_runner.load_config 同一族缺陷（2026-10-03 实测）：
    #   `Path("")` == `Path(".")`，而 `.exists()` 对当前目录为真
    #   ⇒ 存在性守卫被绕过 ⇒ read_text 一个目录
    #   ⇒ `IsADirectoryError: [Errno 21] Is a directory: '.'`。
    # `repro_bench.yaml` 的 bench_csv 默认空串，模板注释写着
    # 「有文件才画得出图」—— 同样是没兑现的承诺。
    if not str(path).strip():
        raise ValueError("未提供数据文件路径：input 为空。无数据文件时应跳过该步")
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"数据文件不存在: {p}")
    if p.is_dir():
        raise ValueError(f"数据文件路径是目录不是文件: {p}")
    if p.suffix.lower() == ".csv":
        with p.open(newline="", encoding="utf-8") as f:
            return [dict(r) for r in csv.DictReader(f)]
    if p.suffix.lower() == ".jsonl":
        lines = p.read_text(encoding="utf-8").splitlines()
        return [json.loads(l) for l in lines if l.strip()]
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("JSON 需为对象数组，如 [{\"step\": 1, \"loss\": 2.3}]")
    return data


def build_series(
    rows: List[Dict[str, Any]],
    x: str,
    y: str,
    group_by: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按 group_by 拆成多条 series；y 列转 float，转不动直接报错。"""
    groups: Dict[str, Dict[str, List[Any]]] = {}
    for row in rows:
        label = str(row.get(group_by, "series")) if group_by else "series"
        bucket = groups.setdefault(label, {"x": [], "y": []})
        bucket["x"].append(row.get(x))
        try:
            bucket["y"].append(float(row[y]))
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"列 {y} 存在非数值: {row.get(y)!r}") from e
    return [{"label": k, "x": v["x"], "y": v["y"]} for k, v in groups.items()]


def render_chart(
    series: List[Dict[str, Any]],
    kind: str = "line",
    title: str = "",
    xlabel: str = "",
    ylabel: str = "",
    output: str = "chart.png",
    dpi: int = 150,
) -> Dict[str, Any]:
    """Agg 后端出图（无显示器也能跑），返回输出信息。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as e:
        return {"error": f"matplotlib 不可用: {e}. 请运行: pip install matplotlib"}

    fig, ax = plt.subplots(figsize=(6.4, 4.0), dpi=dpi)
    for s in series:
        if kind == "bar":
            ax.bar([str(v) for v in s["x"]], s["y"], label=s["label"])
        else:
            ax.plot(s["x"], s["y"], marker="o", markersize=3, label=s["label"])

    ax.set_title(title or Path(output).stem)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    if len(series) > 1:
        ax.legend(frameon=False)
    ax.grid(alpha=0.3, linewidth=0.5)
    fig.tight_layout()
    fig.savefig(output)
    plt.close(fig)
    return {
        "output": str(Path(output).resolve()),
        "format": Path(output).suffix.lstrip(".").lower(),
        "kind": kind,
        "series_count": len(series),
        "points": sum(len(s["x"]) for s in series),
    }


# ── LaTeX 表格导出 ────────────────────────────────────────────────────────────


def escape_latex(text: str) -> str:
    """LaTeX 特殊字符转义；必须最先替换反斜杠，避免二次转义。"""
    out = str(text or "")
    for ch, rep in _LATEX_ESCAPES.items():
        out = out.replace(ch, rep)
    return out


def _is_number(value: Any) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def to_booktabs(
    rows: List[Dict[str, Any]],
    columns: List[str],
    caption: str = "",
    label: str = "tab:results",
    float_format: str = "{:.2f}",
    highlight_best: bool = False,
) -> str:
    """生成 booktabs 三线表；数值列按 float_format 格式化，最优值加粗。"""
    def fmt(value: Any) -> str:
        if _is_number(value):
            return float_format.format(float(value))
        return escape_latex(str(value))

    header = " & ".join(escape_latex(c) for c in columns) + r" \\"
    body_rows = [[fmt(r.get(c, "")) for c in columns] for r in rows]

    # 高亮标记：每列最大值加粗（只考虑纯数值单元格）
    best: set[tuple[int, int]] = set()
    if highlight_best and body_rows:
        for j in range(len(columns)):
            candidates = [
                (float(r[j]), i) for i, r in enumerate(body_rows) if _is_number(r[j])
            ]
            if candidates:
                best.add((max(candidates)[1], j))

    body = "\n".join(
        " & ".join(
            f"\\textbf{{{v}}}" if (i, j) in best else v
            for j, v in enumerate(r)
        ) + r" \\"
        for i, r in enumerate(body_rows)
    )

    return (
        "\\begin{table}[t]\n"
        "  \\centering\n"
        f"  \\caption{{{escape_latex(caption)}}}\n"
        f"  \\label{{{escape_latex(label)}}}\n"
        f"  \\begin{{tabular}}{{{'l' * len(columns)}}}\n"
        "    \\toprule\n"
        f"    {header}\n"
        "    \\midrule\n"
        + body + "\n"
        "    \\bottomrule\n"
        "  \\end{tabular}\n"
        "\\end{table}"
    )


def to_pgfplots(
    series: List[Dict[str, Any]],
    xlabel: str = "x",
    ylabel: str = "y",
    width: str = "0.9\\linewidth",
    title: str = "",
) -> str:
    """生成 pgfplots axis 片段，坐标以 (x,y) 形式内联，可直接编译。"""
    lines = [
        "\\begin{tikzpicture}",
        f"\\begin{{axis}}[width={width},",
    ]
    if title:
        lines.append(f"  title={{{escape_latex(title)}}},")
    lines.extend([
        f"  xlabel={{{escape_latex(xlabel)}}},",
        f"  ylabel={{{escape_latex(ylabel)}}},",
        "  legend pos=north east,",
        "  grid=major,",
        "]",
    ])
    for s in series:
        coords = " ".join(f"({x},{y})" for x, y in zip(s["x"], s["y"]) if _is_number(x) and _is_number(y))
        lines.append(f"\\addplot coordinates {{{coords}}};")
    lines.append(f"\\legend{{{','.join(escape_latex(s['label']) for s in series)}}}")
    lines += ["\\end{axis}", "\\end{tikzpicture}"]
    return "\n".join(lines)


def run(
    input: str,
    x: str = "",
    y: str = "",
    group_by: Optional[str] = None,
    kind: str = "line",
    title: str = "",
    xlabel: str = "",
    ylabel: str = "",
    output: str = "chart.png",
    dpi: int = 150,
    action: str = "plot",
    columns: Optional[List[str]] = None,
    caption: str = "",
    label: str = "",
    float_format: str = "{:.2f}",
    highlight_best: bool = False,
) -> Dict[str, Any]:
    """渲染实验数据为图表或 LaTeX 表格。

    Args:
        action: plot（图表）| latex_table（LaTeX booktabs 表格）
        其余参数见各 action 的说明
    """
    if action == "latex_table":
        rows = load_rows(input)
        cols = columns or (list(rows[0].keys()) if rows else [])
        booktabs = to_booktabs(
            rows, cols,
            caption=caption, label=label or "tab:results",
            float_format=float_format, highlight_best=highlight_best,
        )
        series = build_series(rows, x or cols[0], y or cols[1] if len(cols) > 1 else cols[0],
                             group_by=group_by)
        pgfplots = to_pgfplots(series, xlabel=xlabel or x, ylabel=ylabel or y, title=title)
        return {
            "action": "latex_table",
            "booktabs": booktabs,
            "pgfplots": pgfplots,
            "rows": len(rows),
            "columns": cols,
        }

    # 默认：出图
    rows = load_rows(input)
    if not rows:
        # 之前这里会画出一张 0 条曲线的空 PNG 并返回 series_count=0，
        # 调用方只看"成功出图"就以为数据没问题——空图和"数据有问题"长得一样。
        raise ValueError(
            f"数据文件没有任何数据行: {input}；请确认 CSV 有表头+数据行，"
            f"或改用 action='latex_table' / JSON 数组"
        )
    series = build_series(rows, x, y, group_by=group_by)
    if not series or not any(s["x"] for s in series):
        raise ValueError(
            f"没有可用于 x='{x}' / y='{y}' 的数据行；请确认列名与数据文件一致"
        )
    return render_chart(
        series,
        kind=kind,
        title=title,
        xlabel=xlabel,
        ylabel=ylabel,
        output=output,
        dpi=dpi,
    )


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--input", required=True, help="CSV / JSON / JSONL 文件路径")
    ap.add_argument("--action", default="plot", choices=["plot", "latex_table"],
                    help="plot=出图, latex_table=导出 LaTeX booktabs 表格")
    ap.add_argument("--x", help="x 轴列名（plot 模式必须）")
    ap.add_argument("--y", help="y 轴列名（plot 模式必须）")
    ap.add_argument("--group-by", dest="group_by", help="按该列拆成多条曲线")
    ap.add_argument("--kind", default="line", choices=["line", "bar"])
    ap.add_argument("--title", default="")
    ap.add_argument("--xlabel", default="")
    ap.add_argument("--ylabel", default="")
    ap.add_argument("--output", default="chart.png")
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--columns", nargs="+", dest="columns",
                    help="latex_table 模式：表格列顺序")
    ap.add_argument("--caption", default="")
    ap.add_argument("--label", default="")
    ap.add_argument("--float-format", dest="float_format", default="{:.2f}")
    ap.add_argument("--highlight-best", dest="highlight_best", action="store_true")
    args = ap.parse_args()

    try:
        result = run(
            input=args.input,
            x=args.x or "",
            y=args.y or "",
            group_by=args.group_by,
            kind=args.kind,
            title=args.title,
            xlabel=args.xlabel,
            ylabel=args.ylabel,
            output=args.output,
            dpi=args.dpi,
            action=args.action,
            columns=args.columns,
            caption=args.caption,
            label=args.label,
            float_format=args.float_format,
            highlight_best=args.highlight_best,
        )
    except Exception as e:
        result = {"error": str(e)}

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
