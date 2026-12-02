"""飞书 Card JSON 2.0 移动端布局与 Markdown 安全回归。"""

import pytest

from app.backend.im_bot_gateway import _reply, build_chat_deliveries
from core.feishu_card_renderer import (
    build_collapsible_panel,
    build_feishu_card,
    card_plain_text,
    render_markdown_elements,
)
from core.im_research_chat import sanitize_im_markdown


@pytest.mark.parametrize("title", ["", "科研助手", "科研 Bot"])
def test_generic_card_has_no_title_and_uses_plain_summary(title):
    card = build_feishu_card(title=title, body="# 方法\n**实验** [论文](https://example.org) " + "字" * 100)
    assert card["schema"] == "2.0" and "header" not in card
    assert card["config"]["width_mode"] == "fill"
    assert card["config"]["summary"]["content"] == ("方法 实验 论文 " + "字" * 100)[:80]
    assert card["body"] == {
        "direction": "vertical",
        "padding": "12px 12px 10px 12px",
        "vertical_spacing": "8px",
        "elements": [
            {"tag": "markdown", "content": "**方法**", "text_size": "heading-4"},
            {"tag": "markdown", "content": "**实验** [论文](https://example.org) " + "字" * 100},
        ],
    }


def test_paged_title_and_footer_keep_full_metadata():
    footer = "ResearchAssistant · Ollama · spec_hash"
    reply = _reply("feishu", "科研助手 (1/2)", "正文", "ok", footer=footer)
    card = reply["card"]
    assert card["config"]["summary"]["content"] == "科研助手 (1/2)"
    assert card["body"]["elements"] == [
        {"tag": "markdown", "content": "<font color='grey'>第 1 / 2 部分</font>", "text_size": "notation"},
        {"tag": "markdown", "content": "正文"},
        {"tag": "hr"},
        {"tag": "markdown", "content": "<font color='grey'>Ollama · spec_hash</font>", "text_size": "notation"},
    ]
    assert reply["footer"] == footer and reply["text"].endswith(footer)


@pytest.mark.parametrize(("severity", "prefix"), [("info", ""), ("critical", "🔴 "), ("recovery", "🟢 ")])
def test_alert_title_uses_heading_and_escapes_input(severity, prefix):
    card = build_feishu_card(title="GPU <告警> *", body="详情", severity=severity)
    assert "header" not in card
    assert card["body"]["elements"][0] == {
        "tag": "markdown",
        "content": rf"**{prefix}GPU &lt;告警&gt; \***",
        "text_size": "heading-4",
    }


def test_plain_notification_escapes_markdown_and_breaks_lines():
    elements = render_markdown_elements(
        "# 标题\r\nspec_hash <at id=all> [链接](x)\r\n \r\n1. 正文\n---",
        research_markdown=False,
    )
    assert [e["content"] for e in elements] == [
        r"\# 标题<br>spec_hash &lt;at id=all&gt; \[链接\](x)",
        r"1\. 正文<br>\---",
    ]


def test_research_paragraphs_headings_and_fenced_code():
    code = "````python\nprint('<tag>|')\n```\n# 原样\n\n````"
    elements = render_markdown_elements(f"**小标题**\n正文\n\n下一段\n###### **标题** ##\n{code}\n余下正文")
    assert elements == [
        {"tag": "markdown", "content": "**小标题**<br>正文"},
        {"tag": "markdown", "content": "下一段"},
        {"tag": "markdown", "content": "**标题**", "text_size": "heading-4"},
        {"tag": "markdown", "content": code},
        {"tag": "markdown", "content": "余下正文"},
    ]


def test_two_column_table_with_inline_and_escaped_pipes():
    elements = render_markdown_elements(
        "| 条目 | 值 |\n| :--- | ---: |\n| `a|b` | c \\| d |\n| 普通 | 有值 |\n| **结论** | |"
    )
    assert [e["content"] for e in elements] == [
        r"• `a|b` — c \| d", "• **普通** — 有值", "• **结论**",
    ]


def test_wide_table_labels_each_value_and_omits_placeholders():
    elements = render_markdown_elements(
        "说明\n| 名称 | 版本 | 模型 | 状态 |\n| --- | --- | --- | --- |\n"
        "| CLI | 1.0 | ``a`|b`` | — |\n| **其他** | | - | 正常 |\n\n下一段"
    )
    assert [e["content"] for e in elements] == [
        "说明", "**CLI**<br>· 版本：1.0<br>· 模型：``a`|b``",
        "**其他**<br>· 状态：正常", "下一段",
    ]


