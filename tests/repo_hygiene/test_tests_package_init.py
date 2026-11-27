#!/usr/bin/env python3
# tests/repo_hygiene/test_tests_package_init.py
#
# 被测对象：tests/__init__.py 的**存在性 + 是否被 git 跟踪**。
#
# ── 这个 bug 的形状 ──
# 2026-10-03 实测：`tests/__init__.py` 一直存在于工作区，但**从未提交进 git**。
# 未跟踪文件 == 全新 clone 的状态，于是任何人的全新 clone 都在收集阶段炸掉：
#
#     $ python3 -m pytest tests/app -q --co
#     ModuleNotFoundError: No module named 'skills.router'
#     ... 24 errors during collection
#
# 而本地一直是绿的。根因是 pytest 的 prepend 导入模式会把基准目录插到
# sys.path[0]，没有 tests/__init__.py 时基准目录是 tests/，于是 tests/skills/
# 遮蔽了真的 skills/ 包（全仓库共 7 处这种同名遮蔽）。
#
# 所以守卫**必须钉 git 跟踪状态**：只断言「文件存在」是恒真的 ——
# 它在坏掉的现场也是存在的。真正区分好坏的是「它被提交了吗」。
"""仓库布局守卫：tests/ 必须是包，且必须被 git 跟踪。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = ROOT / "tests"
INIT = TESTS_DIR / "__init__.py"


def _py(code: str, extra_path_first: str = None):
    """在子进程里跑一段代码，返回 (stdout, returncode)。

    刻意用子进程而不是 importlib：改 sys.path / sys.modules 会污染本进程，
    而「遮蔽」这件事本来就要在干净的解释器里才成立。
    """
    prelude = ""
    if extra_path_first:
        prelude = "import sys; sys.path.insert(0, %r)\n" % extra_path_first
    p = subprocess.run(
        [sys.executable, "-c", prelude + code],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT),
    )
    return p.stdout.strip(), p.returncode


# ── 1. 文件存在 ──

def test_tests目录有_init_py():
    assert INIT.is_file(), (
        "tests/__init__.py 不存在 —— pytest 会把基准目录算成 tests/ 并插到 "
        "sys.path[0]，tests/skills/ 等 7 处同名目录会遮蔽生产包，"
        "tests/app 整目录收集失败")


def test_init_py里写了为什么不能删():
    """防「清理无用空文件」把修复删回去。

    不断言具体措辞（那会随改写失效），只断言它至少点名了一个真实的同名包。
    """
    text = INIT.read_text(encoding="utf-8")
    assert INIT.stat().st_size > 200, "只剩空壳，说明原因被清掉了"
    collisions = {p.name for p in TESTS_DIR.iterdir()
                  if p.is_dir() and (ROOT / p.name / "__init__.py").is_file()}
    named = {n for n in collisions if n in text}
    assert named, (
        "tests/__init__.py 没有点名任何一个真实的同名包（%s），"
        "下一个人会把它当成无用空文件删掉" % sorted(collisions))


# ── 2. 被 git 跟踪（这条才是真正区分好坏的守卫）──

def test_init_py被git跟踪():
    """坏掉的现场里文件是存在的，只有「没提交」这一点不同。"""
    git = subprocess.run(["git", "rev-parse", "--git-dir"],
                         capture_output=True, cwd=str(ROOT))
    if git.returncode != 0:
        pytest.skip("不在 git 仓库里（tarball 场景），无法校验跟踪状态")
    p = subprocess.run(["git", "ls-files", "--error-unmatch", "tests/__init__.py"],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert p.returncode == 0, (
        "tests/__init__.py 没有被 git 跟踪 —— 未跟踪文件就是全新 clone 的状态，"
        "意味着别人的 tests/app 在收集阶段就会 24 个报错，本地却是绿的")


# ── 3. 机制本身：遮蔽是真的 ──

def test_tests目录确实会遮蔽生产包():
    """负控：证明「遮蔽」不是假设，是可复现的事实。

    守卫有效的前提是危险真实存在。这条把 tests/ 插到 sys.path[0]
    （模拟缺 tests/__init__.py 时的 prepend 行为），断言 import 到的
    确实变成了 tests 下的同名包。
    """
    collisions = sorted({p.name for p in TESTS_DIR.iterdir()
                         if p.is_dir() and (ROOT / p.name / "__init__.py").is_file()})
    assert collisions, "没有同名目录了，本测试的前提消失（那也算一种变化，值得看一眼）"
    name = collisions[0]
    out, rc = _py("import %s; print(%s.__file__)" % (name, name),
                  extra_path_first=str(TESTS_DIR))
    assert rc == 0, "遮蔽复现脚本自己跑挂了：%s" % out
    assert out.startswith(str(TESTS_DIR)), (
        "tests/ 在 sys.path[0] 时 %r 没有被遮蔽（解析到了 %r）—— "
        "如果这条红了，说明遮蔽机制变了，得重新评估这个守卫还成不成立" % (name, out))


def test_仓库根优先时解析到的是生产包():
    """修好之后应当解析到仓库根的生产包，而不是 tests 下的同名目录。"""
    name = "skills"
    assert (TESTS_DIR / name).is_dir() and (ROOT / name / "__init__.py").is_file(), \
        "前提不成立：tests/skills 与 skills 不同名共存"
    out, rc = _py("import %s; print(%s.__file__)" % (name, name))
    assert rc == 0, out
    assert out.startswith(str(ROOT / name)), (
        "基准目录不是仓库根，import %s 解析到了 %r" % (name, out))


# ── 4. 端到端：真的能收集 ──

def test_tests_app能零错误收集():
    """最强的守卫：让 pytest 自己在子进程里收一遍。

    前面几条都是对机制的推断，这条是**实测结果**。
    挑 tests/app 是因为它同时踩中 7 处遮蔽里的多处（app/skills/indexer/workflows）。
    """
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/app", "-q",
         "-p", "no:cacheprovider", "--co"],
        capture_output=True, text=True, timeout=300,
        cwd=str(ROOT), env=env,
    )
    assert p.returncode == 0, (
        "tests/app 收集失败（全新 clone 就会这样）:\n"
        + "\n".join(p.stdout.strip().splitlines()[-15:]))
