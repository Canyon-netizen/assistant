"""组会 PPT 的 OOXML 模板、排版及离线质检。"""
from __future__ import annotations

import os

import math
import re
import unicodedata
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from lxml.etree import XMLSyntaxError
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.parts.slide import SlidePart
from pptx.util import Pt


EMU = 914400
MAX_PPTX = 50 * 1024**2
BLUE, INK, GRAY = "1F4E79", "222222", "666666"
TITLE_TYPES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}
BODY_TYPES = {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT}
PLACEHOLDER = re.compile(
    r"(?<![a-z])(?:lorem(?:\s+ipsum)?|TODO)(?![a-z])|写清楚当前任务|列出当前实验|"
    r"单击(?:此处)?(?:以)?添加|click to (?:add|edit)|"
    r"(?:^|[\s：:【\[\{])姓名(?=$|[\s：:】\]\}])",
    re.I | re.M,
)
DATE = re.compile(r"(?<!\d)(\d{4})(\s*[-/.年]\s*)(\d{1,2})(\s*[-/.月]\s*)(\d{1,2})(\s*日)?(?!\d)")
XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
LAYOUT_LIMITS = {"agenda": 6, "figure_bullets": 4, "table_takeaway": 0,
                 "clean_bullets": 4, "two_column": 3}
_TAG_NAME, _SOURCE_NAME = "组会论文标签", "组会来源"
_SECTION_NAME = "组会章节："
SECTIONS = {"agenda", "papers", "progress"}
AGENDA_TITLE = re.compile(r"^(?:(?:组会|汇报|报告)?(?:提纲|目录)|agenda|outline)$", re.I)
PAPER_TITLE = re.compile(r"论文阅读|论文分析|文献")
PROGRESS_PART = re.compile(r"进展汇报|(?:实验|研究|课题|项目)进展")
PROGRESS_SUBSECTION = re.compile(r"动机\s*[/／]\s*问题|框架\s*[/／]\s*流程|实验结果|\bTODO\b", re.I)
SECTION_NUMBER = re.compile(r"^\s*(\d+(?:[.．]\d+)*)(?![.．]\d|\d|[%％])(?=$|[\s.．、：:]|[^\x00-\x7f])")


def section_number(title: str) -> str:
    match = SECTION_NUMBER.match(title)
    return match[1].replace("．", ".") if match else ""


def progress_index(title: str, sections: list[str]) -> int | None:
    exact = next((index for index, heading in enumerate(sections) if title.casefold() == heading.casefold()), None)
    if exact is not None:
        return exact
    number = section_number(title)
    for index, heading in enumerate(sections):
        suffix = title[len(heading):]
        if (number and number == section_number(heading) or title.casefold().startswith(heading.casefold())
                and re.match(r"[\s：:（(①-⑳]", suffix)):
            return index
    return None


def outline_from_titles(titles: list[str], *, agenda_text: str = "") -> dict:
    agenda = next((title for title in titles if AGENDA_TITLE.fullmatch(title)), None)
    paper_index = next((i for i, title in enumerate(titles) if PAPER_TITLE.search(title)), None)
    paper = titles[paper_index] if paper_index is not None else None
    progress = []
    if paper_index is not None:
        after = [title for title in titles[paper_index + 1:] if title and title != agenda]
        paper_number = section_number(paper).split(".")[0]
        agenda_progress = PROGRESS_PART.search(agenda_text)
        numbered_progress = paper_number == "1" and (
            agenda_progress or any(section_number(title).startswith("2.") and PROGRESS_SUBSECTION.search(title)
                                   for title in after)
        )
        subsection_count = sum(bool(PROGRESS_SUBSECTION.search(title)) for title in after)
        for i, title in enumerate(after):
            number = section_number(title).split(".")[0]
            if (number == "2" and numbered_progress
                    or PROGRESS_PART.search(title)
                    or PROGRESS_SUBSECTION.search(title) and (agenda_progress or subsection_count >= 2)):
                for heading in after[i:]:
                    if heading not in progress:
                        progress.append(heading)
                break
    return dict(agenda_title=agenda, paper_section_title=paper, progress_sections=progress)


def local_file(value: str | Path, suffixes: set[str], max_size: int) -> Path:
    """只接受指定后缀的本机常规文件。"""
    path = local_path(value, suffixes)
    resolved = path.resolve()
    if resolved.suffix.lower() not in suffixes:
        raise ValueError("链接目标的文件后缀不符")
    if not resolved.exists():
        raise FileNotFoundError(f"文件不存在：{path}")
    if not resolved.is_file() or not 0 < resolved.stat().st_size <= max_size:
        raise ValueError(f"需要不超过 {max_size // 1024**2} MiB 的常规文件：{path}")
    return resolved


