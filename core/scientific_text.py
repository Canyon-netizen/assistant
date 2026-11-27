"""识别明确数学区域和抽取损伤；只描述原字符，不修复公式或验证推导。"""
from __future__ import annotations

from dataclasses import dataclass
import re

MATH_ENVIRONMENTS = frozenset(('equation', 'equation*', 'align', 'align*', 'aligned',
    'gather', 'gather*', 'gathered', 'multline', 'multline*', 'split', 'cases',
    'matrix', 'pmatrix', 'bmatrix', 'vmatrix', 'Vmatrix', 'smallmatrix'))
_ENV = re.compile(r'\\(b\s*e\s*g\s*i\s*n|e\s*n\s*d)\s*\{([^{}]{1,60})\}')
_FENCE = re.compile(r'(?m)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*(?:\n|$)')


@dataclass(frozen=True)
class MathRegion:
    start: int
    end: int
    kind: str
    issues: tuple[str, ...] = ()


def _escaped(text: str, index: int) -> bool:
    cursor = index
    while cursor and text[cursor - 1] == '\\':
        cursor -= 1
    return (index - cursor) % 2 == 1


def literal_ranges(text: str) -> list[tuple[int, int]]:
    """围栏及行内代码中的数学命令只是字面量；不将它们诊断成公式。"""
    ranges = []
    cursor = 0
    for opening in _FENCE.finditer(text):
        if opening.start() < cursor:
            continue
        run = opening.group(1)
        close = re.compile(r'(?m)^[ \t]{0,3}' + re.escape(run[0]) + '{' + str(len(run)) +
                           r',}[ \t]*(?:\n|$)').search(text, opening.end())
        cursor = close.end() if close else len(text)
        ranges.append((opening.start(), cursor))
    fences = list(ranges)
    inlines = []
    cursor = fence_index = 0
    while cursor < len(text):
        while fence_index < len(fences) and fences[fence_index][1] <= cursor:
            fence_index += 1
        if fence_index < len(fences) and fences[fence_index][0] <= cursor:
            cursor = fences[fence_index][1]
            continue
        if text[cursor] != '`' or _escaped(text,cursor):
            cursor += 1
            continue
        end = cursor + 1
        while end < len(text) and text[end] == '`':
            end += 1
        marker = text[cursor:end]
        close = re.compile(r'(?<!`)' + re.escape(marker) + r'(?!`)').search(text,end)
        newline = text.find('\n',end)
        finish = close.end() if close else (newline if newline >= 0 else len(text))
        # 不跨入围栏代码：匹配不到本区域闭合时保留到当前行尾。
        if close and fence_index < len(fences) and end <= fences[fence_index][0] < close.start():
            finish = newline if newline >= 0 else len(text)
        inlines.append((cursor,finish));cursor = max(end,finish)
    return sorted(fences + inlines)


def math_environments(text: str) -> list[MathRegion]:
    """支持明确数学环境嵌套；空白碎裂仅用于识别，不重写为合法 LaTeX。"""
    literals = literal_ranges(text)
    stack = []
    regions = []
    for marker in _ENV.finditer(text):
        if _escaped(text,marker.start()) or any(a <= marker.start() < b for a,b in literals):
            continue
        command = re.sub(r'\s+','',marker.group(1))
        environment = re.sub(r'\s+','',marker.group(2))
        if environment not in MATH_ENVIRONMENTS:
            continue
        fragmented = marker.group(1) != command or marker.group(2).strip() != environment
        if command == 'begin':
            stack.append((environment,marker.start(),{'fragmented_marker'} if fragmented else set()))
        elif stack:
            if environment != stack[-1][0]:
                stack[0][2].add('mismatched_environment')
                continue
            _, start, issues = stack.pop()
            if fragmented:
                issues.add('fragmented_marker')
            if stack:
                stack[0][2].update(issues)
            else:
                regions.append(MathRegion(start,marker.end(),'tex_environment',tuple(sorted(issues))))
        else:
            issues = ('fragmented_marker','unmatched_closing') if fragmented else ('unmatched_closing',)
            regions.append(MathRegion(marker.start(),marker.end(),'tex_environment',issues))
    if stack:
        _, start, issues = stack[0]
        issues.add('unclosed_environment')
        regions.append(MathRegion(start,len(text),'tex_environment',tuple(sorted(issues))))
    return sorted(regions,key=lambda r:r.start)



