"""组会 PPT 的离线模板保真、证据、版式及多轮版本验证。"""
from __future__ import annotations

import json
import subprocess
import sys
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pymupdf
import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.util import Inches, Pt

from app.backend.research_plans import PlanStore
from app.backend.research_projects import ProjectStore
from db import connect
from mcp_server.state import add_feedback, connect_state
from reading import meeting_pptx as pptx
from reading.meeting_pptx_plan import check_model_slides, model_numbers, normalize_slide
from tests.reading.test_group_meeting import BODY, METHOD, RESULT


ZJU_TEMPLATE = Path(__file__).resolve().parents[3] / "data" / "templates" / "zju_meeting_template.pptx"
ZJU_PROGRESS = ["2.1 动机/问题", "2.2 框架/流程", "2.3 实验结果", "2.4 TODO"]
ZJU_OUTLINE = dict(agenda_title="汇报提纲", paper_section_title="1. 论文阅读", progress_sections=ZJU_PROGRESS)


def mock_template(path: Path) -> Path:
    """带原生页码、装饰、分段字体和示例页的离线模板。"""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333333), Inches(7.50)
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = "进展汇报"
    title = cover.shapes.title.text_frame.paragraphs[0].runs[0]
    title.font.size, title.font.bold, title.font.name = Pt(36), True, "Times New Roman"
    subtitle = cover.placeholders[1].text_frame
    subtitle.text = "姓名"
    subtitle.paragraphs[0].runs[0].font.size = Pt(20)
    date = subtitle.add_paragraph()
    for token in ("2025", "年", "12", "月", "3", "日"):
        run = date.add_run()
        run.text, run.font.size = token, Pt(16)
    image = BytesIO()
    Image.new("RGB", (160, 70), "#1F4E79").save(image, "PNG")
    image.seek(0)
    cover.shapes.add_picture(image, Inches(0), Inches(.02), width=Inches(2))
    example = prs.slides.add_slide(prs.slide_layouts[1])
    example.shapes.title.text = "模板示例"
    example.placeholders[1].text = "写清楚当前任务和 TODO"
    prs.save(path)
    return path


def mock_progress_template(path: Path) -> Path:
    prs = Presentation(mock_template(path))
    prs.slides[1].shapes.title.text = "汇报提纲"
    for title in ["1. 论文阅读", *ZJU_PROGRESS]:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "写清楚当前任务"
    prs.save(path)
    return path


@pytest.fixture
def template(tmp_path):
    return mock_template(tmp_path / "template.pptx")


@pytest.fixture
def zju_template(tmp_path):
    # CI 可独立运行，本机验收优先使用真实模板。
    return ZJU_TEMPLATE if ZJU_TEMPLATE.is_file() else mock_progress_template(tmp_path / "zju.pptx")


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    with closing(connect(str(tmp_path / "papers.db"))) as conn, closing(connect_state()) as state:
        with conn:
            conn.execute(
                "INSERT INTO papers(id,title,abstract,year,venue) VALUES (?,?,?,?,?)",
                (BODY, "Graph Encoder", "Graph baseline training uses sparse edges.", 2026, "GraphConf"),
            )
            conn.executemany("INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (?,?,?,?,?)", [
                (811, BODY, 0, "Method", METHOD), (812, BODY, 1, "Results", RESULT),
            ])
        add_feedback(state, BODY, "meeting")
        yield conn, state


def _generate(library, template, **kwargs):
    return pptx.generate_meeting_pptx(*library, template_path=template, **kwargs)


def _content(slide):
    return "\n".join(shape.text for shape in slide.shapes if shape.has_text_frame)


def _digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _assert_zju_order(deck):
    summary = deck["slides_summary"]
    assert summary[0]["section"] is None and summary[0]["layout"] == "cover"
    assert summary[1]["title"] == "汇报提纲" and summary[1]["section"] == "agenda"
    assert summary[2:-4] and all(slide["section"] == "papers" and slide["title"].startswith("1.")
                                 for slide in summary[2:-4])
    assert [slide["title"] for slide in summary[-4:]] == ZJU_PROGRESS
    assert all(slide["section"] == "progress" and slide["paper_id"] is None for slide in summary[-4:])
    assert deck["qa_report"]["passed"], deck["qa_report"]
    assert [slide["section"] for slide in deck["qa_report"]["slides_summary"]] == [s["section"] for s in summary]


