"""Skills CLI — list / info / run。

Usage:
    python3 -m skills.cli list
    python3 -m skills.cli info arxiv_search
    python3 -m skills.cli run arxiv_search --query transformer --max_results 3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from skills.registry import SkillRegistry


SKILLS_DIR = Path(__file__).parent


def cmd_list(args, reg: SkillRegistry):
    skills = reg.list()
    if not skills:
        print("（无 skill）")
        return
    print(f"{'NAME':<22} {'VERSION':<8} {'TAGS'}")
    print("-" * 60)
    for s in skills:
        tags = ", ".join(s.tags[:5]) if s.tags else "-"
        print(f"{s.name:<22} {s.version:<8} {tags}")
    print(f"\n共 {len(skills)} 个 skill。用 `python3 -m skills.cli info <name>` 看详情。")


def cmd_info(args, reg: SkillRegistry):
    skill = reg.get(args.name)
    if not skill:
        print(f"[error] skill {args.name!r} 不存在", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(skill.to_dict(), ensure_ascii=False, indent=2))


def cmd_run(args, reg: SkillRegistry):
    # 把 --key value 参数收集成 kwargs
    kwargs = vars(args)
    kwargs.pop("command", None)
    kwargs.pop("name", None)
    # 去掉 None 值
    kwargs = {k: v for k, v in kwargs.items() if v is not None}
    try:
        result = reg.call(args.name, **kwargs)
    except Exception as e:
        print(f"[error] skill {args.name} 执行失败: {e}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


def cmd_describe(args, reg: SkillRegistry):
    """给 LLM 看的 skill 描述（用于 prompt）。"""
    print(reg.describe_for_llm())


def main():
    ap = argparse.ArgumentParser(description="Skills framework CLI")
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出所有 skills")

    p_info = sub.add_parser("info", help="查看某个 skill 的元数据")
    p_info.add_argument("name")

    p_run = sub.add_parser("run", help="运行某个 skill")
    p_run.add_argument("name")
    # 通用：所有 --key value 会变成 kwargs 传给 skill.run
    # 各 skill 自己用 argparse 解析自己需要的参数；
    # 这里我们用简单的 JSON 字符串方式传递：
    p_run.add_argument(
        "--args",
        help='JSON 字符串，传递给 skill.run(**args)，例：--args \'{"query":"transformer","max_results":3}\'',
    )

    sub.add_parser("describe", help="生成给 LLM 看的 skill 描述")

    args = ap.parse_args()
    reg = SkillRegistry.from_dir(SKILLS_DIR)

    if args.command == "list":
        cmd_list(args, reg)
    elif args.command == "info":
        cmd_info(args, reg)
    elif args.command == "run":
        if args.args:
            import json as _json
            try:
                extra = _json.loads(args.args)
            except _json.JSONDecodeError as e:
                print(f"[error] --args 解析失败: {e}", file=sys.stderr)
                sys.exit(2)
            args.name_passed = True
            # 实际调用
            try:
                result = reg.call(args.name, **extra)
            except Exception as e:
                print(f"[error] skill {args.name} 执行失败: {e}", file=sys.stderr)
                sys.exit(2)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            print("[error] --args 必须提供 JSON 参数", file=sys.stderr)
            sys.exit(2)
    elif args.command == "describe":
        cmd_describe(args, reg)


if __name__ == "__main__":
    main()