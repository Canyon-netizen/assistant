#!/usr/bin/env python3
"""探针：账本债表的「可执行性」体检 —— **债表不许撒谎**（第四十四轮）。

## 为什么要有这个探针

⚖⚠⚖ **2026-10-23 实测**：一笔债（**D39**）的判据**早已绿了**（产品修好了），
⇒ ⇒ 而债表里它**还挂着「⚠ 还欠着」** ⇒ ⇒ **债表在撒谎**
⇒ ⇒ 下一个会话会照着它去干活 ⇒ ⇒ 白干。

⚖⚠⚖ 同一场测量还抓到三样：

| 抓到什么 | 修前实测 |
|---|---:|
| ① 「还欠着」的债，**末格是空的**（说不出卡在哪） | **9** |
| ② 末格只写了「**不阻塞本轮**」（那是优先级，不是卡点） | **3** |
| ③ 判据引用指向**收不到**的东西（文件搬家 / 函数改名） | **2** |
| ④ 判据**绿了**而债**还欠着**（= 撒谎） | **1** |

⇒ ⇒ 共同形状：**债表是散文，不是可执行清单** ⇒ ⇒ 人读必漏。

## 它量什么

1. **每条债**：状态 · 末格（卡在哪）· 它挂着的判据
2. **每条被引用的判据**：收得到吗？跑起来是 **红 / xfailed / 绿 / 跳过**？
3. **判决**：
   - 末格说不出卡在哪 ⇒ ⚠ **说清卡在哪**
   - 引用收不到 ⇒ ⚠ **判据收不到**
   - 判据**绿了**而债**还欠着** ⇒ 🔴 **债表在撒谎**

⚖⚠ **本探针复用守卫的解析器**（`tests/repo_hygiene/test_ledger_debt_criteria.py`
⇒ 那个文件又复用 `test_ledger_structure.py`）⇒ ⇒ **债表的切列逻辑只有一份**
⇒ ⇒ 不会出现「探针说 7 列、守卫说 6 列」。

## 用法

```bash
.venv/bin/python scripts/probes/probe_ledger_debt_criteria.py
.venv/bin/python scripts/probes/probe_ledger_debt_criteria.py --json-out .runtime/debt_probe.json
```

⚖ **只读**：不改账本、不改代码。
⚖ ⚠ **它会真的跑被引用的判据** ⇒ ⇒ 慢的判据会占时间
⇒ ⇒ **只跑挂在「还欠着」债上的那几条**（那是 D3 关心的那几条）。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]


def _load_guard():
    """复用守卫里的解析器与判决函数 —— **同一把尺子不许分家**。"""
    path = ROOT / "tests" / "repo_hygiene" / "test_ledger_debt_criteria.py"
    spec = importlib.util.spec_from_file_location("_debt_criteria_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


G = _load_guard()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json-out", default="", help="把结果写成 JSON")
    ap.add_argument("--timeout", type=int, default=240,
                    help="单条判据的限时（⚠ 默认 60 会把 110 s 的前端判据"
                         "误判成「超时」⇒ ⇒ 「超时」不是判决，是「判不了」）")
    ap.add_argument("--only-owed", action="store_true",
                    help="只跑「还欠着」的债挂着的判据（默认：跑全部被引用的）")
    args = ap.parse_args()

    text = G._ledger_text()
    rows = G._debt_rows(text)

    report: List[Dict[str, Any]] = []
    n_blocker_empty = 0
    n_blocker_priority = 0
    n_ref_broken = 0
    n_ref_broken_closed = 0
    n_ref_missing_file = 0
    n_lying = 0
    n_run = 0

    for row in rows:
        refs = []
        for node in G._node_refs(row["line"]):
            parts = node.split("::")
            if len(parts) < 2:
                continue  # ⚖ 散文里提到的文件（没有 `::`）不是判据引用
            exists = (ROOT / parts[0]).is_file()
            is_criterion = G._looks_like_criterion(parts[1:])
            collectible = exists and G._collectible(node)
            verdict = None
            if is_criterion and collectible and (
                    not args.only_owed or row["status"] == "还欠着"):
                verdict = G._verdict(node, timeout=args.timeout)
                n_run += 1
            # ⚠⚠ **只有「像判据」的引用才谈收不收得到**
            #   （`core/chunk_quality.py::is_unquotable` 指的是**实现**，
            #     不是一个 pytest 判据 ⇒ ⇒ `pytest --collect-only` 收不到它是
            #     **正常的** ⇒ ⇒ 本探针第一版把它算成「引用收不到」⇒ ⇒ 13 条**假阳性**
            #     ⇒ ⇒ 与守卫 D2 的口径不一致 ⇒ ⇒ 两个尺子必须同口径）
            if is_criterion and not collectible:
                if row["status"] in ("还欠着", "已还一半"):
                    n_ref_broken += 1      # ⚖ 与守卫 D2 **同口径**
                else:
                    n_ref_broken_closed += 1  # ⚖ 已还的债：历史引用腐了，不影响判定
            elif not exists:
                n_ref_missing_file += 1
            if verdict == "绿" and row["status"] == "还欠着":
                n_lying += 1
            refs.append({"node": node, "file_exists": exists,
                         "is_criterion": is_criterion,
                         "collectible": collectible, "verdict": verdict})
        cell = row["last_cell"]
        priority_only = G._is_priority_only(cell)
        empty = not cell.strip() or cell.strip() in {"——", "-"}
        # ⚠⚠ **末格只对「未还」的债有意义** ⇒ ⇒ 已还的债末格是空的（`——`）是**正常**的
        #   ⇒ ⇒ 本探针第一版把 18 条已还的债报成「末格空」⇒ ⇒ 噪音
        if row["status"] == "还欠着":
            if empty:
                n_blocker_empty += 1
            elif priority_only:
                n_blocker_priority += 1
        report.append({"id": row["id"], "status": row["status"],
                       "last_cell": cell, "blocker_empty": empty,
                       "blocker_priority_only": priority_only,
                       "refs": refs})

    payload = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "ledger": "docs/knowledge/ledger.md",
        "totals": {
            "debts": len(rows),
            "owed": sum(1 for r in report if r["status"] == "还欠着"),
            "blocker_empty": n_blocker_empty,
            "blocker_priority_only": n_blocker_priority,
            "ref_broken": n_ref_broken,
            "ref_broken_closed": n_ref_broken_closed,
            "ref_file_missing": n_ref_missing_file,
            "lying": n_lying,
            "criteria_run": n_run,
        },
        "debts": report,
    }

    print("⚖⚖ **债表体检**（%s）" % payload["measured_at"])
    print("  债条数：%d（还欠着 %d）"
          % (payload["totals"]["debts"], payload["totals"]["owed"]))
    print("  末格说不出卡在哪：%d（空 %d · 只写优先级 %d）"
          % (n_blocker_empty + n_blocker_priority, n_blocker_empty,
             n_blocker_priority))
    print("  判据引用收不到：%d（未还的债 · 与守卫 D2 同口径）"
          "｜已还的债的历史引用腐了：%d｜**文件**不存在：%d"
          % (n_ref_broken, n_ref_broken_closed, n_ref_missing_file))
    print("  🔴 **判据绿了债还挂着（撒谎）**：%d" % n_lying)
    print("  本轮实跑的判据：%d 条" % n_run)
    if n_lying or n_ref_broken or n_blocker_empty or n_blocker_priority:
        print("\n  ⇒ ⇒ **有问题**，逐条：")
        for r in report:
            flags = []
            if r["status"] == "还欠着" and r["blocker_empty"]:
                flags.append("末格空")
            elif r["status"] == "还欠着" and r["blocker_priority_only"]:
                flags.append("末格只写优先级")
            for ref in r["refs"]:
                if not ref["file_exists"]:
                    flags.append("文件不存在：%s" % ref["node"])
                elif ref["is_criterion"] and not ref["collectible"]:
                    flags.append("引用收不到：%s" % ref["node"])
                elif ref["verdict"] == "绿" and r["status"] == "还欠着":
                    flags.append("判据绿了还欠着：%s" % ref["node"])
            if flags:
                print("   %-6s %-8s %s" % (r["id"], r["status"], "；".join(flags)))
    else:
        print("\n  ✅ 全绿：每条「还欠着」的债都说清了卡在哪，"
              "引用的判据收得到，且没有「判据绿了还欠着」。")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n已写 %s" % args.json_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
