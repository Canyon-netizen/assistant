"""冻结 Atom 页、限速翻页与临时库池记录。"""
import copy
import json
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from db import connect
from db.arxiv_source import ARXIV_MIN_INTERVAL, base_arxiv_id, ingest_arxiv
from recommend import pool
from recommend.state import get_pool, open_state, save_pool
from skills.research.arxiv_search import NS


SAMPLE = Path(__file__).with_name("samples") / "atom_sample.xml"
DAY = date(2026, 8, 17)
CATEGORIES = ["cs.LG", "cs.AI", "cs.LG"]
TOTAL_TAG = "{http://a9.com/-/spec/opensearch/1.1/}totalResults"


def _atom_page(indices, total) -> bytes:
    root = ET.fromstring(SAMPLE.read_bytes())
    entries = root.findall("atom:entry", NS)
    for entry in entries:
        root.remove(entry)
    root.find(TOTAL_TAG).text = str(total)
    for index in indices:
        root.append(copy.deepcopy(entries[index]))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class _Pages:
    def __init__(self, pages, clock):
        self.pages = pages
        self.clock = clock
        self.calls = []
        self.times = []
        self.attempts = {}

    def get(self, url):
        params = parse_qs(urlsplit(url).query)
        self.calls.append(params)
        self.times.append(self.clock.now)
        start = int(params["start"][0])
        attempt = self.attempts.get(start, 0)
        self.attempts[start] = attempt + 1
        responses = self.pages[start]
        self.clock.now += 0.5  # 传输时间也计入相邻请求的 3 秒间隔。
        return responses[min(attempt, len(responses) - 1)]


class _Forbidden:
    def get(self, *args, **kwargs):
        raise AssertionError("命中缓存后不应再抓取或入库")


def test_categories_and_day_query():
    assert pool.categories_key(CATEGORIES) == "cs.AI,cs.LG"
    assert pool.pool_query(DAY, CATEGORIES) == (
        "(cat:cs.AI OR cat:cs.LG) AND submittedDate:[202608170000 TO 202608172359]")
    with pytest.raises(pool.PoolError):
        pool.pool_query(DAY, [])


def test_parse_real_sample_preserves_original_total():
    entries, total = pool.parse_feed(SAMPLE.read_bytes())
    assert total == 468
    assert [paper["arxiv_id"] for paper in entries] == [
        "2608.15975v1", "2608.15976v1", "2608.15979v1"]
    assert entries[0]["authors"] == ["Ravi Satya Durga Prasad Yenugula"]
    assert "cs.AI" in entries[0]["categories"]


@pytest.mark.parametrize("raw", [b"not xml", b"<html/>",
                                  b'<feed xmlns="http://www.w3.org/2005/Atom"/>'])
def test_invalid_feed_is_reported(raw):
    with pytest.raises(pool.PoolError):
        pool.parse_feed(raw)


def test_invalid_total_and_incomplete_entry_are_reported():
    root = ET.fromstring(_atom_page([0], 1))
    root.find(TOTAL_TAG).text = "-1"
    with pytest.raises(pool.PoolError):
        pool.parse_feed(ET.tostring(root))
    root.find(TOTAL_TAG).text = "1"
    entry = root.find("atom:entry", NS)
    entry.remove(entry.find("atom:title", NS))
    with pytest.raises(pool.PoolError):
        pool.parse_feed(ET.tostring(root))


def test_atom_pages_require_full_pool(tmp_path):
    incomplete = tmp_path / "incomplete.xml"
    incomplete.write_bytes(SAMPLE.read_bytes())
    with pytest.raises(pool.PoolError, match="缺少 465 篇"):
        pool.parse_atom_pages([incomplete])
    complete = tmp_path / "complete.xml"
    complete.write_bytes(_atom_page([0, 1, 2], 3))
    assert len(pool.parse_atom_pages([complete])) == 3
    with pytest.raises(pool.PoolError, match="没有提供 Atom 页"):
        pool.parse_atom_pages([])


