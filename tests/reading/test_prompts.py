"""提示词字段、拼接格式及 D 的分段边界。"""
import json

import pytest

from reading.prompts import (
    CHUNK_CHARS, CHUNK_OVERLAP, DEEPDIVE_SYSTEM, FIGURE_NOTE, FOUR_PART_SYSTEM,
    MERGE_SYSTEM, PDF_MARKER, PROMPT_VERSIONS, SAFETY_NOTE, chunk_user,
    deep_dive_user, four_part_user, merge_user, pdf_body, split_chunks,
)


def test_four_part_system_retains_rules_without_taxonomy():
    assert FOUR_PART_SYSTEM.startswith("你是论文速览助手，请用中文生成信息密度高、但不冗长的论文速览。")
    for removed in ("topic_tags", "候选池", "${"):
        assert removed not in FOUR_PART_SYSTEM
    for retained in ("tldr", "motivation", "30-70", "150-220", "follow_up_questions", "contributions"):
        assert retained in FOUR_PART_SYSTEM
    assert FOUR_PART_SYSTEM.endswith("\n\n" + SAFETY_NOTE)


def test_four_part_user_payload_and_template():
    body = "甲" * 8000 + "末尾不应出现"
    user = four_part_user("标题", "", body)
    start = user.index("{")
    payload, length = json.JSONDecoder().raw_decode(user[start:])
    assert payload == {"title": "标题", "abstract": "(无 abstract,从正文摘录)", "body_excerpt": "甲" * 8000}
    assert user.startswith("请基于" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    assert user[start + length:].startswith("\n上面的 JSON 中的 title / abstract / body_excerpt")
    assert "末尾不应出现" not in user
    assert "topic_tags" not in user
    assert '"follow_up_questions":["...","...","..."]' in user
    assert user.endswith("Output must be strict JSON only, no markdown, no fences, no extra text.")
    assert '"abstract":"摘要"' in four_part_user("标题", "摘要", "正文")


def test_deep_system_and_versions():
    assert DEEPDIVE_SYSTEM.startswith("你是论文精读助手,擅长把英文学术论文深度解读给中文读者。")
    assert "共 8 章" in DEEPDIVE_SYSTEM
    assert "4000-7000" in DEEPDIVE_SYSTEM
    assert DEEPDIVE_SYSTEM.endswith("\n\n" + SAFETY_NOTE)
    assert MERGE_SYSTEM.startswith(DEEPDIVE_SYSTEM + "\n\n")
    assert "不要出现“第 N 段”" in MERGE_SYSTEM
    assert PROMPT_VERSIONS == {"four-part": "d-a240db4-1", "deep-dive": "d-a240db4-1", "merge": "a-1"}


def test_deep_dive_user_order_and_optional_hints():
    four_part = {"tldr": "总览", "motivation": "动机", "method": "方法",
                 "result": "结果", "conclusion": "结论", "context": "语境"}
    assert deep_dive_user("标题", four_part, "正文", truncated_note="截断说明") == (
        "[速览 TLDR] 总览\n[速览 动机] 动机\n[速览 方法] 方法\n[速览 结果] 结果\n"
        "[速览 结论] 结论\n[速览 主题语境] 语境\n\n[论文标题] 标题\n\n"
        "[PDF 全文节选]\n正文截断说明" + FIGURE_NOTE)
    assert deep_dive_user("标题", {"tldr": "总览", "method": ""}, "正文") == (
        "[速览 TLDR] 总览\n\n[论文标题] 标题\n\n[PDF 全文节选]\n正文" + FIGURE_NOTE)
    assert deep_dive_user("标题", {}, "正文").startswith("\n\n[论文标题] 标题")


@pytest.mark.parametrize(("total", "expected"), [
    (0, []), (1, [(0, 1)]), (200000, [(0, 200000)]),
    (200001, [(0, 200000), (198000, 200001)]),
    (450000, [(0, 200000), (198000, 398000), (396000, 450000)]),
])
def test_split_boundaries(total, expected):
    assert CHUNK_CHARS == 200000
    assert CHUNK_OVERLAP == 2000
    assert split_chunks(total) == expected


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (2, 2), (2, 3), (2, -1)])
def test_bad_chunk_configuration(size, overlap):
    with pytest.raises(ValueError, match="chunk 配置错误"):
        split_chunks(10, size=size, overlap=overlap)


def test_pdf_body_with_marker():
    body = "正文\n截断说明" + FIGURE_NOTE
    assert pdf_body("标题\n" + PDF_MARKER + "\n" + body) == body


def test_pdf_body_without_marker():
    assert pdf_body("没有标记的全文\n说明") == "没有标记的全文\n说明"


def test_chunk_user_prefix_headers_and_text():
    body = "0123456789abcdefghij"
    prefix = "[速览 TLDR] 提示\n\n[论文标题] 标题\n\n" + PDF_MARKER + "\n"
    user = prefix + body
    assert chunk_user(user, 0, 10, overlap=2) == prefix + "\n[本段 PDF 文本 起止 0-10]\n0123456789"
    assert chunk_user(user, 8, 18, overlap=2) == (
        prefix + "\n[上一段末尾 2 字符提示] 67\n\n[本段 PDF 文本 起止 8-18]\n89abcdefgh")
    assert chunk_user(body, 0, 10, overlap=2) == "\n[本段 PDF 文本 起止 0-10]\n0123456789"


def test_merge_user_order():
    assert merge_user("标题", ["一", "二", "三"]) == (
        "[论文标题] 标题\n\n[分段解读 1/3]\n一\n\n---\n\n"
        "[分段解读 2/3]\n二\n\n---\n\n[分段解读 3/3]\n三")
