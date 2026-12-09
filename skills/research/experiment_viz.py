r"""experiment_viz skill — 从 CSV/JSON 生成图表 / LaTeX 表格。

图表优先使用 matplotlib 的 Agg 后端，不可用时回退到 Pillow。

v1.1.0: 添加 LaTeX 表格导出（booktabs + pgfplots）
"""
from __future__ import annotations

import csv
import json
import math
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
    """优先使用 Agg 出图，返回输出信息。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as e:
        return _render_chart_pil(series, kind, title, xlabel, ylabel, output, dpi, e)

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


def _render_chart_pil(
    series: List[Dict[str, Any]], kind: str, title: str, xlabel: str, ylabel: str,
    output: str, dpi: int, matplotlib_error: Exception,
) -> Dict[str, Any]:
    """为缺少 matplotlib 的环境绘制柱状图或折线图。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception as e:
        return {"error": f"matplotlib 不可用: {matplotlib_error}，Pillow 不可用: {e}"}

    path = Path(output)
    extension = path.suffix.lower() or ".png"
    image_format = Image.registered_extensions().get(extension)
    if image_format not in Image.SAVE:
        return {"error": f"Pillow 不支持输出格式 {extension}，请使用 PNG 等受支持的格式"}
    path.parent.mkdir(parents=True, exist_ok=True)

    def load_font(size):
        for name in (
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "NotoSansCJK-Regular.ttc",
            "DejaVuSans.ttf",
        ):
            try:
                return ImageFont.truetype(name, size)
            except (OSError, ImportError):
                continue
        try:
            return ImageFont.load_default(size=size)
        except (TypeError, OSError, ImportError):  # 兼容旧版 Pillow 或缺少 FreeType
            return ImageFont.load_default()

    def fit_text(label, font, max_width):
        label = " ".join(str(label).split())
        try:
            box = font.getbbox(label)
        except UnicodeEncodeError:
            label = label.encode("latin-1", errors="replace").decode("latin-1")
            box = font.getbbox(label)
        if box[2] - box[0] <= max_width:
            return label, box
        # 以像素宽度截断，兼容全角字符和比例字体。
        low, high = 0, len(label)
        while low < high:
            middle = (low + high + 1) // 2
            bounds = font.getbbox(label[:middle] + "...")
            if bounds[2] - bounds[0] <= max_width:
                low = middle
            else:
                high = middle - 1
        label = label[:low] + "..." if low else ""
        return label, font.getbbox(label)

    palette = ("#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00", "#56B4E9")
    ink, grid = "#263241", "#E4E8ED"
    width, height = 1280, 760
    left, top, right, bottom = 146, 104, 1232, 616
    legend_columns = min(4, len(series))
    if len(series) > 1:
        height += 30 * ((len(series) - 1) // legend_columns)
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    title_font, axis_font, tick_font = load_font(34), load_font(22), load_font(17)

    def write(label, x, y, font, max_width, align=0.5):
        label, (x0, y0, x1, _) = fit_text(label, font, max_width)
        draw.text((x - align * (x1 - x0) - x0, y - y0), label, font=font, fill=ink)

    is_bar = kind == "bar"
    numeric_x = not is_bar and all(
        isinstance(x, (int, float)) and math.isfinite(x) for s in series for x in s["x"]
    )
    if numeric_x:
        values_x = sorted({x for s in series for x in s["x"]})
    else:
        values_x = list(dict.fromkeys(str(x) for s in series for x in s["x"]))
    slot = (right - left) / max(1, len(values_x))
    x_positions = {x: left + (i + 0.5) * slot for i, x in enumerate(values_x)}
    if numeric_x and len(values_x) > 1:
        x_scale = max(abs(values_x[0]), abs(values_x[-1]))
        x_low, x_high = values_x[0] / x_scale, values_x[-1] / x_scale
        if x_low < x_high:
            # 数值横轴保留实际间距，并给边上的点留出空间。
            x_positions = {
                x: left + 40 + (right - left - 80) * (x / x_scale - x_low) / (x_high - x_low)
                for x in values_x
            }

    values_y = [y for s in series for y in s["y"] if math.isfinite(y)]
    if is_bar:
        values_y.append(0)
    # 先缩放再计算跨度，避免一正一负的大数相减溢出。
    y_scale = max((abs(y) for y in values_y), default=0) or 1
    y_low = min(values_y, default=0) / y_scale
    y_high = max(values_y, default=1) / y_scale
    if y_low == y_high:
        y_low -= 0.5
        y_high += 0.5

    def y_position(value):
        fraction = (value / y_scale - y_low) / (y_high - y_low)
        return bottom - 34 - (bottom - top - 68) * fraction

    write(title or path.stem, width / 2, 34, title_font, width - 64)
    write(xlabel, (left + right) / 2, bottom + 54, axis_font, right - left)
    if ylabel:
        label, (x0, y0, x1, y1) = fit_text(ylabel, axis_font, bottom - top)
        label_image = Image.new("RGB", (max(1, x1 - x0), max(1, y1 - y0)), "white")
        ImageDraw.Draw(label_image).text((-x0, -y0), label, font=axis_font, fill=ink)
        rotated = label_image.transpose(Image.Transpose.ROTATE_90)
        image.paste(rotated, (24, (top + bottom - rotated.height) // 2))

    for i in range(6):
        fraction = i / 5
        value = ((1 - fraction) * y_low + fraction * y_high) * y_scale
        py = bottom - 34 - (bottom - top - 68) * fraction
        draw.line((left, py, right, py), fill=grid)
        write(f"{value:.4g}", left - 12, py - 8, tick_font, 94, align=1)
    draw.line([(left, top), (left, bottom), (right, bottom)], fill=ink, width=2)

    # 按实际像素间距挑选刻度，密集分类和不均匀的数值轴都不会重叠。
    last_tick = left - 122
    for value in values_x:
        px = x_positions[value]
        if px - last_tick >= 122:
            draw.line((px, bottom, px, bottom + 5), fill=ink, width=2)
            write(value, px, bottom + 13, tick_font, 110)
            last_tick = px

    if is_bar:
        baseline = y_position(0)
        draw.line((left, baseline, right, baseline), fill=grid)
        bar_width = min(160, slot * 0.8) / max(1, len(series))
    for index, item in enumerate(series):
        color = palette[index % len(palette)]
        previous = None
        for x, y in zip(item["x"], item["y"]):
            if not math.isfinite(y):
                previous = None
                continue
            px = x_positions[x if numeric_x else str(x)]
            py = y_position(y)
            if is_bar:
                px += (index - (len(series) - 1) / 2) * bar_width
                half = max(0, bar_width - 3) / 2
                draw.rectangle((px - half, min(py, baseline), px + half, max(py, baseline)), fill=color)
                value = f"{y:.4g}"
                if tick_font.getlength(value) <= bar_width:
                    write(value, px, py - 22 if y >= 0 else py + 5, tick_font, bar_width)
            else:
                if previous is not None:
                    draw.line((previous, (px, py)), fill=color, width=4)
                draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=color)
                previous = (px, py)

        if len(series) > 1:
            legend_width = (right - left) / legend_columns
            row, column = divmod(index, legend_columns)
            lx, ly = left + column * legend_width, 716 + row * 30
            draw.rectangle((lx, ly, lx + 14, ly + 14), fill=color)
            write(item["label"], lx + 24, ly, tick_font, legend_width - 38, align=0)

    image.save(path, format=image_format, dpi=(dpi, dpi))
    return {
        "output": str(path.resolve()),
        "format": extension.lstrip("."),
        "kind": kind,
        "series_count": len(series),
        "points": sum(len(s["x"]) for s in series),
        "renderer": "pillow",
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
        xlabel=xlabel or x,
        ylabel=ylabel or y,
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
