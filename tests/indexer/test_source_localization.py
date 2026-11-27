#!/usr/bin/env python3
# tests/indexer/test_source_localization.py
#
# 被测对象：db/dpr_source.py 的 _safe_local_name / localize_source / ingest_dpr 的本地化接线
#
# ── 为什么做这个 ──
# 2026-10-01 实测：应用只存派生物，源文本一直留在**仓库外**的
# `../daily-paper-reader`（110MB .txt + 38MB .md）。
# 源目录一挪/一删，索引就成了只能读不能修的孤儿：还能检索、还能带引用回答，
# 但没法重新分块、没法拿回原文核对；打包版 .app 也不自带语料。
#
# 这里钉住「源文本复制进应用自有存储」的三条硬要求：幂等 / 原子写 / 缺源不崩。
"""源文本本地化：幂等、原子、缺源不崩，且文件名合法不撞名。"""

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.dpr_source import _safe_local_name, localize_source  # noqa: E402


# ── 1. 文件名合法 ──
#
# 这条不是我预防性写��的，是**实测踩到的**：paper_id 可以含斜杠
# （bioRxiv 走 DOI 形式，id 就是 `10.1101/2025.11.14.688412v3`）。
# 直接 `root / (pid + ".txt")` 会当成子目录，copy 抛错后
# **静默记成 local_missing** —— 看起来像「源不存在」，实际是文件名非法。
# 第一版 5 篇试跑里 2 篇（都是 bioRxiv）就栽在这。

@pytest.mark.parametrize("pid", [
    "10.1101/2025.11.14.688412v3",
    "a/b/c",
    "with space",
    "中文 id",
    "..",
    "a\\b",
])
def test_文件名不含路径分隔符(pid):
    name = _safe_local_name(pid)
    assert "/" not in name, "文件名含斜杠：%r" % name
    assert os.sep not in name
    assert ".." not in name or name in ("..", ), "文件名含 ..：%r" % name


def test_净化后不撞名():
    """不同 id 净化成同一个名字时会互相覆盖 —— 必须靠哈希区分。"""
    assert _safe_local_name("a_b") != _safe_local_name("a/b"), \
        "a_b 与 a/b 净化后同名，后者会把前者的文件覆盖掉"


def test_合法id原样保留():
    """不需要改的 id 不要被改 —— 改了就没法人工在文件系统里找。"""
    for pid in ("2608.14945v1", "5d6b62a7c95a5554"):
        assert _safe_local_name(pid) == pid


# ── 2. 幂等 ──

def _mk(src_dir: Path, name: str, text: str) -> Path:
    p = src_dir / name
    p.write_text(text, encoding="utf-8")
    return p


def test_重复调用不重写(tmp_path):
    """`ingest_dpr` 是可重复执行的。第二次跑不该把 110MB 重写一遍。"""
    src = tmp_path / "src"
    dest = tmp_path / "dest"
    src.mkdir()
    txt = _mk(src, "p.txt", "hello world")
    md = _mk(src, "p.md", "# card")
    files = {"txt": txt, "md": md}

    r1 = localize_source("p1", md, files, dest_root=dest)
    assert r1["local_bytes"] > 0, r1
    stamp = (dest / "p1.txt").stat().st_mtime_ns

    r2 = localize_source("p1", md, files, dest_root=dest)
    assert (dest / "p1.txt").stat().st_mtime_ns == stamp, \
        "第二次调用重写了文件 —— ingest 是幂等的，不该反复搬 110MB"


def test_源变大时会被更新(tmp_path):
    """幂等判据是**尺寸一致**；源变了（变大）必须更新，否则库里留下旧文本。"""
    src = tmp_path / "src"
    dest = tmp_path / "dest"
    src.mkdir()
    md = _mk(src, "p.md", "# card")
    txt = _mk(src, "p.txt", "v1")
    localize_source("p1", md, {"txt": txt, "md": md}, dest_root=dest)
    _mk(src, "p.txt", "v2 much longer content")
    localize_source("p1", md, {"txt": txt, "md": md}, dest_root=dest)
    assert (dest / "p1.txt").read_text(encoding="utf-8").startswith("v2 much longer")


# ── 3. 原子写 ──

def test_不留半截文件与tmp(tmp_path):
    dest = tmp_path / "dest"
    src = tmp_path / "src"
    src.mkdir()
    md = _mk(src, "p.md", "# card")
    txt = _mk(src, "p.txt", "x" * 1000)
    localize_source("p1", md, {"txt": txt, "md": md}, dest_root=dest)
    assert not list(dest.glob("*.tmp")), "留下 .tmp：%s" % list(dest.glob('*.tmp'))
    assert (dest / "p1.txt").stat().st_size == 1000


