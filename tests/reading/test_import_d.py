"""D 历史笔记导入：真实裁短样例、临时语料、临时双库和离线 CLI。"""
import json
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from db import connect
from db.dpr_source import CARD_MIN_CHARS, ingest_dpr, parse_frontmatter
from mcp_server.state import connect_state
from mcp_server.tools import notes_get
from reading import import_d


SAMPLES = Path(__file__).parent / "samples" / "d_notes"
ROOT = Path(__file__).resolve().parents[2]
FOLDED_ID = "2606.06087v1"
FALLBACK_ID = "2608.08829v1"
SUMMARY_ID = "2608.09128v1"
DUPLICATE_ID = "2608.90001v1"
MISSING_METHOD_ID = "2608.90002v1"
SHORT_ID = "2608.90003v1"
_SUMMARY_HEADING = "## 论文详细总结（自动生成）"
_DETAIL = "这段测试内容说明研究动机、方法、评估与局限，使卡片足够长，能够走真实的论文入库路径。"


def _synthetic_note(root, day, pid, label, *, method=True, short=False, summary=True):
    path = root / "docs" / "papers" / "2026" / "08" / day / f"{pid}-test.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if short:
        text = f"---\ntitle: T\npdf: https://arxiv.org/pdf/{pid}\n---\n\n# T\n"
    else:
        text = (f"---\ntitle: Test Paper {label}\ntitle_zh: 测试标题{label}\n"
                f"date: 2026-08-{day}\npdf: https://arxiv.org/pdf/{pid}\nsource: arxiv\n"
                f"tldr: {label}{_DETAIL * 4}\nmotivation: 动机内容\n")
        if method:
            text += "method: 方法内容\n"
        text += ("result: 结果内容\nconclusion: 结论内容\ncontext: 研究语境\n---\n\n"
                 f"## Abstract\nEnglish abstract for {label}.\n\n")
        if summary:
            text += (f"{_SUMMARY_HEADING}\n\n"
                     f"### 关键结果\n{label}精读\n（完）\n仍有后续证据。\n\n（完）\n")
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "dpr"
    shutil.copytree(SAMPLES, root)
    old = _synthetic_note(root, "20", DUPLICATE_ID, "旧目录")
    latest = _synthetic_note(root, "23", DUPLICATE_ID, "新目录")
    missing = _synthetic_note(root, "23", MISSING_METHOD_ID, "缺方法", method=False)
    short = _synthetic_note(root, "23", SHORT_ID, "短卡片", short=True)
    unreadable = latest.parent / "broken.md"
    unreadable.write_text("没有 frontmatter 的文件\n", encoding="utf-8")
    other = root / "docs" / "papers" / "topic-seeds.md"
    other.write_text("# 主题笔记\n不是论文。\n", encoding="utf-8")
    return root, {"old": old, "latest": latest, "missing": missing, "short": short,
                  "unreadable": unreadable, "other": other}


@pytest.fixture
def library(tmp_path, corpus):
    root, paths = corpus
    data = tmp_path / "data"
    with closing(connect(str(data / "papers.db"), ensure_schema=True)) as papers:
        stats = ingest_dpr(papers, dpr_root=root, embed=False,
                           localize=True, local_root=data / "papers")
        assert stats["papers"] == 5
        assert stats["skipped"] == 1
        with closing(connect_state(data / "assistant_state.db")) as state:
            yield root, paths, papers, state


