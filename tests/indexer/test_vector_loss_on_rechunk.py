#!/usr/bin/env python3
"""判据：重切块时丢了向量必须**说破并留痕**。

## 这次治的病（2026-10-07 实测坐实）

`indexer.pipeline.index_pdf()` 更新一篇**已有**论文时，会无条件清空它的
正文块。而 schema 是：

    chunks.paper_id TEXT    REFERENCES papers(id)          ON DELETE CASCADE
    embeddings.chunk_id INT REFERENCES chunks(id)          ON DELETE CASCADE

⇒ **两级级联**，而实测 `PRAGMA foreign_keys=1`（`db.connect()` 里开着）：

    重切前 chunks=3 embeddings=3
    重切后 chunks=5 embeddings=0     ← 向量没了

而 `vecs is None` 时（后端没起 / `--no-embed`）**不会补回来**。

真实库代价实测：一轮带 `--no-embed` 的抓取让「更新 35 篇」那批的向量
**净减 2329 条**，而日志里只有一行「降级为纯全文索引」——
读的人以为这篇「一直没有向量」，事实是它**本来有、现在没了**。

## ⚠⚠ 第一版把计数放在错的地方（变异台抓不到、实测抓到了）

我第一版把计数放在 `DELETE FROM chunks` **之前**。实测 `掉的向量` **恒为 0**。

真因是我漏读了 schema 里的**第一级**级联：

    INSERT OR REPLACE INTO papers ...     ← 这一行就会删掉旧 papers 行
                                            ⇒ 连带删光该 pid 的 chunks
                                            ⇒ 再连带删光向量

⇒ 账在**比 `DELETE FROM chunks` 更早的地方**就被抹掉了。

⚠ 这类「位置错了但断言照样通过」的缺陷，**只有真的跑一遍数据才看得见**：
它既不是逻辑错误也不是断言错误，是**时序错误**。

## 为什么不能改成「embedding 不可用就别删旧块」

那会让库里留着指向**上一个版本文件**的正文块，检索命中的是已不存在的
内容 —— 而界面照样说这篇有正文（`pipeline.py:270-274` 的注释正是为此）。

⇒ 该删的还是要删。要做的是**把丢了多少说破** + 留下可统计的痕迹。

## 这组判据不碰真库

全部用**临时库 + 生产同款 `db.connect()`**。

⚠ 第一版探针**自己手抄了一份 CREATE TABLE**，结果 `papers_fts` 列名对不上
⇒ 报的是探针自己造的结构的问题，不是生产行为。
⇒ 现在一律调 `db.indexer.paper_schema.init_db()`，**不抄 schema**。
⚠ 另一版探针用裸 `sqlite3.connect()`（`foreign_keys` 默认关）
⇒ 实测 `embeddings 3 → 3`「向量没被删」—— **那是在测一条不存在的路径**。
⇒ 必须用 `db.connect()`。
"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import connect                                    # noqa: E402
import indexer.pipeline as P                             # noqa: E402

TEXT = ("Abstract\nHybrid retrieval for scientific reading.\n\n"
        "Introduction\nWe propose a dense+sparse method.\n\n"
        "Method\nCombine vectors with BM25.\n\n"
        "Results\nRecall improves on the benchmark.\n\n"
        "References\nSmith et al. 2020.\n")


def _库():
    """⚠ 必须用 `db.connect()` —— 裸 `sqlite3.connect()` 的 foreign_keys 是关的，
    而 CASCADE 只有开着才生效 ⇒ 用裸连接测会得到「向量没被删」的错误结论。"""
    tmp = Path(tempfile.mkdtemp(prefix="判据_cascade_"))
    return connect(str(tmp / "t.db")), tmp


def _造全文(tmp: Path, 名字: str = "p.txt") -> Path:
    p = tmp / 名字
    p.write_text(TEXT, encoding="utf-8")
    return p


def _放论文(conn, pid: str, path: Path) -> None:
    conn.execute("INSERT OR REPLACE INTO papers (id,title,abstract,pdf_path) "
                 "VALUES (?,?,?,?)", (pid, "T-" + pid, "abs", str(path)))
    conn.commit()


def _塞向量(conn, pid: str, n: int = 3) -> None:
    """手工造出「这篇已经有 n 块 n 向量」的状态。"""
    for i in range(n):
        cur = conn.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
            "VALUES (?,?,?,'S',10)", (pid, i, "x" * 300))
        conn.execute(
            "INSERT INTO embeddings (chunk_id,dim,vector,model) VALUES (?,1024,?,'bge-m3')",
            (cur.lastrowid, P._vec_blob([0.1] * 1024)))
    conn.commit()


def _数(conn) -> tuple:
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM chunks), (SELECT COUNT(*) FROM embeddings)"
    ).fetchone()


# ── 前提：这条判据自己得站在生产路径上

def test_判据用的是生产连接_foreign_keys_必须开着():
    """少了这条，下面所有「向量被删了」的断言都可能在测一条不存在的路径。"""
    conn, _tmp = _库()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1, \
        "测试连接没开 foreign_keys ⇒ CASCADE 不生效 ⇒ 这组判据测不到任何东西"


def test_级联本身确实会删向量():
    """把缺陷的物理机制钉在最前面：先证「删块会连带删向量」。

    这条不依赖 `index_pdf`，所以它**独立于**我这次改动 ——
    将来若有人改 schema 去掉 CASCADE，这条会红，那本身就是要知道的事。
    """
    conn, tmp = _库()
    _放论文(conn, "P", _造全文(tmp))
    _塞向量(conn, "P", 3)
    assert _数(conn) == (3, 3)
    conn.execute("DELETE FROM chunks WHERE paper_id=?", ("P",))
    conn.commit()
    assert _数(conn) == (0, 0), \
        "删块后向量还在 ⇒ schema 的 ON DELETE CASCADE 不生效（那会让本组判据失效）"


# ── 正面：丢了要说破 + 要留痕

def test_重切时丢向量必须被记进meta():
    conn, tmp = _库()
    txt = _造全文(tmp)
    _放论文(conn, "P1", txt)
    _塞向量(conn, "P1", 3)

    P.index_pdf(conn, str(txt), paper_id="P1", embed=False)

    meta = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='P1'").fetchone()[0] or "{}")
    assert meta.get("vector_lost_n") == 3, \
        "丢了 3 条向量却没留痕 ⇒ 下一个人（和体检脚本）无从知道这篇掉出了向量检索：%r" % meta
    assert meta.get("vector_lost_at"), "留痕要说明是哪一步弄丢的"
    # ⚠ 留痕不能把原有的索引指纹挤掉（那会让 needs_index 判断失准）
    assert meta.get("index_hash"), "index_hash 被覆盖了 ⇒ 会误判「这篇没变过」"


def test_新建论文不被误记成丢向量():
    """反向：本来就没有向量的论文，不该背一个「丢了」。

    这是双向钉：只测上一条的话，一个「无条件写 vector_lost_n」的判据
    也能让它绿。
    """
    conn, tmp = _库()
    txt = _造全文(tmp, "new.txt")
    _放论文(conn, "P2", txt)
    assert _数(conn) == (0, 0), "前置：这篇本来就没有块也没有向量"

    P.index_pdf(conn, str(txt), paper_id="P2", embed=False)

    meta = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='P2'").fetchone()[0] or "{}")
    assert "vector_lost_n" not in meta, \
        "这篇本来没向量，却被记成丢了：%r" % meta


def test_重切后向量确实没了_证明这条判据盯的是真问题():
    """若将来有人「修好」了这个 bug（保留旧块），这条会红 —— 那是有意的。

    它守的是「我们仍然选择删旧块」这个决定，别让人在不知情的情况下改动。
    """
    conn, tmp = _库()
    txt = _造全文(tmp)
    _放论文(conn, "P1", txt)
    _塞向量(conn, "P1", 3)

    P.index_pdf(conn, str(txt), paper_id="P1", embed=False)

    assert _数(conn)[1] == 0, "向量没被删 ⇒ 现在的「留痕」是假的（那才是真问题）"


# ── 位置约束：计数必须早于 INSERT OR REPLACE

def test_计数必须早于_insert_or_replace_papers():
    """⚠⚠ 这是本组最容易重犯的一个错，而且**断言通过、功能却是坏的**。

    `chunks.paper_id REFERENCES papers(id) ON DELETE CASCADE`
    ⇒ `INSERT OR REPLACE INTO papers` 就会连带清空该 pid 的块与向量。

    我第一版把计数放在 `DELETE FROM chunks` 之前 —— 那里已经是**太晚了**，
    实测 `掉的向量` 恒为 0，所以「留痕」功能等于没有，而所有基于
    `index_pdf` 行为的判据**照样全绿**。

    ⇒ 只能从源码上钉顺序：统计那段必须在 papers 的写操作之前。
    """
    src = (_ROOT / "indexer" / "pipeline.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "index_pdf")

    行 = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
            行.setdefault(n.targets[0].id, n.lineno)
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            行.setdefault(n.target.id, n.lineno)

    # 写 papers 的那一行
    写papers = None
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "execute":
            seg = ast.get_source_segment(src, n) or ""
            if "INSERT OR REPLACE INTO papers" in seg:
                写papers = n.lineno
                break
    assert 写papers, "没找到 papers 的写操作 —— 判据跟不上代码，先更新判据"

    计数行 = 行.get("掉的向量")
    assert 计数行, "找不到「掉的向量」的赋值 ⇒ 留痕逻辑被删了"
    assert 计数行 < 写papers, (
        "计数发生在 `INSERT OR REPLACE INTO papers` **之后**（第 %d 行 vs %d 行）"
        " ⇒ 那时 chunks 已被第一级 CASCADE 清空，计数恒为 0，"
        "「留痕」等于没有功能，而基于行为的判据仍会全绿。" % (计数行, 写papers))


def test_计数用的sql必须走_embeddings_而不是块数():
    """块数 ≠ 向量数（可能某些块没有向量）⇒ 报「丢了几条向量」不能数块。"""
    src = (_ROOT / "indexer" / "pipeline.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "index_pdf")

    # ⚠ 第一版这里用 `ast.walk` 抓**第一个** `掉的向量 = ...`，
    #   抓到的是初始值 `掉的向量 = 0`（源码片段就是字面量 "0"）
    #   ⇒ 这条判据恒红，而红的是判据自己。
    #   ⇒ 现在取**全部**赋值，要求含 COUNT 的那条真的查 embeddings。
    segs = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) \
                and n.targets[0].id == "掉的向量":
            segs.append(ast.get_source_segment(src, n.value) or "")
    assert segs, "找不到计数语句"
    查询 = [x for x in segs if "SELECT" in x]
    assert 查询, "只有初始值没有查询：%r" % (segs,)
    assert all("FROM embeddings" in x for x in 查询), \
        "数的是块不是向量 ⇒ 报出来的「丢了 N 条」是假的：%r" % (查询,)


def test_用了sqlite3_error就得真的import_sqlite3():
    """⚠ 本轮真踩的：except 子句自己先炸。

    `sqlite3` 在本模块**原本没有顶层 import**，于是
    `except sqlite3.Error` 抛 `NameError` → 被外层吞掉 →
    计数恒 0 → 功能没有，**而所有行为判据照样绿**。

    与本项目 `workflows/engine.py` 那次「except 块自己先炸 NameError」
    是同一个坑，隔了几轮又踩一次。
    """
    src = (_ROOT / "indexer" / "pipeline.py").read_text(encoding="utf-8")
    assert re.search(r"(?m)^import sqlite3\s*$", src), \
        "用到 sqlite3.Error 却没有顶层 import sqlite3 ⇒ except 子句自己会炸"
    assert "except sqlite3.Error" in src, \
        "计数语句没有兜底：schema 异常时会让整个入库失败"


def test_丢向量时必须打印可行动的信息():
    """⚠ 静默是这个家族的共同特征 ⇒ 光留痕不够，日志也要说。"""
    src = (_ROOT / "indexer" / "pipeline.py").read_text(encoding="utf-8")
    i = src.index("掉的向量 and vecs is None") if "掉的向量 and vecs is None" in src else -1
    assert i > 0, "找不到「丢了就打印」那段"
    段 = src[i:i + 700]
    assert "backfill_embeddings" in 段, \
        "日志里必须给出**怎么补回来**，只说丢了等于没说"
    assert "不会补回" in 段 or "不补回" in 段, \
        "要写明「不会自动补回」—— 否则用户以为它会自己恢复"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))