def approved_file(value):
    from app.backend.security import validate_agent_workdir

    raw = Path(os.path.normpath(str(value))).expanduser()
    parent = raw.absolute().parent
    while not parent.exists():
        parent = parent.parent
    base = validate_agent_workdir(str(parent))
    root = str(base.resolve())
    candidate = str(raw.resolve())
    if not candidate.startswith(root + os.sep):
        raise ValueError("路径越界")
    return Path(candidate)


def local_path(value: str | Path, suffixes: set[str]) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip() or "\0" in str(value):
        raise ValueError("需要有效的本机文件路径")
    if isinstance(value, str) and "://" in value:
        raise ValueError("仅支持本机文件路径")
    path = approved_file(value)
    if path.suffix.lower() not in suffixes:
        raise ValueError("文件后缀须为 " + "、".join(sorted(suffixes)))
    return path


def open_pptx(path: Path):
    """限制解压尺寸，拒绝 XML 实体、重复项和越界的包内路径。"""
    try:
        with path.open("rb") as handle:
            with ZipFile(handle) as package:
                entries = package.infolist()
                names = {entry.filename for entry in entries}
                if (
                    len(entries) != len(names) or len(entries) > 10000
                    or sum(entry.file_size for entry in entries) > 256 * 1024**2
                    or any(name.startswith("/") or "\\" in name or ".." in name.split("/") for name in names)
                    or "[Content_Types].xml" not in names
                ):
                    raise ValueError("PPTX 包结构无效或超过大小限制")
                # 由 defusedxml 验证后再交给 python-pptx。
                for entry in entries:
                    if entry.filename.lower().endswith((".xml", ".rels")):
                        fromstring(package.read(entry), forbid_dtd=True)
            handle.seek(0)
            prs = Presentation(handle)
        if prs.slide_width <= 0 or prs.slide_height <= 0:
            raise ValueError("PPTX 画布尺寸须大于零")
        return prs
    except (BadZipFile, DefusedXmlException, XMLSyntaxError, SyntaxError, KeyError, TypeError, AttributeError,
            RuntimeError, NotImplementedError) as exc:
        raise ValueError("无法读取有效的 PPTX 文件") from exc


def _inch(value) -> float:
    return round((value or 0) / EMU, 4)


def _bounds(shape) -> tuple[float, float, float, float]:
    return tuple(_inch(v) for v in (shape.left, shape.top, shape.width, shape.height))


def _title(slide):
    return next((sh for sh in slide.placeholders if _kind(sh) in TITLE_TYPES), None)


def _layouts(prs):
    return [layout for master in prs.slide_masters for layout in master.slide_layouts]


def _kind(shape):
    return shape.placeholder_format.type if shape.is_placeholder else None


def infer_layouts(prs):
    layouts = _layouts(prs)
    if not layouts:
        raise ValueError("PPTX 没有可用版式")
    used = [slide.slide_layout.part for slide in list(prs.slides)[1:]]

    def cover_score(layout):
        kinds = {_kind(sh) for sh in layout.placeholders}
        return (PP_PLACEHOLDER.CENTER_TITLE in kinds, PP_PLACEHOLDER.SUBTITLE in kinds)

    def content_score(layout):
        title = _title(layout)
        if title is None:
            return (-1, False, 0, 0)
        boxes = [sh for sh in layout.placeholders if _kind(sh) in BODY_TYPES]
        broad = (title.width or 0) >= prs.slide_width * .55 and (title.top or 0) < prs.slide_height * .19
        rank = 3 if broad and len(boxes) == 1 and (boxes[0].width or 0) > prs.slide_width * .55 else (
            2 if broad and not boxes else 1 if broad else 0
        )
        return rank, "竖排" not in layout.name and "vertical" not in layout.name.lower(), used.count(layout.part), -len(boxes)

    cover = prs.slides[0].slide_layout if len(prs.slides) else max(layouts, key=cover_score)
    return layouts, cover, max(layouts, key=content_score)


def template_summary(prs) -> dict:
    layouts, cover, content = infer_layouts(prs)
    summaries = []
    for index, layout in enumerate(layouts):
        placeholders = [
            dict(name=sh.name, type=_kind(sh).name, idx=sh.placeholder_format.idx,
                 **dict(zip(("left", "top", "width", "height"), _bounds(sh))))
            for sh in layout.placeholders
        ]
        summaries.append(dict(index=index, name=layout.name, master=layout.slide_master.name,
                              placeholders=placeholders))
    titles = [slide_title(slide) for slide in prs.slides]
    return dict(
        width_inches=_inch(prs.slide_width), height_inches=_inch(prs.slide_height),
        layouts=summaries, cover_layout=summaries[layouts.index(cover)],
        content_layout=summaries[layouts.index(content)], slide_count=len(prs.slides),
        slide_titles=titles, template_outline=template_outline(prs, titles),
    )


def slide_title(slide) -> str:
    shape = _title(slide)
    if shape is None:
        shape = next((sh for sh in slide.shapes if sh.has_text_frame and sh.text.strip()
                      and _kind(sh) not in {PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER,
                                            PP_PLACEHOLDER.SLIDE_NUMBER}), None)
    return shape.text.strip() if shape is not None else ""


