"""组会幻灯片的内容预算、证据备注和离线修订。"""
from __future__ import annotations

import re
from copy import deepcopy

from reading.evidence import extract_numbers, number_key
from reading.meeting_pptx_layout import (
    LAYOUT_LIMITS, PLACEHOLDER, SECTIONS, _density, _same_heading, glyph_width, progress_heading, progress_index, safe_text,
    section_number, slide_section,
)


MAX_SLIDES = 80
_BLOCK = re.compile(r"(?:块\s*)?#\s*\d+\b")
_MATH = re.compile(r"\$\$.*?\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]|\\begin\{[^}]+\}.*?\\end\{[^}]+\}", re.S)
_EVIDENCE_LABEL = re.compile(r"^【(?:作者|判断|建议)】\s*")
_WORDS = re.compile(r"[A-Za-z0-9]+(?:[.'’-][A-Za-z0-9]+)*")
_PAGE = r"(?:第\s*(?P<zh>\d+|[一二两三四五六七八九十]+)\s*页|(?:slide|page)\s+(?P<en>\d+))"
_CN_COUNTS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
DEFAULT_PROGRESS = ["2.1 动机/问题", "2.2 框架/流程", "2.3 实验结果", "2.4 TODO"]
_PROGRESS_FIELDS = ("motivation", "framework", "results", "todo")
_PROGRESS_LABELS = (
    r"motivation|(?:研究)?动机(?:\s*[/／]\s*问题)?|(?:研究)?问题|背景|(?:研究)?目标",
    r"framework|(?:方法|技术)?框架(?:\s*[/／]\s*流程)?|(?:实验)?流程|技术路线|方法|实现",
    r"results?|(?:实验|评测)?结果|(?:实验)?数据|实验",
    r"todo|待办(?:事项)?|下一步(?:计划)?|后续计划",
)
_PROGRESS_HINTS = (
    "待补充：本次研究动机与拟解决的问题",
    "待补充：本次方法框架图与关键改动",
    "待补充：本次实验对照数据与结论",
    "待补充：下一步行动与验证计划",
)
_MARKDOWN_BULLET = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)、]\s+)")
_NUMBER_PREFIX = re.compile(r"^\s*\d+(?:[.．]\d+)*[.．、]?\s*")


def _text(value) -> str:
    return safe_text(value).strip() if isinstance(value, str) else ""


def _bullet_text(item) -> str:
    if not isinstance(item, dict):
        return _text(item)
    head = next(filter(None, (_text(item.get(key)) for key in ("lead", "label", "heading", "title"))), "")
    body = next(filter(None, (_text(item.get(key)) for key in ("text", "content", "body", "detail", "summary"))), "")
    return "：".join(filter(None, (head, body)))


def compact(value: str, units: int, words: int) -> str:
    """在可读边界缩短中英文混排，原文由调用处写入备注。"""
    value = " ".join(value.split())
    used = 0.
    end = len(value)
    for index, char in enumerate(value):
        used += glyph_width(char)
        if used > units:
            end = index
            break
    matches = list(_WORDS.finditer(value))
    if len(matches) > words:
        end = min(end, matches[words - 1].end() if words else 0)
    if end == len(value):
        return value
    if 0 < end < len(value) and value[end - 1].isascii() and value[end - 1].isalnum():
        word = next((item for item in matches if item.start() < end < item.end()), None)
        if word and word.start():
            end = word.start()
    while end > 0 and sum(map(glyph_width, value[:end])) + glyph_width("…") > units:
        end -= 1
    return value[:end].rstrip(" 、，；：,;:") + "…" if end else ""


def _notes(*items: str) -> str:
    return "\n\n".join(dict.fromkeys(text for item in items if (text := _text(item))))


class _Budget:
    """每页入屏项共享一份预算。长段落、公式和裁剪前的文本都进备注。"""

    def __init__(self):
        self.remaining = .90
        self.details: list[str] = []

    def line(self, value, units: int, words: int = 65, *, optional: bool = False) -> str:
        original = _text(value)
        cleaned = _EVIDENCE_LABEL.sub("", original)
        for pattern in (_BLOCK, _MATH, PLACEHOLDER):
            cleaned = pattern.sub("", cleaned)
        result = compact(cleaned, units, words)
        result = result if result.strip("… ") else ""
        if _density(result) > self.remaining:
            for size in range(units - 1, 2, -1):
                result = compact(cleaned, size, words)
                if _density(result) <= self.remaining and result.strip("… "):
                    break
            else:
                result = ""
        self.remaining -= _density(result)
        if original and (not result or result != " ".join(original.split())):
            self.details.append(original)
        return result or ("" if optional else "—")

    def bullets(self, value, count, units, words) -> list[str]:
        values = list(filter(None, map(_bullet_text, value)))
        self.details.extend(values[count:])
        return [text for item in values[:count] if (text := self.line(item, units, words, optional=True))]


