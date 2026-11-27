"""守卫：回归报告必须**说真话** —— 收集期错误也算红，空条目不许消失。

## 病根（账本 **D32③** 与 **D25-④**，**同一处**）

「红的数」这个数，本仓**从来没有任何工具算过**：

- ⚖ `make test-all` 的**门是对的** —— 逐条目 `pytest … || rc=1` ⇒ 任何非零退出码
  （含收集错误、含 exit 5「无用例」）都会让整步判红 ⇒ ⇒ **闸门不漏**
- ⚠⚠ **漏的是「报数」** —— 仓里**没有任何脚本在数红** ⇒ ⇒ 「92 条红 / 150 条红」
  全是**一次性手测数**，手抄进账本 ⇒ ⇒ 下一个接手的人**没法复核**
- ⚠⚠⚠ **收集期错误被 pytest 归成 `error` 而不是 `failed`** ⇒ ⇒ 只数 `failed`
  的报数**偏少** ⇒ ⇒ **「那个目录一条判据都没跑」在报告里根本看不见**

⚖ **现场**（第二十三轮实测）：`tests/f4/test_plugin_sdk.py` **在收集期就
ImportError** ⇒ ⇒ 那个目录**一条用例都没跑**，而它**不计入「92 条红」**
⇒ ⇒ ⇒ **「红」的数还会骗人**。

⚖⚠⚠ **那个现场已经不复现了**（第三十七轮实测：`tests/f4` 现在 **8 passed**，
80 个条目**零收集错误**）⇒ ⇒ 所以这条守卫盯的**不是那一个现场**，
而是**那个机制**：**任何条目只要收不起来，报告就必须说**。

## 这条守卫钉的是什么

| 判据 | 钉的是 |
|---|---|
| **R1** | 报告工具**在仓里**且**被 git 跟踪**（不许只是「文件在那儿」） |
| **R2** | **收集期错误必须计入红**（这是 **D32③** 的本体） |
| **R3** | 「**一条判据都没跑**」的条目必须**单独列出来**（**D25-④** 的后半句） |
| **R4** | **skipped / xfailed / warnings 不许算红**（反向臂：报告不许把噪声当红） |
| **R5** | 条目数与清单**对不上** ⇒ 工具必须**响亮失败**（不许报「全绿」） |
| **R6** | **变异自证**：把「error 计入红」那一行改掉 ⇒ 结论必须变 |
| **R11** | 报告必须**说得出缺哪个第三方包**（**D25③** 的环境臂） |
| **R12** | 报告必须**把缺仓内模块归成产品**（**D25③** 的产品臂） |
| **R13** | **反向臂**：不是缺包引起的红**不许**被塞进「缺依赖」桶 |
| **R14** | 分类**不许是硬编码名单**（合成清单**双向**钉住规则本身） |
| **R15** | **变异自证**：把分类那一行改掉 ⇒ 结论必须变 |

⚖⚠ **R5 是「恒绿不是绿」那条纪律的落点**：一份少了条目的日志，
如果工具照样报「全绿」，那这份报告就**比没有更坏** ——
它会让「跑过了」和「没跑」长得一样。

⚖⚠ **R6 的变异方式**：复制工具源码 → 改掉那一行 → 跑**副本** ⇒
⇒ 副本的结论必须与真身不同 ⇒ ⇒ 证明那一行**承重**
⇒ ⇒ 而 **R2** 盯的就是真身 ⇒ ⇒ 两者合起来才是牙齿。
⚠ **不许**直接改真身（那会把产品改坏，且违反「变异台必须还原」的纪律）。

## 第二件事：**说得出「缺哪个包」**（账本 **D25 处方 ③**）

⚖ **D25 原文**：「**判据侧**（仍未做）：缺依赖的用例**不许红得莫名其妙**
⇒ 报告里要能一眼看出『**缺哪个包**』」

⚖⚠ **为什么这条值得单独做**：一个条目红了，读者能看到的只有「**它红了**」
⇒ ⇒ 而「它红」至少有**两种**根因，**处置方式完全相反**：

| 根因 | 例子 | 该找谁 |
|---|---|---|
| **产品**：仓里本该有这个模块，却没就位 | `core.report_compose_missing_xyz` | **改产品**（代码没写 / 没提交） |
| **环境**：第三方包没装 | `sklearn` | **装依赖**（或把它声明进 requirements） |

⚗ 不分 ⇒ 接手的人只能**逐条去猜** ⇒ ⇒ 「红的数」虽然有人能复核了，
**红的原因**还是**猜的** ⇒ ⇒ 复核只做了一半。

⚖ **分类规则必须写死，不然就是猜的**：
⚖ **X 的任一前缀被仓拥有**（`git ls-files` 里有 `P == 前缀` 或
`P.startswith(前缀 + "/")`）⇒ ⇒ **产品**；否则 ⇒ ⇒ **环境**。

⚠⚠ **不许硬编码名单**（`sklearn` 叫环境、`core.*` 叫产品）⇒
⚗ 仓一改名 / 一拆包 / 一换依赖，那份名单就**静默过期**
⇒ ⇒ **R14** 用**合成清单**双向钉住规则本身。

⚠⚠ **守卫不许只信工具的输出** —— 那样工具被改坏时守卫**不会红**
⇒ ⇒ **R14** 直接调工具的**纯函数**并给出**它自己知道的正确答案**
⇒ ⇒ **R15** 再用变异台证明那一行**承重**
⇒ ⇒ 三层合起来才是牙齿。

## 与既有守卫的关系

| 守卫 | 钉的是 |
|---|---|
| `tests/repo_hygiene/test_test_dirs_are_registered.py` | 清单**登记**得对不对 |
| `tests/repo_hygiene/test_known_red_registry.py` | 已知红**那张表**的完整性 |
| **本文件** | 一次回归**报出来的数**对不对 |

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_test_entry_report.py -q
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "scripts" / "test_entry_report.py"

#: 夹具与产物都落在 `.cache/` 下 —— 仓内 gitignore 的目录。
#: ⚠⚠ **不许依赖 `.runtime/` 存在**：它被 gitignore ⇒ 全新 clone 上没有
#: ⇒ ⇒ 依赖它的判据**在 clone 上会判红**（第三十六轮踩过这个坑）。
#: ⇒ `.cache/` 由本文件**当场创建**，不假设它存在。
FIXDIR = ROOT / ".cache" / "probe" / "regression_report"


# ── 装置 ────────────────────────────────────────────────────────────

def _run_tool(log: Path, entries_file: Path, extra: Tuple[str, ...] = ()) -> Tuple[int, dict]:
    """跑一次报告工具 ⇒ (退出码, 报告 dict)。

    ⚠ **退出码是契约的一部分**：0 = 无红 · 1 = 有红 · 2 = **看不懂 / 不是全量**。
    """
    out = FIXDIR / "report.json"
    if out.exists():
        out.unlink()
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.test_entry_report",
         "--log", str(log), "--entries-file", str(entries_file),
         "--json-out", str(out), *extra],
        cwd=str(ROOT), capture_output=True, text=True)
    report = {}
    if out.exists():
        report = json.loads(out.read_text(encoding="utf8"))
    return proc.returncode, report


def _run_pytest(entry_rel: str) -> str:
    """真跑一次 pytest ⇒ 它的输出（**不是**手编的假输出）。"""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", entry_rel, "-q",
         "-p", "no:cacheprovider", "--tb=line"],
        cwd=str(ROOT), capture_output=True, text=True)
    return proc.stdout + proc.stderr


def _make_case(name: str, body: str) -> str:
    """造一个回归条目 ⇒ 返回它**相对仓库根**的路径。

    ⚠ 必须是**相对仓库根**的路径 —— 报告工具靠「这个路径存在」来认条目
    ⇒ ⇒ 夹具路径也得满足这一条，否则工具认不出它。
    """
    d = FIXDIR / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "test_case.py").write_text(body, encoding="utf8")
    return ".cache/probe/regression_report/" + name


def _make_log(pairs: List[Tuple[str, str]]) -> Path:
    """把「条目 + pytest 输出」拼成一份 `make test-all` 形状的日志。"""
    parts = []
    for entry, output in pairs:
        parts.append("=== %s ===\n%s" % (entry, output))
    p = FIXDIR / "log.txt"
    p.write_text("\n".join(parts), encoding="utf8")
    return p


def _make_registry(entries: List[str]) -> Path:
    p = FIXDIR / "entries.txt"
    p.write_text("\n".join(entries) + "\n", encoding="utf8")
    return p


#: 一份**收集期就炸**的测试文件（照 D25-④ 记的那个现场复刻）。
_BROKEN_BODY = (
    "import a_module_that_does_not_exist_anywhere  # noqa\n"
    "\n\ndef test_永远到不了():  # pragma: no cover\n"
    "    assert True\n"
)

#: 一份「有跳过、有预期失败、也有真通过」的测试文件。
_MIXED_BODY = (
    "import pytest\n"
    "\n\n"
    "def test_真通过():\n"
    "    assert True\n"
    "\n\n"
    "@pytest.mark.skip(reason='演示')\n"
    "def test_跳过():\n"
    "    pass\n"
    "\n\n"
    "@pytest.mark.skip(reason='演示')\n"
    "def test_也跳过():\n"
    "    pass\n"
    "\n\n"
    "@pytest.mark.xfail(reason='演示')\n"
    "def test_预期失败():\n"
    "    assert False\n"
)


@pytest.fixture(scope="module", autouse=True)
def _fixdir() -> Path:
    FIXDIR.mkdir(parents=True, exist_ok=True)
    yield FIXDIR


# ── 检查写成纯函数（好让变异台直接调用）────────────────────────────

def _check_error_counted_as_red(report: dict) -> List[str]:
    """收集期错误必须**出现在报告里**且**计入红数**。"""
    bad = []
    s = report.get("summary") or {}
    if (s.get("error") or 0) < 1:
        bad.append("收集期错误没有出现在报告的 error 计数里（error=%r）"
                   % s.get("error"))
    if (s.get("red") or 0) < 1:
        bad.append("收集期错误**没有计入红数**（red=%r）⇒ ⇒ "
                   "「那个目录一条判据都没跑」在报告里就消失了" % s.get("red"))
    return bad


def _check_empty_entry_listed(report: dict) -> List[str]:
    """「一条判据都没跑」的条目必须**单独列出来**。"""
    s = report.get("summary") or {}
    listed = s.get("no_criteria_ran") or []
    if not listed:
        return ["报告没有列出「一条判据都没跑」的条目（no_criteria_ran 为空）"]
    return []


def _check_noise_not_red(report: dict) -> List[str]:
    """skipped / xfailed / warnings **不许**算红。"""
    s = report.get("summary") or {}
    bad = []
    if (s.get("red") or 0) != 0:
        bad.append("只有跳过与预期失败时，红数应该是 0，实际 %r" % s.get("red"))
    if (s.get("skipped") or 0) < 2:
        bad.append("skipped 计数不对：%r（这份日志有 2 条跳过）" % s.get("skipped"))
    if (s.get("xfailed") or 0) < 1:
        bad.append("xfailed 计数不对：%r（这份日志有 1 条预期失败）"
                   % s.get("xfailed"))
    return bad


# ── R1：工具在仓里且被跟踪 ─────────────────────────────────────────

def test_报告工具在仓里且被_git_跟踪():
    assert TOOL.exists(), (
        "报告工具不在仓里：%s\n"
        "⇒ ⇒ 「红的数」这个数**没有任何工具算过** ⇒ ⇒ 「92 条红」那种数"
        "永远是一次性手测数，没人能复核。" % TOOL)
    rel = str(TOOL.relative_to(ROOT))
    proc = subprocess.run(["git", "ls-files", "--error-unmatch", rel],
                          cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0, (
        "%s **没有被 git 跟踪** ⇒ ⇒ 它只存在于某一台机器上 ⇒ ⇒ "
        "换个人接手就又变成「没有工具算红的数」。\n"
        "⇒ 提交它（`git add %s`）。" % (rel, rel))


# ── R2：收集期错误计入红 ───────────────────────────────────────────

def test_收集期错误必须计入红():
    entry = _make_case("case_broken", _BROKEN_BODY)
    log = _make_log([(entry, _run_pytest(entry))])
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, (
        "报告工具没有产出 JSON（退出码 %d）⇒ ⇒ 它的输出契约坏了\n%s"
        % (code, report))
    bad = _check_error_counted_as_red(report)
    assert not bad, (
        "收集期错误没被算进红数 ⇒ ⇒ **「红的数」偏少** ⇒ ⇒ "
        "「那个目录一条判据都没跑」在报告里看不见：\n"
        + "\n".join("  · " + b for b in bad))


# ── R3：「一条判据都没跑」要单独列出来 ──────────────────────────────

def test_一条判据都没跑的条目必须单独列出来():
    entry = _make_case("case_broken2", _BROKEN_BODY)
    log = _make_log([(entry, _run_pytest(entry))])
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    bad = _check_empty_entry_listed(report)
    assert not bad, (
        "报告没有把「这个条目一条判据都没跑」单独列出来 ⇒ ⇒ "
        "读报告的人会以为它跑过了：\n" + "\n".join("  · " + b for b in bad))
    listed = (report.get("summary") or {}).get("no_criteria_ran") or []
    assert entry in listed, (
        "「一条判据都没跑」的列表里没有 %s，实际是 %r" % (entry, listed))


# ── R4：跳过与预期失败不算红（反向臂）──────────────────────────────

def test_跳过与预期失败不许算红():
    entry = _make_case("case_mixed", _MIXED_BODY)
    log = _make_log([(entry, _run_pytest(entry))])
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    bad = _check_noise_not_red(report)
    assert not bad, (
        "报告把噪声当成了红 ⇒ ⇒ 「红的数」会被高估 ⇒ ⇒ "
        "它和「偏少」一样是骗人的：\n" + "\n".join("  · " + b for b in bad))


# ── R5：条目数对不上 ⇒ 响亮失败（不许报「全绿」）────────────────────

def test_条目数对不上必须响亮失败():
    good = _make_case("case_ok", "def test_过():\n    assert True\n")
    missing = _make_case("case_absent", "def test_也在():\n    assert True\n")
    log = _make_log([(good, _run_pytest(good))])
    reg = _make_registry([good, missing])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    assert report.get("complete") is False, (
        "日志里少了条目 %s，报告却说自己是**全量**（complete=True）⇒ ⇒ "
        "「没跑」与「跑过了」在报告里长得一样 ⇒ ⇒ **恒绿不是绿**。"
        % missing)
    assert code == 2, (
        "条目数对不上时退出码必须是 **2**（= 看不懂 / 不是全量），实际是 %d\n"
        "⇒ 退出码 0/1 都会被当成「跑过了」" % code)


def test_日志里有清单外的条目必须响亮失败():
    a = _make_case("case_ok2", "def test_过():\n    assert True\n")
    b = _make_case("case_ok3", "def test_也过():\n    assert True\n")
    log = _make_log([(a, _run_pytest(a)), (b, _run_pytest(b))])
    reg = _make_registry([a])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    assert code == 2, (
        "日志里有清单外的条目 %s，退出码却不是 2（实际 %d）⇒ ⇒ "
        "清单与日志已经分家了，报告却装作没事" % (b, code))


def test_部分回归的判定不许说成_ok():
    """`--partial` 时判定词必须是 **partial**，不是 **ok**。

    ⚠ 为什么要单独钉这一条：**「部分」与「全绿」长得太像**。
    ⇒ 退出码仍可以是 0（部分回归**不是红**），
    但判定词必须让读的人知道「这不是全仓的结论」。
    """
    good = _make_case("case_ok5", "def test_过():\n    assert True\n")
    missing = _make_case("case_absent2", "def test_也在():\n    assert True\n")
    log = _make_log([(good, _run_pytest(good))])
    reg = _make_registry([good, missing])
    code, report = _run_tool(log, reg, extra=("--partial",))
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    assert report.get("verdict") == "partial", (
        "部分回归的判定词是 %r ⇒ ⇒ 它被说成了「ok」⇒ ⇒ "
        "读的人会以为那是**全仓**的结论" % report.get("verdict"))
    assert code == 0, (
        "部分回归**不是红** ⇒ ⇒ 退出码该是 0，实际是 %d" % code)


# ── R6：变异自证 ───────────────────────────────────────────────────

def test_变异自证_把_error_从红里拿掉必须改变结论():
    """复制工具源码 → 改掉「error 计入红」那一行 → 跑副本。

    ⇒ 副本的结论必须与真身**不同** ⇒ ⇒ 证明那一行**承重**
    ⇒ ⇒ 而 R2 盯的就是真身 ⇒ ⇒ 两者合起来才是牙齿。
    """
    assert TOOL.exists(), "报告工具不在仓里：%s" % TOOL
    src = TOOL.read_text(encoding="utf8")
    needle = 'counts.get("error", 0) > 0'
    assert needle in src, (
        "⚠⚠ 工具源码里找不到 %r ⇒ ⇒ **变异台选错了目标** ⇒ ⇒ "
        "这条变异自证没有意义（它证明不了任何东西）。" % needle)
    mutated = src.replace(needle, "False")
    assert mutated != src, "变异没生效"

    mutant = ROOT / "scripts" / "_mut_test_entry_report.py"
    mutant.write_text(mutated, encoding="utf8")
    try:
        entry = _make_case("case_broken3", _BROKEN_BODY)
        log = _make_log([(entry, _run_pytest(entry))])
        reg = _make_registry([entry])
        out = FIXDIR / "mutant_report.json"
        if out.exists():
            out.unlink()
        proc = subprocess.run(
            [sys.executable, "-m", "scripts._mut_test_entry_report",
             "--log", str(log), "--entries-file", str(reg),
             "--json-out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True)
        assert out.exists(), (
            "变异副本跑不出 JSON（退出码 %d）：\n%s"
            % (proc.returncode, proc.stderr[-800:]))
        mutant_report = json.loads(out.read_text(encoding="utf8"))
    finally:
        if mutant.exists():
            mutant.unlink()

    bad = _check_error_counted_as_red(mutant_report)
    assert bad, (
        "⚠⚠ 把「error 计入红」那一行改掉之后，**结论居然没变** ⇒ ⇒ "
        "那一行**根本不承重** ⇒ ⇒ R2 那条判据**没有牙齿**。")


# ── R7：报告工具自己不许把「看不懂」说成「全绿」 ────────────────────

def test_看不懂的日志必须响亮失败():
    """一份**没有汇总行**的日志 ⇒ 工具不许报「全绿」。"""
    entry = _make_case("case_ok4", "def test_过():\n    assert True\n")
    log = FIXDIR / "log_garbage.txt"
    log.write_text("=== %s ===\n这里没有 pytest 的汇总行\n随便一行\n" % entry,
                   encoding="utf8")
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    assert code == 2, (
        "日志里没有汇总行（格式变了 / 日志坏了）⇒ ⇒ 退出码必须是 **2**"
        "（= 看不懂），实际是 %d ⇒ ⇒ 否则「看不懂」会被说成「全绿」" % code)
    s = report.get("summary") or {}
    assert s.get("unparsed"), (
        "报告没有把「看不懂的条目」列出来（unparsed 为空）⇒ ⇒ "
        "读报告的人会以为那些条目跑过了")


def test_解析不出汇总行的条目不许被算成_一条判据都没跑():
    """⚠⚠ **「没跑」与「不知道」必须长得不一样**。

    ⚖ 现场（第三十七轮实测）：`make test-all` 跑到一半时看报告
    ⇒ ⇒ 那个**还在跑**的条目**汇总行还没写出来**
    ⇒ ⇒ 而工具把它报成了「**一条判据都没跑**」
    ⇒ ⇒ ⇒ **「不知道」被说成了「没跑」** ⇒ ⇒ 那是一句**假话**
    ⇒ ⇒ ⇒ 而且它恰好出现在本仓最恨的那类事上：**把没检查的说成检查了、没有**。

    ⇒ ⇒ 解析不出汇总行的条目归 `unparsed` 管，**不许**进 `no_criteria_ran`。
    """
    entry = _make_case("case_ok6", "def test_过():\n    assert True\n")
    log = FIXDIR / "log_nosummary.txt"
    log.write_text("=== %s ===\n跑到一半，汇总行还没写出来\n" % entry,
                   encoding="utf8")
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    s = report.get("summary") or {}
    assert entry in (s.get("unparsed") or []), (
        "这个条目解析不出汇总行，却没被列进 unparsed ⇒ ⇒ 它被当成「跑过了」")
    assert entry not in (s.get("no_criteria_ran") or []), (
        "⚠⚠ 解析不出汇总行的条目被算成「**一条判据都没跑**」⇒ ⇒ "
        "**「不知道」被说成了「没跑」** ⇒ ⇒ 那是一句假话")


# ── R11–R15：说得出「缺哪个包」（账本 **D25 处方 ③**）───────────────

#: 一份「缺**第三方包**」的测试文件。
#:
#: ⚠⚠ **不许用 `sklearn`** —— 那是个**真包** ⇒ 哪天有人装了它 ⇒ 夹具不再失败
#: ⇒ ⇒ 判据会**莫名其妙**地变绿 ⇒ ⇒ 用一个**荒唐到不可能存在**的名字。
_ENV_BODY = (
    "import a_missing_third_party_pkg_xyz  # noqa\n"
    "\n\ndef test_永远到不了():  # pragma: no cover\n"
    "    assert True\n"
)

#: 一份「缺**仓内**模块」的测试文件。
#:
#: ⚖ `core` 是**仓内的包** ⇒ ⇒ 这个模块**本来就该在仓里**
#: ⇒ ⇒ 它缺了是**产品**问题（代码没写 / 没提交），不是「环境少装了一个包」。
#: ⚠ 那个模块名**必须真的不存在**（否则 import 会成功、夹具就不失败了）。
_PROD_BODY = (
    "import core.report_compose_missing_xyz  # noqa\n"
    "\n\ndef test_永远到不了():  # pragma: no cover\n"
    "    assert True\n"
)

#: 一份**纯断言失败**的测试文件（红，但**不是**缺包引起的）。
_PLAIN_FAIL_BODY = (
    "def test_就是失败():\n"
    "    assert False, '红，但不是缺包'\n"
)


def _load_tool():
    """把报告工具当**模块**加载（拿它的纯函数用）。"""
    spec = importlib.util.spec_from_file_location("ter_tool", str(TOOL))
    assert spec is not None and spec.loader is not None, (
        "报告工具加载不了：%s" % TOOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ter_tool"] = mod
    spec.loader.exec_module(mod)
    return mod


def _run_tool_text(log: Path, entries_file: Path) -> str:
    """跑一次报告工具 ⇒ 它的**人读**报告（stdout）。"""
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.test_entry_report",
         "--log", str(log), "--entries-file", str(entries_file)],
        cwd=str(ROOT), capture_output=True, text=True)
    return proc.stdout


def _missing_of(report: dict, key: str) -> List[str]:
    """报告里某一类缺失模块的名字列表。"""
    return (report.get("summary") or {}).get(key) or []


def _check_env_arm(report: dict, module: str) -> List[str]:
    """缺失模块必须**被说得出**，且归到**环境**那一类。"""
    bad = []
    env = _missing_of(report, "env_missing")
    prod = _missing_of(report, "product_missing")
    if module not in env:
        bad.append("报告没把 %r 归进「环境缺依赖」（env_missing=%r）" % (module, env))
    if module in prod:
        bad.append("%r 被归进了「产品」（product_missing=%r）⇒ ⇒ "
                   "它**不是**仓里的东西" % (module, prod))
    return bad


def _check_product_arm(report: dict, module: str) -> List[str]:
    """缺失模块必须**被说得出**，且归到**产品**那一类。"""
    bad = []
    env = _missing_of(report, "env_missing")
    prod = _missing_of(report, "product_missing")
    if module not in prod:
        bad.append("报告没把 %r 归进「仓里本该有」（product_missing=%r）" % (module, prod))
    if module in env:
        bad.append("%r 被归进了「环境缺依赖」（env_missing=%r）⇒ ⇒ "
                   "它是**仓里的模块**，不是第三方包" % (module, env))
    return bad


# ── R11：环境臂 ─────────────────────────────────────────────────────

def test_报告必须说得出缺哪个第三方包():
    """缺依赖的用例**不许红得莫名其妙**（**D25 处方 ③** · 环境臂）。

    ⚖ 读报告的人看到「这个条目红了」时，必须同时看到「**缺哪个包**」。
    """
    entry = _make_case("case_env", _ENV_BODY)
    log = _make_log([(entry, _run_pytest(entry))])
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    bad = _check_env_arm(report, "a_missing_third_party_pkg_xyz")
    assert not bad, (
        "报告没说出「缺 a_missing_third_party_pkg_xyz」⇒ ⇒ 读报告的人只知道"
        "「这个条目红了」，不知道是**环境少装了一个包**⇒ ⇒ 缺依赖的用例"
        "红得莫名其妙：\n" + "\n".join("  · " + b for b in bad))
    text = _run_tool_text(log, reg)
    assert "a_missing_third_party_pkg_xyz" in text, (
        "**人读的报告**里没有出现缺的那个包名 ⇒ ⇒ 「一眼看出缺哪个包」"
        "这条没做到（机器可读的 JSON 里有，但人看的那份没有）：\n%s" % text)


# ── R12：产品臂 ─────────────────────────────────────────────────────

def test_报告必须把缺仓内模块归成产品():
    """缺**仓里本该有**的模块 ⇒ 必须归成**产品**，不是环境（**D25 处方 ③**）。

    ⚖ 这一臂钉的是**归属**：处置方式完全相反 ——
    归错成「环境」⇒ 接手的人会去装依赖（**装不上**）⇒ 债一直挂着。
    """
    entry = _make_case("case_prod", _PROD_BODY)
    log = _make_log([(entry, _run_pytest(entry))])
    reg = _make_registry([entry])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    bad = _check_product_arm(report, "core.report_compose_missing_xyz")
    assert not bad, (
        "报告没把「缺 core.report_compose_missing_xyz」归成**产品**⇒ ⇒ "
        "读的人会去装依赖 ⇒ ⇒ 那是个装不上的包（它在仓里）⇒ ⇒ 债一直挂着：\n"
        + "\n".join("  · " + b for b in bad))


# ── R13：反向臂（不许乱归因）─────────────────────────────────────────

def test_不是缺包引起的红不许被塞进缺依赖桶():
    """⚠⚠ **不许乱归因** —— 一个**纯断言失败**的条目不是「缺依赖」。

    ⚖ 为什么必须钉这一条：一旦报告开始**乱归因**，「缺哪个包」这句话
    就**不可信**了 ⇒ ⇒ 那还不如只说「它红了」⇒ ⇒ 反而更诚实。
    """
    plain = _make_case("case_plain", _PLAIN_FAIL_BODY)
    env = _make_case("case_env2", _ENV_BODY)
    log = _make_log([(plain, _run_pytest(plain)), (env, _run_pytest(env))])
    reg = _make_registry([plain, env])
    code, report = _run_tool(log, reg)
    assert report, "报告工具没有产出 JSON（退出码 %d）" % code
    groups = (report.get("summary") or {}).get("red_groups") or {}
    dep = groups.get("missing_dep") or []
    assert env in dep, (
        "缺包的那个条目没被归进「缺依赖」桶（missing_dep=%r）⇒ ⇒ "
        "报告归因得不全" % dep)
    assert plain not in dep, (
        "一个**纯断言失败**的条目被塞进了「缺依赖」桶 ⇒ ⇒ 报告在**乱归因**"
        "⇒ ⇒ 「缺哪个包」这句话就不可信了（missing_dep=%r）" % dep)
    other = groups.get("other") or []
    assert plain in other, (
        "那个纯断言失败的条目既不在「缺依赖」桶、也不在「其余」桶 ⇒ ⇒ "
        "它**没被归因**（missing_dep=%r · other=%r）" % (dep, other))


# ── R14：分类规则本身（合成清单 · 双向）──────────────────────────────

def test_分类不许是硬编码名单():
    """分类必须由**仓的真相源**决定，不许是硬编码的名单。

    ⚖⚠ **为什么要用合成清单**：真仓库的清单会变 ⇒ ⇒ 用真仓库就钉不住
    「**规则本身对不对**」⇒ ⇒ 这里用**四组合成清单**双向钉住：

    | 模块 | 合成清单 | 期望 |
    |---|---|---|
    | `sklearn` | `["core/x.py"]` | **环境**（仓里没有） |
    | `sklearn` | `["sklearn/__init__.py"]` | **产品**（仓里**有** ⇒ 不是硬编码黑名单） |
    | `core.report_compose_missing_xyz` | `["core/report_compose_missing_xyz.py"]` | **产品** |
    | `core.whatever` | `["other/whatever.py"]` | **环境**（不是「core. 前缀」白名单） |

    ⚖ **守卫不许只信工具的输出** —— 那样工具被改坏时它**不会红**
    ⇒ ⇒ 这里给出的是**守卫自己知道的正确答案**。
    """
    tool = _load_tool()
    fn = getattr(tool, "classify_missing_module", None)
    assert fn is not None, (
        "报告工具没有 classify_missing_module() ⇒ ⇒ 「缺哪个包」这件事"
        "**没法判产品还是环境** ⇒ ⇒ 报告只能报一个光秃秃的名字")
    cases = [
        ("sklearn", ["core/x.py"], "env"),
        ("sklearn", ["sklearn/__init__.py"], "product"),
        ("core.report_compose_missing_xyz",
         ["core/report_compose_missing_xyz.py"], "product"),
        ("core.whatever", ["other/whatever.py"], "env"),
    ]
    bad = []
    for name, tracked, want in cases:
        got = fn(name, tracked)
        if got != want:
            bad.append("%s 在清单 %r 下被判成 %r，期望 %r"
                       % (name, tracked, got, want))
    assert not bad, (
        "分类规则不成立（或被写成了硬编码名单）⇒ ⇒ 报告里的「产品/环境」"
        "是**猜的** ⇒ ⇒ 「缺哪个包」那句话不可信：\n"
        + "\n".join("  · " + b for b in bad))


# ── R15：变异自证（分类那一行承不承重）───────────────────────────────

def test_变异自证_把分类改掉必须改变结论():
    """复制工具源码 → 改掉分类那一行 → 跑副本。

    ⇒ 副本必须不再把「仓内模块」判成产品 ⇒ ⇒ 证明那一行**承重**
    ⇒ ⇒ 而 R12 盯的就是真身 ⇒ ⇒ 两者合起来才是牙齿。
    """
    assert TOOL.exists(), "报告工具不在仓里：%s" % TOOL
    src = TOOL.read_text(encoding="utf8")
    needle = "if _owned_by_repo(name, tracked):"
    assert needle in src, (
        "⚠⚠ 工具源码里找不到 %r ⇒ ⇒ **变异台选错了目标** ⇒ ⇒ "
        "这条变异自证没有意义（它证明不了任何东西）。" % needle)
    mutated = src.replace(needle, "if False:")
    assert mutated != src, "变异没生效"

    mutant = ROOT / "scripts" / "_mut_test_entry_report2.py"
    mutant.write_text(mutated, encoding="utf8")
    try:
        entry = _make_case("case_prod_mut", _PROD_BODY)
        log = _make_log([(entry, _run_pytest(entry))])
        reg = _make_registry([entry])
        out = FIXDIR / "mutant_report2.json"
        if out.exists():
            out.unlink()
        proc = subprocess.run(
            [sys.executable, "-m", "scripts._mut_test_entry_report2",
             "--log", str(log), "--entries-file", str(reg),
             "--json-out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True)
        assert out.exists(), (
            "变异副本跑不出 JSON（退出码 %d）：\n%s"
            % (proc.returncode, proc.stderr[-800:]))
        mutant_report = json.loads(out.read_text(encoding="utf8"))
    finally:
        if mutant.exists():
            mutant.unlink()

    bad = _check_product_arm(mutant_report, "core.report_compose_missing_xyz")
    assert bad, (
        "⚠⚠ 把分类那一行改掉之后，**结论居然没变** ⇒ ⇒ "
        "那一行**根本不承重** ⇒ ⇒ R12 那条判据**没有牙齿**。")


# ── 装置清理：夹具不许留在仓里（它们在 .cache/ 下，但别留垃圾）───────

def test_夹具目录不许在仓库根下留垃圾():
    """变异副本必须被还原掉（不许留在 `scripts/` 里）。"""
    for name in ("_mut_test_entry_report.py", "_mut_test_entry_report2.py"):
        assert not (ROOT / "scripts" / name).exists(), (
            "变异副本 %s 还留在 scripts/ 里 ⇒ ⇒ 它会被 `ruff check .` 扫到、"
            "也会被 `python -m scripts.*` 误跑 ⇒ ⇒ 必须还原" % name)
    # ⚠ 顺手确认 `.cache/` 确实是 gitignore 的目录（夹具落在那里才安全）
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", ".cache/probe/regression_report"],
        cwd=str(ROOT), capture_output=True, text=True)
    assert ignored.returncode == 0, (
        "`.cache/` 没有被 gitignore ⇒ ⇒ 夹具会被当成仓库文件 ⇒ ⇒ "
        "必须换一个被忽略的目录")