def template_outline(prs, titles: list[str] | None = None) -> dict:
    if titles is None:
        titles = [slide_title(slide) for slide in prs.slides]
    agenda_text = "\n".join(shape.text for slide, title in zip(prs.slides, titles)
                            if AGENDA_TITLE.fullmatch(title) for shape in slide.shapes if shape.has_text_frame)
    outline = outline_from_titles(titles[1:], agenda_text=agenda_text)
    progress = []
    for slide, title in zip(prs.slides, titles):
        if slide.name == _SECTION_NAME + "progress" and progress_index(title, progress) is None:
            progress.append(title)
    if progress:
        outline["progress_sections"] = progress
        if not outline["paper_section_title"]:
            outline["paper_section_title"] = next(
                (title for slide, title in zip(prs.slides, titles) if slide.name == _SECTION_NAME + "papers"), None,
            )
    return outline


def slide_section(spec: dict, outline: dict | None = None) -> str:
    section = spec.get("section")
    if isinstance(section, str) and section in SECTIONS:
        return section
    outline = outline or {}
    title = spec.get("title")
    title = title.strip() if isinstance(title, str) else ""
    if spec.get("layout") == "agenda" or title == outline.get("agenda_title") or AGENDA_TITLE.fullmatch(title):
        return "agenda"
    if not spec.get("paper_id") and progress_heading(title, outline):
        return "progress"
    return "papers"


def progress_heading(title: str, outline: dict) -> bool:
    headings = outline.get("progress_sections", [])
    if progress_index(title, headings) is not None:
        return True
    part = section_number(title).split(".")[0]
    paper_part = section_number(outline.get("paper_section_title") or "").split(".")[0] or "1"
    return bool(part and part != paper_part and any(section_number(item).split(".")[0] == part for item in headings))


def safe_text(value: str) -> str:
    return XML_INVALID.sub("", value)


def _replace_span(runs, start: int, end: int, replacement: str) -> None:
    """按字符区间更新原 run。保留跨 run 文本原有的格式边界。"""
    overlaps = []
    offset = 0
    for run in runs:
        length = len(run.text)
        left, right = max(0, start - offset), min(length, end - offset)
        if left < right:
            overlaps.append((run, left, right))
        offset += length
    for index, (run, left, right) in enumerate(overlaps):
        count = right - left if index < len(overlaps) - 1 else len(replacement)
        run.text = run.text[:left] + replacement[:count] + run.text[right:]
        replacement = replacement[count:]


def _replace_full(paragraph, value: str) -> None:
    runs = list(paragraph.runs)
    length = sum(len(run.text) for run in runs)
    if length:
        _replace_span(runs, 0, length, value)
    elif runs:
        runs[0].text = value


def _fit_cover_text(value: str, shape, paragraph, default_size: int) -> str:
    # 基于原字体和原文本框保留单行上屏空间。
    width = (shape.width - shape.text_frame.margin_left - shape.text_frame.margin_right) / 12700
    capacity = .98 * width / _font_size(paragraph, default_size)
    if sum(map(glyph_width, value)) <= capacity:
        return value
    used = glyph_width("…")
    for index, char in enumerate(value):
        used += glyph_width(char)
        if used > capacity:
            return value[:index].rstrip() + "…"
    return value