def test_atom_pages_deduplicate_base_ids_and_preserve_order(tmp_path):
    first = tmp_path / "first.xml"
    second = tmp_path / "second.xml"
    first.write_bytes(_atom_page([1, 0], 3))
    second.write_bytes(_atom_page([0, 2], 3).replace(b"15975v1", b"15975v2"))
    papers = pool.parse_atom_pages([first, second])
    assert [paper["arxiv_id"] for paper in papers] == [
        "2608.15976v1", "2608.15975v1", "2608.15979v1"]
    second.write_bytes(_atom_page([2], 4))
    with pytest.raises(pool.PoolError, match="totalResults 不一致"):
        pool.parse_atom_pages([first, second])


def test_fetch_pages_parameters_and_rate_limit():
    clock = _Clock()
    server = _Pages({0: [_atom_page([0, 1], 3)], 2: [_atom_page([2], 3)]}, clock)
    papers = pool.fetch_pool(DAY, CATEGORIES, page_size=2, http_get=server.get,
                             sleep=clock.sleep, clock=clock.clock)
    assert [paper["arxiv_id"] for paper in papers] == [
        "2608.15975v1", "2608.15976v1", "2608.15979v1"]
    assert [params["start"] for params in server.calls] == [["0"], ["2"]]
    for params in server.calls:
        assert params["search_query"] == [pool.pool_query(DAY, CATEGORIES)]
        assert params["max_results"] == ["2"]
        assert params["sortBy"] == ["submittedDate"]
        assert params["sortOrder"] == ["ascending"]
    assert server.times[0] == 0
    assert server.times[1] - server.times[0] >= ARXIV_MIN_INTERVAL
    assert clock.sleeps == [2.5]


def test_short_page_retries_twice_then_fails():
    clock = _Clock()
    server = _Pages({0: [_atom_page([0], 3)]}, clock)
    with pytest.raises(pool.PoolError, match="重试 2 次仍缺少 1 篇"):
        pool.fetch_pool(DAY, CATEGORIES, page_size=2, http_get=server.get,
                        sleep=clock.sleep, clock=clock.clock)
    assert len(server.calls) == 3
    assert all(params["start"] == ["0"] for params in server.calls)
    assert all(later - earlier >= 3 for earlier, later in zip(server.times, server.times[1:]))


def test_short_page_can_recover_on_second_retry():
    clock = _Clock()
    short = _atom_page([0], 3)
    server = _Pages({0: [short, short, _atom_page([0, 1], 3)],
                     2: [_atom_page([2], 3)]}, clock)
    papers = pool.fetch_pool(DAY, CATEGORIES, page_size=2, http_get=server.get,
                             sleep=clock.sleep, clock=clock.clock)
    assert len(papers) == 3
    assert [params["start"] for params in server.calls] == [["0"], ["0"], ["0"], ["2"]]
    assert all(later - earlier >= 3 for earlier, later in zip(server.times, server.times[1:]))


def test_fetch_rejects_total_change_and_duplicate_only_completion():
    clock = _Clock()
    server = _Pages({0: [_atom_page([0, 1], 3)], 2: [_atom_page([2], 4)]}, clock)
    with pytest.raises(pool.PoolError, match="totalResults 改变"):
        pool.fetch_pool(DAY, CATEGORIES, page_size=2, http_get=server.get,
                        sleep=clock.sleep, clock=clock.clock)
    server = _Pages({0: [_atom_page([0, 1], 3)], 2: [_atom_page([0], 3)]}, clock)
    with pytest.raises(pool.PoolError, match="缺少 1 篇"):
        pool.fetch_pool(DAY, CATEGORIES, page_size=2, http_get=server.get,
                        sleep=clock.sleep, clock=clock.clock)


def test_empty_pool_and_default_http_adapter(monkeypatch):
    clock = _Clock()
    server = _Pages({0: [_atom_page([], 0)]}, clock)
    monkeypatch.setattr(pool.arxiv_search, "_fetch_with_retry", server.get)
    assert pool.fetch_pool(DAY, CATEGORIES, sleep=clock.sleep, clock=clock.clock) == []
    assert len(server.calls) == 1
    assert clock.sleeps == []


