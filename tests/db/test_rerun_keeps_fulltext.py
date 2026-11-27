"""重跑不能把英文全文静默冲成摘要 —— 第二夜的库必须和第一夜一样好。

## 实测到的失效链路

`fetch_fulltexts` 原来只把**新下载**的篇目放进 `texts`（命中缓存的虽然文件
就在磁盘上，却不读）。于是：

    第 1 夜  下载 PDF → texts={A: 全文} → chunk_basis='fulltext' → 5 块英文全文
    第 2 夜  全部命中缓存 → texts={}       → chunk_basis='api'      → 1 块摘要
    第 3 夜  同上，永远停在摘要上

`_replace_chunks` 是先 `DELETE FROM chunks WHERE paper_id=?` 再插入的，
所以这是**真删除**，不是覆盖。库在第二个夜晚静默退化，而 summary 报的是
`downloaded=0, cached=1, failed=0` —— 一次错误都没有。

这与本会话早前修过的「全文回填用替换语义冲掉另一种语言」是同一族：
写路径的默认值决定了数据会不会消失，而默认值的方向错了没人会发现。

## 这道题钉的是结果，不是实现

断言只看「库里还有没有英文全文」，不看 `_replace_chunks` 怎么写的。
将来有人换个实现，只要结果不变就该照样通过。
"""
from __future__ import annotations

import json
from pathlib import Path

from db.arxiv_source import fetch_fulltexts, ingest_arxiv

_ROOT = Path(__file__).resolve().parents[2]

# 真 PDF 抽出来的文本里有这个片段（来自 tests/db/test_arxiv_fulltext.py 的样本）
_FULLTEXT_MARK = "Large language model agents trained with reinforcement"
_ABSTRACT_MARK = "SHORT ABSTRACT MARKER"


def _pdf():
    import tests.db.test_arxiv_fulltext as m
    return m._real_pdf()


def _conn(tmp_path):
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _paper(aid="2601.00001v1"):
    return {"arxiv_id": aid, "title": "A Paper On World Models",
            "abstract": (_ABSTRACT_MARK + ". ") * 30,
            "authors": ["A"], "published": "2026-01-01T00:00:00Z",
            "categories": ["cs.AI"]}


def _state(conn, pid="2601.00001v1"):
    joined = " ".join(r[0] for r in conn.execute(
        "SELECT text FROM chunks WHERE paper_id=?", (pid,)))
    raw = conn.execute("SELECT meta_json FROM papers WHERE id=?",
                       (pid,)).fetchone()
    basis = json.loads((raw[0] if raw else "") or "{}").get("chunk_basis")
    return {
        "chunk_basis": basis,
        "chunks": conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                               (pid,)).fetchone()[0],
        "有英文全文": _FULLTEXT_MARK in joined,
    }