def test_report_counts_and_lists_reconcile(library):
    root, paths, papers, state = library
    report = import_d.import_notes(root, papers, state)
    counts = {"md_total": 9, "not_paper": 1, "parsed": 7, "unreadable": 1,
              "unique": 6, "duplicates": 1, "papers_present": 5, "fulltext_complete": 0,
              "four_part_written": 4, "four_part_already": 0, "deep_dive_written": 4,
              "deep_dive_already": 0, "deep_dive_missing": 1, "written": 8, "already_present": 0}
    assert {key: report[key] for key in counts} == counts
    assert report["not_paper_files"] == [paths["other"].relative_to(root).as_posix()]
    assert report["unreadable_files"] == [paths["unreadable"].relative_to(root).as_posix()]
    assert report["duplicate_files"] == {DUPLICATE_ID: [paths["old"].relative_to(root).as_posix()]}
    assert report["paper_missing"] == [{
        "paper_id": SHORT_ID, "path": paths["short"].relative_to(root).as_posix(),
        "reason": ("chunk_source 返回 None：标题、中文结构化字段和英文摘要组成的卡片"
                   f"清理后少于 {CARD_MIN_CHARS} 字符，ingest_dpr 会跳过"),
    }]
    assert report["four_part_missing"] == [{
        "paper_id": MISSING_METHOD_ID, "path": paths["missing"].relative_to(root).as_posix(),
        "fields": ["method"],
    }]
    assert report["parsers"] == {"yaml": 3, "fallback": 1}
    assert report["four_part_from_other_copy"] == report["deep_dive_from_other_copy"] == []
    assert report["deep_dive_missing_files"][0]["paper_id"] == FOLDED_ID
    assert len(report["deep_dive_missing_files"]) == 1
    assert "未发现完整 .txt" in report["deduplication"]
    assert report["problems"] == []
    assert report["consistent"] is True
    assert json.loads(json.dumps(report, ensure_ascii=False)) == report


def test_folded_tldr_keeps_continuation(library):
    root, _, papers, state = library
    import_d.import_notes(root, papers, state)
    notes = notes_get(papers, state, FOLDED_ID)["notes"]
    assert len(notes) == 1
    assert notes[0]["kind"] == "four-part"
    data = json.loads(notes[0]["content"])
    path = next(root.rglob(f"{FOLDED_ID}-*.md"))
    first_line = parse_frontmatter(path)["tldr"]
    continuation = "token超越上下文技能基线，且生成技能LoRA具备结构化、可控、可组合的特性。"
    assert continuation not in first_line
    assert data["tldr"] == first_line + " " + continuation
    assert data["title_zh"] == "LatentSkill:面向 LLM 智能体、从上下文文本技能到权重内潜在技能"
    assert notes[0]["provenance"]["note"].endswith("; parser=yaml")


def test_yaml_failure_uses_fallback_and_records_provenance(library):
    root, _, papers, state = library
    path = next(root.rglob(f"{FALLBACK_ID}-*.md"))
    text = path.read_text(encoding="utf-8")
    header = import_d._FRONTMATTER_RE.match(text)
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(header.group(1))
    report = import_d.import_notes(root, papers, state)
    relative = path.relative_to(root).as_posix()
    assert report["fallback_files"] == [relative]
    notes = notes_get(papers, state, FALLBACK_ID)["notes"]
    assert {note["kind"] for note in notes} == {"four-part", "deep-dive"}
    for note in notes:
        assert note["provenance"] == {
            "author": "daily-paper-reader", "paper_id": FALLBACK_ID, "run_id": "import-d-a240db4",
            "version": f"{note['kind']}@d-a240db4-backend",
            "note": f"prompt={note['kind']}@d-a240db4-backend; source={relative}; parser=fallback",
        }


def test_duplicates_choose_latest_and_summary_marker_is_removed(library):
    root, _, papers, state = library
    import_d.import_notes(root, papers, state)
    result = notes_get(papers, state, DUPLICATE_ID)
    assert result["untrusted_text"] is True
    notes = {note["kind"]: note for note in result["notes"]}
    assert json.loads(notes["four-part"]["content"])["tldr"].startswith("新目录")
    assert "2026/08/23/" in notes["four-part"]["provenance"]["note"]
    summary = notes["deep-dive"]["content"]
    assert "新目录精读" in summary
    assert "旧目录" not in summary
    assert _SUMMARY_HEADING not in summary
    assert summary.endswith("仍有后续证据。")
    assert summary.splitlines().count("（完）") == 1  # 中间的标记保留。
    social = {note["kind"]: note for note in notes_get(papers, state, SUMMARY_ID)["notes"]}
    assert {"four-part", "deep-dive"} == set(social)
    assert social["deep-dive"]["content"].startswith("# 论文总结：Social Gym 与 SPaRTan")
    assert _SUMMARY_HEADING not in social["deep-dive"]["content"]
    assert not social["deep-dive"]["content"].endswith("（完）")
    assert json.loads(social["four-part"]["content"])["context"].startswith("该工作处于")


