"""插件开发脚手架 CLI。

提供 new / validate / test / pack 命令。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from plugin_sdk.manifest import Manifest, SDK_API_VERSION

OK, WARN, FAIL = "OK  ", "WARN", "FAIL"


def _load_manifest(path: Path) -> Manifest:
    """加载清单文件。"""
    manifest_path = path / "plugin.yaml"
    if not manifest_path.exists():
        raise FileNotFoundError(f"缺少 plugin.yaml: {manifest_path}")
    return Manifest.from_yaml(str(manifest_path))


def _check_version(raw: str, required: str) -> bool:
    """检查版本兼容性。"""
    required = required.strip()
    cur = tuple(int(x) for x in raw.split(".")[:2])
    want = tuple(int(x) for x in required.lstrip(">=<~").strip().split(".")[:2])
    if required.startswith(">="):
        return cur >= want
    if required.startswith("=="):
        return cur == want
    if required.startswith("~="):
        return cur[0] == want[0] and cur >= want
    return cur >= want


def cmd_new(args: argparse.Namespace) -> int:
    """创建新插件项目。"""
    from plugin_sdk.scaffold import create_project

    target = Path(args.path or args.name)
    try:
        written = create_project(target, name=args.name, description=args.description or "一个插件")
    except (FileExistsError, KeyError) as e:
        print(f"{FAIL} {e}")
        return 1
    print(f"{OK} 已创建插件 {args.name} 于 {target}")
    for rel in written:
        print(f"     - {rel}")
    print("\n下一步：")
    print(f"     cd {target} && pip install -e . && assistant-plugin validate --path .")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """校验插件项目。"""
    path = Path(args.path).resolve()
    problems: List[tuple] = []

    try:
        manifest = _load_manifest(path)
    except Exception as e:
        print(f"{FAIL} 清单无法解析: {e}")
        return 1
    print(f"{OK} 清单解析成功: {manifest.name} {manifest.version}")

    if not _check_version(SDK_API_VERSION, manifest.sdk_api):
        problems.append((FAIL, f"sdk_api 要求 {manifest.sdk_api}，当前 SDK 为 {SDK_API_VERSION}"))

    module_name, _, cls_name = manifest.entry.partition(":")
    module_file = path / f"{module_name}.py"
    if not module_file.exists():
        problems.append((FAIL, f"entry 指向的模块不存在: {module_file.name}"))
    else:
        try:
            import py_compile
            py_compile.compile(str(module_file), doraise=True)
            print(f"{OK} 语法检查通过: {module_file.name}")
        except py_compile.PyCompileError as e:
            problems.append((FAIL, f"语法错误: {e.msg}"))

    for perm in manifest.permissions:
        if not perm.reason:
            problems.append((WARN, f"权限 {perm.name} 未填写 reason，安装时无法向用户解释"))
        if perm.scope == "*" and perm.name.startswith(("network", "filesystem")):
            problems.append((WARN, f"权限 {perm.name} 使用了通配 scope，建议收窄"))

    for tool in manifest.tools:
        if not tool.description:
            problems.append((WARN, f"工具 {tool.name} 缺少 description，LLM 无法判断何时调用"))

    if not (path / "README.md").exists():
        problems.append((WARN, "缺少 README.md，市场页面会显得空白"))

    for level, msg in problems:
        print(f"{level} {msg}")
    failed = any(lvl == FAIL for lvl, _ in problems)
    print(f"\n{'校验失败' if failed else '校验通过'}"
          f"（{sum(1 for l, _ in problems if l == FAIL)} 个错误，"
          f"{sum(1 for l, _ in problems if l == WARN)} 个警告）")
    return 1 if failed else 0


def cmd_test(args: argparse.Namespace) -> int:
    """运行插件测试。"""
    path = Path(args.path).resolve()
    if cmd_validate(args) != 0 and not args.force:
        print("校验未通过，已中止测试（--force 可跳过）")
        return 1
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=path)
    return result.returncode


def cmd_pack(args: argparse.Namespace) -> int:
    """打包插件。"""
    path = Path(args.path).resolve()
    if cmd_validate(args) != 0:
        print("校验未通过，拒绝打包")
        return 1
    for tool in ("build",):
        if subprocess.run([sys.executable, "-m", tool, "--version"],
                        capture_output=True).returncode != 0:
            print(f"{FAIL} 缺少 {tool}：pip install build")
            return 1
    result = subprocess.run([sys.executable, "-m", "build"], cwd=path)
    if result.returncode == 0:
        dist = path / "dist"
        for f in sorted(dist.glob("*")):
            print(f"{OK} 产物: {f.name}  ({f.stat().st_size // 1024} KB)")
    return result.returncode


def build_parser() -> argparse.ArgumentParser:
    """构建参数解析器。"""
    p = argparse.ArgumentParser(prog="assistant-plugin", description="插件开发脚手架")
    p.add_argument("--version", action="version", version=f"SDK {SDK_API_VERSION}")
    sub = p.add_subparsers(dest="command", required=True)

    p_new = sub.add_parser("new", help="创建插件项目")
    p_new.add_argument("name", help="插件名（小写字母/数字/连字符）")
    p_new.add_argument("--path", default=None, help="目标目录")
    p_new.add_argument("--description", default="一个插件")
    p_new.set_defaults(func=cmd_new)

    for name, fn, help_text in (
        ("validate", cmd_validate, "校验清单与代码"),
        ("test", cmd_test, "运行插件测试"),
        ("pack", cmd_pack, "打包成 wheel/sdist"),
    ):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--path", default=".")
        if name == "test":
            sp.add_argument("--force", action="store_true", help="跳过校验直接测试")
        sp.set_defaults(func=fn)

    return p


def main(argv: List[str] = None) -> int:
    """CLI 主入口。"""
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
