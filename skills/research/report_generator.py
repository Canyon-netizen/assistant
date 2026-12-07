r"""report_generator skill — 扫描实验产物生成大纲，再渲染成报告。

依赖 pyyaml（pip install pyyaml）。

三个 action：
1. outline：扫描 runs/ 目录按用途分类，归到 setup/results/figures/discussion/
   conclusion 五节骨架，缺数据标 missing，不静默删除。
2. render：读 outline YAML 并渲染为 Markdown 报告（CSV → 表格，图片内嵌）。
3. generate：读取目录中的实际材料，生成正文和携带材料快照的 ZIP。

v1.0.0: render
v1.1.0: outline（扫描 + 大纲 + 骨架渲染）
v1.2.0: generate（实际材料正文、来源摘要与可下载材料包）
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

SKILL_NAME = "report_generator"
SKILL_VERSION = "1.2.0"

# 支持的图片后缀
FIG_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf"}
TABLE_SUFFIXES = {".csv", ".tsv"}
TEXT_SUFFIXES = {".md", ".txt", ".json"}  # 普通 .json 也归 notes
CONFIG_NAMES = {"config.yaml", "config.yml", "benchmark.yaml"}

# 大纲的固定章节骨架：id → 标题
SCIENTION_SECTIONS: List[Dict[str, str]] = [
    {"id": "setup", "title": "实验设置"},
    {"id": "results", "title": "主要结果"},
    {"id": "figures", "title": "图表"},
    {"id": "discussion", "title": "分析与讨论"},
    {"id": "conclusion", "title": "结论"},
]


def scan_results(root: str, *, limit=None, warnings=None, exclude=()) -> Dict[str, List[Dict[str, Any]]]:
    """扫描实际文件；generate 模式显式限制条数，不跟随符号链接目录。"""
    from core.report_delivery import MAX_SOURCE_BYTES
    base = Path(root).expanduser()
    if not base.exists(): raise FileNotFoundError(f"结果目录不存在: {base}")
    if not base.is_dir(): raise ValueError(f"结果路径不是目录: {base}")
    buckets = {key: [] for key in ('metrics', 'tables', 'figures', 'configs', 'notes')}
    skipped = set(exclude); selected = visited = 0
    def warn(message):
        if warnings is not None: warnings.append(message)
    def walk_error(error):
        if warnings is None: raise error
        warn(f'目录未能完整读取：{error}')
    for folder, dirs, names in os.walk(base, followlinks=False, onerror=walk_error):
        visited += 1
        if limit is not None and visited > 10000:
            warn('目录扫描超过 10000 项，后续材料未读取'); return buckets
        if limit is not None:
            for directory in dirs:
                if Path(folder, directory).is_symlink(): warn(f'符号链接目录未递归读取：{Path(folder,directory).relative_to(base)}')
        dirs[:] = sorted(d for d in dirs if not Path(folder, d).is_symlink()
                         and not (limit is not None and re.fullmatch(r'materials-[a-f0-9]{32}', d)))
        for name in sorted(names):
            f = Path(folder, name); relative = f.relative_to(base).as_posix()
            if relative in skipped: continue
            visited += 1
            if limit is not None and visited > 10000:
                warn('目录扫描超过 10000 项，后续材料未读取'); return buckets
            suffix = f.suffix.lower()
            category = ('metrics' if suffix == '.json' and 'metric' in name.lower() else
                        'tables' if suffix in TABLE_SUFFIXES else 'figures' if suffix in FIG_SUFFIXES else
                        'configs' if name in CONFIG_NAMES else 'notes' if suffix in TEXT_SUFFIXES else None)
            if not category: continue
            if limit is not None and selected >= limit:
                warn(f'材料扫描超过 {limit} 项，后续材料未读取'); return buckets
            try: size = f.lstat().st_size
            except OSError as exc: size = None; warn(f'{relative}：{exc}')
            item = {'path': relative, 'size_bytes': size}
            if category == 'metrics':
                item['keys'] = []
                # 不在扫描阶段读取越界符号链接或无界 JSON。
                try:
                    if f.is_file() and f.resolve().is_relative_to(base.resolve()) and size is not None and size <= MAX_SOURCE_BYTES:
                        with f.open('rb') as stream: raw = stream.read(MAX_SOURCE_BYTES + 1)
                        if len(raw) <= MAX_SOURCE_BYTES:
                            payload = json.loads(raw)
                            if isinstance(payload, dict): item['keys'] = sorted(payload)
                except (OSError, ValueError, RuntimeError): pass
            buckets[category].append(item); selected += 1
    return buckets


def build_outline(
    inventory: Dict[str, List[Dict[str, Any]]],
    title: str = "实验报告",
    root: Optional[str] = None,
) -> Dict[str, Any]:
    """按固定骨架生成大纲；没有数据源的章节标 missing 而不是删除。

    Args:
        inventory: scan_results() 的返回
        title: 报告标题
        root: 产物根目录（仅写入大纲元数据，不参与匹配）
    """
    def section(sid: str, stitle: str, sources: List[Dict[str, Any]],
                status_when_empty: str) -> Dict[str, Any]:
        return {
            "id": sid,
            "title": stitle,
            "sources": sources,
            "status": "ok" if sources else status_when_empty,
        }

    sections = [
        section("setup", "实验设置",
                inventory["configs"], "missing"),
        section("results", "主要结果",
                inventory["metrics"] + inventory["tables"], "missing"),
        section("figures", "图表",
                inventory["figures"], "missing"),
        section("discussion", "分析与讨论",
                inventory["notes"], "manual"),
        section("conclusion", "结论",
                [], "manual"),
    ]
    return {
        "title": title,
        "root": root,
        "sections": sections,
        "assets_total": sum(len(v) for v in inventory.values()),
        "missing": [s["id"] for s in sections if s["status"] == "missing"],
    }


def render_outline_markdown(outline: Dict[str, Any]) -> str:
    """大纲 → markdown 骨架：数据源写成 HTML 注释，正文留 TODO 占位。

    Args:
        outline: build_outline() 的返回
    """
    lines = [f"# {outline['title']}", ""]
    for s in outline["sections"]:
        lines += [f"## {s['title']}", ""]
        if s["status"] == "missing":
            lines += [
                f"<!-- 缺少数据源：请先补齐 {s['id']} 的产物 -->",
                "",
            ]
            continue
        for src in s["sources"]:
            lines.append(f"<!-- source: {src['path']} -->")
        lines += ["_TODO: 待 report_generator render 填充_", ""]
    return "\n".join(lines)


def load_outline(path: str) -> Dict[str, Any]:
    """读 outline YAML；结构不合法时抛 ValueError。"""
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"outline 文件不存在: {p}")

    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"outline YAML 解析失败: {e}")

    if not isinstance(data, dict):
        raise ValueError(f"outline 必须是 mapping 类型: {path}")
    if "sections" not in data:
        raise ValueError(f"outline 缺少 'sections' 字段: {path}")

    return data


def _table_markdown(csv_path: Path, max_rows: int = 30) -> str:
    """有界 CSV/TSV 转表格；只呈现原值，超长与失败明确显示。"""
    from core.report_delivery import MAX_SOURCE_BYTES
    from core.report_compose import table_text
    try:
        with csv_path.open('rb') as stream: raw = stream.read(MAX_SOURCE_BYTES + 1)
        if len(raw) > MAX_SOURCE_BYTES: return '_（表超过 2 MiB，未读取）_'
        return table_text(raw.decode('utf-8-sig'), '\t' if csv_path.suffix.lower()=='.tsv' else ',', max_rows)[0]
    except (OSError, ValueError, csv.Error, UnicodeError):
        return '_（CSV/TSV 解析失败）_'


def export_pdf(md_path: str) -> tuple[Optional[str], Optional[str]]:
    """pandoc 转 PDF；未安装时返回 warning，不抛异常。"""
    if not shutil.which("pandoc"):
        return None, "未找到 pandoc，仅保留 markdown（brew install pandoc 后可出 PDF）"

    md_p = Path(md_path)
    pdf_path = str(md_p.with_suffix(".pdf"))

    try:
        proc = subprocess.run(
            ["pandoc", str(md_p), "-o", pdf_path, "--pdf-engine=xelatex"],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "pandoc 执行超时（>300s）"
    except Exception as e:
        return None, f"pandoc 执行失败: {e}"

    if proc.returncode != 0:
        stderr = proc.stderr.strip().splitlines()
        msg = stderr[-1] if stderr else "unknown"
        return None, f"pandoc 失败: {msg}"

    return pdf_path, None


def render_report(
    outline: Dict[str, Any],
    root: str,
    output: str = "report.md",
    formats: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """按 outline 渲染 markdown；表格填充、图表内嵌，缺数据写占位。

    Args:
        outline: load_outline() 返回的结构
        root: 产物根目录（outline 里路径相对它解析）
        output: 输出文件名
        formats: 额外格式（仅支持 md，当前版本 PDF 需手动调用 export_pdf）
    """
    from core.report_compose import compose_report
    out_path = Path(output).expanduser()
    result = compose_report(outline, root, output_parent=out_path.absolute().parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(result['markdown'], encoding='utf-8')
    warnings = result['warnings'] or []
    unsupported = [f for f in (formats or []) if f != 'md']
    if unsupported:
        warnings.append(f"未生成格式 {', '.join(unsupported)}：当前 render 只落地 markdown；需要 PDF 请先安装 pandoc 后调用 export_pdf()")
    return {**result, 'output':str(out_path), 'formats_written':['md'],
            'formats_requested':list(formats) if formats else ['md'], 'warnings':warnings or None}


def run(
    action: str = "outline",
    root: Optional[str] = None,
    title: str = "实验报告",
    output: Optional[str] = None,
    outline: Optional[str] = None,
    formats: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """统一入口：outline | render | generate。

    Args:
        action: outline（扫描生成大纲）/ render（按大纲渲染 markdown）
        root: 实验产物根目录（outline 必填）
        title: outline 模式下的报告标题
        output: outline 时大纲输出路径（.yaml 或 .md）；render 时 markdown 文件名
        outline: render 模式必填的 outline YAML 路径
        formats: render 模式额外格式（仅 md 当前可用）
    """
    if action == 'generate':
        from core.report_delivery import MAX_SOURCES, save_report_bundle
        from core.report_compose import compose_report
        if not root: return {'error':'generate 动作需要结果目录 root'}
        if output and Path(output).suffix.lower() != '.md':
            return {'error':'generate 的输出须为 .md 报告文件'}
        warnings = []
        try:
            base = Path(root).expanduser().resolve(strict=True)
            exclude = []
            if output:
                target = Path(output).expanduser().absolute()
                if target.is_relative_to(base): exclude = [target.relative_to(base).as_posix(), target.with_suffix('.zip').relative_to(base).as_posix()]
            inventory = scan_results(str(base), limit=MAX_SOURCES, warnings=warnings, exclude=exclude)
            if not any(inventory.values()): return {'error':'结果目录里没有可读取的产物文件；请先提供实际实验材料'}
            data = build_outline(inventory, title=title, root=str(base))
            result = compose_report(data, str(base), portable=True)
        except (OSError, ValueError, RuntimeError) as exc:
            return {'error':str(exc)}
        result['title'] = title
        result['assets_total'] = data['assets_total']
        result['missing'] = data['missing']
        warnings += result['warnings'] or []
        result['formats_requested'] = list(formats) if formats else ['md']
        unsupported = [str(f) for f in (formats or []) if f != 'md']
        if unsupported: warnings.append('未生成格式 '+', '.join(unsupported)+'：generate 当前交付 Markdown 与原始材料 ZIP')
        if warnings:
            result['markdown'] += '\n\n扫描与读取限制：\n' + '\n'.join('- '+w for w in warnings)
        if output:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(result['markdown'], encoding='utf-8')
                result['output'] = str(target.resolve())
                result['formats_written'] = ['md']
                try: result['bundle_path'] = save_report_bundle(target, result['report_delivery'])
                except (OSError, ValueError, RuntimeError) as exc: warnings.append('报告材料包未保存：'+str(exc))
            except OSError as exc: warnings.append('报告文件未保存：'+str(exc))
        result['warnings'] = warnings or None
        return result

    if action == "outline":
        if not root:
            return {"error": "outline 动作需要 --root 参数"}
        base = Path(root).expanduser()
        if base.exists() and not base.is_dir():
            # 修复前：传进来一个普通文件时 base.exists() 为真，
            # scan_results 照样扫出 0 个产物 → assets_total=0、3 个章节 missing，
            # 但返回值是一份结构完整的大纲 + markdown，引擎判 ok。
            # 「路径写错了」和「确实没有产物」在返回值里长得一样。
            return {"error": f"结果路径不是目录（收到的是文件）: {base}"}
        try:
            inventory = scan_results(root)
        except FileNotFoundError as e:
            return {"error": str(e)}
        # 目录存在但一个产物文件都没有 = 调用方多半指错了路径。
        # 目录里有文件、只是缺 config.yaml/metrics 这类章节 → 保持现状，
        # 由 sections[].status="missing" 如实表达。
        if not any(inventory.values()):
            return {
                "error": (
                    f"结果目录里没有任何产物文件: {base} —— "
                    "目录存在但是空的，请确认路径指向实验输出目录"
                ),
            }
        result = build_outline(inventory, title=title, root=root)
        result["markdown"] = render_outline_markdown(result)
        result["outline_yaml"] = yaml.safe_dump(
            {
                "title": result["title"],
                "root": result["root"],
                "sections": result["sections"],
                "assets_total": result["assets_total"],
                "missing": result["missing"],
            },
            allow_unicode=True, sort_keys=False,
        )
        if output:
            out_path = Path(output).expanduser()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if out_path.suffix.lower() in {".yaml", ".yml"}:
                out_path.write_text(result["outline_yaml"], encoding="utf-8")
            else:
                # 默认 .md 写 markdown 骨架
                out_path.write_text(result["markdown"], encoding="utf-8")
            result["output"] = str(out_path)
        return result

    if action == "render":
        if not outline:
            return {"error": "render 动作需要 --outline 参数"}
        try:
            data = load_outline(outline)
        except (FileNotFoundError, ValueError) as e:
            return {"error": str(e)}
        # render 时 root 默认从 outline 里取，兜底用当前目录
        render_root = root or data.get("root") or "."
        try:
            return render_report(data, render_root, output=output or "report.md", formats=formats)
        except (OSError, ValueError, RuntimeError) as exc:
            return {'error':str(exc)}

    return {
        "error": f"未知 action: {action}",
        "valid_actions": ["outline", "render", "generate"],
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument(
        "--action",
        default="outline",
        choices=["outline", "render", "generate"],
        help="outline = 大纲; render = 按大纲渲染; generate = 实际材料正文与材料包"
    )
    # outline 专属
    ap.add_argument("--root", help="实验产物目录（outline / generate 必填）")
    ap.add_argument("--title", default="实验报告", help="报告标题")
    ap.add_argument("--output", help="大纲输出路径（.yaml/.md）或 render 的 markdown 文件名")

    # render 专属
    ap.add_argument("--outline", help="render 模式下的 outline YAML 路径")
    ap.add_argument(
        "--formats",
        nargs="+",
        choices=["md", "pdf"],
        help="render 模式额外输出格式"
    )

    args = ap.parse_args()
    result = run(
        action=args.action,
        root=args.root,
        title=args.title,
        output=args.output,
        outline=args.outline,
        formats=args.formats,
    )

    if "error" in result:
        print(f"❌ {result['error']}")
        return

    if args.action == "outline":
        print(f"📋 大纲已生成: {result['title']}")
        print(f"   扫描产物: {result['assets_total']} 个")
        if result["missing"]:
            print(f"   ⚠️  缺失章节: {', '.join(result['missing'])}")
        else:
            print("   ✅ 所有章节均有数据源")
        if "output" in result:
            print(f"   已写入: {result['output']}")
    else:
        print(f"报告已整理: {result.get('output') or '返回 Markdown，未另写文件'}")
        if result.get('bundle_path'): print(f"材料包: {result['bundle_path']}")
        print(f"   章节: {result['sections_rendered']} | 占位: {result['placeholders']}")
        if result.get("warnings"):
            print("\n⚠️  警告:")
            for w in result["warnings"]:
                print(f"   - {w}")


if __name__ == "__main__":
    main()
