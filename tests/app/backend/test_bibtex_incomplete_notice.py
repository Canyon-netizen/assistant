"""BibTeX 导出：残条目（缺作者/年份）必须**在两个时刻**都说出来。

## 缺陷（2026-10-04 实测，真实库 837 篇，只读副本）

`GET /api/papers/export.bib` 把 3 条记录导成：

    @misc{anon0000dense,
      title = {{Dense Passage Retrieval for Open-Domain Question Answering}},
    }

没有 `author`、没有 `year`，条目类型退化成 `@misc`（类型是按 venue 判的，
而缺作者的记录往往也没有 venue）。BibTeX **不编造**字段本身是对的 ——
`tests/e1/test_library_bibtex_export.py::test_没有year就不写year字段`
钉的就是这个。**要治的是「静默交付」**：

- 粘进 LaTeX ⇒ 参考文献里那三条渲染成 `[?]`
- 拖进 Zotero / EndNote ⇒ 那三条显示成 Anonymous
- 而 837 条的 .bib 是一堵墙，**用户看不出是哪 3 条**
- 发现得太晚 —— 引用已经在稿子里了

## 为什么必须在**两个**时刻说

| 时刻 | 谁在说 | 少了它会怎样 |
|---|---|---|
| 下载**之前** | 界面那行 `exportHeadText` | 用户点了导出才知道 |
| 打开文件**之后** | .bib 顶部的 `%%` 说明块 | 文件已经在编辑器里、已经粘进稿子 |

后端那两个数（说明块与响应里的 `incomplete`）**同源** ——
都由同一个 `gaps` 列表生成，不是两处各算一遍。

## 与列表里那个徽章是同一件事的两条路

列表侧已有「⚠️ 无法引用」徽章（作者/年份/摘要三者全空时出现），
但它**只活在列表这一条路**。同一个缺陷在导出这条路完全静默
⇒ 「载荷正确 ≠ 投递发生」的第 N 次。
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]      # 本文件在 tests/app/backend/ 下
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _body(r):
    return json.loads(bytes(r.body).decode()) if hasattr(r, "body") else r


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    init_db(conn)
    from app.backend import library as L
    monkeypatch.setattr(L, "db_path", lambda: db, raising=False)
    return L, conn


def _add(conn, pid, title, year=None, meta=None):
    conn.execute("INSERT OR REPLACE INTO papers (id,title,year,meta_json) "
                 "VALUES (?,?,?,?)", (pid, title, year, json.dumps(meta or {})))
    conn.commit()


class Test条目内容不变_只加说明:
    def test_缺year的条目仍然不写year字段(self, lib):
        """BibTeX 不该编造字段 —— 这条是既有守卫的意图，必须继续成立。"""
        L, conn = lib
        _add(conn, "p1", "A Paper Without A Year")
        text = _body(L.export_papers_bibtex())["content"]
        assert "year" not in text, "BibTeX 不该编造年份"

    def test_缺作者的条目仍然不写author字段(self, lib):
        L, conn = lib
        _add(conn, "p1", "A Paper Without An Author", year=2024)
        text = _body(L.export_papers_bibtex())["content"]
        assert "author" not in text, "BibTeX 不该编造作者"


class Test响应必须带计数:
    def test_响应带incomplete计数与明细(self, lib):
        L, conn = lib
        _add(conn, "good", "With Author And Year", year=2024,
             meta={"authors": ["Ada Lovelace", "Alan Turing"]})
        _add(conn, "bad", "No Metadata At All")
        r = _body(L.export_papers_bibtex())
        assert r["incomplete"] == 1, r
        assert len(r["incomplete_entries"]) == 1, r
        e = r["incomplete_entries"][0]
        assert "作者" in e["missing"] and "年份" in e["missing"], e

    def test_全都完整时incomplete为0且不带明细(self, lib):
        """负控：不该在正常库里平白报警。"""
        L, conn = lib
        _add(conn, "good", "With Author And Year", year=2024,
             meta={"authors": ["Ada Lovelace"]})
        r = _body(L.export_papers_bibtex())
        assert r["incomplete"] == 0, r
        assert not r["incomplete_entries"], r
        assert "缺作者或年份" not in r["content"], \
            "没有残条目却插了说明块 —— 那是虚报"

    def test_旧后端不返回该字段时降级为0(self, lib):
        """`incomplete` 缺失/undefined 不能变成 NaN 或报错。"""
        L, conn = lib
        _add(conn, "p1", "Something", year=2024, meta={"authors": ["A B"]})
        r = _body(L.export_papers_bibtex())
        assert int(r.get("incomplete") or 0) == 0


class Test说明块必须跟着文件走:
    def test_bib顶部有说明且逐条点名(self, lib):
        L, conn = lib
        _add(conn, "bad1", "First Incomplete Paper")
        _add(conn, "bad2", "Second Incomplete Paper")
        r = _body(L.export_papers_bibtex())
        text = r["content"]
        assert text.lstrip().startswith("%%"), "说明块不在文件顶部"
        assert "2 条缺作者或年份" in text, text[:200]
        for e in r["incomplete_entries"]:
            assert e["key"] in text, "说明里点了名 %s，但文件里搜不到" % e["key"]

    def test_说明里的key是去重之后的那个(self, lib):
        """同标题同年的两篇会拿到 `x` 与 `xa`；说明里写前者会让用户搜不到。"""
        L, conn = lib
        _add(conn, "b1", "Same Title Here")
        _add(conn, "b2", "Same Title Here")
        r = _body(L.export_papers_bibtex())
        text = r["content"]
        keys = re.findall(r"@\w+\{([^,]+),", text)
        for e in r["incomplete_entries"]:
            assert e["key"] in keys, \
                "说明里的 %r 不在真实 key 列表 %s 里" % (e["key"], keys)

    def test_说明里逐条点名的key必须互不重复(self, lib):
        """⚠ 第一版只断言「key 能在文件里找到」，于是去重那条修复**测不到**：
        两篇同名论文里，**第一篇**的 key 恰好就是去重前的 base，
        所以写错 base 时它仍然「找得到」——判据看着有牙其实没牙。

        真正被写错时的症状是：说明里**同一个 key 出现两次**，
        而文件里那两条是**不同**的条目 ⇒ 用户搜到一条、改了，
        另一条仍然是残的，而且他不知道还有一条没改。
        BibTeX 的 key 在一个文件里本来就是唯一的。"""
        L, conn = lib
        _add(conn, "b1", "Same Title Here")
        _add(conn, "b2", "Same Title Here")
        r = _body(L.export_papers_bibtex())
        named = [e["key"] for e in r["incomplete_entries"]]
        assert len(named) == 2, "两条同名残条目应被点名两次：%s" % named
        assert len(set(named)) == len(named), \
            "说明里同一个 key 点了两次：%s —— 用户无从知道是哪一条" % named
        keys = re.findall(r"@\w+\{([^,]+),", r["content"])
        assert set(named) <= set(keys), (named, keys)

    def test_说明块里逐条列出的条数不超过上限(self, lib):
        """⚠ 第一版只断言「有『另有 N 条』这句话」，于是把 `gaps[:limit]`
        改成 `gaps` **也照样绿** —— 因为那句话是另一个分支加的。
        症状是说明块把 12 条全列出来、**然后**又说「另有 4 条」，
        自相矛盾，而且说明块本身把文件撑爆。"""
        L, conn = lib
        for i in range(12):
            _add(conn, "bad%d" % i, "Incomplete Paper Number %d" % i)
        r = _body(L.export_papers_bibtex())
        # 说明块里逐条点名的行形如 `%% 缺作者、年份：key`，
        # 抬头那几行是 `%% 下面 N 条缺作者或年份（共 …）` —— 按「含冒号」区分。
        listed = re.findall(r"(?m)^%% 缺[^：\n]*：", r["content"])
        assert len(listed) == 8, \
            "说明块里逐条列出了 %d 条（上限 8）：%s" % (len(listed), listed[:12])
        assert "另有 4 条" in r["content"], r["content"][:400]

    def test_说明块是BibTeX注释不影响解析(self, lib):
        """`%%` 必须是**整行**注释 —— 粘在字段中间会让 BibTeX 报错。"""
        L, conn = lib
        _add(conn, "bad", "Incomplete")
        text = _body(L.export_papers_bibtex())["content"]
        head = text.split("@", 1)[0]
        for line in head.splitlines():
            if line.strip():
                assert line.lstrip().startswith("%%"), \
                    "说明块里有非注释行：%r" % line

    def test_条目数量与截断说明都不受影响(self, lib):
        L, conn = lib
        for i in range(5):
            _add(conn, "bad%d" % i, "Incomplete Paper %d" % i)
        r = _body(L.export_papers_bibtex())
        assert r["count"] == 5, r
        assert len(re.findall(r"@\w+\{", r["content"])) == 5, r

    def test_残条目的清单超过上限时不逐条刷屏(self, lib):
        """残了 12 条就列 8 条 + 报数 —— 说明块本身不能把文件撑爆。"""
        L, conn = lib
        for i in range(12):
            _add(conn, "bad%d" % i, "Incomplete Paper Number %d" % i)
        r = _body(L.export_papers_bibtex())
        assert r["incomplete"] == 12, r
        assert len(r["incomplete_entries"]) == 8, r
        assert "另有 4 条" in r["content"], r["content"][:400]

    def test_截断与残条目两个说明块都在(self, lib):
        """两个是独立事实，不能因为加了一个就把另一个挤掉。"""
        L, conn = lib
        for i in range(12):
            _add(conn, "bad%d" % i, "Incomplete Paper Number %d" % i)
        r = _body(L.export_papers_bibtex(cap=5))
        assert r["truncated"] is True, r
        assert r["incomplete"] == 5, r
        assert "本文件被截断" in r["content"], r["content"][:200]
        assert "缺作者或年份" in r["content"], r["content"][:400]

    def test_下载路径也带着说明(self, lib):
        """`download=1` 走的是 Response 分支，不是 JSON —— 容易漏掉。"""
        L, conn = lib
        _add(conn, "bad", "Incomplete Paper")
        resp = L.export_papers_bibtex(download=1)
        content = bytes(resp.body).decode("utf-8")
        assert "缺作者或年份" in content, content[:200]


class Test判定不许与条目实现分家:
    def test_gaps与真实条目输出逐位一致(self, lib):
        """⚠ `bibtex_entry_gaps` 是**另一份**判定（它不生成条目，只报告缺什么）。
        两份各写各的就会出现「清单说有、条目里其实有」或反过来。

        这里不抄任何逻辑，直接拿**真实 `row_to_bibtex_entry` 的输出**核对：
        说了缺作者的，条目里必须**真的没有** author 字段。
        """
        from app.backend.export import bibtex_entry_gaps, row_to_bibtex_entry
        # 三个形态：缺年份 / 两个都缺 / 什么都不缺
        rows = [
            ({"id": "a", "title": "T", "year": 2024}, ["Author, Anon"]),
            ({"id": "b", "title": "T", "year": None}, []),
            ({"id": "c", "title": "T", "year": 2024}, ["Author, Anon"]),
        ]
        for row, authors in rows:
            gaps = bibtex_entry_gaps(row, authors=authors)
            entry = row_to_bibtex_entry(row, authors=authors)
            assert ("作者" in gaps) == ("author" not in entry), \
                "gaps 报告缺作者=%s，但条目里 author 存不存在=%s：%s" % (
                    "作者" in gaps, "author" in entry, entry)
            assert ("年份" in gaps) == ("year" not in entry), \
                "gaps 报告缺年份=%s，但条目里 year 存不存在=%s：%s" % (
                    "年份" in gaps, "year" in entry, entry)

    def test_只报用户看得出来的两个字段(self, lib):
        """`venue` 缺失只让条目退化成 `@misc`，排版结果里看不出来；
        把它报进去就是虚报，会训练用户忽略这个标记。"""
        L, conn = lib
        _add(conn, "p1", "No Venue No Author No Year")
        r = _body(L.export_papers_bibtex())
        e = r["incomplete_entries"][0]
        assert "会议" not in e["missing"] and "期刊" not in e["missing"], e
        assert e["missing"] == "作者、年份", e


class Test后端契约:
    def test_下载分支与JSON分支都带同一个数(self, lib):
        """`download=1` 返回 Response，没有 JSON 字段可读 ——
        但说明块必须在，两条路要一致。"""
        L, conn = lib
        _add(conn, "bad", "Incomplete")
        r = _body(L.export_papers_bibtex())
        raw = bytes(L.export_papers_bibtex(download=1).body).decode("utf-8")
        assert ("缺作者或年份" in r["content"]) == ("缺作者或年份" in raw), \
            "两条路对「有没有残条目」的判断不一致"
