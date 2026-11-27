"""引导完成页的示例问题，不许推荐**检索不到**的论文。

## 起因（2026-10-03，父会话源码核实）

`indexer/pipeline.py::index_pdf` 的顺序是：

    :183   conn.execute("INSERT OR REPLACE INTO papers …")     ← 先落库
    …
    :218   raise NoTextLayerError(pdf_path, len(text or ""))  ← 再抛「没有文字层」

⇒ 一篇**扫描件 PDF** 导入失败时，`papers` 行**已经在库里**了（标题、摘要、
FTS 元信息全都写好了），只是 0 个 chunk。

而 `app/backend/onboarding.py::_titles_from_db` 原来只

    SELECT title FROM papers ORDER BY rowid DESC LIMIT ?

⇒ 3 个扫描件导入失败之后，用户看到完成页给的**示例首问**里，
就包含这 3 篇**永远检索不到**的论文。他照着问「介绍一下《XXX》的核心方法」，
拿到的回答**没有任何出处**。

「这个示例问题一定问不出东西」不是好的默认值 ——
第一次使用就撞上一次无出处的回答，比不给示例更伤。

## 判据钉的是什么

**不是**「扫描件不该入库」（那是产品决策：`papers` 表里留个行有助于用户
知道「我导入过它」）。钉的是**更窄的一件事**：

> 示例首问只能来自**真的检索得到**的论文（至少 1 个 chunk）。

## 为什么不能用 `papers_fts` 代替

标题/摘要那条检索腿（`papers_fts`）在真库上是 missing（用户还没跑
`scripts.rebuild_meta_fts`）。拿它当判据会把「索引腿缺了」和
「这篇没有正文」混成一件事 —— 正是本项目反复在治的那类。
本条只查 `chunks`，它才是「正文能不能被检索到」的**唯一**依据。
"""
from __future__ import annotations

import sqlite3
import sys
import types
from pathlib import Path

import pytest

# 本文件在 tests/app/backend/ 下，仓库根是 parents[3]。
# ⚠ 原先写的是 parents[4]（仓库根的上一级）。同目录的
# test_monitor_ollama_honesty.py 里那个同款错误被
# tests/repo_hygiene/test_syspath_insert_depth.py 抓到了，
# 而**这个文件没被抓到** —— 因为守卫只认「parents[N] 直接写在
# sys.path.insert 的实参里」的写法，本文件先赋值给 ROOT 再 insert。
# 两条一起修，并给守卫补上这个形态（见 test_syspath_insert_depth.py）。
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from app.backend import onboarding as ob  # noqa: E402


@pytest.fixture()
def fake_db(tmp_path, monkeypatch):
    """造一个真 sqlite 库，绕过 `db.connect` 直接给 `_titles_from_db` 用。"""
    p = tmp_path / "papers.db"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT)")
    conn.commit()
    conn.close()

    def _connect(_path=None, *_a, **_k):
        return sqlite3.connect(str(p))

    import db as db_mod
    monkeypatch.setattr(db_mod, "connect", _connect)
    monkeypatch.setattr(ob, "DEFAULT_DB", p)
    yield p
    conn = sqlite3.connect(str(p))
    conn.close()


def _add(conn_path, pid, title, n_chunks):
    c = sqlite3.connect(str(conn_path))
    c.execute("INSERT OR REPLACE INTO papers (id, title) VALUES (?,?)", (pid, title))
    for i in range(n_chunks):
        c.execute("INSERT INTO chunks (paper_id, text) VALUES (?,?)", (pid, f"chunk {i}"))
    c.commit()
    c.close()


def test_没有chunk的论文不许进示例首问(fake_db):
    """本条就是缺陷本身：扫描件行已入库，但 0 个 chunk。"""
    _add(fake_db, "good", "Attention Is All You Need", 12)
    _add(fake_db, "scanned1", "扫描件论文甲", 0)
    _add(fake_db, "scanned2", "扫描件论文乙", 0)

    titles = ob._titles_from_db(limit=5)

    assert "Attention Is All You Need" in titles, "有正文的反而不给推，判据方向错了"
    assert "扫描件论文甲" not in titles, \
        "把 0 chunk 的论文推成示例首问 = 第一个问题就注定无出处"
    assert "扫描件论文乙" not in titles


def test_全库都没有正文时返回空列表而不是推一篇检索不到的(fake_db):
    _add(fake_db, "a", "扫描件甲", 0)
    _add(fake_db, "b", "扫描件乙", 0)
    assert ob._titles_from_db(limit=5) == []


def test_有正文的照常推荐且保持最近导入在前的顺序(fake_db):
    _add(fake_db, "old", "老论文", 3)
    _add(fake_db, "new", "新论文", 3)
    titles = ob._titles_from_db(limit=5)
    assert titles == ["新论文", "老论文"], "顺序变了会影响示例问题的选取：%s" % titles


def test_suggest_questions在没有可用论文时仍给出兜底首问(fake_db):
    _add(fake_db, "scanned", "扫描件", 0)
    qs = ob.suggest_questions()
    assert qs, "一条示例都不给，用户上手门槛更高"
    assert "扫描件" not in " ".join(qs), "仍然把检索不到的论文推了出去"
    assert any("库里有哪些论文" in q for q in qs), "兜底首问应保留：%s" % qs


def test_显式传入的sample_titles不被这个过滤拦下(fake_db):
    """`sample_titles` 是调用方显式给的（例如引导第 1 步扫文件夹时），
    不该被「必须 1 个 chunk」这条规则改写 —— 那是另一条契约。"""
    qs = ob.suggest_questions(sample_titles=["我手动指定的论文"])
    assert "我手动指定的论文" in qs[0], qs


def test_库文件不存在时返回空列表而不是抛异常(tmp_path, monkeypatch):
    monkeypatch.setattr(ob, "DEFAULT_DB", tmp_path / "nope.db")
    assert ob._titles_from_db(limit=5) == []


def test_查询本身坏掉时静默降级为空列表不许把引导页搞崩(fake_db, monkeypatch):
    """故意把 connect 换成抛异常的版本：这条路径必须兜住。"""
    def _boom(*_a, **_k):
        raise sqlite3.DatabaseError("库文件损坏")

    import db as db_mod
    monkeypatch.setattr(db_mod, "connect", _boom)
    assert ob._titles_from_db(limit=5) == []
