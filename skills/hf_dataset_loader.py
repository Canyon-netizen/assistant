r"""hf_dataset_loader skill — 封装 datasets.load_dataset，带优雅降级。

依赖 datasets（pip install 'datasets>=2.16'）。

支持 config / split / streaming / cache_dir / max_rows 参数，
把样本转成 JSON 安全的结构返回。

v1.1.0: 添加数据预览（列统计）和导出功能。
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_NAME = "hf_dataset_loader"
SKILL_VERSION = "1.2.0"

INSTALL_HINT = "需要 datasets 包：pip install 'datasets>=2.16'"
MIRROR_HINT = "下载失败可设 HF_ENDPOINT=https://hf-mirror.com 后重试"


def _jsonable(value: Any) -> Any:
    """numpy / PIL / datetime 等一律降级成 JSON 可序列化值。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "tolist"):  # numpy.ndarray / torch.Tensor
        return _jsonable(value.tolist())
    if hasattr(value, "__iter__") and not isinstance(value, (str, bytes)):
        return [_jsonable(v) for v in value]
    return str(value)


def load_dataset_rows(
    dataset: str,
    config_name: Optional[str] = None,
    split: str = "train",
    streaming: bool = False,
    cache_dir: Optional[str] = None,
    max_rows: int = 100,
) -> Dict[str, Any]:
    """加载数据集前 max_rows 行；streaming 用 take() 提前中断，不拉全量。"""
    max_rows = max(1, min(int(max_rows), 10_000))

    try:
        from datasets import load_dataset
    except ImportError:
        return {"error": INSTALL_HINT, "hint": MIRROR_HINT, "dataset": dataset, "split": split}

    try:
        ds = load_dataset(
            dataset,
            config_name,
            split=split,
            streaming=streaming,
            cache_dir=cache_dir,
        )

        features: Dict[str, str] = {}
        num_rows: Optional[int] = None

        if streaming:
            rows = [_jsonable(r) for r in ds.take(max_rows)]
            features = {k: str(v) for k, v in (ds.features or {}).items()}
            num_rows = None
        else:
            rows = [_jsonable(ds[i]) for i in range(min(max_rows, len(ds)))]
            features = {k: str(v) for k, v in ds.features.items()}
            num_rows = len(ds)

        return {
            "dataset": dataset,
            "config_name": config_name,
            "split": split,
            "num_rows": num_rows,
            "returned": len(rows),
            "columns": list(rows[0].keys()) if rows else list(features),
            "features": features,
            "rows": rows,
            "streaming": streaming,
        }

    except Exception as e:
        return {
            "error": f"加载失败: {type(e).__name__}: {e}",
            "hint": MIRROR_HINT,
            "dataset": dataset,
            "split": split,
        }


# ── 预览与统计 ───────────────────────────────────────────────────────────────


