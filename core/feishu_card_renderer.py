"""将科研 IM 回复转换为飞书 Card JSON 2.0 的移动端布局。"""
from __future__ import annotations

import html
import re


_FENCE = re.compile(r"^ {0,3}(`{3,})[^`]*$")
_RULE = re.compile(r"^ {0,3}(?:-{3,}|\*{3,}|_{3,})[ \t]*$")
_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$")
_QUOTE = re.compile(r"^ {0,3}>[ \t]?(.*)$")
_LIST_ITEM = re.compile(r"^([ \t]*)(?:[-*+]|(\d+)\.)[ \t]+(.*)$")
_TABLE_TOKEN = re.compile(r"\\.|(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|\|")
_TABLE_RULE = re.compile(r":?-{3,}:?")
_PAGE_TITLE = re.compile(r"科研助手 \((\d+)/(\d+)\)")
_FOOTER_PREFIX = "ResearchAssistant · "


def _plain_markdown(text: str) -> str:
    # 保留 spec_hash 等单词内部的下划线。
    return re.sub(
        r"([\\\[\]`*~]|(?<!\w)_|_(?!\w))", r"\\\1", html.escape(text, quote=False),
    )


def _plain_paragraph(text: str) -> str:
    escaped = _plain_markdown(text)
    escaped = re.sub(r"^([ \t]*)([#=+\-])", r"\1\\\2", escaped, flags=re.MULTILINE)
    escaped = re.sub(r"^([ \t]*\d+)([.)])(?=[ \t])", r"\1\\\2", escaped, flags=re.MULTILINE)
    return escaped.replace("\n", "<br>")


def _markdown(content: str, **style: str) -> dict:
    return {"tag": "markdown", "content": content, **style}


def _bold(text: str) -> str:
    return text if text.startswith(("**", "__", "`")) else f"**{text}**"


def card_plain_text(card: dict) -> str:
    """按显示顺序提取 Markdown 元素的内容，包括折叠面板的标题和正文。"""
    def contents(value):
        if isinstance(value, dict):
            if value.get("tag") == "markdown":
                yield value["content"]
            else:
                for child in value.values():
                    yield from contents(child)
        elif isinstance(value, list):
            for child in value:
                yield from contents(child)

    return "\n\n".join(contents(card))


def build_collapsible_panel(title: str, elements: list[dict], *, expanded: bool = False) -> dict:
    return {
        "tag": "collapsible_panel",
        "expanded": bool(expanded),
        "padding": "8px 10px 8px 10px",
        "vertical_spacing": "6px",
        "border": {"color": "grey", "corner_radius": "6px"},
        "header": {
            "title": _markdown(f"**{_plain_markdown(title)}**"),
            "vertical_align": "center",
            "padding": "4px 4px 4px 4px",
            "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "color": "grey"},
            "icon_position": "follow_text",
            "icon_expanded_angle": -180,
        },
        "elements": elements,
    }


def _table_cells(line: str) -> list[str] | None:
    line = line.strip()
    if not line.startswith("|") or not line.endswith("|"):
        return None
    pipes = [match.start() for match in _TABLE_TOKEN.finditer(line) if match[0] == "|"]
    if len(pipes) < 2 or pipes[0] != 0 or pipes[-1] != len(line) - 1:
        return None
    return [line[left + 1:right].strip() for left, right in zip(pipes, pipes[1:])]


def _table_row(headers: list[str], cells: list[str]) -> str:
    first = _bold(cells[0]) if cells[0] else ""
    if max(len(headers), len(cells)) <= 2:
        second = cells[1] if len(cells) == 2 else ""
        return f"• {first} — {second}" if first and second else f"• {first or second}"
    lines = [first] if first else []
    for index, value in enumerate(cells[1:], 1):
        if value and value not in {"—", "-"}:
            label = headers[index] if index < len(headers) and headers[index] else f"第 {index + 1} 列"
            lines.append(f"· {label}：{value}")
    return "<br>".join(lines)


def _read_table(lines: list[str], start: int) -> tuple[list[str], int] | None:
    if start + 1 >= len(lines):
        return None
    headers = _table_cells(lines[start])
    rules = _table_cells(lines[start + 1]) if headers else None
    if not rules or len(headers) != len(rules) or not all(_TABLE_RULE.fullmatch(cell) for cell in rules):
        return None
    index = start + 2
    rows = []
    while index < len(lines) and (cells := _table_cells(lines[index])) is not None:
        if content := _table_row(headers, cells):
            rows.append(content)
        index += 1
    if index == start + 2:
        rows.append(" · ".join(headers))
    return rows, index


def _fence_end(lines: list[str], start: int, length: int) -> int:
    close = re.compile(r"^ {0,3}`{%d,}[ \t]*$" % length)
    for index in range(start + 1, len(lines)):
        if close.fullmatch(lines[index]):
            return index + 1
    return len(lines)


