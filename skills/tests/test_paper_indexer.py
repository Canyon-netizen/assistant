#!/usr/bin/env python3
# skills/tests/test_paper_indexer.py
#
# 被测对象：skills/research/paper_indexer.py（把本地 PDF 切块入库）
#
# 为什么新建这个 skill：`indexer/pipeline.py` 一直有真索引能力
# （index_pdf / needs_index / stats），但调用方只有首次启动向导，
# **没有 skill 包着它** —— 工作流和 /api/skills/run/* 都够不着。
# 于是 workflows/templates/paper_ingest.yaml 的 index 步骤只能写成
# `type: prompt`，让一个没有任何工具的 LLM 去"运行索引命令"。
# 实测 LLM 回「我无法访问工作目录」，引擎照样判 ok，这段话被当成
# `index.md` 交付物落盘。**假绿。**
#
# 这组用例里最要紧的是 Test全盘失败不能被抬成partial ——
# workflows/engine.py 的 _has_substantive_output 会把「非空的路径列表」
# 当成实质产出，全失败时只要返回里带一个 files 路径，failed 就变 partial，
# 那正是「什么都没干成还显示黄色警告」的假绿。
#
# 运行：python3 -m pytest skills/tests/test_paper_indexer.py -q
"""paper_indexer：真索引 + 失败必须看得见。"""

import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research.paper_indexer import run  # noqa: E402
from workflows.engine import _classify_result  # noqa: E402


# ────────────────────────── 造料 ──────────────────────────