def _existing_cover(slide, cover: dict) -> list[str]:
    overflow = []
    texts = [shape for shape in slide.shapes if shape.has_text_frame]
    title = _title(slide)
    if title is None:
        title = next((shape for shape in texts if shape.text.strip()), None)
    if title is not None and "title" in cover and " ".join(title.text.split()) != cover["title"]:
        paragraphs = [p for p in title.text_frame.paragraphs if p.runs]
        for index, paragraph in enumerate(paragraphs):
            value = _fit_cover_text(cover["title"], title, paragraph, 32) if index == 0 else ""
            if index == 0 and value != cover["title"]:
                overflow.append(cover["title"])
            _replace_full(paragraph, value)

    presenter_set = date_set = False
    auxiliary = [shape for shape in texts if title is None or shape.shape_id != title.shape_id]
    for shape in auxiliary:
        for paragraph in shape.text_frame.paragraphs:
            runs = list(paragraph.runs)
            line = "".join(run.text for run in runs)
            date = DATE.search(line)
            date_prompt = re.search(r"(?:\{\{\s*(?:date|日期)\s*\}\}|^\s*日期\s*$)", line, re.I)
            presenter = re.search(r"\{\{\s*(?:presenter|姓名)\s*\}\}|(?:姓名|汇报人|presenter)[：:]\s*(?P<name>[^·|]+)|姓名", line, re.I)
            if presenter and "presenter" in cover:
                start, end = presenter.span("name") if presenter["name"] else presenter.span()
                if date and start < date.start() < end:
                    end = len(line[:date.start()].rstrip())
                value = _fit_cover_text(cover["presenter"], shape, paragraph, 20)
                if value != cover["presenter"]:
                    overflow.append(cover["presenter"])
                _replace_span(runs, start, end, value)
                presenter_set = True
                line = "".join(run.text for run in runs)
                date = DATE.search(line)
                date_prompt = re.search(r"(?:\{\{\s*(?:date|日期)\s*\}\}|^\s*日期\s*$)", line, re.I)
            if "date_str" not in cover:
                continue
            new_date = DATE.fullmatch(cover["date_str"])
            if date and new_date:
                # 年、月、日分属不同 run 时，逐个替换数字以保留各段字体。
                for group in (5, 3, 1):
                    _replace_span(runs, *date.span(group), new_date[group])
                date_set = True
            elif date or date_prompt:
                _replace_span(runs, *(date or date_prompt).span(), cover["date_str"])
                date_set = True
    subtitle = next((shape for shape in auxiliary if _kind(shape) == PP_PLACEHOLDER.SUBTITLE), None)
    if subtitle is not None:
        generic = [p for p in subtitle.text_frame.paragraphs if p.runs and p.text.strip()
                   and not DATE.search(p.text) and p.text.strip() not in (cover.get("presenter"), cover.get("date_str"))]
        missing = [cover[key] for key, done in (("presenter", presenter_set), ("date_str", date_set))
                   if not done and key in cover and cover[key]]
        if len(generic) == 1 and missing:
            value = " · ".join(missing)
            fitted = _fit_cover_text(value, subtitle, generic[0], 20)
            if fitted != value:
                overflow.append(value)
            _replace_full(generic[0], fitted)
    return overflow


def _keep_cover(prs) -> None:
    """先删列表和附属展示引用，再释放 PresentationPart 关系。"""
    nodes = list(prs.slides._sldIdLst)[1:]
    removed_ids = {str(node.id) for node in nodes}
    removed_rels = {node.rId for node in nodes}
    for node in list(prs._element.iter()):
        if node.tag == qn("p:sld") and node.get(qn("r:id")) in removed_rels:
            node.getparent().remove(node)
        elif node.tag.endswith("}sldId") and node.get("id") in removed_ids:
            node.getparent().remove(node)
    for node in nodes:
        prs.part.drop_rel(node.rId)
    # 示例页分节与生成后的分页不再对应，移除原分节和已无成员的自定义放映。
    for node in list(prs._element.iter()):
        if node.tag.endswith("}sectionLst") or (node.tag == qn("p:custShow")
                                                and not node.xpath(".//p:sld")):
            node.getparent().remove(node)
    for node in list(prs._element.xpath("./p:custShowLst | ./p:extLst/p:ext | ./p:extLst"))[::-1]:
        if not len(node):
            node.getparent().remove(node)
    # 封面跳转有时仍引用示例页。为这些未列入放映的部件腾开新增页使用的文件名，
    # 同时让 python-pptx 在保存时更新关系目标，封面形状本身无需改动。
    package = prs.part.package
    cover = prs.slides[0].part
    for part in list(package.iter_parts()):
        if isinstance(part, SlidePart) and part is not cover:
            part.partname = package.next_partname("/ppt/slides/linkedSlide%d.xml")


def _page_number(slide, layout, page: int) -> None:
    template = next((sh for sh in layout.placeholders if _kind(sh) == PP_PLACEHOLDER.SLIDE_NUMBER), None)
    if template is None:
        return
    source = next((sh for sh in slide.placeholders if _kind(sh) == PP_PLACEHOLDER.SLIDE_NUMBER), None)
    if source is None:
        node = deepcopy(template._element)
        node.find(".//" + qn("p:cNvPr")).set("id", str(slide.shapes._next_shape_id))
        slide.shapes._spTree.insert_element_before(node, "p:extLst")
    else:
        node = source._element
    if not node.xpath(".//a:fld"):
        paragraph = node.xpath(".//a:p")[0]
        field = OxmlElement("a:fld")
        field.set("type", "slidenum")
        paragraph.insert(0, field)
    for field in node.xpath(".//a:fld"):
        field.set("id", "{" + str(uuid4()).upper() + "}")
        text = field.find(qn("a:t"))
        if text is None:
            text = OxmlElement("a:t")
            field.append(text)
        text.text = str(page)


def glyph_width(char: str) -> float:
    if unicodedata.combining(char):
        return 0
    if unicodedata.east_asian_width(char) in ("F", "W") or ord(char) >= 0x1F000:
        return 1
    if char in "ilI.!,:'|` ":
        return .29
    return .84 if char in "WM@%—" else .61 if char.isupper() else .53


def _line_count(text: str, width_pt: float, font: float, *, wrap: bool = True) -> int:
    lines = 0
    capacity = max(width_pt / font, 1)
    for line in re.split(r"[\n\v]", text):
        lines += 1
        used = 0.0
        for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9._%+’'-]*|.", line):
            size = sum(glyph_width(char) for char in token)
            if not wrap:
                continue
            if used and used + size > capacity:
                lines += 1
                used = 0
                if token.isspace():
                    continue
            if size > capacity:
                lines += math.ceil(size / capacity) - 1
                size %= capacity
            used += size
    return lines


