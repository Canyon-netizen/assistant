"""一个提交日的完整 arXiv 候选池；不完整的抓取不得写入池记录。"""
from __future__ import annotations

import json
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

from db.arxiv_source import ARXIV_MIN_INTERVAL, base_arxiv_id, ingest_arxiv
from skills.research import arxiv_search

from .state import get_pool, save_pool


class PoolError(RuntimeError):
    """Atom 结构或候选池完整性不符合约定。"""


def categories_key(categories) -> str:
    return ",".join(sorted(set(categories)))


def pool_query(day: date, categories) -> str:
    key = categories_key(categories)
    if not key:
        raise PoolError("候选池至少需要一个分类")
    category_query = " OR ".join(f"cat:{category}" for category in key.split(","))
    stamp = day.strftime("%Y%m%d")
    return f"({category_query}) AND submittedDate:[{stamp}0000 TO {stamp}2359]"


def parse_feed(raw: bytes) -> tuple[list[dict], int]:
    try:
        root = ET.fromstring(raw)
        if root.tag != "{%s}feed" % arxiv_search.NS["atom"]:
            raise PoolError("arXiv 返回的 XML 不是 Atom feed")
        total = int(root.findtext("{http://a9.com/-/spec/opensearch/1.1/}totalResults", ""))
        if total < 0:
            raise PoolError("totalResults 不能为负数")
        entries = []
        for entry in root.findall("atom:entry", arxiv_search.NS):
            paper = arxiv_search._parse_entry(entry)
            if any(not paper.get(field) for field in ("arxiv_id", "title", "abstract", "published")):
                raise PoolError("Atom entry 缺少 id/title/summary/published")
            entries.append(paper)
        if len(entries) > total:
            raise PoolError("Atom 页条目数超过 totalResults")
        return entries, total
    except (ET.ParseError, ValueError, AttributeError, KeyError, TypeError) as exc:
        raise PoolError(f"arXiv Atom 结构不完整或无效：{exc}") from exc


def _unique_papers(papers) -> list[dict]:
    by_base = {}
    for paper in papers:
        by_base.setdefault(base_arxiv_id(paper["arxiv_id"]), paper)
    return list(by_base.values())


def _check_count(papers, total) -> None:
    if len(papers) != total:
        difference = total - len(papers)
        detail = f"缺少 {difference} 篇" if difference > 0 else f"多出 {-difference} 篇"
        raise PoolError(f"候选池不完整：期望 {total} 篇，去重后 {len(papers)} 篇，{detail}")


def parse_atom_pages(paths) -> list[dict]:
    total = None
    papers = []
    for path in paths:
        try:
            entries, page_total = parse_feed(Path(path).read_bytes())
        except OSError as exc:
            raise PoolError(f"无法读取 Atom 页 {path}：{exc}") from exc
        if total is not None and total != page_total:
            raise PoolError(f"Atom 页 totalResults 不一致：{total} 与 {page_total}")
        total = page_total
        papers.extend(entries)
    if total is None:
        raise PoolError("没有提供 Atom 页，无法确认候选池是否完整")
    papers = _unique_papers(papers)
    _check_count(papers, total)
    return papers


def fetch_pool(day: date, categories, *, page_size=200, http_get=None,
               sleep=time.sleep, clock=time.monotonic) -> list[dict]:
    if not isinstance(page_size, int) or page_size <= 0:
        raise PoolError("page_size 必须为正整数（篇/页）")
    query = pool_query(day, categories)
    http_get = arxiv_search._fetch_with_retry if http_get is None else http_get
    total = None
    start = 0
    previous_request = None
    papers = []
    while total is None or start < total:
        params = {"search_query": query, "start": start, "max_results": page_size,
                  "sortBy": "submittedDate", "sortOrder": "ascending"}
        url = f"{arxiv_search.ARXIV_API}?{urllib.parse.urlencode(params)}"
        # 短页最多重试两次；重试同样受 3 秒请求间隔约束。
        for attempt in range(3):
            if previous_request is not None:
                remaining = ARXIV_MIN_INTERVAL - (clock() - previous_request)
                if remaining > 0:
                    sleep(remaining)
            previous_request = clock()
            entries, page_total = parse_feed(http_get(url))
            if total is not None and page_total != total:
                raise PoolError(f"抓取期间 totalResults 改变：{total} 与 {page_total}")
            total = page_total
            expected = min(page_size, total - start)
            if len(entries) == expected:
                break
            if len(entries) > expected:
                raise PoolError(f"start={start} 的页超过应有篇数 {expected}")
            if attempt == 2:
                raise PoolError(f"start={start} 短页重试 2 次仍缺少 "
                                f"{expected - len(entries)} 篇（应有 {expected} 篇）")
        papers.extend(entries)
        start += len(entries)
    papers = _unique_papers(papers)
    _check_count(papers, total)
    return papers


def ingest_pool(papers_conn, state_conn, day: date, categories, papers, *,
                source, embed=False) -> dict:
    if source not in ("arxiv", "pages"):
        raise PoolError("source 必须是 arxiv 或 pages")
    wanted = {base_arxiv_id(paper["arxiv_id"]) for paper in papers}
    report = ingest_arxiv(papers_conn, papers, embed=embed, skip_existing=True)
    # ingest_arxiv 保留旧版本主键；不能把 API 的新版 id 当作池内主键。
    actual_ids = {}
    for (paper_id,) in papers_conn.execute("SELECT id FROM papers"):
        base = base_arxiv_id(paper_id)
        if base in wanted:
            actual_ids[base] = paper_id
    if wanted - actual_ids.keys():
        raise PoolError(f"入库后仍有 {len(wanted - actual_ids.keys())} 篇找不到实际主键")
    paper_ids = sorted(actual_ids.values())
    # 哈希口径：排序后的主键列表，UTF-8 紧凑 JSON（无多余空格）。
    digest = sha256(json.dumps(paper_ids, ensure_ascii=False,
                               separators=(",", ":")).encode("utf-8")).hexdigest()
    record = {"day": day.isoformat(), "categories": sorted(set(categories)),
              "paper_ids": paper_ids, "ids_sha256": digest,
              "fetched_at": datetime.now(timezone.utc).isoformat(), "source": source}
    save_pool(state_conn, record)
    return {**record, "ingest": report}


def get_or_build_pool(papers_conn, state_conn, day: date, categories, *, pages=None,
                      refresh=False, embed=False, http_get=None,
                      sleep=time.sleep, clock=time.monotonic) -> dict:
    categories = sorted(set(categories))
    record = get_pool(state_conn, day, categories_key(categories))
    if record is not None and not refresh:
        return record
    if pages is not None:
        papers = parse_atom_pages(pages)
        source = "pages"
    else:
        papers = fetch_pool(day, categories, http_get=http_get, sleep=sleep, clock=clock)
        source = "arxiv"
    return ingest_pool(papers_conn, state_conn, day, categories, papers,
                       source=source, embed=embed)