def test_complete_txt_takes_priority_over_latest(library):
    root, paths, papers, state = library
    paths["old"].with_suffix(".txt").write_text("x" * 1000, encoding="utf-8")
    report = import_d.import_notes(root, papers, state)
    assert report["duplicate_files"] == {DUPLICATE_ID: [paths["latest"].relative_to(root).as_posix()]}
    notes = {note["kind"]: note for note in notes_get(papers, state, DUPLICATE_ID)["notes"]}
    assert json.loads(notes["four-part"]["content"])["tldr"].startswith("旧目录")
    assert report["fulltext_complete"] == 1
    assert report["consistent"] is True


@pytest.mark.parametrize("fallback", [False, True])
def test_summary_uses_older_copy_without_changing_four_part(library, fallback):
    root, paths, papers, state = library
    _synthetic_note(root, "23", DUPLICATE_ID, "新目录", summary=False)
    old = paths["old"]
    if fallback:
        old.write_text(old.read_text(encoding="utf-8").replace("\n---\n", "\nbroken: [\n---\n", 1),
                       encoding="utf-8", newline="\n")
    first = import_d.import_notes(root, papers, state)
    notes = {note["kind"]: note for note in notes_get(papers, state, DUPLICATE_ID)["notes"]}
    kept = paths["latest"].relative_to(root).as_posix()
    used = old.relative_to(root).as_posix()
    assert json.loads(notes["four-part"]["content"])["tldr"].startswith("新目录")
    assert notes["four-part"]["provenance"]["note"].endswith(f"source={kept}; parser=yaml")
    assert "旧目录精读" in notes["deep-dive"]["content"]
    parser = "fallback" if fallback else "yaml"
    assert notes["deep-dive"]["provenance"]["note"].endswith(f"source={used}; parser={parser}")
    assert first["deep_dive_from_other_copy"] == [{"paper_id": DUPLICATE_ID, "kept": kept, "used": used}]
    assert first["four_part_from_other_copy"] == []
    assert first["duplicate_files"] == {DUPLICATE_ID: [used]}
    assert first["parsers"] == {"yaml": 3, "fallback": 1}
    assert used not in first["fallback_files"]  # 精读所用解析器不计入速览统计。
    assert first["consistent"] is True
    repeated = import_d.import_notes(root, papers, state)
    assert repeated["written"] == 0
    assert repeated["already_present"] == first["written"] == 8
    assert repeated["deep_dive_from_other_copy"] == first["deep_dive_from_other_copy"]
    assert repeated["consistent"] is True


def test_four_part_uses_complete_older_copy_and_its_parser(library):
    root, paths, papers, state = library
    _synthetic_note(root, "23", DUPLICATE_ID, "新目录", method=False)
    old = paths["old"]
    old.write_text(old.read_text(encoding="utf-8").replace("\n---\n", "\nbroken: [\n---\n", 1),
                   encoding="utf-8", newline="\n")
    first = import_d.import_notes(root, papers, state)
    notes = {note["kind"]: note for note in notes_get(papers, state, DUPLICATE_ID)["notes"]}
    kept = paths["latest"].relative_to(root).as_posix()
    used = old.relative_to(root).as_posix()
    assert json.loads(notes["four-part"]["content"])["tldr"].startswith("旧目录")
    assert notes["four-part"]["provenance"]["note"].endswith(f"source={used}; parser=fallback")
    assert "新目录精读" in notes["deep-dive"]["content"]
    assert notes["deep-dive"]["provenance"]["note"].endswith(f"source={kept}; parser=yaml")
    assert first["four_part_from_other_copy"] == [{"paper_id": DUPLICATE_ID, "kept": kept, "used": used}]
    assert first["deep_dive_from_other_copy"] == []
    assert DUPLICATE_ID not in {item["paper_id"] for item in first["four_part_missing"]}
    assert first["parsers"] == {"yaml": 2, "fallback": 2}
    assert used in first["fallback_files"]
    assert first["consistent"] is True
    repeated = import_d.import_notes(root, papers, state)
    assert repeated["written"] == 0
    assert repeated["already_present"] == first["written"] == 8
    assert repeated["four_part_from_other_copy"] == first["four_part_from_other_copy"]
    assert repeated["consistent"] is True