def _required(entries, width_pt: float, font: float, spacing: float, *, wrap: bool = True) -> float:
    return sum(_line_count(text, width_pt, font, wrap=wrap) * font * 1.22 + spacing for text in entries)


def _format(tf, entries: list[str], *, width: float, height: float, size: int, floor: int = 13,
            color: str = INK, space: int = 0, bold: bool = False, lead: bool = False,
            centered: bool = False, wrap: bool = True, margin: int = 0) -> list[str]:
    tf.clear()
    tf.word_wrap = wrap
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = Pt(margin)
    tf.margin_top = tf.margin_bottom = Pt(margin)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE if centered else MSO_ANCHOR.TOP
    width_pt, height_pt = width / 12700 - 2 * margin, height / 12700 - 2 * margin
    floor = min(size, floor)

    def fits(lines, font):
        if not wrap and any(sum(map(glyph_width, line)) * font > width_pt for line in lines):
            return False
        return _required(lines, width_pt, font, space, wrap=wrap) <= height_pt

    original = entries
    while size > floor and not fits(entries, size):
        size -= 1
    entries = entries.copy()
    while entries and not fits(entries, size):
        longest = max(range(len(entries)), key=lambda index: len(entries[index]))
        line = entries[longest].rstrip("…")
        if len(line) < 5:
            entries.pop()
            continue
        shortened = line[:max(1, int(len(line) * .86))].rstrip()
        entries[longest] = shortened + "…"
    for index, entry in enumerate(entries):
        p = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
        p.alignment = PP_ALIGN.CENTER if centered else PP_ALIGN.LEFT
        p.line_spacing = 1.16
        p.space_before, p.space_after = Pt(0), Pt(space)
        ppr = p._p.get_or_add_pPr()
        ppr.insert_element_before(OxmlElement("a:buNone"), "a:tabLst", "a:defRPr", "a:extLst")
        head, sep, tail = entry.partition("：")
        chunks = [(head + sep, True), (tail, bold)] if lead and sep and len(head.removeprefix("•  ")) <= 12 else [(entry, bold)]
        for chunk, strong in chunks:
            if chunk:
                font = (run := p.add_run()).font
                run.text = chunk
                font.size, font.bold = Pt(size), strong
                font.color.rgb = RGBColor.from_string(color)
    return original if original != entries else []


def _body_geometry(prs):
    # 16:9 浙大模板在此给定的正文区内，其他画布按比例适配。
    width, height = prs.slide_width / EMU, prs.slide_height / EMU
    left = max(.35, width * .04875)
    return left, height * .18, width - 2 * left, height * (5.30 / 7.50)


def _textbox(slide, x, y, w, h, texts, *, name=None, **style):
    shape = slide.shapes.add_textbox(*(round(value * EMU) for value in (x, y, w, h)))
    if name is not None:
        shape.name = name
    return _format(shape.text_frame, texts, width=shape.width, height=shape.height, **style)


def _write_title(slide, spec, left, top, width) -> list[str]:
    shape = _title(slide)
    original_y = shape.top / EMU if shape is not None else .35
    y = min(max(.20, original_y), top * .35)
    height = min(.81, top - y - .16)
    label = spec.get("tag")
    label_width = min(2.5, width * .23) if label else 0
    title_width = width - label_width - (.22 if label else 0)
    if shape is None:
        shape = slide.shapes.add_textbox(0, 0, EMU, EMU)
    shape.left, shape.top, shape.width, shape.height = (
        round(value * EMU) for value in (left, y, title_width, height)
    )
    overflow = _format(shape.text_frame, [spec["title"]], width=shape.width, height=shape.height,
                       size=28, floor=24, color=BLUE, bold=True)
    if label:
        overflow += _textbox(slide, left + width - label_width, y + .11, label_width, .28,
                             [label], name=_TAG_NAME, size=12, floor=12, color=GRAY, wrap=False)
    return overflow


def _figure(slide, spec, x, y, w, h) -> list[str]:
    data = Path(spec["figure_path"]).read_bytes()
    with Image.open(BytesIO(data)) as image:
        pixel_w, pixel_h = image.size
    img_w = min(w, (h - .49) * pixel_w / pixel_h)
    img_h = img_w * pixel_h / pixel_w
    top = y + .13 + max(0, (h - .62 - img_h) / 2)
    slide.shapes.add_picture(BytesIO(data), round((x + (w - img_w) / 2) * EMU), round(top * EMU),
                             width=round(img_w * EMU), height=round(img_h * EMU))
    return _textbox(slide, x, top + img_h + .08, w, .26, [spec["caption"]],
                    size=11, color=GRAY, centered=True, wrap=False)