@pytest.mark.parametrize("progress", [
    None,
    "## 2.1 动机/问题\n- 降低边缘推理延迟\n## 框架\n- 加入缓存\n"
    "## 实验结果\n| 方法 | 成功率 |\n| --- | --- |\n| 缓存 | 86.42% |\n## TODO\n- 扩大评测样本",
    {"motivation": "降低边缘推理延迟", "framework": ["加入缓存"], "results": "成功率 86.42%",
     "todo": "扩大评测样本"},
])
def test_zju_template_order_with_text_dict_or_no_progress(library, zju_template, progress):
    assert pptx.inspect_template(zju_template)["template_outline"] == ZJU_OUTLINE
    deck = _generate(library, zju_template, progress=progress, presenter="赵同学", use_llm=False)
    _assert_zju_order(deck)
    assert deck["deck_plan"]["template_outline"] == ZJU_OUTLINE
    out = Presentation(deck["output_path"])
    original = Presentation(zju_template)
    assert _content(out.slides[0]).startswith("进展汇报")
    assert [shape.image.blob for shape in original.slides[0].shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE] == [
        shape.image.blob for shape in out.slides[0].shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE]
    agenda = _content(out.slides[1])
    for item in ["一、论文阅读", "Graph Encoder", "二、进展汇报", *ZJU_PROGRESS]:
        assert item in agenda
    assert pptx.audit_pptx_layout(deck["output_path"]) == deck["qa_report"]
    if progress is None:
        assert all("待补充" in _content(slide) for slide in list(out.slides)[-4:])
    else:
        for slide, text in zip(list(out.slides)[-4:], ("降低边缘推理延迟", "加入缓存", "86.42%", "扩大评测样本")):
            content = _content(slide) + " ".join(cell.text for shape in slide.shapes if shape.has_table
                                                for cell in shape.table.iter_cells())
            assert text in content
        assert sum(shape.has_table for shape in out.slides[len(out.slides) - 2].shapes) == isinstance(progress, str)


def test_model_progress_order_coverage_and_numbers(library, zju_template):
    agenda = dict(layout="agenda", title="汇报提纲", bullets=["议程"])
    paper = dict(layout="clean_bullets", paper_id=BODY, title="1.1 图编码器", bullets=["比较编码方法"])
    progress = [dict(layout="clean_bullets", title=title, bullets=["对照下轮设置"]) for title in ZJU_PROGRESS]
    progress[2]["bullets"] = ["成功率 86.42，对照为 91.5%，延迟 34.8 ms", "第 2 轮"]
    kwargs = dict(allowed_ids={BODY}, evidence={BODY: {"91.5%"}}, template_outline=ZJU_OUTLINE,
                  progress_context={"sections": {"results": "成功率 86.42%"}, "project": {"objective": "延迟 34.8 ms"}})
    assert check_model_slides(dict(slides=[agenda, paper, *progress]), **kwargs)
    split = dict(progress[2], title="2.3 实验结果②")
    assert check_model_slides(dict(slides=[agenda, paper, *progress[:3], split, progress[3]]), **kwargs)
    for slides in ([agenda, progress[0], paper, *progress[1:]],
                   [agenda, paper, *progress[:2], progress[3], progress[2]],
                   [agenda, paper, *progress[:2], progress[3]],
                   [agenda, paper, *progress, split]):
        with pytest.raises(ValueError, match="论文分析|模板顺序"):
            check_model_slides(dict(slides=slides), **kwargs)
    for invented in ("准确率 99.99%", "延迟 7 ms"):
        invalid = dict(progress[2], bullets=[invented])
        with pytest.raises(ValueError, match="未出现的实验数字"):
            check_model_slides(dict(slides=[agenda, paper, *progress[:2], invalid, progress[3]]), **kwargs)

    progress[2]["bullets"] = ["成功率 86.42%"]
    answer = dict(cover={}, slides=[agenda, paper, *progress])
    deck = _generate(library, zju_template, progress={"results": "成功率 86.42%"}, caller=Planner(answer))
    assert deck["mode"] == "llm"
    _assert_zju_order(deck)
    answer["slides"] = [agenda, paper, *progress[:2], progress[3], progress[2]]
    fallback = _generate(library, zju_template, progress={"results": "成功率 86.42%"}, caller=Planner(answer))
    assert fallback["mode"] == "deterministic" and "模板顺序" in fallback["deck_plan"]["model_note"]
    _assert_zju_order(fallback)


def test_revise_progress_and_persist_evidence(library, zju_template):
    state = library[1]
    deck = _generate(library, zju_template, use_llm=False)
    revised = pptx.revise_meeting_pptx(state, deck_id=deck["deck_id"], use_llm=False,
                                      instructions="2.3 实验结果改为：成功率 84.27%；2.4 TODO 改为：复测缓存基线")
    _assert_zju_order(revised)
    assert revised["deck_plan"]["template_outline"] == ZJU_OUTLINE
    assert revised["deck_plan"]["slides"][-2]["bullets"] == ["成功率 84.27%"]
    assert revised["deck_plan"]["slides"][-1]["bullets"] == ["复测缓存基线"]
    answer = dict(cover={}, slides=[*revised["deck_plan"]["slides"]])
    answer["slides"][-2] = dict(answer["slides"][-2], bullets=["成功率达到 84.27"])
    follow_up = pptx.revise_meeting_pptx(state, deck_id=revised["deck_id"], instructions="请精简本次结果的措辞",
                                        caller=Planner(answer))
    assert follow_up["mode"] == "llm"
    assert follow_up["deck_plan"]["progress_context"] == revised["deck_plan"]["progress_context"]
    _assert_zju_order(follow_up)
    moved = pptx.revise_meeting_pptx(state, deck_id=follow_up["deck_id"], use_llm=False,
                                    instructions="将 2.4 TODO 移到 2.3 实验结果之前")
    assert moved["deck_plan"]["template_outline"] == ZJU_OUTLINE
    assert [s["title"] for s in moved["slides_summary"][-2:]] == ["2.4 TODO", "2.3 实验结果"]
    persisted = pptx.revise_meeting_pptx(state, deck_id=moved["deck_id"], use_llm=False,
                                         instructions="2.4 TODO 补充：补做消融")
    assert [s["title"] for s in persisted["slides_summary"][-2:]] == ["2.4 TODO", "2.3 实验结果"]
    assert persisted["deck_plan"]["slides"][-2]["bullets"] == ["复测缓存基线", "补做消融"]


