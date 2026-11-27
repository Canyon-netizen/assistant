"""正文块按 seq 拼接，参考文献名称使用共享判据。"""
from contextlib import closing

import pytest

from db import connect
from reading.fulltext import FulltextError, text_from_chunks


@pytest.fixture
def chunks_db(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    with closing(connect(str(tmp_path / "papers.db"))) as conn:
        conn.execute("INSERT INTO papers(id,title) VALUES ('paper','Title')")
        yield conn


def test_order_and_reference_sections(chunks_db):
    chunks_db.executemany("INSERT INTO chunks(paper_id,seq,section,text) VALUES ('paper',?,?,?)", [
        (4, "参考文献", "中文引用"), (2, "9. References", "English references"),
        (3, "Reference Architecture", " 实际正文二 "), (0, "Introduction", "实际正文一"),
        (5, "Bibliography", "More references"), (1, None, " \n ")])
    assert text_from_chunks(chunks_db, "paper") == ("实际正文一\n\n实际正文二", "chunks")


@pytest.mark.parametrize("rows", [[], [(0, "References", "Only refs")], [(0, None, " \n")]])
def test_empty_or_only_references(chunks_db, rows):
    chunks_db.executemany("INSERT INTO chunks(paper_id,seq,section,text) VALUES ('paper',?,?,?)", rows)
    with pytest.raises(FulltextError, match="库里没有这篇的正文块"):
        text_from_chunks(chunks_db, "paper")