def _same_heading(first: str, second: str) -> bool:
    def without_punctuation(text):
        return "".join(char for char in text if not char.isspace() and not unicodedata.category(char).startswith("P"))

    return without_punctuation(first) == without_punctuation(second)


def _table(slide, spec, x, y, w, h) -> list[str]:
    overflow = []
    offset = .26
    if spec["takeaway"].strip() and not _same_heading(spec["takeaway"], spec["title"]):
        overflow = _textbox(slide, x, y + .13, w, .63, [spec["takeaway"]], size=20, color=BLUE, bold=True)
        offset = .94
    rows = [spec["table"]["headers"], *spec["table"]["rows"]]
    cols = len(rows[0])
    table = slide.shapes.add_table(len(rows), cols, round(x * EMU), round((y + offset) * EMU),
                                   round(w * EMU), round(min(h - offset - .11, .54 * len(rows)) * EMU)).table
    for ri, row in enumerate(rows):
        for ci, value in enumerate(row):
            cell = table.cell(ri, ci)
            cell.margin_left = cell.margin_right = cell.margin_top = cell.margin_bottom = Pt(0)
            fill = BLUE if ri == 0 else ("EAF3FB" if ri - 1 == spec["table"].get("highlight_row")
                                         else "F6F8FA" if ri % 2 else "FFFFFF")
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string(fill)
            overflow += _format(cell.text_frame, [value], width=table.columns[ci].width,
                                height=table.rows[ri].height, size=14, color="FFFFFF" if ri == 0 else INK,
                                bold=ri == 0, centered=True, margin=3)
    return overflow


def _render_body(slide, spec, x, y, w, h) -> list[str]:
    layout = spec["layout"]
    bullets = spec.get("bullets", [])
    if layout == "table_takeaway":
        return _table(slide, spec, x, y, w, h)
    if layout == "figure_bullets":
        return (
            _figure(slide, spec, x, y, w * .56, h)
            + _textbox(slide, x + w * .60, y + .52, w * .40, h - .65,
                       ["•  " + item for item in bullets], size=18, space=14, lead=True)
        )
    if layout == "two_column" or (layout == "agenda" and "left" in spec):
        divider = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, round((x + w / 2) * EMU), round((y + .28) * EMU),
                                             round((x + w / 2) * EMU), round((y + h - .34) * EMU))
        divider.line.color.rgb = RGBColor.from_string("E1E5EA")
        divider.line.width = Pt(.5)
        overflow = []
        for side, dx in (("left", x), ("right", x + w * .53)):
            column = spec[side]
            overflow += _textbox(slide, dx, y + .25, w * .47, .40, [column["heading"]],
                                 size=19, bold=True, color=BLUE)
            overflow += _textbox(slide, dx, y + .88, w * .47, h - 1,
                                 ["•  " + item for item in column["bullets"]], size=18,
                                 space=8 if layout == "agenda" else 12, lead=layout != "agenda")
        return overflow
    if layout == "agenda":
        return _textbox(slide, x, y + .32, w, h - .38,
                        [f"{index:02d}   {item}" for index, item in enumerate(bullets, 1)],
                        size=20, space=16)
    overflow = _textbox(slide, x, y + .40, w, h - .90,
                        ["•  " + item for item in bullets], size=18, space=12, lead=True)
    if spec.get("source"):
        overflow += _textbox(slide, x, y + h - .30, w, .26, [spec["source"]],
                             name=_SOURCE_NAME, size=11, color=GRAY, wrap=False)
    return overflow


def write_notes(slide, notes: str, *, append: bool = False) -> None:
    note_slide = slide.notes_slide
    frame = note_slide.notes_text_frame
    if frame is None:
        used = {sh.placeholder_format.idx for sh in note_slide.placeholders}
        idx = next(value for value in range(len(used) + 4) if value >= 3 and value not in used)
        shapes = note_slide.shapes
        shapes._spTree.add_placeholder(shapes._next_shape_id, "Notes", PP_PLACEHOLDER.BODY, "horz", "full", idx)
        frame = note_slide.notes_text_frame
    if append and frame.text:
        notes = frame.text + "\n\n" + notes
    frame.text = notes


