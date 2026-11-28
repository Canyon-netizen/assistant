"""共享检索的线下 HTTP、身份融合、引文关系及入库验证。"""
import sqlite3
from contextlib import closing
from threading import Barrier
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from db import connect
from reading import literature_expand as expand
from tests.paper_add_fakes import atom
from tests.reading.fakes import discovery_arxiv, discovery_work, insert_discovery_paper


def test_arxiv_doi_work_lookup_restores_abstract_and_identity():
    requests = []

    def get(url):
        requests.append(url)
        return discovery_work("W1", "Adaptive Retrieval", abstract="A token A, returns here.", locations=[
            {"doi": "https://doi.org/10.48550/arXiv.2501.00001"},
        ], doi="https://doi.org/10.1000/Article", authorships=[{"author": {"display_name": "Ada"}}],
            primary_location={"source": {"display_name": "Example Venue"}})

    work = expand.openalex_find_work(arxiv_id="2501.00001v3", http_get=get)
    assert urlsplit(requests[0]).path == "/works/doi:10.48550/arxiv.2501.00001"
    assert work["abstract"] == "A token A, returns here."
    assert work["arxiv_id"] == "2501.00001"
    assert work["doi"] == "10.1000/article"
    assert work["venue"] == "Example Venue"
    assert work["authors"] == ["Ada"]
    assert work["cited_by_api_url"].endswith("cites:W1")


def test_title_lookup_checks_exact_candidate_and_year_filter():
    records = {"results": [discovery_work("W2", "Adaptive Retrieval with Graphs"),
                           discovery_work("W1", "Adaptive Retrieval: An Audit!")]}

    def get(url):
        query = parse_qs(urlsplit(url).query)
        assert "search" in query
        if "filter" in query:
            assert query["filter"] == ["from_publication_date:2023-01-01"]
        return records

    assert expand.openalex_find_work(title="Adaptive retrieval – an audit", http_get=get)["openalex_id"].endswith("W1")
    assert expand.openalex_find_work(title="Adaptive Retrieval", http_get=get) is None
    assert len(expand.openalex_search("Adaptive", limit=1, from_year=2023, http_get=get)) == 1


def test_three_relations_batch_limits_sort_and_allow_partial_failure():
    calls = []
    related = {"openalex_id": "https://openalex.org/W1", "referenced_works": ["https://openalex.org/W3", "W2"],
               "related_works": ["W4"], "cited_by_api_url": "https://api.openalex.org/works?filter=cites:W1"}

    def getter(url):
        params = parse_qs(urlsplit(url).query)
        calls.append(params)
        value = params["filter"][0]
        if value.startswith("cites:"):
            assert params["sort"] == ["publication_year:desc,cited_by_count:desc"]
            return {"results": [discovery_work("W5", "Citing adaptive retrieval")]}
        if value.endswith("W4"):
            raise HTTPError(url, 429, "Budget", None, None)
        assert value == "ids.openalex:W3"
        return {"results": [discovery_work("W3", "Reference")]}

    papers = expand.openalex_expand_work(related, max_refs=1, http_get=getter)
    assert [paper["relation"] for paper in papers] == ["reference", "cited_by"]
    assert len(calls) == 3


def test_arxiv_search_and_single_seed_normalization():
    row = discovery_arxiv("2501.00001v2", "Adaptive Retrieval")

    def runner(query, **options):
        assert query == "adaptive retrieval"
        assert options == {"max_results": 2, "sort_by": "submittedDate"}
        return [row]

    def get(url):
        assert urlsplit(url).scheme == "https"
        assert parse_qs(urlsplit(url).query) == {"id_list": ["2501.00001v2"]}
        return atom([row])

    latest, = expand.arxiv_search_papers("adaptive retrieval", max_results=2, runner=runner)
    assert latest["year"] == 2026
    assert latest["authors"] and latest["categories"]
    assert expand.arxiv_fetch_seed("2501.00001v2", http_get=get) == latest


def test_rank_fuses_sources_marks_library_and_excludes_seed(tmp_path):
    with closing(connect(str(tmp_path / "papers.db"))) as conn:
        insert_discovery_paper(conn, "stored-key", "Stored Journal Title", "Different abstract.",
                               arxiv_id="2501.00002", doi="10.1000/xyz")
        rs = discovery_work("W2", "Adaptive Retrieval Comparison", doi="https://doi.org/10.1000/XYZ")
        seed = {"arxiv_id": "2501.00001v4", "openalex_id": "W1", "title": "Adaptive retrieval"}
        arxiv = [discovery_arxiv("2501.00001v2", "Adaptive retrieval"),
                 discovery_arxiv("2501.00002v3", "Adaptive retrieval comparison")]

        def getter(url):
            filter_value = parse_qs(urlsplit(url).query).get("filter", [""])[0]
            if filter_value.startswith("cites:"):
                return {"results": [rs]}
            raise TimeoutError("OpenAlex 请求超时")

        result = expand.expand_and_rank(conn, seed=seed, work=seed, queries=["adaptive retrieval"], http_get=getter,
                                        arxiv_runner=lambda *args, **kwargs: arxiv)
    paper, = result["papers"]
    assert set(paper["sources"]) == {"openalex:cited_by", "arxiv", "library"}
    assert paper["paper_id"] == "stored-key" and paper["in_library"]
    assert paper["relation"] == "cited_by" and "直接引用种子论文" in paper["relevance_reasons"]
    assert any("超时" in warning for warning in result["source_warnings"])


