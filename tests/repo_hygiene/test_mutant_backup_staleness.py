#!/usr/bin/env python3
# tests/repo_hygiene/test_mutant_backup_staleness.py
#
# 被测对象：变异自测的 _backup() / _restore() 快照语义。
#
# ── 这个 bug 的形状（2026-10-03 实测踩到）──
# 变异自测要原地改仓库源码，所以都有「先备份、跑完还原」这一套。
# `test_exact_match_diffuse_mutant.py` / `test_incremental_chunker_mutant.py`
# 原本这么写：
#
#     def _backup():
#         if not os.path.isfile(BAK):      # ← 已有 .bak 就不更新
#             shutil.copy2(SRC, BAK)
#     def _restore():
#         if os.path.isfile(BAK):
#             shutil.copy2(BAK, SRC)       # ← 无条件用 .bak 覆盖源码
#
# 于是**上一次运行残留的 .bak 成了本次的还原点**。
# 现场：磁盘上留着 indexer/search.py.pre_diffuse_mutant（存的是当天
# 08:56 的旧源码）。此后每跑一次 `pytest tests/indexer`，
# indexer/search.py 就被还原回那个旧版本 —— 新写的功能静默消失，
# 而 git status 只显示一条与测试毫不相干的 modified，极难归因。
#
# 危险之处在于**看起来完全正常**：测试全绿、退出码 0、工作区只是
# 「莫名多了一条 modified」。
"""变异自测的备份快照不能被上一次运行的残留污染。"""

import ast
import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MUTANT_SOURCES = [
    "tests.indexer.test_exact_match_diffuse_mutant",
    "tests.indexer.test_incremental_chunker_mutant",
]

_NEW = "# NEW 源码标记\ndef f():\n    return 1\n"
_STALE = "# 上一次运行残留的旧源码\ndef f():\n    return 0\n"


def _func_node(path: Path, name: str):
    """用 ast 取出函数节点。

    ⚠ 刻意**不**用文本匹配判断「函数体里有没有某串」：
    修复说明的注释里必然会引用旧写法（我第一版就是这么把自己判红的）。
    文本匹配在这种文件上必然踩雷，ast 只看真实的语法节点。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError("%s 里找不到 %s —— 源码结构变了，本测试需要更新" % (path, name))


def _has_conditional_backup(path: Path) -> bool:
    """`_backup` 里是否存在「BAK 已存在就不备份」这种条件判断。"""
    fn = _func_node(path, "_backup")
    for node in ast.walk(fn):
        if not isinstance(node, ast.If):
            continue
        seg = ast.dump(node.test)
        # 条件里出现了 BAK（无论 isfile / exists / 别的形式）都算
        if "BAK" in seg:
            return True
    return False


@pytest.mark.parametrize("modname", _MUTANT_SOURCES)
def test_残留的bak不能当还原点(modname, tmp_path):
    """**这个 bug 的直接回归钉**（行为级）。

    造一个「上一次运行残留、内容是旧源码」的 .bak，然后走一遍
    _backup() → _restore()。修复有效的话，还原后必须是**当前源码**。
    """
    mod = importlib.import_module(modname)

    fake_src = tmp_path / "target.py"
    fake_bak = tmp_path / "target.py.bak"
    fake_src.write_text(_NEW, encoding="utf-8")
    fake_bak.write_text(_STALE, encoding="utf-8")

    old_src, old_bak = mod.SRC, mod.BAK
    mod.SRC, mod.BAK = str(fake_src), str(fake_bak)
    try:
        mod._backup()
        mod._restore()
    finally:
        mod.SRC, mod.BAK = old_src, old_bak

    got = fake_src.read_text(encoding="utf-8")
    assert got == _NEW, (
        "还原后拿到的是**残留 .bak 里的旧内容**，不是当前源码 —— "
        "这正是会把仓库源码静默还原成旧版的那个 bug。\n实际内容：\n%s" % got)
    assert "上一次运行残留" not in got, "旧内容整段回来了"


@pytest.mark.parametrize("modname", _MUTANT_SOURCES)
def test_backup无条件备份(modname):
    """写法层钉：`_backup` 不得再有「BAK 存在就跳过」的条件。"""
    path = ROOT / (modname.replace(".", "/") + ".py")
    assert not _has_conditional_backup(path), (
        "_backup 又退回「BAK 已存在就不更新」—— 残留快照会重新变成还原点")


@pytest.mark.parametrize("modname", _MUTANT_SOURCES)
def test_还原后必须复验内容(modname):
    """`_restore` 不能只 copy 就完事，必须逐字复验。"""
    path = ROOT / (modname.replace(".", "/") + ".py")
    fn = _func_node(path, "_restore")
    src = ast.dump(fn)
    assert "还原失败" in src or "AssertionError" in src, \
        "_restore 没有复验还原结果 —— copy 失败会留半个文件且不报错"


def test_仓库里没有残留的变异快照():
    """现场清理 + 防复发。

    残留本身不是罪（崩溃保护需要它），但**跨天的残留**就是 bug 的燃料：
    它记录的是某个旧版本的源码。

    ⚠ 扫描范围必须是**全仓库**，不能只盯 indexer/ 和 db/indexer/。
    第一版只 glob 了那两个目录，于是漏掉了
    `.github/workflows/auto-rollback.yml.pre_harden_suite` ——
    同一种失效（shell 版变异脚本留下的 .pre_*）出现在第三个地方，
    正好证明「按已知位置列举」必然漏：下一个变异脚本可能改任何文件。

    跳过的都是 **gitignore 的临时目录**（.cache/.runtime 等），
    它们不参与版本管理、由使用方自己定期清理。
    """
    skip_dirs = {".git", ".venv", "node_modules", "__pycache__",
                 "build", "dist", ".cache", ".runtime", ".mypy_cache",
                 ".pytest_cache", ".ruff_cache", "memory_store"}
    stale = []
    for pat in ("*.pre_*", "*.bak", "*.orig"):
        for p in ROOT.rglob(pat):
            if any(part in skip_dirs for part in p.parts):
                continue
            stale.append(str(p.relative_to(ROOT)))
    assert not stale, (
        "存在变异自测的残留快照 %s —— 它们会被下一次运行当成还原点，"
        "把源码还原成旧版本。确认源码无误后删掉：" % stale)