def linearize_feishu_tables(text: str) -> str:
    """分页前展开表格，让后续卡片的行仍带有对应列名。"""
    lines = text.split("\n")
    result = []
    index = 0
    while index < len(lines):
        if fence := _FENCE.match(lines[index]):
            end = _fence_end(lines, index, len(fence[1]))
            result.extend(lines[index:end])
            index = end
        elif table := _read_table(lines, index):
            rows, index = table
            result.extend(("", "\n\n".join(rows), ""))
        else:
            result.append(lines[index])
            index += 1
    return "\n".join(result)


def _research_elements(lines: list[str]) -> list[dict]:
    elements = []
    paragraph = []
    list_item = []
    list_indent = 0

    def flush():
        if paragraph:
            elements.append(_markdown("<br>".join(paragraph)))
            paragraph.clear()
        if list_item:
            elements.append(_markdown("<br>".join(list_item)))
            list_item.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip():
            flush()
        elif fence := _FENCE.match(line):
            flush()
            start = index - 1
            index = _fence_end(lines, start, len(fence[1]))
            elements.append(_markdown("\n".join(lines[start:index])))
        elif _RULE.fullmatch(line):
            flush()
            if elements and elements[-1]["tag"] != "hr":
                elements.append({"tag": "hr"})
        elif heading := _HEADING.match(line):
            flush()
            heading_text = re.sub(r"[ \t]+#+$", "", heading[1]).strip()
            if not heading_text.startswith(("**", "__")):
                heading_text = f"**{heading_text}**"
            elements.append(_markdown(heading_text, text_size="heading-4"))
        elif quote := _QUOTE.match(line):
            flush()
            quoted = [quote[1]]
            while index < len(lines) and (quote := _QUOTE.match(lines[index])):
                quoted.append(quote[1])
                index += 1
            elements.append(_markdown("> " + "<br>".join(quoted)))
        elif table := _read_table(lines, index - 1):
            flush()
            rows, index = table
            elements.extend(_markdown(row) for row in rows)
        elif item := _LIST_ITEM.match(line):
            indent = len(item[1].expandtabs(4))
            if list_item and indent >= list_indent + 2:
                list_item.append(f"◦ {item[3]}")
            else:
                flush()
                list_indent = indent
                marker = f"{item[2]}." if item[2] else "•"
                list_item.append(f"{marker} {item[3]}")
        elif list_item:
            list_item.append(line.strip())
        else:
            paragraph.append(line.strip())
    flush()
    if elements and elements[-1]["tag"] == "hr":
        elements.pop()
    return elements


def render_markdown_elements(
    text: str, *, research_markdown: bool = True, max_elements: int = 36,
) -> list[dict]:
    """按块生成卡片元素，达到预算时把剩余内容合并进末块。"""
    if max_elements < 1:
        raise ValueError("元素预算须为正数")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if research_markdown:
        elements = _research_elements(text.split("\n"))
    else:
        paragraphs = re.split(r"\n(?:[ \t]*\n)+", text.strip())
        elements = [_markdown(_plain_paragraph(part)) for part in paragraphs if part]
    if len(elements) > max_elements:
        cut = max_elements - 1
        # 分割线留在合并块内，且不会把后续正文变成分割线组件。
        combined = "\n\n".join(element.get("content", "---") for element in elements[cut:])
        elements[cut:] = [_markdown(combined)]
    return elements


def _summary(text: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"!?\[([^\]\n]+)\]\((?:[^()\n]|\([^()\n]*\))*\)", r"\1", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}|>|[-+*]|\d+\.)[ \t]+", "", text)
    text = re.sub(r"`+|\*+|~+|(?<!\w)_+|_+(?!\w)|(?<!\\)\|", "", text)
    return " ".join(text.replace("<", "&lt;").replace(">", "&gt;").split())[:80]


def build_feishu_card(
    *, title: str = "", body: str = "", footer: str = "", severity: str = "info",
    research_markdown: bool = True, extra_elements: list[dict] | None = None,
) -> dict:
    """构建无横幅的飞书卡片。科研 Markdown 应先经过 IM 安全清理。"""
    elements = []
    if page := _PAGE_TITLE.fullmatch(title):
        elements.append(_markdown(f"<font color='grey'>第 {page[1]} / {page[2]} 部分</font>", text_size="notation"))
    elif title and title not in {"科研助手", "科研 Bot"}:
        prefix = {"critical": "🔴 ", "recovery": "🟢 "}.get(severity, "")
        escaped_title = _plain_markdown(title).replace("\n", "<br>")
        elements.append(_markdown(f"**{prefix}{escaped_title}**", text_size="heading-4"))
    elements.extend(render_markdown_elements(body, research_markdown=research_markdown))
    elements.extend(extra_elements or [])
    if footer:
        display = footer.removeprefix(_FOOTER_PREFIX) or footer
        escaped_footer = _plain_markdown(display).replace("\n", "<br>")
        elements.extend((
            {"tag": "hr"},
            _markdown(f"<font color='grey'>{escaped_footer}</font>", text_size="notation"),
        ))
    preview = title if page or title not in {"", "科研助手", "科研 Bot"} else body
    summary = _summary(preview) or _summary(title)
    return {
        "schema": "2.0",
        "config": {"width_mode": "fill", "summary": {"content": summary}},
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 10px 12px",
            "vertical_spacing": "8px",
            "elements": elements,
        },
    }
