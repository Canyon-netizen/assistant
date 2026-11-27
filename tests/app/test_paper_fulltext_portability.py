r"""全文路径可移植性 + 小节列表↔过滤闭环。

这两条都是 2026-10-02 在**真实用户库**（837 篇 / 51958 块）上实测挖出来的，
不是设想的边界情况。

## 缺陷 1：全文只读仓库外的绝对路径

`meta_json` 同时存两个键，指向**同一份内容**（实测 md5 相同）：

    dpr_txt   = /Users/zhourui/code/daily-paper-reader/docs/papers/2026/07/27/
                2607.17560v1-reinforcement-learning-....txt     ← 另一个项目
    local_txt = /Users/zhourui/code/assistant/memory_store/papers/
                2607.17560v1.txt                               ← 应用自带副本

实测 834/834 篇两个键都在、两个文件都在、内容一致，
而 `library._dpr_txt()` **只读 `dpr_txt`**。后果：应用自己的那份副本
形同摆设——删掉那个兄弟项目、换台机器、或者装成 .app（`data_root()` 变成
`~/Library/Application Support/ResearchAssistant/`），**834 篇英文全文在界面上
一起消失**，而磁盘上明明有一模一样的文件。

所以判据不是「文件存不存在」，而是**「读的时候有没有先看应用自己那份」**。

## 缺陷 2：小节列表与 `?section=` 过滤用了两个真相源

- 列表来自 `_sections_of()` → 读 `chunks.section`（英文正文的真结构，94~814 个）
- 过滤来自 `_section_slice()` → 在 .txt 里找 markdown `^#{1,6} 小节名`

而抽取出来的 .txt 里**只有 3 个 `##` 标题，全在文件末尾**（中文摘要卡的
TL;DR / 研究背景与动机 / 方法），英文正文 900+ 行一个标题都没有。
于是界面上列出 94 个小节，用户点 `Abstract` → `section_missing=true`、`chars=0`。
只有当摘要卡恰好也叫 `## Abstract` 时才碰巧命中。

`test_paper_sections.py` 的 docstring 早就写着要锁住
「列出来的小节必须查得到」这条闭环，但那组用例造的是「.txt 里有真 markdown
标题」的库 —— 恰好是**唯一能通过**的那种形态，于是这条闭环从来没被真正测过。
"""
import json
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


# ⚠ 2026-10-03：把「全文」夹具补到真实长度，**断言一个字没动**。
#
# 本文件全部用例都在钉「路径可移植性」与「小节列表↔过滤闭环」，
# 而夹具写的 .txt 只有 20~40 字符。2026-10-02 加的 `_txt_is_stub`
# （< 2000 字符判成抓取残骸）于是把它们全判成残骸 ⇒ `get_fulltext` 走
# chunks 重建分支 ⇒ **路径解析那段代码一次都没被执行**，
# 而失败的样子像「全文功能坏了」。
#
# 真实论文的 txt 从来没有那么短（真库实测最短的一篇完整论文也上万字符，
# 残骸实测 208 字节，两���差两个数量级）。⇒ 夹具补长，判据只增不减。
_FILLER = ("深度神经网络在长序列建模上的表现说明注意力机制必须分层，"
           "而残差通路让梯度能穿过十几层不被吞掉。") * 30


def _pad(text):
    """在正文**末尾**补一段普通段落，把文件撑到真实长度。

    刻意不补 `##` 标题：小节过滤那几条用例靠「整篇只有末尾 3 个标题」
    这个真实形态成立，补标题会让它们变成另一种形态（测不到原本的东西）。
    """
    return text.rstrip("\n") + "\n\n" + _FILLER + "\n"


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """小库 + 一个受控的 <data_root>/papers/ 目录。"""
    db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(str(db))
    # 与 `library._connect` 保持一致：生产侧开了 row_factory，
    # `_meta_of` 要 `row["meta_json"]`。不开的话这条夹具比真实连接**更弱**，
    # 会在「row.keys()」这种地方先炸，测不到真正想测的东西。
    conn.row_factory = sqlite3.Row
    init_db(conn)

    def add(pid, sections, texts=None):
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                     "VALUES (?,?,?)", (pid, "论文 " + pid, "{}"))
        for seq, sec in enumerate(sections):
            body = (texts or {}).get(sec, "这是 %s 小节的英文正文。" % sec) * 4
            cur = conn.execute(
                "INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                "VALUES (?,?,?,?,?)", (pid, seq, sec, body, len(body) // 4))
            conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                         "VALUES (?,?,?)", (body, cur.lastrowid, pid))
        conn.commit()

    from app.backend import library as L
    monkeypatch.setattr(L, "db_path", lambda: db, raising=False)
    return L, conn, add


def _jina_markdown(bodies):
    """复刻真实的抽取产物：Jina Reader 头 + 无标题的英文正文 + 末尾中文卡。

    真实文件（2607.17560v1.txt）就是这个样子：全文只有 3 个 `##`，
    且都在最后 160 行，前面 1200 多行英文正文一个标题都没有。
    """
    head = ("Title: Some Paper\nURL Source: https://arxiv.org/abs/2607.00000\n"
            "Published Time: 2026-07-20\nMarkdown Content:\n")
    out = [head]
    for b in bodies:
        out.append(b + "\n")
    out.append("\n## TL;DR\n\n中文摘要。\n\n## 研究背景与动机\n\n中文动机。\n")
    return "\n".join(out)