def _table_record(value, budget: _Budget) -> dict | None:
    if isinstance(value, list) and value:
        value = dict(headers=value[0], rows=value[1:])
    if not isinstance(value, dict):
        return None
    headers, rows = value.get("headers"), value.get("rows")
    if not isinstance(headers, list) and isinstance(rows, list) and rows:
        headers, rows = rows[0], rows[1:]
    if not isinstance(headers, list) or not headers or not isinstance(rows, list):
        return None
    if not rows or not all(isinstance(row, list) for row in rows):
        return None

    def cell(value):
        return str(value) if type(value) in (int, float) else _text(value)

    width = min(len(headers), 6)
    if len(headers) > 6 or len(rows) > 5 or any(len(row) > width for row in rows):
        budget.details.append("\n".join(" | ".join(map(cell, row)) for row in [headers, *rows]))
    units = min(42, max(10, 70 // width))
    headings = [budget.line(cell(value), units, 7) for value in headers[:width]]
    data = []
    for row in rows[:5]:
        data.append([budget.line(cell(value), units, 7) for value in row[:width]] + ["—"] * max(0, width - len(row)))
    highlight = value.get("highlight_row")
    return dict(headers=headings, rows=data, highlight_row=highlight if type(highlight) is int and 0 <= highlight < len(data) else None)


def normalize_slide(raw: dict, *, figure: dict | None = None, note: str = "", outline: dict | None = None) -> dict:
    layout = raw.get("layout")
    if not isinstance(layout, str) or layout not in LAYOUT_LIMITS:
        raise ValueError("幻灯片布局须使用支持的五种版式")
    if not _text(raw.get("title")):
        raise ValueError("每张内容页须有标题")
    if layout == "figure_bullets" and not figure:
        layout = "clean_bullets"
    section = slide_section(raw, outline)
    progress = (outline or {}).get("progress_sections", [])
    heading = _Budget()
    title = heading.line(raw["title"], 37, 17, optional=True) or "组会讨论"
    if section == "progress" and (index := progress_index(raw["title"], progress)) is not None:
        prefix = progress[index]
        suffix = PLACEHOLDER.sub("", raw["title"][len(prefix):]) if raw["title"].startswith(prefix) else ""
        title = prefix + compact(suffix, max(3, 37 - int(sum(map(glyph_width, prefix)))), 12)
        if suffix.startswith(" ") and title != prefix:
            title = prefix + " " + title[len(prefix):]
        heading.details.clear()
    if section == "agenda" and progress:
        title = outline.get("agenda_title") or "汇报提纲"
    budget = _Budget()
    slide = dict(layout=layout, title=title, paper_id=raw.get("paper_id"), section=section)
    if raw.get("tag"):
        slide["tag"] = budget.line(raw["tag"], 12, 5, optional=True)
    if layout == "agenda" and progress and isinstance(raw.get("left"), dict) and isinstance(raw.get("right"), dict):
        for side in ("left", "right"):
            data = raw[side]
            slide[side] = dict(heading=data["heading"], bullets=data["bullets"].copy())
    elif layout == "table_takeaway":
        takeaway = _text(raw.get("takeaway")) or raw["title"]
        slide["takeaway"] = title if _same_heading(takeaway, raw["title"]) else budget.line(takeaway, 50, 16)
        slide["table"] = _table_record(raw.get("table"), budget)
        if slide["table"] is None:
            raise ValueError("表格页须提供表头和至少一行数据")
        budget.details.extend(filter(None, map(_bullet_text, _bullet_values(raw))))
    elif layout == "two_column":
        column_budget = budget.remaining / 2
        cols = raw.get("columns") if isinstance(raw.get("columns"), list) and len(raw.get("columns")) >= 2 else None
        for idx, (side, label) in enumerate((("left", "启发"), ("right", "待验证"))):
            data = raw.get(side) or raw.get(side + "_column") or (cols[idx] if cols else None)
            if not isinstance(data, dict):
                raise ValueError("双栏页须提供 left 和 right")
            column = _Budget()
            column.remaining = column_budget
            slide[side] = dict(
                heading=column.line(data.get("heading") or data.get("title") or label, 21, 8),
                bullets=column.bullets(_bullet_values(data), 3, 32, 13),
            )
            if not slide[side]["bullets"]:
                raise ValueError("双栏页缺少有效要点")
            budget.details.extend(column.details)
        budget.details.extend(filter(None, map(_bullet_text, _bullet_values(raw))))
    else:
        if layout == "figure_bullets":
            slide["figure_path"] = figure["path"]
            slide["caption"] = budget.line(raw.get("caption") or figure.get("caption") or "论文原图",
                                           40, 14, optional=True)
        count, length, words = {
            "agenda": (6, 35, 12), "clean_bullets": (4, 42, 16), "figure_bullets": (4, 32, 14),
        }[layout]
        slide["bullets"] = budget.bullets(_bullet_values(raw), count, length, words)
        if not slide["bullets"]:
            raise ValueError("内容页缺少有效正文要点")
        if layout == "clean_bullets" and raw.get("source"):
            slide["source"] = budget.line(raw["source"], 42, 12, optional=True)
    if layout != "figure_bullets" and raw.get("caption"):
        budget.details.append(_text(raw["caption"]))
    for field in ("source", "takeaway"):
        if field not in slide and raw.get(field):
            budget.details.append(_text(raw[field]))
    details = "\n".join(dict.fromkeys(heading.details + budget.details))
    speaker = raw.get("speaker_notes", "")
    if isinstance(speaker, list):
        speaker = "\n".join(filter(None, map(_text, speaker)))
    # 原证据块由程序附加，模型生成的定位仅在这里作为草稿备注。
    slide["speaker_notes"] = _notes(_text(speaker), note, ("完整表述\n" + details) if details else "")
    return slide


def _progress_kind(title: str) -> int | None:
    label = _NUMBER_PREFIX.sub("", title).strip().rstrip("：:")
    return next((index for index, pattern in enumerate(_PROGRESS_LABELS)
                 if re.fullmatch(pattern, label, re.I)), None)


def progress_kind(title: str) -> int | None:
    kind = _progress_kind(title)
    if kind is not None:
        return kind
    number = section_number(title)
    return int(number[-1]) - 1 if re.fullmatch(r"2\.[1-4]", number) else None


def _progress_target(label: str, headings: list[str]) -> int | None:
    for index, heading in enumerate(headings):
        if label.casefold() == heading.casefold() or label == section_number(heading):
            return index
    kind = _progress_kind(label)
    return next((i for i, title in enumerate(headings) if kind is not None and kind == progress_kind(title)), None)


def _progress_lines(text: str) -> list[str]:
    return [line for raw in text.splitlines() if (line := _MARKDOWN_BULLET.sub("", raw).strip())]


def _progress_paragraphs(text: str):
    for line in _progress_lines(text):
        if "|" in line:
            yield line
        else:
            yield from filter(None, map(str.strip, re.split(r"(?<=[。！？])\s*|[；;]", line)))


def parse_progress(value: str | dict | None, headings: list[str]) -> dict:
    """按模板标题或四类常用字段整理纯文本，保留用户原始数据。"""
    if not headings:
        return {}
    sections: dict = {}
    if isinstance(value, dict):
        for label, content in value.items():
            if not isinstance(label, str):
                raise ValueError("实验进展字段名须为字符串")
            index = _progress_target(label, headings)
            if index is None:
                raise ValueError(f"无法识别实验进展字段：{label}")
            if isinstance(content, str):
                content = _progress_lines(content)
            elif isinstance(content, dict):
                table = content.get("table", content)
                if not _table_record(table, _Budget()):
                    raise ValueError(f"实验进展表格须提供表头和数据：{label}")
                text = content.get("takeaway", "")
                if not isinstance(text, str):
                    raise ValueError("实验进展表格结论须为字符串")
                sections[headings[index]] = dict(lines=_progress_lines(text), table=table)
                continue
            if content is None:
                continue
            if not isinstance(content, list) or not all(isinstance(line, str) for line in content):
                raise ValueError(f"实验进展字段须为文本、文本列表或表格：{label}")
            if lines := [line.strip() for line in content if line.strip()]:
                sections[headings[index]] = dict(lines=lines)
        return sections
    if not value:
        return sections
    current = None
    for raw in _progress_paragraphs(value):
        if re.fullmatch(r"(?:#+\s*)?(?:[二2][、.]\s*)?(?:实验进展|进展汇报)(?:\s*#+)?", raw):
            continue
        label, sep, body = re.split(r"([：:])", raw.lstrip("# ").rstrip("#* "), maxsplit=1) if re.search(r"[：:]", raw) else (
            raw.lstrip("# ").rstrip("#* "), "", ""
        )
        index = _progress_target(label.strip("* "), headings)
        if index is not None:
            current = index
            if not sep or not body.strip():
                continue
            raw = body.strip()
        if current is None:
            if re.search(r"待办|下一步|下周|计划|\b(?:todo|next)\b", raw, re.I):
                kind = 3
            elif re.search(r"旨在|目标|动机|希望|拟解决|要解决", raw):
                kind = 0
            elif re.search(r"结果|对照|准确率|延迟|\b(?:result|latency|accuracy)\b", raw, re.I):
                kind = 2
            elif re.search(r"框架|流程|采用|实现|方法|\b(?:framework|pipeline|implemented)\b", raw, re.I):
                kind = 1
            else:
                kind = 2 if extract_numbers(raw) else 0
            index = _progress_target(_PROGRESS_FIELDS[kind], headings)
        else:
            index = current
        sections.setdefault(headings[index if index is not None else 0], dict(lines=[]))["lines"].append(raw)
    return sections


def _markdown_table(lines: list[str]) -> tuple[dict | None, list[str]]:
    def row(line):
        return [cell.strip() for cell in line.strip("|").split("|")]

    for start in range(len(lines) - 2):
        divider = row(lines[start + 1])
        if "|" not in lines[start] or len(divider) != len(row(lines[start])) or not all(
                re.fullmatch(r":?-{3,}:?", cell) for cell in divider):
            continue
        end = start + 2
        while end < len(lines) and "|" in lines[end] and len(row(lines[end])) == len(divider):
            end += 1
        if end > start + 2:
            return dict(headers=row(lines[start]), rows=[row(line) for line in lines[start + 2:end]]), lines[:start] + lines[end:]
    return None, lines


def progress_slide(title: str, data: dict) -> dict:
    lines = data.get("lines", [])
    table, lines = (data["table"], lines) if "table" in data else _markdown_table(lines)
    kind = progress_kind(title)
    spec = dict(layout="clean_bullets", title=title, section="progress", paper_id=None,
                bullets=lines or [_PROGRESS_HINTS[kind] if kind is not None else "待补充：本小节进展记录"])
    if table is not None:
        spec.update(layout="table_takeaway", takeaway=lines[0] if lines else title, table=table)
    return spec


def progress_agenda(outline: dict, paper_titles: list[str]) -> dict:
    short = [compact(re.split(r"[:：]", title, maxsplit=1)[0], 16, 5) if title else "论文"
             for title in paper_titles]
    return dict(
        layout="agenda", section="agenda", title=outline.get("agenda_title") or "汇报提纲",
        left=dict(heading="一、论文阅读", bullets=short or ["待补充：本次论文清单"]),
        right=dict(heading="二、进展汇报", bullets=outline["progress_sections"].copy()),
        speaker_notes="\n".join(paper_titles),
    )


def _extract_text(rows: list[dict]) -> list[str]:
    return [row["quote"] for row in rows if row["quote_verified"]]


def evidence_notes(paper: dict) -> str:
    lines = [paper["title"], "论文 ID · " + paper["paper_id"], paper["url"]]
    for heading, key in (("主实验原文", "result_excerpts"), ("问题与方法", "problem_and_method"), ("关键结果", "key_results")):
        if items := paper.get(key):
            lines.append(heading)
            for item in items:
                if item["quote_verified"]:
                    locator = f' · 块 #{item["chunk_id"]}' if item["chunk_id"] is not None else ""
                    qualifier = " · 原文预览，比较条件待核对" if item.get("preview") and key == "key_results" else ""
                    lines.append(f'{item["section"]}{locator}{qualifier}\n{item["quote"]}')
    if paper["discussion_questions"]:
        lines.extend(("组会讨论", *paper["discussion_questions"]))
    if paper["project_relevance"]:
        lines.append(paper["project_relevance"])
    for note in paper.get("notes", []):
        lines.append(f'阅读笔记 · {note["kind"]}\n{note["excerpt"]}')
    return "\n".join(filter(None, lines))


def offline_plan(packet: dict, cover: dict, figures: dict, *, tables: bool = False,
                 outline: dict | None = None, progress_context: dict | None = None) -> dict:
    papers = packet["papers"]
    agenda = [paper["title"] for paper in papers]
    if len(agenda) > 6:
        agenda = agenda[:5] + [f"其余 {len(agenda) - 5} 篇论文及讨论"]
    slides = [dict(layout="agenda", title="汇报提纲", bullets=agenda,
                   speaker_notes="\n".join(paper["title"] for paper in papers))]
    for index, paper in enumerate(papers, 1):
        pid = paper["paper_id"]
        source = " · ".join(str(x) for x in (paper.get("venue"), paper.get("year"), pid) if x)
        if paper["reading_depth"] != "body":
            source = ("仅摘要 · " if paper["abstract"] else "仅元数据 · ") + source
        method = _extract_text(paper["problem_and_method"]) or ["现有材料尚未核实研究动机与方法"]
        results = _extract_text(paper["key_results"]) or ["现有材料尚未核实关键结果"]
        question = paper["discussion_questions"][:1]
        if len(method) < 2 and question:
            method += question
        if pid in figures:
            labels = (["研究问题", "方法", "方法细节"] if len(method) >= 3 else ["研究方法", "讨论"])
            method = [f"{label}：{_EVIDENCE_LABEL.sub('', item)}" for label, item in zip(labels, method)]
            if len(method) < 3:
                method.append("图示：核对图中各模块与原文方法的对应关系")
        tag = paper["title"] or f"论文 {index}"
        preview = bool(paper["key_results"] and all(item.get("preview") for item in paper["key_results"]))
        slides.append(dict(
            layout="figure_bullets" if figures.get(pid) else "clean_bullets",
            title="动机与方法", tag=tag, paper_id=pid, bullets=method, source=source,
        ))
        result_slide = dict(layout="clean_bullets", title="核心结果与思考", tag=tag,
                            paper_id=pid, bullets=[*results, *question], source=source,
                            conclusion_title=results[0])
        if preview:
            result_slide["bullets"].insert(0, "实验条件待核对")
        if tables and paper["key_results"]:
            result_slide.update(
                layout="table_takeaway",
                takeaway="实验条件待核对" if preview else results[0],
                table=dict(headers=["原文章节", "原文结果"],
                           rows=[[item["section"], item["quote"]] for item in paper["key_results"]]),
            )
        slides.append(result_slide)
    if outline and outline["progress_sections"]:
        slides[0] = progress_agenda(outline, [paper["title"] for paper in papers])
        for number, slide in enumerate(slides[1:], 1):
            short = compact(re.split(r"[:：]", slide.pop("tag"), maxsplit=1)[0], 12, 4)
            slide["title"] = f"{paper_prefix(outline)}.{number} {short}：{slide['title']}"
        sections = (progress_context or {}).get("sections", {})
        slides.extend(progress_slide(title, sections.get(title, {})) for title in outline["progress_sections"])
    return dict(cover=cover, slides=slides, template_outline=outline or {}, progress_context=progress_context or {})


def paper_prefix(outline: dict) -> str:
    return section_number(outline.get("paper_section_title") or "").split(".")[0] or "1"


def _bullet_values(spec):
    return next((values for key in ("bullets", "points", "items")
                 if isinstance(values := spec.get(key), list) and values), [])


def _slide_number(match, slides: list[dict]) -> int:
    text = match.group("zh") or match.group("en")
    if text.isdecimal():
        number = int(text)
    elif "十" in text:
        tens, _, units = text.partition("十")
        number = _CN_COUNTS.get(tens, 1 if not tens else -10) * 10 + _CN_COUNTS.get(units, 0 if not units else -100)
    else:
        number = _CN_COUNTS.get(text, 0)
    if not 2 <= number <= len(slides) + 1:
        raise ValueError(f"第 {number} 页不可修改：请指定存在的内容页（第 2–{len(slides) + 1} 页）")
    return number - 2


def _editable_lists(spec):
    if spec.get("layout") in ("two_column", "agenda") and "left" in spec:
        return [spec[side]["bullets"] for side in ("left", "right")]
    return [_bullet_values(spec)]


def _bullet_cap(spec: dict, cap: int) -> None:
    for bullets in _editable_lists(spec):
        extra = "\n".join(map(_text, bullets[cap:]))
        if extra:
            spec["speaker_notes"] = _notes(spec.get("speaker_notes", ""), "精简前的要点\n" + extra)
            del bullets[cap:]


def _split(spec: dict) -> list[dict]:
    items = _bullet_values(spec)
    if spec["layout"] == "two_column":
        return [dict(spec, layout="clean_bullets",
                     title=(spec["title"] + " · " if spec.get("section") == "progress" else "") + spec[side]["heading"],
                     bullets=spec[side]["bullets"])
                for side in ("left", "right")]
    if spec["layout"] == "table_takeaway":
        table = dict(spec["table"])
        rows = table["rows"]
        if len(rows) < 2:
            raise ValueError("至少需要两行数据才能拆分表格页")
        pivot = (len(rows) + 1) // 2
        highlights = table.get("highlight_row")
        return [
            dict(spec, title=spec["title"] + " " + suffix,
                 table=dict(table, rows=subset, highlight_row=(highlights - start
                            if type(highlights) is int and start <= highlights < start + len(subset) else None)))
            for suffix, subset, start in (("（上）", rows[:pivot], 0), ("（下）", rows[pivot:], pivot))
        ]
    if len(items) < 2:
        raise ValueError("至少需要两条要点才能拆分此页")
    pivot = (len(items) + 1) // 2
    first = dict(spec, title=spec["title"] + "（上）", bullets=items[:pivot])
    second = dict(spec, title=spec["title"] + "（下）", bullets=items[pivot:])
    if spec["layout"] == "figure_bullets":
        second["layout"] = "clean_bullets"
    return [first, second]


def _comparison(spec: dict) -> None:
    if spec["layout"] == "table_takeaway":
        return
    if spec["layout"] == "two_column":
        columns = [spec[side] for side in ("left", "right")]
        headers = [column["heading"] for column in columns]
        rows = [list(pair) for pair in zip(
            *(column["bullets"] + [""] * (3 - len(column["bullets"])) for column in columns)
        ) if any(pair)]
    else:
        headers = ["对照项", "现有材料"]
        rows = []
        for index, item in enumerate(_bullet_values(spec), 1):
            head, sep, tail = re.split(r"([：:])", item, maxsplit=1) if re.search(r"[：:]", item) else ("", "", item)
            rows.append([head if sep and len(head) <= 12 else f"要点 {index}", tail if sep else item])
    if not rows:
        raise ValueError("当前页缺少可转为表格的内容")
    spec.update(layout="table_takeaway", takeaway=spec["title"], table=dict(headers=headers, rows=rows))


def wants_result_tables(instructions: str) -> bool:
    return bool(re.search(r"(?:结果|数字|数据)[^。；;\n]{0,10}(?:用|以|换成|改成|改为)表格", instructions))


def apply_instructions(plan: dict, instructions: str) -> tuple[dict, bool]:
    """离线处理明确的页码、封面字段、要点上限和常见排版要求。"""
    updated = deepcopy(plan)
    slides = updated["slides"]
    outline = updated.get("template_outline", {})
    headings = outline.get("progress_sections", [])
    applied = False
    edits, instructions = progress_edits(instructions, headings)
    sections = merge_progress_edits(updated.get("progress_context", {}).get("sections", {}), edits)
    for title in edits:
        index = next((i for i, spec in enumerate(slides) if slide_section(spec, outline) == "progress"
                      and progress_index(spec["title"], [title]) is not None), None)
        if index is not None:
            slides[index] = progress_slide(slides[index]["title"], sections[title])
            applied = True
    if edits:
        updated.setdefault("progress_context", {})["sections"] = sections
    for command in re.split(r"[\n；;。]+|[，,]\s*(?=(?:再|把|将|删|标题|姓名|日期|汇报人|精简|给))", instructions):
        page = re.search(_PAGE, command, re.I)
        if page and re.search(r"删(?:除|掉|去)?|移除|\b(?:delete|remove)\b", command, re.I):
            del slides[_slide_number(page, slides)]
            applied = True
            continue
        if page and re.search(r"拆(?:成|分|开)?|\bsplit\b", command, re.I):
            index = _slide_number(page, slides)
            slides[index:index + 1] = _split(slides[index])
            applied = True
            continue
        if page and re.search(r"表格|\btable\b", command, re.I):
            _comparison(slides[_slide_number(page, slides)])
            applied = True
            continue
        if wants_result_tables(command):
            for spec in slides:
                bullets = _bullet_values(spec)
                if "结果" in spec["title"] and bullets and not any("尚未核实关键结果" in item for item in bullets):
                    _comparison(spec)
                    applied = True
        takeaway_request = re.search(r"标题.*(?:一句话|结论式|改成结论)|titles?.*(?:sentence|takeaway)", command, re.I)
        for label, key in ((r"(?:封面)?标题|title", "title"), (r"汇报人|姓名|presenter", "presenter"),
                           (r"日期|date", "date_str")):
            match = re.search(rf"(?:{label})\s*(?:修改为|改成|改为|换成|换为|设为|设置为|to\s+|[:：=])\s*(.+)$",
                              command, re.I)
            if match and not (key == "title" and takeaway_request):
                value = match[1].strip(" “ ” \" ‘ ’ ' 《 》")
                if value:
                    if key == "title" and page:
                        slides[_slide_number(page, slides)]["title"] = value
                    else:
                        updated["cover"][key] = value
                    applied = True
                break
        count = re.search(r"(?:不超过|最多|仅保留|保留|限制为)\s*(\d+|[一二两三四五六])\s*(?:条|点|个)"
                          r"|(?:at most|max(?:imum)?(?: of)?|limit(?: to)?)\s*(\d+)\s*(?:bullet|point)",
                          command, re.I)
        if count:
            number = count[1] or count[2]
            cap = int(number) if number.isdecimal() else _CN_COUNTS[number]
            if not 1 <= cap <= 6:
                raise ValueError("要点上限须为 1 至 6 条")
            for spec in [slides[_slide_number(page, slides)]] if page else slides:
                if headings and slide_section(spec, outline) == "agenda":
                    continue
                _bullet_cap(spec, cap)
            applied = True
        if takeaway_request:
            for spec in [slides[_slide_number(page, slides)]] if page else slides:
                if headings and slide_section(spec, outline) != "papers":
                    continue
                choices = [spec.get("takeaway"), spec.get("conclusion_title"),
                           *(item for group in _editable_lists(spec) for item in group)]
                if result := next((item for item in choices if _text(item)), ""):
                    spec["title"] = result.rstrip("。.!！")
                    applied = True
    if len(slides) > MAX_SLIDES:
        raise ValueError(f"最多支持 {MAX_SLIDES} 张内容页")
    return updated, applied


def _progress_labels(headings: list[str]) -> str:
    labels = {label for title in headings for label in (title, section_number(title)) if label}
    return "|".join(map(re.escape, sorted(labels, key=len, reverse=True)))


def progress_edits(instructions: str, headings: list[str]) -> tuple[dict, str]:
    """提取用户明确给出的修订正文，页码和排版指令不进入数字证据。"""
    if not headings:
        return {}, instructions
    target = _progress_labels(headings)
    pattern = re.compile(
        rf"(?m)(?:^|(?<=[；;]))[^\S\n]*(?:#{{1,6}}[^\S\n]*|(?:请)?"
        r"(?P<prefix>把|将|给|在|修改|更新|补充)?[^\S\n]*)"
        rf"(?P<label>{target})(?![.．\d])\s*(?:"
        r"(?:页\s*)?(?:的?(?:内容|正文|实验结果|待办)\s*)?"
        r"(?P<operation>改为|改成|更新为|修改为|替换为|补充|增加|新增|加入|加一条)"
        r"[^\S\n]*[:：]?|[:：])[^\S\n]*(?P<body>[^\n；;]+)",
        re.I,
    )
    edits = {}
    for match in pattern.finditer(instructions):
        if (index := _progress_target(match["label"], headings)) is not None:
            appending = match["prefix"] == "补充" or match["operation"] in ("补充", "增加", "新增", "加入", "加一条")
            lines = _progress_lines(match["body"])
            if lines:
                edits[headings[index]] = dict(lines=lines, append=appending)
    rest = pattern.sub("", instructions).strip(" \t\r\n；;")
    if re.match(r"^\s*#{1,6}\s+", rest):
        first = rest.splitlines()[0].lstrip("# ").strip()
        if _progress_target(first, headings) is not None:
            return edits | parse_progress(rest, headings), ""
    return edits, rest


def merge_progress_edits(sections: dict, edits: dict) -> dict:
    result = sections.copy()
    for title, edit in edits.items():
        item = {key: value for key, value in edit.items() if key != "append"}
        if edit.get("append"):
            prior = result.get(title, {})
            item = dict(prior, lines=[*prior.get("lines", []), *item["lines"]])
        result[title] = item
    return result


def move_progress_section(instructions: str, headings: list[str]) -> tuple[list[str], str]:
    """只在用户明确指定小节和位置时调整实验进展内部的顺序。"""
    if not headings:
        return headings, instructions
    target = _progress_labels(headings)
    match = re.search(
        rf"(?:把|将)?\s*({target})\s*(?:移动?|放|调|排)(?:到|至|在)\s*({target})\s*(之前|之后|前面|后面|前|后)",
        instructions, re.I,
    )
    if not match or (source := _progress_target(match[1], headings)) is None or (
        destination := _progress_target(match[2], headings)) is None or source == destination:
        return headings, instructions
    order = headings.copy()
    section = order.pop(source)
    order.insert(order.index(headings[destination]) + int(match[3].endswith(("后", "后面"))), section)
    return order, (instructions[:match.start()] + instructions[match.end():]).strip(" \t\r\n；;。")


def check_model_slides(proposed: dict, *, allowed_ids: set[str], evidence: dict | None = None,
                       template_outline: dict | None = None, progress_context: dict | None = None) -> list[dict]:
    slides = proposed.get("slides")
    if not isinstance(slides, list) or len(slides) > MAX_SLIDES:
        raise ValueError("模型返回的内容页数量无效")
    combined = set().union(*(evidence.get(paper_id, ()) for paper_id in allowed_ids)) if evidence is not None else set()
    progress = (template_outline or {}).get("progress_sections", [])
    progress_numbers = {number_key(token) for text in _display_text(progress_context or {})
                        for token in extract_numbers(text)}
    seen_papers = False
    last_progress = -1
    for index, slide in enumerate(slides):
        if not isinstance(slide, dict):
            raise ValueError("模型返回的内容页无效")
        paper_id = slide.get("paper_id")
        if paper_id is not None and (not isinstance(paper_id, str) or paper_id not in allowed_ids):
            raise ValueError("模型返回了未绑定的论文 ID")
        if "section" in slide and (not isinstance(slide["section"], str) or slide["section"] not in SECTIONS):
            raise ValueError("模型返回了无效的章节")
        section = slide_section(slide, template_outline)
        title = _text(slide.get("title"))
        progress_page = progress_index(title, progress)
        if template_outline is not None and not progress and section == "progress":
            raise ValueError("当前模板与输入未要求实验进展")
        if progress:
            if section == "agenda":
                if index != 0 or slide.get("layout") != "agenda" or paper_id is not None:
                    raise ValueError("汇报提纲须为首张内容页")
            elif index == 0:
                raise ValueError("汇报提纲须为首张内容页")
            elif section == "papers":
                if last_progress >= 0 or progress_heading(title, template_outline) or slide.get("layout") == "agenda":
                    raise ValueError("所有论文分析页须排在实验进展之前")
                seen_papers = True
            else:
                if not seen_papers or paper_id is not None:
                    raise ValueError("实验进展须排在论文分析之后且不绑定论文 ID")
                if progress_page not in (last_progress, last_progress + 1):
                    raise ValueError("实验进展须覆盖模板小节并保持模板顺序")
                if slide.get("layout") == "agenda":
                    raise ValueError("实验进展页不能使用提纲版式")
                last_progress = progress_page
        if evidence is None and (section != "progress" or progress_context is None):
            continue
        if paper_id is None and slide.get("layout") not in ("agenda", "clean_bullets", "two_column", "table_takeaway"):
            raise ValueError("模型生成的论文内容页须绑定有效论文 ID")
        # 对论文展示的新实验数字做存在性复核（保留个位序数词 0–9，并允许表格内省略已出现在原文百分数里的 % 符号）。
        raw_allowed = combined if paper_id is None else set((evidence or {}).get(paper_id, ()))
        if section == "progress":
            raw_allowed = raw_allowed | progress_numbers
        allowed = raw_allowed | {val[:-1] for val in raw_allowed if val.endswith("%")}
        if section != "progress":
            allowed |= set("0123456789")
        if progress:
            if section == "agenda":
                # 两栏提纲由程序按已选论文和模板生成。
                continue
            if section == "progress" and progress_page is not None:
                original = progress[progress_page]
                title = title[len(original):] if title.startswith(original) else _NUMBER_PREFIX.sub("", title)
            elif section_number(title).split(".")[0] == paper_prefix(template_outline):
                title = _NUMBER_PREFIX.sub("", title)
        takeaway = slide.get("takeaway")
        if isinstance(takeaway, str) and _same_heading(takeaway, _text(slide.get("title"))):
            takeaway = None
        display = [list(map(_bullet_text, _bullet_values(slide))), title, takeaway,
                   *(slide.get(key) for key in ("caption", "table", "source", "tag"))]
        columns = slide.get("columns")
        for i, side in enumerate(("left", "right")):
            column = slide.get(side) or slide.get(side + "_column") or (
                columns[i] if isinstance(columns, list) and len(columns) > i else None)
            if isinstance(column, dict):
                display.extend((column.get("heading") or column.get("title"),
                                list(map(_bullet_text, _bullet_values(column)))))
        if section == "progress":
            display.append(slide.get("speaker_notes"))
        for text in _display_text(display):
            screen = _BLOCK.sub("", text if section == "progress" else _MATH.sub("", text))
            if section == "progress":
                for heading in progress:
                    screen = re.sub(rf"(?m)^\s*{re.escape(heading)}(?=\s|$)", "", screen)
                screen = re.sub(r"第\s*[0-9](?![\d.%％])(?=\s*(?:[个项条组步页轮次阶段类名位、，：:]|$))", "", screen)
                screen = re.sub(r"(?m)^\s*[0-9][.)、]\s+", "", screen)
            bad = [token for token in extract_numbers(screen) if number_key(token) not in allowed]
            if bad:
                raise ValueError(f"模型返回了组会证据中未出现的实验数字（{', '.join(bad[:5])}）")
    if progress and (not seen_papers or last_progress != len(progress) - 1):
        raise ValueError("实验进展须覆盖模板小节并保持模板顺序")
    return slides


def _display_text(value):
    if isinstance(value, str):
        yield value
    elif type(value) in (int, float):
        yield str(value)
    elif isinstance(value, list):
        for item in value:
            yield from _display_text(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key != "highlight_row":
                yield from _display_text(item)


def model_numbers(paper: dict) -> set[str]:
    quotes = [quote for key in ("problem_and_method", "key_results", "result_excerpts")
              for quote in _extract_text(paper.get(key, []))]
    source = " ".join([paper["paper_id"], paper["title"], str(paper.get("year") or ""), paper["abstract"], *quotes])
    return {number_key(value) for value in extract_numbers(source)}


def normalize_plan(raw: dict, *, figures: dict, source_figures: dict | None = None, evidence: dict | None = None) -> dict:
    content = []
    outline = raw.get("template_outline", {})
    if raw.get("progress_order"):
        outline = dict(outline, progress_sections=raw["progress_order"])
    progress = outline.get("progress_sections", [])
    paper_number = 0
    for slide in raw["slides"]:
        if progress and slide_section(slide, outline) == "papers":
            paper_number += 1
            title = _text(slide.get("title"))
            if section_number(title).split(".")[0] != paper_prefix(outline):
                slide = dict(slide, title=f"{paper_prefix(outline)}.{paper_number} {title}")
        paper_id = slide.get("paper_id")
        page, path = slide.get("source_slide"), slide.get("figure_path")
        prior = (source_figures or {}).get(page) if type(page) is int else None
        explicit = (source_figures or {}).get(path) if isinstance(path, str) else None
        figure = explicit or prior or figures.get(paper_id)
        note = (evidence or {}).get(paper_id, "")
        content.append(normalize_slide(slide, figure=figure, note=note, outline=outline))
    normalized = dict(cover=raw["cover"], slides=content, template_outline=raw.get("template_outline", {}),
                      progress_context=raw.get("progress_context", {}))
    if raw.get("progress_order"):
        normalized["progress_order"] = raw["progress_order"]
    return normalized
