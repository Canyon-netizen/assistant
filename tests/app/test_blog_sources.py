"""博客解析、入库和 API 回归。网络与 Ollama 均由测试替身提供。"""
import asyncio
import gzip
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from threading import Barrier, get_ident
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import blog_api, library, proactive_scheduler
from core import blog_sources as blogs, embed_limits


ROOT = "/api/proactive"
SOURCES = ROOT + "/blog-sources"
SCANS = ROOT + "/blog-scans"
INGEST = ROOT + "/blog-ingest"
RECOMMENDATIONS = ROOT + "/blog-recommendations"
ARTICLE_URL = "https://example.org/blog/2026-11-25-research"
RSS = f"""<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
  <item><link>{ARTICLE_URL}?utm_source=rss</link><title>Research Blog</title>
  <pubDate>Wed, 25 Nov 2026 13:30:00 GMT</pubDate>
  <description><![CDATA[<p>A <strong>research</strong> summary.</p>]]></description>
  <dc:creator>Ada Rivera</dc:creator></item>
</channel></rss>""".encode()
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://example.org/blog/">
  <entry><title>Experiments &amp; results</title>
  <link rel="self" href="entries/1"/><link href="results#section"/>
  <published>2026-11-25T13:15:00Z</published><updated>2026-11-26T13:15:00Z</updated>
  <summary type="html">&lt;p&gt;New results&lt;/p&gt;</summary>
  <author><name>Rae Smith</name><uri>https://example.org/rae</uri></author>
  </entry>
</feed>"""
INDEX = """<a href="/blog/">Blog homepage</a>
  <a href="/blog/tags/models">Tags</a>
  <a href="/blog/2026-11-26-team">People</a>
  <a href="/blog/2026-11-23-older">Older report</a>
  <a href="https://elsewhere.example/blog/2026-11-28-external">External report</a>
  <a href="/blog/2026-11-25-new-results?utm_source=home#results"><h2>New <em>Results</em></h2></a>
  <a href="/blog/2026-11-25-new-results">Duplicate report</a>
  <a href="/blog/2026-11-24-independent-evaluation"></a>
  <li><a href="/blog/archived-report">Archived report</a> <time datetime="2026-11-22">Nov 22</time></li>
  <li><a href="/blog/undated">Undated report</a></li>"""
BODY = "We evaluate a novel inference method under reproducible research conditions. " * 12
ARTICLE = f"""<!doctype html><html><head><title>Window title</title>
  <meta property="og:title" content="Research Blog">
  <meta name="author" content="Ada Rivera"><meta name="citation_author" content="Rae Smith">
  <meta property="article:published_time" content="2026-11-25T11:00:00-08:00">
  <meta name="description" content="An inference experiment">
