#!/usr/bin/env python3
"""scripts/papers/rechunk_sections.py 的测试。

这个工具**要动用户的真实论文库**，所以重点不是「切得对不对」，
而是「它有没有在不该写的时候写」：
    · 默认 dry-run，且跑完库逐位不变
    · `--apply` 没有 `--backup` 必须**拒绝执行**（rc=3）
    · 备份路径已存在时拒绝覆盖
    · 写完必须自检 chunks / chunks_fts 一致
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "rechunk_sections.py"

CARD = ("Agentic-DPO: 智能体策略优化\nTLDR\n一句话总结。\n\n"
        "方法\n我们把专家轨迹转成状态条件偏好对。\n\n"
        "结果\n在三个基准上超过基线。\n\n"
        "结论\n智能体 DPO 有效。\n")


def _md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


@pytest.fixture
def 卡库(tmp_path):
    """两篇单块卡 + 一篇已是多块（模拟用户导入的 PDF，必须被跳过）。"""
    from db import connect
    from indexer.search import cjk_segment

    p = tmp_path / "cards.db"
    conn = connect(str(p))
    for i, (pid, text) in enumerate([("2607.00001v1", CARD), ("2607.00002v1", CARD)]):
        conn.execute("INSERT INTO papers (id,title,abstract,url,pdf_path,source)"
                     " VALUES (?,?,?,?,?,?)", (pid, f"T{i}", "a", "u", "", "arxiv"))
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens)"
                           " VALUES (?,?,?,?,?)", (pid, 0, text, "", len(text) // 4))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(text), cur.lastrowid, pid))
    # 第三篇：两块、带 section —— 属于「已经切好了，不许碰」
    conn.execute("INSERT INTO papers (id,title,abstract,url,pdf_path,source)"
                 " VALUES (?,?,?,?,?,?)", ("hashPDF", "PDF paper", "a", "u", "x.pdf", "manual"))
    for seq, (sec, body) in enumerate([("1 Introduction", "intro body"),
                                       ("2 Method", "method body")]):
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens)"
                           " VALUES (?,?,?,?,?)", ("hashPDF", seq, body, sec, 5))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(body), cur.lastrowid, "hashPDF"))
    conn.commit()
    conn.close()
    return p


def _run(db, *extra):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db), *extra],
        capture_output=True, text=True, timeout=180, cwd=str(ROOT))


class TestDryRun:
    def test_默认不写(self, 卡库):
        before = _md5(卡库)
        r = _run(卡库)
        assert r.returncode == 0, r.stderr
        assert _md5(卡库) == before, "默认就是 dry-run，库不该变"

    def test_报告写明是dry_run(self, 卡库):
        r = _run(卡库)
        assert "DRY RUN" in r.stdout
        assert "--apply" in r.stdout, "得告诉用户怎么才能真跑"

    def test_只数单块论文(self, 卡库):
        """已是多块的（用户导入的 PDF）不在本工具范围内。"""
        r = _run(卡库)
        assert "会重切的论文     : 2 篇" in r.stdout, r.stdout


class TestRefusesWithoutBackup:
    def test_apply没给backup必须拒绝(self, 卡库):
        before = _md5(卡库)
        r = _run(卡库, "--apply")
        assert r.returncode == 3, "没备份就该拒绝，实际 rc=%d" % r.returncode
        assert "--backup" in r.stderr
        assert _md5(卡库) == before, "拒绝执行却把库改了"

    def test_备份路径已存在时拒绝覆盖(self, 卡库):
        bak = 卡库.with_suffix(".bak.db")
        bak.write_bytes(b"do not overwrite me")
        r = _run(卡库, "--apply", "--backup", str(bak))
        assert r.returncode == 3
        assert bak.read_bytes() == b"do not overwrite me", "把已有备份覆盖了"


class TestApply:
    def test_重切后section有值且FTS一致(self, 卡库, tmp_path):
        bak = tmp_path / "bak.db"
        r = _run(卡库, "--apply", "--backup", str(bak))
        assert r.returncode == 0, r.stdout + r.stderr
        assert bak.is_file(), "没生成备份"

        import sqlite3
        conn = sqlite3.connect(str(卡库))
        total, sec = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN section<>'' THEN 1 ELSE 0 END) FROM chunks"
        ).fetchone()
        fts = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        orphan = conn.execute(
            "SELECT COUNT(*) FROM chunks c LEFT JOIN chunks_fts f ON f.chunk_id=c.id"
            " WHERE f.chunk_id IS NULL").fetchone()[0]
        assert sec == total, "section 覆盖率 %d/%d" % (sec, total)
        assert fts == total, "chunks %d 与 chunks_fts %d 不一致" % (total, fts)
        assert orphan == 0
        conn.close()

    def test_已多块的PDF论文原样不动(self, 卡库, tmp_path):
        import sqlite3
        r = _run(卡库, "--apply", "--backup", str(tmp_path / "bak.db"))
        assert r.returncode == 0, r.stdout + r.stderr
        conn = sqlite3.connect(str(卡库))
        rows = conn.execute("SELECT seq,section,text FROM chunks "
                            "WHERE paper_id='hashPDF' ORDER BY seq").fetchall()
        conn.close()
        assert rows == [(0, "1 Introduction", "intro body"),
                        (1, "2 Method", "method body")], \
            "已经切好的 PDF 论文被改坏了：%s" % rows

    def test_备份是写入前的状态(self, 卡库, tmp_path):
        bak = tmp_path / "bak.db"
        r = _run(卡库, "--apply", "--backup", str(bak))
        assert r.returncode == 0, r.stdout + r.stderr
        import sqlite3
        conn = sqlite3.connect(str(bak))
        n = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        conn.close()
        assert n == 4, "备份里 %d 块，写入前应是 4（2 单块 + 2 多块）" % n

    def test_写完有自检输出(self, 卡库, tmp_path):
        r = _run(卡库, "--apply", "--backup", str(tmp_path / "bak.db"))
        assert "自检" in r.stdout and "一致" in r.stdout