def test_ingest_pool_uses_actual_primary_keys_and_saves_state(tmp_path):
    papers, _ = pool.parse_feed(SAMPLE.read_bytes())
    with closing(connect(str(tmp_path / "papers.db"), ensure_schema=True)) as papers_conn, \
            closing(open_state(tmp_path / "state.db")) as state_conn:
        existing = copy.deepcopy(papers[0])
        existing["arxiv_id"] = "arxiv:2608.15975v0"
        ingest_arxiv(papers_conn, [existing], embed=False)
        record = pool.ingest_pool(papers_conn, state_conn, DAY, CATEGORIES, papers, source="pages")
        ids = sorted(row[0] for row in papers_conn.execute("SELECT id FROM papers"))
        assert record["paper_ids"] == ids
        assert "arxiv:2608.15975v0" in ids
        assert "2608.15975v1" not in ids
        assert record["ingest"]["papers"] == 2
        assert record["ingest"]["updated"] == 1
        assert record["categories"] == ["cs.AI", "cs.LG"]
        assert record["day"] == "2026-08-17" and record["source"] == "pages"
        expected_hash = sha256(json.dumps(ids, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()
        assert record["ids_sha256"] == expected_hash
        assert datetime.fromisoformat(record["fetched_at"]).utcoffset() == timezone.utc.utcoffset(None)
        assert state_conn.execute("SELECT COUNT(*) FROM recommend_pools").fetchone()[0] == 1
        saved = get_pool(state_conn, DAY, "cs.AI,cs.LG")
        assert saved == {key: value for key, value in record.items() if key != "ingest"}
        assert get_pool(state_conn, DAY, "cs.CV") is None
        assert get_pool(state_conn, date(2026, 8, 18), "cs.AI,cs.LG") is None
        save_pool(state_conn, {**saved, "source": "arxiv"})
        assert get_pool(state_conn, DAY, "cs.AI,cs.LG")["source"] == "arxiv"
        assert state_conn.execute("SELECT COUNT(*) FROM recommend_pools").fetchone()[0] == 1


def test_cached_pool_skips_fetch_and_ingest_and_refresh_rebuilds(tmp_path, monkeypatch):
    clock = _Clock()
    server = _Pages({0: [_atom_page([0, 1, 2], 3)]}, clock)
    with closing(connect(str(tmp_path / "papers.db"), ensure_schema=True)) as papers_conn, \
            closing(open_state(tmp_path / "state.db")) as state_conn:
        first = pool.get_or_build_pool(papers_conn, state_conn, DAY, CATEGORIES,
                                       http_get=server.get, sleep=clock.sleep, clock=clock.clock)
        with monkeypatch.context() as patch:
            patch.setattr(pool, "ingest_arxiv", _Forbidden().get)
            cached = pool.get_or_build_pool(papers_conn, state_conn, DAY, list(reversed(CATEGORIES)),
                                            http_get=_Forbidden().get)
        assert cached == {key: value for key, value in first.items() if key != "ingest"}
        assert len(server.calls) == 1
        assert papers_conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 3
        refreshed = pool.get_or_build_pool(papers_conn, state_conn, DAY, CATEGORIES, refresh=True,
                                           http_get=server.get, sleep=clock.sleep, clock=clock.clock)
        assert len(server.calls) == 2
        assert refreshed["paper_ids"] == first["paper_ids"]
        assert refreshed["ids_sha256"] == first["ids_sha256"]
        assert refreshed["ingest"]["papers"] == 0
        assert refreshed["ingest"]["updated"] == 3
        assert papers_conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 3
        assert state_conn.execute("SELECT COUNT(*) FROM recommend_pools").fetchone()[0] == 1


def test_build_from_pages_never_uses_http(tmp_path):
    path = tmp_path / "complete.xml"
    path.write_bytes(_atom_page([0, 1, 2], 3))
    with closing(connect(str(tmp_path / "papers.db"), ensure_schema=True)) as papers_conn, \
            closing(open_state(tmp_path / "state.db")) as state_conn:
        record = pool.get_or_build_pool(papers_conn, state_conn, DAY, CATEGORIES,
                                        pages=[path], http_get=_Forbidden().get)
        assert record["source"] == "pages"
        assert len(record["paper_ids"]) == 3
        assert len({base_arxiv_id(paper_id) for paper_id in record["paper_ids"]}) == 3
