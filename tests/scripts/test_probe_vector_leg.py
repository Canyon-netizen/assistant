# -*- coding: utf-8 -*-
"""`scripts/probes/probe_vector_leg.py` 的判据。

## 为什么一个「只读测量工具」也要判据

因为**算错的探针比没有探针更糟** —— 它会给出一个看起来很可信的数，
而那个数是错的。本文件第一版的探针就犯过：
把「命中块数」当「体感召回」报（`retrieve()` 返回的是块，同一篇可能占 6 条），
得出了「开向量腿召回变少」的反向结论。

⇒ 这里盯的是**口径**与**边界**，不是「向量腿好不好用」
（那是探针每次跑出来的观测值，本来就该变）。

## 判据不覆盖的

**不**联网、**不**调 `retrieve` —— 那部分依赖本机语料与端点，
不是稳定断言。真正要盯的是：
  ① 语料统计口径（覆盖率、薄论文占比）
  ② 没给端点时**必须拒绝**（否则量的是降级态，会被读成语料的真实表现）
  ③ 文档里写明「块数 ≠ 论文数」这个坑
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "probes" / "probe_vector_leg.py"


def _mod():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_pvl", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_pvl"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def tiny_db(tmp_path):
    """3 篇：1 篇有 4 块、1 篇有 1 块、1 篇没有块。"""
    db = tmp_path / "papers.db"
    c = sqlite3.connect(str(db))
    c.executescript(
        "CREATE TABLE papers (id INTEGER PRIMARY KEY, title TEXT);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id INTEGER, text TEXT);"
        "CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER, "
        "vector BLOB, model TEXT);")
    for pid in (10, 20, 30):
        c.execute("INSERT INTO papers VALUES (?,?)", (pid, "p%d" % pid))
    c.execute("INSERT INTO chunks VALUES (1,10,'a')")
    c.execute("INSERT INTO chunks VALUES (2,10,'b')")
    c.execute("INSERT INTO chunks VALUES (3,10,'c')")
    c.execute("INSERT INTO chunks VALUES (4,10,'d')")
    c.execute("INSERT INTO chunks VALUES (5,20,'e')")
    for cid in (1, 2):
        c.execute("INSERT INTO embeddings VALUES (?,1024,x'00','bge-m3')", (cid,))
    c.commit()
    c.close()
    return str(db)


# ─────────── 口径 ───────────

def test_V1_覆盖率按块算不是按论文算(tiny_db):
    """2/5 = 40%。按论文算会得到 1/3。"""
    info = _mod()._corpus(tiny_db)
    assert info["chunks"] == 5, info
    assert info["vec"] == 2, info
    assert abs(info["cover"] - 40.0) < 0.01, info


def test_V2_薄论文占比按块数分档(tiny_db):
    """≤1 块算「薄」：paper10(4块) 不算，paper20(1块) 与 paper30(0块) 都算。"""
    th = _mod()._thin(tiny_db)
    assert th["tot"] == 3, th
    assert th["thin"] == 2, th
    assert abs(th["pct"] - 200.0 / 3) < 0.01, th


def test_V3_维度必须被报出来(tiny_db):
    """dim 不唯一是真实事故（换过模型），不能静默。"""
    assert _mod()._corpus(tiny_db)["dim"] == [1024]


# ─────────── 边界 ───────────

def test_V4_没给端点必须拒绝(tiny_db, tmp_path):
    """⚠ 降级态的召回**不是**语料的真实表现，报出来会误导人；缺少端点时先选定库并拒绝。"""
    r = subprocess.run([sys.executable, "-B", str(SCRIPT)],
                       capture_output=True, text=True, cwd=str(ROOT),
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                            "PAPERS_DB": str(tiny_db)})
    assert r.returncode == 2, r.stdout + r.stderr
    assert "端点" in (r.stdout + r.stderr), r.stdout + r.stderr


def test_V5_库不存在必须报错(tiny_db, tmp_path):
    missing = tmp_path / "missing.db"
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), "--db", str(missing)],
                       capture_output=True, text=True, cwd=str(ROOT),
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                            "PAPERS_DB": str(tiny_db)})
    assert r.returncode == 3, r.stdout + r.stderr
    assert "找不到库" in r.stderr, r.stderr
    assert str(missing.resolve()) in r.stderr, r.stderr


def test_V5b_库无法读取时返回清楚的错误(tmp_path):
    invalid = tmp_path / "invalid # corpus.db"
    invalid.write_text("not a SQLite database", encoding="utf-8")
    r = subprocess.run([sys.executable, "-B", str(SCRIPT),
                        "--db", str(invalid), "--url", "http://127.0.0.1:9"],
                       capture_output=True, text=True, cwd=str(ROOT),
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert r.returncode == 3, r.stdout + r.stderr
    assert "无法读取论文库" in r.stderr, r.stderr
    assert "Traceback" not in r.stderr, r.stderr


def test_V6_文档写明块与论文不是一回事():
    """⚠ 这个坑是本探针第一版的实际错误 ⇒ 写进注释里防后人重犯。"""
    text = SCRIPT.read_text(encoding="utf-8")
    assert "返回的是**块**不是论文" in text, "文档里丢了「块≠论文」这个说明"
    assert "top_k` 是上限不是配额" in text