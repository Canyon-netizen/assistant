#!/usr/bin/env python3
# tests/db/test_migrate_no_data_loss.py
#
# 被测对象：db/migrate.py 的 upsert 与跳过行统计。
#
# 真实缺陷（2026-10-01 实测）：upsert 写的是
#
#     ON CONFLICT(id) DO UPDATE SET
#       title=excluded.title,
#       abstract=excluded.abstract,
#       citation_count=MAX(papers.citation_count, excluded.citation_count)
#
# 而 excluded.title 来自 `p.get("title", "")`。于是同一个 id 的第二行
# 缺 title 时，会把**已有的真标题覆盖成空串** —— 这是数据破坏。
#
# 讽刺的是紧挨着的 citation_count 用了 MAX(...) 保护，说明作者知道要防
# 这个覆盖，只是漏了 title/abstract。
#
# 另外坏 JSON 行、无 id 行被 `continue` 静默吞掉，而 migrate() 的返回值
# 只数成功的那几条 —— 实测 4 行输入（1 坏 JSON + 1 无 id）返回 2，
# 不提另外两行去哪儿了。迁移脚本悄悄少迁一半，比报错难查得多。
"""DPR 迁移不许用空值覆盖已有真值，也不许静默吞掉坏行。"""

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.migrate import migrate  # noqa: E402


def _write_jsonl(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _row(db_path, pid):
    con = sqlite3.connect(str(db_path))
    try:
        return con.execute(
            "SELECT title, abstract, citation_count FROM papers WHERE id=?",
            (pid,)).fetchone()
    finally:
        con.close()


# ── 空值不许覆盖真值 ──

def test_缺title不许抹掉已有标题(tmp_path):
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "2607.12254", "title": "A Real Title",
                    "abstract": "A real abstract", "year": 2026,
                    "citation_count": 42}),
        # 同一篇，缺 title/abstract
        json.dumps({"arxiv_id": "2607.12254", "year": 2026, "citation_count": 43}),
    ])
    db = tmp_path / "p.db"
    migrate(src, str(db))
    title, abstract, cites = _row(db, "2607.12254")
    assert title == "A Real Title", \
        "真标题被空串覆盖成 %r —— 这是数据破坏" % title
    assert abstract == "A real abstract", "真摘要被覆盖成 %r" % abstract
    # citation_count 的 MAX 保护必须照旧（它本来就是对的）
    assert cites == 43, "citation_count 应取 MAX(42,43)，实际 %r" % cites


def test_空串和None都不算值(tmp_path):
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "x1", "title": "Keep Me", "abstract": "Keep This"}),
        json.dumps({"arxiv_id": "x1", "title": None, "abstract": ""}),
    ])
    db = tmp_path / "p.db"
    migrate(src, str(db))
    title, abstract, _ = _row(db, "x1")
    assert title == "Keep Me", "显式 None 把标题覆盖成 %r" % title
    assert abstract == "Keep This", "显式空串把摘要覆盖成 %r" % abstract


def test_一行title为null不许毁掉整次迁移(tmp_path):
    """`papers.title` 是 NOT NULL，而 `dict.get("title", "")` 只在**键不存在**
    时给默认值 —— 键存在但值是 JSON null 时返回 None。

    后果（比覆盖更严重）：`sqlite3.IntegrityError` 直接冲出 migrate()，
    而 migrate() 外面没有 try/except —— **一行坏数据会毁掉整个导入**。
    实测一行 `{"arxiv_id": "x", "title": null}` 就能做到。
    """
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "good1", "title": "Fine"}),
        json.dumps({"arxiv_id": "bad", "title": None}),   # ← 这一行
        json.dumps({"arxiv_id": "good2", "title": "Also Fine"}),
    ])
    db = tmp_path / "p.db"
    migrate(src, str(db))          # 旧实现在这里抛 IntegrityError
    con = sqlite3.connect(str(db))
    try:
        ids = {r[0] for r in con.execute("SELECT id FROM papers")}
    finally:
        con.close()
    assert ids == {"good1", "bad", "good2"}, \
        "一行 title=null 毁掉了整次迁移，实际只剩 %r" % ids


def test_新记录title为null落成空串而不是崩(tmp_path):
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "x5", "title": None, "abstract": None}),
    ])
    db = tmp_path / "p.db"
    migrate(src, str(db))
    title, abstract, _ = _row(db, "x5")
    assert title == "", "NOT NULL 列的占位应是空串，实际 %r" % title
    assert abstract == ""


def test_有值时仍然正常更新(tmp_path):
    """防止把修复做成「永远不更新」—— 那也是一种假绿。"""
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "x2", "title": "Old Title"}),
        json.dumps({"arxiv_id": "x2", "title": "New Title"}),
    ])
    db = tmp_path / "p.db"
    migrate(src, str(db))
    title, _, _ = _row(db, "x2")
    assert title == "New Title", "真有新值时必须更新，实际 %r" % title


# ── 跳过的行必须点名 ──

def test_坏行被计数且不被静默吞掉(tmp_path, capsys):
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "x3", "title": "ok"}),
        "{ this is not json ]",
        json.dumps({"title": "no id at all"}),
    ])
    db = tmp_path / "p.db"
    n = migrate(src, str(db))
    out = capsys.readouterr().out
    assert "坏 JSON 1 行" in out, "坏 JSON 行没有被点名：\n%s" % out
    assert "无可用 id 1 行" in out, "无 id 行没有被点名：\n%s" % out
    # count 数的是**成功处理的行数**（既有语义，本次不改）
    assert n == 1, "成功处理 1 行，返回 %d" % n


def test_没有坏行时也要说清楚(tmp_path, capsys):
    """「没跳过」和「没检查」要能分开 —— 否则又是一条恒真的提示。"""
    src = _write_jsonl(tmp_path / "d.jsonl", [
        json.dumps({"arxiv_id": "x4", "title": "ok"}),
    ])
    migrate(src, str(tmp_path / "p.db"))
    out = capsys.readouterr().out
    assert "无跳过的行" in out, "干净输入时也要有一句话交代：\n%s" % out
    assert "跳过：" not in out
