r"""变异自测不许加载到**上一条变异**的字节码。

缺陷（2026-10-04 实测）
------------------------
`tests/g1/test_aggregate_unevaluated.py::test_变异_gain又变回0` **长期红**，
基线记成「已知失败」。真因不是它自己坏了，而是它**从没验成过**：

    单跑那一条                                  → 绿
    整个文件跑                                  → 红
    往前加任意一条**非变异**用例                 → 仍绿
    往前加紧邻的 `test_变异_空集又变回0分`        → 必红

机制（探针 `.cache/probe/probe_mutant_pyc_collision.py`，带反证）：

    两条变异的净长度变化**恰好相同**
    （`return None` → `return 0.0` 都是 -1 字符）且落在**同一秒**
    ⇒ `_load_mutant`（`spec_from_file_location` + `exec_module`）在第一步
      **写下的 .pyc**，其头部记录的 (mtime 秒, 字节长度) 对第二步**仍然成立**
    ⇒ 第二步加载到的是**第一步的字节码**，`compute_gain` 根本没被变异
    实测：compute_gain(0.0, 0.5)[0] 返回 `None`（未变异值）而不是 `0.0`
    反证：把第一步变异改成长度 **+7** ⇒ 第二步立刻正常（`0.0`）
    ⇒ 判别量是**字节长度**，不是内容。

Python 的字节码缓存校验只比 (mtime 的**秒级整数**, **字节长度**) ——
它不看内容，也不看亚秒时间。等长 + 同秒就足以骗过它。

后果
----
那个文件里 8 条 `test_变异_*` 是干什么的？**证明守卫真的会变红。**
而这个碰撞让它们在真实流程（`make test-all` 按目录跑）里**互相踩**，
「证明」这一步从来没有真正发生过。
它们报的那句「变异未生效：…这条自测本身失效了」是**真话** ——
只是那条真话被当成了可以忽略的基线红。

⚠ 仓库里共 **6 个**会原地改写源码的变异自测，其中 2 个用本文件这套
易损加载器（`tests/g1/test_aggregate_unevaluated.py`、
`skills/tests/test_latex_render_honesty.py`），另 3 个用子进程、1 个用
`importlib.reload`。子进程那条路也读字节码缓存，只是目前**没撞上** ——
「没撞上」是运气，不是机制。⇒ 修在根 conftest 上，一处盖住全部。

修法
----
根 conftest 全局关掉字节码写入：`sys.dont_write_bytecode = True`
（当前进程）+ `PYTHONDONTWRITEBYTECODE=1`（子进程继承）。
字节码根本不落地 ⇒ 不可能有陈旧缓存可撞。

顺带治了同一来源的另一个现象：测试运行会在 **dist 产物内部**写出一批
`__pycache__/*.pyc`（2026-10-04 实测 88 个未跟踪文件，提交前只能手工清掉）。

性能：实测 `tests/e1` 8.04s → 7.40s、`tests/g1` 0.37s → 0.52s，**无可测代价**。

跑法（必须分进程，本仓有已知 mock 泄漏）：
    python3 -m pytest tests/repo_hygiene/test_mutation_loader_bytecode.py -q
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# 加载器与那两个易损自测用的完全同款。
# 刻意不自己造一个「更安全的」实现 —— 那样测的就不是生产里真正在用的那条路。
def _load_by_spec(path: Path, tag: str):
    spec = importlib.util.spec_from_file_location("probe_mut_" + tag, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ═══════════════ ① 开关真的开着 ═══════════════


class TestBytecodeCacheIsOff:
    def test_当前进程不许写字节码(self):
        """这是全部修复的支点。关掉它 ⇒ 下面那条行为判据会确定性变红。"""
        assert sys.dont_write_bytecode is True, (
            "根 conftest 必须在导入期把 sys.dont_write_bytecode 置 True。"
            "没置的话，变异自测会加载到上一条变异的字节码"
            "（见本文件模块 docstring 的实测记录）"
        )

    def test_子进程也继承(self):
        """3 个变异自测靠**子进程**加载变异的文件。

        子进程是新解释器，父进程的 `sys.dont_write_bytecode` 传不过去 ——
        必须靠环境变量。所以这一条不是冗余。
        """
        assert os.environ.get("PYTHONDONTWRITEBYTECODE") == "1", (
            "PYTHONDONTWRITEBYTECODE 必须导出，子进程才不会写/读字节码缓存"
        )

    def test_子进程真的不落地字节码(self, tmp_path):
        """行为判据：起一个子进程 import 一个模块，`__pycache__` 不该出现。"""
        (tmp_path / "child_mod.py").write_text("X = 1\n", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); import child_mod; print(child_mod.X)"
             % str(tmp_path)],
            cwd=ROOT, env=dict(os.environ), capture_output=True, text=True, timeout=120,
        )
        assert r.returncode == 0, r.stderr[-500:]
        assert r.stdout.strip() == "1"
        assert not (tmp_path / "__pycache__").exists(), (
            "子进程仍在写字节码 ⇒ 用子进程加载变异的自测仍可能读到陈旧缓存"
        )


# ═══════════════ ② 那个碰撞本身（行为判据）═══════════════


class TestEqualLengthSameSecondMutation:
    """同秒 + 等长的两次变异必须**都**生效。

    这条是本文件的核心。用 `os.utime` 把两次写入的 mtime **秒**钉成同一个，
    所以「有人把开关关掉」时它是**确定性**变红，不靠运气撞同一秒。
    """

    BASE = "VALUE = 'AAA'\n"
    V1 = "VALUE = 'BBB'\n"     # 与 BASE 等长
    V2 = "VALUE = 'CCC'\n"     # 与 V1 等长

    def test_两次等长变异都要被加载到(self, tmp_path):
        src = tmp_path / "mut_probe.py"
        stamp = int(__import__("time").time()) + 5   # 未来的秒：不会与既有缓存相撞

        src.write_text(self.V1, encoding="utf-8")
        os.utime(src, (stamp, stamp))
        got1 = _load_by_spec(src, "t1").VALUE

        src.write_text(self.V2, encoding="utf-8")
        os.utime(src, (stamp, stamp))                 # 同一个秒 + 同一个长度
        got2 = _load_by_spec(src, "t2").VALUE

        assert got1 == "BBB", "第一次变异没生效：%r" % got1
        assert got2 == "CCC", (
            "第二次等长同秒的变异拿到了**第一次**的字节码 —— "
            "这正是 tests/g1 里那条长期红的成因。got=%r" % got2
        )

    def test_等长同秒这条是确定性复现而不是靠运气(self, tmp_path):
        """钉住前提：两次写入的 (mtime 秒, 字节长度) 必须**真的**相同。

        不钉这条，上面那条就可能因为「这两次恰好不在同一秒」而假绿 ——
        那等于把一个概率现象当成守卫。
        """
        src = tmp_path / "mut_probe2.py"
        stamp = 1000000000
        seen = []
        for body in (self.V1, self.V2):
            src.write_text(body, encoding="utf-8")
            os.utime(src, (stamp, stamp))
            st = src.stat()
            seen.append((int(st.st_mtime), st.st_size))
        assert seen[0] == seen[1], (
            "两次写入的 (mtime 秒, 字节长度) 不相同 ⇒ 缓存不会撞，"
            "上面那条判据就没有测到东西：%r" % (seen,)
        )


# ═══════════════ ③ 那些靠「读源码」的自测确实存在 ═══════════════

_MUTATION_SELF_TESTS = [
    "tests/g1/test_aggregate_unevaluated.py",
    "tests/g1/test_unevaluated_is_not_zero.py",
    "tests/app/backend/test_mutation_guard.py",
    "tests/indexer/test_mutation_guard.py",
    "workflows/tests/test_mutation_guard.py",
    "skills/tests/test_mutation_guard.py",
    "skills/tests/test_latex_render_honesty.py",
]


class TestTheAffectedFilesStillExist:
    @pytest.mark.parametrize("rel", _MUTATION_SELF_TESTS)
    def test_文件在(self, rel):
        """它们是本修复要保护的对象。文件被搬走/改名时这里会红，提醒更新本表。"""
        assert (ROOT / rel).is_file(), "%s 不在了（被搬走或改名？）" % rel

    def test_易损加载器只有那两个且都在表里(self):
        """用 `spec_from_file_location` 直接加载被变异文件的那种，最容易撞缓存。

        这个名单是**实测**出来的（2026-10-04 全仓 grep），不是推断：
        另 3 个走子进程、1 个走 importlib.reload，机制不同但同样读缓存 ——
        修在 conftest 上才盖得住全部。
        """
        vulnerable = []
        for rel in _MUTATION_SELF_TESTS:
            text = (ROOT / rel).read_text(encoding="utf-8")
            if "spec_from_file_location" in text:
                vulnerable.append(rel)
        # ⚠ 排序后比：`_MUTATION_SELF_TESTS` 的书写顺序不该决定这个判据的成败
        #   （第一版按书写顺序写死期望值，名单一样却报红 —— 判据自己写反了序）。
        assert sorted(vulnerable) == sorted([
            "skills/tests/test_latex_render_honesty.py",
            "tests/g1/test_aggregate_unevaluated.py",
        ]), "易损加载器的名单变了：%r（修法在 conftest 上，名单变了要回来核对）" % vulnerable


# 「本文件不许读真库」这条不在这里重复实现 ——
# 仓库已有 `tests/repo_hygiene/test_tests_dont_write_real_library.py` 全仓管着。
# ⚠ 第一版我在这里又写了一条，两种写法都撞了同一个自指陷阱：
#   扫全文 ⇒ 咬到这个 docstring 自己；
#   走 AST  ⇒ 函数 docstring 也是 Constant，而 needle 列表本身也在代码里。
# 与其把它写复杂，不如认出去重：已有守卫管得了的事不要再造一份。
