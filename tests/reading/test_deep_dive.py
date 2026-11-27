"""短文精读、长文顺序合并和空输出错误。"""
import pytest

from reading.deep_dive import DeepDiveError, make
from reading.prompts import DEEPDIVE_SYSTEM, FIGURE_NOTE, MERGE_SYSTEM
from tests.reading.fakes import FakeCaller


PAPER = {"id": "arxiv:2608.09128", "title": "论文标题", "abstract": "摘要"}


@pytest.mark.parametrize("length", [0, 10, 200000])
def test_short_paper_one_call_and_clean_output(length):
    caller = FakeCaller(["<think>思考</think>\n```markdown\n# 精读\n内容\n```"])
    result = make(caller, PAPER, "字" * length, {"tldr": "速览"})
    assert result == {"markdown": "# 精读\n内容", "chunks": 1, "merged": False,
                      "truncated": False, "chars": length}
    assert len(caller.requests) == 1
    name, system, user, options = caller.requests[0]
    assert (name, system) == ("deep-dive", DEEPDIVE_SYSTEM)
    assert "[速览 TLDR] 速览\n\n[论文标题] 论文标题" in user
    assert user.endswith(FIGURE_NOTE)
    assert options == {"max_tokens": 12000, "temperature": 0.3}


def test_long_paper_three_chunks_then_merge_in_order():
    # 分区字符不同，能发现正文切片偏移或重排。
    text = "甲" * 198000 + "乙" * 198000 + "丙" * 54000
    caller = FakeCaller(["<think>隐藏</think>```markdown\n第一段解读\n```",
                         {"text": "第二段解读", "truncated": True},
                         "第三段解读", "```markdown\n完整精读\n```"])
    result = make(caller, PAPER, text, {"tldr": "速览"})
    assert result == {"markdown": "完整精读", "chunks": 3, "merged": True,
                      "truncated": True, "chars": 450000}
    assert [request[0] for request in caller.requests] == ["deep-dive"] * 3 + ["merge"]
    prefix = "[速览 TLDR] 速览\n\n[论文标题] 论文标题\n\n[PDF 全文节选]\n"
    assert caller.requests[0][2] == prefix + "\n[本段 PDF 文本 起止 0-200000]\n" + text[:200000]
    assert caller.requests[1][2] == (
        prefix + "\n[上一段末尾 2000 字符提示] " + text[196000:198000]
        + "\n\n[本段 PDF 文本 起止 198000-398000]\n" + text[198000:398000])
    assert FIGURE_NOTE not in caller.requests[0][2]
    assert FIGURE_NOTE not in caller.requests[1][2]
    assert caller.requests[2][2] == (
        prefix + "\n[上一段末尾 2000 字符提示] " + text[394000:396000]
        + f"\n\n[本段 PDF 文本 起止 396000-{450000 + len(FIGURE_NOTE)}]\n"
        + text[396000:] + FIGURE_NOTE)
    assert caller.requests[2][2].endswith(FIGURE_NOTE)
    name, system, user, options = caller.requests[3]
    assert (name, system) == ("merge", MERGE_SYSTEM)
    assert user == ("[论文标题] 论文标题\n\n[分段解读 1/3]\n第一段解读\n\n---\n\n"
                    "[分段解读 2/3]\n第二段解读\n\n---\n\n[分段解读 3/3]\n第三段解读")
    assert all(request[3] == options == {"max_tokens": 12000, "temperature": 0.3}
               for request in caller.requests)


def test_merge_truncation_is_preserved():
    caller = FakeCaller(["第一段", "第二段", {"text": "合并正文", "truncated": True}])
    result = make(caller, PAPER, "字" * 200001, {})
    assert result["truncated"] is True
    assert result["chunks"] == 2


def test_empty_output_fails_without_retry():
    caller = FakeCaller(["<think>只有思考</think>\n```markdown\n```"])
    with pytest.raises(DeepDiveError, match="精读返回空正文"):
        make(caller, PAPER, "正文", {})
    assert len(caller.requests) == 1


def test_empty_chunk_stops_before_merge():
    caller = FakeCaller(["第一段", "  "])
    with pytest.raises(DeepDiveError, match=f"198000-{200001 + len(FIGURE_NOTE)}"):
        make(caller, PAPER, "字" * 200001, {})
    assert len(caller.requests) == 2


def test_empty_merge_fails_without_retry():
    caller = FakeCaller(["第一段", "第二段", "<thinking>隐藏</thinking>"])
    with pytest.raises(DeepDiveError, match="合并精读返回空正文"):
        make(caller, PAPER, "字" * 200001, {})
    assert len(caller.requests) == 3
