"""临时论文库和状态库验证笔记去重、MCP 读取及 provenance 契约。"""
import json
from contextlib import closing

import pytest

from core.records import MemoryItem
from db import connect
from mcp_server.state import connect_state
from mcp_server.tools import notes_get
from reading.notes import write


PAPER_ID = "arxiv:2608.09128"


@pytest.fixture
def databases(tmp_path):
    with closing(connect(str(tmp_path / "papers.db"), ensure_schema=True)) as papers:
        papers.execute("INSERT INTO papers (id,title,abstract) VALUES (?,?,?)", (PAPER_ID, "标题", "摘要"))
        papers.commit()
        with closing(connect_state(tmp_path / "state.db")) as state:
            yield state, papers


def test_write_deduplicates_per_paper_kind_and_run(databases):
    state, papers = databases
    content = json.dumps({"tldr": "速览内容"}, ensure_ascii=False)
    first = write(state, papers, PAPER_ID, "four-part", content,
                  model="fake-model", prompt_version="d-a240db4-1", run_id="run-1", source="jina")
    assert isinstance(first, int)
    assert write(state, papers, PAPER_ID, "four-part", "不覆盖旧笔记",
                 model="fake-model", prompt_version="d-a240db4-1", run_id="run-1") is None
    second = write(state, papers, PAPER_ID, "four-part", content,
                   model="fake-model", prompt_version="d-a240db4-1", run_id="run-2", source="pymupdf")
    assert second > first
    assert state.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 2
    result = notes_get(papers, state, PAPER_ID)
    assert result["untrusted_text"] is True
    note, = result["notes"]
    assert note["kind"] == "four-part"
    assert note["content"] == content
    assert note["provenance"] == {"author": "fake-model", "paper_id": PAPER_ID, "run_id": "run-2",
                                   "version": "four-part@d-a240db4-1",
                                   "note": "prompt=four-part@d-a240db4-1; source=pymupdf"}
    item = MemoryItem(id="note", scope="user", kind="fact", content=note["content"],
                      trust="derived", created_at=note["created_at"], provenance=note["provenance"])
    assert item.provenance == note["provenance"]
    stored = state.execute("SELECT content,provenance_json FROM paper_notes WHERE id=?", (first,)).fetchone()
    assert stored[0] == content
    assert json.loads(stored[1])["note"].endswith("; source=jina")


def test_deep_dive_same_run_is_independent_of_four_part(databases):
    state, papers = databases
    four = write(state, papers, PAPER_ID, "four-part", '{}',
                 model="model", prompt_version="d-a240db4-1", run_id="run-1")
    deep = write(state, papers, PAPER_ID, "deep-dive", "# 精读\n正文",
                 model="model", prompt_version="d-a240db4-1", run_id="run-1")
    assert deep > four
    assert write(state, papers, PAPER_ID, "deep-dive", "重复",
                 model="model", prompt_version="d-a240db4-1", run_id="run-1") is None
    notes = notes_get(papers, state, PAPER_ID)["notes"]
    assert len(notes) == 2
    assert notes[0]["content"] == "# 精读\n正文"
    assert notes[0]["provenance"]["note"] == "prompt=deep-dive@d-a240db4-1"


def test_same_run_different_paper_is_not_duplicate(databases):
    state, papers = databases
    papers.execute("INSERT INTO papers (id,title) VALUES (?,?)", ("arxiv:2608.00001", "另一篇"))
    papers.commit()
    first = write(state, papers, PAPER_ID, "four-part", "{}",
                  model="model", prompt_version="v1", run_id="run-1")
    second = write(state, papers, "arxiv:2608.00001", "four-part", "{}",
                   model="model", prompt_version="v1", run_id="run-1")
    assert second > first


def test_unknown_paper_fails(databases):
    state, papers = databases
    with pytest.raises(ValueError, match="论文不存在"):
        write(state, papers, "不存在", "four-part", "{}",
              model="model", prompt_version="v1", run_id="run-1")
    assert state.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["summary", "", None])
def test_invalid_kind_fails(databases, kind):
    state, papers = databases
    with pytest.raises(ValueError, match="kind"):
        write(state, papers, PAPER_ID, kind, "{}", model="model", prompt_version="v1", run_id="run-1")


def test_content_requires_serialization_by_caller(databases):
    state, papers = databases
    with pytest.raises(ValueError, match="content"):
        write(state, papers, PAPER_ID, "four-part", {"tldr": "速览"},
              model="model", prompt_version="v1", run_id="run-1")