def test_summary_search_reaches_third_copy(library):
    root, paths, papers, state = library
    _synthetic_note(root, "23", DUPLICATE_ID, "新目录", summary=False)
    _synthetic_note(root, "21", DUPLICATE_ID, "中间目录", summary=False)
    report = import_d.import_notes(root, papers, state)
    notes = {note["kind"]: note for note in notes_get(papers, state, DUPLICATE_ID)["notes"]}
    kept = paths["latest"].relative_to(root).as_posix()
    used = paths["old"].relative_to(root).as_posix()
    assert "旧目录精读" in notes["deep-dive"]["content"]
    assert notes["deep-dive"]["provenance"]["note"].endswith(f"source={used}; parser=yaml")
    assert report["deep_dive_from_other_copy"] == [{"paper_id": DUPLICATE_ID, "kept": kept, "used": used}]
    assert report["duplicates"] == 2
    assert report["consistent"] is True


@pytest.mark.parametrize("same_day", [False, True])
def test_other_copies_use_descending_day_and_path(library, same_day):
    root, paths, papers, state = library
    _synthetic_note(root, "23", DUPLICATE_ID, "新目录", summary=False)
    middle = _synthetic_note(root, "21", DUPLICATE_ID, "中间目录")
    used_path = middle
    if same_day:
        used_path = middle.with_name(f"{DUPLICATE_ID}-z-copy.md")
        used_path.write_text(middle.read_text(encoding="utf-8").replace("中间目录", "同日较大路径"),
                             encoding="utf-8", newline="\n")
    report = import_d.import_notes(root, papers, state)
    notes = {note["kind"]: note for note in notes_get(papers, state, DUPLICATE_ID)["notes"]}
    used = used_path.relative_to(root).as_posix()
    assert notes["deep-dive"]["provenance"]["note"].endswith(f"source={used}; parser=yaml")
    assert report["deep_dive_from_other_copy"] == [{
        "paper_id": DUPLICATE_ID, "kept": paths["latest"].relative_to(root).as_posix(), "used": used,
    }]
    assert report["duplicates"] == 2 + int(same_day)
    assert report["consistent"] is True


def test_all_copies_missing_notes_report_kept_missing_fields(library):
    root, paths, papers, state = library
    _synthetic_note(root, "23", DUPLICATE_ID, "新目录", method=False, summary=False)
    old = _synthetic_note(root, "20", DUPLICATE_ID, "旧目录", method=False, summary=False)
    old.write_text("\n".join(line for line in old.read_text(encoding="utf-8").splitlines()
                              if not line.startswith("tldr:")) + "\n", encoding="utf-8", newline="\n")
    first = import_d.import_notes(root, papers, state)
    kept = paths["latest"].relative_to(root).as_posix()
    missing = {item["paper_id"]: item for item in first["four_part_missing"]}
    assert missing[DUPLICATE_ID] == {"paper_id": DUPLICATE_ID, "path": kept, "fields": ["method"]}
    assert first["deep_dive_missing"] == 2
    assert DUPLICATE_ID in {item["paper_id"] for item in first["deep_dive_missing_files"]}
    assert first["four_part_written"] == first["deep_dive_written"] == 3
    assert first["parsers"] == {"yaml": 2, "fallback": 1}
    assert first["four_part_from_other_copy"] == first["deep_dive_from_other_copy"] == []
    assert notes_get(papers, state, DUPLICATE_ID)["notes"] == []
    assert first["consistent"] is True
    repeated = import_d.import_notes(root, papers, state)
    assert repeated["written"] == 0
    assert repeated["already_present"] == first["written"] == 6
    assert repeated["consistent"] is True