def test_project_goal_and_action_plan_fill_only_supported_progress(library, zju_template):
    project_id = "7" * 32
    ProjectStore().create(dict(request_id=project_id, title="边缘推理", objective="研究低算力设备上的实时推理"))
    PlanStore().create(project_id, dict(
        request_id="8" * 32, project_revision=1, mode="manual",
        content=dict(rationale="对照边缘缓存配置", steps=[
            dict(title="复测端到端延迟", instructions="对齐采样批次", output="原始延迟记录",
                 acceptance="留存完整日志", workflow="manual"),
        ]),
    ))
    deck = _generate(library, zju_template, project_id=project_id, use_llm=False)
    _assert_zju_order(deck)
    progress = deck["deck_plan"]["slides"][-4:]
    assert progress[0]["bullets"] == ["研究低算力设备上的实时推理"]
    assert progress[-1]["bullets"] == ["复测端到端延迟"]
    assert all(slide["bullets"][0].startswith("待补充") for slide in progress[1:3])


def test_ordinary_template_opts_in_with_progress_file(library, template, tmp_path):
    assert pptx.inspect_template(template)["template_outline"]["progress_sections"] == []
    plain = _generate(library, template, use_llm=False)
    assert all(slide["section"] != "progress" for slide in plain["slides_summary"])
    path = tmp_path / "progress.json"
    path.write_text('{"results":{"headers":["方法","成功率"],"rows":[["缓存","86.42%"]]}}', encoding="utf-8")
    deck = _generate(library, template, progress_path=path, use_llm=False)
    _assert_zju_order(deck)
    assert deck["deck_plan"]["slides"][-2]["table"]["rows"] == [["缓存", "86.42%"]]
    with pytest.raises(ValueError, match="二选一"):
        _generate(library, template, progress="进展", progress_path=path, use_llm=False)
    with path.open("wb") as handle:
        handle.truncate(4 * 1024**2 + 1)
    with pytest.raises(ValueError, match="4 MiB"):
        _generate(library, template, progress_path=path, use_llm=False)
    path.write_bytes(b"\xff")
    with pytest.raises(ValueError, match="UTF-8"):
        _generate(library, template, progress_path=path, use_llm=False)


class Planner:
    model = "fixture-local-model"

    def __init__(self, answer=None):
        self.answer = answer
        self.calls = []

    def call(self, name, system, prompt, **_):
        self.calls.append((name, json.loads(prompt)))
        if self.answer is None:
            raise ConnectionError("offline")
        return {"text": json.dumps(self.answer, ensure_ascii=False)}


class ScriptedPlanner(Planner):
    def __init__(self, *answers):
        super().__init__()
        self.answers = iter(answers)

    def call(self, name, system, prompt, **kwargs):
        self.answer = next(self.answers)
        return super().call(name, system, prompt, **kwargs)


def test_template_and_offline_output_preserve_master_cover_and_number(library, template):
    original_sha = _digest(template)
    info = pptx.inspect_template(template)
    assert (info["width_inches"], info["height_inches"]) == (13.3333, 7.5)
    assert info["slide_titles"] == ["进展汇报", "模板示例"]
    assert info["content_layout"]["index"] == 1
    assert info["cover_layout"]["index"] == 0

    deck = _generate(library, template, title="组会实验", presenter="赵同学",
                     date_str="2026-11-28", paper_ids=[], project_id="proj", use_llm=False)
    path = Path(deck["output_path"])
    assert path.parent.name == "meeting_decks"
    assert deck["paper_ids"] == [BODY]
    assert deck["qa_report"] == pptx.audit_pptx_layout(path)
    assert deck["qa_report"]["passed"], deck["qa_report"]
    assert pptx.get_deck(library[1], deck["deck_id"]) == deck
    assert pptx.list_decks(library[1], "proj")[0]["slide_count"] == 4
    assert json.loads(path.with_suffix(".plan.json").read_text()) == deck["deck_plan"]
    src, out = Presentation(template), Presentation(path)
    assert _digest(template) == original_sha
    with ZipFile(template) as a, ZipFile(path) as b:
        assert b.testzip() is None
        for name in a.namelist():
            if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")):
                assert a.read(name) == b.read(name), name
    assert _content(out.slides[0]) == "组会实验\n赵同学\n2026年11月28日"
    old_ph, new_ph = (pr.slides[0].shapes.title for pr in (src, out))
    old_font, new_font = (ph.text_frame.paragraphs[0].runs[0].font for ph in (old_ph, new_ph))
    assert (old_font.name, old_font.bold, old_font.size) == (new_font.name, new_font.bold, new_font.size)
    assert src.slides[0].shapes[-1].image.blob == out.slides[0].shapes[-1].image.blob
    assert len(out.slides._sldIdLst) == 4
    for number, slide in enumerate(list(out.slides)[1:], 2):
        assert slide.slide_layout.name == src.slide_layouts[1].name
        assert "模板示例" not in _content(slide)
        assert {shape.placeholder_format.type for shape in slide.placeholders} == {
            PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.SLIDE_NUMBER,
        }
        assert slide._element.xpath(".//a:fld/a:t")[0].text == str(number)
    assert METHOD in out.slides[2].notes_slide.notes_text_frame.text
    assert "块 #811" in out.slides[2].notes_slide.notes_text_frame.text
    assert RESULT in out.slides[3].notes_slide.notes_text_frame.text


