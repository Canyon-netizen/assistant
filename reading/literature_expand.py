"""多源检索与论文身份融合。外部源独立降级，保留各条证据的来源。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import partial
from urllib.error import HTTPError
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from core.paper_ids import parse_arxiv_id
from db.arxiv_source import _year_of
from core import arxiv_lookup
from skills.research import arxiv_search

logger = logging.getLogger(__name__)
_OPENALEX = "https://api.openalex.org/works"
_RELATION_POINTS = {"cited_by": 32, "reference": 28, "related": 16}
_RELATION_REASONS = {"cited_by": "直接引用种子论文", "reference": "被种子引用", "related": "OpenAlex 语义邻近"}
_STOP = frozenset(
    "a an and are as at be by can could do for from had has have how in into is it its on or our "
    "of the their then these this those through to using use via was were what when where which "
    "who will with would we you your study paper propose proposed novel new approach method "
    "methods based results show work model models performance can improve improving idea "
    "want aim title evaluate comparison evaluation analysis benchmark baseline".split()
)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def title_key(value):
    text = unicodedata.normalize("NFKC", _text(value)).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def _doi(value):
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", _text(value), flags=re.I)
    return value.casefold() if re.fullmatch(r"10\.\d{4,9}/\S+", value) else ""


def _arxiv(*values):
    for value in values:
        text = _text(value)
        text = re.sub(r"^(?:pmh:)?oai:arxiv\.org:", "", text, flags=re.I)
        doi = _doi(text)
        parsed = parse_arxiv_id(doi.removeprefix("10.48550/arxiv.") if doi.startswith("10.48550/arxiv.") else text)
        if parsed:
            return parsed["normalized"]
    return ""


def _base(value):
    parsed = parse_arxiv_id(value)
    return parsed["base"].casefold() if parsed else ""


def _work_id(value):
    match = re.fullmatch(r"(?:https://openalex\.org/)?(W\d+)", _text(value), re.I)
    return match[1].upper() if match else ""


def _http_get(url):
    request = Request(url, headers={"User-Agent": "ResearchAssistant/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=8) as response:
        return response.read(12_000_000)


def _openalex(path="", *, http_get=None, **params):
    url = _OPENALEX + path
    if params:
        url += "?" + urlencode(params)
    raw = (http_get or _http_get)(url)
    data = raw if isinstance(raw, dict) else json.loads(raw)
    if not isinstance(data, dict) or data.get("error"):
        raise LookupError("OpenAlex 返回了错误或无法判读的结果")
    return data


def _restore_abstract(index):
    positions = {}
    for word, offsets in _dict(index).items():
        if isinstance(word, str):
            for offset in _list(offsets):
                if type(offset) is int and offset >= 0:
                    positions[offset] = word
    return " ".join(positions[offset] for offset in sorted(positions))


def _openalex_work(record):
    ids = _dict(record.get("ids"))
    primary = _dict(record.get("primary_location"))
    best = _dict(record.get("best_oa_location"))
    locations = [primary, best, *(_dict(item) for item in _list(record.get("locations")))]
    doi = _doi(record.get("doi") or ids.get("doi"))
    arxiv_id = _arxiv(ids.get("arxiv"), record.get("arxiv_id"), doi, *(
        location.get(key) for location in locations for key in ("landing_page_url", "pdf_url", "doi", "id", "native_id")
    ))
    authors = [_text(_dict(_dict(value).get("author")).get("display_name"))
               for value in _list(record.get("authorships"))]
    key = _text(record.get("id") or ids.get("openalex"))
    url = (_text(primary.get("landing_page_url")) or _text(best.get("landing_page_url"))
           or (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "")
           or (f"https://doi.org/{doi}" if doi else "") or key)
    cited_by = _text(record.get("cited_by_api_url"))
    if not cited_by and _work_id(key):
        cited_by = _OPENALEX + "?filter=cites:" + _work_id(key)
    return {
        "openalex_id": key, "title": _text(record.get("title") or record.get("display_name")),
        "year": record.get("publication_year"), "venue": _text(_dict(primary.get("source")).get("display_name")),
        "authors": [name for name in authors if name],
        "abstract": _restore_abstract(record.get("abstract_inverted_index")),
        "arxiv_id": arxiv_id or None, "doi": doi or None, "url": url,
        "cited_by_count": record.get("cited_by_count") or 0,
        "referenced_works": _list(record.get("referenced_works")),
        "related_works": _list(record.get("related_works")), "cited_by_api_url": cited_by,
    }


def _works(data):
    records = data.get("results")
    if not isinstance(records, list):
        raise LookupError("OpenAlex 返回缺少作品列表")
    return [paper for row in records if isinstance(row, dict) and (paper := _openalex_work(row))["title"]]


def openalex_find_work(title="", arxiv_id="", doi="", http_get=None) -> dict | None:
    """优先按 arXiv 号、DOI 查找，再用归一化标题精确核对候选。"""
    base = _base(_arxiv(arxiv_id))
    identifiers = [f"10.48550/arxiv.{base}"] if base else []
    identifiers.extend(filter(None, [_doi(doi)]))
    for identifier in dict.fromkeys(identifiers):
        try:
            row = _openalex("/doi:" + quote(identifier, safe="/"), http_get=http_get)
        except HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        result = _openalex_work(row)
        if result["title"]:
            if base and identifier.startswith("10.48550/arxiv.") and not result["arxiv_id"]:
                result["arxiv_id"] = _arxiv(arxiv_id)
            return result
    key = title_key(title)
    if key:
        return next((work for work in openalex_search(title, limit=8, http_get=http_get)
                     if title_key(work["title"]) == key), None)
    return None


def _related_ids(values, limit, http_get):
    ids = list(dict.fromkeys(filter(None, map(_work_id, _list(values)))))[:limit]
    if not ids:
        return []
    data = _openalex(http_get=http_get, filter="ids.openalex:" + "|".join(ids), per_page=len(ids))
    by_id = {_work_id(paper["openalex_id"]): paper for paper in _works(data)}
    redirects = {
        _work_id(item.get("id")): _work_id(item.get("merge_into_id"))
        for item in _list(_dict(data.get("meta")).get("merged_ids")) if isinstance(item, dict)
    }
    keys = dict.fromkeys(redirects.get(key) or key for key in ids)
    return [by_id[key] for key in keys if key in by_id]


def _citing_works(work, limit, http_get):
    # 仅取 OpenAlex 作品端点的查询参数，不向元数据内的任意地址发请求。
    parsed = urlsplit(_text(work.get("cited_by_api_url")))
    params = dict(parse_qsl(parsed.query)) if parsed.hostname == "api.openalex.org" and parsed.path == "/works" else {}
    key = _work_id(work.get("openalex_id"))
    if not params and key:
        params["filter"] = "cites:" + key
    if not params:
        return []
    params.update(per_page=limit, sort="publication_year:desc,cited_by_count:desc")
    return _works(_openalex(http_get=http_get, **params))[:limit]


def _attempt(warnings, source, operation, default):
    try:
        return operation()
    except HTTPError as exc:
        message = f"HTTP {exc.code}"
    except Exception as exc:
        message = " ".join(str(exc).split())[:240] or type(exc).__name__
    warning = f"{source}：{message}"
    if warning not in warnings:
        warnings.append(warning)
    return default


def _relation_searches(work, max_refs, max_cited_by, max_related, http_get):
    return (
        ("reference", max_refs, partial(_related_ids, work.get("referenced_works"), http_get=http_get)),
        ("cited_by", max_cited_by, partial(_citing_works, work, http_get=http_get)),
        ("related", max_related, partial(_related_ids, work.get("related_works"), http_get=http_get)),
    )


def _relation_candidates(relation, count, search):
    warnings = []
    source = "openalex:" + relation
    papers = _attempt(warnings, source, partial(search, min(100, count)), []) if count > 0 else []
    return [dict(paper, relation=relation) for paper in papers], warnings


def openalex_expand_work(work, *, max_refs=8, max_cited_by=8, max_related=8, http_get=None) -> list[dict]:
    """独立查询三类引文关系，部分失败时返回已取得的论文。"""
    result = []
    for branch in _relation_searches(work, max_refs, max_cited_by, max_related, http_get):
        papers, warnings = _relation_candidates(*branch)
        result.extend(papers)
        for warning in warnings:
            logger.warning("%s", warning)
    return result


def openalex_search(query, *, limit=12, from_year=None, http_get=None) -> list[dict]:
    query = _text(query)
    if not query or limit <= 0:
        return []
    limit = min(100, limit)
    params = {"search": query, "per_page": limit}
    if from_year is not None:
        params["filter"] = f"from_publication_date:{int(from_year):04d}-01-01"
    return _works(_openalex(http_get=http_get, **params))[:limit]


def _arxiv_paper(row):
    key = _arxiv(row.get("arxiv_id"), row.get("id"))
    published = _text(row.get("published"))
    return {
        "arxiv_id": key or None, "title": _text(row.get("title")), "authors": _list(row.get("authors")),
        "year": row.get("year") or _year_of(published), "published": published,
        "abstract": _text(row.get("abstract")), "doi": _doi(row.get("doi")) or None,
        "url": (_text(row.get("url") or row.get("arxiv_url")) or (f"https://arxiv.org/abs/{key}" if key else "")),
        "categories": _list(row.get("categories")), "venue": _text(row.get("venue") or row.get("journal_ref")),
    }


def arxiv_search_papers(query, *, max_results=10, runner=None) -> list[dict]:
    if not _text(query) or max_results <= 0:
        return []
    options = {"max_results": min(max_results, 50), "sort_by": "submittedDate"}
    if runner is None:
        runner = arxiv_search.run
        options.update(timeout=8, retries=0, auto_zh=False, auto_zh_llm=False)
    result = runner(query, **options)
    if isinstance(result, dict):
        if result.get("error"):
            raise LookupError(str(result["error"]))
        result = result.get("papers")
    if not isinstance(result, list):
        raise LookupError("arXiv 返回缺少论文列表")
    return [paper for row in result if isinstance(row, dict) and (paper := _arxiv_paper(row))["title"]][:max_results]


def arxiv_fetch_seed(arxiv_id, *, http_get=None) -> dict:
    # 复用既有 Atom 单篇解析，使用相同 HTTPS 端点并限制等待时间。
    if http_get is None:
        http_get = lambda url: arxiv_search._fetch_with_retry(url, timeout=8, retries=0)
    row = arxiv_lookup.fetch_by_id(arxiv_id, http_get=http_get)
    if row is None:
        raise LookupError("arXiv 上没有这个编号")
    return _arxiv_paper(row)


def terms(value):
    return [word for word in re.findall(r"[a-z][a-z0-9]+(?:-[a-z0-9]+)*", _text(value).lower())
            if word not in _STOP]


def method_queries(title, abstract="", *, limit=4):
    """优先用标题的连续术语和摘要中反复出现的短语。"""
    phrases = []
    for fragment in re.split(r"[:.!?;，。；\n]", _text(title)):
        words = terms(fragment)
        if words:
            phrases.extend(" ".join(words[i:i + 4]) for i in range(0, len(words), 4))
    pairs = Counter()
    counts = Counter(terms(abstract))
    for fragment in re.split(r"[^a-zA-Z0-9\s-]+", _text(abstract)):
        words = re.findall(r"[a-z][a-z0-9]+(?:-[a-z0-9]+)*", fragment.lower())
        pairs.update(f"{left} {right}" for left, right in zip(words, words[1:])
                     if left not in _STOP and right not in _STOP and left != right)
    phrases.extend(phrase for phrase, count in pairs.most_common(8) if count > 1)
    if counts:
        phrases.append(" ".join(word for word, _ in counts.most_common(4)))
    return list(dict.fromkeys(phrase for phrase in phrases if phrase))[:limit]


class Library:
    """读取标题/摘要元数据，兼容未构建 papers_fts 的本机库。"""

    _fields = ("abstract", "year", "venue", "url", "meta_json", "citation_count")

    def __init__(self, conn):
        self.conn = conn
        self.columns = {row[1] for row in conn.execute("PRAGMA table_info(papers)")} if conn else set()
        self.tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('papers_fts','authors','paper_authors')"
        )} if self.columns else set()
        self.select = "id,title," + ",".join(key if key in self.columns else "NULL" for key in self._fields)

    def _paper(self, row):
        paper_id, title, abstract, year, venue, url, raw, cited = row
        try:
            meta = _dict(json.loads(raw or "{}"))
        except (ValueError, TypeError):
            meta = {}
        doi = next((key for value in (meta.get("doi"), paper_id, url) if (key := _doi(value))), "")
        arxiv_id = _arxiv(paper_id, meta.get("arxiv_id"), url, doi)
        authors = _list(meta.get("authors"))
        if {"authors", "paper_authors"} <= self.tables:
            authors = [value[0] for value in self.conn.execute(
                "SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id "
                "WHERE pa.paper_id=? ORDER BY pa.position,a.id", (paper_id,)
            )] or authors
        return dict(paper_id=paper_id, title=title, title_zh=_text(meta.get("title_zh")),
                    abstract=abstract or "", abstract_zh=_text(meta.get("abstract_zh")), year=year, venue=venue or "",
                    url=url or "", cited_by_count=cited or 0, doi=doi or None, arxiv_id=arxiv_id or None,
                    authors=authors, categories=_list(meta.get("categories")), in_library=True, sources=["library"])

    def get_many(self, ids):
        ids = list(dict.fromkeys(ids))
        if not ids or not self.columns:
            return []
        placeholders = ",".join("?" for _ in ids)
        return [self._paper(row) for row in self.conn.execute(
            f"SELECT {self.select} FROM papers WHERE id IN ({placeholders})", ids
        )]

    def search(self, query, limit):
        if not self.columns:
            return []
        from indexer.search import _fts_query, _fts_query_phrase

        ids = []
        if "papers_fts" in self.tables:
            for expression in dict.fromkeys((_fts_query_phrase(query), _fts_query(query))):
                if expression:
                    ids.extend(row[0] for row in self.conn.execute(
                        "SELECT paper_id FROM papers_fts WHERE papers_fts MATCH ? "
                        "ORDER BY bm25(papers_fts), rowid LIMIT ?", (expression, limit)
                    ))
        if len(set(ids)) < min(limit, 3):
            chinese = re.findall(r"[\u3400-\u9fff]+", query)
            words = list(dict.fromkeys([*terms(query), *chinese]))[:8]
            if not words:
                return self.get_many(ids)
            fields = [key for key in ("title", "abstract") if key in self.columns]
            if chinese and "meta_json" in self.columns:
                fields.extend("json_extract(CASE WHEN json_valid(meta_json) THEN meta_json END, '$."
                              + key + "')" for key in ("title_zh", "abstract_zh"))
            scores = " + ".join(f"(instr(lower(coalesce({field},'')), ?) > 0)" for field in fields for _ in words)
            order = "year DESC," if "year" in self.columns else ""
            ids.extend(row[0] for row in self.conn.execute(
                f"SELECT id, {scores} AS hits FROM papers WHERE hits > 0 ORDER BY hits DESC,{order}id LIMIT ?",
                (*(words * len(fields)), limit),
            ))
        return self.get_many(ids)

    def matching(self, papers):
        """用候选身份回填库中主键，覆盖未进入关键词召回的已收藏论文。"""
        if not self.columns or not papers:
            return []
        bases = {_base(paper.get("arxiv_id")) for paper in papers} - {""}
        dois = {_doi(paper.get("doi")) for paper in papers} - {""}
        titles = {title_key(paper.get("title")) for paper in papers} - {""}
        urls = "url" if "url" in self.columns else "NULL"
        metadata = "meta_json" if "meta_json" in self.columns else "NULL"
        needles = [f'"{name}"' for keys, name in ((bases, "arxiv_id"), (dois, "doi"), (titles, "title_zh")) if keys]
        found = []
        for key, title, url, raw in self.conn.execute(f"SELECT id,title,{urls},{metadata} FROM papers ORDER BY id"):
            if title_key(title) in titles or _base(_arxiv(key, url)) in bases or _doi(key) in dois or _doi(url) in dois:
                found.append(key)
            elif isinstance(raw, (str, bytes)) and raw:
                if not any(needle in str(raw) for needle in needles):
                    continue
                try:
                    meta = _dict(json.loads(raw))
                except (ValueError, TypeError):
                    continue
                doi = _doi(meta.get("doi"))
                if (doi in dois or _base(_arxiv(meta.get("arxiv_id"), doi)) in bases
                        or title_key(meta.get("title_zh")) in titles):
                    found.append(key)
        return self.get_many(found)


def _identity(paper):
    return (_base(paper.get("arxiv_id")), _doi(paper.get("doi")),
            _work_id(paper.get("openalex_id")), title_key(paper.get("title")))


def _merge_group(group):
    # 本机主键优先。摘要、分类等空字段可由其他来源补齐。
    ordered = sorted(group, key=lambda paper: (not paper.get("in_library"), not bool(_base(paper.get("arxiv_id")))))
    result = {}
    for paper in ordered:
        for key, value in paper.items():
            if not result.get(key) and value is not None:
                result[key] = value
    result["sources"] = list(dict.fromkeys(source for paper in group for source in paper.get("sources", [])))
    result["relations"] = sorted({paper["relation"] for paper in group if paper.get("relation")},
                                 key=lambda relation: -_RELATION_POINTS.get(relation, 0))
    result["relation"] = next(iter(result["relations"]), "keyword")
    result["in_library"] = any(paper.get("in_library") for paper in group)
    result.setdefault("paper_id", None)
    result.setdefault("arxiv_id", None)
    result.setdefault("doi", None)
    return result


def merge_papers(papers):
    """依次按 arXiv、DOI、OpenAlex 与标题归并，强身份冲突时保留两篇。"""
    parents = list(range(len(papers)))
    identities = [_identity(paper) for paper in papers]
    keys = [tuple({value} if value else set() for value in identity) for identity in identities]

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for strength in range(4):
        seen = {}
        for index, identity in enumerate(identities):
            value = identity[strength]
            if not value:
                continue
            entries = seen.setdefault(value, [])
            for other in entries:
                left, right = root(other), root(index)
                if left == right:
                    break
                if any(a and b and a.isdisjoint(b) for a, b in zip(keys[left][:min(strength, 2)], keys[right])):
                    continue
                parents[right] = left
                for i in range(4):
                    keys[left][i].update(keys[right][i])
                break
            else:
                entries.append(index)

    groups = {}
    for index, paper in enumerate(papers):
        groups.setdefault(root(index), []).append(paper)
    return [_merge_group(group) for group in groups.values()]


def _same_paper(left, right):
    for a, b in zip(_identity(left), _identity(right)):
        if a and b:
            return a == b
    return False


def _score(paper, queries):
    title = " ".join(filter(None, (paper.get("title"), paper.get("title_zh"))))
    abstract = " ".join(filter(None, (paper.get("abstract"), paper.get("abstract_zh"))))
    body = " ".join(chunk["text"] for chunk in paper.get("body_excerpts", [])[:3])
    title_terms, abstract_terms, body_terms = (set(terms(text)) for text in (title, abstract, body))
    best_points, matched_terms, matched_metadata = 0, set(), set()
    for query in queries:
        query_terms = set(terms(query))
        query_terms.update(re.findall(r"[\u3400-\u9fff]+", query))
        if not query_terms:
            continue
        in_title = {term for term in query_terms if term in title_terms or (not term.isascii() and term in title)}
        in_abstract = {term for term in query_terms if term in abstract_terms or (not term.isascii() and term in abstract)}
        in_body = {term for term in query_terms if term in body_terms or (not term.isascii() and term in body)}
        metadata = in_title | in_abstract
        points = round((56 * len(in_title) + 36 * len(in_abstract - in_title)
                        + 24 * len(in_body - metadata)) / len(query_terms))
        best_points = max(best_points, points)
        matched_terms.update(metadata | in_body)
        matched_metadata.update(metadata)
    # 泛匹配可能命中某条很短的查询。多项独立术语重合时，提高覆盖分。
    coverage = min(len(matched_terms), 8)
    lexical = best_points + 8 * coverage + 28 * (coverage >= 4)
    reasons = [_RELATION_REASONS[relation] for relation in paper["relations"] if relation in _RELATION_REASONS]
    if matched_metadata:
        reasons.append("标题/摘要方法词重合：" + "、".join(sorted(matched_metadata)[:8]))
    if body_only := matched_terms - matched_metadata:
        reasons.append("正文摘录术语重合：" + "、".join(sorted(body_only)[:8]))
    year = paper.get("year")
    recent = str(year).isdigit() and date.today().year - 1 <= int(year) <= date.today().year
    if recent:
        reasons.append("近两年新工作")
    relation = _RELATION_POINTS.get(paper["relation"], 0)
    # 词面证据可单独用于撞车层；不会把年份或引文当作同一机制的证明。
    return dict(paper, relevance_score=min(100, lexical + relation + 6 * bool(recent)),
                relevance_reasons=reasons or ["关键词检索候选，需核对摘要"],
                lexical_score=lexical, matched_terms=sorted(matched_terms))


def _keyword_candidates(source, search, queries):
    result, warnings = [], []
    for query in queries[:3]:
        papers = _attempt(warnings, source, partial(search, query), None)
        if papers is None:
            break
        result.extend(dict(paper, sources=[source]) for paper in papers)
    return result, warnings


def expand_and_rank(conn, *, seed=None, work=None, queries=(), local_queries=(), max_related=12,
                    online_search=True, http_get=None, arxiv_runner=None, source_warnings=None,
                    enrich_local=None, additional_papers=()) -> dict:
    """共享检索入口。各源失败单独记账，返回有限数量、可解释的排序。"""
    if type(max_related) is not int or not 1 <= max_related <= 50:
        raise ValueError("论文数量须为 1 至 50 的整数")
    warnings = [] if source_warnings is None else source_warnings
    queries = list(dict.fromkeys(query.strip() for query in queries if _text(query)))
    local_queries = list(dict.fromkeys([*queries, *(query.strip() for query in local_queries if _text(query))]))
    raw = list(additional_papers)
    limit = max(8, min(20, max_related))
    if online_search and (work or queries):
        with ThreadPoolExecutor(max_workers=4) as pool:
            searches = [
                pool.submit(_keyword_candidates, name, search, queries)
                for name, search in (
                    ("openalex", partial(openalex_search, limit=limit, http_get=http_get)),
                    ("arxiv", partial(arxiv_search_papers, max_results=limit, runner=arxiv_runner)),
                ) if queries
            ]
            count = min(8, max_related)
            relations = [pool.submit(_relation_candidates, *branch)
                         for branch in _relation_searches(work, count, count, count, http_get)] if work else []
            # 按固定的来源优先顺序汇合，避免完成顺序影响合并取值或警告。
            for future in [*relations, *searches]:
                papers, source_notes = future.result()
                raw.extend(dict(paper, sources=["openalex:" + paper["relation"]])
                           if "relation" in paper else paper for paper in papers)
                warnings.extend(note for note in source_notes if note not in warnings)
    library = _attempt(warnings, "library", lambda: Library(conn), None)
    if library is not None and library.columns:
        for query in local_queries:
            raw.extend(_attempt(warnings, "library", lambda: library.search(query, limit), []))
        if raw:
            raw.extend(_attempt(warnings, "library:identity", lambda: library.matching(raw), []))
    elif library is not None:
        warning = "library：本机论文库不可用"
        if warning not in warnings:
            warnings.append(warning)

    merged = [paper for paper in merge_papers([paper for paper in raw if _text(paper.get("title"))])
              if not seed or not _same_paper(seed, paper)]
    if enrich_local is not None:
        local = [paper for paper in merged if paper["in_library"]]
        if local:
            _attempt(warnings, "library:body", partial(enrich_local, conn, local), None)
    ranked = [_score(paper, local_queries) for paper in merged]
    ranked.sort(key=lambda paper: (-paper["relevance_score"], -paper["lexical_score"],
                                   -(_year_of(str(paper.get("year") or "")) or 0), title_key(paper["title"])))
    return {"papers": ranked[:max_related], "source_warnings": warnings}


def ingest_candidates(conn, candidates, *, limit=10, fetch_fulltext=False, http_get=None, db_path=None) -> dict:
    """仅导入未入库、有效 arXiv 号的选中候选，保留每篇的独立回执。"""
    from app.backend.paper_add import add_arxiv_paper

    if type(limit) is not int or not 0 <= limit <= 10:
        raise ValueError("单次入库上限须为 0 至 10")
    if db_path is None and conn is not None:
        db_path = conn.execute("PRAGMA database_list").fetchone()[2]
        if not db_path:
            return {"added": [], "skipped": [{"reason": "内存论文库不支持写入本机文件"}]}
    added, skipped, seen = [], [], set()
    attempted = 0
    for paper in candidates:
        key = _arxiv(paper.get("arxiv_id"))
        base = _base(key)
        if not key or paper.get("in_library") or base in seen:
            continue
        if attempted >= limit:
            break
        seen.add(base)
        attempted += 1
        options = {"db_path": db_path, "fetch_fulltext": fetch_fulltext}
        if http_get is not None:
            options["http_get"] = http_get
        try:
            receipt = add_arxiv_paper(key, **options)
            added.append(dict(receipt, arxiv_id=key))
        except (OSError, LookupError, ValueError, sqlite3.Error, RuntimeError) as exc:
            skipped.append({"arxiv_id": key, "title": paper.get("title", ""), "reason": str(exc)})
    return {"added": added, "skipped": skipped}


def refresh_ingested(papers, ingestion):
    """将成功入库的实际主键回填到本轮候选。"""
    ids = {_base(paper["arxiv_id"]): paper["paper_id"] for paper in ingestion["added"]}
    for paper in papers:
        key = ids.get(_base(paper.get("arxiv_id")))
        if key:
            paper.update(paper_id=key, in_library=True, sources=list(dict.fromkeys([*paper["sources"], "library"])))
