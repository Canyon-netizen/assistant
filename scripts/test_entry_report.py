#!/usr/bin/env python3
"""把一次 `make test-all` 的输出汇成**说真话**的回归报告。

## 为什么要有这个工具（账本 **D32③** 与 **D25④**，同一处）

「红的数」这个数，本仓**从来没有任何工具算过**：

- ⚖ `make test-all` 的**门是对的** —— 逐条目 `pytest … || rc=1`
  ⇒ 任何非零退出码（含收集错误、含 exit 5「无用例」）都会让整步判红
  ⇒ ⇒ **闸门不漏**
- ⚠⚠ **漏的是「报数」** —— 仓里**没有任何脚本在数红**
  ⇒ ⇒ 「92 条红 / 150 条红」全是**一次性手测数**，手抄进账本
  ⇒ ⇒ 下一个接手的人**没法复核**，也没人会发现它漂了
- ⚠⚠⚠ **收集期错误被 pytest 归成 `error` 而不是 `failed`**
  ⇒ ⇒ 只数 `failed` 的报数**偏少**
  ⇒ ⇒ **「那个目录一条判据都没跑」在报告里根本看不见**

⚖ **现场**（第二十三轮实测）：`tests/f4/test_plugin_sdk.py` **在收集期就
ImportError** ⇒ ⇒ 那个目录**一条用例都没跑**，而它**不计入「92 条红」**
⇒ ⇒ ⇒ **「红」的数还会骗人**。

⚖⚠ **那个现场已经不复现**（第三十七轮实测：`tests/f4` 现在 **8 passed**，
80 个条目**零收集错误**）⇒ ⇒ 所以本工具盯的**不是那一个现场**，
而是**那个机制**：**任何条目只要收不起来，报告就必须说**。

## 这个工具的四条纪律

| 纪律 | 落在哪 |
|---|---|
| **收集期错误计入红** | `_is_red()`：`failed` **或** `error` ⇒ 红 |
| **「一条判据都没跑」必须单独列出来** | `summary["no_criteria_ran"]` |
| ⚠ **看不懂 / 不是全量 ⇒ 响亮失败** | 退出码 **2**（≠ 0/1） |
| ⚖ **红的**原因**要说得出「缺哪个包」** | `summary["missing_modules"]` · `product_missing` · `env_missing` · `red_groups` |

⚖⚠ **为什么最后这一条不是可有可无**（账本 **D25 处方 ③**）：
一个条目红了，读者能看到的只有「**它红了**」
⇒ ⇒ 而「它红」至少有**两种**根因，**处置方式完全相反**：

| 根因 | 例子 | 该找谁 |
|---|---|---|
| **产品**：仓里本该有这个模块，却没就位 | `core.report_compose_missing_xyz` | **改产品** |
| **环境**：第三方包没装 | `sklearn` | **装依赖** |

⚗ 不分 ⇒ 接手的人只能**逐条去猜** ⇒ ⇒ 「红的数」虽然有人能复核了，
**红的原因**还是**猜的** ⇒ ⇒ 复核只做了一半。

⚖ **分类规则写死**（不许是猜的）：**X 的任一前缀被仓拥有**
（`git ls-files` 里有 `P == 前缀` 或 `P.startswith(前缀 + "/")`）
⇒ ⇒ **产品**；否则 ⇒ ⇒ **环境**。
⚠⚠ **不许硬编码名单**（`sklearn` 叫环境、`core.*` 叫产品）
⇒ ⇒ 仓一改名 / 一拆包 / 一换依赖，那份名单就**静默过期**。

⚖⚠ **退出码是契约的一部分**：

| 码 | 意思 |
|---:|---|
| **0** | 全量跑完，**没有红** |
| **1** | 有红（用例失败 / 收集期错误 / 条目是空的） |
| **2** | ⚠ **看不懂，或不是全量** —— 日志缺条目 / 有清单外的条目 / 有条目解析不出汇总行 |

⚠⚠ **为什么 2 必须与 0/1 分开**：「看不懂」若也返回 0，
那它就和「跑过了、而且全绿」**长得一样** ⇒ ⇒ **恒绿不是绿**。

## 怎么用

```bash
# ① 跑一次回归（Makefile 的 test-all 会把日志落在 .runtime/last_test_all.log）
make test-all

# ② 出报告
.venv/bin/python -m scripts.test_entry_report --log .runtime/last_test_all.log

# ③ 只跑一部分时（make test CORE=…）：报告必须**明说这是部分回归**
.venv/bin/python -m scripts.test_entry_report --log … --partial
```

## 口径

- **一个条目一个进程**（与 `make test-all` 同口径）—— 报告数的是**那次运行**的数
- **红 = `failed` + `error`** —— ⚠ **收集期错误算红**（**D32③**）
- ⚠ **`skipped` / `xfailed` / `warnings` 不算红** —— 那是噪声，不是欠账
- ⚠ **`strict` 的 xfail 转绿，pytest 自己报成 `failed`** ⇒ 已经含在 `failed` 里
  ⇒ ⇒ 本工具**不再单算** `xpassed`（非 strict 的 xpass 本来就是绿的）
- ⚖ **红的归因**分三桶（`summary["red_groups"]`）：**缺依赖** ·
  **收集期错误（原因未知）** · **其余（原因未知）**
  ⇒ ⚠ 最后那桶**不叫「产品缺陷」** —— 我们**没看过**那些失败 ⇒ ⇒ 叫它缺陷是**猜**
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOG = ROOT / ".runtime" / "last_test_all.log"
DEFAULT_ENTRIES_FILE = ROOT / "tests" / "TEST_DIRS.txt"

#: 回归条目的分界标记 —— `make test-all` 打的 `=== tests/f4 ===`。
#:
#: ⚠⚠ **必须排除 pytest 自己的分节标题**（`=== FAILURES ===` / `=== ERRORS ===`）
#: ⇒ ⇒ 判别式不是「长得像不像」，而是「**这个路径存在吗**」。
#: ⚠ `=== short test summary info ===` 里带空格 ⇒ `\S+` 天然不匹配。
_ENTRY_MARK = re.compile(r"^===\s+(?P<entry>\S+)\s+===$")

#: pytest 的**汇总行** —— 末尾带 ` in <秒>s`。
#:
#: ⚠ `--tb=short` 失败时会打印**用例源码片段**，里面常出现 "3 passed" 之类的字样
#: ⇒ ⇒ 必须**只认末尾带 `in X.XXs` 的整行**，且**每个条目取最后一条**。
_SUMMARY = re.compile(
    r"^(?P<body>(?:\d+ (?:passed|failed|error|errors|skipped|xfailed|xpassed|"
    r"deselected|warning|warnings)\b(?:, )?)+)"
    r" in (?P<dur>[\d.]+s)(?: \([^)]*\))?$")

#: 一个用例都没有（pytest 退出码 5）
_NO_TESTS = re.compile(r"^no tests ran in (?P<dur>[\d.]+s)$")

#: 收集期被打断（pytest 退出码 2）
_INTERRUPTED = re.compile(
    r"^!+\s*Interrupted:\s*(?P<n>\d+) errors? during collection\s*!+$")

#: **缺哪个包**的形状 —— pytest 打出来的 `ModuleNotFoundError`。
#:
#: ⚖ 实测（第三十八轮 · `--tb=short` 与 `--tb=line` **两种**都长这样）：
#:     E   ModuleNotFoundError: No module named 'sklearn'
#:     E   ModuleNotFoundError: No module named 'core.report_compose_missing_xyz'
#:
#: ⚠ **必须带异常类名** ⇒ ⇒ 否则一条断言消息里恰好写着
#: 「No module named 'x'」的普通失败**会被误认成缺依赖**
#: ⇒ ⇒ 报告在**乱归因** ⇒ ⇒ 「缺哪个包」这句话就不可信了。
_MISSING_MODULE = re.compile(
    r"(?:ModuleNotFoundError|ImportError):\s*"
    r"No module named ['\"](?P<name>[^'\"]+)['\"]")

#: 汇总行里的词 ⇒ 报告里的键
_COUNT_KEYS = {
    "passed": "passed",
    "failed": "failed",
    "error": "error",
    "errors": "error",
    "skipped": "skipped",
    "xfailed": "xfailed",
    "xpassed": "xpassed",
    "deselected": "deselected",
    "warning": "warnings",
    "warnings": "warnings",
}


# ── 解析 ────────────────────────────────────────────────────────────

def _counts_of(body: Optional[str]) -> Dict[str, int]:
    """从汇总行里抽出计数。"""
    out: Dict[str, int] = {}
    if not body:
        return out
    for num, word in re.findall(r"(\d+) ([a-z]+)", body):
        key = _COUNT_KEYS.get(word)
        if key:
            out[key] = out.get(key, 0) + int(num)
    return out


def _is_red(counts: Dict[str, int]) -> bool:
    """红 = 用例失败 **+ 收集期/初始化错误**。

    ⚠⚠ **收集期错误必须计入红**（账本 **D32③**）：pytest 把它们归成
    `error` 而不是 `failed` ⇒ ⇒ 只数 `failed` 的报数**偏少**
    ⇒ ⇒ 「那个目录一条判据都没跑」在报告里就**消失**了。

    ⚠ `skipped` / `xfailed` / `warnings` **不算红** —— 那是噪声，不是欠账。
    ⚠ `strict` 的 xfail 转绿，pytest 自己报成 `failed` ⇒ 已经含在里面了。
    """
    return counts.get("failed", 0) > 0 or counts.get("error", 0) > 0


def _tracked_files(root: Path = ROOT) -> List[str]:
    """仓里**被 git 跟踪**的文件路径（一次 `git ls-files`）。

    ⚠⚠ **为什么用 `git ls-files` 而不是 `find_spec`**：
    `find_spec` 问的是「**此刻能不能 import**」⇒ ⇒ 那个模块**正是缺的那个**
    ⇒ ⇒ 它只会回答「不在」⇒ ⇒ 答不出「**它本来该在不在**」。
    ⇒ 而「本来该在不在」是一个**静态**问题
    ⇒ ⇒ 答它的是**仓的真相源**：`git ls-files`。
    """
    try:
        proc = subprocess.run(["git", "ls-files"], cwd=str(root),
                              capture_output=True, text=True)
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def _owned_by_repo(name: str, tracked: Iterable[str]) -> bool:
    """X 是**仓内模块**吗？—— 判据：**X 的任一前缀**被仓拥有。

    ⚖ **「被拥有」** = `git ls-files` 里有 `P == 前缀` 或
    `P.startswith(前缀 + "/")` ⇒ ⇒ 顶层软链（`plugin_sdk`）与
    包目录（`core/`）**都算**。

    ⚖ **为什么看前缀而不是全名**：`core.report_compose_missing_xyz`
    这个模块**确实不在仓里** ⇒ ⇒ 但它的**归属**是仓内的
    （`core` 是仓内的包）⇒ ⇒ 「缺它」是**产品**问题
    ⇒ ⇒ 而不是「环境少装了一个包」。
    """
    parts = [p for p in name.split(".") if p]
    for i in range(1, len(parts) + 1):
        prefix = "/".join(parts[:i])
        for p in tracked:
            if p == prefix or p.startswith(prefix + "/"):
                return True
    return False


def classify_missing_module(name: str, tracked: Iterable[str]) -> str:
    """一个**缺失的模块** ⇒ 它是「**产品**」还是「**环境**」的问题？

    ⚖ **判据（必须写死，否则分类就是猜的）**：
    **X 的任一前缀被仓拥有** ⇒ ⇒ **产品**（仓里本来就有它，只是没就位）；
    否则 ⇒ ⇒ **环境**（第三方包，没装）。

    ⚖ 举例：
    · `sklearn` ⇒ 仓里没有 ⇒ **环境**（第三方包没装）
    · `core.report_compose_missing_xyz` ⇒ `core` 是仓内的包 ⇒ **产品**

    ⚠⚠ **不许硬编码名单** —— 硬编码的名单在仓改名、拆包、换依赖时
    **会静默过期** ⇒ ⇒ 守卫要能证伪这件事（`test_分类不许是硬编码名单`）。
    """
    if _owned_by_repo(name, tracked):
        return "product"
    return "env"


def _new_entry(name: str) -> Dict:
    return {
        "entry": name,
        "summary": None,
        "counts": {},
        "no_tests_ran": False,
        "interrupted_during_collection": False,
        "missing_modules": [],
    }


def parse_log(text: str, root: Path = ROOT) -> List[Dict]:
    """把一份 `make test-all` 的输出解析成逐条目的结论。

    ⚠ **条目分界靠「路径存在」**：pytest 自己的 `=== FAILURES ===` 不存在
    ⇒ ⇒ 被自然排除 ⇒ ⇒ 不需要另写一张「pytest 分节标题」的黑名单。
    """
    entries: List[Dict] = []
    cur: Optional[Dict] = None
    for raw in text.splitlines():
        line = raw.strip()
        m = _ENTRY_MARK.match(line)
        if m:
            name = m.group("entry")
            if (root / name).exists():
                cur = _new_entry(name)
                entries.append(cur)
            # ⚠ 认不出来的标记（pytest 自己的分节标题）**不重置 cur**
            #    ⇒ 否则 pytest 的 FAILURES 段会把真正的汇总行「吃掉」。
            continue
        if cur is None:
            continue
        # ⚖ **抓「缺哪个包」** —— 收集期错误**与**用例里的 import 失败
        # ⇒ ⇒ 两者的正文里都有这一行 ⇒ ⇒ 一律收进来。
        mm = _MISSING_MODULE.search(line)
        if mm:
            mname = mm.group("name")
            if mname not in cur["missing_modules"]:
                cur["missing_modules"].append(mname)
        if _INTERRUPTED.match(line):
            cur["interrupted_during_collection"] = True
            continue
        ms = _SUMMARY.match(line)
        if ms:
            cur["summary"] = line
            cur["counts"] = _counts_of(ms.group("body"))
            cur["no_tests_ran"] = False
            continue
        mn = _NO_TESTS.match(line)
        if mn:
            cur["summary"] = line
            cur["counts"] = {}
            cur["no_tests_ran"] = True
    return entries


def _finalize(entries: List[Dict]) -> List[Dict]:
    """给每个条目补上派生字段（status / ran / red）。"""
    for e in entries:
        c = e["counts"]
        e["ran"] = (c.get("passed", 0) + c.get("failed", 0) + c.get("skipped", 0)
                    + c.get("xfailed", 0) + c.get("xpassed", 0))
        # ⚠⚠ **「没跑」与「不知道」必须长得不一样**：
        #    汇总行**还没写出来**的条目（unparsed）⇒ 我们**不知道**它跑没跑
        #    ⇒ ⇒ **不许**把它算进「一条判据都没跑」⇒ ⇒ 那种归 `unparsed` 管。
        e["no_criteria_ran"] = (e["ran"] == 0 and e["summary"] is not None)
        e["red"] = bool(_is_red(c) or e["no_tests_ran"])
        if e["summary"] is None:
            e["status"] = "unparsed"
        elif c.get("error", 0) > 0:
            e["status"] = "error"
        elif c.get("failed", 0) > 0:
            e["status"] = "failed"
        elif e["no_tests_ran"]:
            e["status"] = "empty"
        else:
            e["status"] = "ok"
    return entries


def read_entries(path: Path) -> List[str]:
    """读回归条目清单（**跳过空行与 `#` 注释**）。"""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf8").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


# ── 报告 ────────────────────────────────────────────────────────────

def _brief(names: List[str], limit: int = 5) -> str:
    """列名字 ⇒ 太长就截断（79 个缺项全列出来没人读）。"""
    if len(names) <= limit:
        return "、".join(names)
    return "、".join(names[:limit]) + " …… 等 %d 个" % len(names)


def build_report(log_path: Path, entries_file: Path,
                 partial: bool = False, root: Path = ROOT) -> Dict:
    """把一份日志汇成报告（**纯函数**：只读文件，不跑测试**）。"""
    report: Dict = {
        "log": str(log_path),
        "entries_file": str(entries_file),
        "partial_allowed": bool(partial),
        "verdict": "unreadable",
        "complete": False,
        "entries": [],
        "summary": {},
    }
    if not log_path.exists():
        report["error"] = "日志不存在：%s ⇒ ⇒ **没跑过** ⇒ ⇒ 这不是「全绿」" % log_path
        return report

    entries = _finalize(parse_log(log_path.read_text(encoding="utf8",
                                                      errors="replace")))
    expected = read_entries(entries_file)
    seen = [e["entry"] for e in entries]
    missing = sorted(set(expected) - set(seen))
    extra = sorted(set(seen) - set(expected))

    totals: Dict[str, int] = {k: 0 for k in _COUNT_KEYS.values()}
    for e in entries:
        for k, v in e["counts"].items():
            totals[k] = totals.get(k, 0) + v

    # ── 缺哪个包 ⇒ 产品还是环境（账本 D25 处方 ③）────────────────────
    tracked = _tracked_files(root)
    for e in entries:
        e["missing_modules"] = [
            {"module": m, "kind": classify_missing_module(m, tracked)}
            for m in (e.get("missing_modules") or [])
        ]

    by_module: Dict[str, Dict] = {}
    for e in entries:
        for slot in e["missing_modules"]:
            item = by_module.setdefault(
                slot["module"],
                {"module": slot["module"], "kind": slot["kind"], "entries": []})
            item["entries"].append(e["entry"])
    missing_modules = [by_module[k] for k in sorted(by_module)]
    product_missing = sorted(k for k, v in by_module.items()
                             if v["kind"] == "product")
    env_missing = sorted(k for k, v in by_module.items() if v["kind"] == "env")

    # ⚖⚠ **红的归因** —— 三个桶**互斥**且**穷尽**所有红条目。
    # ⚖ **「其余」那一桶不叫「产品缺陷」** —— 我们**没看过**那些失败
    # ⇒ ⇒ 叫「产品缺陷」是**猜** ⇒ ⇒ 叫「其余（原因未知）」才诚实。
    red_groups: Dict[str, List[str]] = {"missing_dep": [], "collection_error": [],
                                        "other": []}
    for e in entries:
        if not e.get("red"):
            continue
        if e.get("missing_modules"):
            red_groups["missing_dep"].append(e["entry"])
        elif e["counts"].get("error", 0) > 0:
            red_groups["collection_error"].append(e["entry"])
        else:
            red_groups["other"].append(e["entry"])

    summary = {
        "entries_seen": len(entries),
        "entries_expected": len(expected),
        "missing": missing,
        "extra": extra,
        "ran": sum(e["ran"] for e in entries),
        "red": sum(1 for e in entries if e["red"]),
        "no_criteria_ran": [e["entry"] for e in entries if e["no_criteria_ran"]],
        "unparsed": [e["entry"] for e in entries if e["status"] == "unparsed"],
        "empty": [e["entry"] for e in entries if e["status"] == "empty"],
        "missing_modules": missing_modules,
        "product_missing": product_missing,
        "env_missing": env_missing,
        "red_groups": red_groups,
    }
    for k, v in totals.items():
        summary[k] = v

    complete = (not missing) and (not extra)
    report["entries"] = entries
    report["summary"] = summary
    report["complete"] = complete

    if summary["unparsed"]:
        report["verdict"] = "unreadable"
        report["error"] = ("有条目**解析不出汇总行**（%s）⇒ ⇒ 日志格式变了或日志坏了 "
                           "⇒ ⇒ 这**不是**「全绿」" % _brief(summary["unparsed"]))
    elif extra:
        report["verdict"] = "unreadable"
        report["error"] = ("日志里有**清单外**的条目（%s）⇒ ⇒ 清单与日志已经分家 "
                           "⇒ ⇒ 这**不是**「全绿」" % _brief(extra))
    elif missing and not partial:
        report["verdict"] = "unreadable"
        report["error"] = ("日志里少了 **%d** 个条目（%s）⇒ ⇒ 这是**部分回归** "
                           "⇒ ⇒ 它**不代表全仓** ⇒ ⇒ 用 `--partial` 明说这件事"
                           % (len(missing), _brief(missing)))
    elif missing:
        # ⚠ 「部分回归」**不许说成 ok** —— 读的人会以为那是全仓的结论。
        report["verdict"] = "partial"
        report["error"] = ("日志只覆盖了清单的 **%d / %d** 个条目（缺 %s）"
                           "⇒ ⇒ 这是**部分回归** ⇒ ⇒ 它**不代表全仓**"
                           % (len(entries), len(expected), _brief(missing)))
    elif summary["red"]:
        report["verdict"] = "red"
    else:
        report["verdict"] = "ok"
    return report


def render(report: Dict) -> str:
    """人读的报告。"""
    s = report.get("summary") or {}
    lines = [
        "回归报告（口径：make test-all · 一个条目一个进程）",
        "日志：%s" % report.get("log"),
    ]
    if report.get("error"):
        lines.append("⚠⚠ %s" % report["error"])
    if not s:
        return "\n".join(lines) + "\n"

    seen = s.get("entries_seen", 0)
    exp = s.get("entries_expected", 0)
    lines.append("条目：%d（清单 %d）· %s"
                 % (seen, exp, "全量" if report.get("complete") else "⚠ 不全量"))
    lines.append("")

    red_entries = [e for e in report.get("entries", []) if e.get("red")]
    if red_entries:
        lines.append("⚠ 红了 %d 个条目：" % len(red_entries))
        for e in red_entries:
            c = e["counts"]
            lines.append("  %-38s failed=%-4d error=%-4d  %s"
                         % (e["entry"], c.get("failed", 0), c.get("error", 0),
                            e["summary"] or "（没有汇总行）"))
        lines.append("")

    # ⚖ **缺哪个包** —— 红的**原因**写在这儿（账本 **D25 处方 ③**）。
    # ⚖ 「产品 / 环境」那个分类决定**该找谁** ⇒ ⇒ 别只报一个光秃秃的名字。
    missing = s.get("missing_modules") or []
    if missing:
        lines.append("⚠ 缺 %d 个模块（红的原因在这儿）：" % len(missing))
        for slot in missing:
            tag = ("产品（仓里本该有，没就位）" if slot["kind"] == "product"
                   else "环境（第三方包没装）")
            lines.append("  %-46s [%s]" % (slot["module"], tag))
            for en in slot["entries"]:
                lines.append("      · %s" % en)
        lines.append("")

    groups = s.get("red_groups") or {}
    if any(groups.get(k) for k in ("missing_dep", "collection_error", "other")):
        lines.append("红的归因：缺依赖 %d · 收集期错误（原因未知）%d · 其余（原因未知）%d"
                     % (len(groups.get("missing_dep") or []),
                        len(groups.get("collection_error") or []),
                        len(groups.get("other") or [])))
        lines.append("")

    empty = s.get("no_criteria_ran") or []
    if empty:
        lines.append("⚠ %d 个条目**一条判据都没跑**：" % len(empty))
        for name in empty:
            lines.append("  %s" % name)
        lines.append("")

    lines.append("合计：passed=%d failed=%d skipped=%d xfailed=%d error=%d"
                 % (s.get("passed", 0), s.get("failed", 0), s.get("skipped", 0),
                    s.get("xfailed", 0), s.get("error", 0)))
    lines.append("红数（failed + error + 空条目）：%d" % s.get("red", 0))
    lines.append("判定：%s" % report.get("verdict"))
    return "\n".join(lines) + "\n"


def _exit_code(report: Dict) -> int:
    verdict = report.get("verdict")
    if verdict in ("ok", "partial"):
        # ⚠ 「部分回归」也返回 0 —— 它**不是红**，但判定词是 "partial"
        # ⇒ ⇒ 读的人看见的是「部分」，不是「全绿」。
        return 0
    if verdict == "red":
        return 1
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="把一次 make test-all 的输出汇成说真话的回归报告")
    ap.add_argument("--log", default=str(DEFAULT_LOG),
                    help="回归日志（默认 .runtime/last_test_all.log）")
    ap.add_argument("--entries-file", default=str(DEFAULT_ENTRIES_FILE),
                    help="回归条目清单（默认 tests/TEST_DIRS.txt）")
    ap.add_argument("--json-out", default=None, help="把报告写成 JSON")
    ap.add_argument("--print-json", action="store_true",
                    help="把报告 JSON 打到 stdout")
    ap.add_argument("--partial", action="store_true",
                    help="允许日志只覆盖清单的一部分（部分回归 ⇒ 退出码不因缺条目而判 2）")
    ap.add_argument("--quiet", action="store_true", help="不打印人读的报告")
    args = ap.parse_args(argv)

    report = build_report(Path(args.log), Path(args.entries_file),
                           partial=args.partial)
    if args.json_out:
        p = Path(args.json_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                     encoding="utf8")
    if args.print_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif not args.quiet:
        sys.stdout.write(render(report))
    return _exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