def test_five_model_layouts_budget_and_notes(library, template, tmp_path):
    figure = tmp_path / "original.png"
    Image.new("RGB", (420, 210), "navy").save(figure)
    long = "多模态图信号对照实验需要考虑训练设置差异与样本覆盖范围" * 7
    caller = Planner(dict(cover=dict(title="图编码组会"), slides=[
        dict(layout="agenda", title="汇报提纲", bullets=["介绍与讨论"] * 10),
        dict(layout="figure_bullets", title="图编码结构", paper_id=BODY, bullets=["特点：图编码", long, "图像：方法概览"],
             caption="原始示意图", speaker_notes="完整问答"),
        dict(layout="table_takeaway", title="图编码准确率", paper_id=BODY, takeaway="图编码在对照基准上表现更好",
             table=dict(headers=["模型", "准确率", "设置", "样本", "基准", "备注", "超额字段"],
                        rows=[["图编码", "91.5%", "统一", "样本", "图基准", "待核实", "保留于备注"]] * 7,
                        highlight_row=0)),
        dict(layout="clean_bullets", title="实验条件", paper_id=BODY,
             bullets=[long + " 块 #811 $x=y$", "检查控制变量", "查看采样", "讨论泛化", "移入备注"], source="数据来源见原文"),
        dict(layout="two_column", title="启发与局限", paper_id=BODY,
             left=dict(heading="启发", bullets=["复用图编码", "对照线性基线", "统一训练条件", "留作讨论"]),
             right=dict(heading="局限", bullets=["结论需独立验证"])),
    ]))
    result = _generate(library, template, figure_map={BODY: [str(figure)]}, caller=caller,
                       instructions="增加对照表")
    assert result["mode"] == "llm", result["deck_plan"].get("model_note")
    assert result["model"] == caller.model
    assert caller.calls[0][1]["instructions"] == "增加对照表"
    assert result["qa_report"]["passed"], result["qa_report"]
    prs = Presentation(result["output_path"])
    assert len(prs.slides) == 6
    assert len(result["deck_plan"]["slides"][0]["bullets"]) == 6
    picture = next(sh for sh in prs.slides[2].shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE)
    assert picture.width / picture.height == pytest.approx(2, abs=.001)
    assert any(run.font.bold for shape in prs.slides[2].shapes if shape.has_text_frame
               for para in shape.text_frame.paragraphs for run in para.runs if "特点" in run.text)
    table, = (shape.table for shape in prs.slides[3].shapes if shape.has_table)
    assert (len(table.rows), len(table.columns)) == (6, 6)
    assert str(table.cell(0, 0).fill.fore_color.rgb) == "1F4E79"
    assert str(table.cell(1, 0).fill.fore_color.rgb) == "EAF3FB"
    assert table.cell(0, 0).text_frame.paragraphs[0].runs[0].font.size.pt in (13, 14)
    assert "超额字段" in prs.slides[3].notes_slide.notes_text_frame.text
    assert "#811" not in _content(prs.slides[4]) and "$x=y$" not in _content(prs.slides[4])
    assert "移入备注" in prs.slides[4].notes_slide.notes_text_frame.text
    assert long in prs.slides[4].notes_slide.notes_text_frame.text
    assert "块 #811 $x=y$" in prs.slides[4].notes_slide.notes_text_frame.text
    assert sum(shape.shape_type == MSO_SHAPE_TYPE.LINE for shape in prs.slides[5].shapes) == 1


def test_model_offline_unknown_id_and_no_image(library, template):
    unavailable = Planner()
    offline = _generate(library, template, caller=unavailable)
    assert offline["mode"] == "deterministic"
    assert "离线" in offline["deck_plan"]["model_note"]
    assert len(unavailable.calls) == 1
    bad = Planner(dict(cover={}, slides=[dict(layout="clean_bullets", title="外来", paper_id="other")]))
    rejected = _generate(library, template, caller=bad)
    assert rejected["mode"] == "deterministic"
    assert "论文 ID" in rejected["deck_plan"]["model_note"]
    invented = Planner(dict(cover={}, slides=[dict(
        layout="clean_bullets", title="伪造实验", paper_id=BODY, bullets=["达到 99.9% 准确率"],
    )]))
    assert _generate(library, template, caller=invented)["mode"] == "deterministic"
    clean = Planner(dict(cover={}, slides=[dict(layout="figure_bullets", title="无图", paper_id=BODY,
                                              figure_path="/tmp/untrusted.png", bullets=["对照方法"])]))
    assert _generate(library, template, caller=clean)["slides_summary"][1]["layout"] == "clean_bullets"


