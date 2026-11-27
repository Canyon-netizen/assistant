"""清洗散文之前保护公式与代码；恢复时保留区域内的原始字符。"""
from dataclasses import dataclass
import re
from typing import Dict
from uuid import uuid4

__all__ = ['protect_regions']

_FENCE = re.compile(r'(?m)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*(?:\n|$)')


def _escaped(text: str, index: int) -> bool:
    start = index
    while start and text[start - 1] == '\\':
        start -= 1
    return (index - start) % 2 == 1


def _end(text: str, marker: str, start: int, bound: int) -> int:
    index = text.find(marker, start, bound)
    while index >= 0:
        if not _escaped(text, index):
            return index + len(marker)
        index = text.find(marker, index + len(marker), bound)
    return -1


@dataclass
class _Protected:
    text: str
    parts: Dict[str, str]
    prefix: str

    def restore(self, text: str) -> str:
        pattern = re.escape(self.prefix) + r'\d+\x00'
        return re.sub(pattern, lambda match: self.parts[match.group()], text)


def protect_regions(text: str) -> _Protected:
    prefix = '\x00PAPERREGION' + uuid4().hex + ':'
    while prefix in text:
        prefix = '\x00PAPERREGION' + uuid4().hex + ':'
    parts: Dict[str, str] = {}

    def token(raw: str, block: bool = False) -> str:
        key = prefix + str(len(parts)) + '\x00'
        parts[key] = raw
        return '\n' + key + '\n' if block else key

    # 围栏代码优先，内部的美元符号、页戳和转换器标记都是字面内容。
    output = []
    cursor = 0
    for opening in _FENCE.finditer(text):
        if opening.start() < cursor:
            continue
        run = opening.group(1)
        closing = re.compile(r'(?m)^[ \t]{0,3}' + re.escape(run[0])
                             + '{' + str(len(run)) + r',}[ \t]*(?:\n|$)')
        match = closing.search(text, opening.end())
        finish = match.end() if match else len(text)
        output.extend((text[cursor:opening.start()], token(text[opening.start():finish], True)))
        cursor = finish
    output.append(text[cursor:])
    text = ''.join(output)

    # PDF/Markdown 抽取也会给无 $/\[ 分隔符的数学环境；保留原始标记，
    # 即使标记被空白拆开也不把它拼成看似已修复的合法公式。
    from core.scientific_text import math_environments
    output = []
    cursor = 0
    for region in math_environments(text):
        if 'unmatched_closing' in region.issues:
            continue
        output.extend((text[cursor:region.start], token(text[region.start:region.end], True)))
        cursor = region.end
    output.append(text[cursor:])
    text = ''.join(output)

    # 无围栏的缩进代码/公式也保留列宽；不去猜它们的语言或符号含义。
    lines = text.splitlines(keepends=True)
    output = []
    index = 0
    while index < len(lines):
        if lines[index].startswith(('    ', '\t')):
            finish = index + 1
            while finish < len(lines):
                if lines[finish].startswith(('    ', '\t')):
                    finish += 1
                elif (not lines[finish].strip() and finish + 1 < len(lines)
                      and lines[finish + 1].startswith(('    ', '\t'))):
                    finish += 1
                else:
                    break
            output.append(token(''.join(lines[index:finish]), True))
            index = finish
        else:
            output.append(lines[index])
            index += 1
    text = ''.join(output)

    # 其余区域按位置扫描，避免把行内代码中的公式再次解释成数学。
    output = []
    cursor = index = 0
    while index < len(text):
        char = text[index]
        finish = -1
        block = False
        if char == '`' and not _escaped(text, index):
            run_end = index + 1
            while run_end < len(text) and text[run_end] == '`':
                run_end += 1
            marker = text[index:run_end]
            close = re.compile(r'(?<!`)' + re.escape(marker) + r'(?!`)').search(text, run_end)
            if close:
                finish = close.end()
            else:
                newline = text.find('\n', run_end)
                finish = newline if newline >= 0 else len(text)
        elif char == '$' and not _escaped(text, index):
            marker = '$$' if text.startswith('$$', index) else '$'
            block = len(marker) == 2
            bound = len(text) if block else text.find('\n', index)
            if bound < 0:
                bound = len(text)
            finish = _end(text, marker, index + len(marker), bound)
            if finish < 0 and block:
                finish = len(text)
        elif char == '\\' and not _escaped(text, index):
            for opening, closing in (('\\[', '\\]'), ('\\(', '\\)')):
                if text.startswith(opening, index):
                    block = opening == '\\['
                    finish = _end(text, closing, index + 2, len(text))
                    if finish < 0 and block:
                        finish = len(text)
                    break
        if finish > index:
            output.extend((text[cursor:index], token(text[index:finish], block)))
            cursor = index = finish
        else:
            index += 1
    output.append(text[cursor:])
    return _Protected(''.join(output), parts, prefix)
