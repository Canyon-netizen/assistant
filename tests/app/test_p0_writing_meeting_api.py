"""组会与 LaTeX 草稿路由的离线 HTTP 回执、历史及下载验收。"""
from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import group_meeting_api, latex_audit_api
from app.backend.research_projects import ProjectStore
from db import connect
from mcp_server.state import add_feedback, connect_state
from tests.reading.fakes import StreamClient


PACKETS = "/api/group-meeting/packets"
PACKET = "/api/group-meeting/packet"
AUDITS = "/api/latex/citation-audit"
PROJECT = "a" * 32
OTHER = "b" * 32
PAPER = "2611.26516v1"
QUOTE = "The encoder reached 91.5% accuracy on GraphBench."
DRAFT = r"The encoder reached 91.5\% accuracy on GraphBench \cite{paper}."
BIB = "@article{paper, title={Graph Encoders for Robust Prediction}, year=2026, eprint={2611.26516}}"


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Path]]:
    """使用产品路由、真实 SQLite 状态库和无网络的本机论文夹具。"""
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    with closing(connect(str(tmp_path / "papers.db"))) as papers, papers:
        papers.execute("INSERT INTO papers(id,title,year) VALUES (?,?,2026)",
                       (PAPER, "Graph Encoders for Robust Prediction"))
        papers.execute("INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (1,?,0,'Results',?)", (PAPER, QUOTE))
    with closing(connect_state()) as state:
        add_feedback(state, PAPER, "meeting")
    for pid in (PROJECT, OTHER):
        ProjectStore().create({"request_id": pid, "title": "图模型课题", "objective": "核对实验"})
    app = FastAPI()
    group_meeting_api.register_group_meeting_routes(app)
    latex_audit_api.register_latex_audit_routes(app)
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        yield client, tmp_path


def test_group_meeting_endpoints(api: tuple) -> None:
    """候选自动读取，快照可筛选、读取并向两种格式导出。"""
    client, _ = api
    assert client.get(PACKETS).json() == {"items": []}
    response = client.post(PACKET, json={"project_id": PROJECT, "title": "图模型组会", "use_llm": False})
    assert response.status_code == 200, response.text
    packet = response.json()
    assert packet["paper_ids"] == [PAPER] and packet["mode"] == "notes_only"
    assert packet["verification_scope"]["selection"] == "meeting_feedback"
    path = f"{PACKETS}/{packet['packet_id']}"
    assert client.get(path).json() == packet
    assert client.get(PACKETS, params={"project_id": PROJECT, "limit": 1}).json()["items"][0]["title"] == "图模型组会"
    assert client.get(PACKETS, params={"project_id": OTHER}).json() == {"items": []}
    for fmt, key in (("md", "markdown"), ("slides", "slides")):
        export = client.get(path + "/export", params={"format": fmt})
        assert export.status_code == 200 and export.text == packet[key]
        assert "attachment" in export.headers["content-disposition"]
        assert export.headers["content-type"].startswith("text/markdown")


def test_audit_endpoints_and_file_discovery(api: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    """文件发现、逐句模型核验、历史和 Markdown/JSON 导出相互一致。"""
    client, root = api
    tex = root / "draft.tex"
    bib = root / "library.bib"
    tex.write_text(r"\section{Evaluation}" + "\n" + DRAFT + "\n" + r"\bibliography{library}")
    bib.write_text(BIB)
    fake = StreamClient([{"text": json.dumps(
        dict(verdict="supported", chunk_id=1, quote=QUOTE, reason="原文支持该准确率。"), ensure_ascii=False,
    )}])
    monkeypatch.setattr(latex_audit_api, "_desktop_model", lambda: fake)
    assert client.get(AUDITS).json() == {"items": []}
    response = client.post(AUDITS, json={"tex_path": str(tex), "title": "草稿校验"},
                           headers={"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["verification_scope"]["inputs"]["bib"] == ["library.bib"]
    assert report["citations"][0]["claim_verdict"] == "supported"
    assert report["citations"][0]["quote"] == QUOTE
    assert report["model"] == fake.model
    assert response.headers["cache-control"] == "no-store"
    path = f"{AUDITS}/{report['audit_id']}"
    assert client.get(path).json() == report
    assert client.get(AUDITS, params={"limit": 1}).json()["items"][0]["audit_id"] == report["audit_id"]
    markdown = client.get(path + "/export?format=md")
    exported_json = client.get(path + "/export?format=json")
    assert markdown.text == report["markdown"] and "attachment" in markdown.headers["content-disposition"]
    assert exported_json.json() == {key: value for key, value in report.items() if key != "markdown"}
    with closing(connect_state()) as state:
        assert state.execute("SELECT name,run_id FROM run_events").fetchall() == [
            ("latex-citation-claim", report["audit_id"]),
        ]


@pytest.mark.parametrize("body", [
    {"paper_ids": []}, {"project_id": "bad-id"}, {"limit": 0}, {"limit": 9},
    {"use_llm": "false"}, {"unexpected": True},
])
def test_group_meeting_bad_input(api: tuple, body: dict) -> None:
    """非法选项走 422，无须进入模型。"""
    client, _ = api
    assert client.post(PACKET, json=body).status_code == 422


@pytest.mark.parametrize("body", [
    {}, {"tex_content": " "}, {"tex_content": DRAFT, "tex_path": "draft.tex"},
    {"tex_content": DRAFT, "bib_content": BIB, "bib_path": "refs.bib"},
    {"tex_path": "not-text.txt"}, {"tex_content": DRAFT, "use_llm": 1},
])
def test_audit_bad_input(api: tuple, body: dict) -> None:
    """缺少草稿、输入来源冲突、错误路径类型或非法字段均走 422。"""
    client, _ = api
    assert client.post(AUDITS, json=body).status_code == 422


def test_error_codes_and_offline_degradation(api: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    """缺失资源、跨站请求和存储故障都有明确响应，论文库缺失可降级核查。"""
    client, root = api
    assert client.post(PACKET, json={"paper_ids": ["missing"], "use_llm": False}).status_code == 404
    assert client.post(PACKET, json={"project_id": "c" * 32, "use_llm": False}).status_code == 404
    assert client.post(AUDITS, json={"tex_path": str(root / "missing.tex")}).status_code == 404
    for base in (PACKETS, AUDITS):
        assert client.get(base + "/missing").status_code == 404
        assert client.get(base + "/missing/export").status_code == 404
        assert client.get(base + "/missing/export?format=csv").status_code == 422
        assert client.get(base + "?limit=0").status_code == 422
    assert client.get(AUDITS, headers={"Origin": "https://other.example"}).status_code == 403
    assert client.post(AUDITS, json={"tex_content": DRAFT}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    monkeypatch.setenv("PAPERS_DB", str(root / "absent.db"))
    assert client.post(PACKET, json={"use_llm": False}).status_code == 503
    offline = client.post(AUDITS, json={"tex_content": DRAFT, "bib_content": BIB, "use_llm": False})
    assert offline.status_code == 200
    assert offline.json()["references"][0]["bib_status"] == "cannot_verify"
    assert offline.json()["verification_scope"]["library_available"] is False
    assert not (root / "absent.db").exists()

    bad_state = root / "failed-state"
    (bad_state / "assistant_state.db").mkdir(parents=True)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(bad_state))
    assert client.get(PACKETS).status_code == 503
    assert client.get(AUDITS).status_code == 503