@pytest.mark.parametrize("revise", [False, True])
def test_model_retries_with_feedback_for_unverified_number(library, template, revise):
    first = dict(layout="clean_bullets", title="评估结果", paper_id=BODY, bullets=["数据集包含 277,812 个样本"])
    corrected = "图编码达到 91.5% 准确率"
    caller = ScriptedPlanner(dict(cover={}, slides=[first]),
                             dict(cover={}, slides=[dict(first, bullets=[corrected])]))
    if revise:
        original = _generate(library, template, use_llm=False)
        deck = pptx.revise_meeting_pptx(library[1], deck_id=original["deck_id"],
                                       instructions="改写评估结果", caller=caller)
    else:
        deck = _generate(library, template, caller=caller)

    assert len(caller.calls) == 2
    (first_name, first_payload), (next_name, next_payload) = caller.calls
    assert next_name == first_name
    assert "validation_feedback" not in first_payload
    assert "未出现的实验数字（277,812）" in next_payload.pop("validation_feedback")
    assert next_payload == first_payload
    assert deck["mode"] == "llm", deck["deck_plan"].get("model_note")
    assert "model_note" not in deck["deck_plan"]
    assert corrected in _content(Presentation(deck["output_path"]).slides[1])


@pytest.mark.parametrize("first_response", ["number", "invalid_json"])
def test_model_falls_back_after_two_validation_failures(library, template, first_response):
    slide = dict(layout="clean_bullets", title="评估结果", paper_id=BODY)
    first = (dict(cover={}, slides=[dict(slide, bullets=["准确率为 99.9%"])])
             if first_response == "number" else "无效 JSON")
    caller = ScriptedPlanner(first, dict(cover={}, slides=[dict(slide, bullets=["准确率为 98.8%"])]))
    deck = _generate(library, template, caller=caller)

    assert len(caller.calls) == 2
    assert "上次输出未通过校验" in caller.calls[1][1]["validation_feedback"]
    assert deck["mode"] == "deterministic"
    note = deck["deck_plan"]["model_note"]
    assert "未出现的实验数字（98.8%）" in note
    assert "99.9%" not in note
    assert all("98.8%" not in _content(slide) for slide in Presentation(deck["output_path"]).slides)


@pytest.mark.parametrize("field", ["bullets", "points", "items"])
def test_model_bullets_accept_objects_and_alternative_fields(library, template, field):
    slide = dict(layout="clean_bullets", title="图编码框架", paper_id=BODY, bullets=[])
    slide[field] = [
        {"lead": "动机", "text": "减少重复计算"},
        {"label": "替代方案", "detail": "复用已有编码"},
        {"heading": "评估协议"},
        {"summary": "检查泛化能力"},
    ]
    deck = _generate(library, template, caller=Planner(dict(cover={}, slides=[slide])))
    assert deck["mode"] == "llm"
    assert deck["qa_report"]["passed"]
    assert deck["deck_plan"]["slides"][0]["bullets"] == [
        "动机：减少重复计算", "替代方案：复用已有编码", "评估协议", "检查泛化能力",
    ]
    assert "动机：减少重复计算" in _content(Presentation(deck["output_path"]).slides[1])


@pytest.mark.parametrize("layout", ["agenda", "clean_bullets", "figure_bullets"])
def test_normalize_rejects_empty_content(layout):
    figure = {"path": "figure.png"} if layout == "figure_bullets" else None
    with pytest.raises(ValueError, match="内容页缺少有效正文要点"):
        normalize_slide(dict(layout=layout, title="实验方法", bullets=[None, {}, "  "]), figure=figure)


@pytest.mark.parametrize("side", ["left", "right"])
def test_normalize_rejects_empty_column(side):
    slide = dict(layout="two_column", title="总结", left=dict(bullets=["对照实验"]), right=dict(bullets=["复现实验"]))
    slide[side]["bullets"] = []
    with pytest.raises(ValueError, match="双栏页缺少有效要点"):
        normalize_slide(slide)


def test_qa_detects_title_only_and_nearly_empty_content(template, tmp_path):
    prs = Presentation(template)
    blank = prs.slides[1]
    blank.shapes.title.text = "模型的实验结果"
    blank.placeholders[1].text = " \n "
    short = prs.slides.add_slide(prs.slide_layouts[6])
    short.shapes.add_textbox(Inches(.65), Inches(.4), Inches(10), Inches(.7)).text = "模型的实验讨论"
    short.shapes.add_textbox(Inches(.65), Inches(2), Inches(10), Inches(.7)).text = "待 \n 核 实"
    path = tmp_path / "empty.pptx"
    prs.save(path)
    report = pptx.audit_pptx_layout(path)
    assert not report["passed"]
    assert report["empty_slides"] == [dict(slide=2, body_characters=0), dict(slide=3, body_characters=3)]