def _put_txt(conn, pid, tmp_path, text):
    """把全文落到磁盘，**两个键都写**（local_txt 与 dpr_txt 指向同一文件）。

    ⚠ 两个键都必须写，否则这组用例会**假绿**：旧实现只读 `dpr_txt`，
      只写 `local_txt` 的话旧代码读不到路径 → 掉进 `_fulltext_from_chunks`
      → 而那条路径本来就按 `chunks.section` 过滤，于是「点得动」，
      压根没测到出问题的 `.txt` 分支。
      真实库里 834 篇两个键都在、指向内容相同的两个副本。
    """
    f = tmp_path / "papers" / ("%s.txt" % pid)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(_pad(text), encoding="utf-8")
    conn.execute("UPDATE papers SET meta_json=? WHERE id=?", (json.dumps({
        "local_txt": str(f), "dpr_txt": str(f),
    }), pid))
    conn.commit()
    return f


# ── 缺陷 1：全文路径必须先看应用自带的本地副本 ────────────────────────

class TestFulltextPathPrefersLocalCopy:
    def test_仓库外副本没了仍能读到全文(self, lib, tmp_path):
        """dpr_txt 指向的文件不存在、local_txt 在 → 仍必须返回全文。

        旧实现只读 dpr_txt，这里会 404「这篇论文没有全文」。
        """
        L, conn, add = lib
        add("p1", ["1 Method"])

        local = tmp_path / "papers" / "p1.txt"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(_pad("英文正文第一段。\n\n## 2 Results\n\n结果正文。\n"),
                         encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'", (json.dumps({
            "dpr_txt": "/nonexistent/other-project/docs/papers/p1-slug.txt",
            "local_txt": str(local),
        }),))
        conn.commit()

        got = _body(L.get_fulltext("p1"))
        assert got.get("status") == "ok", got
        assert "英文正文第一段" in (got.get("text") or ""), got
        assert got.get("source") == "dpr_txt", got

    def test_两个副本都在时用本地的那个(self, lib, tmp_path):
        """都在时必须选 local_txt —— 不能让界面依赖仓库外的目录。"""
        L, conn, add = lib
        add("p1", ["1 Method"])

        local = tmp_path / "papers" / "p1.txt"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(_pad("来自应用自带的副本。\n"), encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text(_pad("来自另一个项目。\n"), encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'", (json.dumps({
            "dpr_txt": str(outside), "local_txt": str(local),
        }),))
        conn.commit()

        got = _body(L.get_fulltext("p1"))
        assert "来自应用自带的副本" in (got.get("text") or ""), got
        assert str(local) == got.get("source_path"), got

    def test_绝对路径失效时按文件名回到数据目录找(self, lib, tmp_path):
        """换机 / 换用户后 meta 里的绝对路径必然失效，但文件就在 <data_root>/papers。

        实测库里 834 条 local_txt 全是 `/Users/zhourui/code/assistant/...` 绝对路径。
        """
        L, conn, add = lib
        add("p1", ["1 Method"])

        moved = tmp_path / "papers" / "2607.17560v1.txt"
        moved.parent.mkdir(parents=True, exist_ok=True)
        moved.write_text(_pad("搬过家的英文正文。\n"), encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'", (json.dumps({
            "local_txt": "/Users/somebody-else/elsewhere/2607.17560v1.txt",
        }),))
        conn.commit()

        got = _body(L.get_fulltext("p1"))
        assert got.get("status") == "ok", got
        assert "搬过家的英文正文" in (got.get("text") or ""), got

    def test_两个键都失效时如实说没有全文(self, lib):
        """别为了「看起来能用」而回退到 chunks 之外的东西——也不许假装成功。"""
        L, conn, add = lib
        add("p1", ["1 Method"])
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'", (json.dumps({
            "dpr_txt": "/nope/a.txt", "local_txt": "/nope/b.txt",
        }),))
        conn.commit()
        # chunks 里有正文，所以仍然能重建全文——这是既有降级，不是缺陷。
        got = _body(L.get_fulltext("p1"))
        assert got.get("status") == "ok"
        assert got.get("source") == "chunks", got

    def test_只有仓库外路径的老库仍然能用(self, lib, tmp_path):
        """向后兼容：只写了 dpr_txt 的老记录不能被打回（既有测试也钉这条）。"""
        L, conn, add = lib
        add("p1", ["1 Method"])
        txt = tmp_path / "legacy.txt"
        txt.write_text(_pad("老库的全文。\n"), encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                     (json.dumps({"dpr_txt": str(txt)}),))
        conn.commit()
        got = _body(L.get_fulltext("p1"))
        assert "老库的全文" in (got.get("text") or ""), got

    def test_列表徽标与全文用的是同一个口径(self, lib, tmp_path):
        """`有全文` 徽标和「看全文」按钮必须同时可用，不能一个有一个没有。"""
        L, conn, add = lib
        add("p1", ["1 Method"])
        local = tmp_path / "papers" / "p1.txt"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(_pad("正文。\n"), encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                     (json.dumps({"local_txt": str(local),
                                  "dpr_txt": "/nope/gone.txt"}),))
        conn.commit()
        cols = L._columns(conn, "papers")
        row = conn.execute("SELECT id, meta_json FROM papers WHERE id='p1'").fetchone()
        meta = L._meta_of(row, cols)
        assert L._has_fulltext(meta) is True
        assert _body(L.get_fulltext("p1")).get("status") == "ok"