# ── 4. 缺源不崩，且如实记录 ──
#
# DPR 根目录可能已经没了。那时 ingest 仍应完成（派生数据还能用），
# 由 doctor 报告「多少篇的本地源缺失」，而不是在这里抛异常。

def test_源不存在不抛异常且如实记录(tmp_path):
    md = _mk(tmp_path, "p.md", "# card")   # 在，但 txt 不在
    r = localize_source("p1", md,
                        {"txt": tmp_path / "nope.txt", "md": md},
                        dest_root=tmp_path / "dest")
    assert "txt" in r["local_missing"], r
    assert r["local_txt"], "即使没复制成功，路径也该给出来，便于 doctor 复核"
    # md 是存在的，它的字节数照常计入；这里只要求 txt 没被算进去
    assert r["local_bytes"] == md.stat().st_size, \
        "local_bytes 把不存在的 txt 也算进去了：%r" % r["local_bytes"]
    assert not (tmp_path / "dest" / "p1.txt").exists()


def test_目标目录不可写时不抛异常(tmp_path):
    """存储不可写（只读介质 / 权限）不能让整次导入挂掉。"""
    src = tmp_path / "src"
    src.mkdir()
    md = _mk(src, "p.md", "# card")
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    os.chmod(str(blocked), 0o500)           # 目录存在但不可进入
    try:
        r = localize_source("p1", md, {"txt": None, "md": md},
                            dest_root=blocked / "sub")
    finally:
        os.chmod(str(blocked), 0o700)
    assert r["local_missing"], r
    assert "local_error" in r, "写不进去必须留下原因，不能静默"


# ── 5. 端到端：meta_json 既有本地化字段，又没把门牌字段冲掉 ──

@pytest.mark.slow
def test_ingest后meta_json同时有两组字段(tmp_path):
    """本地化字段是**追加**的，不能覆盖掉引用核查要用的门牌字段。"""
    dpr = tmp_path / "dpr"
    papers = dpr / "docs" / "papers" / "2026" / "08" / "23"
    papers.mkdir(parents=True)
    # ⚠ 卡片必须超过 CARD_MIN_CHARS(=200)，否则 chunk_source 返回 None、
    # 这一篇被 skip 掉 —— 第一版就是在这里 papers=0 而不是 1。
    # 另：语料是 year/month/day/file.md 四层，glob 才是 */*/*/*.md。
    body = "\n\n".join(
        "## %s\n%s" % (h, "测试内容。" * 20)
        for h in ("动机", "方法", "结果", "结论"))
    # ⚠ 卡片正文来自 **frontmatter 的 tldr/motivation/method/result/conclusion**
    #   （chunk_source 只读 meta，不读正文标题），且总长要过 CARD_MIN_CHARS=200，
    #   否则 chunk_source 返回 None、这一篇被 skip —— papers 就是 0。
    fm = ("---\ntitle: Test Paper\ndate: '2026-08-23'\n"
          "source: arxiv\npdf: https://arxiv.org/pdf/2608.14945v1\n"
          "score: 9\n"
          "tldr: " + "一句话总结测试。" * 8 + "\n"
          "motivation: " + "研究动机测试内容。" * 8 + "\n"
          "method: " + "方法测试内容。" * 8 + "\n"
          "result: " + "结果测试内容。" * 8 + "\n"
          "conclusion: " + "结论测试内容。" * 8 + "\n"
          "categories:\n  task:\n    - vision\n---\n\n")
    (papers / "2608.14945v1.md").write_text(fm + body, encoding="utf-8")
    (papers / "2608.14945v1.txt").write_text(
        "Full text here.\n\nAbstract\nThis is the English abstract.",
        encoding="utf-8")

    # ⚠ 必须用 db.connect(ensure_schema=True) 建库：ingest_dpr **假定 schema 已存在**，
    #   裸 sqlite3.connect 建出来的空库会报 "no such table: papers"。
    from db import connect
    from db.dpr_source import ingest_dpr
    conn = connect(str(tmp_path / "p.db"))
    stats = ingest_dpr(conn, dpr_root=dpr, embed=False,
                       local_root=tmp_path / "local")
    row = conn.execute("SELECT meta_json FROM papers LIMIT 1").fetchone()
    conn.close()

    assert stats["papers"] == 1, stats
    assert stats["missing_local"] == 0, "源都在，本地化不该报缺失：%s" % stats
    m = json.loads(row[0])
    for key in ("dpr_md", "dpr_txt", "dpr_figures"):
        assert key in m, "本地化把门牌字段 %s 冲掉了" % key
    assert m.get("local_txt"), "meta_json 里没有 local_txt"
    assert Path(m["local_txt"]).is_file(), \
        "meta_json 声称本地源在 %s，实际不存在 —— 那是谎报" % m["local_txt"]