def test_cross_paper_numeric_claims_use_only_selected_evidence():
    slide = dict(layout="two_column", title="跨篇总结", paper_id=None,
                 left=dict(heading="仿真", points=[{"lead": "准确率", "text": "达到 91.5%"}]),
                 right=dict(heading="实机", items=["成功率达到 87.0%"]))
    evidence = {BODY: {"91.5%"}, "second": {"87%"}, "unselected": {"99.9%"}}
    assert check_model_slides(dict(slides=[slide]), allowed_ids={BODY, "second"}, evidence=evidence) == [slide]
    with pytest.raises(ValueError, match="未出现的实验数字"):
        check_model_slides(dict(slides=[dict(slide, paper_id=BODY)]), allowed_ids={BODY, "second"}, evidence=evidence)
    slide["right"]["items"].append("虚构成功率 99.9%")
    with pytest.raises(ValueError, match="未出现的实验数字"):
        check_model_slides(dict(slides=[slide]), allowed_ids={BODY, "second"}, evidence=evidence)


def test_revision_accepts_explicit_null_paper_id_and_keeps_evidence(library, template):
    original = _generate(library, template, use_llm=False)
    slide = dict(layout="two_column", title="总结与验证", paper_id=None, source_slide=3,
                 left=dict(heading="结果", bullets=["准确率达到 91.5%"]),
                 right=dict(heading="讨论", bullets=["对照数据分布是否一致"]))
    proposal = dict(cover={}, slides=[*original["deck_plan"]["slides"], slide])
    revised = pptx.revise_meeting_pptx(library[1], deck_id=original["deck_id"],
                                      instructions="末尾添加双栏总结", caller=Planner(proposal))
    assert revised["mode"] == "llm"
    assert revised["qa_report"]["passed"]
    assert revised["deck_plan"]["slides"][-1]["paper_id"] is None
    assert revised["deck_plan"]["evidence_numbers"] == original["deck_plan"]["evidence_numbers"]
    slide["left"]["bullets"] = ["虚构准确率 99.9%"]
    caller = Planner(proposal)
    fallback = pptx.revise_meeting_pptx(library[1], deck_id=revised["deck_id"],
                                        instructions="更新双栏总结", caller=caller)
    assert len(caller.calls) == 2
    assert fallback["mode"] == "deterministic"
    assert "未出现的实验数字（99.9%）" in fallback["deck_plan"]["model_note"]
    assert fallback["deck_plan"]["slides"][-1]["left"]["bullets"] == ["准确率达到 91.5%"]


@pytest.mark.parametrize("takeaway", ["模型：实验结果", " 模型: 实验结果。 "])
def test_table_does_not_repeat_title(library, template, takeaway):
    slide = dict(layout="table_takeaway", title="模型：实验结果", paper_id=BODY, takeaway=takeaway,
                 table=dict(headers=["方法", "准确率"], rows=[["稀疏编码", "91.5%"]]))
    proposal = dict(cover={}, slides=[slide, dict(slide, takeaway="稀疏编码在基准测试达到 91.5%")])
    deck = _generate(library, template, caller=Planner(proposal))
    assert deck["mode"] == "llm"
    assert deck["qa_report"]["passed"]
    prs = Presentation(deck["output_path"])
    assert prs.slides[1].shapes.title.text == slide["title"]
    assert not any(shape.has_text_frame and not shape.is_placeholder for shape in prs.slides[1].shapes)
    assert proposal["slides"][1]["takeaway"] in _content(prs.slides[2])
    duplicate, distinct = [next(shape for shape in s.shapes if shape.has_table) for s in list(prs.slides)[1:]]
    assert duplicate.top < distinct.top


def test_numeric_result_excerpt_reaches_model_and_evidence(library, template):
    quote = "Sparse Encoder reaches 96.50% at 10.88 ms, compared with 95.58% at 26.19 ms for the baseline."
    with library[0]:
        library[0].execute("UPDATE chunks SET text = ? WHERE id = 812", (RESULT + " " + quote,))
    slide = dict(layout="table_takeaway", title="完整实验对照", paper_id=BODY,
                 takeaway="稀疏编码在 10.88 ms 达到 96.50%",
                 table=dict(headers=["模型", "成功率", "延迟"],
                            rows=[["稀疏编码", "96.50%", "10.88 ms"], ["基线", "95.58%", "26.19 ms"]]))
    caller = Planner(dict(cover={}, slides=[slide]))
    deck = _generate(library, template, caller=caller)
    assert deck["mode"] == "llm", deck["deck_plan"].get("model_note")
    paper = caller.calls[0][1]["papers"][0]
    assert quote not in paper["key_results"][0]["quote"]
    assert any(quote in item["quote"] and item["chunk_id"] == 812 for item in paper["result_excerpts"])
    assert {"96.5%", "10.88", "95.58%", "26.19"} <= set(deck["deck_plan"]["evidence_numbers"][BODY])
    assert quote in deck["deck_plan"]["slides"][0]["speaker_notes"]


