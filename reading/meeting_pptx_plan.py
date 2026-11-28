"""组会幻灯片的内容预算、证据备注和离线修订。"""
from __future__ import annotations

import re
from copy import deepcopy

from reading.evidence import extract_numbers, number_key
from reading.meeting_pptx_layout import LAYOUT_LIMITS, PLACEHOLDER, _density, _same_heading, glyph_width, safe_text


MAX_SLIDES = 80
_BLOCK = re.compile(r"(?:块\s*)?#\s*\d+\b")
_MATH = re.compile(r"\$\$.*?\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]|\\begin\{[^}]+\}.*?\\end\{[^}]+\}", re.S)
_EVIDENCE_LABEL = re.compile(r"^【(?:作者|判断|建议)】\s*")
_WORDS = re.compile(r"[A-Za-z0-9]+(?:[.'’-][A-Za-z0-9]+)*")
_PAGE = r"(?:第\s*(?P<zh>\d+|[一二两三四五六七八九十]+)\s*页|(?:slide|page)\s+(?P<en>\d+))"
_CN_COUNTS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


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


def normalize_slide(raw: dict, *, figure: dict | None = None, note: str = "") -> dict:
    layout = raw.get("layout")
    if not isinstance(layout, str) or layout not in LAYOUT_LIMITS:
        raise ValueError("幻灯片布局须使用支持的五种版式")
    if not _text(raw.get("title")):
        raise ValueError("每张内容页须有标题")
    if layout == "figure_bullets" and not figure:
        layout = "clean_bullets"
    heading = _Budget()
    title = heading.line(raw["title"], 37, 17, optional=True) or "组会讨论"
    budget = _Budget()
    slide = dict(layout=layout, title=title, paper_id=raw.get("paper_id"))
    if raw.get("tag"):
        slide["tag"] = budget.line(raw["tag"], 12, 5, optional=True)
    if layout == "table_takeaway":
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


def offline_plan(packet: dict, cover: dict, figures: dict, *, tables: bool = False) -> dict:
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
    return dict(cover=cover, slides=slides)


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
    if spec.get("layout") == "two_column":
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
        return [dict(spec, layout="clean_bullets", title=spec[side]["heading"], bullets=spec[side]["bullets"])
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
    applied = False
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
                _bullet_cap(spec, cap)
            applied = True
        if takeaway_request:
            for spec in [slides[_slide_number(page, slides)]] if page else slides:
                choices = [spec.get("takeaway"), spec.get("conclusion_title"),
                           *(item for group in _editable_lists(spec) for item in group)]
                if result := next((item for item in choices if _text(item)), ""):
                    spec["title"] = result.rstrip("。.!！")
                    applied = True
    if len(slides) > MAX_SLIDES:
        raise ValueError(f"最多支持 {MAX_SLIDES} 张内容页")
    return updated, applied


def check_model_slides(proposed: dict, *, allowed_ids: set[str], evidence: dict | None = None) -> list[dict]:
    slides = proposed.get("slides")
    if not isinstance(slides, list) or len(slides) > MAX_SLIDES:
        raise ValueError("模型返回的内容页数量无效")
    combined = set().union(*(evidence.get(paper_id, ()) for paper_id in allowed_ids)) if evidence is not None else set()
    for slide in slides:
        if not isinstance(slide, dict):
            raise ValueError("模型返回的内容页无效")
        paper_id = slide.get("paper_id")
        if paper_id is not None and (not isinstance(paper_id, str) or paper_id not in allowed_ids):
            raise ValueError("模型返回了未绑定的论文 ID")
        if evidence is None:
            continue
        if paper_id is None and slide.get("layout") not in ("agenda", "clean_bullets", "two_column", "table_takeaway"):
            raise ValueError("模型生成的论文内容页须绑定有效论文 ID")
        # 对论文展示的新实验数字做存在性复核（保留个位序数词 0–9，并允许表格内省略已出现在原文百分数里的 % 符号）。
        raw_allowed = combined if paper_id is None else set(evidence.get(paper_id, ()))
        allowed = raw_allowed | {val[:-1] for val in raw_allowed if val.endswith("%")} | {str(i) for i in range(10)}
        display = [list(map(_bullet_text, _bullet_values(slide))),
                   *(slide.get(key) for key in ("title", "caption", "table", "takeaway"))]
        for side in ("left", "right"):
            if isinstance(column := slide.get(side), dict):
                display.extend((column.get("heading") or column.get("title"),
                                list(map(_bullet_text, _bullet_values(column)))))
        for text in _display_text(display):
            screen = _BLOCK.sub("", _MATH.sub("", text))
            bad = [token for token in extract_numbers(screen) if number_key(token) not in allowed]
            if bad:
                raise ValueError(f"模型返回了组会证据中未出现的实验数字（{', '.join(bad[:5])}）")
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
    for slide in raw["slides"]:
        paper_id = slide.get("paper_id")
        page, path = slide.get("source_slide"), slide.get("figure_path")
        prior = (source_figures or {}).get(page) if type(page) is int else None
        explicit = (source_figures or {}).get(path) if isinstance(path, str) else None
        figure = explicit or prior or figures.get(paper_id)
        note = (evidence or {}).get(paper_id, "")
        content.append(normalize_slide(slide, figure=figure, note=note))
    return dict(cover=raw["cover"], slides=content)
