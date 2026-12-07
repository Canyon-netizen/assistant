"""experiment_compare skill — 跨论文指标对比表归一化与渲染。

依赖 pdf_parser 抽取表格内容，然后：
1. 解析数字（处理千分位、百分号）
2. 归一化指标名（BLEU/bleu/Bleu → bleu）
3. 构建 metric × method 矩阵
4. 渲染为 Markdown 或 LaTeX booktabs
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

SKILL_NAME = "experiment_compare"
SKILL_VERSION = "1.1.0"

# 常见指标别名表（小写）
DEFAULT_ALIASES: Dict[str, List[str]] = {
    "bleu": ["bleu", "bleu-4", "b-4", "bleu4", "bleu_score"],
    "accuracy": ["accuracy", "acc", "acc.", "准确率", "正确率"],
    "f1": ["f1", "f-1", "f1-score", "f1 score", "f1score"],
    "perplexity": ["perplexity", "ppl", "困惑度"],
    "rouge-l": ["rouge-l", "rouge_l", "rouge-l", "rouge l", "rouge"],
    "rouge-1": ["rouge-1", "rouge_1", "rougel"],
    "rouge-2": ["rouge-2", "rouge_2", "rouge2"],
    "wer": ["wer", "word error rate", "word-error-rate"],
    "cer": ["cer", "char error rate", "char-error-rate"],
    "map": ["map", "mean average precision", "mean-ap"],
    "auc": ["auc", "area under curve", "roc-auc", "auroc"],
    "psnr": ["psnr"],
    "ssim": ["ssim"],
    "loss": ["loss", "loss value", "training loss"],
    "mse": ["mse", "mean squared error"],
    "mae": ["mae", "mean absolute error"],
    "em": ["em", "exact match", "exact-match"],
    "latency": ["latency", "inference time", "latency_ms", "ms"],
}

DOWN_IS_BETTER: Set[str] = {"perplexity", "wer", "cer", "loss", "mse", "mae", "latency"}

# 匹配数字字符串（含千分位逗号、百分号）
_VALUE_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def _parse_value(raw: str) -> Optional[float]:
    """把 '1,234.5' / '28.4%' / '0.912' 解析成 float；无数字返回 None。

    规则：
    - 逗号作为千分位分隔符处理（1,234.5 → 1234.5）
    - 百分号去掉但不转换（28.4% → 28.4）
    - 只取第一个匹配的数字
    """
    m = _VALUE_RE.search(str(raw or "").strip())
    if not m:
        return None
    try:
        num_str = m.group(0).replace(",", "")
        return float(num_str)
    except ValueError:
        return None


def _canonical_metric(name: str, aliases: Optional[Dict[str, List[str]]] = None) -> str:
    """表头 → 规范指标名；未命中别名时返回小写原文（去首尾空格）。

    aliases 全量替换 DEFAULT_ALIASES，而不是合并。
    """
    merged = dict(DEFAULT_ALIASES)
    merged.update(aliases or {})

    low = re.sub(r"\s+", " ", (name or "").strip().lower())
    for canon, cands in merged.items():
        if low in cands or any(c in low for c in cands):
            return canon
    return low


def _best_value(values: List[float], metric: str, higher_is_better: Optional[List[str]] = None) -> Optional[float]:
    """返回某指标的"最优值"，用于加粗标记。"""
    if not values:
        return None
    better = higher_is_better or []
    better_set = {m.lower() for m in better}
    if metric.lower() in DOWN_IS_BETTER:
        return min(values)
    elif metric.lower() in better_set:
        return max(values)
    else:
        # 默认按"越大越好"，但不加粗（因为方向不明确）
        return max(values)


def _header_rows(table: Dict[str, Any]) -> tuple[List[str], List[List[str]]]:
    """取出表格的 (表头, 数据行)。

    pdf_parser 抽出来的表并不带 header/rows，而是带 `csv`（table_format="csv"）
    或 `markdown` 字符串。之前这里只读 header/rows，两者恒为 None，于是
    明明 table_count=1 却永远拼出空对比表（实测真实 PDF：matrix 恒为 {}）。
    两种形态都认。
    """
    header = table.get("header")
    rows = table.get("rows")
    if header is not None or rows is not None:
        return list(header or []), [list(r) for r in (rows or [])]

    import csv as _csv
    import io as _io

    raw_csv = table.get("csv")
    if raw_csv:
        parsed = [
            [c.strip() for c in rec]
            for rec in _csv.reader(_io.StringIO(str(raw_csv)))
            if any(c.strip() for c in rec)
        ]
        return (parsed[0] if parsed else []), parsed[1:]

    md = table.get("markdown")
    if md:
        grid = [
            [c.strip() for c in line.strip().strip("|").split("|")]
            for line in str(md).splitlines()
            if line.strip().startswith("|")
        ]
        grid = [g for g in grid if not all(set(c) <= set("-: ") for c in g)]
        return (grid[0] if grid else []), grid[1:]

    return [], []


def _paper_label(raw: str) -> str:
    """表格的「这篇是哪篇」标签 —— 保住论文 id 里的点。

    剥的只是**目录部分**（`/var/fx/a.pdf` → `a.pdf`）；
    扩展名也只在「点后面那一段是已知扩展名」时才剥，
    否则 `2305.16291v1` 会被砍成 `2305`。
    """
    s = str(raw or "").strip() or "unknown"
    base = s.replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, ext = base.rpartition(".")
    if dot and ext.lower() in {"pdf", "html", "htm", "txt", "csv", "md"}:
        return stem
    return base


def normalize_tables(
    tables: List[Dict[str, Any]],
    metric_aliases: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """表格列表 → metric → method → {raw, value, paper}。

    同一 paper 的同一 method 多次上报同一 metric 时取数值最大的。
    """
    merged = dict(DEFAULT_ALIASES)
    merged.update(metric_aliases or {})

    matrix: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for table in tables:
        header, rows = _header_rows(table)
        # ⚠ 这里**不能**用 `Path(...).stem`：论文 id 全都带点
        #   （arXiv 是 `2305.16291v1`，DOI 是 `10.1101/2025.11.14.688412v3`），
        #   `Path("2305.16291v1").stem` 会砍掉 `.16291v1` 只剩 `2305`
        #   —— 不同论文的显示名于是撞车（2607.x 与 2305.x 都变成 `2607`/`2305`
        #   这种四位前缀），对比表上两列同名。
        #   实测（2026-10-03）：`2305.16291v1` 在产物里显示成 `2305`。
        #   真正需要剥掉的是路径的**目录部分**，而且是**最后一个点之前**的
        #   扩展名只在它确实是文件扩展名时才剥。
        paper = _paper_label(table.get("paper") or table.get("paper_ref") or "unknown")
        metrics = [_canonical_metric(h, merged) for h in header]
        for row in rows:
            if not row:
                continue
            method = str(row[0]).strip() if row else "unknown"
            if not method or method == "unknown":
                continue
            for idx, cell in enumerate(row[1:], start=1):
                if idx >= len(metrics):
                    continue
                metric = metrics[idx]
                if not metric:
                    continue
                value = _parse_value(cell)
                if value is None:
                    continue
                slot = matrix.setdefault(metric, {}).setdefault(method, {
                    "raw": cell, "value": value, "paper": paper,
                })
                if value > float(slot["value"]):
                    slot.update({"raw": cell, "value": value, "paper": paper})
    return matrix


def render_markdown(
    matrix: Dict[str, Dict[str, Dict[str, Any]]],
    precision: int = 2,
    higher_is_better: Optional[List[str]] = None,
) -> str:
    """metric × method 的 markdown 表格，最优值加粗（仅方向明确的指标）。"""
    if not matrix:
        return "| Metric | |\n|---|---|\n"

    metrics = list(matrix.keys())
    methods = sorted({m for paper in matrix.values() for m in paper})

    lines = [
        "| Method | " + " | ".join(metrics) + " |",
        "|" + "---|" * (len(metrics) + 1),
    ]
    for method in methods:
        cells = []
        for metric in metrics:
            per_paper = matrix[metric]
            entry = per_paper.get(method)
            if not entry:
                cells.append("-")
                continue
            text = f"{entry['value']:.{precision}f}"
            all_values = [e["value"] for e in per_paper.values()]
            best = _best_value(all_values, metric, higher_is_better)
            if best is not None and entry["value"] == best:
                text = f"**{text}**"
            cells.append(text)
        lines.append(f"| {method} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def render_latex(
    matrix: Dict[str, Dict[str, Dict[str, Any]]],
    caption: str = "Experiment comparison",
    label: str = "tab:compare",
    precision: int = 2,
    higher_is_better: Optional[List[str]] = None,
) -> str:
    """booktabs 风格的 LaTeX 表格（需要 \\usepackage{booktabs}）。"""
    if not matrix:
        return (
            "% Empty comparison table\n"
            "\\begin{table}[t]\n  \\centering\n"
            "  \\caption{Empty comparison}\n"
            "  \\begin{tabular}{lc}\n    \\toprule\n"
            "    Method & - \\\\\n    \\midrule\n    \\bottomrule\n"
            "  \\end{tabular}\n\\end{table}\n"
        )

    metrics = list(matrix.keys())
    methods = sorted({m for paper in matrix.values() for m in paper})
    cols = "l" + "c" * len(matrix)

    body = [
        f"\\begin{{table}}[t]",
        "  \\centering",
        f"  \\caption{{{caption}}}",
        f"  \\label{{{label}}}",
        f"  \\begin{{tabular}}{{{cols}}}",
        "    \\toprule",
        f"    Method & " + " & ".join(metrics) + " \\\\",
        "    \\midrule",
    ]
    for method in methods:
        cells = []
        for metric in metrics:
            per_paper = matrix[metric]
            entry = per_paper.get(method)
            if entry:
                cells.append(f"{entry['value']:.{precision}f}")
            else:
                cells.append("-")
        body.append(f"    {method} & " + " & ".join(cells) + " \\\\")
    body += ["    \\bottomrule", "  \\end{tabular}", "\\end{table}"]
    return "\n".join(body) + "\n"


def _resolve_paper(ref: str) -> tuple:
    """把用户给的一个「论文」解析成 `(source, value, 显示名)`。

    ## 为什么要这一步（2026-10-03 实测）

    原来 `run()` 只认**本地 PDF 路径**，于是这个 skill 在论文库这条路上
    **拿不到输入**：真实库 837 篇论文的 `pdf_path` **全是空字符串**
    （`os.path.isfile` 命中 0/837），而 834 篇有 `url`，
    形如 `https://arxiv.org/pdf/2305.16291v1` —— **直接的 PDF 链接**。

    结果是：用户在论文库挑两篇点「对比」，skill 只回一句
    「文件不存在: 2305.16291v1」；而首页明确写着
    「本地科研助手 · 论文检索 · **实验对比** · 引用核查」。
    **宣称了能力，输入却在库里不存在。**

    接受三种写法，按这个顺序试：
      1. 已存在的本地路径        → `("file_path", 路径)`
      2. `http(s)://` 开头的 URL → `("url", URL)`
      3. 论文 id（如 `2305.16291v1`）→ 查 `papers.url`，
         有 URL 用 URL；**没有就明说「库里没有这篇的 PDF 地址」**，
         绝不猜一个 URL 去下载 —— 猜错下到的可能是完全无关的文档。
    """
    s = str(ref or "").strip()
    if not s:
        return ("", "", "")
    if s.startswith("http://") or s.startswith("https://"):
        return ("url", s, s.rsplit("/", 1)[-1] or s)
    try:
        if Path(s).exists():
            return ("file_path", s, Path(s).name)
    except OSError:
        pass        # 路径太长之类的，落到 id 分支
    url = _paper_url_from_db(s)
    if url:
        return ("url", url, s)
    return ("", "", s)


def _paper_url_from_db(paper_id: str) -> str:
    """从论文库查这篇的 PDF URL。查不到就是查不到，不猜。"""
    import sqlite3
    try:
        from app.backend.library import db_path
        db = db_path()
    except Exception:
        return ""
    if not db or not Path(db).is_file():
        return ""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        try:
            row = conn.execute(
                "SELECT url FROM papers WHERE id = ?", (paper_id,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return ""
    return str(row[0] or "").strip() if row else ""


def run(
    papers: List[str],
    pages: str = "all",
    min_numeric_cells: int = 3,
    format: str = "markdown",
    out: Optional[str] = None,
    metric_aliases: Optional[Dict[str, List[str]]] = None,
    higher_is_better: Optional[List[str]] = None,
    precision: int = 2,
) -> Dict[str, Any]:
    """跨论文指标对比。

    Args:
        papers: 每项可以是 **本地 PDF 路径**、**http(s) URL**，
               或**论文库里的论文 id**（如 `2305.16291v1`）
        pages: 页码范围
        min_numeric_cells: 表格至少需要多少个数值单元格
        format: json | markdown | latex
        out: 输出文件路径（可选）
        metric_aliases: 指标别名表（全量替换默认）
        higher_is_better: 方向为"越大越好"的指标列表（补充内置的 DOWN_IS_BETTER）
        precision: 数值保留小数位
    """
    from skills.research.pdf_parser import run as pdf_run

    tables: List[Dict[str, Any]] = []
    errors: List[str] = []

    for paper_ref in papers:
        source, value, label = _resolve_paper(paper_ref)
        if not source:
            errors.append(
                f"拿不到「{label}」的 PDF：既不是本地文件也不是 URL，"
                f"论文库里这篇也没有 pdf 地址。"
                f"（库里 837 篇的 pdf_path 实测全是空的，"
                f"只有 url 字段有 arXiv/bioRxiv 链接）")
            continue
        if source == "file_path" and not Path(value).exists():
            errors.append(f"文件不存在: {value}")
            continue
        try:
            result = pdf_run(
                source=source,
                source_value=value,
                pages=pages,
                extract=["tables"],
                # 要 csv 而不是 markdown：数值单元格要参与比较，markdown 是格式化文本
                table_format="csv",
            )
            for t in result.get("tables", []):
                t["paper"] = label
                t["paper_ref"] = str(paper_ref)
                tables.append(t)
        except Exception as e:
            errors.append(f"解析 {label} 失败: {e}")

    # min_numeric_cells 之前只是签名里的一个摆设（声明了但从没参与任何判断），
    # 这里真正用上：数值单元格太少的表多半是表头/图注被误认成表格，滤掉并记账。
    if min_numeric_cells > 0:
        kept: List[Dict[str, Any]] = []
        for t in tables:
            _, rows = _header_rows(t)
            cells = sum(
                1 for row in rows
                for cell in row[1:] if _parse_value(cell) is not None
            )
            if cells >= min_numeric_cells:
                kept.append(t)
            else:
                errors.append(
                    f"跳过 {Path(t.get('paper', '?')).name} 的一个表格："
                    f"数值单元格 {cells} < min_numeric_cells={min_numeric_cells}"
                )
        tables = kept

    if not tables:
        return {
            "errors": errors,
            "matrix": {},
            "markdown": render_markdown({}, precision=precision, higher_is_better=higher_is_better),
            "latex": render_latex({}, precision=precision, higher_is_better=higher_is_better),
            "best": {},
            "paper_count": len(papers),
            "table_count": 0,
            "status": "no_comparable_tables",
            "hint": (
                "没有抽到可用表格：检查 PDF 是否为扫描件（无文本层）、"
                "是否含三线表，或调低 min_numeric_cells"
            ),
        }

    matrix = normalize_tables(tables, metric_aliases=metric_aliases)

    # 计算每项最优
    best: Dict[str, str] = {}
    for metric, per_method in matrix.items():
        all_vals = [e["value"] for e in per_method.values()]
        if not all_vals:
            continue
        best_val = _best_value(all_vals, metric, higher_is_better)
        if best_val is not None:
            for method, entry in per_method.items():
                if entry["value"] == best_val:
                    best[metric] = method
                    break

    md = render_markdown(matrix, precision=precision, higher_is_better=higher_is_better)
    ltx = render_latex(matrix, precision=precision, higher_is_better=higher_is_better)

    result_obj: Dict[str, Any] = {
        "matrix": matrix,
        "markdown": md,
        "latex": ltx,
        "best": best,
        "paper_count": len(papers),
        "table_count": len(tables),
        "errors": errors,
    }
    if not matrix:
        # 抽到表但一个数值单元格都没解析出来：之前照样返回"成功"，
        # markdown 只是一张空表头，调用方无法区分"论文没数据"和"我们没读出来"。
        result_obj["status"] = "no_numeric_cells"
        result_obj["hint"] = (
            f"抽到 {len(tables)} 个表但没解析出任何数值；"
            f"检查指标列是否含千分位/百分号，或调低 min_numeric_cells"
        )

    if out:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if format == "markdown":
            out_path.write_text(md, encoding="utf-8")
        elif format == "latex":
            out_path.write_text(ltx, encoding="utf-8")
        else:
            import json
            out_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        result_obj["output_file"] = str(out_path)

    return result_obj


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--papers", nargs="+", required=True, help="PDF 路径列表")
    ap.add_argument("--pages", default="all", help="页码范围")
    ap.add_argument("--min-numeric-cells", dest="min_numeric_cells", type=int, default=3)
    ap.add_argument("--format", default="markdown", choices=["json", "markdown", "latex"])
    ap.add_argument("--out", help="输出文件路径")
    ap.add_argument("--higher-is-better", dest="higher_is_better", nargs="+",
                    help="越大越好的指标（补充内置列表）")
    ap.add_argument("--precision", type=int, default=2)
    args = ap.parse_args()

    result = run(
        papers=args.papers,
        pages=args.pages,
        min_numeric_cells=args.min_numeric_cells,
        format=args.format,
        out=args.out,
        higher_is_better=args.higher_is_better,
        precision=args.precision,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