def test_rerun_adds_no_notes(library):
    root, _, papers, state = library
    first = import_d.import_notes(root, papers, state)
    second = import_d.import_notes(root, papers, state)
    assert second["written"] == second["four_part_written"] == second["deep_dive_written"] == 0
    assert second["already_present"] == first["written"] == 8
    assert second["four_part_already"] == first["four_part_written"]
    assert second["deep_dive_already"] == first["deep_dive_written"]
    assert state.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 8
    assert second["consistent"] is True


def test_without_ingest_reports_missing_papers_without_writing(tmp_path, corpus):
    root, paths = corpus
    with closing(connect(str(tmp_path / "empty.db"), ensure_schema=True)) as papers:
        with closing(connect_state(tmp_path / "state.db")) as state:
            report = import_d.import_notes(root, papers, state)
            assert report["papers_present"] == report["written"] == 0
            assert len(report["paper_missing"]) == 6
            assert report["four_part_missing"] == []
            reasons = {item["paper_id"]: item["reason"] for item in report["paper_missing"]}
            assert "卡片有效" in reasons[SUMMARY_ID]
            assert "chunk_source 返回 None" in reasons[SHORT_ID]
            assert paths["short"].relative_to(root).as_posix() in {
                item["path"] for item in report["paper_missing"]}
            assert papers.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 0
            assert state.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 0
            assert report["consistent"] is True


@pytest.mark.parametrize(("field", "value", "label"), [
    ("md_total", 10, "md_total = not_paper"),
    ("paper_missing", [{}, {}], "unique = papers_present"),
    ("four_part_written", 5, "four_part_written + four_part_already"),
])
def test_reconciliation_identifies_the_broken_equation(library, field, value, label):
    root, _, papers, state = library
    report = import_d.import_notes(root, papers, state)
    report[field] = value
    problems = import_d._consistency_problems(report)
    assert len(problems) == 1
    assert problems[0].startswith(label)
    assert "差额 +1" in problems[0] or "差额 -1" in problems[0]


def test_missing_root_is_an_error(library, tmp_path):
    _, _, papers, state = library
    with pytest.raises(FileNotFoundError, match="D 论文目录不存在"):
        import_d.import_notes(tmp_path / "nonexistent", papers, state)


def test_cli_ingests_localizes_writes_report_and_reruns(tmp_path, corpus):
    root, _ = corpus
    data = tmp_path / "cli-data"
    with closing(connect(str(data / "papers.db"), ensure_schema=True)) as papers:
        papers.execute("INSERT INTO papers (id,title) VALUES (?,?)", ("existing", "已有论文"))
        papers.commit()
    command = [sys.executable, "-X", "utf8", "-m", "reading.import_d",
               "--dpr-root", str(root), "--data-dir", str(data)]
    completed = subprocess.run(command + ["--ingest"], cwd=ROOT, capture_output=True,
                               text=True, encoding="utf-8", timeout=90)
    assert completed.returncode == 0, completed.stderr
    assert len(completed.stdout.strip().splitlines()) == 1
    assert "新增笔记 8 条" in completed.stdout
    report_path = data / "import_d_report.json"
    first = json.loads(report_path.read_text(encoding="utf-8"))
    assert first["papers_before"] == 1
    assert first["papers_after"] == 6
    assert first["ingest"]["papers"] == 5
    assert first["ingest"]["skipped"] == 1
    assert first["ingest"]["localized"] == 5
    assert first["ingest"]["missing_local"] == 5
    assert first["consistent"] is True
    assert len(list((data / "papers").glob("*.md"))) == 5
    assert not list((data / "papers").glob("*.txt"))
    with closing(connect(str(data / "papers.db"), ensure_schema=False)) as papers:
        with closing(connect_state(data / "assistant_state.db")) as state:
            assert {note["kind"] for note in notes_get(papers, state, SUMMARY_ID)["notes"]} == {
                "four-part", "deep-dive"}
    repeated = subprocess.run(command, cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8", timeout=90)
    assert repeated.returncode == 0, repeated.stderr
    second = json.loads(report_path.read_text(encoding="utf-8"))
    assert second["papers_before"] == second["papers_after"] == 6
    assert second["ingest"] is None
    assert second["written"] == 0
    assert second["already_present"] == first["written"] == 8
    assert second["consistent"] is True
