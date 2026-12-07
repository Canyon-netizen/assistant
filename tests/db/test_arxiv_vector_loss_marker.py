# -*- coding: utf-8 -*-
"""重切块掉向量必须**落进 meta_json**（arXiv 那条路，2026-10-09 补）。

## 起因（第 9 例假绿灯：**日志会滚走，库不会**）

`db/arxiv_source.py::_replace_chunks` 第一件事就是
`DELETE FROM chunks WHERE paper_id=?`，而
`embeddings.chunk_id REFERENCES chunks(id) ON DELETE CASCADE`
⇒ 这篇**原有**的向量当场被连带删掉。

接着若 `embed=False`（`scripts/papers/arxiv_pull.py --no-embed`）或 `_embed` 抛错，
新块一条向量都没有 ⇒ 这篇**永久**退出语义检索。

⚠ 原来这里只 `print` 一行「embedding 不可用，降级为纯全文索引」。
**夜间 launchd 任务每跑一次就多一批「本来有向量、现在没了」的论文**，
而事后**没有任何地方**说得清是哪几篇 —— 那行日志早滚走了。

⚠⚠ 同一个缺陷在 `indexer/pipeline.py::index_pdf` 那条路上**早就修过**
（它会写 `meta["vector_lost_at"]`）。**唯独 arXiv 这条漏了**。
⇒ 与「判据只测了类、没测那条路由」同族：
  **测过的那条路有留痕，不代表所有路都留痕。**

## 这份判据的牙齿在哪

⚠ `test_两条入库路_必须都留痕`：只验 arXiv 这条的话，
  「把 `pipeline.py` 里那段删掉」照样全绿 —— 而那正是这次漏掉的形状的镜像。
  ⇒ 这里断言 `indexer/pipeline.py` 里也有那个标记。
"""
from __future__ import annotations

import json
import re
import sqlite3

import pytest


def _conn(tmp_path):
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _add_paper(conn, pid="2305.16291v2", meta=None):
    conn.execute(
        "INSERT OR REPLACE INTO papers (id, title, abstract, source, meta_json) "
        "VALUES (?,?,?,?,?)",
        (pid, "T", "A", "arxiv", json.dumps(meta or {}, ensure_ascii=False)))
    conn.commit()


def _add_with_vectors(conn, pid="2305.16291v2", n=4):
    """造一篇**本来有向量**的论文。"""
    from indexer.pipeline import EMBED_MODEL, _vec_blob
    _add_paper(conn, pid)
    for i in range(n):
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,?,?,?,?)", (pid, i, "正文第 %d 段。" % i, "1 Intro", 10))
        cid = cur.lastrowid
        conn.execute(
            "INSERT INTO embeddings (chunk_id, dim, vector, model) "
            "VALUES (?,?,?,?)", (cid, 8, _vec_blob([0.1] * 8), EMBED_MODEL))
    conn.commit()
    return conn.execute(
        "SELECT count(*) FROM embeddings WHERE chunk_id IN "
        "(SELECT id FROM chunks WHERE paper_id=?)", (pid,)).fetchone()[0]