def _make_pdf(path: Path, pages: int = 3, words: int = 220) -> Path:
    """造一个真有文本层的 PDF。PyMuPDF 缺失就跳过，不假装能测。"""
    fitz = pytest.importorskip("fitz", reason="需要 PyMuPDF")
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()
        body = ("retrieval augmented generation 检索增强 " * words)[:4000]
        page.insert_text((60, 80), "Dense Passage Retrieval Study %d" % i)
        page.insert_textbox(fitz.Rect(50, 100, 550, 760), body, fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


def _db(tmp_path: Path) -> Path:
    return tmp_path / "papers.db"


def _counts(db: Path):
    conn = sqlite3.connect(str(db))
    try:
        out = {}
        for t in ("papers", "chunks", "embeddings", "chunks_fts"):
            try:
                out[t] = conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
            except Exception:
                out[t] = -1        # 表不存在
        return out
    finally:
        conn.close()


# ────────────────────────── 正常路径 ──────────────────────────

class Test真索引:
    def test_索引一个真PDF_要有paper_id和chunk数(self, tmp_path):
        pdf = _make_pdf(tmp_path / "a.pdf")
        r = run(pdf_paths=str(pdf), db_path=str(_db(tmp_path)),
                use_embeddings=False)
        assert not r.get("error"), r.get("error")
        rec = r["files"][0]
        assert rec["paper_id"]
        assert rec["chunks"] > 0, "真 PDF 有文本层，切不出 chunk 就是坏了"
        assert "新增索引 1" in r["summary"]

    def test_真的写进了库(self, tmp_path):
        pdf = _make_pdf(tmp_path / "a.pdf")
        db = _db(tmp_path)
        run(pdf_paths=str(pdf), db_path=str(db), use_embeddings=False)
        c = _counts(db)
        assert c["papers"] == 1
        assert c["chunks"] > 0
        assert c["chunks_fts"] > 0, "FTS 没建 → 全文检索根本用不上"

    def test_同一文件再跑一次_会被跳过(self, tmp_path):
        pdf = _make_pdf(tmp_path / "a.pdf")
        db = _db(tmp_path)
        run(pdf_paths=str(pdf), db_path=str(db), use_embeddings=False)
        r2 = run(pdf_paths=str(pdf), db_path=str(db), use_embeddings=False)
        assert r2["files"][0]["skipped"] is True
        assert "跳过 1" in r2["summary"]
        assert _counts(db)["papers"] == 1, "重复入库说明查重键用错了"

    def test_多个路径_逗号串也吃得下(self, tmp_path):
        a = _make_pdf(tmp_path / "a.pdf")
        b = _make_pdf(tmp_path / "b.pdf")
        r = run(pdf_paths="%s, %s" % (a, b), db_path=str(_db(tmp_path)),
                use_embeddings=False)
        assert len(r["files"]) == 2
        assert "新增索引 2" in r["summary"]


# ────────────────────────── 失败必须看得见 ──────────────────────────

class Test失败可见:
    def test_路径不存在_有error且判failed(self, tmp_path):
        r = run(pdf_paths=str(tmp_path / "nope.pdf"),
                db_path=str(_db(tmp_path)), use_embeddings=False)
        assert r.get("error")
        assert _classify_result(r)[0] == "failed"

    def test_空文件_说得出原因(self, tmp_path):
        empty = tmp_path / "empty.pdf"
        empty.write_bytes(b"")
        r = run(pdf_paths=str(empty), db_path=str(_db(tmp_path)),
                use_embeddings=False)
        assert r.get("error")
        # 具体原因在 errors 里（error 只概括「全部没建出索引」）
        joined = " ".join(str(e) for e in (r.get("errors") or []))
        assert "0 字节" in joined or "空文件" in joined, joined

    def test_损坏文件_说得出原因(self, tmp_path):
        bad = tmp_path / "bad.pdf"
        bad.write_bytes(b"this is definitely not a pdf")
        r = run(pdf_paths=str(bad), db_path=str(_db(tmp_path)),
                use_embeddings=False)
        assert r.get("error")
        assert _classify_result(r)[0] == "failed"

    def test_目录当路径传_说得出原因(self, tmp_path):
        d = tmp_path / "adir"
        d.mkdir()
        r = run(pdf_paths=str(d), db_path=str(_db(tmp_path)),
                use_embeddings=False)
        assert r.get("error")

    def test_库打不开_有error(self, tmp_path):
        pdf = _make_pdf(tmp_path / "a.pdf")
        blocker = tmp_path / "blocker"
        blocker.write_text("not a database")
        r = run(pdf_paths=str(pdf), db_path=str(blocker),
                use_embeddings=False)
        assert r.get("error")
        assert _classify_result(r)[0] == "failed"

    def test_不认识action_有error(self, tmp_path):
        r = run(action="destroy", db_path=str(_db(tmp_path)))
        assert r.get("error")

    def test_stats_库不存在_有error且不编数字(self, tmp_path):
        r = run(action="stats", db_path=str(tmp_path / "nope.db"))
        assert r.get("error")
        assert "不存在" in r["error"]


# ────────────────────────── 那条最要紧的形状约束 ──────────────────────────

class Test全盘失败不能被抬成partial:
    """_has_substantive_output 会把「非空的路径列表 / 路径字符串」当实质产出。

    全盘失败时只要返回里带一个 files 路径，failed 就被抬成 partial ——
    「什么都没干成还显示黄色警告」，和本轮要消灭的假绿是同一种。
    """

    def test_全失败时返回值里不能有能被当产出的键(self, tmp_path):
        r = run(pdf_paths=[str(tmp_path / "x.pdf"), str(tmp_path / "y.pdf")],
                db_path=str(_db(tmp_path)), use_embeddings=False)
        assert r.get("error")
        for leak in ("files", "output_file", "output_dir", "indexed", "path"):
            assert leak not in r, \
                "%r 会被 _has_substantive_output 当成实质产出，把 failed 抬成 partial" % leak
        assert _classify_result(r)[0] == "failed", \
            "全盘失败却没被判 failed —— 又一次假绿"

    def test_这条断言在_引擎判定上真的成立(self, tmp_path):
        """反向自证：手动塞一个 files 键进去，判定必须从 failed 翻成 partial。

        如果这步翻不了，说明 _has_substantive_output 的行为变了，
        上面那条「不能有 files」的守卫也就失去意义了。
        """
        r = run(pdf_paths=str(tmp_path / "nope.pdf"),
                db_path=str(_db(tmp_path)), use_embeddings=False)
        assert _classify_result(r)[0] == "failed"
        r_with_leak = dict(r)
        r_with_leak["files"] = ["/tmp/whatever.pdf"]
        assert _classify_result(r_with_leak)[0] == "partial", \
            "引擎不再被 files 抬成 partial → 本文件的守卫需要重新论证"


# ────────────────────────── embedding 不白跑 ──────────────────────────

class TestEmbedding:
    def test_库里没向量时不产生embedding行(self, tmp_path):
        pdf = _make_pdf(tmp_path / "a.pdf")
        db = _db(tmp_path)
        r = run(pdf_paths=str(pdf), db_path=str(db), use_embeddings="auto")
        assert not r.get("error"), r.get("error")
        assert _counts(db)["embeddings"] == 0, "auto 模式不该建向量"
        # 而且必须**说明**为什么没有向量，不能装作向量检索可用
        assert r["embeddings"]["mode"] == "off"
        assert r["embeddings"]["attempted"] is False
        assert r["embeddings"]["reason"]

    def test_auto不跑embedding时_FTS仍然建了(self, tmp_path):
        """没向量也要能搜 —— 这是跳过 embedding 的全部意义。"""
        pdf = _make_pdf(tmp_path / "a.pdf")
        db = _db(tmp_path)
        run(pdf_paths=str(pdf), db_path=str(db), use_embeddings="auto")
        assert _counts(db)["chunks_fts"] > 0

    def test_跳过embedding时_不能靠替换进程级的_embed实现(self, tmp_path):
        """锁只串行化「被抑制」的调用，护不住 FastAPI 里另一个正常索引的线程。

        替换 pipeline._embed 是进程级的：另一个线程正在正常索引时会拿到
        被替换的 _embed，向量静默丢失。必须走 index_pdf(embed=False) 参数。
        """
        import indexer.pipeline as pipeline
        assert "embed" in pipeline.index_pdf.__code__.co_varnames, \
            "index_pdf 没有 embed 参数 → skill 只能退回 monkeypatch 路线"
        pdf = _make_pdf(tmp_path / "a.pdf")
        db = _db(tmp_path)
        run(pdf_paths=str(pdf), db_path=str(db), use_embeddings="auto")
        # 全程 _embed 没被换过（真跑一次 embedding 必然失败/极慢，
        # 所以这里只验证：调用结束后 _embed 仍是原对象）
        assert getattr(pipeline, "_embed", None).__name__ != "_BlockedEmbed"


# ────────────────────────── 库路径 ──────────────────────────

class Test库路径:
    def test_默认走core_paths而不是硬编码(self, tmp_path, monkeypatch):
        """memory_store/papers.db 在 .app 里指向只读资源根，索引会静默写进 bundle。"""
        import core.paths as paths
        seen = {}
        real = paths.data_path

        def spy(name):
            seen["name"] = name
            return str(tmp_path / "spied.db")

        monkeypatch.setattr(paths, "data_path", spy)
        run(pdf_paths="", use_embeddings=False)
        assert seen.get("name") == "papers.db"
        assert real is not spy        # 只验证没被永久替换


# ────────────────────────── 只读不许建表 ──────────────────────────

def _tables(db: Path):
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _db_missing_tables(tmp_path: Path, *drop: str) -> Path:
    """造一个**缺若干表**的库 —— 用户升级前的库就是这个形状。

    先按完整 schema 建好再 DROP：这样缺表是「本来就没有」，
    而不是「从来没建过」，后者分不清是哪一步写的。
    """
    from db import connect
    db = _db(tmp_path)
    conn = connect(str(db), ensure_schema=True)
    for t in drop:
        conn.execute("DROP TABLE IF EXISTS %s" % t)
    conn.commit()
    conn.close()
    return db


class Test只读不许建表:
    """`_connect(db, create)` 收了 `create` 却不用它 ⇒ `action=stats` 写用户的库。

    这组用例守的是一个**已经发生过**的事故：真库
    `memory_store/papers.db` 的 md5 从 `35dcceda…` 变成 `b64b24a7…`，
    变的恰好是 6 张 `papers_fts*` 表。`papers` 837 / `chunks` 51958 /
    `chunks_fts` 51958 行数一条没少 —— 是建表不是改数据，
    但「只是查个统计」改了用户的库，且没有任何地方说得出是谁写的。

    守卫的牙齿：**只读动作跑完，表集合必须一模一样。**
    只钉 `papers_fts` 一张表不够 —— 那会把修复做成硬编码特例。
    """

    def test_stats跑完不许多出任何表(self, tmp_path):
        db = _db_missing_tables(tmp_path, "papers_fts", "retrieval_log")
        assert "papers_fts" not in _tables(db), "前置条件：样本确实缺这两张表"

        r = run(action="stats", db_path=str(db))

        assert not r.get("error"), "stats 不该失败：%r" % r
        after = _tables(db)
        assert "papers_fts" not in after, \
            "只读动作建出了 papers_fts —— 用户的库被改了"
        assert "retrieval_log" not in after, \
            "只读动作建出了 retrieval_log —— 说明它补建的是整份 schema"

    def test_stats跑完表集合必须一模一样(self, tmp_path):
        db = _db_missing_tables(tmp_path, "papers_fts", "retrieval_log")
        before = _tables(db)
        run(action="stats", db_path=str(db))
        after = _tables(db)
        assert after == before, \
            "只读动作改变了库结构，多出：%s" % sorted(after - before)

    def test_写路径那侧仍然要能建表(self, tmp_path):
        """负控。防止有人把 `ensure_schema` 一刀切成永假 ——
        那样 `action=index` 首次入库会建不出表，索引全废。"""
        pdf = _make_pdf(tmp_path / "a.pdf")
        db = _db(tmp_path)
        assert not db.exists()

        r = run(pdf_paths=str(pdf), db_path=str(db), use_embeddings=False)

        assert not r.get("error"), "首次入库不该失败：%r" % r
        assert db.exists(), "建库那侧被误关了"
        assert "papers_fts" in _tables(db), "写路径没有建出完整 schema"

    def test_create参数必须真的传下去(self, tmp_path, monkeypatch):
        """锁住「意图 vs 实现」这条契约本身，不只看结果。

        上一条只钉住「没建表」，一个「无论 create 是什么都不建表」的
        实现也能让它变绿。这里直接抓传下去的值。
        """
        import db as db_mod
        seen = []
        real = db_mod.connect

        def spy(path, *a, **kw):
            seen.append(kw.get("ensure_schema", "<没传这个参数>"))
            return real(path, *a, **kw)

        monkeypatch.setattr(db_mod, "connect", spy)

        db = _db_missing_tables(tmp_path, "papers_fts")
        run(action="stats", db_path=str(db))
        assert seen, "spy 没被调到 —— 用的不是 db.connect"
        assert seen[-1] is False, \
            "create=False 那侧必须显式传 ensure_schema=False，实际传了 %r" % (seen[-1],)

        pdf = _make_pdf(tmp_path / "b.pdf")
        run(pdf_paths=str(pdf), db_path=str(_db(tmp_path)), use_embeddings=False)
        assert seen[-1] is True, \
            "create=True 那侧必须显式传 ensure_schema=True，实际传了 %r" % (seen[-1],)

    def test_库不存在时stats要报出来而不是建个空库(self, tmp_path):
        """`create=False` 的另一半：连文件都不该被造出来。"""
        db = _db(tmp_path)
        assert not db.exists()

        r = run(action="stats", db_path=str(db))

        assert r.get("error"), "库不存在却报成功：%r" % r
        assert "不存在" in r["error"], \
            "要说清是「库不存在」而不是别的：%r" % r["error"]
        assert not db.exists(), "只读动作把一个不存在的库**建出来**了"


# ────────────────────────── 模板 ──────────────────────────

class Test模板:
    """paper_ingest.yaml 曾经是一个三步全绿的假绿模板，锁住修掉的东西。"""

    TEMPLATE = ROOT / "workflows" / "templates" / "paper_ingest.yaml"

    def _spec(self):
        from workflows.engine import load_workflow
        return load_workflow(str(self.TEMPLATE))

    def test_模板能加载(self):
        spec = self._spec()
        assert spec["name"] == "paper_ingest"

    def test_不得再有human步骤(self):
        """chat.py:1555 传 on_human_step=lambda: False —— human 步骤在聊天
        链路里 100% 失败，模板带了它就等于永远跑不完。"""
        for st in self._spec()["steps"]:
            assert st.get("type") != "human", \
                "human 步骤在聊天链路必 failed（chat.py 恒传 False）"

    def test_不得再有prompt步骤(self):
        """prompt 步骤是 LLM 无工具时假装能干活的地方（L478-485 的分支）。"""
        for st in self._spec()["steps"]:
            assert st.get("type") != "prompt", \
                "index 不可能是 prompt 步骤 —— LLM 没有工具，它只能talk不能run"

    def test_index必须是真skill步骤(self):
        steps = self._spec()["steps"]
        ids = [s["id"] for s in steps]
        assert "index" in ids
        idx = [s for s in steps if s["id"] == "index"][0]
        assert idx.get("skill") == "paper_indexer"
        assert idx.get("type") in (None, "skill")

    def test_paper_paths标了required(self):
        """用户没给 PDF 路径时应挂起等确认，而不是默默扫一个默认目录。"""
        params = self._spec()["params"]
        assert params["pdf_paths"].get("required") is True

    def test_描述不得承诺下载(self):
        """“不下载”里也含“下载”，所以不能简单地禁字。

        把诚实的否定形式剥掉，剩下来的就是“承诺”。
        """
        desc = self._spec()["description"]
        assert "不下载" in desc, "必须明说不下载，否则用户会等一个不会发生的事"
        for honest in ("不下载", "需要你先把 PDF 放好"):
            desc = desc.replace(honest, "")
        assert "下载" not in desc, \
            "description 里还有未被否定的「下载」承诺：%s" % desc
