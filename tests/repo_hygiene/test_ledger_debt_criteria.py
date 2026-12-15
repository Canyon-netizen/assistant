# -*- coding: utf-8 -*-
"""守卫：债表里「还欠着」的债必须**说得清它卡在哪**，且它挂着的判据必须是真的。

## 这道守卫钉的是什么

⚖⚠⚖ **2026-10-23 实测（第四十四轮 · 抓到 D39）**：
一笔债的判据**已经绿了**（产品早就修好了 —— venue 筛选已改读
`meta_json.venue_status` + 反查表），⇒ ⇒ 而债表里它**还挂着「⚠ 还欠着」**
⇒ ⇒ **债表在撒谎** ⇒ ⇒ 下一个会话会照着它去干活 ⇒ ⇒ 白干。

⚖⚠⚖ **同一场测量还抓到三样**：

| 抓到什么 | 实测数 |
|---|---:|
| ① 「还欠着」的债，**阻塞格是空的** ⇒ 「它到底卡在哪」只能靠人读 | **9** |
| ② 只写了「**不阻塞本轮**」⇒ 那是**优先级**，不是**卡点** | **3** |
| ③ 判据引用指向**已改名 / 已不存在**的东西 ⇒ 债挂在**不存在的判据**上 | **2** |

⇒ ⇒ 三件事的共同形状：**债表是散文，不是可执行清单** ⇒ ⇒ 人读必漏
⇒ ⇒ 而账本 §2.6 早就把「**四道判据都绿**反而是最危险的信号」写成过教训。

## 五条判据

| 判据 | 钉的是 |
|---|---|
| **D1** | 「还欠着」的债 ⇒ 它那张表的**最后一格**（阻塞 / 代价 / 备选）**非空**，且**不是**「不阻塞本轮」这类**优先级**话 |
| **D2** | 挂在**未还**债（还欠着 / 已还一半）上的判据引用 ⇒ 文件必须存在；若像判据 ⇒ 必须能被 pytest **收集到** |
| **D3** | 挂在**「还欠着」**债上的判据 ⇒ 跑它 ⇒ **绿** ⇒ 判红（**判据绿了债还挂着 = 债表撒谎**） |
| **D4** | 债表不许被**删空**（< 30 条 ⇒ 判红）⇒ ⇒ 「没有债」不等于「没有债要还」 |
| **D5** | 账本里**「债的账」那个数**必须与实际相符 ⇒ ⇒ **不许手数**（第四十三轮把 28/26 手数成 27/27 ⇒ ⇒ 本轮当场抓到 ⇒ ⇒ 那就让它**当场核**） |

⚖ **D3 只判「绿」这一种坏**：
⚖ **xfailed**（`tests/known_red.json` 登记过的已知红）**算还欠着** ✓
⇒ ⇒ 本守卫与那张已知红表是**一套**的（红 ⇒ 登记 ⇒ xfailed ⇒ 还欠着 ✓）。
⚖⚠ **「跳过」与「没找到」也算坏**：它们表示**判不了**
⇒ ⇒ 而账本的老规矩是「**「没检查」与「检查了、没有」必须长得不一样**」
⇒ ⇒ 所以「判不了」不许悄悄放过 ⇒ ⇒ 逼着人换成能跑的判据，或写清为什么判不了。

⚖⚠ **D3 的代价**：要在守卫里跑 pytest ⇒ ⇒ **只跑挂在「还欠着」债上的那几条**
（现在 1 条）⇒ ⇒ 不是全量回归 ⇒ ⇒ 几秒。
⚖ **递归防护**：子进程打上环境标记 ⇒ ⇒ 万一哪天有债挂在这道守卫自己身上
⇒ ⇒ 它会**跳过**自己而不是无限套娃。

## 与既有守卫的关系

⚖ **同一把尺子不许分家**：本文件**复用**账本结构守卫的解析器
（`test_ledger_structure.py` 的 `_cells` / `_debt_tables` / `_status_index` /
`_normalize_status`）⇒ ⇒ 债表的切列逻辑只有**一份**
⇒ ⇒ 不会「账本说 7 列、判据说 6 列」。

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_ledger_debt_criteria.py -q
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs" / "knowledge" / "ledger.md"
PY = sys.executable

#: 子进程标记 ⇒ 防止「守卫跑守卫」的无限套娃
CHILD_MARK = "MAVIS_LEDGER_DEBT_CRITERIA_CHILD"

#: 判据引用的形状：`路径.py::a::b`（链式）。
#:
#: ⚠⚠⚠ **本正则第一版有 bug，2026-10-23 当场抓到**：写成
#: `(tests/[\w./-]+\.py::…)` ⇒ ⇒ 它会从 **`skills/tests/test_semantic.py`**
#: 里**截个尾巴** `tests/test_semantic.py` ⇒ ⇒ 于是我打出「**4 处引用指向
#: 不存在的文件**」的结论 ⇒ ⇒ 而账本的路径**本来就是对的**
#: ⇒ ⇒ 差一步就去「修」一个没坏的东西（账本 §6 的老教训：
#: 「**尺子错了不只报错，它会让你去『修』一个没坏的东西**」）。
#:
#: ✅ 修法：① 路径允许**任意层前缀**（`skills/…` · `app/backend/…`）
#: ② 开头加**负向后顾** ⇒ ⇒ 路径**不能从另一个路径的中间开始**
NODE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.py(?:::[A-Za-z0-9_一-鿿]+)*)")

#: 「像判据」的判别：`test_xxx` 或 `TestXxx`（类）
def _looks_like_criterion(names: List[str]) -> bool:
    return any(n.startswith("test_") or n.startswith("Test") for n in names)


def _load_ledger_parser():
    """复用账本结构守卫的解析器 —— **同一把尺子不许分家**。"""
    path = ROOT / "tests" / "repo_hygiene" / "test_ledger_structure.py"
    spec = importlib.util.spec_from_file_location("_ledger_structure", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TLS = _load_ledger_parser()


# ── 装置 ────────────────────────────────────────────────────────────

def _ledger_text() -> str:
    return LEDGER.read_text(encoding="utf-8")


def _debt_rows(text: str) -> List[Dict]:
    """⇒ 债表的每一行：`{id, status, last_cell, header, line}`。"""
    out: List[Dict] = []
    for _line_no, header, rows in TLS._debt_tables(text):
        idx = TLS._status_index(header)
        for row in rows:
            m = TLS._DEBT_ROW.match(row)
            if not m:
                continue
            cells = TLS._cells(row)
            raw = cells[idx] if (idx is not None and idx < len(cells)) else None
            out.append({
                "id": "D" + m.group(1),
                "status": TLS._normalize_status(raw),
                "last_cell": cells[-1].strip() if cells else "",
                "header": [c.strip() for c in header],
                "line": row,
            })
    return out


def _is_priority_only(cell: str) -> bool:
    """这一格是不是**只说了优先级**（而没说卡在哪）？

    ⚖ 「不阻塞本轮」是**什么时候做**，不是**卡在哪** ⇒ ⇒ 两者必须长得不一样。
    """
    s = cell.strip()
    s = re.sub(r"^[*\s]*", "", s)
    s = re.sub(r"^[⚖⚠⛔🔴🟡✅]*", "", s).strip()
    s = s.strip("*").strip()
    if not s or s in {"——", "-", "—", "N/A", "无"}:
        return True
    return s.startswith("不阻塞本轮") or s.startswith("本轮不阻塞")


def _node_refs(line: str) -> List[str]:
    """行里引用的判据 node id（去重、保序）。"""
    out: List[str] = []
    for m in NODE_RE.finditer(line):
        n = m.group(1)
        if n not in out:
            out.append(n)
    return out


# ── 子进程 ──────────────────────────────────────────────────────────

def _collectible(node: str) -> bool:
    """这个 node id 能不能被 pytest 收集到？"""
    env = dict(os.environ)
    env[CHILD_MARK] = "1"
    try:
        r = subprocess.run([PY, "-m", "pytest", "--collect-only", "-q", node],
                           cwd=str(ROOT), capture_output=True, text=True,
                           env=env, timeout=60)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0 and node in r.stdout


def _verdict(node: str, timeout: int = 60) -> str:
    """跑这条判据 ⇒ 判决：`红` / `xfailed` / `绿` / `跳过` / `没找到` / `超时`。

    ⚖⚠ **超时不是判决** ⇒ ⇒ 「超时」与「跳过」一样表示**判不了**
    ⇒ ⇒ 守卫 D3 把它们判红（因为「没检查」与「检查了、没有」必须长得不一样）
    ⇒ ⇒ ⚖ 但探针（`scripts/probes/probe_ledger_debt_criteria.py`）会把超时**放宽**：
    那条前端判据要 **110 s**（172 条 .mjs）⇒ ⇒ 60 s 的默认预算会把它误判成「超时」。
    """
    env = dict(os.environ)
    env[CHILD_MARK] = "1"
    try:
        r = subprocess.run([PY, "-m", "pytest", node, "-q", "--no-header", "-p",
                            "no:cacheprovider"],
                           cwd=str(ROOT), capture_output=True, text=True,
                           env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "超时"
    if r.returncode not in (0, 1):
        return "没找到"
    summary = ""
    for line in r.stdout.splitlines():
        if re.match(r"^\d+ ", line.strip()) and " in " in line:
            summary = line.strip()
    if r.returncode != 0:
        return "红"
    if "xfailed" in summary or "xpassed" in summary:
        return "xfailed"
    if "passed" in summary:
        return "绿"
    if "skipped" in summary:
        return "跳过"
    return "没找到"


# ── 判据 ────────────────────────────────────────────────────────────

def test_D1_还欠着的债必须说清卡在哪() -> None:
    """⚖⚠ **「还欠着」却说不出卡在哪** ⇒ ⇒ 没人能判断它到底还欠不欠。

    ⚖ 实测（2026-10-23）：**9 条**阻塞格是空的、**3 条**只写了「不阻塞本轮」。
    """
    bad: List[str] = []
    for row in _debt_rows(_ledger_text()):
        if row["status"] != "还欠着":
            continue
        cell = row["last_cell"]
        if _is_priority_only(cell):
            bad.append("%s（最后一格=%r）" % (row["id"], cell[:40]))
    assert not bad, (
        "这些「还欠着」的债**没有说清卡在哪**（最后一格是空的，或只写了"
        "「不阻塞本轮」这种优先级话）⇒ ⇒ 债表必须写清它卡在哪 / 代价多少 / "
        "有哪些备选：%s" % bad)


def test_D2_未还的债挂着的判据必须存在() -> None:
    """⚖⚠ 债挂在**不存在的判据**上 ⇒ ⇒ 那条判据等于没有。

    ⚖ 实测（2026-10-23）：**2 处**引用指向了已改名 / 已不存在的东西
    （`tests/d1_per_spec/…::test_samples_are_time_ordered` 那两条 ——
    函数名已改，pytest 收不到）。
    """
    bad: List[str] = []
    for row in _debt_rows(_ledger_text()):
        if row["status"] not in ("还欠着", "已还一半"):
            continue
        for node in _node_refs(row["line"]):
            parts = node.split("::")
            if len(parts) < 2:
                continue  # ⚖ 散文里提到的**文件**（没有 `::`）不是判据引用
            path = ROOT / parts[0]
            if not path.is_file():
                bad.append("%s → 文件不存在：%s" % (row["id"], parts[0]))
                continue
            if not _looks_like_criterion(parts[1:]):
                continue  # ⚖ 指向的是实现（helper），不是判据
            if not _collectible(node):
                bad.append("%s → 收不到：%s" % (row["id"], node))
    assert not bad, (
        "这些债挂着的判据**收不到**（文件没了，或函数改名了）⇒ ⇒ "
        "那条判据等于没有：%s" % bad)


def test_D3_判据绿了债还挂着就是撒谎() -> None:
    """⚖⚠⚖ **本守卫的核心一条**。

    ⚖ 实测（2026-10-23）：**D39** 的判据已经绿了（产品早修好）
    ⇒ ⇒ 而它还挂着「⚠ 还欠着」⇒ ⇒ **债表在撒谎**。

    ⚖ 只有 **xfailed**（已登记的已知红）**算还欠着**；
    ⚖ 「跳过 / 没找到 / 超时」也算坏 ⇒ ⇒ 它们表示**判不了**
    ⇒ ⇒ 而「没检查」与「检查了、没有」必须长得不一样。
    """
    bad: List[str] = []
    checked: List[str] = []
    for row in _debt_rows(_ledger_text()):
        if row["status"] != "还欠着":
            continue
        for node in _node_refs(row["line"]):
            parts = node.split("::")
            if not _looks_like_criterion(parts[1:]):
                continue
            v = _verdict(node)
            checked.append("%s → %s" % (row["id"], v))
            if v not in ("红", "xfailed"):
                bad.append("%s → 判据「%s」的判决是「%s」" % (row["id"], node, v))
    assert not bad, (
        "「还欠着」的债挂着的判据**不是红的** ⇒ ⇒ 判据绿了债还挂着 = **债表在撒谎**"
        "（或那条判据根本判不了 ⇒ 「没检查」与「检查了、没有」必须长得不一样）："
        "%s；本轮实跑：%s" % (bad, checked))


def test_D4_债表不许被删空() -> None:
    """⚖ 「没有债」不等于「没有债要还」⇒ ⇒ 债表被清空时必须判红。"""
    rows = _debt_rows(_ledger_text())
    assert len(rows) >= 30, (
        "账本里的债只剩 %d 条 ⇒ ⇒ 债表被删空/大删 ⇒ ⇒ 那些债就没人记着了"
        % len(rows))


def test_D5_债的账那个数必须与实际相符() -> None:
    """⚖⚠⚖ **本轮抓到的第二个自伤**：第四十三轮的收据把债的数**写错了**。

    ⚖ 它写的是「`已还` **27** · `还欠着` **27**」⇒ ⇒ 而用守卫**同一把尺子**
    （`test_ledger_structure.py::_status_map`）重数 ⇒ ⇒ 实际是 **28 / 26**
    ⇒ ⇒ ⚖ **正合这轮的主题**：账本里的数**不许是「看起来对」**
    ⇒ ⇒ **连自己刚写的也会错** ⇒ ⇒ 那这个数就不许**手数** ⇒ ⇒ 必须**当场核**。

    ⚖ **口径**：账本里**最后一处**「债的账」那一行（历史各轮的那几处**不管**
    ⇒ ⇒ 它们说的是**当时**的数 ⇒ ⇒ 改它们等于篡改历史）。
    """
    text = _ledger_text()
    lines = [l for l in text.splitlines() if "债的账" in l]
    assert lines, "账本里找不到「债的账」那一行 ⇒ ⇒ 债的总数没人报了"
    last = lines[-1]
    m = re.search(r"\*\*(\d+)\*\*\s*条", last)
    assert m, "最后一处「债的账」没写出总条数：%r" % last[:120]
    want_total = int(m.group(1))
    # ⚖⚠ **交替顺序要紧**：「已还」是「已还一半」的**前缀**
    #   ⇒ ⇒ 先试长的那个 ⇒ ⇒ 否则「已还一半 **10**」会被读成「已还 10」
    # ⚖⚠ **反引号也要算上**：账本里写的是「`已还` **29**」⇒ ⇒ 中间隔着反引号
    bucket_pat = re.compile(r"`?(已还一半|已还|还欠着|已作废)`?\s*\*\*(\d+)\*\*")
    buckets = {}
    for word, num in bucket_pat.findall(last):
        buckets.setdefault(word, int(num))
    for word in ("已还", "已还一半", "还欠着", "已作废"):
        assert word in buckets, (
            "最后一处「债的账」没写出 `%s` 的数：%r" % (word, last[:200]))

    sm = TLS._status_map(text)
    actual = {"已还": 0, "已还一半": 0, "还欠着": 0, "已作废": 0}
    for num, (_line_no, raw) in sm.items():
        st = TLS._normalize_status(raw)
        assert st is not None, "债 %s 没有状态 ⇒ ⇒ 数不出来" % num
        actual[st] += 1
    assert len(sm) == want_total, (
        "账本写的债是 **%d** 条，实际有 **%d** 条 ⇒ ⇒ 那个数是错的"
        % (want_total, len(sm)))
    for word, n in buckets.items():
        assert actual[word] == n, (
            "账本写 `%s` **%d** 条，实际 **%d** 条 ⇒ ⇒ 那个数是错的"
            % (word, n, actual[word]))


# ── 牙齿自证（不许只搜字符串） ───────────────────────────────────────

def test_守卫自己必须能判红(tmp_path: Path) -> None:
    """⚠⚠ **每条判据都要有一条对应的变异** ⇒ ⇒ 否则它可能只是个恒真的摆设。

    ⚖ 本条自证**判据本身**：拿**造出来的**格子 / 行 / 合成用例喂给同一个检查函数，
    不依赖真库或外部固定用例，保证在 CI、干净工作树与本地环境都可稳定复现。
    """
    # D1：空格子 / 只写优先级 ⇒ 必须被抓；写清卡在哪 ⇒ 必须放过
    assert _is_priority_only(""), "D1 对空格子没反应"
    assert _is_priority_only("——"), "D1 对「——」没反应"
    assert _is_priority_only("⚖ **不阻塞本轮**（本轮没碰这条路）"), \
        "D1 对「不阻塞本轮」没反应"
    assert not _is_priority_only("⛔ **要拍板**（那是用户的文件系统布局）"), \
        "D1 把真正的卡点误判成优先级话"

    # D2：引用形状 ⇒ 链式的也要抓到
    refs = _node_refs("见 `tests/e1/test_x.py::test_y` 与 "
                       "`tests/d1/test_z.py::TestC::test_w`")
    assert refs == ["tests/e1/test_x.py::test_y",
                    "tests/d1/test_z.py::TestC::test_w"], refs
    assert _looks_like_criterion(["test_y"]), "test_ 开头的不算判据"
    assert _looks_like_criterion(["TestC"]), "Test 开头的类不算判据"
    assert not _looks_like_criterion(["find_node"]), "helper 被误判成判据"

    # D3：判决解析 ⇒ 用合成 tmp_path 用例自证「绿 / xfailed / 红 / 跳过」必须分得开
    probe = tmp_path / "test_verdict_probe.py"
    probe.write_text(
        "import pytest\n\n"
        "def test_synth_pass():\n"
        "    assert True\n\n"
        "@pytest.mark.xfail(strict=True, reason='synthetic known-red probe')\n"
        "def test_synth_xfail():\n"
        "    assert False\n\n"
        "def test_synth_fail():\n"
        "    assert False\n\n"
        "@pytest.mark.skip(reason='synthetic skip probe')\n"
        "def test_synth_skip():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    assert _verdict("%s::test_synth_pass" % probe) == "绿", (
        "D3 分不出「绿」⇒ ⇒ 它抓不到 D39 那类撒谎")
    assert _verdict("%s::test_synth_xfail" % probe) == "xfailed", (
        "D3 把「已知红（xfailed）」当成了别的 ⇒ ⇒ 那些债会被误判成撒谎")
    assert _verdict("%s::test_synth_fail" % probe) == "红", (
        "D3 分不出「红」⇒ ⇒ 真实失败会被误判")
    assert _verdict("%s::test_synth_skip" % probe) == "跳过", (
        "D3 分不出「跳过」⇒ ⇒ 判不了的用例会被悄悄放过")
