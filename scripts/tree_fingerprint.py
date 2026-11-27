#!/usr/bin/env python3
"""回归跑道的**自证**：「跑的过程中，源码有没有被中途改过」。

## 为什么要有这个

第三十轮实测踩到过一次**测量事故**，而且它长得极像「产品坏了」：

    `tests/app` 跑出一条 FAILED：
        test_config_symbol_is_actually_reachable
        assert "cfg_mod" in body
        E  assert 'cfg_mod' in 'def effort_max_tokens(level: str, base: ...) -> ...'

⚖ 看着像「判据过期了」或「产品改坏了」。
⚖⚠ **真因是**：那条判据用 `inspect.getsource()` 拿源码 ——
**模块在 import 时就把行号钉死了**，而 `inspect` 读的是**磁盘上的当前文件**。
⚖ ⇒ 我在 `tests/app` **跑到一半**时改了 `app/backend/chat.py`
⇒ ⇒ 文件长了几行 ⇒ ⇒ **旧行号 + 新文件** ⇒ ⇒ 取到了**别的函数**的源码
⇒ ⇒ 判据当场红，**而产品根本没坏**。

⚖⚠⚠ **可复现的最小实验**（仓库外的临时模块，2026-10-23）：

    ① import 一个有 3 个函数的模块   → `gamma.__code__.co_firstlineno == 11`
    ② 在文件**开头**插入 9 行注释
    ③ 不 reload，直接 `inspect.getsource(m.gamma)`
    ⇒ 返回的是 **`alpha` 的源码**（`def alpha():`），不是 `gamma` 的

⇒ ⇒ 机制确定：**旧行号 + 新文件 = 取到别的函数**。

⚖⚠ **为什么它危险**：它不是「跑挂了」，而是**跑出一条看起来很像真缺陷的红**
⇒ ⇒ 人会去「修判据」或「修产品」⇒ ⇒ **把一个测量事故固化成了一次错误的代码改动**。
⚖ ⇒ 与账本里「假绿灯」那一族是**同一个方向的反面**：
**假绿灯**是「没检查却报通过」，**这条**是「检查了、但检查的是被污染的世界」。

## 这个脚本做什么

⚖ **只回答一个问题**：**两次采样之间，跟踪树的内容变没变。**

- `--snapshot <文件>`：记录当前**跟踪文件**（`git ls-files`）的逐文件 sha256
- `--verify <文件>`：重新采样，与快照比对 ⇒ 变了就**打印改了哪些**并 `exit 1`

⚖ **按内容**而不是按 mtime 比 ⇒ 碰一下文件（改完又改回去）**不算变**。
⚖ 只管**跟踪文件** ⇒ 未跟踪的临时产物（`.runtime/`、`.mutationbak`）**不算变**。

## 用法

    python3 -m scripts.tree_fingerprint --snapshot .runtime/tree_before.json
    # ……跑回归……
    python3 -m scripts.tree_fingerprint --verify .runtime/tree_before.json

⚖ **不在 git 仓库里 / 没有 git** ⇒ **放行**（`exit 0`）并说明原因：
⛔ 不能因为环境不完整就让回归跑道自己判红 —— 那是**另一类**假红。

## ⚠ 它判红的含义

**「这一轮回归的数字不可信」** —— 不是「产品坏了」。
⇒ ⇒ 所以 `make test-all` 把它当**警告 + 退出码 1** 一并处理，
⇒ ⇒ 但**人必须先读懂这句话**：多半是**有人在跑的过程中改了代码**
⇒ ⇒ **重跑一遍**才是可信的数字。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _root() -> Path:
    """要量哪棵树。

    ⚖ 默认是**本脚本所在的仓库**（`scripts/` 的上一级）——
    `make test-all` 就是这么用的。
    ⚖⚠ 但环境变量 `TREE_FINGERPRINT_ROOT` 可以改 ——
    **这不是为了好玩**：判据要在**临时仓库**里跑（真仓库不能被测试改），
    ⇒ ⇒ 没有这个钩子，这条判据就只能靠「改真仓库」来测 ⇒ ⇒ 那正是它要防的事。
    """
    override = os.environ.get("TREE_FINGERPRINT_ROOT", "").strip()
    return Path(override).resolve() if override else ROOT


def _git(*args: str) -> bytes | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=str(_root()), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def tracked_files() -> list[str] | None:
    raw = _git("ls-files", "-z")
    if raw is None:
        return None
    return [p for p in raw.decode("utf-8", "replace").split("\0") if p]


def _仓库顶层() -> Path | None:
    """git 认为的**仓库顶层目录**；不在仓库里就返回 `None`。"""
    raw = _git("rev-parse", "--show-toplevel")
    if raw is None:
        return None
    文本 = raw.decode("utf-8", "replace").strip()
    return Path(文本).resolve() if 文本 else None


def _相对(target: Path) -> set[str]:
    """快照文件相对于**被量的根**的路径（用来把自己排除掉）。"""
    根 = _root()
    try:
        return {str(Path(target).resolve().relative_to(根)).replace("\\", "/")}
    except ValueError:
        return set()


def 量不到的原因() -> str:
    """**为什么量不到**——必须说清，否则「没量过」与「量过了、没有」长得一样。"""
    根 = _root()
    顶层 = _仓库顶层()
    if 顶层 is None:
        return "不是 git 仓库（或 git 不可用）"
    if 顶层 != 根:
        return ("根目录不是仓库顶层（git 认为的顶层是 %s）⇒ "
                "在子目录里 `git ls-files` 只列得到**局部**跟踪文件" % 顶层)
    return "拿不到跟踪文件清单"


def fingerprint(排除: set[str] | None = None) -> dict[str, str] | None:
    """跟踪文件的逐文件 sha256；**量不到**就返回 `None`（⇒ 放行）。

    ⚖ `排除` 是**快照文件自己**的相对路径 ——
    ⚠⚠ **必须排除**：快照写在**被量的树里**时，它自己也是跟踪文件
    ⇒ ⇒ 每次写快照都让它变 ⇒ ⇒ **自己跟自己比** ⇒ ⇒ 永远「变了」。
    ⚖ （`make test-all` 把快照放在 `.runtime/`，那目录被 gitignore ⇒
    ⇒ 碰不到这条；但**不能靠那个巧合**。）
    """
    根 = _root()
    顶层 = _仓库顶层()
    if 顶层 is None:
        return None
    if 顶层 != 根:
        # ⚠⚠ **这是实测踩到的一个坑**：在仓库的**子目录**里跑 `git ls-files`
        #   ⇒ 列出的是**那个子目录下的**跟踪文件（其余的看不见）
        # ⇒ ⇒ 量到的是**局部树** ⇒ ⇒ 「没变」只在那局部成立
        # ⇒ ⇒ 那不是「这一轮可信」，那是「**只量了一部分就说没问题**」
        # ⇒ ⇒ 所以这种情况**按量不到处理**（跳过并说清）。
        return None
    files = tracked_files()
    if files is None:
        return None
    排除 = 排除 or set()
    out: dict[str, str] = {}
    for rel in files:
        if rel in 排除:
            continue
        path = 根 / rel
        try:
            data = path.read_bytes()
        except OSError:
            continue                      # 跟踪文件被删了 ⇒ 记成「缺失」
        out[rel] = hashlib.sha256(data).hexdigest()
    return out


def main(argv: list[str]) -> int:
    if "--snapshot" in argv:
        i = argv.index("--snapshot")
        if i + 1 >= len(argv):
            print("用法：--snapshot <文件>")
            return 2
        target = Path(argv[i + 1])
        target.parent.mkdir(parents=True, exist_ok=True)
        snap = fingerprint(_相对(target))
        if snap is None:
            print("⚠ %s ⇒ 跳过指纹记录" % 量不到的原因())
            target.write_text(json.dumps({"_skipped": True}), encoding="utf-8")
            return 0
        target.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
        print(f"✓ 已记录跟踪树指纹：{len(snap)} 个文件 -> {target}")
        return 0

    if "--verify" in argv:
        i = argv.index("--verify")
        if i + 1 >= len(argv):
            print("用法：--verify <文件>")
            return 2
        target = Path(argv[i + 1])
        if not target.exists():
            print(f"⚠ 没有快照 {target} ⇒ 跳过（不是「树没变」，是「没量过」）")
            return 0
        try:
            before = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print(f"⚠ 快照读不出来 {target} ⇒ 跳过")
            return 0
        if before.get("_skipped"):
            print("⚠ 快照是「跳过」记号 ⇒ 本轮不校验")
            return 0
        now = fingerprint(_相对(target))
        if now is None:
            print("⚠ 现在量不到跟踪树（%s）⇒ 跳过（不是「没变」，是「没量过」）"
                  % 量不到的原因())
            return 0
        changed = sorted(k for k in set(before) | set(now)
                         if before.get(k) != now.get(k))
        if not changed:
            print(f"✓ 跟踪树没变（{len(now)} 个文件）⇒ 这一轮的数字可信")
            return 0
        print("✗✗ **回归期间跟踪树被改过** ⇒ **这一轮的数字不可信** ⚠")
        print(f"  变了 {len(changed)} 个文件：")
        for name in changed[:40]:
            print("    " + name)
        if len(changed) > 40:
            print(f"    …… 还有 {len(changed) - 40} 个")
        print("  ⇒ 多半是**有人在跑的过程中改了代码**")
        print("  ⇒ 判据可能因此取到错位的源码（见本文件 docstring 的实验）")
        print("  ⇒ **重跑一遍**才是可信的数字")
        return 1

    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