def render(prs, plan: dict) -> dict:
    """保留封面与母版，在内存中完成质检。"""
    _, cover_layout, layout = infer_layouts(prs)
    cover = {k: safe_text(v) for k, v in plan["cover"].items() if isinstance(v, str)}
    if len(prs.slides):
        slide = prs.slides[0]
        if overflow := _existing_cover(slide, cover):
            write_notes(slide, "封面完整文字\n" + "\n".join(overflow), append=True)
    else:
        slide = prs.slides.add_slide(cover_layout)
        title = _title(slide)
        if title is None:
            title = slide.shapes.add_textbox(EMU, EMU, prs.slide_width - 2 * EMU, EMU)
        title.text = cover.get("title", "")
        subtitle = next((sh for sh in slide.placeholders if _kind(sh) == PP_PLACEHOLDER.SUBTITLE), None)
        if subtitle is not None:
            subtitle.text = "\n".join((cover.get("presenter", ""), cover.get("date_str", "")))
        elif cover.get("presenter") or cover.get("date_str"):
            slide.shapes.add_textbox(EMU, 2 * EMU, prs.slide_width - 2 * EMU, EMU).text = (
                "\n".join((cover.get("presenter", ""), cover.get("date_str", ""))).strip()
            )

    _keep_cover(prs)
    x, y, w, h = _body_geometry(prs)
    for spec in plan["slides"]:
        slide = prs.slides.add_slide(layout)
        slide.name = _SECTION_NAME + spec["section"]
        title = _title(slide)
        for shape in list(slide.placeholders):
            if title is None or shape.shape_id != title.shape_id:
                shape._element.getparent().remove(shape._element)
        _page_number(slide, layout, len(prs.slides))
        overflow = _write_title(slide, spec, x, y, w)
        overflow += _render_body(slide, spec, x, y, w, h)
        notes = spec["speaker_notes"]
        if overflow:
            details = "\n".join(dict.fromkeys(overflow))
            section = "排版精简前\n" + details
            if section not in notes.split("\n\n"):
                notes = "\n\n".join(filter(None, (notes, section)))
            spec["speaker_notes"] = notes
        if notes:
            write_notes(slide, notes)
    return audit(prs, outline=plan.get("template_outline"))


def _font_size(paragraph, defaults: float) -> float:
    styles = [run._r.find(qn("a:rPr")) for run in paragraph.runs]
    sizes = [int(value) / 100 for style in styles if style is not None and (value := style.get("sz"))]
    default = paragraph._p.find("./" + qn("a:pPr") + "/" + qn("a:defRPr"))
    if default is not None and (size := default.get("sz")):
        sizes.append(int(size) / 100)
    return max(sizes, default=defaults)


def _density(text: str) -> float:
    """混排共用一份上屏预算，分别对应约 160 汉字与 65 英文词。"""
    return sum(unicodedata.east_asian_width(char) in ("W", "F") for char in text) / 160 + (
        len(re.findall(r"[A-Za-z0-9]+(?:[.'’-][A-Za-z0-9]+)*", text)) / 65
    )


def _text_overflow(tf, width, height, default_size=18) -> bool:
    x = (width - tf.margin_left - tf.margin_right) / 12700
    y = (height - tf.margin_top - tf.margin_bottom) / 12700
    used = 0.0
    for paragraph in tf.paragraphs:
        if not paragraph.text:
            continue
        font = _font_size(paragraph, default_size)
        wrap = tf.word_wrap is not False
        if not wrap and any(sum(map(glyph_width, line)) * font > x + 1.5
                            for line in re.split(r"[\n\v]", paragraph.text)):
            return True
        line_space = paragraph.line_spacing
        line_height = line_space.pt if hasattr(line_space, "pt") else font * max(1.20, line_space or 1)
        spacing = sum(value.pt for value in (paragraph.space_after, paragraph.space_before) if value)
        lines = _line_count(paragraph.text, x, font, wrap=wrap)
        used += font + (lines - 1) * line_height + spacing
    return used > y + 2.0


def _visible(shapes, *, transform=(0., 0., 1., 1.)):
    x, y, sx, sy = transform
    for shape in shapes:
        if any(prop.get("hidden") in {"1", "true"} for prop in shape._element.xpath("./*/p:cNvPr")):
            continue
        left, top, width, height = _bounds(shape)
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            xfrm = shape._element.grpSpPr.xfrm
            scale_x = (shape.width or 0) / xfrm.chExt.cx if xfrm.chExt.cx else 1
            scale_y = (shape.height or 0) / xfrm.chExt.cy if xfrm.chExt.cy else 1
            yield from _visible(shape.shapes, transform=(
                x + (left - _inch(xfrm.chOff.x) * scale_x) * sx,
                y + (top - _inch(xfrm.chOff.y) * scale_y) * sy, sx * scale_x, sy * scale_y,
            ))
            continue
        left, top, width, height = x + left * sx, y + top * sy, width * sx, height * sy
        angle = math.radians(shape.rotation or 0)
        rw = abs(width * math.cos(angle)) + abs(height * math.sin(angle))
        rh = abs(width * math.sin(angle)) + abs(height * math.cos(angle))
        yield shape, (left + (width - rw) / 2, top + (height - rh) / 2, rw, rh)


