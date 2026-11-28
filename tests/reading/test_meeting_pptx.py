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

from db import connect
from mcp_server.state import add_feedback, connect_state
from reading import meeting_pptx as pptx
from tests.reading.test_group_meeting import BODY, METHOD, RESULT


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


@pytest.fixture
def template(tmp_path):
    return mock_template(tmp_path / "template.pptx")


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
    offline = _generate(library, template, caller=Planner())
    assert offline["mode"] == "deterministic"
    assert "离线" in offline["deck_plan"]["model_note"]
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
