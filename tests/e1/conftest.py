"""为使用替身检索器的端到端测试准备可打开的论文库。"""

from contextlib import closing

import pytest

from db import connect


@pytest.fixture
def paper_database_for_retrieval(monkeypatch, tmp_path):
    database = tmp_path / "papers.db"
    with closing(connect(str(database))):
        pass
    monkeypatch.setenv("PAPERS_DB", str(database))