def _meta(conn, pid="2305.16291v2"):
    row = conn.execute("SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


TEXT = "这是重切用的正文。" * 40


# ══════════════════════ ① 丢了要留痕 ══════════════════════

def test_关键_no_embed_重切块后必须留下痕迹(tmp_path):
    """⚠ 本条是这个文件存在的理由。

    症状取向：日志说「降级了」，但**库里查不出来是哪几篇** ——
    用户看到「语义检索时好时坏」却定位不到任何一行。
    """
    from db.arxiv_source import _replace_chunks
    conn = _conn(tmp_path)
    n_before = _add_with_vectors(conn, n=5)
    assert n_before == 5

    _replace_chunks(conn, "2305.16291v2", TEXT, embed=False)

    left = conn.execute("SELECT count(*) FROM embeddings").fetchone()[0]
    assert left == 0, "夹具不对：CASCADE 之后向量应该一条不剩"

    m = _meta(conn)
    assert "vector_lost_at" in m, (
        "重切块把 5 条向量删掉了，papers.meta_json 里却没有 `vector_lost_at` "
        "⇒ 事后**没有任何地方**说得清哪几篇掉了向量")
    assert m.get("vector_lost_n") == 5, (
        "留痕没写数量：%r" % m.get("vector_lost_n"))
    assert "backfill" in str(m.get("vector_lost_how") or ""), (
        "留痕没写怎么补 ⇒ 用户看到告警却不知道该跑什么")


def test_关键_本来就没向量的论文_重切后必须按块数留痕(tmp_path):
    """⚠⚠ 2026-10-11 实测真库抓出来的盲区。

    真库 869 篇带 `vector_lost` 标记，**全部是 `vector_lost_n = 1`**，
    而逐篇核对实际缺口是整篇的块数：

        acl:chen-etal-2026-dual        标记_n=1  实际缺向量=129
        acl:fan-etal-2026-learning     标记_n=1  实际缺向量= 74

    成因：`lost` 只数「这次 DELETE **之前**已有的向量」。而这些论文
    **上一轮就没有向量**（一次回滚把旧的删光了）⇒ 开头数到的 `lost` 很小
    ⇒ 可 `embed=False` 时**新写的 N 个块一条向量都没有**，
    「这篇整篇退出语义检索」这件事**没被记下来**。

    ⇒ 降级路径必须按**实际写入的块数**留痕。
    """
    from db.arxiv_source import _replace_chunks
    conn = _conn(tmp_path)
    # ⚠ 关键前置：这篇**从来没有过向量**。
    #   ⚠⚠ 第一版漏了 `_add_paper` ⇒ `chunks.paper_id` 的外键约束直接
    #   IntegrityError（实测），判据红的原因与被测性质无关。
    _add_paper(conn, "2305.16291v2")
    n = _replace_chunks(conn, "2305.16291v2", TEXT, embed=False)
    # ⚠ 不假设块数 >1：`TEXT` 这个夹具实测只切出 **1 块**
    #   （第二版断言 n>1 就红了，红的原因与被测性质无关 ——
    #   与外键那次同族：**判据红的原因必须查清，不能当成被测代码坏了**）。
    got = conn.execute("SELECT count(*) FROM embeddings").fetchone()[0]
    assert got == 0, "夹具不对：embed=False 之后不该有向量（实际 %d）" % got

    m = _meta(conn)
    assert m.get("vector_lost_n") == n, (
        "降级重切了 %d 个块、**一条向量都没写** ⇒ 这篇整篇退出语义检索，"
        "标记却只记了 %r（等于「这次删掉了几个」，不是「这篇缺几个」）"
        % (n, m.get("vector_lost_n")))


def test_标记要指名是哪条路(tmp_path):
    """⚠ 标记值必须能定位到**是哪条路**丢的。

    三条入库路都在重切块（pipeline / incremental / arxiv_source），
    处置方式不同 ⇒ 一个笼统的「vector_lost」没法指导下一步。
    """
    from db.arxiv_source import _replace_chunks
    conn = _conn(tmp_path)
    _add_with_vectors(conn, n=2)
    _replace_chunks(conn, "2305.16291v2", TEXT, embed=False)
    m = _meta(conn)
    assert "arxiv_source" in str(m.get("vector_lost_at") or ""), (
        "标记值没指名是哪条路：%r" % m.get("vector_lost_at"))


# ══════════════════════ ② 补回来必须清标记 ══════════════════════

def test_关键_补回来之后必须清掉标记(tmp_path, monkeypatch):
    """⚠⚠ 挂着一条早已不成立的告警，**比没有告警更坏**。

    体检会一直报「有论文掉过向量」，用户去查发现早就补好了
    ⇒ 于是**下一次**真的掉了，他也不信这条告警了。
    """
    import indexer.pipeline as pipe
    from db.arxiv_source import _replace_chunks

    conn = _conn(tmp_path)
    _add_with_vectors(conn, n=3)
    _replace_chunks(conn, "2305.16291v2", TEXT, embed=False)
    assert "vector_lost_at" in _meta(conn)

    # 第二次跑，向量补回来了
    monkeypatch.setattr(pipe, "_embed", lambda texts: [[0.1] * 8 for _ in texts])
    _replace_chunks(conn, "2305.16291v2", TEXT, embed=True)

    m = _meta(conn)
    assert "vector_lost_at" not in m, (
        "向量已经补回来了，标记还挂着 ⇒ 体检会一直报一条早已不成立的告警")
    assert "vector_lost_n" not in m
    n_now = conn.execute("SELECT count(*) FROM embeddings").fetchone()[0]
    assert n_now > 0, "夹具不对：补完之后应该有向量"


# ══════════════════════ ③ 本来就没有的不许冒充 ══════════════════════

def test_关键_本来就没向量_不许写丢过(tmp_path):
    """⚠ `lost == 0` 就不是「丢」。

    库里 1.7 万篇摘要存根**本来就没有向量**，把它们全标成「丢过」
    ⇒ 这条告警立刻失去分辨力（与「样本不支持结论」同一族）。
    """
    from db.arxiv_source import _replace_chunks
    conn = _conn(tmp_path)
    _add_paper(conn, "2601.00001v1")
    _replace_chunks(conn, "2601.00001v1", TEXT, embed=False)
    m = _meta(conn)
    assert "vector_lost_at" not in m, (
        "这篇本来就没有向量，却被标成「掉过」⇒ "
        "真丢的那些混进来之后，这条告警就没有分辨力了")


# ══════════════════════ ④ 不许抹掉别的字段 ══════════════════════

def test_关键_留痕不许覆盖其它meta字段(tmp_path):
    """⚠ 这是**读-改-写**，不是覆盖。

    `meta_json` 里还有 `chunk_basis`、`indexed_at` 等一堆字段；
    直接赋值会把它们全抹掉 ⇒ 而 `chunk_basis` 决定「保不保住已有全文块」
    那道闸（`ingest_arxiv` 读的就是它）。
    """
    from db.arxiv_source import _replace_chunks
    conn = _conn(tmp_path)
    _add_with_vectors(conn, n=2)
    conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                 (json.dumps({"chunk_basis": "fulltext", "indexed_at": "2026-01-01"},
                             ensure_ascii=False), "2305.16291v2"))
    conn.commit()

    _replace_chunks(conn, "2305.16291v2", TEXT, embed=False)

    m = _meta(conn)
    assert m.get("chunk_basis") == "fulltext", (
        "留痕把 `chunk_basis` 抹掉了 ⇒ 那道「保不保住已有全文块」的闸失效")
    assert m.get("indexed_at") == "2026-01-01"
    assert "vector_lost_at" in m


