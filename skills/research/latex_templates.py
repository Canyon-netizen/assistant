r"""latex_templates skill — 模板库索引 + 渲染到新项目目录。

依赖 pyyaml（pip install pyyaml）。

模板索引位于 skills/templates/index.yaml，支持 list / show / render 三个动作。
render：复制模板目录到目标目录，对文本后缀里的 {{var}} 占位符做替换，
未赋值的占位符保留原样并回报。

v1.0.0: list / show
v1.1.0: render
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

SKILL_NAME = "latex_templates"
SKILL_VERSION = "1.1.0"

SKILL_DIR = Path(__file__).resolve().parents[1]
DEFAULT_INDEX = SKILL_DIR / "templates" / "index.yaml"
REQUIRED_FIELDS = ("name", "kind", "path", "engine", "variables")

# 占位符正则：{{ var }} / {{var}}，变量名允许字母数字下划线
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
# 仅对这些后缀做文本替换；其他文件原样复制（PDF/图片避免编码破坏）
TEXT_SUFFIXES = {".tex", ".bib", ".cls", ".sty", ".md", ".txt", ".yaml", ".yml"}


def load_index(index_path: Optional[str] = None) -> Dict[str, Any]:
    """读索引并校验必填字段；索引缺失时返回空表而不是抛异常。"""
    path = Path(index_path).expanduser() if index_path else DEFAULT_INDEX
    if not path.exists():
        return {
            "error": f"找不到模板索引 {path}",
            "templates": [],
            "index": str(path),
        }

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        return {
            "error": f"YAML 解析失败: {e}",
            "templates": [],
            "index": str(path),
        }

    root = path.parent / str(data.get("templates_dir", "."))
    templates = data.get("templates") or []

    for tpl in templates:
        missing = [f for f in REQUIRED_FIELDS if not tpl.get(f)]
        if missing:
            tpl["_invalid"] = f"缺少字段: {', '.join(missing)}"
        elif not (root / str(tpl.get("path", ""))).is_dir():
            tpl["_invalid"] = f"模板目录不存在: {root / str(tpl['path'])}"

    return {
        "index": str(path),
        "templates_dir": str(root.resolve()),
        "templates": templates,
    }


def find_templates(
    kind: Optional[str] = None,
    index_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按 kind（paper/report/resume/slides）过滤，跳过无效条目。"""
    data = load_index(index_path)
    templates = [t for t in data.get("templates", []) if "_invalid" not in t]
    if kind:
        templates = [t for t in templates if t.get("kind") == kind]
    return templates


def get_template(name: str, index_path: Optional[str] = None) -> Dict[str, Any]:
    """按名字取一个模板定义。"""
    data = load_index(index_path)
    for tpl in data.get("templates", []):
        if tpl.get("name") == name:
            if "_invalid" in tpl:
                return {"error": f"模板 {name} 无效: {tpl['_invalid']}"}
            return tpl
    return {"error": f"没有名为 {name} 的模板"}


def list_templates(
    kind: Optional[str] = None,
    index_path: Optional[str] = None,
) -> Dict[str, Any]:
    """列出模板，并如实报告索引的完整性。

    早期实现直接把 load_index() 的 error 吞掉、把无效条目过滤干净后只报
    count=0，导致「索引声明了 6 个模板但目录全丢了」和「本来就没有模板」
    对外表现完全一样，提示具有误导性。这里改为区分四态：

    - ``index_unavailable``：索引文件读不到（不存在 / YAML 解析失败），带 error
    - ``empty_index``：索引可读但一条模板都没声明
    - ``all_invalid``：声明了 N 个，但 N 个全部无效
    - ``partial_invalid`` / ``ok``：部分无效 / 全部有效

    只增字段、不改已有键的语义：``count`` 仍是「有效模板数」且恒等于
    ``len(templates)``，``templates`` 仍是过滤后的有效条目列表。
    """
    data = load_index(index_path)
    if "error" in data:
        return {
            "error": data["error"],
            "index": data.get("index"),
            "status": "index_unavailable",
            "count": 0,
            "templates": [],
        }

    all_templates = data.get("templates", [])
    # 与 find_templates 保持同一套过滤语义：先按 kind 筛，再去掉 _invalid
    declared = [t for t in all_templates if not kind or t.get("kind") == kind]
    valid = [t for t in declared if "_invalid" not in t]
    invalid = [
        {
            "name": t.get("name", "<未命名>"),
            "kind": t.get("kind"),
            "path": t.get("path"),
            "reason": t["_invalid"],
        }
        for t in declared
        if "_invalid" in t
    ]

    if not declared:
        status = "empty_index"
    elif not valid:
        status = "all_invalid"
    elif invalid:
        status = "partial_invalid"
    else:
        status = "ok"

    result: Dict[str, Any] = {
        "index": data.get("index"),
        "templates_dir": data.get("templates_dir"),
        "kind": kind,
        "status": status,
        "count": len(valid),
        "templates": valid,
        "declared_count": len(declared),
        "index_template_count": len(all_templates),
        "invalid": invalid,
    }

    if invalid:
        names = ", ".join(f"{i['name']}({i['reason']})" for i in invalid)
        if not valid:
            result["error"] = (
                f"索引声明了 {len(declared)} 个模板，但全部无效：{names}；"
                f"模板目录缺失或索引字段不完整，请检查 {data.get('templates_dir')}"
            )
        else:
            result["warning"] = (
                f"索引声明 {len(declared)} 个模板，其中 {len(invalid)} 个无效已隐藏：{names}"
            )
    return result


