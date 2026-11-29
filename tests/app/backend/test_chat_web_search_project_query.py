"""从已绑定会话验证联网检索式、博客降级和注入模型的资料。"""
import asyncio
import json
import sqlite3
from unittest.mock import Mock

import pytest

from app.backend import blog_api, chat, personal_memory
from app.backend.project_chat import create_project_session
from app.backend.project_directions import DirectionStore
from app.backend.research_projects import ProjectStore
from app.backend.session import SessionStore


PID = "a" * 32
SID = "b" * 32
TITLE = "Coding World Model Project"
QUESTION = "请你帮我梳理一下最近这个方向做的最好的方法和论文"
QUERY = "coding world model"
PAPER = {
    "title": "Coding World Models",
    "url": "https://arxiv.org/abs/2611.01234",
    "source": "arXiv",
    "snippet": "Abstract",
}
BLOG = {
    "title": "Plato's Key",
    "url": "https://hazyresearch.stanford.edu/blog/platos-key",
    "source": "科研博客 · Hazy Research",
    "snippet": "Coding agents learn a world model.",
    "ccf": None,
}


def _direction(tag, query):
    return {"tag": tag, "description": tag, "lanes": [{"query_en": query}]}


def _run_stream():
    async def collect():
        return [json.loads(chunk.decode().split("data: ", 1)[1])
                async for chunk in chat.stream_chat_response(SID, QUESTION, web_search=True)]

    return {event["type"]: event for event in asyncio.run(collect())}


@pytest.fixture
def project_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    projects = ProjectStore()
    projects.create({"request_id": PID, "title": TITLE, "objective": "评估编程智能体"})
    directions = DirectionStore(projects)
    directions.create_draft(
        PID, {"directions": [_direction("编程智能体", QUERY),
                             _direction("三维场景", "3D scene reconstruction")]},
        source="user", request_id="c" * 32,
    )
    directions.confirm(PID, 1, 1)
    directions.create_draft(PID, {"directions": [_direction("未确认", "draft topic")]},
                            source="user", request_id="d" * 32)
    sessions = SessionStore(tmp_path / "sessions")
    create_project_session(sessions, {"project_id": PID, "request_id": SID})
    monkeypatch.setattr(chat, "get_store", lambda: sessions)
    monkeypatch.setattr(chat, "retrieve_sources_detailed",
                        lambda *a, **kw: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "build_skill_catalog_prompt", lambda: "")
    monkeypatch.setattr(personal_memory, "personal_context",
                        lambda: ("个人背景\n", {"state": "used"}))
    model = Mock(side_effect=lambda *a, **kw: iter([{"text": "回答"}]))
    monkeypatch.setattr(chat, "iter_reply_deltas", model)
    online = Mock(return_value={"status": "ok", "query": QUERY, "provider": "arxiv",
                                "results": [PAPER]})
    cache = Mock(return_value=[dict(BLOG, url=PAPER["url"]), BLOG])
    monkeypatch.setattr(chat, "search_web", online)
    monkeypatch.setattr(chat, "_search_local_blog_posts", cache)
    return projects, online, cache, model


def test_active_direction_used_by_both_searches_and_visible_in_sse(project_chat):
    _, online, cache, model = project_chat
    events = _run_stream()
    online.assert_called_once_with(QUERY, provider="", ccf_only=False)
    cache.assert_called_once_with(QUERY, max_results=2)
    started = events["web_search_started"]
    assert started["query"] == QUERY and started["original_query"] == QUESTION
    assert "生效关注方向" in started["query_note"] and TITLE in started["query_note"]
    assert events["web_search"]["query_note"] == started["query_note"]
    assert events["web_search"]["results"] == [PAPER, BLOG]
    assert events["research_project"]["state"] == "used"
    assert events["personal_memory"]["state"] == "used"
    context = model.call_args.kwargs["context_text"]
    assert all(text in context for text in ("评估编程智能体", "个人背景", PAPER["url"], BLOG["url"]))
    assert model.call_args.args[0][-1]["content"] == QUESTION


def test_chinese_topic_match_prioritizes_the_relevant_active_direction(project_chat):
    assert chat._build_effective_web_query("最近三维场景的论文有哪些", PID, TITLE)[0] == (
        "3D scene reconstruction"
    )


@pytest.mark.parametrize("message", [
    "请查 3DGS 的新论文", "LoRA 有哪些进展", "world model 最新方法",
    "Transformer", "CityGML", "Blender", "VLM", "请查 2611.01234v2", "强化学习",
])
def test_explicit_topic_is_preserved(message, monkeypatch):
    store = Mock()
    monkeypatch.setattr(DirectionStore, "list", store)
    assert chat._build_effective_web_query(f" {message} ", PID, TITLE) == (message, "")
    store.assert_not_called()


