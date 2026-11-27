"""深度精读：长文逐段解读后合并，保留截断标记。"""
from reading.llm import clean_output
from reading.prompts import (
    CHUNK_CHARS, DEEPDIVE_SYSTEM, MERGE_SYSTEM, chunk_user, deep_dive_user,
    merge_user, pdf_body, split_chunks,
)


class DeepDiveError(RuntimeError):
    """精读或合并返回空正文。"""


def make(caller, paper, text, four_part) -> dict:
    user = deep_dive_user(paper["title"], four_part, text)
    ranges = split_chunks(len(pdf_body(user))) if len(text) > CHUNK_CHARS else [(0, len(text))]
    parts = []
    truncated = False
    for start, end in ranges:
        prompt = chunk_user(user, start, end) if len(ranges) > 1 else user
        result = caller.call("deep-dive", DEEPDIVE_SYSTEM, prompt,
                             max_tokens=12000, temperature=0.3)
        markdown = clean_output(result["text"])
        if not markdown:
            raise DeepDiveError(f"精读返回空正文（字符起止 {start}-{end}）")
        truncated |= bool(result["truncated"])
        parts.append(markdown)
    merged = len(parts) > 1
    if merged:
        result = caller.call("merge", MERGE_SYSTEM, merge_user(paper["title"], parts),
                             max_tokens=12000, temperature=0.3)
        markdown = clean_output(result["text"])
        if not markdown:
            raise DeepDiveError("合并精读返回空正文")
        truncated |= bool(result["truncated"])
    return {"markdown": markdown, "chunks": len(parts), "merged": merged,
            "truncated": truncated, "chars": len(text)}
