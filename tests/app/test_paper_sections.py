r"""`sections` 字段：让「按小节浏览」有数据源。

## 为什么要加这个字段

后端 `GET /api/papers/{id}/fulltext?section=X` 的过滤**早就能用**
（`library.py:_fulltext_from_chunks` 按 `chunks.section` 筛），
但整条链路上：

- 前端 `app/frontend/js/papers.js:1294` 的 `fulltextUrl()` **从不拼 `?section=`**
- 前端的小节导航靠 `splitFulltextSections()`，那是 markdown `^#{1,6}` 切分，
  而 PDF 正文没有 `#` —— 对导入的论文恒切出 1 个假小节
- 而且**没有任何端点返回小节名列表**，前端就算想传也拿不到选项

所以「后端能按小节过滤」与「用户能按小节浏览」之间差了一整层数据源。
本文件补的是这一层，并锁住「列出来的小节必须查得到」这条闭环。
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _body(r):
    if hasattr(r, "body"):
        return json.loads(bytes(r.body).decode())
    return r


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """造一个小库，返回 (get_paper, get_fulltext, conn, papers)。"""
    db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(str(db))
    init_db(conn)

    def add(pid, sections, texts=None):
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                     "VALUES (?,?,?)", (pid, "论文 " + pid, "{}"))
        for seq, sec in enumerate(sections):
            body = (texts or {}).get(sec, "这是 %s 小节的正文内容。" % sec) * 4
            cur = conn.execute(
                "INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                "VALUES (?,?,?,?,?)", (pid, seq, sec, body, len(body) // 4))
            conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                         "VALUES (?,?,?)", (body, cur.lastrowid, pid))
        # ⚠ 必须在这里 commit：端点开的是**另一个**连接，
        #   未提交的插入对它是不可见的 —— 症状是「论文不存在」，
        #   看起来像库/路径配错了，而不是忘了提交。
        conn.commit()
    from app.backend import library as L
    # 端点用的是 library 的 **模块级 db_path 函数**，不是模块常量。
    # 只设 PAPERS_DB 环境变量不够（既有测试 test_fulltext_from_chunks.py
    # 也是这么 patch 的），必须把函数本身换掉。
    monkeypatch.setattr(L, "db_path", lambda: db, raising=False)
    return L, conn, add


# ── 顺序：必须按正文出现顺序，不是字典序 ────────────────────────────

class TestSectionsOrder:
    def test_按seq顺序而不是字典序(self, lib):
        L, conn, add = lib
        # 故意让字典序与正文顺序不一致：'10 Conclusion' 排在 '2 Method' 前面
        add("p1", ["1 Introduction", "2 Method", "10 Conclusion", "11 Appendix"])
        assert L._sections_of(conn, "p1") == [
            "1 Introduction", "2 Method", "10 Conclusion", "11 Appendix"]

    def test_同一小节的多个块只出现一次(self, lib):
        L, conn, add = lib
        add("p1", ["3 Method", "3 Method", "3 Method", "4 Results"])
        assert L._sections_of(conn, "p1") == ["3 Method", "4 Results"]


# ── 过滤：空 section 不算小节 ───────────────────────────────────────

class TestSectionsFilter:
    def test_空与NULL被滤掉(self, lib):
        L, conn, add = lib
        add("p1", ["", "1 Method", "2 Results", ""])
        got = L._sections_of(conn, "p1")
        assert "1 Method" in got and "2 Results" in got
        assert "" not in got and None not in got

    def test_全空时返回空列表(self, lib):
        L, conn, add = lib
        add("p1", ["", ""])
        assert L._sections_of(conn, "p1") == []

    def test_没有chunk时返回空列表(self, lib):
        L, conn, _add = lib
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                     "VALUES ('p2','x','{}')")
        conn.commit()
        assert L._sections_of(conn, "p2") == []

    def test_空paper_id不查库(self, lib):
        L, conn, _add = lib
        assert L._sections_of(conn, "") == []


# ── 端点：详情与全文都要给 ──────────────────────────────────────────

class TestEndpointsExposeSections:
    def test_详情带sections(self, lib):
        L, conn, add = lib
        add("p1", ["1 Introduction", "2 Method"])
        d = _body(L.get_paper("p1"))
        assert d.get("sections") == ["1 Introduction", "2 Method"], d.get("sections")

    def test_全文带sections(self, lib):
        L, conn, add = lib
        add("p1", ["1 Introduction", "2 Method"])
        ft = _body(L.get_fulltext("p1"))
        assert ft.get("sections") == ["1 Introduction", "2 Method"]

    def test_列出来的每个小节都能被section参数命中(self, lib):
        """闭环：前端列出什么，用户点下去就必须查得到。

        这条是本文件的核心断言。若小节名与 `?section=` 的判定口径不一致
        （比如一边用 `chunks.section`、另一边从正文重新猜），
        就会出现「列表里有、点开是 section_missing」——
        而用户完全看不出是名字对不上还是那一节真不存在。
        """
        L, conn, add = lib
        names = ["（前言）", "Abstract", "1 Introduction", "2 Method",
                 "10 Results", "11 Conclusion"]
        add("p1", names)
        listed = _body(L.get_paper("p1"))["sections"]
        assert listed == names
        for want in listed:
            r = _body(L.get_fulltext("p1", want))
            assert r["status"] == "ok", (want, r)
            assert not r["section_missing"], "列出来了却查不到：%r" % want
            assert (r["chars"] or 0) > 0, "小节 %r 命中了但正文为空" % want

    def test_真不存在的小节仍然报missing(self, lib):
        """别为了「闭环」把 missing 判断也一起放水。"""
        L, conn, add = lib
        add("p1", ["1 Method"])
        r = _body(L.get_fulltext("p1", "根本没有这一节"))
        assert r["section_missing"] is True
        assert (r["chars"] or 0) == 0

    def test_两条全文路径字段集一致(self, lib, tmp_path, monkeypatch):
        """chunks 重建 与 DPR .txt 两条路径必须返回同一套字段。

        之前它们不对称（.txt 那条没有 source/chunks/overlap_trimmed/sections），
        于是前端只能写「有就显示、没有就不显示」——
        换个数据源 UI 就整块消失，看起来像功能坏了。

        ⚠ meta 里的键是 **`dpr_txt`**（`library._dpr_txt` 读的就是它），
          写成 `fulltext_path` 的话 `get_fulltext` 会走 chunks 路径，
          于是这条用例把同一条路径检查了两遍、**看起来通过其实没测到 .txt**。
          —— 这是本轮真踩到的：先写了 `fulltext_path`，变异自测立刻报症状对不上，
          才顺出来这个假通过。
        """
        L, conn, add = lib
        add("p1", ["1 Method"])
        from_chunks = _body(L.get_fulltext("p1"))

        txt = tmp_path / "paper.txt"
        txt.write_text("## 1 Method\n\n方法正文。\n\n## 2 Results\n\n结果正文。\n",
                       encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                     (json.dumps({"dpr_txt": str(txt)}),))
        conn.commit()
        from_txt = _body(L.get_fulltext("p1"))

        for k in ("status", "text", "chars", "total_chars", "source", "chunks",
                  "overlap_trimmed", "section", "section_missing", "truncated",
                  "sections", "source_path"):
            assert k in from_chunks, "chunks 路径缺字段 %r" % k
            assert k in from_txt, ".txt 路径缺字段 %r" % k

    def test_降级信封带sections空列表(self, lib, monkeypatch):
        """降级路径也必须有这个键，否则前端读 `d.sections` 会炸。"""
        L, conn, add = lib
        from app.backend import library as L2
        r = _body(L2._degraded_envelope("测试", paper=None, sections=[]))
        assert r["sections"] == []
