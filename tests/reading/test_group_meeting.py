"""离线验证组会候选、课题方向、已有笔记和原文溯源。"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event

import pytest

from db import connect
from mcp_server.state import add_feedback, add_note, connect_state
from reading import group_meeting as meeting
from reading.llm import Caller
from tests.reading.fakes import FakeCaller, StreamClient


BODY = "2611.26516v2"
ABSTRACT = "2611.26517"
METHOD = "The encoder represents each graph with 32 features."
RESULT = "On GraphBench, the graph encoder reached 91.5% accuracy versus 85.2% for Linear."


@pytest.fixture
def library(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection, Path]]:
    """构造既有全文也有摘要索引块的本机库及独立状态库。"""
    with closing(connect(str(tmp_path / "papers.db"))) as papers, closing(
        connect_state(tmp_path / "assistant_state.db")
    ) as state:
        with papers:
            papers.executemany("INSERT INTO papers(id,title,abstract,year,meta_json) VALUES (?,?,?,?,?)", [
                (BODY, "Graph Encoder", "Graph learning studies a compact encoder.", 2026,
                 '{"chunk_basis":"fulltext","published":"2026-11-15"}'),
                (ABSTRACT, "Graph Learning Survey", "The survey compares graph learning methods.", 2026,
                 '{"chunk_basis":"api"}'),
                ("off", "Disabled Paper", "", 2026, "{}"),
                ("hidden", "Hidden Paper", "", 2026, "{}"),
                ("metadata", "Metadata Only", "", 2026, "{}"),
            ])
            papers.executemany("INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (?,?,?,?,?)", [
                (1, BODY, 0, "Method", METHOD),
                (2, BODY, 1, "Results", RESULT),
                (3, ABSTRACT, 0, "", "Graph Learning Survey\nThe survey compares graph learning methods."),
            ])
        path = tmp_path / "research_projects.db"
        direction = {"directions": [{"tag": "图学习", "description": "比较图模型的准确率。",
                                      "lanes": [{"query_en": "graph learning"}]}]}
        with closing(sqlite3.connect(path)) as projects, projects:
            projects.execute("CREATE TABLE research_projects(id,title,status,created_at)")
            projects.execute("CREATE TABLE project_directions(project_id,status,version,body)")
            projects.executemany("INSERT INTO research_projects VALUES (?,?,?,?)",
                                 [("p1", "图模型", "active", 1), ("p2", "归档", "archived", 2)])
            projects.executemany("INSERT INTO project_directions VALUES (?,?,?,?)", [
                ("p1", "active", 2, json.dumps(direction)), ("p1", "draft", 3, json.dumps(direction)),
                ("p2", "active", 4, json.dumps(direction)),
            ])
        yield papers, state, path


def test_feedback_latest_notes_and_directions(library: tuple) -> None:
    """依最新标记过滤，复用已保存笔记并随快照保留方向版本和正文块。"""
    papers, state, directions = library
    add_feedback(state, "off", "meeting", ts="2026-11-28T10:00:00Z")
    add_feedback(state, "off", "meeting", on=False, ts="2026-11-28T10:01:00Z")
    add_feedback(state, BODY, "meeting", ts="2026-11-28T09:00:00Z")
    add_feedback(state, "arxiv:" + BODY, "meeting", ts="2026-11-28T09:01:00Z")
    add_feedback(state, ABSTRACT, "meeting", ts="2026-11-27T09:00:00Z")
    add_feedback(state, "hidden", "meeting", ts="2026-11-28T11:00:00Z")
    add_feedback(state, "hidden", "hidden")
    add_feedback(state, "removed-from-library", "meeting", ts="2026-11-28T12:00:00Z")
    add_note(state, BODY, "four-part", '{"method": "旧笔记"}')
    add_note(state, BODY, "four-part", '{"method": "使用图编码器"}', {"run_id": "note-run"})
    add_note(state, "arxiv:2611.26516", "deep-dive", "基于未标明版本的精读笔记")

    packet = meeting.build_packet(papers, state, project_id="p1", directions_path=directions, use_llm=False)
    assert packet["paper_ids"] == [BODY, ABSTRACT]
    assert packet["mode"] == "notes_only"
    scope = packet["verification_scope"]
    assert scope["reading_depths"] == {BODY: "body", ABSTRACT: "abstract_only"}
    assert scope["directions"] == [{"tag": "图学习", "project_id": "p1", "version": 2}]
    assert scope["directions_matched"] is True
    assert any("库" in gap and "removed-from-library" in gap for gap in scope["gaps"])
    first, second = packet["papers"]
    assert first["reused_notes"] == ["four-part", "deep-dive"]
    assert first["notes"][0]["provenance"] == {"run_id": "note-run"}
    assert first["notes"][1]["version_unconfirmed"] is True
    assert first["key_results"][0]["chunk_id"] == 2 and first["key_results"][0]["quote"] == RESULT
    assert first["key_results"][0]["preview"] is True
    assert second["key_results"] == []
    assert all(20 <= sum(paper["time_plan"].values()) <= 30 for paper in (first, second))
    assert sum(sum(paper["packet_time_plan"].values()) for paper in (first, second)) + 2 == 25

    markdown = meeting.render_markdown(packet)
    slides = meeting.render_slides_outline(packet)
    assert "使用图编码器" in markdown and "旧笔记" not in markdown
    assert "91.5%" in markdown and "块 #2" in markdown
    assert len(slides.split("\n\n---\n\n")) == 9
    assert "## 核实范围" in markdown and "讨论与启发" in slides
    assert meeting.save_packet(state, packet) == packet["packet_id"]
    assert meeting.get_packet(state, packet["packet_id"]) == packet
    assert meeting.list_packets(state, "p1", 1)[0]["paper_ids"] == [BODY, ABSTRACT]
    assert meeting.list_packets(state, "p2") == []


def test_model_accepts_only_real_same_paper_quotes(library: tuple, tmp_path: Path) -> None:
    """保留逐字核对成功的结果，扔掉伪造数字及别篇块。"""
    papers, state, directions = library
    data = dict(
        why_present="可以讨论图基准上的对照设计。",
        problem_and_method=[
            dict(chunk_id=1, quote=METHOD),
            dict(chunk_id=3, quote=METHOD),
            dict(chunk_id=3, quote="The survey compares graph learning methods."),
        ],
        key_results=[dict(chunk_id=2, quote=RESULT.replace("91.5", "99.9")),
                     dict(chunk_id="#2", quote=RESULT, section="错误章节")],
        discussion_questions=["【判断】对照是否使用相同的训练预算？", "【建议】是否补一次独立测试？"],
        project_relevance="【判断】图基准可帮助讨论方向中的对照设计。",
    )
    fake = StreamClient([{"text": "\n```json\n" + json.dumps(data, ensure_ascii=False) + "\n```"}])
    caller = Caller(fake, tmp_path / "assistant_state.db", "test", budget_tokens=40_000)
    packet = meeting.build_packet(papers, state, ["arxiv:2611.26516"], directions_path=directions, caller=caller)
    first = packet["papers"][0]
    assert packet["mode"] == "llm" and packet["model"] == fake.model
    assert first["paper_id"] == BODY and first["version"] == 2
    assert first["key_results"] == [
        dict(text="【作者】" + RESULT, chunk_id=2, section="Results", quote=RESULT, quote_verified=True),
    ]
    assert "2 条未通过" in first["model_note"]
    assert sum(item["quote"] == METHOD for item in first["problem_and_method"]) == 1
    assert "99.9" not in meeting.render_markdown(packet)
    assert first["discussion_questions"] == data["discussion_questions"]
    assert first["project_relevance"] == data["project_relevance"]
    assert "图学习" in fake.requests[0][1]


@pytest.mark.parametrize("chunk_id", ["807", "#1", None])
def test_model_keeps_questions_and_numeric_results_from_method(library: tuple, chunk_id) -> None:
    papers, state, directions = library
    raw = "Table 1: Fast-JEPA reaches the high-\nest score of 96.50% at 10.88 ms."
    result = raw.replace("high-\nest", "highest")
    abstract = "The abstract reports 72.40% for another setup."
    references = "The referenced method reports 97% accuracy."
    with papers:
        papers.executemany("INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (?,?,?,?,?)", [
            (807, BODY, 2, "3. Method", raw),
            (808, BODY, 3, "Abstract", abstract),
            (809, BODY, 4, "References", references),
        ])
    data = dict(
        problem_and_method=[],
        key_results=[dict(chunk_id=chunk_id, quote=result), dict(chunk_id=808, quote=abstract),
                     dict(chunk_id=809, quote=references)],
        discussion_questions=[
            dict(question="【判断】结果表的延迟是否含预处理？", type="判断"),
            dict(text="消融实验应补跑哪项控制变量？", type="建议"),
        ],
    )
    packet = meeting.build_packet(
        papers, state, [BODY], directions_path=directions, caller=FakeCaller([json.dumps(data)]),
    )
    first = packet["papers"][0]
    assert first["mode"] == "llm"
    assert first["key_results"] == [
        dict(text="【作者】" + result, chunk_id=807, section="3. Method", quote=result, quote_verified=True),
    ]
    assert first["discussion_questions"] == [
        "【判断】结果表的延迟是否含预处理？",
        "【建议】消融实验应补跑哪项控制变量？",
    ]


def test_packet_keeps_paper_order_when_model_requests_overlap(library: tuple) -> None:
    papers, state, directions = library
    both_started = Barrier(2)
    second_completed = Event()

    class OutlineCaller:
        def call(self, name, system, user, **kwargs):
            payload = json.loads(user)
            both_started.wait(timeout=5)
            if payload["title"] == "Graph Encoder":
                assert second_completed.wait(timeout=5)
                quote = METHOD
                chunk_id = 1
            else:
                quote = payload["abstract"]
                chunk_id = None
                second_completed.set()
            return {"text": json.dumps(dict(
                problem_and_method=[dict(chunk_id=chunk_id, quote=quote)], key_results=[],
                discussion_questions=[dict(question="【判断】消融实验是否控制了训练预算？", type="判断")],
            ))}

    packet = meeting.build_packet(papers, state, [BODY, ABSTRACT], directions_path=directions, caller=OutlineCaller())
    assert packet["paper_ids"] == [BODY, ABSTRACT]
    assert packet["mode"] == "llm"
    assert [paper["problem_and_method"][0]["chunk_id"] for paper in packet["papers"]] == [1, None]
    assert all(paper["discussion_questions"] == ["【判断】消融实验是否控制了训练预算？"]
               for paper in packet["papers"])


def test_model_failure_and_metadata_only(library: tuple, tmp_path: Path) -> None:
    """预算或模型错误可回退，纯元数据仍能形成诚实的备课占位。"""
    papers, state, directions = library
    fake = StreamClient([RuntimeError("offline")])
    caller = Caller(fake, tmp_path / "assistant_state.db", "test", budget_tokens=40_000)
    packet = meeting.build_packet(papers, state, [BODY, "metadata"], project_id="p2",
                                  directions_path=directions, caller=caller)
    assert packet["mode"] == "notes_only"
    assert "模型调用失败" in packet["papers"][0]["model_note"]
    assert packet["papers"][1]["reading_depth"] == "metadata_only"
    assert packet["papers"][1]["project_relevance"] == "未配置课题方向"
    assert len(fake.requests) == 1
    with pytest.raises(LookupError, match="组会候选"):
        meeting.build_packet(papers, state, use_llm=False)
    with pytest.raises(ValueError, match="1 至 8"):
        meeting.build_packet(papers, state, [], use_llm=False)
