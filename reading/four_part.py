"""生成并校验四段速览 JSON。"""
import json

from reading.llm import clean_output
from reading.prompts import FOUR_PART_BODY_CHARS, FOUR_PART_SYSTEM, four_part_user


REQUIRED = ("tldr", "motivation", "method", "result", "conclusion")
FIELDS = ("title", "title_en", "authors", "tldr", "motivation", "method", "result",
          "conclusion", "context", "follow_up_questions", "contributions")
# 出处：daily-paper-reader@a240db4:src/6.generate_docs.py 第 468 行。
PLACEHOLDERS = {"", "。", "方法与实现细节请参考摘要与正文。", "结果与对比结论请参考摘要与正文。",
                "总体而言，该工作在所述任务上展示了有效性，并提供了可复用的思路或工具。"}


class FourPartError(RuntimeError):
    """连续三次未得到完整、有效的速览。"""


def input_info(text) -> dict:
    return {"input_chars": len(text), "input_used": min(FOUR_PART_BODY_CHARS, len(text)),
            "chunks": 1, "merged": 0, "truncated": int(len(text) > FOUR_PART_BODY_CHARS)}


def make(caller, paper, text) -> dict:
    user = four_part_user(paper["title"], paper.get("abstract"), text)
    reason = ""
    for _ in range(3):
        result = caller.call("four-part", FOUR_PART_SYSTEM, user,
                             max_tokens=3072, temperature=0.2)
        if result["truncated"]:
            reason = "输出被截断"
            continue
        cleaned = clean_output(result["text"])
        try:
            data = json.loads(cleaned[cleaned.index("{"):cleaned.rindex("}") + 1])
            for field in REQUIRED:
                value = data.get(field)
                if not isinstance(value, str) or not value.strip() or value.strip() in PLACEHOLDERS:
                    raise ValueError(f"{field} 缺失、为空或为占位文字")
        except (ValueError, TypeError) as exc:
            reason = str(exc)
            continue
        return {key: data[key] for key in FIELDS if key in data}
    raise FourPartError(f"四段速览生成失败：{reason}")