</head><body><nav>navigation noise</nav>
<main><aside>aside noise</aside><article><header>header noise</header>
<h1>Experiment</h1><p>{BODY}</p><h2>Method</h2><p>{BODY}</p>
<h3>Evaluation</h3><p>perplexity</p><h4>Details</h4><p>measurements</p>
<script>script noise</script><style>style noise</style><nav>inner navigation noise</nav>
<noscript>noscript noise</noscript><h2>References</h2><p>{BODY * 3}</p>
<footer>footer noise</footer></article></main></body></html>""".encode()


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))

    def block_network(*args, **kwargs):
        pytest.fail("博客测试尝试访问网络")

    monkeypatch.setattr(blogs.socket, "getaddrinfo", block_network)


@pytest.mark.parametrize("url", [
    "file:///etc/hosts", "http://127.0.0.1", "http://192.168.1.1",
    "http://localhost", "https://printer.local", "http://[::1]",
    "http://[::ffff:127.0.0.1]", "http://169.254.1.1", "http://224.0.0.1",
    "https://example.org/a\n", "http://127.1", "https://example.org/" + "x" * 2048,
])
def test_public_url_rejects_invalid_targets(url):
    with pytest.raises(ValueError):
        blogs.validate_public_url(url)


def test_rejects_dns_result_before_connecting(monkeypatch):
    monkeypatch.setattr(blogs.socket, "getaddrinfo",
                        lambda *args, **kwargs: [(2, 1, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(ValueError, match="非公网"):
        blogs.fetch_blog_entries({"url": "https://example.org"})


def test_rss_and_atom():
    rss = blogs.parse_feed_entries(RSS, "https://example.org/feed")[0]
    assert rss == dict(url=ARTICLE_URL, title="Research Blog", published="2026-11-25",
                       summary="A research summary.", authors=["Ada Rivera"])
    atom = blogs.parse_feed_entries(ATOM, "https://example.org/feed")[0]
    assert atom == dict(url="https://example.org/blog/results", title="Experiments & results",
                        published="2026-11-25", summary="New results", authors=["Rae Smith"])


def test_html_index_filters_deduplicates_and_dates():
    posts = blogs.parse_html_index_entries(
        INDEX, "https://hazyresearch.stanford.edu/blog",
        link_pattern=r"/blog/20\d{2}-", exclude_pattern="/blog/.*-team")
    assert [post["title"] for post in posts] == ["New Results", "Independent Evaluation", "Older report"]
    assert [post["published"] for post in posts] == ["2026-11-25", "2026-11-24", "2026-11-23"]
    assert posts[0]["url"] == "https://hazyresearch.stanford.edu/blog/2026-11-25-new-results"
    wider = blogs.parse_html_index_entries(INDEX, "https://example.org/blog")
    assert [post["published"] for post in wider if post["title"] in {"Archived report", "Undated report"}] == [
        "2026-11-22", ""]


def test_fetch_auto_detects_feed_and_falls_back():
    base = "https://example.org/blog"
    source = {"url": base, "kind": "auto", "link_pattern": r"/blog/20\d{2}-"}
    html = ('<link rel="alternate" type="application/rss+xml" href="/feed.xml"/>' + INDEX).encode()

    def get(url, timeout):
        assert timeout == 15
        if url == base:
            return html
        assert url == "https://example.org/feed.xml"
        return gzip.compress(b"\xef\xbb\xbf" + RSS), {"Content-Encoding": "gzip"}

    assert blogs.fetch_blog_entries(source, http_get=get)[0]["url"] == ARTICLE_URL

    def fail_feed(url, timeout):
        if url == base:
            return html
        raise TimeoutError("feed timeout")

    assert blogs.fetch_blog_entries(source, http_get=fail_feed, limit=1)[0]["title"] == "People"
    assert blogs.fetch_blog_entries({"url": base, "kind": "rss"},
                                    http_get=lambda *_: RSS)[0]["url"] == ARTICLE_URL


def test_fetch_checks_decompressed_size():
    raw = gzip.compress(b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match="5 MiB"):
        blogs.fetch_blog_entries({"url": ARTICLE_URL}, http_get=lambda *_: raw)


def test_extract_article_preserves_sections():
    article = blogs.extract_blog_article(ARTICLE.decode(), ARTICLE_URL)
    assert article["title"] == "Research Blog"
    assert article["authors"] == ["Ada Rivera", "Rae Smith"]
    assert article["published"] == "2026-11-25"
    assert article["summary"] == "An inference experiment"
    body = article["body_text"]
    assert "noise" not in body
    for heading in ("# Experiment", "## Method", "### Evaluation", "#### Details"):
        assert heading in body.splitlines()
    assert "\n\n" in body


def _mock_ollama(monkeypatch, *, available=True, fail_after=None):
    from app.backend import config
    from indexer import search

    calls = []
    monkeypatch.setattr(config.config.llm, "embed_model", "bge-m3")
    monkeypatch.setattr(search, "resolve_embed_url", lambda: "http://localhost:11434")
    monkeypatch.setattr(embed_limits, "guard_backend", lambda *_: None)
    monkeypatch.setattr(embed_limits, "detect_backend", lambda base, timeout: (
        embed_limits.Backend("ollama", "/api/embeddings") if available
        else embed_limits.Backend("unavailable", error="Ollama offline")))

    def post(url, payload, timeout):
        assert url == "http://localhost:11434/api/embeddings"
        assert payload["model"] == "bge-m3"
        calls.append(payload["prompt"])
        if fail_after is not None and len(calls) > fail_after:
            return {}
        return {"embedding": [0.125] * 1024}

    monkeypatch.setattr(embed_limits, "_post", post)
    return calls


def test_ingest_fulltext_fts_vector_and_duplicate(tmp_path, monkeypatch):
    calls = _mock_ollama(monkeypatch)
    result = blogs.ingest_blog_article(
        ARTICLE_URL + "?utm_source=rss#section", source_name="Example Lab", data_dir=tmp_path,
        http_get=lambda *_: ARTICLE)
    assert result["result"] == "added" and result["embed_status"] == "ok"
    assert result["url"] == ARTICLE_URL
    pid = result["paper_id"]
    assert re.fullmatch(r"blog:example-org:[a-f0-9]{10}", pid)
    assert result["total_chunks"] > result["embedded_chunks"] == len(calls) > 0
    assert not any("References" in text for text in calls)
    path = Path(result["local_txt"])
    assert path.parent == tmp_path / "papers" and b"\r" not in path.read_bytes()
    assert "# Experiment" in path.read_text()

    with closing(sqlite3.connect(tmp_path / "papers.db")) as conn:
        assert conn.execute("SELECT source, year, venue FROM papers WHERE id=?", (pid,)).fetchone() == (
            "blog", 2026, "Example Lab")
        assert conn.execute("SELECT count(*) FROM paper_authors").fetchone()[0] == 2
        assert conn.execute("SELECT DISTINCT model,dim,length(vector) FROM embeddings").fetchall() == [
            ("bge-m3", 1024, 2048)]
        assert conn.execute(
            "SELECT paper_id FROM chunks_fts WHERE chunks_fts MATCH 'perplexity'").fetchone() == (pid,)
        assert conn.execute(
            "SELECT paper_id FROM papers_fts WHERE papers_fts MATCH 'research'").fetchone() == (pid,)
    paper = library.list_papers(source="blog")["papers"][0]
    assert paper["has_fulltext"] is True and paper["vector"]["semantic_ok"] is True
    detail = library.get_paper(pid)
    assert detail["meta"]["local_txt"] == str(path)
    assert detail["meta"]["chunk_basis"] == "fulltext"
    duplicate = blogs.ingest_blog_article(
        ARTICLE_URL, http_get=lambda *_: pytest.fail("重复文章应在网络请求前返回"))
    assert duplicate == dict(result, result="duplicate")


@pytest.mark.parametrize("available,fail_after,status,count", [
    (False, None, "unavailable", 0), (True, 1, "partial", 1),
])
def test_ingest_preserves_fulltext_when_embedding_fails(monkeypatch, available, fail_after, status, count):
    _mock_ollama(monkeypatch, available=available, fail_after=fail_after)
    result = blogs.ingest_blog_article(ARTICLE_URL, http_get=lambda *_: ARTICLE)
    assert result["embed_status"] == status and result["embedded_chunks"] == count
    assert result["total_chunks"] > count
    paper = library.list_papers()["papers"][0]
    assert paper["has_fulltext"] and not paper["vector"]["semantic_ok"]


def test_concurrent_ingest_checks_again_after_fetch(tmp_path):
    barrier = Barrier(2, timeout=5)

    def get(url, timeout):
        barrier.wait()
        return ARTICLE

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(blogs.ingest_blog_article, ARTICLE_URL, embed=False, http_get=get)
                   for _ in range(2)]
        results = [future.result() for future in futures]
    assert {result["result"] for result in results} == {"added", "duplicate"}
    assert len({result["paper_id"] for result in results}) == 1
    with closing(sqlite3.connect(tmp_path / "papers.db")) as conn:
        assert conn.execute("SELECT count(*) FROM papers").fetchone() == (1,)


@pytest.fixture
def client():
    app = FastAPI()
    blog_api.register_blog_routes(app)
    with TestClient(app) as test_client:
        yield test_client


def test_source_crud_and_presets(client, tmp_path):
    initial = client.get(SOURCES).json()
    assert initial["total_sources"] == initial["enabled_sources"] == 9
    assert {s["id"] for s in initial["sources"]} == {s["id"] for s in blogs.DEFAULT_BLOG_SOURCES}
    assert all(s["is_preset"] for s in initial["sources"])
    assert initial["posts"] == [] and not (tmp_path / "papers.db").exists()
    body = dict(name=" My lab ", url="https://example.org/blog", kind="html", enabled=False)
    created = client.post(SOURCES, json=body).json()["source"]
    sid = created["id"]
    assert created["name"] == "My lab" and not created["is_preset"]
    assert client.post(SOURCES, json=body).status_code == 409
    for invalid in (dict(body, name=" "), dict(body, url="http://localhost"), dict(body, link_pattern="[")):
        assert client.post(SOURCES, json=invalid).status_code == 422
    updated = client.put(f"{SOURCES}/{sid}", json=dict(
        name="Updated", url="https://example.org/new", enabled=True, category="world_model_3d",
        kind="auto", link_pattern="/new/", exclude_pattern="/new/archive/")).json()["source"]
    assert updated["name"] == "Updated" and updated["enabled"] is True
    assert updated["url"] == "https://example.org/new" and updated["exclude_pattern"] == "/new/archive/"
    preset = initial["sources"][0]
    assert client.put(f"{SOURCES}/{sid}", json={"url": preset["url"]}).status_code == 409
    missing = f"{SOURCES}/missing"
    assert client.put(missing, json={"enabled": False}).status_code == 404
    assert client.delete(missing).status_code == 404
    assert client.delete(f'{SOURCES}/{preset["id"]}').status_code == 200
    assert client.get(SOURCES).json()["total_sources"] == 9
    reset = client.post(f"{SOURCES}/reset-presets").json()
    assert reset["added"] == 1 and len(reset["sources"]) == 10
    assert next(s for s in reset["sources"] if s["id"] == sid) == updated
    assert client.post(f"{SOURCES}/reset-presets").json()["added"] == 0


def test_scan_and_ingest_routes(client, monkeypatch, tmp_path):
    from app.backend.project_papers import PaperShelfStore
    from app.backend.research_projects import ProjectStore

    initial = client.get(SOURCES).json()["sources"]
    for source in initial[2:]:
        assert client.put(f'{SOURCES}/{source["id"]}', json={"enabled": False}).status_code == 200
    good, bad = initial[:2]
    barrier = Barrier(2, timeout=5)

    def scan(source, *, limit):
        assert limit == 8
        barrier.wait()
        if source["id"] == bad["id"]:
            raise TimeoutError("模拟订阅源超时")
        return blogs.parse_feed_entries(RSS, source["url"], limit)

    monkeypatch.setattr(blog_api, "fetch_blog_entries", scan)
    response = client.post(SCANS)
    assert response.status_code == 200
    report = response.json()
    assert (report["scanned"], report["succeeded"], report["failed"], report["new_posts"]) == (2, 1, 1, 1)
    failed = report["results"][1]
    assert failed == dict(source_id=bad["id"], name=bad["name"], ok=False, count=0, error="模拟订阅源超时")
    failed_source = next(s for s in report["sources"] if s["id"] == bad["id"])
    assert failed_source["last_scanned_at"] > 0 and failed_source["last_status"] == "error"
    assert failed_source["last_error"] == failed["error"]
    assert not report["posts"][0]["in_library"] and report["posts"][0]["paper_id"] is None
    assert not (tmp_path / "papers.db").exists()
    assert client.post(SCANS, json={"source_id": "missing"}).status_code == 404
    assert client.post(SCANS, json={"limit_per_source": 21}).status_code == 422
    monkeypatch.setattr(blog_api, "fetch_blog_entries",
                        lambda source, *, limit: blogs.parse_feed_entries(RSS, source["url"], limit))
    repeat = client.post(SCANS, json={"source_id": good["id"], "limit_per_source": 1}).json()
    assert repeat["scanned"] == repeat["succeeded"] == 1 and repeat["new_posts"] == 0

    project = ProjectStore().create(dict(request_id="1" * 32, title="测试项目", objective="跟踪博客"))
    monkeypatch.setattr(blogs, "_http_get", lambda url, timeout: (ARTICLE, {}, url))
    result = client.post(INGEST, json=dict(url=ARTICLE_URL, source_name=good["name"],
                                          embed=False, project_id=project["id"])).json()
    assert result["result"] == "added" and result["embed_status"] == "skipped"
    assert result["shelf"]["status"] == "ok"
    assert PaperShelfStore().list(project["id"])["items"][0]["paper_id"] == result["paper_id"]
    post = client.get(SOURCES).json()["posts"][0]
    assert post["in_library"] and post["paper_id"] == result["paper_id"]
    missing = client.post(INGEST, json=dict(url=ARTICLE_URL, embed=False, project_id="2" * 32)).json()
    assert missing["result"] == "duplicate" and missing["shelf"]["status"] == "unavailable"
    assert client.post(INGEST, json={"url": "http://localhost"}).status_code == 422
    monkeypatch.setattr(blogs, "_http_get", lambda url, timeout: (b"<p>short</p>", {}, url))
    assert client.post(INGEST, json={"url": ARTICLE_URL + "-short"}).status_code == 422
    assert client.delete(f'{SOURCES}/{good["id"]}').status_code == 200
    assert client.get(SOURCES).json()["posts"] == []
    assert library.get_paper(result["paper_id"])["has_fulltext"] is True


def _save_posts(*posts):
    with blog_api._state() as conn, conn:
        conn.executemany(
            "INSERT INTO blog_posts (url,source_id,source_name,title,published,summary,fetched_at) "
            "VALUES (:url,'fixture','Lab Notes',:title,:published,:summary,:fetched_at)", posts)


def _post(name, title, age=0, summary="", fetched_at=1):
    return dict(url=f"https://example.org/{name}", title=title, summary=summary,
                published=(date.today() - timedelta(days=age)).isoformat(), fetched_at=fetched_at)


def test_recommendations_rank_active_directions_and_project_matches(tmp_path):
    from app.backend.project_directions import DirectionStore
    from app.backend.research_projects import ProjectStore

    projects = ProjectStore()
    project = projects.create(dict(request_id="1" * 32, title="Robotics", objective="humanoid actuators"))
    archived = projects.create(dict(request_id="2" * 32, title="Astrophysics", objective="Galaxy surveys"))
    direction = dict(tag="视觉定位", description="三维重建",
                     lanes=[dict(query="loop closure", query_en="SLAM mapping", note="photometric")])
    with projects.connection() as conn:
        DirectionStore._prepare(conn)
        drafts = [(project["id"], 1, "active", {"directions": [direction]}),
                  (project["id"], 2, "draft", {"directions": [dict(direction, tag="Astrobiology")]}),
                  (archived["id"], 1, "active", {"directions": [dict(direction, tag="Geochemistry")]})]
        conn.executemany("INSERT INTO project_directions (project_id,version,status,body,source,created_at) "
                         "VALUES (?,?,?,?,'user',0)",
                         [(pid, version, status, json.dumps(body)) for pid, version, status, body in drafts])
        conn.execute("UPDATE research_projects SET status='archived' WHERE id=?", (archived["id"],))

    english = _post("mapping", "SLAM Mapping with Loop Closure", 100, "Photometric optimization")
    chinese = _post("vision", "三维重建系统更新", 55)
    project_post = _post("robotics", "Robotics: humanoid actuators", 3)
    fallbacks = [_post("new", "Astrobiology and Geochemistry", fetched_at=2),
                 _post("recent", "New Astrophysics Results"),
                 _post("older", "Project Update", 1, "A SLAM update")]
    note_post = _post("note", "Photometric refinement", 45)
    _save_posts(english, chinese, project_post, *fallbacks, note_post)
    with closing(sqlite3.connect(tmp_path / "papers.db")) as conn, conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY,url TEXT)")
        conn.execute("INSERT INTO papers VALUES ('paper-1',?)", (english["url"],))

    before = {path: path.read_bytes() for path in tmp_path.glob("*.db")}
    result = blog_api.recommend_blog_posts(limit=100)
    assert result["status"] == "ok" and result["reason"] == ""
    items = result["items"]
    expected = [english, chinese, note_post, project_post, *fallbacks]
    assert [item["url"] for item in items] == [post["url"] for post in expected]
    assert items[0] == dict(url=english["url"], source_id="fixture", source_name="Lab Notes",
                            title=english["title"], published=english["published"], summary=english["summary"],
                            in_library=True, paper_id="paper-1", score=13.75, matched_project="Robotics",
                            matched_project_id=project["id"], matched_direction="视觉定位",
                            match_reason="命中课题「Robotics」方向「视觉定位」· closure, loop, mapping")
    assert items[1]["matched_direction"] == items[2]["matched_direction"] == "视觉定位"
    assert items[3]["matched_project_id"] == project["id"] and items[3]["matched_direction"] == ""
    assert items[3]["match_reason"].startswith("命中课题「Robotics」· ")
    for item in items[4:]:
        assert item["matched_project"] == item["matched_project_id"] == item["matched_direction"] == ""
        assert item["match_reason"] == "最新科研博客动态"
        assert item["in_library"] is False and item["paper_id"] is None
    assert blog_api.recommend_blog_posts(limit=0)["items"] == items[:1]
    assert {path: path.read_bytes() for path in tmp_path.glob("*.db")} == before


@pytest.mark.parametrize("state", ["missing", "no_table", "empty"])
def test_recommendations_never_initialize_databases(tmp_path, state):
    if state == "no_table":
        with closing(sqlite3.connect(tmp_path / "assistant_state.db")) as conn:
            conn.execute("CREATE TABLE unrelated (id INTEGER)")
    elif state == "empty":
        _save_posts()
    before = {path: path.read_bytes() for path in tmp_path.glob("*.db")}
    assert blog_api.recommend_blog_posts(read_only=True) == dict(status="ok", items=[], reason="尚未扫描科研博客")
    assert {path: path.read_bytes() for path in tmp_path.glob("*.db")} == before


@pytest.mark.parametrize("has_projects_db", [False, True])
def test_recommendation_route_validates_limit_and_falls_back_to_recency(client, tmp_path, has_projects_db):
    from app.backend.research_projects import ProjectStore

    assert client.get(RECOMMENDATIONS).json()["items"] == []
    assert list(tmp_path.glob("*.db")) == []
    if has_projects_db:
        ProjectStore().create(dict(request_id="3" * 32, title="Robotics", objective="Actuators"))
    _save_posts(_post("old", "Robotics", 10), *[
        _post(f"recent-{i}", "Library updates", fetched_at=i) for i in range(22)])
    result = client.get(RECOMMENDATIONS, params={"limit": 1})
    assert result.status_code == 200
    assert [post["url"] for post in result.json()["items"]] == ["https://example.org/recent-21"]
    assert result.json()["items"][0]["match_reason"] == "最新科研博客动态"
    assert len(client.get(RECOMMENDATIONS).json()["items"]) == 6
    assert len(blog_api.recommend_blog_posts(limit=21)["items"]) == 20
    for invalid in (0, 21, "bad"):
        assert client.get(RECOMMENDATIONS, params={"limit": invalid}).status_code == 422
    assert (tmp_path / "research_projects.db").exists() is has_projects_db
    assert not (tmp_path / "papers.db").exists()


def test_scan_blogs_if_stale_only_fetches_when_due(monkeypatch, tmp_path):
    calls = []

    def fetch(source, *, limit):
        calls.append((source["id"], limit))
        return []

    monkeypatch.setattr(blog_api, "fetch_blog_entries", fetch)
    no_sources = dict(status="skipped", reason="no_enabled_sources")
    assert blog_api.scan_blogs_if_stale() == no_sources
    assert not list(tmp_path.glob("*.db"))
    with blog_api._state() as conn, conn:
        conn.execute("UPDATE blog_sources SET enabled=0")
        source_id = conn.execute("SELECT id FROM blog_sources LIMIT 1").fetchone()[0]
    assert blog_api.scan_blogs_if_stale() == no_sources
    with blog_api._state() as conn, conn:
        conn.execute("UPDATE blog_sources SET enabled=1,last_scanned_at=? WHERE id=?", (time.time(), source_id))
    assert blog_api.scan_blogs_if_stale() == dict(status="skipped", reason="recent")
    assert calls == []
    with blog_api._state() as conn, conn:
        conn.execute("UPDATE blog_sources SET last_scanned_at=? WHERE id=?", (time.time() - 7200, source_id))
    report = blog_api.scan_blogs_if_stale(min_interval_hours=1, limit_per_source=3)
    assert report["status"] == "ok" and report["scanned"] == report["succeeded"] == 1
    assert calls == [(source_id, 3)]
    assert blog_api.scan_blogs_if_stale()["reason"] == "recent"


def test_daily_blog_check_throttles_after_failure_and_runs_in_thread(monkeypatch, caplog):
    now = 100.0
    calls = []

    def scan(*, min_interval_hours):
        calls.append((min_interval_hours, get_ident()))
        if len(calls) == 1:
            raise RuntimeError("fixture failure")

    monkeypatch.setattr(blog_api, "scan_blogs_if_stale", scan)
    monkeypatch.setattr(proactive_scheduler, "_last_daily_blog_scan_ts", None)
    monkeypatch.setattr(proactive_scheduler, "time", SimpleNamespace(monotonic=lambda: now))

    async def checks():
        nonlocal now
        await proactive_scheduler._maybe_run_daily_blogs()
        now += 12 * 3600 - 1
        await proactive_scheduler._maybe_run_daily_blogs()
        assert len(calls) == 1
        now += 1
        await proactive_scheduler._maybe_run_daily_blogs()

    asyncio.run(checks())
    assert len(calls) == 2
    assert all(interval == 12.0 and thread != get_ident() for interval, thread in calls)
    assert "定时博客扫描失败: RuntimeError: fixture failure" in caplog.text


def test_daily_blog_check_handles_timeout(monkeypatch, caplog):
    deadlines = []

    async def expire(work, *, timeout):
        deadlines.append(timeout)
        await asyncio.wait_for(work, timeout=0)

    monkeypatch.setattr(proactive_scheduler, "_last_daily_blog_scan_ts", None)
    monkeypatch.setattr(proactive_scheduler, "asyncio", SimpleNamespace(wait_for=expire, to_thread=asyncio.to_thread))
    asyncio.run(proactive_scheduler._maybe_run_daily_blogs())
    assert deadlines == [45.0]
    assert "定时博客扫描失败: TimeoutError" in caplog.text


@pytest.mark.parametrize("redirect", [False, True])
def test_native_http_reader_without_external_network(monkeypatch, redirect):
    consumer, producer = blogs.socket.socketpair()
    with consumer, producer:
        if redirect:
            producer.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/\r\n"
                             b"Content-Length: 0\r\nConnection: close\r\n\r\n")
        else:
            payload = gzip.compress(RSS)
            headers = (f"HTTP/1.1 200 OK\r\nContent-Length: {len(payload)}\r\n"
                       "Content-Type: application/rss+xml\r\nContent-Encoding: gzip\r\n"
                       "Connection: close\r\n\r\n").encode()
            producer.sendall(headers + payload)
        monkeypatch.setattr(blogs, "_connect_public", lambda *_: consumer)
        if redirect:
            with pytest.raises(ValueError, match="非公网"):
                blogs.fetch_blog_entries({"url": "http://example.org/feed"})
        else:
            assert blogs.fetch_blog_entries({"url": "http://example.org/feed"})[0]["url"] == ARTICLE_URL
            assert b"User-Agent: ResearchAssistant/1.0 (+local)\r\n" in producer.recv(4096)