# ══════════════════════ ⑤ 失败不许连累入库 ══════════════════════

def test_关键_留痕失败不许让入库失败(tmp_path, monkeypatch):
    """⚠ 正文块已经写好了，为一条告警把整篇入库回滚是本末倒置。"""
    from db import arxiv_source
    conn = _conn(tmp_path)
    _add_with_vectors(conn, n=2)

    def _boom(*a, **k):
        raise sqlite3.OperationalError("meta 写不进去")

    monkeypatch.setattr(arxiv_source, "_mark_vector_loss", _boom)
    n = arxiv_source._replace_chunks(conn, "2305.16291v2", TEXT, embed=False)
    assert n > 0, "留痕失败把正文块的入库也带崩了"


# ══════════════════════ ⑥ 对等原则：三条路都要留痕 ══════════════════════
#
# ⚠⚠ 加这一节的原因很直接：上一笔 commit 的信息里我写了
#    「新增一处要回来补」，而**回来第一件事就是查还剩几处**。
#    ⇒ 结果是 **`db/indexer/incremental.py` 那第三条路当时还没有**。
#
#    这是同一个根因在**本会话内第三次**出现：
#      ① `d4db546` 配置桥只接了一条入口 → `03d630f` 补第二条
#      ② `ddfef66` 补上了 arXiv 那条路，但没回头查第三条
#      ③ 此处
#    ⇒ 共同根：**「我验过的那个」被当成了「全部」**。

