"""arXiv 编号的纯解析；整串匹配，避免把题目里的编号误当成输入。"""
from __future__ import annotations

import re


_ID = r"(?P<base>[0-9]{4}\.[0-9]{4,5}|[A-Za-z][A-Za-z0-9.-]*/[0-9]{7})(?:v(?P<version>[1-9][0-9]*))?"
_BARE = re.compile(r"(?:arxiv:\s*)?" + _ID, re.IGNORECASE)
_URL = re.compile(r"https?://arxiv\.org/(?:abs/|pdf/)" + _ID + r"(?:\.pdf)?", re.IGNORECASE)


def normalize_paper_id(value: str) -> str:
    """校验通用论文 ID，并返回反馈账本使用的无 arxiv 前缀形式。"""
    if (not isinstance(value, str) or not 1 <= len(value) <= 300 or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError('paper_id 须为 1 至 300 字符的论文 ID')
    key = value.removeprefix('arxiv:')
    if not key:
        raise ValueError('paper_id 去掉 arxiv: 后不能为空')
    return key


def parse_arxiv_id(text) -> dict | None:
    if not isinstance(text, str):
        return None
    text = text.strip()
    match = _BARE.fullmatch(text) or _URL.fullmatch(text)
    if match is None:
        return None
    base = match.group("base")
    version = int(match.group("version")) if match.group("version") else None
    return {"base": base, "version": version,
            "normalized": base + (f"v{version}" if version is not None else "")}