# ── 缺陷 2：列出来的小节必须点得动 ───────────────────────────────────

class TestSectionRoundTrip:
    def test_列表里每个小节都点得动(self, lib, tmp_path):
        """核心闭环：sections 里出现的每个名字，`?section=` 必须拿到正文。

        真实库实测：2607.17560v1 列出 94 个小节（含 Abstract），
        旧实现点 Abstract → section_missing=true、chars=0。
        """
        L, conn, add = lib
        sections = ["Abstract", "1 Introduction", "2 Method", "3 Results"]
        add("p1", sections)
        _put_txt(conn, "p1", tmp_path, _jina_markdown(["ABSTRACT BODY LINE."]))

        full = _body(L.get_fulltext("p1"))
        assert full["source"] == "dpr_txt", "这组用例没走到 .txt 分支，等于没测"
        assert full["sections"] == sections, full["sections"]
        for want in sections:
            got = _body(L.get_fulltext("p1", section=want))
            assert got.get("section_missing") is False, \
                "小节 %r 被列出来了却点不开：%r" % (want, got)
            assert (got.get("chars") or 0) > 0, \
                "小节 %r 返回了空内容：%r" % (want, got)

    def test_小节内容取自英文正文而不是中文卡(self, lib, tmp_path):
        """过滤出来的必须是这一节的**英文正文**，不能是末尾中文摘要卡里那一行。"""
        L, conn, add = lib
        add("p1", ["2 Method"], {"2 Method": "THE ENGLISH METHOD PARAGRAPH."})
        _put_txt(conn, "p1", tmp_path, _jina_markdown(["SOME INTRO."]))

        got = _body(L.get_fulltext("p1", section="2 Method"))
        assert got.get("section_missing") is False, got
        assert "THE ENGLISH METHOD PARAGRAPH" in (got.get("text") or ""), got
        assert "中文摘要" not in (got.get("text") or ""), got

    def test_小节名带页码尾巴仍然命中(self, lib, tmp_path):
        """列表里的名字带页码尾巴（实测有 46 种 / 153 块），别因为不完全相等就判缺失。"""
        L, conn, add = lib
        add("p1", ["4 Discussion 506"], {"4 Discussion 506": "DISCUSSION BODY."})
        _put_txt(conn, "p1", tmp_path, _jina_markdown(["X"]))
        got = _body(L.get_fulltext("p1", section="4 Discussion 506"))
        assert got.get("section_missing") is False, got
        assert "DISCUSSION BODY" in (got.get("text") or ""), got

    def test_真不存在的小节仍然如实报缺失(self, lib, tmp_path):
        """负控：不能为了「点得动」把缺失也变成命中。"""
        L, conn, add = lib
        add("p1", ["2 Method"])
        _put_txt(conn, "p1", tmp_path, _jina_markdown(["X"]))
        got = _body(L.get_fulltext("p1", section="ZZZ 根本不存在"))
        assert got.get("section_missing") is True, got
        assert (got.get("chars") or 0) == 0, got

    def test_chunks没有小节名时仍走markdown兜底(self, lib, tmp_path):
        """旧库（chunks.section 全空）不能被打回：markdown 标题仍要能切。"""
        L, conn, add = lib
        add("p1", ["", ""])          # section 全空 → _sections_of 返回 []
        _put_txt(conn, "p1", tmp_path, "## 2 Results\n\n结果正文。\n")
        got = _body(L.get_fulltext("p1", section="2 Results"))
        assert got.get("section_missing") is False, got
        assert "结果正文" in (got.get("text") or ""), got

    def test_两条全文路径的过滤行为一致(self, lib, tmp_path):
        """chunks 重建路径与 .txt 路径对同一个 section 名必须给出同样的结果。"""
        L, conn, add = lib
        add("p1", ["2 Method"], {"2 Method": "SHARED METHOD BODY."})

        from_chunks = _body(L.get_fulltext("p1", section="2 Method"))
        assert from_chunks["source"] == "chunks", from_chunks
        assert "SHARED METHOD BODY" in from_chunks["text"]

        _put_txt(conn, "p1", tmp_path, _jina_markdown(["OTHER."]))
        from_txt = _body(L.get_fulltext("p1", section="2 Method"))
        assert from_txt["source"] == "dpr_txt", from_txt
        assert "SHARED METHOD BODY" in from_txt["text"]
