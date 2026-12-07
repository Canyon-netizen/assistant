"""`local_txt` 不能被写成全文正文 —— 这是数据损坏，不是风格问题。

## 怎么发现的

`db/arxiv_source.py` 的 `ingest_arxiv()` 原来长这样：

    meta_json = _meta_json_for(paper, pid, basis, existing_meta,
                               fulltexts.get(base))
                               ^^^^^^^^^^^^^^^^^^ 第 5 个位置参数

而 `_meta_json_for` 的签名是：

    def _meta_json_for(paper, pid, basis, existing_meta=None,
                       fulltext_path: Optional[str] = None)

第 5 个参数叫 `fulltext_path`，进去就 `meta["local_txt"] = fulltext_path`。
可传进去的 `fulltexts` 是什么？看它自己的 docstring：

    fulltexts: {基 id: 全文文本}；给了就用全文切 chunk

**是正文**。`fetch_fulltexts()` 把每篇 PDF 抽成文本塞进这个 dict 就把路径丢了
（`texts[base] = Path(r["path"]).read_text(...)`），所以 `ingest_arxiv` 手上
压根没有路径。于是整篇英文原文被写进了 `local_txt`。

## 后果

`local_txt` 是**全文文件路径**字段，`db/dpr_source.py` 写它、
`app/backend/library.py::_dpr_txt()` 读它。写成正文之后：

- `os.path.isfile(<一整篇论文>)` 恒为 False → 全文视图 404
- `Path(<一整篇论文>).read_text()` → OSError（文件名过长）
- 更糟的是这段正文里**可能有换行**，而文件名里不能有换行

## 为什么"还没炸"

现有 837 篇的 `local_txt` 全部来自 `dpr_source`（DPR 导入路径），不是
`ingest_arxiv`；而 arXiv 拉取**一次都还没跑过**（库里 `pulled_via` 无
`arxiv_api`）。所以这条是**引信已装、还没点**——而
`python3 scripts/papers/arxiv_pull.py --max-fulltext 2` 就是点火的那一步。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from db.arxiv_source import _meta_json_for, base_arxiv_id, ingest_arxiv

_ROOT = Path(__file__).resolve().parents[2]
_ABSTRACT = ("This paper studies reinforcement learning for large language "
             "model agents. " * 3)
# 真实全文的形态：多段、带换行、很长
_BODY = ("Title: Some Paper\nMarkdown Content:\n\n"
         "Abstract\nReinforcement learning provides a general framework.\n\n"
         "1 Introduction\nRecent advances have transformed the field.\n\n"
         "2 Method\nWe propose a world model that is trained on\n"
         "video data and rolled out in imagination.\n")


def _conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _paper(aid="2305.16291v2"):
    return {
        "arxiv_id": aid,
        "title": "Voyager",
        "abstract": _ABSTRACT,
        "authors": ["Alice Zhang"],
        "published": "2023-05-28T17:59:01Z",
        "categories": ["cs.AI"],
    }


def _meta(conn, pid="2305.16291v1"):
    """取那一行的 meta_json。pid 不存在就取第一行 —— 新论文的主键是
    **带版本**的 arxiv_id（`db/arxiv_source.paper_id_of`），不是基 id。"""
    raw = conn.execute("SELECT meta_json FROM papers WHERE id=?",
                       (pid,)).fetchone()
    if raw is None:
        raw = conn.execute("SELECT meta_json FROM papers LIMIT 1").fetchone()
    return json.loads((raw[0] if raw else "") or "{}")


class TestLocalTxtIsAPathNotABody:
    def test_带全文入库时local_txt不能是正文(self, tmp_path):
        """核心：给了 fulltexts 之后，local_txt 里不能出现论文正文。"""
        conn = _conn(tmp_path)
        base = base_arxiv_id("2305.16291v2")
        ingest_arxiv(conn, [_paper()], fulltexts={base: _BODY})

        meta = _meta(conn)
        lt = meta.get("local_txt")
        assert lt is None or "\n" not in str(lt), \
            "local_txt 里出现了换行 —— 那是正文不是路径：%r" % (str(lt)[:120],)
        assert not str(lt or "").startswith("Title:"), \
            "local_txt 被写成了整篇正文：%r" % (str(lt)[:120],)

    def test_local_txt必须是合法路径(self, tmp_path):
        """写成正文之后 os.path.isfile 恒为 False，全文视图直接 404。"""
        conn = _conn(tmp_path)
        base = base_arxiv_id("2305.16291v2")
        ingest_arxiv(conn, [_paper()], fulltexts={base: _BODY})

        lt = str(_meta(conn).get("local_txt") or "")
        if lt:
            # 不要求文件真存在（arXiv 路径确实没记录落盘位置），
            # 但必须短、且不含控制字符 —— 否则它不是路径
            from db.arxiv_source import _MAX_PATH_CHARS
            assert len(lt) <= _MAX_PATH_CHARS, \
                "local_txt 长度 %d，超过 PATH_MAX，像正文" % len(lt)
            assert "\n" not in lt and "\t" not in lt

    def test_全文仍然真的被用来切块(self, tmp_path):
        """负控：修好之后不能把全文一起丢了 —— 全文切块是这条链路的正事。"""
        conn = _conn(tmp_path)
        base = base_arxiv_id("2305.16291v2")
        stats = ingest_arxiv(conn, [_paper()], fulltexts={base: _BODY})

        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        assert n_chunks > 0, "全文没被切块"
        assert stats["chunks"] == n_chunks
        joined = " ".join(r[0] for r in conn.execute("SELECT text FROM chunks"))
        assert "Reinforcement learning provides" in joined, \
            "块里没有全文内容，说明全文没进切块"

    def test_不给全文时local_txt保持缺省(self, tmp_path):
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()])
        assert "local_txt" not in _meta(conn)

    def test_参数已经被删掉(self, tmp_path):
        """结构守卫：`_meta_json_for` 不得再有 `fulltext_path` 参数。

        这是这道题真正的防线。加「像不像路径」的守卫**不够** ——
        实测过：把 `fulltexts.get(base)` 原样传回那个位置，守卫会把它默默
        丢掉，行为上完全一样，于是全部测试照样全绿。门还开着。
        删掉参数，这条路在语法上就不存在。
        """
        import inspect

        from db.arxiv_source import _meta_json_for
        params = list(inspect.signature(_meta_json_for).parameters)
        assert params == ["paper", "pid", "basis", "existing_meta"], params

    def test_多传一个参数会直接TypeError(self, tmp_path):
        """负控：确认参数真的没了，不是「还能传但会被忽略」。"""
        with pytest.raises(TypeError):
            _meta_json_for(_paper(), "2305.16291v1", "fulltext", None, _BODY)

    def test_调用点没有把全文传进去(self, tmp_path):
        """源码级守卫：调用点那行不许再出现 `fulltexts.get(` 作为参数。

        为什么需要源码级断言：函数层已经把门堵死了，但调用点那行代码
        仍然可能被人「顺手」改回去，而那时唯一的症状是行为不变 ——
        没有测试会红。留一行断言比留一条注释可靠。
        """
        import inspect

        import db.arxiv_source as src
        body = inspect.getsource(src.ingest_arxiv)
        call_lines = [ln for ln in body.splitlines()
                      if "_meta_json_for(" in ln and "def " not in ln]
        assert call_lines, "没找到 _meta_json_for 的调用点"
        for ln in call_lines:
            assert "fulltexts.get" not in ln, \
                "调用点又把全文正文当路径传回去了：%s" % ln.strip()
            assert "fulltext_path" not in ln, \
                "调用点引用了已删除的 fulltext_path：%s" % ln.strip()
