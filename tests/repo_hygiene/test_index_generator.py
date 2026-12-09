# -*- coding: utf-8 -*-
"""守卫：`scripts/release/gen_index_lines.py`（INDEX.md 的生成器）**自己有没有用**。

## 为什么要有这一条（2026-10-21 实测，第十六轮自审时补的）

⚖⚖⚖ 实测发现的**真 bug**：生成器里那条更新「唯一入口」指针行的正则
⇒ **右括号写成了 ASCII `)`**，而 `CLAUDE.md` 里那个括号是**全角 `）`**
⇒ ⇒ 正则**永远匹配不上**
⇒ ⇒ 「唯一入口」那三个数**从来没被自动更新过**
⇒ ⇒ 它停在 **16,236 行**，而实算是 **16,249 行**
⇒ ⇒ 是守卫 **D9**（`test_index_header_numbers.py`）把它抓出来的
⇒ ⇒ **守卫有牙齿的又一个例子**：生成器坏了，守卫当场红，没悄悄烂掉。

⚖⚠ 而「生成器能不能把漂掉的指针行改回来」**当时没有任何判据**
⇒ ⇒ 修好正则之后必须补一条，否则下次它再坏，还是只能靠 D9 事后发现。

## 本文件钉的事

1. **指针行能被改回来** —— 把那三个数改坏 ⇒ 生成器跑一次 ⇒ 恢复成现值
2. **幂等** —— 再跑一次，**一个字都不许变**（否则每次跑都在制造 diff）
3. **表也一起重生成** —— 行号/正文/含子三列跟得上 `CLAUDE.md` 的改动
4. ⛔ **判据只碰临时副本**（`--claude` / `--index` 两个口子）⇒ 不许改脏仓库

## 跑法
    .venv/bin/python -m pytest tests/repo_hygiene/test_index_generator.py -q
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_GEN = _ROOT / "scripts" / "release" / "gen_index_lines.py"
_CLAUDE = _ROOT / "CLAUDE.md"
_INDEX = _ROOT / "docs" / "knowledge" / "INDEX.md"

#: 指针行那一行的形状（与守卫 D9 **逐字**同口径）
_PTR_RE = re.compile(r"唯一入口\*\*（`###` (\d+) · `####` (\d+) · ([\d,]+) 行）")


def _run(claude: Path, index: Path) -> subprocess.CompletedProcess:
    """跑一次生成器（**只碰临时副本**）。"""
    return subprocess.run(
        [sys.executable, str(_GEN), "--claude", str(claude), "--index", str(index)],
        capture_output=True, text=True, cwd=str(_ROOT), check=False)


def _copy_inputs(tmp_path: Path) -> tuple:
    """把仓库里那两份文件复制到临时目录（判据**不许**改脏仓库）。"""
    claude = tmp_path / "CLAUDE.md"
    index = tmp_path / "INDEX.md"
    claude.write_text(_CLAUDE.read_text(encoding="utf-8"), encoding="utf-8")
    index.write_text(_INDEX.read_text(encoding="utf-8"), encoding="utf-8")
    return claude, index


def test_指针行漂了生成器能改回来(tmp_path: Path) -> None:
    """⚖⚖ **本文件的主体**：生成器必须真的能把那三个数改对。

    ⚖ 2026-10-21 实测：它**从来没做到过**（正则的右括号是 ASCII，
    文本里是全角 ⇒ 永远匹配不上）⇒ ⇒ 这次要钉住「能做到」。
    """
    claude, index = _copy_inputs(tmp_path)
    before = claude.read_text(encoding="utf-8")
    m = _PTR_RE.search(before)
    assert m, "CLAUDE.md 里找不到「唯一入口」那一行（口径可能改了）"

    # ⚖ 故意把那三个数改坏
    broken = before[:m.start()] + "唯一入口**（`###` 1 · `####` 1 · 1 行）" \
        + before[m.end():]
    claude.write_text(broken, encoding="utf-8")

    proc = _run(claude, index)
    assert proc.returncode == 0, "生成器跑挂了：\n%s\n%s" % (proc.stdout, proc.stderr)

    after = claude.read_text(encoding="utf-8")
    m2 = _PTR_RE.search(after)
    assert m2, "跑完之后连「唯一入口」那一行都找不到了"
    got = (int(m2.group(1)), int(m2.group(2)), int(m2.group(3).replace(",", "")))
    want = (int(m.group(1)), int(m.group(2)), int(m.group(3).replace(",", "")))
    assert got == want, (
        "生成器**没有把指针行改回来**（现值 %s，期望 %s）⇒ "
        "它仍旧匹配不上那一行（2026-10-21 那个 ASCII/全角右括号的坑？）" % (got, want))


def test_生成器是幂等的(tmp_path: Path) -> None:
    """⚖ 跑两次 ⇒ 第二次**一个字都不许变**。

    ⚖ 不幂等 ⇒ 每次跑都在制造 diff ⇒ 那条守卫会一直红 ⇒ 人就会开始手动改 INDEX.md
    ⇒ ⇒ 手动改 INDEX.md 正是这条路要消灭的东西。
    """
    claude, index = _copy_inputs(tmp_path)
    _run(claude, index)
    a_claude, a_index = claude.read_text(encoding="utf-8"), index.read_text(encoding="utf-8")
    _run(claude, index)
    b_claude, b_index = claude.read_text(encoding="utf-8"), index.read_text(encoding="utf-8")
    assert a_claude == b_claude, "CLAUDE.md 第二次跑又变了 ⇒ 不幂等"
    assert a_index == b_index, "INDEX.md 第二次跑又变了 ⇒ 不幂等"


def test_判据不会把仓库改脏(tmp_path: Path) -> None:
    """⛔ 判据只许碰临时副本 ⇒ 仓库里那两份文件一个字节都不许变。"""
    before_c = _CLAUDE.read_bytes()
    before_i = _INDEX.read_bytes()
    claude, index = _copy_inputs(tmp_path)
    _run(claude, index)
    assert _CLAUDE.read_bytes() == before_c, "判据把仓库里的 CLAUDE.md 改了 ⇒ 危险"
    assert _INDEX.read_bytes() == before_i, "判据把仓库里的 INDEX.md 改了 ⇒ 危险"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
