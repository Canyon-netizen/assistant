"""M12 在服务入口、聊天生成及 arXiv 改写中的接线。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.backend import chat, workflows_api
from app.backend.session import SessionStore
from core import academic_prompts, cli_agents, minimax_acp
from skills.research import arxiv_search
from skills.network import web_search


def _messages(text):
    return [{"role": "user", "content": text}]


def test_create_app_mounts_academic_prompt_routes(monkeypatch, tmp_path):
    from app.backend.server import create_app

    monkeypatch.setenv("RA_MINIMAX_SKILLS_DIR", str(tmp_path / "skills"))
    client = TestClient(create_app())
    profiles = client.get("/api/academic/prompts")
    assert profiles.status_code == 200
    assert "fast_rewrite" in {item["id"] for item in profiles.json()["profiles"]}
    installed = client.post("/api/academic/prompts/install-mcode-skills")
    assert installed.status_code == 200
    assert "minimax-fast-academic-workflow" in installed.json()["installed"]


def test_m12_web_sources_are_keyless(monkeypatch):
    sources = {"minimax_web", "academic_fusion"}
    assert sources <= chat._WS_KEYLESS_SOURCES
    monkeypatch.setattr(web_search, "DEFAULT_ORDER", sorted(sources))
    monkeypatch.setattr(chat, "_web_search_config", lambda: {})
    assert "还差" not in chat._web_search_actionable_hint("auto")


def test_explicit_prompt_is_preserved():
    prompt = "  仅逐条核查论文中的主张。\n"
    assert chat._resolve_chat_system_prompt(prompt, _messages("翻译摘要"), "[W1]") == (prompt, "custom")


def test_default_prompt_adds_academic_evidence_and_citation_rules():
    context = chat.build_web_context_text([
        {"title": "Example", "url": "https://example.com/paper", "source": "arXiv"},
    ]) + "\n参考资料 [P1]"
    prompt, task = chat._resolve_chat_system_prompt(None, _messages("这些结果说明什么？"), context)
    assert task == "web_evidence_synthesis"
    assert "【原文/数据证据】" in prompt
    assert "绝不编造引用" in prompt
    assert "在主张旁用 [W1] 式编号" in prompt
    assert "沿用输入中的论文标识" in prompt


@pytest.mark.parametrize(("question", "task", "rule"), [
    ("请写 rebuttal，逐条回复审稿人", "rebuttal_draft", "实验状态"),
    ("请对这篇论文做同行评审", "peer_review", "Actionable Experiments"),
    ("请提取这段摘要的关键词", "fast_rewrite", "只输出请求的产物"),
])
def test_prompt_uses_latest_user_intent(question, task, rule):
    messages = _messages("解释一下研究背景") + _messages(question)
    messages.append({"role": "assistant", "content": "请翻译摘要"})
    prompt, actual_task = chat._resolve_chat_system_prompt("", messages)
    assert actual_task == task
    assert rule in prompt


def test_prompt_builder_failure_uses_legacy_default(monkeypatch):
    monkeypatch.setattr(academic_prompts, "build_academic_system_prompt", Mock(side_effect=RuntimeError))
    assert chat._resolve_chat_system_prompt(None, _messages("翻译摘要")) == (
        chat.DEFAULT_SYSTEM_PROMPT, "general_academic",
    )


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "full"])
@pytest.mark.parametrize(("provider", "mode", "custom", "thinking", "effort"), [
    ("cli", "default", None, False, "low"),
    ("relay", "default", None, False, "low"),
    ("relay", "high", None, True, "high"),
    ("other", "default", None, False, None),
    ("cli", "default", "  逐条核查。\n", False, None),
])
def test_chat_generation_effort(monkeypatch, stream, provider, mode, custom, thinking, effort):
    if provider == "cli":
        monkeypatch.setattr(cli_agents, "find_agent_binary", lambda _: "/mock/mcode")
        client = cli_agents.CLIAgentClient("minimax_code")
    else:
        client = SimpleNamespace(active_provider="minimax_code" if provider == "relay" else "ollama")
    full = Mock(return_value={"text": "keywords"})
    deltas = Mock(return_value=iter([{"text": "keywords", "done": True}]))
    client.chat_full = full
    client.iter_chat_full = deltas
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(chat, "_record_llm_call", lambda *args, **kwargs: None)
    options = {"thinking": mode, "system_prompt": custom, "skill_catalog_prompt": "技能目录"}
    if stream:
        assert list(chat.iter_reply_deltas(_messages("请提取关键词"), **options))[0]["text"] == "keywords"
        call = deltas.call_args
    else:
        assert chat.generate_reply_full(_messages("请提取关键词"), **options) == ("keywords", None, "")
        call = full.call_args
    assert call.kwargs["thinking"] is thinking
    assert call.kwargs["reasoning_effort"] == effort
    if custom:
        assert call.args[0] == custom
    else:
        assert "只输出请求的产物" in call.args[0]
        assert call.args[0].endswith("技能目录")


def test_chat_route_routes_rewrites_with_skill_catalog(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    backend = Mock(return_value=iter([{"text": "keywords", "done": True}]))
    client = SimpleNamespace(active_provider="minimax_code", iter_chat_full=backend)
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(chat, "build_skill_catalog_prompt", lambda: "技能目录")
    monkeypatch.setattr(chat, "retrieve_sources_detailed",
                        lambda *args, **kwargs: ([], {"state": chat.RETR_SKIPPED}))

    async def run():
        return [event async for event in chat.stream_chat_response(session_id, "请提取关键词", thinking="default")]

    assert any(b"keywords" in event for event in asyncio.run(run()))
    assert backend.call_args.kwargs["reasoning_effort"] == "low"
    assert "只输出请求的产物" in backend.call_args.args[0]
    assert backend.call_args.args[0].endswith("技能目录")


@pytest.fixture
def arxiv_rewrite(monkeypatch):
    monkeypatch.setattr(arxiv_search, "_REWRITE_HOOK", None)
    workflows_api._install_arxiv_rewrite_hook()

    def rewrite(client):
        token = workflows_api._WORKFLOW_LLM.set(client)
        try:
            return arxiv_search._llm_rewrite("检索增强生成")
        finally:
            workflows_api._WORKFLOW_LLM.reset(token)

    return rewrite


def test_arxiv_rewrite_uses_fast_chat_full(arxiv_rewrite):
    client = SimpleNamespace(chat_full=Mock(return_value={"text": "`retrieval augmented generation`"}))
    assert arxiv_rewrite(client) == "retrieval augmented generation"
    kwargs = client.chat_full.call_args.kwargs
    assert kwargs["thinking"] is False
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["temperature"] == 0.0
    assert kwargs["max_tokens"] == 256
    assert "arXiv" in kwargs["system"]
    assert "检索增强生成" in kwargs["user"]


def test_arxiv_rewrite_filters_options_for_minimal_chat_full(arxiv_rewrite):
    def chat_full(*, system, user):
        assert "arXiv" in system and "检索增强生成" in user
        return {"text": "retrieval augmented generation"}

    assert arxiv_rewrite(SimpleNamespace(chat_full=chat_full)) == "retrieval augmented generation"


def test_arxiv_rewrite_falls_back_to_legacy_chat(arxiv_rewrite):
    def legacy_chat(user):
        assert "检索增强生成" in user
        return "retrieval augmented generation"

    assert arxiv_rewrite(SimpleNamespace(chat=legacy_chat)) == "retrieval augmented generation"


def test_minimax_web_calls_native_acp_helper(monkeypatch):
    def search(query, *, max_results, timeout_s):
        assert query == "graph neural networks"
        assert max_results == 1 and 0 < timeout_s <= 0.8
        return [{"title": "Graph Neural Networks", "url": "https://arxiv.org/abs/2001.00001"}]

    monkeypatch.setattr(minimax_acp, "minimax_acp_web_search", search)
    monkeypatch.setattr(web_search, "find_agent_binary", lambda _: "/mock/mcode")
    monkeypatch.setattr(web_search, "_MINIMAX_WEB_CACHE", {})
    monkeypatch.setattr(web_search, "_mcode_exec_search",
                        lambda *args, **kwargs: pytest.fail("ACP 已返回结果"))
    rows = web_search._minimax_web("graph neural networks", 1, deadline_ms=800)
    assert [(row["title"], row["source"]) for row in rows] == [("Graph Neural Networks", "arXiv")]
