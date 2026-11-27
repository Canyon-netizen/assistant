"""「全仓回归清单」不许和现实分家。

## 起因（2026-10-03）

CLAUDE.md 的「怎么跑」里写着「下面的目录清单是**完整**的（2026-10-03 补上
漏掉的 `tests/workflows`）」。那份清单有 9 项。实测 `tests/` 下有 **58** 个
含 `test_*.py` 的子目录，加 `workflows/tests` / `skills/tests` / `agents/tests` /
`memory/tests`，共 **62** 个 —— 漏了 53 个。

漏掉的里面有 `tests/repo_hygiene`、`tests/e2e_journeys`、`tests/benchmarks`、
`tests/b3`、`tests/c1`、`tests/g1`……

**这不是文档瑕疵，它已经造成过绿灯**：本项目 2026-10-03「加一个工作流模板」
造成 70 条 fixture error 全放行，正是因为 `tests/workflows` 不在那份清单里
（详见 CLAUDE.md「怎么跑」下面那段警告）。

## ⚠⚠ 第二十七轮：漏的不只是**目录**（2026-10-23）

清单**一直**只装目录 ⇒ 而 `tests/` **根目录**下平躺着 **13 个 `test_*.py` 文件**
—— 它们**既不在清单里，也不是任何清单目录的一部分**
⇒ ⇒ `make test-all` **从来没跑过它们**，CI 也从来没跑过它们。

实测规模：**约 1,326 条判据**从未被执行过，其中
`tests/test_skill_auto.py`（375 条）是「技能能不能被自动发现并跑起来」那道闸门，
`tests/test_skill_metadata.py`（559 条）是「技能元数据对不对」那道闸门。

⚖⚠ **为什么一直没被发现**：清单、生成器、守卫**三者一致地漏了同一类东西**
⇒ ⇒ 「三处都对」制造出的假绿，比一处写错更难发现
⇒ ⇒ 这条守卫现在**专门盯这一格**（见下面「根目录下的测试文件都登记了」）。

## 这条测试钉的是什么

**不是**「必须跑全部条目」—— 跑哪些是**速度与信心的取舍**，
一次全跑要好几分钟，不该由一条测试替用户决定。

钉的是**那句话本身**：只要 CLAUDE.md 说「这份清单是完整的」，它就必须完整。
所以：

1. `tests/TEST_DIRS.txt` 必须与**实测**一致（`scripts/gen_test_dirs.py` 重新生成
   后逐字节相同）—— 谁新增了回归对象而忘了重跑脚本，这里就红
2. 那份清单必须**非平凡**（≥ 20 个），防「删到只剩几个就绕过了」
3. 每个登记的条目都**真实存在**
4. 每个登记的**目录**里真有 `test_*.py`（防登记空目录充数）
5. ⚠⚠ **`tests/` 根目录下的每个 `test_*.py` 都必须被登记**
   ⇒ 这条是第二十七轮新加的：**它盯的就是那个盲区本身**
6. ⚠ 登记的**文件**必须真的在 `tests/` 根目录下（不许把子目录里的文件重复登记
   —— 重复登记会让同一个文件跑两遍，而 `test_skill_auto.py` 的 mock 泄漏
   会让第二遍的结论不可信）
7. CLAUDE.md 必须指向生成器与守卫，**不许**再手写一份内联的目录列表 ——
   手写的必然再次腐烂

## 为什么清单要由脚本生成而不是这条测试自己算

如果测试直接拿实测集合和自己比，它永远是绿的，没有牙齿。
真正的事实来源是那个**文件**，而文件的作者是脚本；
测试守的是「文件与现实一致」，不是「现实与自己一致」。

## 跑法

    python3 -m scripts.gen_test_dirs           # 改了回归对象后重跑
    make test-all                               # 按清单全跑（分进程）
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIST_FILE = ROOT / "tests" / "TEST_DIRS.txt"
CLAUDE_MD = ROOT / "CLAUDE.md"

# 防「删到只剩几个就绕过了」的下限。实测 80；给 20 是给未来留余量的宽松值，
# 但足以挡住「清单被削到只剩下那几个最常跑的」。
MIN_DIRS = 20


def _entries() -> list[str]:
    return [ln.strip() for ln in LIST_FILE.read_text(encoding="utf8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def test_清单文件存在():
    assert LIST_FILE.exists(), (
        f"{LIST_FILE.relative_to(ROOT)} 不存在 —— 跑 python3 -m scripts.gen_test_dirs"
    )


def test_清单与实测一致():
    """核心断言：重新生成一遍，必须与已提交的文件逐字节相同。"""
    before = LIST_FILE.read_text(encoding="utf8")
    r = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.gen_test_dirs", "--check"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (
        "tests/TEST_DIRS.txt 已过期（多半是新增了回归对象却没登记）\n"
        + r.stdout + r.stderr
        + "\n跑：python3 -m scripts.gen_test_dirs"
    )
    after = LIST_FILE.read_text(encoding="utf8")
    assert before == after, "--check 说最新但文件变了，自相矛盾"


def test_清单不得被削到失去意义():
    entries = _entries()
    assert len(entries) >= MIN_DIRS, (
        f"清单只剩 {len(entries)} 个条目（下限 {MIN_DIRS}）—— "
        "「清单是完整的」这句话会重新变成假的"
    )


def test_每个登记的条目都真实存在():
    """反向：清单里不能留已删除的目录/文件（同样让「完整」变成假的）。"""
    missing = [e for e in _entries() if not (ROOT / e).exists()]
    assert not missing, "清单里这些条目已不存在：" + "、".join(missing)


def test_每个登记的目录里真有测试文件():
    """防「登记一个空目录充数」⇒ 那会让「跑过了」这句话变假。"""
    empty = []
    for e in _entries():
        p = ROOT / e
        if not p.is_dir():
            continue
        if not any(c.name.startswith("test_") and c.suffix == ".py"
                   for c in p.iterdir() if c.is_file()):
            empty.append(e)
    assert not empty, ("这些目录里一个 test_*.py 都没有，登记它等于假装跑过："
                       + "、".join(empty))


def test_tests_根目录下的测试文件都登记了():
    """⚠⚠ **这条盯的就是第二十七轮那个盲区本身。**

    `tests/` 根目录下每个 `test_*.py` 都必须出现在清单里。
    ⇒ 原来它们**一个都没登记** ⇒ 约 1,326 条判据从未被执行过
    ⇒ 而清单、生成器、守卫**三者一致地漏了** ⇒ 「三处都对」的假绿。
    """
    listed = set(_entries())
    missed = sorted(
        "tests/" + p.name
        for p in (ROOT / "tests").iterdir()
        if p.is_file() and p.name.startswith("test_") and p.suffix == ".py"
        and ("tests/" + p.name) not in listed
    )
    assert not missed, (
        "这些测试文件**不在回归清单里** ⇒ 它们从来没被执行过（清单在骗人）：\n"
        + "\n".join("  · " + m for m in missed)
        + "\n跑：python3 -m scripts.gen_test_dirs"
    )


def test_登记的文件只在_tests_根目录下():
    """⛔ 不许登记子目录里的**文件**（那些已经由「目录」这个条目覆盖了）。

    ⇒ 重复登记 ⇒ 同一个文件跑两遍 ⇒ 而 `tests/test_skill_auto.py` 的 mock
    会泄漏 ⇒ 第二遍的结论不可信。
    """
    bad = []
    for e in _entries():
        p = ROOT / e
        if p.is_file() and p.parent != (ROOT / "tests"):
            bad.append(e)
    assert not bad, ("这些文件不在 tests/ 根目录下，不该按文件登记："
                     + "、".join(bad))


def test_claude_md_指向生成器与守卫():
    txt = CLAUDE_MD.read_text(encoding="utf8")
    assert "scripts.gen_test_dirs" in txt, (
        "CLAUDE.md 没指向生成器 —— 清单会再次腐烂，"
        "而它自己却写着「下面是完整的」"
    )
    assert "test_test_dirs_are_registered" in txt, (
        "CLAUDE.md 没指向这条守卫"
    )


def test_claude_md_不再内联手写目录清单():
    """不许在 CLAUDE.md 里手写一份目录列表。

    手写的那份就是本项目反复被坑的根源（自称「完整」而实际漏 53 个）。
    判据只认一种形态：``for d in <路径列表>; do`` —— 那里内联的路径就是手写清单。

    ⚠ 第一版把这条写反了：它 `assert m` 要求那个循环**必须存在**，
    于是「我刚把循环删掉」反而判红。判据要钉的是「手写清单不许回来」，
    不是「循环必须在」—— 两者在「没有循环」时结论正好相反。
    """
    txt = CLAUDE_MD.read_text(encoding="utf8")
    for m in re.finditer(r"for d in ([^\n;]+); do", txt):
        listed = re.findall(
            r"\b((?:tests|workflows|skills|agents|memory)/[A-Za-z0-9_]+)", m.group(1))
        assert not listed, (
            "CLAUDE.md 又在手写目录清单：" + "、".join(listed) +
            "。改成 make test-all（读 tests/TEST_DIRS.txt，见 scripts/gen_test_dirs.py）"
        )


def test_claude_md_不再出现旧的那份九项清单():
    """把历史上那份「自称完整」的具体内容钉住不许回来。

    这条比「不许出现 for 循环」更具体：有人可能换个写法（表格、逗号串）
    把同样的 9 个目录再写一遍，泛化正则抓不到，得按内容钉。
    """
    txt = CLAUDE_MD.read_text(encoding="utf8")
    # 旧清单的特征：把 9 个目录塞进同一条 for 的参数位
    m = re.search(r"tests/e1[^\n]*tests/app[^\n]*tests/indexer", txt)
    assert not m, "CLAUDE.md 里那份 9 项「完整清单」又回来了（漏了 53 个目录）"
