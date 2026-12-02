"""科研助手身份、能力目录和对话入口的契约。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.backend import chat
from app.backend.session import SessionStore
from core import academic_prompts
from core.academic_prompts import RESEARCH_ASSISTANT_IDENTITY_PROMPT, build_research_assistant_identity_prompt


def test_identity_declares_product_capabilities_and_vendor_boundaries():
    identity = RESEARCH_ASSISTANT_IDENTITY_PROMPT
    for clause in (
        "本地桌面应用「科研助手（Research Assistant）」",
        "绝不自称 MiniMax Code、Claude Code、Codex",
        "绝不加载或引用原厂产品说明技能或官方帮助文档",
        "严禁通过文件读取、网页抓取或探测底层 CLI 私有目录和配置来自查能力",
        "禁止在对外自述中提及或暴露底层 CLI 运行时自带的插件标识（如 `mcode-*`）",
        "禁止将运行时附带的第三方办公、日历或多维表格连接器（如飞书日历、飞书多维表格）列为科研助手功能或承诺可用",
        "不要虚构未开启的功能",
        "科研对话与文献问答", "本地论文库", "arXiv / OpenAlex", "引用溯源与核验",
        "文献与知识管理", "论文精读阅读工作台", "本地文件索引",
        "构思与研究执行", "多方案对比", "工作流编排与执行", "组会汇报",
        "专业工作台与科研技能", "GPU 监控与管理", "论文精修", "论文配图", "代码工作台",
        "`/技能名 参数`", "以当前会话附带的技能目录为准",
    ):
        assert clause in identity


def test_identity_builder_prepends_and_deduplicates_identity():
    identity = RESEARCH_ASSISTANT_IDENTITY_PROMPT
    assert build_research_assistant_identity_prompt() == identity
    assert build_research_assistant_identity_prompt(" \n ") == identity
    expected = identity + "\n\n逐条核查。"
    assert build_research_assistant_identity_prompt(" 逐条核查。\n") == expected
    assert build_research_assistant_identity_prompt(expected) == expected
    assert build_research_assistant_identity_prompt(f"逐条核查。\n\n{identity}\n\n{identity}") == expected


def test_chat_prompt_resolution_preserves_academic_rules_and_fallback(monkeypatch):
    messages = [{"role": "user", "content": "请提取摘要关键词"}]
    prompt, task = chat._resolve_chat_system_prompt(None, messages)
    assert task == "fast_rewrite"
    assert prompt.startswith(RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\n" + academic_prompts.ACADEMIC_COPILOT_SYSTEM_PROMPT)
    assert "只输出请求的产物" in prompt

    monkeypatch.setattr(academic_prompts, "build_academic_system_prompt", Mock(side_effect=RuntimeError))
    prompt, task = chat._resolve_chat_system_prompt(None, messages)
    assert task == "general_academic"
    assert prompt == chat.DEFAULT_SYSTEM_PROMPT
    assert prompt.startswith(RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\n")


@pytest.mark.parametrize("stream", [False, True], ids=["full", "stream"])
@pytest.mark.parametrize("mode", ["default", "custom", "paper"])
def test_generation_injects_identity_and_preserves_catalog_and_paper_rules(monkeypatch, stream, mode):
    full = Mock(return_value={"text": "结论"})
    deltas = Mock(return_value=iter([{"text": "结论", "done": True}]))
    client = SimpleNamespace(chat_full=full, iter_chat_full=deltas)
    registry = SimpleNamespace(list_skills=lambda: ["arxiv_search"], category_for=lambda _: "research")
    monkeypatch.setattr(chat, "_skill_registry", lambda: registry)
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(chat, "_record_llm_call", lambda *args, **kwargs: None)
    catalog = chat.build_skill_catalog_prompt()
    assert "/arxiv_search" in catalog

    question = "这篇论文的指标如何定义？"
    messages = [{"role": "user", "content": question}]
    options = {"skill_catalog_prompt": catalog}
    custom_prompt = "  逐条核查。\n"
    if mode == "custom":
        options["system_prompt"] = custom_prompt
    if mode == "paper":
        base = chat.DEFAULT_SYSTEM_PROMPT + "\n\n" + catalog
        sources = [{"paper_id": "paper-1", "study_role": "metric_definition"}]
        options.update(chat._paper_reply_options(question, sources, True, base))

    if stream:
        assert list(chat.iter_reply_deltas(messages, **options))[0]["text"] == "结论"
        prompt = deltas.call_args.args[0]
    else:
        assert chat.generate_reply_full(messages, **options) == ("结论", None, "")
        prompt = full.call_args.args[0]

    if mode == "custom":
        assert prompt == custom_prompt
    else:
        assert prompt.startswith(RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\n")
        assert prompt.count(RESEARCH_ASSISTANT_IDENTITY_PROMPT) == 1
        assert prompt.count(catalog) == 1
    if mode == "paper":
        assert "本次论文阅读的回答要求" in prompt


def test_meta_question_skips_enabled_web_search_and_reaches_chat(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    deltas = Mock(return_value=iter([{"text": "我是科研助手。", "done": True}]))
    client = SimpleNamespace(iter_chat_full=deltas)
    search = Mock(side_effect=AssertionError("纯元问题不应联网"))
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(chat, "_record_llm_call", lambda *args, **kwargs: None)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *args, **kwargs: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "search_web", search)

    async def run():
        return [json.loads(event.removeprefix(b"data: ")) async for event in chat.stream_chat_response(
            session_id, "你现在有哪些功能呢", web_search=True,
        )]

    events = asyncio.run(run())
    search.assert_not_called()
    skipped = next(event for event in events if event["type"] == "web_search_skipped")
    assert skipped["reasons"] == ["问的是助手自身能力，无需检索"]
    assert any(event["type"] == "delta" and event["text"] == "我是科研助手。" for event in events)
    assert deltas.call_args.args[0].startswith(RESEARCH_ASSISTANT_IDENTITY_PROMPT)
