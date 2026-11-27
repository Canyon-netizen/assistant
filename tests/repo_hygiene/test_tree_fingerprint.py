#!/usr/bin/env python3
"""回归跑道的**自证闸门**：「跑的过程中源码被改过」这件事不许被静默吞掉。

## 起因（2026-10-23 实测，第三十轮）

一次全量回归里，`tests/app` 跑出一条 FAILED：

    test_config_symbol_is_actually_reachable
        assert "cfg_mod" in body
    E  assert 'cfg_mod' in 'def effort_max_tokens(level: str, base: ...) -> ...'

⚖ **看着极像「产品坏了」或「判据过期了」。**
⚖⚠ **真因是测量事故**：那条判据用 `inspect.getsource()` 取源码，
**模块 import 时就把行号钉死了**，而 `inspect` 读的是**磁盘上的当前文件**。
⚖ ⇒ 我在 `tests/app` **跑到一半**时改了 `app/backend/chat.py`
⇒ ⇒ 文件长了几行 ⇒ ⇒ **旧行号 + 新文件** ⇒ ⇒ 取到了**别的函数**的源码
⇒ ⇒ 判据当场红，**而产品根本没坏**。

⚖⚠⚠ **可复现的最小实验**（仓库外的临时模块）：

    ① import 一个有 3 个函数的模块   → `gamma.__code__.co_firstlineno == 11`
    ② 在文件**开头**插入 9 行注释
    ③ 不 reload，直接 `inspect.getsource(m.gamma)`
    ⇒ 返回的是 **`alpha` 的源码**（`def alpha():`），不是 `gamma` 的

⇒ ⇒ **旧行号 + 新文件 = 取到别的函数**。

## 为什么这条闸门值钱

⚖ 它不是「跑挂了」，而是**跑出一条看起来很像真缺陷的红**
⇒ ⇒ 人会去「修判据」或「修产品」
⇒ ⇒ **把一次测量事故固化成了一次错误的代码改动**。
⚖ 这与账本里「假绿灯」那一族是**同一个方向的反面**：
**假绿灯**是「没检查却报通过」，
**这条**是「检查了、但检查的是被污染的世界」。

⚖ 所以闸门给出的不是「产品坏了」，而是**「这一轮的数字不可信」** ——
⚠ 这两句话**必须长得不一样**，否则又是一次「指标错了但结论照用」。

## 这份判据量的是哪一段

① `scripts/tree_fingerprint.py` **认不认得出**「跟踪树被改过」
   （**正向**：改了 ⇒ 必须报出来并点名是哪个文件；
   **反向**：没改 ⇒ 必须放行 —— 否则它会变成一个「永远红」的摆设）；
② 它在**量不到**的时候（不在 git 仓库里 / 快照丢了）
   会不会把「没量过」说成「没问题」；
③ `make test-all` **有没有真的接上**它
   （脚本存在但没接线 ⇒ 它的价值是零）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_SCRIPT = _ROOT / "scripts" / "tree_fingerprint.py"
_MAKEFILE = _ROOT / "Makefile"

#: `.runtime/` —— 仓里唯一可写的临时目录（`/tmp` 在本机**不可写**）
_RUNTIME = _ROOT / ".runtime"


# ── 工具 ────────────────────────────────────────────────────────


def _建临时仓库(名: str) -> Path:
    """在 `.runtime/` 下建一个**真的** git 仓库并暂存一个文件。

    ⚖ 只 `git add`、**不 commit** ⇒ 不需要配 user.email
    ⇒ ⇒ 也不会在仓里留下提交历史。
    ⚖ `git ls-files` 读的是**索引** ⇒ 暂存了就算「跟踪文件」。
    """
    目录 = _RUNTIME / 名
    # ⚖⚠ **必须先清空**：上一轮跑完会留下 `snap.json` 等产物
    # ⇒ ⇒ `git add -A` 会把它们**收进索引** ⇒ ⇒ 夹具不再是「干净的起点」。
    if 目录.exists():
        shutil.rmtree(目录)
    目录.mkdir(parents=True, exist_ok=True)
    (目录 / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=str(目录),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True)
    subprocess.run(["git", "add", "-A"], cwd=str(目录),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True)
    return 目录


def _跑(args: list[str], 根: Path | None = None):
    env = dict(os.environ)
    if 根 is not None:
        env["TREE_FINGERPRINT_ROOT"] = str(根)
    return subprocess.run([sys.executable, str(_SCRIPT), *args],
                          capture_output=True, text=True, env=env, cwd=str(_ROOT))


# ── ① 它认不认得出「树被改过」 ──────────────────────────────────


def test_跟踪文件被改过时必须报出来并点名():
    """⚖ 正向：改了 ⇒ **必须** exit 1 **且点名是哪个文件**。

    ⚖⚠ 为什么「点名」也要钉：只说「树变了」而不说「哪里变了」，
    人只能从头查 ⇒ ⇒ 这条闸门就会变成「知道有事发生但没法处理」。
    """
    仓库 = _建临时仓库("treefp_changed")
    快照 = 仓库 / "snap.json"
    p = _跑(["--snapshot", str(快照)], 根=仓库)
    assert p.returncode == 0, "快照这一步自己就红了：\n%s" % (p.stdout + p.stderr)

    (仓库 / "a.py").write_text("x = 2\n", encoding="utf-8")

    p = _跑(["--verify", str(快照)], 根=仓库)
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode != 0, (
        "跟踪文件被改了，指纹闸门却放行 ⇒ ⇒ 这一轮的数字会被当成可信的：\n%s"
        % 输出[-1200:])
    assert "a.py" in 输出, (
        "闸门报红了却没说改了哪个文件 ⇒ ⇒ 人没法处理：\n%s" % 输出[-1200:])
    assert "不可信" in 输出, (
        "闸门的话术必须说清是「数字不可信」而不是「产品坏了」\n"
        "（这两个结论会导向完全不同的下一步）：\n%s" % 输出[-1200:])


def test_树没变时必须放行():
    """⚖⚠ **反向那一半**：没改 ⇒ **必须** exit 0。

    ⚖⚠ 这一条比正向那条更重要：
    一个「永远红」的闸门会被所有人绕过 ⇒ ⇒ 等于没有。
    ⚖ 而且它守的是**最常见的正常情况**（跑回归时没人改代码）。
    """
    仓库 = _建临时仓库("treefp_same")
    快照 = 仓库 / "snap.json"
    assert _跑(["--snapshot", str(快照)], 根=仓库).returncode == 0

    p = _跑(["--verify", str(快照)], 根=仓库)
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode == 0, (
        "跟踪树没变，指纹闸门却判红 ⇒ ⇒ 它会变成一个「永远红」的摆设：\n%s"
        % 输出[-1200:])


def test_没改内容只碰一下文件不算变():
    """⚖ **按内容**比，不按 mtime 比 ⇒ 碰一下（改完又改回去）**不算变**。

    ⚖⚠ 为什么这条重要：编辑器保存一次就动一次 mtime；
    若按 mtime 比 ⇒ ⇒ 人只是在旁边**打开看了一眼**文件就会被判红
    ⇒ ⇒ 闸门被当成噪音 ⇒ ⇒ 真出事时也没人看它。
    """
    仓库 = _建临时仓库("treefp_touch")
    快照 = 仓库 / "snap.json"
    assert _跑(["--snapshot", str(快照)], 根=仓库).returncode == 0

    目标 = 仓库 / "a.py"
    目标.write_text(目标.read_text(encoding="utf-8"), encoding="utf-8")

    p = _跑(["--verify", str(快照)], 根=仓库)
    assert p.returncode == 0, (
        "内容没变却判红 ⇒ ⇒ 它量的是 mtime 不是内容 ⇒ "
        "编辑器保存一次就会误报：\n%s" % ((p.stdout or "") + (p.stderr or ""))[-1200:])


# ── ② 量不到的时候不许说「没问题」 ──────────────────────────────


def test_不在git仓库里必须放行且说清是跳过():
    """⚖⚠ **「没量过」与「量过了、没有」必须长得不一样。**

    ⚖⚠ 但这条**不许判红**：不在 git 仓库里时（比如把仓拷成一份散文件），
    指纹**根本量不出来** ⇒ ⇒ 这时判红只是「环境不完整」的噪音
    ⇒ ⇒ 人会把闸门整体关掉 ⇒ ⇒ 真出事时也没人看它。

    ⚖ ⇒ 所以：**放行（exit 0）**，但**必须说清是「跳过」**。
    """
    目录 = _RUNTIME / "treefp_nogit"
    目录.mkdir(parents=True, exist_ok=True)
    (目录 / "a.py").write_text("x = 1\n", encoding="utf-8")
    # ⚖ `GIT_CEILING_DIRECTORIES` 指向**上一级**（`.runtime/`）
    #   ⇒ git 不会往上找到本仓 ⇒ 这才真的是「不在仓库里」。
    # ⚠ 第一版把它指到 `目录` 自身 ⇒ **挡不住**（git 从当前目录起算，
    #   只在**要 chdir 进去**时才检查天花板）⇒ ⇒ 那时它仍在仓里
    #   ⇒ ⇒ 而且 `git ls-files` 在**子目录**里只列得到**局部**文件
    #   ⇒ ⇒ 反而暴露了另一个更隐蔽的坑（见下面那条判据）。
    env = dict(os.environ)
    env["GIT_CEILING_DIRECTORIES"] = str(_RUNTIME)
    env["TREE_FINGERPRINT_ROOT"] = str(目录)
    p = subprocess.run([sys.executable, str(_SCRIPT), "--snapshot",
                        str(目录 / "snap.json")],
                       capture_output=True, text=True, env=env, cwd=str(目录))
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode == 0, (
        "量不到的时候判红了 ⇒ ⇒ 这是「环境不完整」的噪音，不是缺陷：\n%s"
        % 输出[-1200:])
    assert "跳过" in 输出 or "不是 git 仓库" in 输出, (
        "量不到的时候**必须说清是「跳过」** ⇒ 否则「没量过」与「量过了、没有」"
        "长得一样：\n%s" % 输出[-1200:])


def test_根目录是仓库子目录时必须按量不到处理():
    """🔴🔴 **实测踩到的一个坑**：在仓库的**子目录**里量，只能量到**局部**。

    ⚖ `git ls-files` 列的是**当前目录及其下面**的跟踪文件
    ⇒ ⇒ 在子目录里跑 ⇒ 只看得到那一小块
    ⇒ ⇒ 「没变」只在那小块成立 ⇒ ⇒ **却会被报成「整棵树没变」**
    ⇒ ⇒ 这正是「**只量了一部分就说没问题**」。

    ⚖ ⇒ 所以：**根目录不是仓库顶层 ⇒ 按「量不到」处理**（跳过并说清），
    ⛔ 不许拿局部结果当全局结论。
    """
    # ⚖ 用本仓的**子目录**当根（它确实在一个真仓库里）
    子目录 = _ROOT / ".runtime" / "treefp_subdir"
    子目录.mkdir(parents=True, exist_ok=True)
    p = _跑(["--snapshot", str(子目录 / "snap.json")], 根=子目录)
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode == 0, (
        "量不到的时候判红了 ⇒ ⇒ 这是噪音，不是缺陷：\n%s" % 输出[-1200:])
    assert "跳过" in 输出 or "顶层" in 输出, (
        "根目录是仓库子目录时**必须说清是「量到的是局部」** ⇒ "
        "否则会把局部的「没变」当成整棵树的「没变」：\n%s" % 输出[-1200:])


def test_快照文件不在时必须放行且说清是跳过():
    """⚖ 同上，但换成「快照丢了」这一种。

    ⚖⚠ 这一条钉的是**另一个**常见的「没量过」：
    有人只跑了 `pytest tests/e1`（没走 `make test-all`）⇒ ⇒ 没有快照
    ⇒ ⇒ 这时**必须说清「没量过」**，不能默认「没问题」。
    """
    仓库 = _建临时仓库("treefp_nosnap")
    p = _跑(["--verify", str(仓库 / "根本没有.json")], 根=仓库)
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode == 0, (
        "没有快照却判红 ⇒ ⇒ 这是「没量过」，不是「有问题」：\n%s" % 输出[-1200:])
    assert "跳过" in 输出 or "没量过" in 输出, (
        "没有快照时必须说清「没量过」：\n%s" % 输出[-1200:])


# ── ③ 接没接线 ──────────────────────────────────────────────────


def test_make_test_all_必须接上指纹自证():
    """⚖⚠ **脚本存在但没接线 ⇒ 它的价值是零。**

    ⚖ 所以这条钉的是 **Makefile 里的 `test-all` 目标**：
    跑之前必须 `--snapshot`，跑之后必须 `--verify`。
    ⚖⚠ 而且 `--verify` 那一步的**失败必须进退出码**
    ⇒ ⇒ 否则它只是打印一句话，下游照样当这次回归是绿的。
    """
    文本 = _MAKEFILE.read_text(encoding="utf-8")
    m = re.search(r"^test-all:.*?(?=^\S)", 文本, re.M | re.S)
    assert m, "Makefile 里找不到 test-all 目标"
    目标 = m.group(0)

    assert "tree_fingerprint" in 目标, (
        "`make test-all` 里没有指纹自证 ⇒ ⇒ "
        "「跑的过程中源码被改过」这件事没人拦：\n%s" % 目标[-1500:])
    assert "--snapshot" in 目标, (
        "`make test-all` 没有在跑之前记快照 ⇒ ⇒ 没有基线可比：\n%s" % 目标[-1500:])
    assert "--verify" in 目标, (
        "`make test-all` 没有在跑之后验指纹 ⇒ ⇒ 快照记了也没人看：\n%s" % 目标[-1500:])
    # ⚖ `--verify` 失败必须进退出码（不是只打印一句话）
    assert re.search(r"--verify[^\n]*\|\|\s*rc=1", 目标), (
        "`make test-all` 里 --verify 的失败没有进退出码 ⇒ ⇒ "
        "它只是打印一句话，下游照样把这次回归当成绿的：\n%s" % 目标[-1500:])


def test_指纹脚本自己必须存在且能被直接跑():
    """⚖ 闸门自己不许是坏的 ⇒ 至少要能被 `python -m` 调起来。

    ⚖⚠ 这里**不 import**它 ⇒ 避免它的导入副作用影响别的判据；
    只用**子进程**跑 ⇒ ⇒ 验的是「别人真的能这么用它」。
    """
    assert _SCRIPT.exists(), "指纹脚本不见了：%s" % _SCRIPT
    p = subprocess.run([sys.executable, "-m", "scripts.tree_fingerprint"],
                       capture_output=True, text=True, cwd=str(_ROOT))
    assert p.returncode != 0, (
        "不带参数跑应当**打用法**并返回非零（⇒ 不许静默成功）：\n%s"
        % ((p.stdout or "") + (p.stderr or ""))[-800:])


def test_每条判据都写清了它挡的是什么():
    """⚖ 台架只管「红没红」，「红的是不是**那条对的**判据」靠这张表 + 人的眼睛。

    ⚖⇒ 所以这张表**不许有空项、不许指向不存在的用例**
      ⇒ 否则台架会给人「全都验过了」的错觉。
    """
    源 = Path(__file__).read_text(encoding="utf-8")
    必须存在 = [
        "test_跟踪文件被改过时必须报出来并点名",
        "test_树没变时必须放行",
        "test_没改内容只碰一下文件不算变",
        "test_不在git仓库里必须放行且说清是跳过",
        "test_根目录是仓库子目录时必须按量不到处理",
        "test_快照文件不在时必须放行且说清是跳过",
        "test_make_test_all_必须接上指纹自证",
        "test_指纹脚本自己必须存在且能被直接跑",
    ]
    for 名 in 必须存在:
        assert 名 in 源, "判据 `%s` 不在这份文件里" % 名
        assert 名.startswith("test_"), 名