def test_model_papers_keeps_numbers_beyond_first_1200_abstract_chars(library):
    abstract = "Background. " * 110 + "We evaluated 277,812 samples. " + "Methods. " * 130 + "Total: 399,214."
    paper = dict(paper_id=BODY, title="Graph Encoder", year=2026, venue="GraphConf",
                 reading_depth="abstract", problem_and_method=[], key_results=[],
                 discussion_questions=[], project_relevance=[], notes=[], abstract=abstract)
    record, = pptx._model_papers(library[0], [paper])

    assert record["abstract"] == abstract[:2400]
    assert "277,812" not in abstract[:1200]
    numbers = model_numbers(record)
    assert "277812" in numbers
    assert "399214" not in numbers


def test_multiround_revision_and_model(library, template):
    original = _generate(library, template, use_llm=False)
    original_sha = _digest(original["output_path"])
    state = library[1]
    split = pptx.revise_meeting_pptx(state, deck_id=original["deck_id"],
                                    instructions="把第 3 页拆成两页；姓名改为李同学", use_llm=False)
    assert split["slide_count"] == 5 and split["presenter"] == "李同学"
    assert split["parent_deck_id"] == original["deck_id"]
    edited = pptx.revise_meeting_pptx(state, deck_id=split["deck_id"], use_llm=False,
                                    instructions="删掉第 4 页；每页要点不超过 2 条；第 4 页换成表格对比；标题改为结果讨论")
    assert edited["title"] == "结果讨论" and edited["slide_count"] == 4
    assert edited["revision"] == 3 and edited["parent_deck_id"] == split["deck_id"]
    assert edited["slides_summary"][3]["layout"] == "table_takeaway"
    assert all(len(spec.get("bullets", [])) <= 2 for spec in edited["deck_plan"]["slides"])
    model = Planner(dict(cover={}, slides=[dict(layout="clean_bullets", title="如何改进基线",
                                              paper_id=BODY, source_slide=4, bullets=["检查采样设置"])]))
    llm = pptx.revise_meeting_pptx(state, deck_id=edited["deck_id"], instructions="用问题领起讨论", caller=model)
    assert llm["revision"] == 4 and llm["mode"] == "llm"
    assert RESULT in llm["deck_plan"]["slides"][0]["speaker_notes"]
    assert _digest(original["output_path"]) == original_sha
    assert [row["revision"] for row in pptx.list_decks(state)] == [4, 3, 2, 1]


def test_import_arbitrary_pptx_tables_images_and_notes(library, template, tmp_path):
    src = Presentation(template)
    slide = src.slides.add_slide(src.slide_layouts[1])
    slide.shapes.title.text = "原图"
    slide.placeholders[1].text = "模型描述\n采样设置"
    image = BytesIO()
    Image.new("RGB", (200, 160), "white").save(image, "PNG")
    image.seek(0)
    slide.shapes.add_picture(image, Inches(1), Inches(2), width=Inches(3))
    slide.notes_slide.notes_text_frame.text = "保留原备注"
    table_slide = src.slides.add_slide(src.slide_layouts[1])
    table_slide.shapes.title.text = "原表"
    table = table_slide.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(3), Inches(1)).table
    table.cell(0, 0).text, table.cell(1, 0).text = "模型", "GraphBench"
    arbitrary = tmp_path / "arbitrary.pptx"
    src.save(arbitrary)
    digest = _digest(arbitrary)
    revised = pptx.revise_meeting_pptx(library[1], pptx_path=arbitrary, instructions="删第 2 页", use_llm=False)
    assert revised["parent_deck_id"] is None
    assert [s["layout"] for s in revised["slides_summary"]] == ["cover", "figure_bullets", "table_takeaway"]
    assert "保留原备注" in revised["deck_plan"]["slides"][0]["speaker_notes"]
    assert revised["deck_plan"]["slides"][1]["table"]["rows"][0][0] == "GraphBench"
    assert _digest(arbitrary) == digest


