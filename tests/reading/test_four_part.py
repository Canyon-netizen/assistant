"""速览解析、占位检查、截断重做和字段过滤。"""
import json

import pytest

from reading.four_part import FIELDS, REQUIRED, FourPartError, make
from reading.llm import BudgetExceeded
from reading.prompts import FOUR_PART_SYSTEM
from tests.reading.fakes import FakeCaller


PAPER = {"id": "arxiv:2608.09128", "title": "标题", "abstract": "摘要"}
VALID = {"tldr": "总览内容", "motivation": "研究动机", "method": "核心方法",
         "result": "实验结果", "conclusion": "研究结论"}


def encode(data):
    return json.dumps(data, ensure_ascii=False)


def test_cleans_reasoning_fences_and_filters_fields():
    data = dict(VALID, title="中文标题", title_en="Title", authors="Author", context="语境",
                follow_up_questions=["如何复现？"], contributions=["提出新方法"],
                topic_tags={"task": []}, unexpected="丢弃")
    caller = FakeCaller(["<think>思考</think>\n```json\n" + encode(data) + "\n```"])
    result = make(caller, PAPER, "正文")
    assert set(result) == set(FIELDS)
    assert all(result[field] == data[field] for field in FIELDS)
    name, system, user, kwargs = caller.requests[0]
    assert (name, system) == ("four-part", FOUR_PART_SYSTEM)
    assert '"body_excerpt":"正文"' in user
    assert kwargs == {"max_tokens": 3072, "temperature": 0.2}


def test_missing_method_retries_then_succeeds():
    bad = dict(VALID)
    del bad["method"]
    caller = FakeCaller([encode(bad), encode(VALID)])
    assert make(caller, PAPER, "正文") == VALID
    assert len(caller.requests) == 2


@pytest.mark.parametrize("reply", ["不是 JSON", "{坏 JSON}", "{}"])
def test_three_invalid_responses_fail(reply):
    caller = FakeCaller([reply] * 3)
    with pytest.raises(FourPartError, match="四段速览生成失败："):
        make(caller, PAPER, "正文")
    assert len(caller.requests) == 3


@pytest.mark.parametrize("field", REQUIRED)
@pytest.mark.parametrize("value", [None, 1, "", "  "])
def test_empty_or_placeholder_required_field_retries(field, value):
    bad = dict(VALID)
    bad[field] = value
    caller = FakeCaller([encode(bad), encode(VALID)])
    assert make(caller, PAPER, "正文") == VALID
    assert len(caller.requests) == 2


@pytest.mark.parametrize("value", [
    "。", "方法与实现细节请参考摘要与正文。", "结果与对比结论请参考摘要与正文。",
    "总体而言，该工作在所述任务上展示了有效性，并提供了可复用的思路或工具。",
])
def test_d_placeholders_retry_then_succeed(value):
    bad = dict(VALID, method="  " + value + "\n")
    caller = FakeCaller([encode(bad), encode(VALID)])
    assert make(caller, PAPER, "正文") == VALID
    assert len(caller.requests) == 2


def test_truncated_response_retries():
    caller = FakeCaller([{"text": encode(VALID), "truncated": True}, encode(VALID)])
    assert make(caller, PAPER, "正文") == VALID
    assert len(caller.requests) == 2


def test_last_reason_is_reported():
    caller = FakeCaller(["{}", "{}", {"text": encode(VALID), "truncated": True}])
    with pytest.raises(FourPartError, match="输出被截断"):
        make(caller, PAPER, "正文")


def test_call_errors_propagate_without_validation_retry():
    caller = FakeCaller([BudgetExceeded("预算耗尽")])
    with pytest.raises(BudgetExceeded):
        make(caller, PAPER, "正文")
    assert len(caller.requests) == 1
