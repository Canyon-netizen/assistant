"""只用 tmp_path 建库，显式同步两张 FTS 索引。"""
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from db import connect
from db.fts_shape import fts_insert_chunk
from db.indexer.paper_schema import upsert_paper_meta_fts
from indexer.search import PaperRetriever, _ARXIV_ID_RE
from mcp_server.server import Service
from mcp_server.state import connect_state


@pytest.fixture
def library(tmp_path):
    """四篇论文有新有旧，作者插入顺序故意与署名顺序相反。"""
    papers_db, state_db = tmp_path / "papers.db", tmp_path / "assistant_state.db"
    # 现有 _ARXIV_ID_RE 只认裸编号；用真实形状保证走版本分组，而非按 chunk 独立处理。
    # 带 arxiv: 前缀的资源另有 SDK 回归测试，不在这里假定正则支持前缀。
    ids = [f"2610.{number:05d}v1" for number in range(1, 5)]
    now = datetime.now(timezone.utc)
    with closing(connect(str(papers_db))) as conn:
        for index, paper_id in enumerate(ids):
            assert _ARXIV_ID_RE.match(paper_id), "夹具必须走 arXiv 分组路径"
            age = 90 if index == 2 else index + 1
            title = f"gamma research {index}"
            abstract = f"gamma alpha abstract {index} " + "study " * 50
            conn.execute(
                "INSERT INTO papers (id,title,abstract,year,added_at,meta_json) VALUES (?,?,?,?,?,?)",
                (paper_id, title, abstract, 2026, (now - timedelta(days=age)).isoformat(),
                 '{"doi":"10.1000/demo"}'))
            assert upsert_paper_meta_fts(conn, paper_id, title, abstract)
            for seq in range(3):
                text = f"gamma alpha beta research methods {index} {seq} " + "evidence " * 50
                row = conn.execute(
                    "INSERT INTO chunks (paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
                    (paper_id, seq, text, f"{seq + 1} Method", len(text) // 4))
                fts_insert_chunk(conn, row.lastrowid, text, paper_id)
        for name, position in (("Second Author", 2), ("First Author", 1)):
            row = conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
            conn.execute("INSERT INTO paper_authors VALUES (?,?,?)", (ids[0], row.lastrowid, position))
        conn.commit()
    return {"papers_db": papers_db, "state_db": state_db, "ids": ids}


@pytest.fixture
def dbs(library):
    """纯函数测试用的连接；全部有明确关闭边界。"""
    with closing(connect(str(library["papers_db"]), ensure_schema=False)) as conn:
        with closing(connect_state(library["state_db"])) as state_conn:
            yield conn, state_conn, PaperRetriever(db_path=str(library["papers_db"]))


@pytest.fixture
def service(library):
    """服务关闭向量腿，不读取默认路径。"""
    return Service(library["papers_db"], library["state_db"], use_vector=False)
