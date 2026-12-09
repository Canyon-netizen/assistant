# -*- coding: utf-8 -*-
"""`scripts/release/prune_merged_branches.py` 的行为守卫。

## 为什么这个脚本要配测试

它是本仓库**唯一**会删远端分支的工具 ⇒ 一旦判据写错，代价是
**删掉还没合并的工作**。⇒ 下面逐条钉住它**必须**有的性质。

## 本文件最要紧的一条

⚠⚠ **2026-10-21 实测踩到过一个真 bug**：`_delete()` 里那条
「删前复核独有提交数 == 0」的闸门，**被套用到了两条路径上** ——
包括 `--apply-unmerged` 那条**故意**要删未合并分支的路径。

⇒ 结果：那 5 条被 `--allow` **显式点名**的分支，因为「独有提交 > 0」
而被判成「竞态」**全部跳过**，一条都没删掉。

⚗⇒ 判别式：**两条路径的闸门不同**：
  · 已合并路径的闸门 = 「独有提交数 == 0」（防竞态）
  · 显式授权路径的闸门 = 「`--allow` 逐条点名」本身
⛔ 拿前者的判据去卡后者 ⇒ 显式授权被自己的守卫否掉。

本文件用「未合并分支在被 `--allow` 点名后**确实被删掉**」来钉这条。

## 为什么不打真远端

⛔ 打真远端 = 真删分支 ⇒ 本文件**全程 mock 掉 `git`**，
只在进程内断言「该发哪条 push」。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.release import prune_merged_branches as pmb  # noqa: E402


class FakeGit:
    """`pmb._git` 的替身：按分支名返回预置的领先/落后数。

    ⚠ `race` 用于模拟**竞态**：判定时它是 0（已合并），
    到了真删那一刻变成 > 0（有人刚往分支上又推了提交）。
    """

    def __init__(self, ahead: dict[str, int], race: dict[str, int] | None = None):
        # ahead: {短名: 独有提交数}
        self.ahead = ahead
        self.race = race or {}
        self.seen: dict[str, int] = {}
        self.calls: list[tuple[str, ...]] = []

    def _ahead_of(self, name: str) -> int:
        if name in self.race:
            # 第一次读到 0（判定阶段），之后读到竞态值（删除阶段）
            n = self.seen.get(name, 0)
            self.seen[name] = n + 1
            return 0 if n == 0 else self.race[name]
        return self.ahead.get(name, 0)

    def __call__(self, *args: str, check: bool = True) -> str:
        self.calls.append(tuple(args))
        if args[0] == "for-each-ref":
            return "".join(f"origin/{n}\n" for n in self.ahead)
        if args[0] == "rev-list":
            if args[1] == "--count":
                spec = args[2]
                if spec.startswith("main.."):
                    name = spec.split("main..", 1)[1].split("/", 1)[1]
                    return str(self._ahead_of(name))
                # <ref>..main ⇒ 落后数：随便给个非零，避免被误判成「已合并」
                return "7"
            return ""
        if args[0] == "log":
            if "-1" in args:
                return "2026-10-21\x00某条提交"
            return "某条提交\n"
        return ""


class FakePush:
    """记录 `git push` 调用；不真的联网。"""

    def __init__(self, fail_on: set[str] | None = None):
        self.pushed: list[list[str]] = []
        self.fail_on = fail_on or set()

    def __call__(self, cmd, cwd=None, capture_output=False, text=False):
        if cmd[:2] == ["git", "push"]:
            self.pushed.append(list(cmd))
            name = cmd[cmd.index("--delete") + 1]
            if name in self.fail_on:
                return subprocess.CompletedProcess(cmd, 1, "", "boom")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def wired(monkeypatch):
    """装好假的 git 与假 push；返回设置函数。"""
    holder = {"git": None, "push": None}

    def _wire(ahead: dict[str, int], fail_on: set[str] | None = None,
              race: dict[str, int] | None = None):
        holder["git"] = FakeGit(ahead, race)
        holder["push"] = FakePush(fail_on)
        monkeypatch.setattr(pmb, "_git", holder["git"])
        monkeypatch.setattr(pmb.subprocess, "run", holder["push"])
        return holder

    return _wire


# ── ① 默认只读 ──────────────────────────────────────────────
def test_默认不删任何东西(wired):
    w = wired({"feat/a": 0, "feat/b": 3})
    assert pmb.main([]) == 0
    assert w["push"].pushed == [], "默认模式绝不能发 push"


def test_不传_apply就没有删除动作(wired):
    w = wired({"feat/a": 0})
    pmb.main(["--only", "feat/"])
    assert w["push"].pushed == []


# ── ② 已合并的删、未合并的不删 ────────────────────────────────
def test_apply只删已合并的(wired):
    w = wired({"feat/merged": 0, "feat/live": 3})
    assert pmb.main(["--apply"]) == 0
    deleted = [c[c.index("--delete") + 1] for c in w["push"].pushed]
    assert deleted == ["feat/merged"], "独有提交 > 0 的分支不许被 --apply 删掉"


def test_main永不被删(wired):
    w = wired({"main": 0, "feat/a": 0})
    pmb.main(["--apply"])
    deleted = [c[c.index("--delete") + 1] for c in w["push"].pushed]
    assert "main" not in deleted


# ── ③ 显式授权路径的闸门（⚠ 本文件最要紧的一条） ──────────────
def test_未合并分支必须逐条点名才删(wired):
    w = wired({"feat/live": 3})
    assert pmb.main(["--apply-unmerged"]) == 2, "没点名就得拒绝"
    assert w["push"].pushed == []


def test_点名之后确实删得掉(wired):
    """⚠⚠ 2026-10-21 的 bug 就在这里：曾被「独有提交 > 0」判成竞态而跳过。"""
    w = wired({"feat/live": 3})
    assert pmb.main(["--apply-unmerged", "--allow", "feat/live"]) == 0
    deleted = [c[c.index("--delete") + 1] for c in w["push"].pushed]
    assert deleted == ["feat/live"], "被 --allow 点名的分支必须真的删掉"


def test_点名之外的分支不受影响(wired):
    w = wired({"feat/a": 3, "feat/b": 5})
    pmb.main(["--apply-unmerged", "--allow", "feat/a"])
    deleted = [c[c.index("--delete") + 1] for c in w["push"].pushed]
    assert deleted == ["feat/a"]


def test_已合并路径的闸门仍然是独有提交为零(wired):
    """⚖ 两条路径的闸门不同，但「已合并」这条闸门不能被放宽。"""
    w = wired({"feat/live": 3})
    pmb.main(["--apply"])
    assert w["push"].pushed == []


# ── ③b 竞态守卫（⚠ 这条在补上之前是**测不到**的） ─────────────
def test_判定之后有人推了新提交就不删(wired):
    """⚠⚠ 竞态窗口：判定「已合并」之后、真删之前，有人往分支上又推了提交。

    ⚗ 这条闸门**在 `_delete` 里面**，而「哪些分支要删」是在更早的过滤里
    决定的 ⇒ ⛔ 只 mock 一个恒定的 ahead 值，**根本走不到它**。

    ⇒ 必须让 ahead **随调用次数变化**：判定阶段读 0，删除阶段读 > 0。
    ⚖ 实测 2026-10-21：第一次写这条用例时把闸门整个变异掉，12 条用例
    **照样全绿** —— 那是一条**等价变异**（no-op mutant），不是「有牙齿」。
    """
    w = wired({"feat/race": 0}, race={"feat/race": 3})
    pmb.main(["--apply"])
    assert w["push"].pushed == [], "竞态窗口里必须放弃删除，而不是照删不误"


# ── ④ 前缀过滤 ──────────────────────────────────────────────
def test_only只处理匹配的(wired):
    w = wired({"codex/a": 0, "feat/b": 0})
    pmb.main(["--apply", "--only", "codex/"])
    deleted = [c[c.index("--delete") + 1] for c in w["push"].pushed]
    assert deleted == ["codex/a"]


def test_exclude跳过匹配的(wired):
    w = wired({"codex/a": 0, "feat/b": 0})
    pmb.main(["--apply", "--exclude", "codex/"])
    deleted = [c[c.index("--delete") + 1] for c in w["push"].pushed]
    assert deleted == ["feat/b"]


# ── ⑤ 失败要如实报出来 ──────────────────────────────────────
def test_删失败会被计为失败(wired):
    w = wired({"feat/a": 0}, fail_on={"feat/a"})
    assert pmb.main(["--apply"]) == 1, "有失败项时退出码必须是 1"


def test_脚本默认只读这件事写在docstring里():
    """⚖ 工具的契约要写在工具自己身上，而不是只写在调用者的记忆里。"""
    doc = (ROOT / "scripts" / "release" / "prune_merged_branches.py").read_text(encoding="utf-8")
    assert "默认只读" in doc, "docstring 必须写明「默认只读」"
    assert "--apply-unmerged" in doc and "--allow" in doc
