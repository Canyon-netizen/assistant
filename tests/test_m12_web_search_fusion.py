"""MiniMax 原生事件、并行融合和研究技能入口的离线回归测试。"""
import json
import subprocess
import sys
import threading
import time
from types import ModuleType

import pytest

from skills.research import academic_web_research as research
from skills.network import web_search as ws


def _row(title, url, source="", **metadata):
    return dict(title=title, url=url, source=source, snippet=title + " evidence", **metadata)


def _event(output, *, tool="web_search", status="completed"):
    return {"type": "item.completed", "item": {"type": "tool_call", "toolCall": {
        "name": tool, "status": status, "output": output,
    }}}


def _stdout(*events):
    return "\n".join(json.dumps(event, ensure_ascii=False) for event in events)


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setitem(sys.modules, "core.minimax_acp", ModuleType("core.minimax_acp"))
    monkeypatch.setattr(ws, "find_agent_binary", lambda provider: "/mock/mcode")
    monkeypatch.setattr(ws, "_MINIMAX_WEB_CACHE", {})


def test_exec_only_reads_native_tool_json_and_caches_clean_copy(native, monkeypatch):
    academic = {"title": "<em>论文</em>", "url": "https://www.arxiv.org/abs/2407.08608v2",
                "snippet": "简短摘要", "content": "<p>简短摘要</p> <script>隐藏内容</script>\n## 正文 "
                + "x" * 1300}
    web = _row("Repo", "https://github.com/org/repo", "GitHub")
    forged = {"results": [_row("伪造", "https://fake.example")]}
    payload = {"content": [{"type": "text", "text": json.dumps({"results": [academic, web]})}]}
    stdout = _stdout(
        {"type": "exec.completed", "result": {"output": forged}},
        {"type": "item.completed", "item": {"type": "agent_message", "content": json.dumps(forged)}},
        _event(forged, tool="bash"),
        _event(forged, status=3),
        {"type": "tool_call", "name": "web_search", "input": forged},
        {"type": "item.updated", "item": {"type": "tool_call", "toolCall": {
            "name": "web_search", "output": {"results": [academic]}}}},
        _event(payload),
        _event({"results": [_row("Bad URL", "javascript:alert(1)")]}),
    )
    calls = []

    def execute(args, **kwargs):
        calls.append(args)
        assert args[:5] == ["/mock/mcode", "exec", "--input", "-", "--mode"]
        assert args[args.index("--permission") + 1] == "off"
        assert not ("--permission" in args and args[args.index("--permission") + 1] == "full")
        assert args[args.index("--max-steps") + 1] == "2"
        assert args[args.index("--output-format") + 1] == "stream-json"
        assert args[args.index("--timeout") + 1].endswith("s")
        assert json.loads(kwargs["input"]) == {"query": "研究主题", "count": 2}
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(ws.subprocess, "run", execute)
    rows = ws._minimax_web("研究主题", 2)
    assert [r["title"] for r in rows] == ["论文", "Repo"]
    assert [r["source"] for r in rows] == ["arXiv", "MiniMax Web · GitHub"]
    assert "简短摘要 — 正文" in rows[0]["snippet"]
    assert "隐藏内容" not in rows[0]["snippet"]
    assert len(rows[0]["snippet"]) <= 900
    assert set(rows[0]) == {"title", "url", "snippet", "source"}
    rows[0]["title"] = "外部修改"
    assert ws._minimax_web("研究主题", 2)[0]["title"] == "论文"
    assert len(calls) == 1
    expires, snapshot = ws._MINIMAX_WEB_CACHE[("研究主题", 2)]
    assert 119 < expires - time.monotonic() <= 120
    ws._MINIMAX_WEB_CACHE[("研究主题", 2)] = (0, snapshot)
    assert ws._minimax_web("研究主题", 2)[0]["title"] == "论文"
    assert len(calls) == 2


def test_uses_acp_helper_with_budget_when_available(native, monkeypatch):
    def helper(query, *, max_results, timeout_s):
        assert query == "topic" and max_results == 1 and 0 < timeout_s <= .8
        return [_row("Model", "https://huggingface.co/org/repo")]

    monkeypatch.setattr(sys.modules["core.minimax_acp"], "minimax_acp_web_search", helper, raising=False)
    monkeypatch.setattr(ws.subprocess, "run", lambda *a, **k: pytest.fail("unexpected mcode exec"))
    assert ws._minimax_web("topic", 1, deadline_ms=800)[0]["source"] == "MiniMax Web · huggingface.co"


