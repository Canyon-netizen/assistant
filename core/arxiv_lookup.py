"""单篇查找与题目候选；复用现有 arXiv 和 Semantic Scholar 获取路径。"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from urllib.parse import urlencode

from core.paper_ids import parse_arxiv_id
from db.arxiv_source import _year_of


def fetch_by_id(arxiv_id, *, http_get=None) -> dict | None:
    parsed = parse_arxiv_id(arxiv_id)
    if parsed is None:
        raise ValueError("请提供一个有效的 arXiv 编号")
    # The skills package re-exports these lookup functions.
    from skills.research import arxiv_search

    getter = arxiv_search._fetch_with_retry if http_get is None else http_get
    url = arxiv_search.ARXIV_API + "?" + urlencode({"id_list": parsed["normalized"]})
    try:
        raw = getter(url)
    except Exception as exc:
        raise LookupError(f"没连上 arXiv：{exc}") from exc
    try:
        root = ET.fromstring(raw)
        if root.tag != "{%s}feed" % arxiv_search.NS["atom"]:
            raise ValueError("不是 Atom feed")
        entries = root.findall("atom:entry", arxiv_search.NS)
        if not entries:
            return None
        if len(entries) != 1:
            raise ValueError("单篇查询返回了多个条目")
        paper = arxiv_search._parse_entry(entries[0])
        found = parse_arxiv_id(paper.get("arxiv_id"))
        if found is None or found["base"] != parsed["base"]:
            raise ValueError("返回的编号与查询不符")
        if parsed["version"] is not None and found["version"] != parsed["version"]:
            raise ValueError("返回的版本与查询不符")
        if any(not paper.get(key) for key in ("title", "abstract", "published")):
            raise ValueError("条目缺少标题、摘要或日期")
        return paper
    except (ET.ParseError, ValueError, AttributeError, KeyError, TypeError) as exc:
        raise LookupError(f"arXiv 返回无法解析：{exc}") from exc


def search_title(title, n=8, *, runner=None) -> dict:
    query = 'ti:"' + title.replace('"', '').strip() + '"'
    if runner is None:
        from skills.research import arxiv_search

        runner = arxiv_search.run
    try:
        result = runner(query, max_results=n, sort_by="relevance")
        if isinstance(result, dict):
            if result.get("error"):
                raise LookupError(str(result["error"]))
            papers = result.get("papers", [])
        else:
            papers = result
        if not isinstance(papers, list):
            raise ValueError("候选不是列表")
        # run 历史契约主要返回 list，中文改写信息挂在每篇论文上。
        metadata = dict(papers[0]) if papers else {}
        if isinstance(result, dict):
            metadata.update(result)
        return {"papers": papers, "query_used": metadata.get("query_used", query),
                "query_rewritten_from": metadata.get("query_rewritten_from")}
    except Exception as exc:
        raise LookupError(f"没连上 arXiv 或检索失败：{exc}") from exc


def semantic_candidates(title, n=5, *, search=None) -> list[dict]:
    if search is None:
        from skills.research import semantic_scholar

        search = semantic_scholar.search
    try:
        result = search(title, limit=n)
        if result.get("error"):
            raise ValueError(result["error"])
        candidates = []
        for paper in result.get("data", [])[:n]:
            parsed = parse_arxiv_id(paper.get("arxiv_id"))
            published = paper.get("published") or paper.get("publicationDate")
            candidates.append({"source": "semantic_scholar",
                               "arxiv_id": parsed["normalized"] if parsed else None,
                               "title": paper.get("title") or "", "authors": (paper.get("authors") or [])[:4],
                               "published": published[:10] if published else None,
                               "year": paper.get("year") or _year_of(published), "url": paper.get("url"),
                               "in_library": False, "paper_id": None, "addable": parsed is not None})
        return candidates
    except Exception as exc:
        raise LookupError(f"Semantic Scholar 不可用：{exc}") from exc