def test_qa_detects_geometric_overlap_density_and_placeholders(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    boxes = [slide.shapes.add_textbox(Inches(x), Inches(y), Inches(2), Inches(h))
             for x, y, h in [(0.20, 1, .3), (1, 1.1, .5), (3, 1, .5), (4.99, 1, .5)]]
    boxes[0].text = "lorem ipsum 写清楚当前任务 TODO"
    boxes[1].text = "列出当前实验 " + "拥挤" * 200
    boxes[2].text = boxes[3].text = "间隔"
    path = tmp_path / "qa.pptx"
    prs.save(path)
    report = pptx.audit_pptx_layout(path)
    assert not report["passed"]
    assert len(report["overlaps"]) == 1
    assert len(report["out_of_bounds"]) == 1
    assert report["dense_slides"][0]["overflow_shapes"]
    assert {issue["text"] for issue in report["leftover_placeholders"]} >= {"lorem ipsum", "TODO", "列出当前实验"}


def test_pdf_selection_and_automatic_usage(library, template, tmp_path):
    path = tmp_path / "local.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for size in ((160, 180), (280, 200), (1000, 140), (380, 280)):
            img = BytesIO()
            Image.new("RGB", size, "blue").save(img, "PNG")
            page.insert_image(pymupdf.Rect(20, 20, 350, 350), stream=img.getvalue())
        doc.save(path)
    figs = pptx.extract_paper_figures(path, tmp_path / "figures")
    assert [(fig["width"], fig["height"], fig["page"]) for fig in figs] == [(380, 280, 1), (280, 200, 1)]
    assert all(Path(fig["path"]).is_file() for fig in figs)
    with library[0]:
        library[0].execute("UPDATE papers SET pdf_path=? WHERE id=?", (str(path), BODY))
    deck = _generate(library, template, use_llm=False)
    assert deck["slides_summary"][2]["layout"] == "figure_bullets"
    assert "PDF 第 1 页" in deck["deck_plan"]["slides"][1]["caption"]


def test_rejects_paths_suffixes_xml_and_output_overwrite(library, template, tmp_path):
    with pytest.raises(ValueError):
        pptx.inspect_template("https://example.org/template.pptx")
    with pytest.raises((ValueError, FileNotFoundError)):
        pptx.inspect_template(tmp_path / "missing.pptx")
    alias = tmp_path / "symlink.pptx"
    alias.symlink_to(template)
    with pytest.raises(ValueError, match="不能覆盖"):
        _generate(library, template, use_llm=False, output_path=alias)
    with pytest.raises(ValueError):
        _generate(library, template, use_llm=False, output_path=tmp_path / "new.zip")
    invalid = tmp_path / "invalid.pptx"
    invalid.write_bytes(b"garbage")
    with pytest.raises(ValueError):
        pptx.audit_pptx_layout(invalid)
    with ZipFile(invalid, "w") as zip_file:
        zip_file.writestr("[Content_Types].xml", '<!DOCTYPE a [<!ENTITY b SYSTEM "file:///etc/passwd">]><a>&b;</a>')
    with pytest.raises(ValueError):
        pptx.inspect_template(invalid)
    with invalid.open("wb") as handle:
        handle.truncate(50 * 1024**2 + 1)
    with pytest.raises(ValueError, match="50 MiB"):
        pptx.inspect_template(invalid)
    first = _generate(library, template, use_llm=False, output_path=tmp_path / "new.pptx")
    with pytest.raises(ValueError, match="已存在"):
        _generate(library, template, use_llm=False, output_path=first["output_path"])
    with pytest.raises(ValueError, match="第 1 页不可修改"):
        pptx.revise_meeting_pptx(library[1], deck_id=first["deck_id"], instructions="删除第 1 页", use_llm=False)
    assert len(pptx.list_decks(library[1])) == 1


def test_cli_commands(library, template, tmp_path):
    def cli(*args):
        done = subprocess.run([sys.executable, "-m", "reading.meeting_pptx", *map(str, args)],
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    assert cli("inspect", template)["slide_count"] == 2
    first = cli("generate", template, "--papers-db", tmp_path / "papers.db", "--no-llm",
                "--out", tmp_path / "cli.pptx", "--presenter", "同学")
    second = cli("revise", "--deck-id", first["deck_id"], "--no-llm",
                 "--instructions", "删除第 2 页")
    assert second["presenter"] == "同学" and second["slide_count"] == 3
    assert cli("audit", second["output_path"]) == second["qa_report"]
    progress = tmp_path / "progress.txt"
    progress.write_text("实验结果：延迟 23.7 ms", encoding="utf-8")
    for flag, value in (("--progress-file", progress), ("--progress", "实验结果：延迟 23.7 ms")):
        deck = cli("generate", template, "--papers-db", tmp_path / "papers.db", "--no-llm", flag, value)
        _assert_zju_order(deck)
        assert deck["deck_plan"]["slides"][-2]["bullets"] == ["延迟 23.7 ms"]


def test_linked_template_example_does_not_duplicate_opc_parts(library, template):
    prs = Presentation(template)
    prs.slides[0].shapes[-1].click_action.target_slide = prs.slides[1]
    prs.save(template)
    deck = _generate(library, template, use_llm=False)
    with ZipFile(deck["output_path"]) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert any("linkedSlide" in name for name in names)
    result = Presentation(deck["output_path"])
    assert result.slides[0].shapes[-1].click_action.target_slide.shapes.title.text == "模板示例"
    assert all("模板示例" not in _content(slide) for slide in result.slides)


def test_offline_result_table_and_cover_clip(library, template):
    title = "如何评估图编码器在不同实验条件和对照数据集上的学习效果" * 4
    deck = _generate(library, template, title=title, use_llm=False,
                     instructions="极简学术风，每篇两页，核心数字用表格")
    assert deck["qa_report"]["passed"]
    out = Presentation(deck["output_path"])
    assert out.slides[0].shapes.title.text.endswith("…")
    assert title in out.slides[0].notes_slide.notes_text_frame.text
    assert deck["slides_summary"][-1]["layout"] == "table_takeaway"
    assert RESULT in out.slides[-1].notes_slide.notes_text_frame.text