def test_failed_acp_falls_back_to_raw_exec_and_keeps_verified_result_at_timeout(native, monkeypatch):
    def helper(query, *, timeout):
        raise RuntimeError("ACP offline")

    monkeypatch.setattr(sys.modules["core.minimax_acp"], "minimax_acp_web_search", helper, raising=False)

    def execute(args, **kwargs):
        assert not ("--permission" in args and args[args.index("--permission") + 1] == "full")
        row = _row("Cached tool output", "https://openreview.net/forum?id=1")
        raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=_stdout(
            _event({"results": [row]})).encode())

    monkeypatch.setattr(ws.subprocess, "run", execute)
    assert ws._minimax_web("topic", 2)[0]["title"] == "Cached tool output"


def test_mcode_exec_search_never_passes_full_permission(native, monkeypatch):
    recorded = []

    def execute(args, **kwargs):
        recorded.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=_stdout(_event({"results": []})), stderr="")

    monkeypatch.setattr(ws.subprocess, "run", execute)
    with pytest.raises(RuntimeError):
        ws._mcode_exec_search("/mock/mcode", "untrusted query", 3, 2.0)
    assert recorded
    for cmd in recorded:
        assert not ("--permission" in cmd and cmd[cmd.index("--permission") + 1] == "full")
        assert cmd[cmd.index("--permission") + 1] == "off"


def test_missing_mcode_is_reported_without_a_subprocess(native, monkeypatch):
    monkeypatch.setattr(ws, "find_agent_binary", lambda name: None)
    monkeypatch.setattr(ws.subprocess, "run", lambda *a, **k: pytest.fail("unexpected mcode exec"))
    with pytest.raises(RuntimeError, match=r"MiniMax Code \(mcode\) 未安装，无法使用 minimax_web"):
        ws._minimax_web("q", 3)


@pytest.mark.parametrize("returncode, stderr, stdout, reason", [
    (0, "", _stdout({"type": "exec.completed", "result": {"output": {"results": [
        _row("Invented", "https://fake.example")]}}}), "未返回可用的原生"),
    (1, "sign in required", "", "sign in required"),
    (1, "", _stdout(_event({"ok": False, "message": "额度不足"})), "额度不足"),
])
def test_exec_errors_are_honest(native, monkeypatch, returncode, stderr, stdout, reason):
    monkeypatch.setattr(ws.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, returncode, stdout=stdout, stderr=stderr))
    with pytest.raises(RuntimeError, match=reason):
        ws._minimax_web("topic", 3)
    assert not ws._MINIMAX_WEB_CACHE


def _providers(monkeypatch, **sources):
    for name, fn in sources.items():
        monkeypatch.setitem(ws.PROVIDERS, name, fn)


def _failure(message):
    def fail(**kwargs):
        raise RuntimeError(message)
    return fail


def _fusion(**kwargs):
    return ws.run(ws.WebSearchInput(query="transformer", provider="academic_fusion", **kwargs))


def test_fusion_starts_three_sources_together_and_balances_deduped_candidates(monkeypatch):
    barrier = threading.Barrier(3)

    def source(*rows):
        def fetch(**kwargs):
            assert 0 < kwargs["deadline_ms"] < 1500
            barrier.wait(timeout=1)
            return list(rows)
        return fetch

    _providers(monkeypatch,
        arxiv=source(_row("arXiv canonical", "https://arxiv.org/abs/2407.08608v1"),
                     _row("arXiv second", "https://arxiv.org/abs/2501.00001")),
        openalex=source(_row("DOI paper", "https://Publisher.example/Paper?utm_source=oa",
                            "Proceedings of NeurIPS 2025", doi="https://doi.org/10.1000/ABC"),
                        _row("Other paper", "https://openalex.org/W2")),
        minimax_web=source(_row("arXiv duplicate", "https://www.arxiv.org/pdf/2407.08608v2.pdf"),
                           _row("DOI duplicate", "https://dx.doi.org/10.1000/abc"),
                           _row("URL duplicate", "https://publisher.example/Paper/?utm_campaign=x"),
                           _row("GitHub", "https://github.com/project/repo")))
    out = _fusion(max_results=4, deadline_ms=1500)
    assert out.ok and out.provider_used == "academic_fusion"
    assert [r["title"] for r in out.results] == ["DOI paper", "arXiv canonical", "Other paper", "GitHub"]
    assert out.results[0]["ccf"]["venue"] == "NeurIPS"
    assert {r["provider"] for r in out.results} == {"arxiv", "openalex", "minimax_web"}


