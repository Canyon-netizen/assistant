#!/usr/bin/env python3
# tests/repo_hygiene/test_argparse_help_percent.py
#
# 被测对象：全仓 `ap.add_argument(..., help=...)` 的 help 串里
#           **有没有会让 argparse 自己崩掉的裸 `%`**。
#
# ── 这个 bug 的形状（2026-10-07 实测，我自己的提交引进的）──
#
# `scripts/papers/backfill_embeddings.py` 的 `--min-chars` 写着：
#
#     help="……重算是纯浪费（实测省 13%）。⚠ 短块的**已有向量原样留着**……"
#
# ⇒ 那个 `%` 后面跟的是**全角右括号**。
# 而 `argparse.HelpFormatter._expand_help()` 做的是
# `self._get_help_string(action) % params`
# ⇒ `ValueError: unsupported format character '?' (0xff09) at index 54`。
#
# 实测症状：
#
#     $ python -m scripts.papers.backfill_embeddings --help
#     ✗ 回填崩了（已落 receipt state=crashed）：ValueError: ...
#
# 触发面比看上去窄，这是**必须记下来的部分**：
#   · 普通传参（`--db X`）**不会崩** —— help 文本不参与格式化；
#   · 参数写错时报错走 `format_usage()`，那里面**只有 option/metavar，
#     没有 help 文本** ⇒ 也不崩（实测确实正常打出了 usage）；
#   · **只有 `--help` / `-h` 才走 `format_help()`** ⇒ 只有它崩。
#
# ⇒ 所以「这个命令能正常跑」**不能**证明 help 串是好的。
#   而界面上恰恰是把这条命令交给用户去跑、去查用法的那一条。
#
# 为什么值得做成**全仓守卫**而不是修一处了事：
#   这一类是**静默**的（写 help 的人不会想到 `%` 有语法），
#   而且测试往往只测功能、不测 `--help`。
from __future__ import annotations

import ast
from pathlib import Path
from typing import List, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: 要扫的源码根（`.venv` / dist / node_modules 等一律排除，
#: 理由见本仓 CLAUDE.md 那条「全仓搜索必须排除 .cache/」）。
_SCAN_ROOTS = ("scripts", "app", "db", "indexer", "skills", "core",
               "memory", "agents", "workflows", "benchmarks", "telemetry")
_SKIP_DIR_PARTS = {".venv", "dist", "build", "node_modules", ".cache",
                   ".runtime", "__pycache__", ".git"}


def _py_files() -> List[Path]:
    out: List[Path] = []
    for r in _SCAN_ROOTS:
        base = ROOT / r
        if not base.is_dir():
            continue
        for p in base.rglob("*.py"):
            if any(part in _SKIP_DIR_PARTS for part in p.parts):
                continue
            out.append(p)
    return out


def _argparse_help_strings(path: Path) -> List[Tuple[int, str]]:
    """收集该文件里所有 `add_argument(..., help=<字面量>)` 的 help 串。

    ⚠ 只收 `ast.Constant`：help 串若是变量拼出来的，这里看不到。
      那种情况本守卫**管不着**，如实不算通过也不算失败（见下面的备注）。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return []
    out: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            continue
        for kw in node.keywords:
            if kw.arg == "help" and isinstance(kw.value, ast.Constant) \
                    and isinstance(kw.value.value, str):
                out.append((node.lineno, kw.value.value))
    return out


def _breaks_argparse(help_str: str) -> bool:
    """**按 argparse 的做法真试一次**：`help_str % params`。

    ⚠ 用真格式化而不是正则匹配「哪些 % 合法」——
      规则是 Python 自己的，抄一份只会抄错（本轮扫描器栽在
      「只匹配带引号的枚举」那次）。
    """
    try:
        help_str % {}
    except ValueError:
        return True
    except (KeyError, TypeError):
        # `%(name)s` 这类占位是合法的（argparse 会提供 default 等参数）
        return False
    return False


def test_检测器本身能抓到一个已知会崩的串():
    """⚠⚠ **扫描器先自证能扫到东西**（本仓栽过一次）。

    下面第一条就是 2026-10-07 那个真实 bug 的形状。
    若这段哪天不红了，说明检测器失效了，后面那条「全仓无违规」毫无意义。
    """
    # 真实 bug：% 后面跟的是全角右括号
    assert _breaks_argparse("重算是纯浪费（实测省 13%）。⚠ 已有向量原样留着"), \
        "检测器没抓到已知的坏串"
    # 转义过的 %% 是正确写法
    assert not _breaks_argparse("重算是纯浪费（实测省 13%%）。⚠ 已有向量原样留着"), \
        "检测器把转义过的 %% 误判成坏串"
    # ⚠ 「100% 完成」是**最常见的真实写法**，它同样会崩 ——
    #   写 help 的人绝不会想到这一句里有个格式串。
    assert _breaks_argparse("100% 完成"), \
        "「100% 完成」这种最朴素的中文写法检测器都抓不到，那它基本没用"
    # 合法占位不该误报
    assert not _breaks_argparse("默认是 %(default)s 个")
    assert not _breaks_argparse("没有任何百分号")


def test_全仓_argparse_help_串里没有会让argparse崩掉的裸百分号():
    """⚠ 本组存在的理由：**修一处不算修**。

    触发面窄（只有 `--help`）⇒ 功能测试全绿，而命令的用法说明打不出来。
    界面上恰恰是把这些命令交给用户去查用法的那一条。
    """
    违规: List[str] = []
    扫过 = 0
    for p in _py_files():
        for lineno, s in _argparse_help_strings(p):
            扫过 += 1
            if _breaks_argparse(s):
                rel = p.relative_to(ROOT)
                # 报告时给转义后的样子，省得读的人再自己找一遍
                违规.append("%s:%d  help=%r  ⇒  把 %% 写成 %%%%"
                            % (rel, lineno, s[:90]))
    assert not 违规, (
        "这些 help 串会让 `脚本 --help` 直接崩（argparse 会对 help 做 %% 格式化）：\n  "
        + "\n  ".join(违规))
    # ⚠ 扫描器自证：扫到 0 个字面量 help 的话，这条恒绿毫无意义。
    assert 扫过 >= 20, \
        f"只扫到 {扫过} 个字面量 help 串 —— 扫描范围或匹配形态多半不对"


def test_本守卫扫得到脚本目录():
    """自证之二：`_py_files()` 真的覆盖到了 `scripts/`。

    ⚠ 目录名写错 / `rglob` 写错时，上面那条会以「0 违规」恒绿通过。
    """
    脚本 = [p for p in _py_files() if p.parts[len(ROOT.parts)] == "scripts"]
    assert len(脚本) >= 5, f"scripts/ 下只扫到 {len(脚本)} 个 .py"
    命中有_help = [p for p in 脚本 if _argparse_help_strings(p)]
    assert 命中有_help, "scripts/ 下一个带字面量 help 的 argparse 都没扫到"
