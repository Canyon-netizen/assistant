#!/usr/bin/env python3
"""把 `docs/knowledge/ledger.md` 的「现状快照」刷新成**真库此刻**的数。

## 为什么要有这个

⚖ 账本（`docs/knowledge/ledger.md`）是「接手这个项目的第一份读物」，
⚖ 它的 §1.2「现在是什么状况」必须真的是现在 —— 否则接手的人会拿着过期的数做决定。

⚠⚠ 实测（2026-10-20）：本仓的账本数**漂过三次都没人知道**
（`10,023 → 10,858 → 11,694 → 12,143` 行）⇒ 根因不是有人忘了改，
是**没有任何东西会因此变红**。

⇒ 现在的做法（与 `scripts/release/update_debts_snapshot.py` 同一套思路）：

1. `CLAUDE.md` 里有一行机器可读的 `<!-- debts-snapshot: {...} -->`（**权威**）；
2. 本文件在 `docs/knowledge/ledger.md` 里写**逐字相同**的一行
   （`<!-- ledger-snapshot: {...} -->`）⇒ 账本不另立一个真相；
3. 守卫 `tests/repo_hygiene/test_ledger_snapshot.py` 逐字比对这两行
   ⇒ **两边一旦漂了，当场变红**。

## 为什么「逐字相同」而不是「重新量一遍」

⚖⚠ **同一个量只能有一个测量点** —— 两处各量一遍，迟早分叉。
⚖ 所以这里**不重新量**，而是把「权威那一行」原样搬进账本，
⚖ 真正的测量仍然只有 `scripts/release/update_debts_snapshot.py` 那一条路。

⇒ 本脚本做两件事：
  ① 量一次（复用 `update_debts_snapshot.measure()` ⇒ 与界面同源）；
  ② 把结果**同时**写进 `CLAUDE.md` 的块与账本的块 ⇒ 一次测量、两个落点。

## 用法

.venv/bin/python scripts/release/update_ledger_snapshot.py            # 刷新两处
.venv/bin/python scripts/release/update_ledger_snapshot.py --print     # 只打印账本那块
.venv/bin/python scripts/release/update_ledger_snapshot.py --claude-only  # 只刷 CLAUDE.md
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.io_utils import file_lock  # noqa: E402
from scripts.release.update_debts_snapshot import (  # noqa: E402
    FIELDS, measure, replace_snapshot_block, updated_authority, write_snapshot_documents,
)

CLAUDE = ROOT / "CLAUDE.md"
LEDGER = ROOT / "docs" / "knowledge" / "ledger.md"

LEDGER_START = "<!-- ledger-snapshot:start -->"
LEDGER_END = "<!-- ledger-snapshot:end -->"


def _snapshot_line(m: dict) -> str:
    """机器可读的那一行（与 `update_debts_snapshot.py` 逐字同款）。"""
    return "<!-- ledger-snapshot: %s -->" % json.dumps(
        {k: m[k] for k in FIELDS}, ensure_ascii=False, sort_keys=True)


def _n(x: int) -> str:
    return "{:,}".format(int(x))


def render_ledger(m: dict) -> str:
    """账本里那一块（**表格由这行 JSON 推出** ⇒ 正文不许与机器行漂移）。"""
    blocks = int(m["blocks"]) or 1
    cover = 100.0 * int(m["vectors"]) / blocks
    lines = [
        LEDGER_START,
        "⚖ **机器可读的那一行**（与 `CLAUDE.md` 的 `<!-- debts-snapshot -->` **逐字相同**",
        "⇒ 两边一旦漂了，守卫当场抓到）：",
        "",
        _snapshot_line(m),
        "",
        "| 项 | 值 |",
        "|---|---:|",
        "| 论文 | **%s** 篇 |" % _n(m["papers"]),
        "| 块 | **%s** 个 |" % _n(m["blocks"]),
        "| 有向量 | **%s** 个（块级覆盖 **%.1f%%**） |" % (_n(m["vectors"]), cover),
        "| 引用未核实 | **%s** 篇 |" % _n(m["citations_unverified"]),
        "| 正文残缺 | 碎块 **%s** · 空块 **%s** · 无小节名 **%s** |"
        % (_n(m["short_blocks"]), _n(m["empty_blocks"]), _n(m["no_section_blocks"])),
        "| 向量缺口 | **%s** 块 / **%s** 篇 |" % (_n(m["miss_blocks"]), _n(m["miss_papers"])),
        LEDGER_END,
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="刷新论文库欠账快照和账本镜像")
    parser.add_argument("--print", action="store_true", help="只打印账本镜像")
    parser.add_argument("--claude-only", action="store_true", help="只更新 CLAUDE.md")
    args = parser.parse_args(argv)
    if args.print:
        print(render_ledger(measure()))
        return 0

    with file_lock(CLAUDE.parent / ".runtime" / "library-snapshot.lock"):
        m = measure()
        authority = CLAUDE.read_text(encoding="utf-8")
        documents = {CLAUDE: (authority, updated_authority(authority, m))}
        if not args.claude_only:
            ledger = LEDGER.read_text(encoding="utf-8")
            documents[LEDGER] = (
                ledger, replace_snapshot_block(ledger, LEDGER_START, LEDGER_END, render_ledger(m)),
            )
        changed = write_snapshot_documents(documents)

    if not changed:
        target = "CLAUDE.md" if args.claude_only else "CLAUDE.md 和账本"
        print(f"{target} 的欠账快照已是最新")
    else:
        print("已刷新：" + "、".join(str(path.relative_to(ROOT)) for path in changed))
    for k in FIELDS:
        print("   %-22s %s" % (k, _n(m[k]) if isinstance(m[k], int) else m[k]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
