# -*- coding: utf-8 -*-
"""`scripts/probes/probe_body_coverage.py` 的判据。

## 为什么这个工具要有判据

⚖⚖ 它量的是**目标点名要看得见的那一格**（「正文残缺」）⇒ ⇒
而这个数此前**散落在三处、互相矛盾**（2,999 / 15,963 / 12.0%）
⇒ ⇒ 一旦它自己算错，界面那一格就会**安静地说假话**
⇒ ⇒ 所以口径必须被钉住。

## 判据钉的是「机制」，不是「某个数」

⚖ **不许**把「真库现在 1,387 篇」写进断言 —— 那个数会随回填漂
⇒ ⇒ 断言全部在**小库夹具**上算 ⇒ ⇒ 夹具不变 ⇒ 断言永远成立。

## 四条判据

| 判据 | 钉的是 |
|---|---|
| **D1** 分档 | 档位/证据档/前缀分桶三样都要对得上，且档位**逐篇**与 `body_grade_of` 对账 |
| **D2** 唯一一份 | 探针**不许**自己写死阈值 ⇒ monkeypatch 掉 `core` 那一份 ⇒ 输出必须跟着变 |
| **D3** 坏数据 | `meta_json` 是坏 JSON / 非 dict / 空 ⇒ 归「未标档」，**不许**让整次量崩掉 |
| **D4** 只读 | 跑完一遍，夹具库的 mtime **一个字都不许变** |
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "probes" / "probe_body_coverage.py"


def _mod():
    """⚠ 按**文件路径**加载生产脚本（与 `test_backfill_proceedings.py` 同一条规矩）：
    判据必须测的是**那个文件**，不是某个同名已安装副本。"""
    spec = importlib.util.spec_from_file_location("_pbc", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_pbc"] = m
    spec.loader.exec_module(m)
    return m


def _小库(tmp_path):
    """⚠ 一张**刻意造出各种边界**的小库。

    · 块数：0 / 1 / 3 / 4 / 10 / 20 ⇒ 横跨 `none` / `abstract_only` / `body` 三档
    · 证据档：`fulltext` / `api` / **坏 JSON** / **非 dict** / **空** / **没有这一列**
    · 前缀：`acl` / `pmlr` / `arxiv` / **没有前缀**
    """
    db = tmp_path / "papers.db"
    c = sqlite3.connect(str(db))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, meta_json TEXT, "
        "source TEXT DEFAULT 'official_proceedings');"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT);"
        "CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER, "
        "vector BLOB, model TEXT);")
    rows = [
        ("acl:1", '{"chunk_basis": "fulltext"}', 10, "official_proceedings"),  # body
        ("acl:2", '{"chunk_basis": "api"}', 3, "official_proceedings"),        # abstract_only
        ("acl:3", '{"chunk_basis": "api"}', 4, "official_proceedings"),        # body（但证据档说只有摘要）
        ("pmlr:1", '{"chunk_basis": "fulltext"}', 0, "official_proceedings"),  # none
        ("arxiv:1", "{不是合法 JSON", 1, "arxiv"),        # 坏 JSON → 未标档
        ("arxiv:2", '["不是 dict"]', 2, "arxiv"),        # 非 dict → 未标档
        ("arxiv:3", None, 3, "arxiv"),                   # 空 → 未标档
        ("plainid", '{"chunk_basis": "api"}', 20, "arxiv"),  # 没有前缀 → (no-prefix)
    ]
    # ⚖⚖ **向量分配**（要能同时造出四档）：
    #   ok = 块块有向量 · partial = 缺一部分 · none = 有块但一条没有 · empty = 没块
    有向量的块数 = {
        "acl:1": 10, "acl:2": 3, "acl:3": 2, "pmlr:1": 0,
        "arxiv:1": 0, "arxiv:2": 1, "arxiv:3": 0, "plainid": 20,
    }
    for pid, mj, n, src in rows:
        c.execute("INSERT INTO papers (id, meta_json, source) VALUES (?,?,?)",
                  (pid, mj, src))
        for i in range(n):
            cur = c.execute("INSERT INTO chunks (paper_id, text) VALUES (?,?)",
                            (pid, "t%d" % i))
            if i < 有向量的块数[pid]:
                c.execute("INSERT INTO embeddings (chunk_id, dim, vector, model) "
                          "VALUES (?,?,?,?)", (cur.lastrowid, 4, b"\x00" * 16, "test"))
    c.commit()
    c.close()
    return str(db)


def _小库无source列(tmp_path):
    """⚠ **老库的 schema 可能没有 `source` 列** ⇒ ⇒ 探针必须扛住
    （真库实测：`source` 是有的，但那是**现在**的 schema）。"""
    db = tmp_path / "papers_nosource.db"
    c = sqlite3.connect(str(db))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, meta_json TEXT);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT);")
    c.execute("INSERT INTO papers (id, meta_json) VALUES (?,?)",
              ("acl:1", '{"chunk_basis": "api"}'))
    c.execute("INSERT INTO chunks (paper_id, text) VALUES (?,?)", ("acl:1", "t"))
    c.commit()
    c.close()
    return str(db)


def _collect(m, db):
    conn = m.connect(db, immutable=True)
    try:
        return m.collect(conn)
    finally:
        conn.close()


# ─────────── D1 分档 ───────────

def test_D1_档位证据档前缀三样都要对得上():
    """⚖ 档位**逐篇**与 `core.research_rank.body_grade_of` 对账。

    ⚖⚖ 为什么必须「逐篇对账」而不是只断言总数：
    探针若自己写死阈值，总数仍可能对（夹具小）⇒ ⇒
    只有逐篇对账才能抓住「它用了另一把尺子」。
    """
    import tempfile
    m = _mod()
    with tempfile.TemporaryDirectory() as td:
        db = _小库(Path(td))
        rows = _collect(m, db)
        out = m.summarize(rows)

        # 档位：逐篇对账（用**生产**那把尺子）
        from core.research_rank import body_grade_of
        期望档位 = {}
        for r in rows:
            g = body_grade_of(r["n_chunks"])
            期望档位[g] = 期望档位.get(g, 0) + 1
        assert out["grades"] == 期望档位, (out["grades"], 期望档位)
        # ⚖ 夹具的块数是 10 / 3 / 4 / 0 / 1 / 2 / 3 / 20
        #   ⇒ body（≥4）= 10,4,20 → 3 篇 · abstract_only（1~3）= 3,1,2,3 → 4 篇
        #   · none（0）= 1 篇
        assert out["grades"].get("none") == 1, out["grades"]
        assert out["grades"].get("abstract_only") == 4, out["grades"]
        assert out["grades"].get("body") == 3, out["grades"]

        # 证据档：坏 JSON / 非 dict / 空 ⇒ 三个都归「未标档」
        assert out["basis"] == {"fulltext": 2, "api": 3, "unmarked": 3}, out["basis"]

        # 前缀分桶
        bp = out["by_prefix"]
        assert set(bp) == {"acl", "pmlr", "arxiv", "(no-prefix)"}, sorted(bp)
        assert bp["acl"]["papers"] == 3, bp["acl"]
        assert bp["acl"]["body"] == 2, bp["acl"]
        assert bp["acl"]["abstract_only"] == 1, bp["acl"]
        assert bp["arxiv"]["abstract_only"] == 3, bp["arxiv"]
        assert bp["(no-prefix)"]["body"] == 1, bp["(no-prefix)"]

        # ⚖ **`source` 维度** —— 另一条正文腿（`backfill_fulltext.py` 的
        #   `_NEED_FULLTEXT`）是按 `p.source` 选篇的 ⇒ ⇒ 探针**必须**也按
        #   `source` 出一份，否则「前缀」与「source」就是同一个问题的两张脸
        bs = out["by_source"]
        assert set(bs) == {"official_proceedings", "arxiv"}, sorted(bs)
        assert bs["official_proceedings"]["papers"] == 4, bs
        assert bs["official_proceedings"]["body"] == 2, bs
        assert bs["official_proceedings"]["abstract_only"] == 1, bs
        assert bs["official_proceedings"]["none"] == 1, bs
        assert bs["arxiv"]["papers"] == 4, bs
        assert bs["arxiv"]["abstract_only"] == 3, bs
        assert bs["arxiv"]["body"] == 1, bs
        # source × 前缀 交叉
        sp = out["source_prefix"]
        assert sp["official_proceedings"] == {"acl": 3, "pmlr": 1}, sp
        assert sp["arxiv"] == {"arxiv": 3, "(no-prefix)": 1}, sp

        # ⚖⚖ **向量侧**（第二格欠账）—— 口径**复用产品那把尺子**
        #   （`app/backend/library.py::_vector_state_of`）⇒ ⇒ 不许另立一份
        vs = out["vector_states"]
        assert vs == {"ok": 3, "partial": 2, "none": 2, "empty": 1}, vs
        vg = out["vector_gap"]
        # 缺口块数 = Σ(n_c − n_v) = (4-2)+(2-1)+(1-0)+(3-0) = 7
        assert vg["blocks"] == 7, vg
        # 缺篇数 = partial + none（与产品那把尺子同口径）
        assert vg["papers"] == 4, vg

        # ⚖⚖⚖ **交叉表**（产品只报各自总量，**交叉没人报**）
        cg = out["cross_grade_vector"]
        # body（≥4 块）：acl:1(ok) · acl:3(partial) · plainid(ok)
        assert cg["body"] == {"ok": 2, "partial": 1, "none": 0, "empty": 0}, cg
        # abstract_only（1~3 块）：acl:2(ok) · arxiv:2(partial) · arxiv:1/3(none)
        assert cg["abstract_only"] == {"ok": 1, "partial": 1, "none": 2, "empty": 0}, cg
        # none（0 块）：pmlr:1 ⇒ empty
        assert cg["none"] == {"ok": 0, "partial": 0, "none": 0, "empty": 1}, cg

        # 总量
        assert out["totals"]["papers"] == 8, out["totals"]
        assert out["totals"]["chunks"] == 43, out["totals"]


# ─────────── D2 唯一一份 ───────────

def test_D2_档位判定必须走core那一份():
    """⚖⚖ **本条是这套探针的牙齿**：探针不许自己写死阈值。

    ⚖ 做法：把探针**引用的** `body_grade_of` 换成另一个口径
    ⇒ ⇒ 探针的输出**必须跟着变**
    ⇒ ⇒ 若探针自己复制了一份阈值，这一条**照样绿**（抓不到）⇒ ⇒
    ⇒ 正是「口径只有一份」这条规矩需要被钉住的地方。
    """
    import tempfile
    m = _mod()
    with tempfile.TemporaryDirectory() as td:
        db = _小库(Path(td))
        rows = _collect(m, db)
        真的 = m.summarize(rows)
        assert 真的["grades"].get("body") == 3, 真的["grades"]

        # ⚠ 换掉探针引用的那把尺子
        m.body_grade_of = lambda n: "body" if n >= 99 else "none"
        被换过 = m.summarize(rows)
        assert 被换过["grades"] != 真的["grades"], (
            "换掉探针的档位尺子，输出却没变 ⇒ ⇒ 探针**自己写死**了口径 "
            "⇒ ⇒ 阈值改了就漂")
        assert 被换过["grades"].get("body", 0) == 0, 被换过["grades"]
        assert 被换过["grades"].get("none") == 8, 被换过["grades"]


# ─────────── D3 坏数据 ───────────

def test_D3_坏meta_json不许让整次量崩掉():
    """⚖ 真库里有 `meta_json` 不是合法 JSON 的行 ⇒ ⇒ 裸 `json_extract` 会报错
    （不是返回 NULL）⇒ ⇒ 探针必须自己扛住。"""
    m = _mod()
    assert m._basis_of(None) == "unmarked"
    assert m._basis_of("") == "unmarked"
    assert m._basis_of("{不是合法 JSON") == "unmarked"
    assert m._basis_of('["不是 dict"]') == "unmarked"
    assert m._basis_of('{"chunk_basis": "api"}') == "api"
    assert m._basis_of('{"chunk_basis": "fulltext"}') == "fulltext"
    assert m._basis_of('{"chunk_basis": "别的"}') == "unmarked"


def test_D3b_缺source列的老库不许让整次量崩掉():
    """⚖ **老库的 `papers` 表可能没有 `source` 列** ⇒ ⇒ 探针必须扛住
    ⇒ ⇒ 记成 `"(no-column)"`，⛔ 不许 `OperationalError`。

    ⚖ 这不是假想：`db/schema.sql` 里的 `source` 是后加的列，
    而 `CREATE TABLE IF NOT EXISTS` **不会**给老库补列。
    """
    import tempfile
    m = _mod()
    with tempfile.TemporaryDirectory() as td:
        db = _小库无source列(Path(td))
        rows = _collect(m, db)
        assert len(rows) == 1, rows
        assert rows[0]["source"] == "(no-column)", rows
        out = m.summarize(rows)
        assert out["by_source"].get("(no-column)", {}).get("papers") == 1, out


# ─────────── D4 只读 + 本地目录 ───────────

def test_D3c_缺embeddings表的老库不许被折成零():
    """⚖ **量不到 ≠ 没有** —— 同一条规矩，`debts()` 也是这么说的
    （`state="missing"` / `miss_blocks=None`，⛔ 不是全 0）。

    ⚖ 老库的 `embeddings` 表可能不存在 ⇒ ⇒ 探针必须报「量不到」。
    """
    import tempfile
    m = _mod()
    with tempfile.TemporaryDirectory() as td:
        db = _小库无source列(Path(td))     # 那张库既没有 source 列，也没有 embeddings 表
        rows = _collect(m, db)
        assert rows[0]["n_vec"] is None, rows
        out = m.summarize(rows)
        assert out["vector_states"] is None, out["vector_states"]
        assert out["vector_gap"] is None, out["vector_gap"]
        assert out["cross_grade_vector"] == {}, out["cross_grade_vector"]


def test_D4_跑完不许写库且本地目录命中数要对得上():
    """⚖⚖ 探针是**量东西**的 ⇒ ⇒ 它一个字都不许写进库。

    ⚖ 顺带量「本地全文目录」那一格：它回答的是
    「这批只有摘要的论文，正文是不是**已经在硬盘上**了」
    ⇒ ⇒ 那决定补正文是「切块入库」还是「先下载」。
    """
    import tempfile
    m = _mod()
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        db = _小库(td)
        before = Path(db).stat().st_mtime_ns

        # 本地全文目录：给两篇摘要级的论文放 .txt（其中一篇是残骸）
        ldir = td / "papers"
        ldir.mkdir()
        (ldir / "acl:2.txt").write_text("正文" * 500, encoding="utf-8")
        (ldir / "arxiv:1.txt").write_text("x", encoding="utf-8")   # 残骸
        (ldir / "acl:1.txt").write_text("正文" * 500, encoding="utf-8")

        rows = _collect(m, db)
        out = m.summarize(rows)
        lt = m.scan_local_dir(str(ldir), rows)
        assert lt is not None
        assert lt["txt_files"] == 3, lt
        assert lt["abstract_only"] == 4, lt
        assert lt["abstract_only_with_txt"] == 2, lt
        assert lt["abstract_only_with_stub_txt"] == 1, lt

        # ⚠ 一个字都不许写
        assert Path(db).stat().st_mtime_ns == before, "探针竟然写了库"