def test_lists_quotes_and_horizontal_rules():
    elements = render_markdown_elements(
        "---\n***\n引导句\n- 第一项\n  续行\n  * 子项\n    2. 孙项\n+ 第二项\n"
        "3. 有序项\n\n后文\n___\n\n---\n> 引用一\n> 引用二\n>\n> 引用三\n***"
    )
    assert elements == [
        {"tag": "markdown", "content": "引导句"},
        {"tag": "markdown", "content": "• 第一项<br>续行<br>◦ 子项<br>◦ 孙项"},
        {"tag": "markdown", "content": "• 第二项"},
        {"tag": "markdown", "content": "3. 有序项"},
        {"tag": "markdown", "content": "后文"},
        {"tag": "hr"},
        {"tag": "markdown", "content": "> 引用一<br>引用二<br><br>引用三"},
    ]


@pytest.mark.parametrize("research_markdown", [True, False])
def test_budget_keeps_every_block_in_order(research_markdown):
    blocks = [f"正文 {i}，结束。" for i in range(50)]
    elements = render_markdown_elements("\n\n".join(blocks), research_markdown=research_markdown)
    assert len(elements) == 36
    assert card_plain_text({"elements": elements}).split("\n\n") == blocks
    assert render_markdown_elements("甲\n---\n乙", max_elements=1) == [
        {"tag": "markdown", "content": "甲\n\n---\n\n乙"},
    ]


def test_panel_uses_card_v2_fields_and_extracts_nested_markdown():
    child = build_collapsible_panel("内层", render_markdown_elements("详情"), expanded=True)
    panel = build_collapsible_panel("外层", [child])
    assert panel == {
        "tag": "collapsible_panel",
        "expanded": False,
        "padding": "8px 10px 8px 10px",
        "vertical_spacing": "6px",
        "border": {"color": "grey", "corner_radius": "6px"},
        "header": {
            "title": {"tag": "markdown", "content": "**外层**"},
            "vertical_align": "center",
            "padding": "4px 4px 4px 4px",
            "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "color": "grey"},
            "icon_position": "follow_text",
            "icon_expanded_angle": -180,
        },
        "elements": [child],
    }
    assert child["expanded"] is True
    card = build_feishu_card(body="正文", extra_elements=[panel])
    assert card_plain_text(card) == "正文\n\n**外层**\n\n**内层**\n\n详情"


def test_panel_is_attached_only_to_last_delivery():
    panel = build_collapsible_panel("详情", render_markdown_elements("成员证据"))
    replies = build_chat_deliveries(
        "feishu", "room", "科研助手", "甲" * 1900 + "\n\n" + "乙" * 1900, "ok",
        footer="", feishu_extra_elements=[panel],
    )
    assert len(replies) == 2
    assert panel not in replies[0]["card"]["body"]["elements"]
    assert panel == replies[1]["card"]["body"]["elements"][-1]


def test_wide_table_keeps_column_labels_across_deliveries():
    rows = [f"| 行 {i:02} | {'甲' * 70} | {'乙' * 50} |" for i in range(35)]
    body = "\n".join(["| 项目 | 指标 | 详情 |", "| --- | --- | --- |", *rows])
    replies = build_chat_deliveries("feishu", "room", "科研助手", body, "ok", footer="")
    assert len(replies) > 1
    visible = "\n".join(card_plain_text(reply["card"]) for reply in replies)
    assert "| --- |" not in visible
    assert all(f"**行 {i:02}**<br>· 指标：{'甲' * 70}<br>· 详情：{'乙' * 50}" in visible for i in range(35))


def test_research_markdown_safety_survives_block_transformations():
    body = sanitize_im_markdown(
        "## <at id=all>\n| 名称 | 值 |\n|---|---|\n"
        "| <font color=red> | [链接](javascript:alert(1)) |\n> <br>\n> 下一行"
    )
    card = build_feishu_card(body=body, footer="<at id=all>")
    assert "&lt;br&gt;" not in build_feishu_card(body="第一行<br>第二行")["config"]["summary"]["content"]
    rendered = card_plain_text(card)
    assert "**&lt;at id=all&gt;**" in rendered
    assert "• **&lt;font color=red&gt;** — 链接" in rendered
    assert "> &lt;br&gt;<br>下一行" in rendered
    assert "<font color='grey'>&lt;at id=all&gt;</font>" in rendered
    assert all(value not in rendered for value in ("<at", "<font color=red>", "javascript:", "|---|"))