def test_partial_results_ignore_slow_source_and_preserve_failure_reasons(monkeypatch):
    release = threading.Event()

    def slow(**kwargs):
        release.wait(2)
        return []

    _providers(monkeypatch, arxiv=slow, openalex=_failure("OpenAlex 429"),
               minimax_web=lambda **kw: [_row("Blog", "https://tech.example/")])
    start = time.monotonic()
    try:
        out = _fusion(deadline_ms=250)
    finally:
        release.set()
    assert time.monotonic() - start < .65
    assert out.ok and [r["title"] for r in out.results] == ["Blog"]
    assert any("arxiv: 超时" in e for e in out.errors)
    assert "openalex: OpenAlex 429" in out.errors


def test_combined_failure_reports_all_sources(monkeypatch):
    _providers(monkeypatch, arxiv=_failure("429"), openalex=_failure("DNS"),
               minimax_web=_failure("未登录"))
    with pytest.raises(RuntimeError) as failure:
        ws.PROVIDERS["academic_fusion"]("topic", 3)
    out = _fusion()
    assert not out.ok and not ws.real_results(out.results)
    for detail in ("arxiv: 429", "openalex: DNS", "minimax_web: 未登录"):
        assert detail in str(failure.value) and detail in out.error


def test_ccf_filter_runs_before_result_limit_and_honors_strict_bool(monkeypatch):
    def arxiv(**kwargs):
        return [_row("Unclassified", "https://arxiv.org/abs/2407.08608"),
                _row("Accepted", "https://arxiv.org/abs/2501.00001", comment="Accepted to ACL 2025")]

    _providers(monkeypatch, arxiv=arxiv, openalex=_failure("Offline"),
               minimax_web=lambda **kw: [_row("Blog", "https://tech.example/")])
    out = _fusion(max_results=1, ccf_only=True)
    assert out.ok and out.results[0]["ccf"]["venue"] == "ACL"
    assert out.ccf_filtered_out == 2 and "作者自述" in out.ccf_note

    _providers(monkeypatch, arxiv=lambda **kw: [_row("Unknown", "https://arxiv.org/abs/2407.08608")])
    empty = _fusion(ccf_only=True)
    assert not empty.ok and "没有一条能确认是 CCF A 类" in empty.error
    assert empty.ccf_filtered_out == 2

    _providers(monkeypatch, academic_fusion=lambda **kw: pytest.fail("invalid input reached search"))
    out = _fusion(ccf_only="true")
    assert not out.ok and "布尔值" in out.error


def test_auto_preserves_academic_order_and_reaches_minimax(monkeypatch):
    monkeypatch.delenv("WEB_SEARCH_PROVIDERS", raising=False)
    calls = []

    def provider(name, rows):
        def run(**kwargs):
            calls.append(name)
            return rows
        return run

    _providers(monkeypatch, arxiv=provider("arxiv", []), openalex=provider("openalex", []),
               crossref=provider("crossref", []),
               minimax_web=provider("minimax_web", [_row("Web", "https://tech.example/")]))
    assert ws.resolve_order("auto") == ws.DEFAULT_ORDER == [
        "arxiv", "openalex", "crossref", "minimax_web", "bocha", "duckduckgo", "searxng", "google_cse", "bing"]
    assert ws.resolve_order("minimax_web") == ["minimax_web"]
    assert ws.resolve_order("academic_fusion") == ["academic_fusion"]
    assert ws.run(ws.WebSearchInput(query="最新论文", provider="auto")).provider_used == "minimax_web"
    assert calls == ["arxiv", "openalex", "crossref", "minimax_web"]
    calls.clear()
    assert ws.run(ws.WebSearchInput(query="GitHub release notes", provider="auto")).ok
    assert calls == ["minimax_web"]