def math_regions(text: str) -> list[MathRegion]:
    """明确分隔符与环境区域；没有识别到标记不代表论文没有数学内容。"""
    literals = literal_ranges(text)
    environments = math_environments(text)
    delimiters = []
    cursor = literal_index = 0
    while cursor < len(text):
        while literal_index < len(literals) and literals[literal_index][1] <= cursor:
            literal_index += 1
        if literal_index < len(literals) and literals[literal_index][0] <= cursor:
            cursor = literals[literal_index][1]
            continue
        marker = closing = ''
        block = False
        if text[cursor] == '$' and not _escaped(text,cursor):
            marker = '$$' if text.startswith('$$',cursor) else '$'
            closing = marker; block = marker == '$$'
        elif text[cursor] == '\\' and not _escaped(text,cursor):
            if text.startswith('\\[',cursor):
                marker,closing,block = '\\[','\\]',True
            elif text.startswith('\\(',cursor):
                marker,closing = '\\(','\\)'
        if not marker:
            cursor += 1
            continue
        bound = len(text) if block else text.find('\n',cursor)
        if bound < 0:
            bound = len(text)
        end = text.find(closing,cursor + len(marker),bound)
        while end >= 0 and (_escaped(text,end) or any(a <= end < b for a,b in literals)):
            end = text.find(closing,end + len(closing),bound)
        if end < 0:
            # 未闭合行内美元也可能是金额，只在有明确数学书写线索时提示。
            if not block and marker == '$' and not re.search(r'[=^_]|\\[A-Za-z]|[α-ω]',text[cursor:bound]):
                cursor += len(marker)
                continue
            finish = bound
            issues = ('unclosed_delimiter',)
        else:
            finish = end + len(closing); issues = ()
        if finish > cursor:
            delimiters.append(MathRegion(cursor,finish,'display_math' if block else 'inline_math',issues))
        cursor = max(cursor + len(marker),finish)
    # 环境可在 $$ 内；外层只保留一次，并把内部明确损伤带到外层。
    result = []
    for region in sorted(environments + delimiters,key=lambda r:(r.start,-r.end)):
        if result and region.start < result[-1].end:
            prior = result.pop()
            result.append(MathRegion(prior.start,max(prior.end,region.end),prior.kind,
                tuple(sorted(set(prior.issues) | set(region.issues)))))
        else:
            result.append(region)
    return result


def safe_math_window(text: str, left: int, right: int, limit: int,
                     lower: int = 0, upper: int | None = None, regions: list[MathRegion] | None = None,
                     prefer_math: bool = False):
    """调整到完整数学区域边界；放不下时移除残片并报告，不猜缺失内容。"""
    upper = len(text) if upper is None else min(len(text),upper)
    left = max(lower,min(left,upper));right = max(left,min(right,upper,left + max(0,int(limit))))
    original = (left,right)
    omitted = []
    for region in math_regions(text) if regions is None else regions:
        if region.end <= left or region.start >= right:
            continue
        a,b = min(left,region.start),max(right,region.end)
        if lower <= a and b <= upper and b - a <= limit:
            left,right = a,b
        elif prefer_math and lower <= region.start and region.end <= upper and region.end - region.start <= limit:
            # 参数窗口可移动；整段公式放得下时直接使用原区域，随后重新计算条件覆盖。
            # 前缀引用/全文不启用此选项，以免丢掉前面的正文。
            left,right = region.start,region.end
        elif region.start < left < region.end:
            omitted.append((region.start,region.end));left = min(right,region.end)
        elif region.start < right < region.end:
            omitted.append((region.start,region.end));right = max(left,region.start)
    return left,right,{'adjusted': (left,right) != original,
                       'omitted_regions': [{'start':a,'end':b} for a,b in omitted[:8]]}



def _math_control_characters(text, left, right, regions):
    """只报告可见数学候选的控制字符；不猜它替代了哪个符号。"""
    literals=literal_ranges(text);found=[];checked=0;limited=False
    pattern=re.compile(r'[\x00-\x08\x0b\x0e-\x1f\x7f]')
    for m in pattern.finditer(text,max(0,left),min(len(text),right)):
        pos=m.start()
        if any(a<=pos<b for a,b in literals):continue
        if checked>=64:limited=True;break
        checked+=1
        marked=any(r.start<=pos<r.end for r in regions)
        near=text[max(left,pos-200):min(right,pos+200)]
        relation=bool(re.search(r'[A-Za-zΑ-Ωα-ωϕℓ][A-Za-z0-9_Α-Ωα-ωϕℓ∗*]*[ \t]*(?:\([^\n)]{0,100}\))?[ \t]*(?::=|=|≤|≥|≠)',near))
        if marked or relation:
            found.append({'start':pos,'end':pos+1,'codepoint':f'U+{ord(m.group()):04X}'})
    return found[:8],limited or len(found)>8

def formula_evidence(text: str, left: int = 0, right: int | None = None, window: dict | None = None):
    """片段书写/边界诊断，既不是公式语义校验，也不是模型理解成绩。"""
    right = len(text) if right is None else right
    regions = math_regions(text)
    visible = [r for r in regions if r.start < right and r.end > left]
    issues = {issue for r in visible for issue in r.issues}
    controls,control_limited=_math_control_characters(text,left,right,visible)
    if controls:issues.add('control_characters_in_math_candidate')
    if any(r.start < left < r.end or r.start < right < r.end for r in visible):
        issues.add('clipped_region')
    omitted = (window or {}).get('omitted_regions') or []
    if omitted:
        issues.add('omitted_by_budget')
    return {'state': 'needs_review' if issues else 'not_verified' if visible else 'not_assessed',
            'issues': sorted(issues), 'explicit_regions_seen': len(visible),
            **({'control_characters':controls,'control_check_limited':control_limited} if controls or control_limited else {}),
            'excerpt': {'start':left,'end':right},
            'regions': [{'start':r.start,'end':r.end,'kind':r.kind,'issues':list(r.issues)}
                        for r in visible[:8]], 'omitted_regions':omitted[:8]}