def test_old_library_survives_two_external_failures_and_scores_title():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY,title TEXT,abstract TEXT)")
        conn.execute("INSERT INTO papers VALUES('p','Graph retrieval','Sparse routing for graph retrieval.')")

        def limited(*args, **kwargs):
            raise TimeoutError("source timed out")

        result = expand.expand_and_rank(conn, queries=["graph retrieval"], http_get=limited, arxiv_runner=limited)
    assert result["papers"][0]["paper_id"] == "p"
    assert result["papers"][0]["relevance_score"] > 50
    assert len(result["source_warnings"]) == 2


def test_online_branches_overlap_bound_keyword_queries_and_merge_in_source_order():
    first_requests = Barrier(4, timeout=3)
    openalex_queries, arxiv_queries = [], []
    queries = ["latent planning", "terminal prediction", "robotic control", "unused fourth query"]
    work = {"openalex_id": "W1", "referenced_works": ["W2"], "related_works": ["W3"]}
    candidate = discovery_work("W3", "Latent Planning", arxiv_id="2501.00001")

    def get(url):
        params = parse_qs(urlsplit(url).query)
        if query := params.get("search"):
            openalex_queries.extend(query)
            if query == queries[:1]:
                first_requests.wait()
            if query == queries[2:3]:
                raise TimeoutError("关键词搜索超时")
        elif params["filter"] != ["ids.openalex:W3"]:
            first_requests.wait()
            if params["filter"] == ["ids.openalex:W2"]:
                raise TimeoutError("引文搜索超时")
        return {"results": [candidate]}

    def arxiv_search(query, **options):
        arxiv_queries.append(query)
        if query == queries[0]:
            first_requests.wait()
        return [discovery_arxiv("2501.00001", "Latent Planning")]

    warnings = ["先前的来源提示"]
    result = expand.expand_and_rank(None, work=work, queries=queries, http_get=get,
                                    arxiv_runner=arxiv_search, source_warnings=warnings)
    assert openalex_queries == arxiv_queries == queries[:3]
    paper, = result["papers"]
    assert paper["sources"] == ["openalex:cited_by", "openalex:related", "openalex", "arxiv"]
    assert result["source_warnings"] is warnings
    assert warnings[:3] == ["先前的来源提示", "openalex:reference：引文搜索超时", "openalex：关键词搜索超时"]


def test_lexical_coverage_counts_unique_terms_across_queries_and_body():
    paper = dict(title="Fast-JEPA", abstract="Evaluated on PushT and Reacher.",
                 body_excerpts=[{"text": "Tests on Cube and TwoRoom compare against INTACT."}],
                 relation="keyword", relations=[])
    queries = ["pusht reacher", "pusht cube tworoom intact", "intact reacher"]
    ranked = expand._score(paper, queries)
    assert ranked["matched_terms"] == ["cube", "intact", "pusht", "reacher", "tworoom"]
    assert ranked["lexical_score"] > expand._score(paper, queries[:1])["lexical_score"]
    assert ranked["lexical_score"] == expand._score(paper, queries * 2)["lexical_score"]
    assert any("正文摘录术语重合" in reason for reason in ranked["relevance_reasons"])


def test_distinct_arxiv_ids_keep_same_title_separate():
    papers = expand.merge_papers([
        dict(arxiv_id="2501.00001", title="Identical title", sources=["arxiv"]),
        dict(arxiv_id="2501.00002", title="Identical title", sources=["arxiv"]),
        dict(title="Identical Title!", sources=["library"], in_library=True, paper_id="p"),
    ])
    assert len(papers) == 2
    assert sum(paper["in_library"] for paper in papers) == 1


def test_ingest_is_bounded_and_uses_real_add_path(tmp_path, monkeypatch):
    from app.backend import paper_add

    path = tmp_path / "papers.db"
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_embed_decision", lambda _: (False, "disabled", "fixture"))
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_auto_tag_after_ingest", lambda *args: {"state": "ok"})
    downloads = []
    monkeypatch.setattr(paper_add, "_download_fulltext", lambda *args: downloads.append(args[2]) or "ok")
    candidates = [{"arxiv_id": f"2501.{index:05d}", "title": f"P{index}"} for index in range(1, 14)]

    def getter(url):
        key = parse_qs(urlsplit(url).query)["id_list"][0]
        return atom([discovery_arxiv(key, f"Title for {key}")])

    with closing(connect(str(path))) as conn:
        result = expand.ingest_candidates(conn, candidates[:10], fetch_fulltext=False, http_get=getter)
        assert len(result["added"]) == 10
        assert all(paper["fulltext"] == "skipped" for paper in result["added"])
        assert downloads == []
        result = expand.ingest_candidates(conn, [*candidates[10:], *candidates[:10]], limit=1,
                                          fetch_fulltext=True, http_get=getter)
        assert len(result["added"]) == 1 and len(downloads) == 1
        assert conn.execute("SELECT count(*) FROM papers").fetchone()[0] == 11
