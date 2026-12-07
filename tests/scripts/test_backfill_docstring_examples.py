#!/usr/bin/env python3
# tests/scripts/test_backfill_docstring_examples.py
#
# docstring 里列的命令，用户会**照抄**。这一族病本项目已犯两次，
# 两次的**症状不同、根因相同**：文档与 argparse 各写各的，没人对过。
#
#   ① `install_arxiv_pull.py --print`（2026-10-10）
#      `print` 是**位置参数** ⇒ 照抄报
#      `error: the following arguments are required: action`
#      ⚠ 那条消息里**没有**「unrecognized」⇒ 照着读只会以为自己漏了位置
#      参数，于是去猜别的写法 —— 而正确写法就在同一份文档里错着。
#      ⇒ 由 `test_install_docstring_examples.py` 守。
#
#   ② `backfill_proceedings.py --dry-run`（2026-10-10 本轮实测撞出）
#      这个参数**压根不存在**：真开关是 `--apply`，默认就是 dry-run。
#      照抄 ⇒ `error: unrecognized arguments: --dry-run`。
#      ⇒ **没被抓出来**，因为 `test_install_docstring_examples.py`
#        只验「action ∈ choices」，**从不验 `--xxx` 是不是真选项**。
#        这就是 ① 那份判据的结构性缺口。
#
# ## 为什么这一份是通用的（按 AST 读声明，不执行）
#
# `backfill_proceedings.py --apply` 有**真实副作用**（下载 PDF、删旧块、
# 写库），判据绝不能执行它。能安全验的是「这条命令**能不能被解析**」，
# 而 argparse 解析失败的方式恰恰就是「选项不存在」。
#
# ⚠ 另有一条红线：**凡是带 `--apply` / `--backup` 的示例都不执行**。
#   这一族判据只做 AST 静态比对 —— 判据的形状不能变成「一个会往用户
#   数据库里写东西的测试」。
"""docstring 示例里的命令行必须**真的能被 argparse 解析**。"""

import ast
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_proceedings.py"

# ⚠ 行首就是 `python3 ` 的才是命令；文件标题行与正文里的中文引号片段不是。
_CMD_LINE = re.compile(r"^\s*python3\s")


def _docstring() -> str:
    return ast.get_docstring(ast.parse(SCRIPT.read_text(encoding="utf-8"))) or ""


def _declared_options() -> set:
    """从 AST 拿所有 `add_argument("--xxx")` / `add_argument("--xxx", ...)`。

    刻意**读声明、不执行** —— 与 `test_install_docstring_examples.py`
    的 `_legal_actions()` 同一个形状（判据的输入与被测对象不同源是好的，
    但**都从 AST 读**，不靠正则去猜参数表）。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    opts = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            continue
        for a in node.args:
            if (isinstance(a, ast.Constant) and isinstance(a.value, str)
                    and a.value.startswith("--")):
                opts.add(a.value)
    return opts


def _example_commands() -> list:
    """抽 docstring 里真正的命令行示例（含跨行续行）。"""
    text = _docstring()
    # 先按物理行抽，再把以 `\` 结尾的续行接上
    lines = text.splitlines()
    out, i = [], 0
    while i < len(lines):
        raw = lines[i]
        if not _CMD_LINE.match(raw):
            i += 1
            continue
        buf = raw.strip()
        while buf.endswith("\\") and i + 1 < len(lines):
            i += 1
            buf = buf[:-1].strip() + " " + lines[i].strip()
        cmd = buf.split("#", 1)[0].strip()
        if cmd:
            out.append(cmd)
        i += 1
    return out


def test_示例没被清空():
    """空转保护：示例清空时这条先红，避免整组判据变恒真。"""
    cmds = _example_commands()
    assert len(cmds) >= 2, "只抽到 %d 条示例，判据快空转了：%r" % (len(cmds), cmds)


def test_声明里确实有选项_判据锚点没失效():
    opts = _declared_options()
    assert {"--prefix", "--limit", "--apply", "--backup"} <= opts, \
        "没从 AST 抽到这四个选项 —— 判据锚点失效：%s" % sorted(opts)


@pytest.mark.parametrize("cmd", _example_commands())
def test_示例里的每个选项都真实存在(cmd):
    """⚠ 这一条正是 ② 的判据：`--dry-run` 从来没被任何判据看过。

    ⚠⚠ **只查 `--xxx` 形式的 token**，且**必须跳过 `--` 之后接值的那个**：
      `--limit 200` 里的 `200` 不是选项，但 `re.match(r"^--")` 也不会命中它。
      真正要小心的是**位置参数**（本脚本没有，所以不必处理）——
      若将来加了位置参数，本判据需另开一条，否则会漏检。
    """
    declared = _declared_options()
    argv = shlex.split(cmd)
    hits = [i for i, tok in enumerate(argv)
            if tok.endswith("backfill_proceedings.py")]
    assert hits, "示例里找不到脚本路径：%r -> %r" % (cmd, argv)
    opts = [t for t in argv[hits[0] + 1:] if t.startswith("--")]
    for o in opts:
        assert o in declared, (
            "示例 %r 用了不存在的选项 %r。真的选项是 %s。"
            "⚠ 本脚本默认就是 dry-run，**没有** --dry-run 这个参数，"
            "真开关是 --apply（且必须配 --backup）。"
            % (cmd, o, sorted(declared)))