#!/usr/bin/env python3
"""把 `CLAUDE.md` 里的「④ 欠账现状」快照刷新成**真库此刻**的数。

## 为什么要有这个

⚠⚠ 实测（2026-10-20）：账本里引的四个数是 **2026-10-20 01:51 的快照**
（18,959 篇 / 1,091,452 块 / 缺 129,253 块），而真库**已经长到**
18,962 篇 / 1,091,555 块 / 缺 129,356 块
⇒ **没有任何东西会告诉你账本烂了**。

⚖ 目标里明写：「好让任何一个新会话接手时看到的……是**一本能接着往下推的账**：
**现在是什么状况**」⇒ 账本里的「现在」必须真的是现在。

## 怎么做到不靠人记得

⚖ ① `CLAUDE.md` 里那一段放在两个标记之间（`debts-snapshot:start/end`），
   段内有一行**机器可读**的 `<!-- debts-snapshot: {...} -->`。
⚖ ② 本脚本按标记整段替换 ⇒ **幂等**（跑两次结果一样）。
⚖ ③ `tests/app/backend/test_papers_debts_real_library.py` 里的判据
   **拿真库实时的数去核对那一行** ⇒ 库长了 ⇒ 守卫变红 ⇒ 账本必须刷新。
   ⇒ 「账本过期」从此是一个**会红的判据**，不是一件靠记性的事。

⚖⚠ **这个守卫只在本机跑**（它需要真库）⇒ 别的机器上没有真库 ⇒ 跳过
⇒ 不会给别处的 CI 制造噪音。

## 用法

.venv/bin/python scripts/release/update_debts_snapshot.py            # 刷新 CLAUDE.md
.venv/bin/python scripts/release/update_debts_snapshot.py --print     # 只打印，不写
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from stat import S_IMODE

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.io_utils import atomic_text_write, file_lock  # noqa: E402

CLAUDE = ROOT / "CLAUDE.md"
START = "<!-- debts-snapshot:start -->"
END = "<!-- debts-snapshot:end -->"

#: 快照里要盯的字段（守卫逐项核对）
FIELDS = ("papers", "blocks", "citations_unverified", "short_blocks",
          "empty_blocks", "no_section_blocks", "miss_blocks", "miss_papers",
          "vectors")


def measure() -> dict:
    """从**真库**量一次（用端点自己那条路 ⇒ 与界面看到的同源）。"""
    env = dict(os.environ)
    env.setdefault("PAPERS_DB", "memory_store/papers.db")
    out = subprocess.run(
        [sys.executable, "-c",
         "import json,os,sys;"
         "sys.path.insert(0, %r);"
         "os.environ['PAPERS_DB']=os.environ.get('PAPERS_DB');"
         "from app.backend import library;"
         "r=library.debts();"
         "p=json.loads(r.body) if hasattr(r,'body') else r;"
         "print(json.dumps(p, ensure_ascii=False))" % str(ROOT)],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=600,
    )
    if out.returncode != 0:
        raise SystemExit("量不到真库：%s" % (out.stderr or out.stdout)[-800:])
    try:
        payload = json.loads(out.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise SystemExit("无法读取有效的论文库欠账盘点结果") from exc
    if not isinstance(payload, dict):
        raise SystemExit("无法读取有效的论文库欠账盘点结果")
    d, lib = payload.get("debts"), payload.get("library")
    if payload.get("degraded") or not isinstance(d, dict) or not isinstance(lib, dict):
        raise SystemExit("量不到论文库欠账：%s" % (payload.get("degraded_reason") or "盘点结果不可用"))
    return {
        "measured_at": payload.get("measured_at") or "",
        "papers": int(lib.get("papers") or 0),
        "blocks": int(lib.get("blocks") or 0),
        "vectors": int(lib.get("vectors") or 0),
        "citations_unverified": int(d["citations_unverified"].get("papers") or 0),
        "short_blocks": int(d["body_incomplete"].get("short_blocks") or 0),
        "empty_blocks": int(d["body_incomplete"].get("empty_blocks") or 0),
        "no_section_blocks": int(d["body_incomplete"].get("no_section_blocks") or 0),
        "miss_blocks": int(d["vector_gap"].get("blocks") or 0),
        "miss_papers": int(d["vector_gap"].get("papers") or 0),
        "size_bytes": int(d["space"].get("total_bytes") or 0),
        "groups": d["space"].get("groups") or [],
    }


def render(m: dict) -> str:
    groups = {g.get("key"): g for g in m.get("groups") or []}
    def g(key):
        return int((groups.get(key) or {}).get("bytes") or 0)

    def mb(n):
        return "%.1f MB" % (n / 1024.0 / 1024.0)

    def gb(n):
        return "%.2f GB" % (n / 1024.0 ** 3)

    lines = [
        START,
        "",
        "⚖ **④ 欠账现状（真库实测，测于 %s）** —— 这几行是**机器盯着**的：" % m["measured_at"],
        "⚖ `tests/app/backend/test_papers_debts_real_library.py` 拿真库**实时**的数",
        "⚖ 逐项核对下面这行快照 ⇒ **库长了就会红** ⇒ 刷新用",
        "⚖ `.venv/bin/python scripts/release/update_debts_snapshot.py`。",
        "",
        '<!-- debts-snapshot: %s -->' % json.dumps(
            {k: m[k] for k in FIELDS}, ensure_ascii=False, sort_keys=True),
        "",
        "| 欠账 | 现在 | 后果 |",
        "|---|---:|---|",
        "| 引用未核实 | **%s 篇** / 共 %s | 既无 DOI 也无官方链接 ⇒ 自动核验不了出处 |"
        % ("{:,}".format(m["citations_unverified"]), "{:,}".format(m["papers"])),
        "| 正文残缺 | 碎块 **%s** · 空块 **%d** · 无小节名 **%s**（共 %s 块） | "
        "召回时可能把碎片当命中端给用户 |"
        % ("{:,}".format(m["short_blocks"]), m["empty_blocks"],
           "{:,}".format(m["no_section_blocks"]), "{:,}".format(m["blocks"])),
        "| 向量缺口 | **%s 块 / %s 篇** | 概念级检索召不回这些块（聊天那条路） |"
        % ("{:,}".format(m["miss_blocks"]), "{:,}".format(m["miss_papers"])),
        "| 空间占用 | **%s**：向量 %s · 全文索引 %s · 正文块 %s · 元数据 %s · 其它 %s | "
        "同样磁盘装不下更多论文 |"
        % (gb(m["size_bytes"]), mb(g("vectors")), mb(g("fts")),
           mb(g("body")), mb(g("meta")), mb(g("other"))),
        "",
        "⚖ **怎么复核**：`GET /api/papers/debts`（同源同口径）⇒ 它的每个数都被",
        "⚖ 真库守卫用**产品之外的实现**独立重算过一遍（Python 侧重算 / 另一条 SQL 形状 /",
        "⚖ `os.path.getsize`）⇒ 任何人拿一条独立脚本都能算出同样的数。",
        "",
        END,
    ]
    return "\n".join(lines)


def _existing_snapshot(text: str) -> dict:
    """读出账本里已有的那一行快照（读不到 ⇒ 空 dict）。"""
    m = re.search(r"^<!--\s*debts-snapshot:\s*(\{.*\})\s*-->\s*$", text, flags=re.M)
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def replace_snapshot_block(text: str, start: str, end: str, block: str) -> str:
    starts = list(re.finditer(r"^" + re.escape(start) + r"[ \t]*$", text, re.M))
    ends = list(re.finditer(r"^" + re.escape(end) + r"[ \t]*$", text, re.M))
    if len(starts) != 1 or len(ends) != 1 or starts[0].end() >= ends[0].start():
        raise SystemExit(f"欠账快照需要一对顺序正确的标记 {start} / {end}")
    return text[:starts[0].start()] + block + text[ends[0].end():]


def updated_authority(text: str, measurement: dict) -> str:
    updated = replace_snapshot_block(text, START, END, render(measurement))
    current = {key: measurement[key] for key in FIELDS}
    return text if _existing_snapshot(text) == current else updated


def write_snapshot_documents(documents: dict[Path, tuple[str, str]]) -> list[Path]:
    pending = [
        (path, before, after, S_IMODE(path.stat().st_mode))
        for path, (before, after) in documents.items() if before != after
    ]
    written = []
    try:
        for path, before, after, mode in pending:
            atomic_text_write(path, after, mode=mode)
            written.append((path, before, mode))
    except OSError:
        for path, before, mode in reversed(written):
            atomic_text_write(path, before, mode=mode)
        raise
    return [path for path, _, _ in written]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="刷新 CLAUDE.md 的论文库欠账快照")
    parser.add_argument("--print", action="store_true", help="只打印权威快照")
    args = parser.parse_args(argv)
    if args.print:
        print(render(measure()))
        return 0

    with file_lock(CLAUDE.parent / ".runtime" / "library-snapshot.lock"):
        m = measure()
        text = CLAUDE.read_text(encoding="utf-8")
        changed = write_snapshot_documents({CLAUDE: (text, updated_authority(text, m))})

    if not changed:
        print("CLAUDE.md 的欠账快照已是最新")
        return 0
    print("已刷新 CLAUDE.md 的欠账快照（测于 %s）" % m["measured_at"])
    for k in FIELDS:
        print("   %-22s %s" % (k, "{:,}".format(m[k]) if isinstance(m[k], int) else m[k]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