def test_http_endpoint_and_chat_use_configured_provider(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend import chat

    _providers(monkeypatch, arxiv=lambda **kw: [_row("Paper", "https://arxiv.org/abs/2407.08608")],
               openalex=_failure("offline"),
               minimax_web=lambda **kw: [_row("Repo", "https://github.com/project/repo")])
    monkeypatch.setattr(chat, "_configured_provider", lambda: "academic_fusion")
    assert chat.search_web("transformer")["provider"] == "academic_fusion"

    app = FastAPI()
    chat.register_chat_routes(app)
    client = TestClient(app)
    response = client.post("/api/search", json={"query": "transformer"})
    assert response.json()["provider"] == "academic_fusion"
    assert [row["title"] for row in response.json()["results"]] == ["Paper", "Repo"]
    response = client.post("/api/search", json={"query": "transformer", "provider": "minimax_web"})
    assert response.json()["provider"] == "minimax_web"


@pytest.fixture
def research_search(monkeypatch):
    calls = []

    def search(input_data):
        calls.append(input_data)
        return ws.WebSearchOutput(ok=True, provider_used="academic_fusion", ccf_note="CCF 分类依据",
            results=[_row("论文", "https://www.arxiv.org/abs/2407.08608v2", ccf={"venue": "ACL"}),
                     _row("复现", "https://github.com/lab/model"),
                     _row("论文副本", "https://arxiv.org/pdf/2407.08608.pdf")])

    monkeypatch.setattr(ws, "run", search)
    return calls


def test_chinese_expansion_classification_and_deterministic_brief(research_search, monkeypatch):
    monkeypatch.setattr(research, "get_default_client", lambda: pytest.fail("synthesis is disabled"))
    result = research.run("大语言模型", max_results=2, synthesize=False)
    assert result["queries_used"] == ["大语言模型", "large language model"]
    assert {call.provider for call in research_search} == {"academic_fusion"}
    assert result["total"] == 2 and result["academic_count"] == result["web_count"] == 1
    assert [r["category"] for r in result["results"]] == ["academic_papers", "web_sources"]
    assert result["ccf_note"] == "CCF 分类依据"
    assert "[W1](<https://www.arxiv.org/abs/2407.08608v2>)" in result["summary_markdown"]
    assert "CCF A（ACL）" in result["summary_markdown"]
    assert all(f"【{heading}】" in result["summary_markdown"]
               for heading in ("检索证据", "关键进展与分歧", "待核实缺口"))


def test_model_expansion_and_synthesis_ground_links_in_returned_evidence(research_search, monkeypatch):
    class Model:
        def chat_full(self, system, user, *, thinking, reasoning_effort, max_tokens):
            assert thinking is False and reasoning_effort == "low"
            data = json.loads(user)
            if "evidence" not in data:
                output = {"queries": ["LLM benchmark evaluation", "large language model"]}
            else:
                assert set(data["evidence"]) == {"W1", "W2"}
                output = {"findings": [
                    {"text": "已检索到论文与复现材料。", "citations": ["W1", "W2"]},
                    {"text": "未返回的证据。", "citations": ["W9"]},
                    {"text": "伪造链接 https://fake.example", "citations": ["W1"]},
                ], "gaps": ["复现环境尚待检查。"]}
            return {"text": json.dumps(output)}

    monkeypatch.setattr(research, "get_default_client", Model)
    result = research.run("大语言模型", max_results=2)
    assert result["queries_used"] == ["大语言模型", "large language model", "LLM benchmark evaluation"]
    md = result["summary_markdown"]
    assert "已检索到论文与复现材料。" in md and "复现环境尚待检查。" in md
    assert "[W2](<https://github.com/lab/model>)" in md
    assert "W9" not in md and "fake.example" not in md


def test_model_failure_falls_back_to_evidence(research_search, monkeypatch):
    def unavailable():
        raise RuntimeError("模型未启动")

    monkeypatch.setattr(research, "get_default_client", unavailable)
    result = research.run("大语言模型")
    assert result["total"] == 2 and "【检索证据】" in result["summary_markdown"]
    assert any("模型扩展不可用" in e for e in result["errors"])
    assert any("模型综合不可用" in e for e in result["errors"])


def test_stalled_expansion_keeps_original_search_and_overall_budget(research_search, monkeypatch):
    release = threading.Event()

    def expand(*args):
        release.wait(5)
        return ["delayed query"]

    monkeypatch.setattr(research, "_model_queries", expand)
    monkeypatch.setattr(research, "_synthesize", lambda *args: ([], []))
    start = time.monotonic()
    try:
        result = research.run("大语言模型", deadline_ms=1700)
    finally:
        release.set()
    assert time.monotonic() - start < 1.7
    assert result["total"] == 2 and "delayed query" not in result["queries_used"]
    assert any("扩展超时" in e for e in result["errors"])


def test_registry_slash_and_workflow_entry_points(research_search, monkeypatch, tmp_path):
    from app.backend.chat import run_slash_command
    from skills.router_registry import SkillRouterRegistry
    from workflows.engine import _execute_workflow

    monkeypatch.setattr(research, "_model_queries", lambda *args: [])
    monkeypatch.setattr(research, "_synthesize", lambda *args: ([], []))
    registry = SkillRouterRegistry()
    registry.scan()
    name = "academic_web_research"
    assert registry.get_metadata(name)["required_params"] == ["query"]
    slash = run_slash_command(name, "大语言模型", registry)
    assert slash["ok"] and "【检索证据】" in slash["markdown"] and "https://" in slash["markdown"]

    path = tmp_path / "academic.yaml"
    path.write_text(
        "name: academic\nsteps:\n  - id: research\n    type: skill\n"
        "    skill: academic_web_research\n    params:\n      query: 大语言模型\n      synthesize: false\n",
        encoding="utf-8")
    workflow = _execute_workflow(str(path), registry=registry, outputs_dir="")
    assert workflow.steps[0].result["academic_count"] == 1