def _column_stats(rows: List[Dict[str, Any]], max_distinct: int = 1000) -> Dict[str, Dict[str, Any]]:
    """逐列统计：类型、非空率、去重数、数值范围/文本长度。"""
    stats: Dict[str, Dict[str, Any]] = {}
    if not rows:
        return stats

    for col in rows[0].keys():
        values = [r.get(col) for r in rows]
        non_null = [v for v in values if v is not None and v != ""]

        entry: Dict[str, Any] = {
            "non_null": round(len(non_null) / len(values), 4) if values else 0.0,
            "null_count": len(values) - len(non_null),
        }

        # 类型推断
        if non_null:
            first = non_null[0]
            entry["dtype"] = type(first).__name__
        else:
            entry["dtype"] = "unknown"

        # 去重数（用 json.dumps 处理不可哈希类型）
        try:
            distinct = {json.dumps(v, ensure_ascii=False, sort_keys=True) for v in non_null}
            entry["distinct"] = len(distinct) if len(distinct) < max_distinct else f">={max_distinct}"
        except (TypeError, ValueError):
            entry["distinct"] = "unknown"

        # 数值统计
        numbers = []
        for v in non_null:
            try:
                numbers.append(float(v))
            except (TypeError, ValueError):
                pass
        if numbers and len(numbers) == len(non_null):
            entry["min"] = round(min(numbers), 4)
            entry["max"] = round(max(numbers), 4)
            entry["avg"] = round(sum(numbers) / len(numbers), 4)

        # 文本长度统计
        texts = [v for v in non_null if isinstance(v, str)]
        if texts and len(texts) == len(non_null):
            lengths = sorted(len(t) for t in texts)
            entry["avg_len"] = round(sum(lengths) / len(lengths), 1)
            entry["max_len"] = max(lengths)
            entry["p50_len"] = lengths[len(lengths) // 2]

        stats[col] = entry
    return stats


def preview_dataset(rows: List[Dict[str, Any]], sample_n: int = 3) -> Dict[str, Any]:
    """预览结果：列统计 + 前 sample_n 条样本 + 空行告警。"""
    warnings: List[str] = []
    if not rows:
        warnings.append("数据集返回 0 行，请检查 split / config_name 是否正确")

    return {
        "row_count": len(rows),
        "stats": _column_stats(rows),
        "sample": rows[:sample_n],
        "warnings": warnings,
    }


# export_rows 支持的格式。**回显的 format 必须是实际写出的格式**，
# 不能像原来那样把调用方传的字符串原样抄回去。
SUPPORTED_EXPORT_FORMATS = ("jsonl", "json", "csv")


def _csv_cell(value: Any) -> str:
    """CSV 单个格子的字符串化。

    标量原样（bool 走 JSON 的 true/false，与 pandas 读回的类型一致），
    容器 / 对象走 json.dumps —— CSV 没有嵌套结构，不转就是信息丢失。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int, float)):
        return json.dumps(value) if isinstance(value, bool) else str(value)
    return json.dumps(_jsonable(value), ensure_ascii=False)


def export_rows(rows: List[Dict[str, Any]], path: str, fmt: str = "jsonl") -> Dict[str, Any]:
    """导出前 N 条。

    fmt 归一化（小写 + 去空白）后只接受 jsonl / json / csv，其余返回顶层 error。
    **修复**：原来 `if fmt == "jsonl": ... else: json.dumps(...)` 的 else
    吞掉了所有非 jsonl 的值（csv / xlsx / 打错的 "csvv" 全部落成 JSON 数组），
    返回值却原样回显 fmt。实测 export_format="csv" 写出 .csv 文件里装的是
    JSON 数组，csv.DictReader 读出一堆垃圾行且**零报错**，引擎判 ok ——
    声明与事实不符。下游拿到这份文件时已经晚了。

    csv 由标准库 csv 模块写：逗号 / 引号 / 换行自动转义（RFC 4180，CRLF 行尾），
    字段名取所有行 key 的并集（首次出现顺序），缺列补空串。
    编码统一 utf-8、**不带 BOM** —— 带 BOM 会让
    `csv.DictReader(open(..., encoding="utf-8"))` 的首个列名变成 "\\ufeffid"；
    要给 Excel 看请用 encoding="utf-8-sig" 读，或改用 jsonl。
    """
    p = Path(path).expanduser()
    norm = (fmt or "").strip().lower()
    if norm not in SUPPORTED_EXPORT_FORMATS:
        # 只返回 error / hint 两个键：路径和行数都不回显。
        # 回显 path（调用方自己传进来的）会让引擎把它当"实质产出"，
        # 把 failed 抬成 partial —— 而这里一个文件都没写出来。
        return {
            "error": (
                f"不支持的导出格式 {fmt!r}：只支持 "
                f"{' / '.join(SUPPORTED_EXPORT_FORMATS)}（未写出任何文件）"
            ),
            "hint": (
                f"如需 xlsx / parquet 等格式，请先导出 csv 或 jsonl，"
                f"再用 pandas / openpyxl 转换；可用格式见 "
                f"hf_dataset_loader.SUPPORTED_EXPORT_FORMATS"
            ),
        }

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if norm == "jsonl":
            body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
        elif norm == "json":
            body = json.dumps(rows, ensure_ascii=False, indent=2)
        else:
            fields: List[str] = []
            for r in rows:
                for k in r.keys():
                    if str(k) not in fields:
                        fields.append(str(k))
            if fields:
                buf = io.StringIO(newline="")
                writer = csv.DictWriter(
                    buf, fieldnames=fields, extrasaction="ignore", restval="",
                )
                writer.writeheader()
                for r in rows:
                    writer.writerow({str(k): _csv_cell(v) for k, v in r.items()})
                body = buf.getvalue().rstrip("\r\n")
            else:
                body = ""
        p.write_text(body + "\n", encoding="utf-8")
    except OSError as e:
        # 同样不回显 path：文件没写成，回显路径只会把 failed 抬成 partial。
        return {
            "error": f"导出失败: {e}",
            "hint": f"目标路径: {p}",
        }
    return {"path": str(p), "format": norm, "rows": len(rows), "encoding": "utf-8"}


def run(
    dataset: str,
    config_name: Optional[str] = None,
    split: str = "train",
    streaming: bool = False,
    cache_dir: Optional[str] = None,
    max_rows: int = 100,
    do_preview: bool = False,
    export_path: Optional[str] = None,
    export_format: str = "jsonl",
) -> Dict[str, Any]:
    """统一入口，加载 HuggingFace 数据集。

    Args:
        do_preview: 返回列统计和样本，不返回全部行
        export_path: 导出文件路径
        export_format: jsonl / json / csv（见 export_rows）
    """
    result = load_dataset_rows(
        dataset=dataset,
        config_name=config_name,
        split=split,
        streaming=streaming,
        cache_dir=cache_dir,
        max_rows=max_rows,
    )

    if "error" in result:
        return result

    rows = result.get("rows", [])

    if do_preview:
        result["preview"] = preview_dataset(rows)

    if export_path:
        export_result = export_rows(rows, export_path, export_format)
        result["exported"] = export_result
        if "error" in export_result:
            # 顶层 error：用户点名要导出文件，没导出出来就是没干成这一段。
            # 数据本身拿到了（rows 非空）→ 引擎判 partial，这个判定是对的：
            # 拿到了数据，但没交付文件。不放顶层就只剩 warnings 里的旁注。
            result["error"] = export_result["error"]
            result["hint"] = f"数据已加载（{len(rows)} 行），但导出失败；详见 exported.error"

    return result


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse
    import json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--dataset", required=True, help="dataset id（如 cais/mmlu）或本地目录")
    ap.add_argument("--config-name", dest="config_name", help="subset / config 名")
    ap.add_argument("--split", default="train", help="数据划分（默认 train）")
    ap.add_argument("--streaming", action="store_true", help="流式读取（不落盘）")
    ap.add_argument("--cache-dir", dest="cache_dir", help="覆盖缓存目录")
    ap.add_argument("--max-rows", dest="max_rows", type=int, default=100,
                    help="返回行数（1-10000）")
    ap.add_argument("--preview", action="store_true", help="显示列统计和样本")
    ap.add_argument("--export-path", dest="export_path", help="导出到文件")
    ap.add_argument("--export-format", dest="export_format", default="jsonl",
                    choices=list(SUPPORTED_EXPORT_FORMATS), help="导出格式")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = ap.parse_args()

    result = run(
        dataset=args.dataset,
        config_name=args.config_name,
        split=args.split,
        streaming=args.streaming,
        cache_dir=args.cache_dir,
        max_rows=args.max_rows,
        do_preview=args.preview,
        export_path=args.export_path,
        export_format=args.export_format,
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if "error" in result:
            print(f"❌ {result['error']}")
            if result.get("hint"):
                print(f"\U0001f4a1 {result['hint']}")
        else:
            print(f"✅ {result['dataset']}/{result['split']} - {result['returned']} 行已加载")
            if result.get("preview"):
                p = result["preview"]
                print(f"\n统计信息（{p['row_count']} 行）：")
                for col, stats in p["stats"].items():
                    dtype = stats.get("dtype", "?")
                    non_null = stats.get("non_null", 0)
                    print(f"  {col}: {dtype}, 非空率={non_null:.1%}")
            if result.get("exported"):
                e = result["exported"]
                print(f"\n已导出 {e['rows']} 行到 {e['path']}")


if __name__ == "__main__":
    main()
