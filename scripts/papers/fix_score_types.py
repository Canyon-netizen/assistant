#!/usr/bin/env python3
"""把库里 `score` 从 JSON 字符串改成 JSON 数值。

## 为什么需要（2026-10-08 实测真库坐实）

    typeof(json_extract(meta_json, '$.score'))  →  {'null': 17912, 'text': 786}

786 篇的 `score` 是**字符串**（`"0.8"` / `"7.0"`），根因是 DPR frontmatter
写 `score: '0.8'` 带引号，而 `db/dpr_source.py` 曾经原样 `meta.get("score")`
透传。写入侧已修（`_score_num`），本脚本修**存量**。

## 后果（这才是它值得修的原因）

`app/backend/library.py::_order_by` 里

    ORDER BY json_extract(meta_json, '$.score') DESC

对 **TEXT 排字典序**，于是实测真库：

    字典序 DESC: 9.0, 8.0, 7.0, 6.0, **10.0**, 1.0, 0.95, …
    数值   DESC: **10.0**, 9.0, 8.0, 7.0, 6.0, 1.0, 0.95, …

⇒ 用户点「评分」排序，**满分的排在 6 分后面**；而界面上显示的是转成
float 之后的 `10.0` —— **看到的数与排序依据不是同一个量**。

## 为什么用 `json_set` 而不是 `json.loads` + `json.dumps`

后端 `json.dumps(m, ensure_ascii=False)` 会**重排 key**（实测那批 meta 的
key 顺序与插入顺序不同）、丢掉无 key 的细节 ⇒ 为了改一个数字而重写整份
meta_json，会顺带改掉几十个字段的字节形态。

`json_set(meta_json, '$.score', 0.8)` **只替换那个值**，其余字节原样保留。

## 安全

- **默认 dry-run**，不带 `--apply` 什么都不写。
- `--apply` 必须配 `--backup`，把受影响行的 `id → 原 score` 导出成小 JSON，
  足以精确还原（**不备份 573MB 的整库**）。
- 单事务：中途失败整体回滚。
- 幂等：已经是数值的行不碰。

⚠ 它**不**改 score 的取值，只改它的类型。量纲混排（0-1 分制 356 篇 /
1-10 分制 430 篇）是上游 DPR 改过评分制造成的，那是 `score_scale` 的活。

用法：
    python3 scripts/papers/fix_score_types.py                      # dry-run
    python3 scripts/papers/fix_score_types.py --apply --backup memory_store/score_backup.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = _ROOT / "memory_store" / "papers.db"


def _待修行(conn: sqlite3.Connection) -> list[tuple[str, str, float]]:
    """所有 `score` 是**字符串**的行。

    ⚠ 判据是 `typeof(...) = 'text'`，不是「能不能转成数」——
      非数值字符串（库里若混进来「优秀」这种）也会被列出，由 `_score_num`
      决定给不给它值。
    """
    rows = conn.execute(
        "SELECT id, json_extract(meta_json,'$.score'), "
        "       CAST(json_extract(meta_json,'$.score') AS REAL) "
        "FROM papers "
        "WHERE typeof(json_extract(meta_json,'$.score')) = 'text' "
        "ORDER BY id"
    ).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def dry_run(conn: sqlite3.Connection) -> int:
    rows = _待修行(conn)
    total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    print("库：%d 篇 · 待修 %d 条（score 是 JSON 字符串）" % (total, len(rows)))
    if not rows:
        print("✓ 没有要修的（可能已经修过了 —— 本脚本是幂等的）")
        return 0
    print("\n前 10 条：")
    print("  %-26s %-8s → %s" % ("id", "原值", "将变成"))
    for pid, old, num in rows[:10]:
        print("  %-26s %-8s → %s" % (pid, repr(old), num))

    # ⚠ 顺带把「修完之后排序真的对了吗」**当场算一遍**给用户看，
    #   而不是让用户 apply 完再去界面上自己发现。
    print("\n排序对比（这才是修它的理由）：")
    def _top(order_expr: str) -> list[str]:
        return [r[0] for r in conn.execute(
            "SELECT id FROM papers WHERE json_extract(meta_json,'$.score') IS NOT NULL "
            "ORDER BY %s DESC, id ASC LIMIT 6" % order_expr)]
    lex = _top("json_extract(meta_json,'$.score')")
    num = _top("CAST(json_extract(meta_json,'$.score') AS REAL)")
    print("  现在（字典序）:", lex)
    print("  修完（数值序）:", num)
    if lex == num:
        print("  ⚠ 当前这批数据下两者**恰好相同** ⇒ 本次修复合法但看不出差别")
    else:
        print("  ⚠ 两者不同 ⇒ 用户现在看到的排序是错的")
    return 0


def apply(conn: sqlite3.Connection, backup_path: Path) -> int:
    rows = _待修行(conn)
    if not rows:
        print("✓ 没有要修的，什么都没写")
        return 0
    if not backup_path:
        print("✗ --apply 必须配 --backup <路径>（本脚本不备份 573MB 整库，"
              "但足以精确还原受影响的行）")
        return 2

    backup = {pid: old for pid, old, _ in rows}
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(
        json.dumps(backup, ensure_ascii=False, indent=1), encoding="utf-8")
    print("已备份 %d 条 → %s" % (len(backup), backup_path))

    try:
        conn.execute("BEGIN")
        n = 0
        for pid, old, num in rows:
            # ⚠ `json_set` 只替换 score 这个值，其余字节原样保留。
            cur = conn.execute(
                "UPDATE papers SET meta_json = json_set(meta_json, '$.score', ?) "
                "WHERE id = ?", (num, pid))
            n += cur.rowcount or 0
        conn.execute("COMMIT")
    except Exception as exc:                      # noqa: BLE001
        conn.execute("ROLLBACK")
        print("✗ 失败已回滚：%s" % exc)
        return 1

    print("已改 %d 行。" % n)
    left = _待修行(conn)
    print("复核：仍是 text 的 %d 条" % len(left))
    if left:
        print("✗ 没修干净 —— 备份在 %s，**先别继续**，需要人工看" % backup_path)
        return 1
    print("✓ 全部为数值。还原方法见脚本 docstring。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--apply", action="store_true", help="真正写入（默认只 dry-run）")
    ap.add_argument("--backup", type=Path, default=None,
                    help="配合 --apply：受影响的 id → 原 score 导出到这个文件")
    args = ap.parse_args()

    if not args.db.exists():
        print("✗ 找不到库：%s" % args.db)
        return 2

    conn = sqlite3.connect(str(args.db))
    try:
        conn.execute("SELECT json_extract('{}','$.x')")  # 探 JSON1
    except sqlite3.OperationalError as exc:
        print("✗ 这个 sqlite 不带 JSON1，本脚本用不了：%s" % exc)
        return 2

    if args.apply:
        return apply(conn, args.backup)
    return dry_run(conn)


if __name__ == "__main__":
    sys.exit(main())