def audit(prs, *, outline: dict | None = None) -> dict:
    overlaps, bounds, dense, placeholders, empty_slides = [], [], [], [], []
    summary = []
    if outline is None:
        outline = template_outline(prs)
    progress = outline.get("progress_sections", [])
    width, height = _inch(prs.slide_width), _inch(prs.slide_height)
    body_top = _body_geometry(prs)[1]
    tolerance = .02
    for page, slide in enumerate(prs.slides, 1):
        heading = slide_title(slide)
        recorded = slide.name.removeprefix(_SECTION_NAME) if slide.name.startswith(_SECTION_NAME) else None
        section = slide_section(dict(title=heading, section=recorded), outline) if page > 1 else None
        summary.append(dict(page=page, title=heading, section=section))
        visible, body, overflow = [], [], []
        shapes = list(_visible(slide.shapes))
        title = _title(slide)
        if title is None:
            title = next((shape for shape, (_, y, _, _) in shapes if y < body_top and shape.has_text_frame
                          and shape.text.strip() and _kind(shape) is None and shape.name != _TAG_NAME), None)
        body_characters = 0
        has_media = False
        for shape, box in shapes:
            x, y, w, h = box
            if _kind(shape) == PP_PLACEHOLDER.SLIDE_NUMBER:
                continue
            text = shape.text if shape.has_text_frame else ""
            cells = []
            if shape.has_table:
                table = shape.table
                cells = [(cell, ci, ri) for ri, row in enumerate(table.rows) for ci, cell in enumerate(row.cells)
                         if not cell.is_spanned]
                text = "\n".join(cell.text for cell, _, _ in cells)
            for found in PLACEHOLDER.finditer(text):
                if found.group().upper() == "TODO":
                    is_progress_title = (section == "progress" and title is not None
                                         and shape.shape_id == title.shape_id
                                         and progress_index(heading, progress) is not None)
                    line = text[text.rfind("\n", 0, found.start()) + 1:].split("\n", 1)[0].strip("• \t")
                    is_agenda_entry = section == "agenda" and any(
                        item.startswith(line) and progress_index(item, [line]) is not None for item in progress
                    )
                    if is_progress_title or is_agenda_entry:
                        continue
                placeholders.append(dict(slide=page, shape=shape.name, text=found.group().strip()))
            if shape.has_text_frame and text.strip() and _text_overflow(
                shape.text_frame, shape.width, shape.height, 24 if _kind(shape) in TITLE_TYPES else 18,
            ):
                overflow.append(shape.name)
            if cells and any(_text_overflow(cell.text_frame,
                                            sum(table.columns[i].width for i in range(ci, ci + cell.span_width)),
                                            sum(table.rows[i].height for i in range(ri, ri + cell.span_height)), 14)
                             for cell, ci, ri in cells):
                overflow.append(shape.name)
            if title is None or title.shape_id != shape.shape_id:
                body.append(text)
                if w > 0 and h > 0 and shape.name not in {_TAG_NAME, _SOURCE_NAME}:
                    body_characters += sum(not char.isspace() for char in text)
            empty = not text.strip() and not shape.has_table
            image = shape._element.tag == qn("p:pic")
            if w > 0 and h > 0 and (image or shape.has_table):
                has_media = True
            if empty and shape.is_placeholder and not image:
                continue
            if (empty and shape.shape_type == MSO_SHAPE_TYPE.TEXT_BOX
                    and shape._element.xpath("./p:spPr/a:noFill")
                    and not shape._element.xpath("./p:spPr/a:ln/*[not(self::a:noFill)]")):
                continue
            if not text.strip() and (
                shape.shape_type == MSO_SHAPE_TYPE.LINE or (w >= width * .94 and h >= height * .90)
                or (w > width * .75 and h < .08)
            ):
                continue
            if w <= 0 or h <= 0:
                continue
            cover_mark = page == 1 and image and (x < .35 or y < .12) and (
                w <= width * .42 and h <= height * .28
            )
            rounding = .0002
            if not cover_mark and (x < .35 - rounding or x + w > width - .35 + rounding
                                   or y < -rounding or y + h > height - .25 + rounding):
                bounds.append(dict(slide=page, shape=shape.name, box_inches=box))
            # 封面的徽标和装饰可相交，正文与其他可见对象仍正常检查。
            for other_shape, (ox, oy, ow, oh), other_mark, other_text in visible:
                if (cover_mark or other_mark) and not (text.strip() or other_text):
                    continue
                if (min(x + w, ox + ow) - max(x, ox) > tolerance
                        and min(y + h, oy + oh) - max(y, oy) > tolerance):
                    overlaps.append(dict(slide=page, shapes=[other_shape, shape.name]))
            visible.append((shape.name, box, cover_mark, bool(text.strip())))
        if overflow or _density(" ".join(body)) > 1.0:
            dense.append(dict(slide=page, overflow_shapes=overflow, body_characters=len(" ".join(body).strip())))
        if page > 1 and not has_media and body_characters < 4:
            empty_slides.append(dict(slide=page, body_characters=body_characters))
    return dict(passed=not any((overlaps, bounds, dense, placeholders, empty_slides)), slide_count=len(prs.slides),
                overlaps=overlaps, out_of_bounds=bounds, dense_slides=dense, leftover_placeholders=placeholders,
                empty_slides=empty_slides, slides_summary=summary)