@pytest.mark.parametrize("state", ["archived", "missing"])
def test_inactive_project_does_not_read_directions(project_chat, monkeypatch, state):
    projects, online, _, _ = project_chat
    if state == "archived":
        projects.update(PID, {"revision": 2, "status": "archived"})
    else:
        with projects.connection() as db:
            db.execute("DELETE FROM research_projects WHERE id=?", (PID,))
    store = Mock()
    monkeypatch.setattr(DirectionStore, "list", store)
    events = _run_stream()
    store.assert_not_called()
    online.assert_called_once_with(QUESTION, provider="", ccf_only=False)
    assert events["research_project"]["state"] == state
    assert events["web_search_started"] == {"type": "web_search_started", "query": QUESTION}


def test_direction_storage_failure_can_fall_back_to_project_title(monkeypatch):
    monkeypatch.setattr(DirectionStore, "list", Mock(side_effect=sqlite3.OperationalError))
    assert chat._build_effective_web_query(QUESTION, PID) == (QUESTION, "")
    query, note = chat._build_effective_web_query(QUESTION, PID, TITLE)
    assert query == TITLE and "课题名称" in note


def test_online_failure_is_reported_alongside_blog_fallback(project_chat):
    _, online, cache, model = project_chat
    online.return_value = {"status": "error", "query": QUERY, "error": "arXiv 超时",
                           "hint": "请检查网络"}
    cache.return_value = [BLOG]
    events = _run_stream()
    note = events["web_search_started"]["query_note"]
    assert events["web_search_warning"] == {
        "type": "web_search_warning", "query": QUERY, "error": "arXiv 超时",
        "hint": "请检查网络", "query_note": note,
    }
    assert events["web_search"] == {
        "type": "web_search", "status": "ok", "provider": "blog_cache",
        "query": QUERY, "results": [BLOG], "query_note": note,
    }
    assert BLOG["url"] in model.call_args.kwargs["context_text"]


def test_cache_matches_topics_and_breaks_score_ties_by_recency(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    posts = [
        ("old", "Plato's Key", BLOG["snippet"], "Hazy Research", "2026-11-01"),
        ("new", "Learning to Code", BLOG["snippet"], "BAIR", "2026-11-10"),
        ("unrelated", "Conference Announcement", "", "Coding World Model Lab", "2026-11-11"),
        ("substring", "Modeling Widespread Recoding", "", "Lil'Log", "2026-11-12"),
        ("zh", "三维场景的建模技巧", "", "BAIR", "2026-11-13"),
    ]
    with blog_api._state() as db, db:
        db.executemany(
            "INSERT INTO blog_posts(url,title,summary,source_name,published,source_id,fetched_at) "
            "VALUES (?,?,?,?,?,'test',0)",
            [(f"https://example.org/{slug}", title, summary, source, date)
             for slug, title, summary, source, date in posts],
        )
    results = chat._search_local_blog_posts("latest CODING world model")
    assert [post["title"] for post in results] == ["Learning to Code", "Plato's Key"]
    assert results[1] == dict(BLOG, url="https://example.org/old")
    assert chat._search_local_blog_posts("coding world model", max_results=1) == results[:1]
    assert [post["title"] for post in chat._search_local_blog_posts("最近三维场景论文")] == [
        "三维场景的建模技巧",
    ]


def test_cache_read_failure_is_empty(monkeypatch):
    monkeypatch.setattr(chat, "_read_cached_blog_posts", Mock(side_effect=sqlite3.OperationalError))
    assert chat._search_local_blog_posts(QUERY) == []


def test_web_context_labels_mixed_provenance_and_keeps_arxiv_template():
    arxiv = chat.build_web_context_text([PAPER])
    assert arxiv == chat.ARXIV_CONTEXT_TEMPLATE.format(
        n=1, blocks=f"[W1] {PAPER['title']}\n来源：{PAPER['url']}\n{PAPER['snippet']}")
    blog = chat.build_web_context_text([BLOG])
    assert "已跟踪的科研博客 · Hazy Research（本地缓存）" in blog
    assert BLOG["title"] in blog and BLOG["url"] in blog
    mixed = chat.build_web_context_text([PAPER, BLOG])
    assert f"[W1] {PAPER['title']}\n资料类型：arXiv 论文摘要" in mixed
    assert f"[W2] {BLOG['title']}\n资料类型：已跟踪的科研博客" in mixed
    assert "标题与 URL" in mixed and PAPER["url"] in mixed and BLOG["url"] in mixed
