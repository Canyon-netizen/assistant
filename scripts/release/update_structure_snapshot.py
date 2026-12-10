#!/usr/bin/env python3
"""把「**库的结构**」那一组数（fts 形状 / page_size / user_version / rowid 对齐率）记成**现状记录**。

## 为什么要有这个

⚖ 账本 §1.2.1 第 ③ 组曾经是**唯一没有守卫**的现状 ⇒ 它**会悄悄漂**
⇒ 而它恰好是「**真库有没有被迁过**」的**唯一证据**。

⚠⚠⚠ 实测（2026-10-21）：**同一个项目里有两份不同的库**
（真库在 926 GiB 那台机器上、**未迁**；服务器副本在共享 NFS 上、**已迁**）
⇒ ⇒ **把其中一份的数钉成「全局真相」会让另一台机器上的守卫永远红**
⇒ ⇒ 所以现状记录**按库分桶**（见 `scripts/release/structure_snapshot.py` 的模块说明）。

## 怎么做到不靠人记得

⚖ ① `CLAUDE.md` 里那一行是**权威**（`<!-- structure-snapshot: {...} -->`），
   账本 `docs/knowledge/ledger.md` 里那一行是**镜像**（逐字相同）。
⚖ ② 同时刷新账本的结构表。数没变、两份记录与结构表一致时不改文件。
⚖ ③ `tests/app/backend/test_papers_library_structure_real_library.py`
   拿**它脚下那一份库**的实时值逐项核对 ⇒ 库被迁过 / 被重建过 ⇒ 守卫变红
   ⇒ **刷新用本脚本**。
⚖ ④ `tests/repo_hygiene/test_ledger_snapshot.py` 逐字比对镜像与权威
   ⇒ 账本那一行不许自己另立真相。

## 口径（与守卫**同一份**）

⚖ **同一个量只能有一个测量点** ⇒ 本脚本与守卫读的是**同一个**模块里的
**同一批函数**（`scripts/release/structure_snapshot.py`）⇒ 不会各算一份而分叉。
⚖ 那份模块里的判定**不调产品代码**（`db/fts_shape.py`）⇒ 尺子住在产品之外。

## 用法

.venv/bin/python scripts/release/update_structure_snapshot.py             # 刷新 CLAUDE.md + 账本镜像
.venv/bin/python scripts/release/update_structure_snapshot.py --print      # 只打印，不写
.venv/bin/python scripts/release/update_structure_snapshot.py --db <路径>   # 指定库（默认 memory_store/papers.db）
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from html import escape
from pathlib import Path
from stat import S_IMODE

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.io_utils import atomic_text_write, file_lock  # noqa: E402
from scripts.release.structure_snapshot import (  # noqa: E402
    FIELDS,
    SNAP_TAG,
    measure,
    read_snapshot,
    render_line,
    snapshot_key,
    snap_re,
)

CLAUDE = ROOT / "CLAUDE.md"
LEDGER = ROOT / "docs" / "knowledge" / "ledger.md"
TABLE_START = "<!-- structure-table:start -->"
TABLE_END = "<!-- structure-table:end -->"


def _default_db() -> Path:
    """真库路径（与守卫**同源**：走 `resource_root()`，⛔ 不是 `data_root()`）。

    ⚠ `data_root()` 读的是 `ASSISTANT_DATA_DIR`，而 conftest 把它指向了沙箱
    ⇒ 用它会量到**沙箱**里的空库。
    """
    from core.paths import resource_root
    return resource_root() / "memory_store" / "papers.db"


def _replace_line(path: Path, text: str, line: str) -> str:
    matches = list(snap_re().finditer(text))
    if len(matches) != 1:
        raise SystemExit(f"{path} 必须有且仅有一条 {SNAP_TAG} 记录")
    match = matches[0]
    end = text.find("\n", match.end(1))
    return text[:match.start()] + line + (text[end:] if end != -1 else "")


def _replace_table(text: str, records: dict) -> str:
    start = text.find(TABLE_START)
    end = text.find(TABLE_END)
    if text.count(TABLE_START) != 1 or text.count(TABLE_END) != 1 or start >= end:
        raise SystemExit(f"{LEDGER} 的结构表必须有一对顺序正确的标记")
    rows = [
        TABLE_START,
        "| 库 | fts 形状 | page_size | user_version | rowid 对齐率 |",
        "|---|---|---:|---:|---:|",
    ]
    for key, record in sorted(records.items()):
        db_label = escape(key).replace("|", "&#124;").replace("\r", "&#13;").replace("\n", "&#10;")
        rows.append(
            f"| <code>{db_label}</code> | `{record['fts_shape']}` | `{record['page_size']}` | "
            f"`{record['user_version']}` | **{record['rowid_align_pct']:.1f}%** |"
        )
    rows.append(TABLE_END)
    return text[:start] + "\n".join(rows) + text[end + len(TABLE_END):]


def _refresh_documents(key: str, entry: dict) -> list[Path]:
    original = {path: path.read_text(encoding="utf-8") for path in (CLAUDE, LEDGER)}
    records = read_snapshot(original[CLAUDE]).get("libraries")
    if not isinstance(records, dict):
        raise SystemExit(f"{CLAUDE} 的 {SNAP_TAG} 记录缺少有效的 libraries 对象")
    records[key] = entry
    line = render_line(records)
    updated = {path: _replace_line(path, text, line) for path, text in original.items()}
    updated[LEDGER] = _replace_table(updated[LEDGER], records)
    modes = {path: S_IMODE(path.stat().st_mode) for path in updated}
    changed = []
    try:
        for path, text in updated.items():
            if text != original[path]:
                atomic_text_write(path, text, mode=modes[path])
                changed.append(path)
    except OSError:
        for path in reversed(changed):
            atomic_text_write(path, original[path], mode=modes[path])
        raise
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="刷新论文库结构快照及账本镜像")
    parser.add_argument("--db", type=Path, help="论文库路径")
    parser.add_argument("--print", action="store_true", help="只打印当前数据库的测量结果")
    args = parser.parse_args(argv)
    db = args.db if args.db is not None else _default_db()
    if not db.is_file():
        print(f"量不到论文库（{db} 不存在）")
        return 1
    key = snapshot_key(db)
    if args.print:
        m = measure(db)
        print(render_line({key: {field: m[field] for field in FIELDS}}))
        print()
        for field in FIELDS:
            print("   %-16s %s" % (field, m[field]))
        print("   %-16s %s" % ("_key", key))
        return 0

    with file_lock(ROOT / ".runtime" / "library-snapshot.lock"):
        m = measure(db)
        changed = _refresh_documents(key, {field: m[field] for field in FIELDS})
    if not changed:
        print("该库的快照与账本结构表已是最新")
        return 0
    for path in changed:
        print(f"已刷新 {path.relative_to(ROOT)}")
    print(f"数据库 {key}")
    for field in FIELDS:
        print(f"   {field:16} {m[field]}")
    print("   %-16s %s" % ("测于", datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