_INCR = "db/indexer/incremental.py"
_PDF = "indexer/pipeline.py"
_ARXIV = "db/arxiv_source.py"

# ⚠ 三条路**必须都在**，且标记值必须**互不相同** ——
#   值相同就等于没标记：看到它也定位不到是哪条路丢的。
ALL_THREE = {
    _PDF: "index_pdf:no-embed-on-rechunk",
    _ARXIV: "arxiv_source:no-embed-on-rechunk",
    _INCR: "incremental:no-embed-on-reindex",
}


def test_三条入库路_必须都留痕():
    """⚠⚠ 只验一两条的话，剩下那条照样漏。

    这已经是本会话内第三次栽在同一个根因上（「验过的那个 = 全部」），
    所以这里把**三条一起列出来**，而不是逐个文件加断言 ——
    加断言的方式每加一条都要改代码，这里改成「清单驱动」。
    """
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    missing = [f for f, marker in ALL_THREE.items()
               if marker not in (root / f).read_text(encoding="utf-8")]
    assert not missing, (
        "这几条重切块的路没有「掉向量」留痕：%s\n"
        "  ⚠ 三条入口是 indexer/pipeline.py::index_pdf / "
        "db/arxiv_source.py::_replace_chunks / db/indexer/incremental.py::index_single_pdf\n"
        "  ⚠ 「验过的那条路有留痕」**不等于**「所有路都留痕」——"
        "这个项目在同一个根因上已经栽了三次。" % missing)


def test_三条路的标记值必须互不相同():
    vals = list(ALL_THREE.values())
    assert len(set(vals)) == len(vals), (
        "标记值重复了：%s\n"
        "  ⇒ 看到标记也定位不到是哪条路丢的，等于没标记" % vals)


def test_增量路_不得把空操作当显式清理():
    """⚠ 那行 `DELETE FROM embeddings … IN (SELECT id FROM chunks …)` 是**空操作**。

    它紧跟在 `DELETE FROM chunks` 之后 ⇒ 那个子查询**必然返回空**
    ⇒ 与外键开没开都无关，这行一行都删不到。
    它「看起来对」纯粹是靠 CASCADE 顺手带上了，而读代码的人会以为
    embeddings 在这里是**显式**清的，因而漏想「哪天外键没了怎么办」。

    ⇒ 留着一条会误导人的死语句，比留着它「万一有用」更贵。
    """
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[2]
           / _INCR).read_text(encoding="utf-8")
    code = _strip_comments_and_strings(src)
    assert not re.search(
        r"DELETE\s+FROM\s+embeddings\s+WHERE\s+chunk_id\s+IN\s*\(\s*"
        r"SELECT\s+id\s+FROM\s+chunks", code, re.I), (
        "增量路又加回了那行空操作 DELETE —— 它删不到任何东西，"
        "却让人以为 embeddings 是显式清的")


def _strip_comments_and_strings(src: str) -> str:
    """剥掉注释与字符串字面量，只留代码。

    ⚠ 不剥的话，一句「原来这里还有一行 DELETE FROM embeddings …」
    的注释就会让上面那条判据**恒红** —— 这正是本项目栽过的
    「注释能造绿也能造红」。
    """
    import re as _re
    s = _re.sub(r'"""[\s\S]*?"""', '""', src)
    s = _re.sub(r"'''[\s\S]*?'''", "''", s)
    s = _re.sub(r'"(?:[^"\\]|\\.)*"', '""', s)
    s = _re.sub(r"'(?:[^'\\]|\\.)*'", "''", s)
    s = _re.sub(r"(^|[^:])#.*$", r"\1", s, flags=_re.M)
    return s