class TestRerunKeepsFulltext:
    def test_连跑三轮全文一直在(self, tmp_path):
        """主用例：第一夜建库，第二夜重跑，全文必须还在。"""
        conn = _conn(tmp_path)
        paper = _paper()
        first, s1 = fetch_fulltexts([paper], dest_root=tmp_path,
                                   http_get=lambda u: _pdf())
        assert s1["downloaded"] == 1, s1
        ingest_arxiv(conn, [paper], fulltexts=first)
        s = _state(conn)
        assert s["chunk_basis"] == "fulltext", s
        assert s["有英文全文"], s
        n1 = s["chunks"]
        assert n1 > 1, "全文只切出 1 块，那和摘要没区别：%s" % s

        for i in (2, 3):
            texts, sN = fetch_fulltexts([paper], dest_root=tmp_path,
                                        http_get=lambda u: _pdf())
            assert sN["cached"] == 1, "第 %d 轮应该命中缓存：%s" % (i, sN)
            assert texts, "第 %d 轮 texts 为空 —— 缓存的全文被丢了" % i
            ingest_arxiv(conn, [paper], fulltexts=texts)
            s = _state(conn)
            assert s["有英文全文"], "第 %d 轮之后英文全文消失了：%s" % (i, s)
            assert s["chunk_basis"] == "fulltext", s
            assert s["chunks"] == n1, \
                "第 %d 轮块数从 %d 变成 %d —— 全文被摘要换掉了" % (i, n1, s["chunks"])

    def test_全文文件被删也不许降级(self, tmp_path):
        """第二道防线：.txt 没了也不能把已有的全文块换成摘要。

        这是**独立于缓存**的另一条降级路径：源文件被用户删掉、被清理脚本
        扫掉、或换了机器只剩 .db —— 重跑一次就把库里仅存的全文删掉。
        宁可这一轮不更新块（下次有新全文再说），也不能删。
        """
        conn = _conn(tmp_path)
        paper = _paper()
        texts, _ = fetch_fulltexts([paper], dest_root=tmp_path,
                                   http_get=lambda u: _pdf())
        ingest_arxiv(conn, [paper], fulltexts=texts)
        before = _state(conn)
        assert before["有英文全文"], before

        # 源文件没了，且这一轮也下不到（arXiv 报错 / 限流 / PDF 损坏）
        for p in tmp_path.rglob("*.txt"):
            p.unlink()
        after, s2 = fetch_fulltexts([paper], dest_root=tmp_path,
                                    http_get=lambda u: b"not a pdf")
        assert s2["failed"] == 1, s2
        assert after == {}, "下不到就不该有全文：%s" % after
        ingest_arxiv(conn, [paper], fulltexts=after)

        s = _state(conn)
        assert s["有英文全文"], "源文件一没，库里仅存的英文全文就被摘要顶掉了：%s" % s
        assert s["chunk_basis"] == "fulltext", \
            "meta 谎称 chunk_basis=fulltext 而块已经不是全文：%s" % s

    def test_有新版全文时照常更新(self, tmp_path):
        """负控：防线不能变成「一律不更新」—— 拿到新全文必须能重新切块。"""
        conn = _conn(tmp_path)
        paper = _paper()
        first, _ = fetch_fulltexts([paper], dest_root=tmp_path,
                                   http_get=lambda u: _pdf())
        ingest_arxiv(conn, [paper], fulltexts=first)
        n1 = _state(conn)["chunks"]

        # 第二轮仍然给全文（模拟重新下载成功 / force 重抽）
        conn.execute("DELETE FROM chunks WHERE paper_id=?", (paper["arxiv_id"],))
        conn.commit()
        assert _state(conn)["chunks"] == 0
        ingest_arxiv(conn, [paper], fulltexts=first)
        s = _state(conn)
        assert s["有英文全文"] and s["chunks"] == n1, s

    def test_摘要入库的论文重跑不受影响(self, tmp_path):
        """负控：本来就没有全文的论文（api basis）重跑仍应正常刷新。"""
        conn = _conn(tmp_path)
        paper = _paper()
        ingest_arxiv(conn, [paper], fulltexts={})
        s = _state(conn)
        assert s["chunk_basis"] == "api", s
        assert s["有英文全文"] is False, s
        ingest_arxiv(conn, [paper], fulltexts={})
        assert _state(conn)["chunk_basis"] == "api"


class TestNewVersionPicksUpCachedFulltext:
    """v2 的全文即使已在本地（命中缓存），也必须真的被切进块里。

    这条与「重跑保全文」是**两件事**，别混：
      · 重跑保全文 —— 别把 v1 的全文换成摘要（降级守卫管这个）
      · 本条       —— v2 到了就该用 v2 的全文，别一直抱着 v1 不放

    「缓存的全文不进 texts」的缺陷在这条上**照样有后果**，而且降级守卫
    挡不住（守卫只会「保留 v1」，不会「用 v2」）：v2 永远进不来。
    """

    def _v2(self):
        return {"arxiv_id": "2601.00001v2", "title": "A Paper On World Models v2",
                "abstract": ("V2 ABSTRACT MARKER. ") * 30,
                "authors": ["A"], "published": "2026-02-01T00:00:00Z",
                "categories": ["cs.AI"]}

    def test_新版全文已缓存时也要重切(self, tmp_path):
        from db import connect
        from db.arxiv_source import fulltext_path
        conn = connect(str(tmp_path / "p.db"))
        v1, v2 = _paper(), self._v2()

        # v1 入库
        t1, _ = fetch_fulltexts([v1], dest_root=tmp_path, http_get=lambda u: _pdf())
        ingest_arxiv(conn, [v1], fulltexts=t1)
        assert _state(conn, "2601.00001v1")["有英文全文"]

        # v2 的 PDF 已经在本地（被预置成缓存），且它与 v1 落在不同文件名
        d2 = fulltext_path("2601.00001v2", tmp_path)
        d2.parent.mkdir(parents=True, exist_ok=True)
        d2.write_text("V2 FULLTEXT BODY. " * 500, encoding="utf-8")

        texts, s2 = fetch_fulltexts([v2], dest_root=tmp_path,
                                    http_get=lambda u: _pdf())
        assert s2["cached"] == 1, s2
        assert texts, "v2 命中缓存却没进 texts —— 它的全文会被忽略"

        ingest_arxiv(conn, [v2], fulltexts=texts)
        # 库里仍然只有 v1 那一行（pid 复用），块应当已经是 v2 的内容
        joined = " ".join(r[0] for r in conn.execute(
            "SELECT text FROM chunks WHERE paper_id='2601.00001v1'"))
        assert "V2 FULLTEXT BODY" in joined, \
            "v2 的全文没进块 —— 索引一直停在 v1"
