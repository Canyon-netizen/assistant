#!/usr/bin/env python3
# tests/indexer/test_match_label_honesty.py
#
# 被测对象：`_matched_exactly` 在**查询失败**时返回什么。
#
# 2026-10-02 实测抓到：它唯一的用途是给命中打 exact/relaxed 标签
# （indexer/search.py 里 `r["match"] = "exact" if self._matched_exactly(...)`），
# 而查询失败时 `except Exception: return True` —— 宣称「精确命中」。
#
# 实测（库能打开但没有 chunks_fts 表，查询必然抛错）：
#     _matched_exactly("retrieval", 1) -> True      ← 谎报
#
# 而这条 chunk 是靠**放宽**规则才被召回的。方向是反的：
# 判不出精确就标 relaxed，用户多看一眼；标 exact，用户以为这是精确命中的。
"""命中标签的诚实性：判不出来的时候不许说「精确」。"""

import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def db_without_fts(tmp_path):
    """库能打开，但**没有 chunks_fts 表** → 所有 FTS 查询必然抛错。

    用「表不存在」而不是「库文件不存在」是有意的：
    后者会让 `sqlite3.connect` 就抛错，走不到 except 分支，测不到目标行为。
    """
    p = tmp_path / "no_fts.db"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE papers (id TEXT)")
    conn.commit()
    conn.close()
    return str(p)


@pytest.fixture
def retriever(db_without_fts):
    from indexer.search import PaperRetriever
    return PaperRetriever(db_path=db_without_fts)


class TestQueryFailureIsNotExact:
    def test_查询失败不许说精确命中(self, retriever):
        got = retriever._matched_exactly("retrieval", 1)
        assert got is False, (
            "查询失败却宣称精确命中 —— 这是谎报，用户会以为这条是精确召回的")

    def test_失败要留下痕迹(self, retriever):
        """静默改判成 relaxed 也只是把谎话换了个方向，必须能排查。"""
        retriever._matched_exactly("retrieval", 1)
        assert retriever._fts_error, "FTS 查询失败了却什么都没留下"
        assert "chunks_fts" in retriever._fts_error

    def test_空查询早返回不受影响(self, retriever):
        """查询式本来就空时，判不出精确也不该把所有 chunk 标成 relaxed。

        这里返回 True 的原意是「别标成放宽」——没有查询就没有精确与否。
        """
        assert retriever._matched_exactly("", 1) is True

    def test_库打不开时仍然抛异常(self):
        """sqlite3.connect 故意留在 try 外面：这是基础设施故障，要往上抛。

        吞掉它会让上层把「库坏了」当成「库里没这条」，静默给出空结果。
        """
        from indexer.search import PaperRetriever
        r = PaperRetriever(db_path="/nonexistent_dir_xyz/nope.db")
        with pytest.raises(sqlite3.Error):
            r._matched_exactly("retrieval", 1)

    def test_新实例没有残留的错误痕迹(self, db_without_fts):
        from indexer.search import PaperRetriever
        r = PaperRetriever(db_path=db_without_fts)
        assert r._fts_error == "", "构造函数没初始化 _fts_error"


class TestStillWorksNormally:
    def test_真的精确命中仍然返回True(self, tmp_path):
        """正向：别把「判不出来」和「判出来了」混为一谈。

        造一个真的有 chunks_fts 表的库，塞一条 chunk，精确短语能命中。
        """
        p = tmp_path / "with_fts.db"
        conn = sqlite3.connect(str(p))
        conn.executescript(
            "CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_id, text);"
            "CREATE TABLE chunks (id INTEGER, paper_id TEXT, text TEXT);")
        conn.execute("INSERT INTO chunks VALUES (7, 'p1', 'dense retrieval re-ranking')")
        conn.execute("INSERT INTO chunks_fts VALUES (7, 'dense retrieval re-ranking')")
        conn.commit()
        conn.close()

        from indexer.search import PaperRetriever
        r = PaperRetriever(db_path=str(p))
        assert r._matched_exactly("dense retrieval re-ranking", 7) is True
        assert r._fts_error == ""

    def test_真的没命中返回False(self, tmp_path):
        p = tmp_path / "with_fts2.db"
        conn = sqlite3.connect(str(p))
        conn.executescript(
            "CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_id, text);")
        conn.execute("INSERT INTO chunks_fts VALUES (7, 'dense retrieval re-ranking')")
        conn.commit()
        conn.close()

        from indexer.search import PaperRetriever
        r = PaperRetriever(db_path=str(p))
        assert r._matched_exactly("quantum chromodynamics", 7) is False
        assert r._fts_error == ""