def run(
    action: str = "list",
    template: Optional[str] = None,
    kind: Optional[str] = None,
    index_path: Optional[str] = None,
    out_dir: Optional[str] = None,
    vars: Optional[Dict[str, str]] = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """统一入口：list | show | render。

    Args:
        action: list（列出模板）/ show（查看详情）/ render（渲染到目录）
        template: 模板名（show / render 动作必填）
        kind: 按类型过滤（paper/report/resume/slides）
        index_path: 索引路径
        out_dir: render 的目标目录
        vars: 占位符变量表
        overwrite: render 时允许写入非空目录
        dry_run: render 时只列文件不落盘
    """
    if action == "list":
        return list_templates(kind=kind, index_path=index_path)
    if action == "show":
        if not template:
            return {"error": "show 动作需要 --template 参数"}
        return get_template(template, index_path=index_path)
    if action == "render":
        if not template:
            return {"error": "render 动作需要 --template 参数"}
        if not out_dir:
            return {"error": "render 动作需要 --out-dir 参数"}
        return render_template(
            template=template,
            out_dir=out_dir,
            variables=vars,
            index_path=index_path,
            overwrite=overwrite,
            dry_run=dry_run,
        )
    return {
        "error": f"未知 action: {action}",
        "valid_actions": ["list", "show", "render"],
    }


# ──────────────────────── render (B-014-2) ────────────────────────


def _substitute(text: str, variables: Dict[str, str]) -> Tuple[str, List[str]]:
    """把 {{var}} 换成值；返回 (新文本, 未赋值的变量名列表)。

    未赋值的占位符保留原样，让用户能一眼搜到——比替换成空串更安全，
    因为空串会让 \\author{} 等命令编译失败。
    """
    missing: List[str] = []

    def repl(match: "re.Match[str]") -> str:
        key = match.group(1)
        if key in variables:
            return str(variables[key])
        missing.append(key)
        return match.group(0)

    new_text = PLACEHOLDER_RE.sub(repl, text)
    # 去重且按出现顺序稳定
    seen: Dict[str, bool] = {}
    for name in missing:
        seen[name] = True
    return new_text, list(seen.keys())


def render_template(
    template: str,
    out_dir: str,
    variables: Optional[Dict[str, str]] = None,
    index_path: Optional[str] = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """复制模板目录并替换文本文件里的占位符。

    Args:
        template: 模板名（必须存在于索引）
        out_dir: 渲染目标目录；不存在则创建，存在且非空需 overwrite=true
        variables: 占位符 -> 值 的映射；缺省按模板声明的变量名保留原样
        index_path: 索引路径覆盖
        overwrite: 允许写入非空目录
        dry_run: true 只列出将被写入的文件，不落盘
    """
    tpl = get_template(template, index_path)
    if "error" in tpl or "_invalid" in tpl:
        return {"error": tpl.get("error") or tpl.get("_invalid"),
                "template": template}

    data = load_index(index_path)
    src = Path(data["templates_dir"]) / str(tpl["path"])
    dst = Path(out_dir).expanduser().resolve()

    # 目标目录非空则拒绝，避免覆盖掉用户写了一半的论文
    if dst.exists() and any(dst.iterdir()) and not overwrite:
        return {"error": f"{dst} 非空；确认后传 overwrite=true",
                "template": template, "out_dir": str(dst)}

    variables = variables or {}
    created: List[str] = []
    missing_all: Dict[str, bool] = {}

    if not dry_run:
        dst.mkdir(parents=True, exist_ok=True)

    for src_file in sorted(src.rglob("*")):
        rel = src_file.relative_to(src)
        target = dst / rel

        if src_file.is_dir():
            if not dry_run:
                target.mkdir(parents=True, exist_ok=True)
            continue

        created.append(str(rel))
        if dry_run:
            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        if src_file.suffix.lower() in TEXT_SUFFIXES:
            text = src_file.read_text(encoding="utf-8", errors="replace")
            text, missing = _substitute(text, variables)
            for m in missing:
                missing_all[m] = True
            target.write_text(text, encoding="utf-8")
        else:
            # 二进制/图片原样复制，避免编码破坏
            shutil.copy2(src_file, target)

    return {
        "template": template,
        "out_dir": str(dst),
        "entry": tpl.get("entry", "main.tex"),
        "engine": tpl.get("engine"),
        "files": created,
        "dry_run": dry_run,
        "missing_variables": list(missing_all.keys()),
        "placeholders": tpl.get("variables", []),
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument(
        "--action", default="list", choices=["list", "show", "render"],
        help="list=列出模板, show=查看详情, render=渲染到目录"
    )
    ap.add_argument("--template", help="模板名，如 article-basic")
    ap.add_argument(
        "--kind",
        choices=["paper", "report", "resume", "slides"],
        help="按类型过滤"
    )
    ap.add_argument("--index", dest="index_path", help="覆盖索引路径")

    # render 专属
    ap.add_argument("--out-dir", dest="out_dir",
                    help="render 目标目录")
    ap.add_argument("--var", dest="vars_list", action="append", default=[],
                    metavar="key=value",
                    help="占位符变量，可重复传入，如 --var title='My Paper'")
    ap.add_argument("--overwrite", action="store_true",
                    help="render 时允许写入非空目录")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="render 时只列文件不落盘")

    args = ap.parse_args()

    # 解析 --var key=value 列表
    parsed_vars: Dict[str, str] = {}
    for kv in args.vars_list:
        if "=" not in kv:
            print(f"❌ --var 格式错误，应为 key=value，收到 {kv!r}")
            return
        key, _, value = kv.partition("=")
        parsed_vars[key.strip()] = value

    result = run(
        action=args.action,
        template=args.template,
        kind=args.kind,
        index_path=args.index_path,
        out_dir=args.out_dir,
        vars=parsed_vars or None,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
    )

    # list 的 all_invalid 也带 error，但要走下面的分支逐条打印失效原因，
    # 所以这里放行，让 list 自己渲染四种状态。
    if "error" in result and not (
        args.action == "list" and result.get("status") == "all_invalid"
    ):
        print(f"❌ {result['error']}")
        return

    if args.action == "list":
        status = result.get("status")
        if status == "index_unavailable" or status == "all_invalid":
            print(f"❌ {result.get('error', '模板库不可用')}")
        elif status == "empty_index":
            print(f"❌ 索引可读但没有声明任何模板：{result.get('index')}")
        else:
            print(f"📄 共 {result['count']} 个模板：")
            if result.get("warning"):
                print(f"   ⚠️  {result['warning']}")
        for t in result.get("templates", []):
            print(f"  - {t['name']} ({t['kind']}): {t.get('description', '')}")
            print(f"    变量: {', '.join(t.get('variables', []))}")
        for i in result.get("invalid", []):
            print(f"  ✗ {i['name']}: {i['reason']}")
    elif args.action == "show":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.action == "render":
        mode = "DRY-RUN" if result["dry_run"] else "已渲染"
        print(f"📦 {mode} {result['template']} -> {result['out_dir']}")
        print(f"   入口: {result['entry']} | 引擎: {result.get('engine')}")
        print(f"   文件数: {len(result['files'])}")
        if result.get("missing_variables"):
            print(f"   ⚠️  未赋值占位符: {', '.join(result['missing_variables'])}")


if __name__ == "__main__":
    main()
