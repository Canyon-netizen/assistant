"""常用参数名称及明确阶段标题的有界匹配；保留原文，不推断默认值。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from indexer.simulation_parameters import SIMULATION_ALIASES

# 名称别名不包含论文 ID 或参数值；未列名称仍沿用显式符号查找。
ALIASES = {
    'global_batch_size': r'global[\s_-]+batch[\s_-]+size|全局\s*(?:batch[\s_-]+size|批量大小)',
    'mini_batch_size': r'mini[\s_-]*batch[\s_-]+size|小批量大小',
    'batch_size': r'batch[\s_-]+size|批量大小|批大小',
    'learning_rate': r'learning[\s_-]+rate|学习率',
    'warmup_steps': r'warm[\s_-]*up[\s_-]+steps?|预热步数',
    'weight_decay': r'weight[\s_-]+decay|权重衰减',
    'max_sequence_length': r'(?:max(?:imum)?[\s_-]+sequence[\s_-]+length|max_seq_length)|最大序列长度',
}
ALIASES.update(SIMULATION_ALIASES)
STAGE_NAMES = {
    'pretraining': r'pre[ -]?training|预训练',
    'fine_tuning': r'(?:supervised[ -]+)?fine[ -]?tuning|(?:监督)?微调',
}
VALUE = (r'[+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d*)?|\d+(?:\.\d*)?|\.\d+)'
         r'(?:[eE][+-]?\d+)?(?![A-Za-z0-9_]|\.[A-Za-z0-9]|,\d|\s*[×x]\s*10)')


def named_keys(question: str) -> list[tuple[int, int, str]]:
    """长名称先占位，避免 global batch size 同时被当成普通 batch size。"""
    candidates = []
    for key, names in ALIASES.items():
        pattern = r'(?<![A-Za-z0-9_])(?:' + re.escape(key) + '|' + names + r')(?![A-Za-z0-9_])'
        candidates.extend((m.start(), m.end(), key) for m in re.finditer(pattern, question, re.I))
    accepted = []
    for hit in sorted(candidates, key=lambda h: (h[0], -(h[1] - h[0]))):
        if not any(a < hit[1] and hit[0] < b for a, b, _ in accepted):
            accepted.append(hit)
    return accepted


def requested_stages(question: str) -> list[str]:
    return [key for key, pattern in STAGE_NAMES.items() if re.search(pattern, question, re.I)]


@dataclass(frozen=True)
class ParameterMatch:
    start: int
    end: int
    key: str
    stage: str = ''
    stage_start: int | None = None

    @property
    def context_start(self):
        return self.start if self.stage_start is None else self.stage_start


def named_matches(text: str, keys: list[str]) -> list[ParameterMatch]:
    from indexer.simulation_parameters import simulation_matches
    matches = simulation_matches(text, keys)
    for key in keys:
        if key not in ALIASES or key in SIMULATION_ALIASES:
            continue
        name = r'(?<![A-Za-z0-9_])(?:' + re.escape(key) + '|' + ALIASES[key] + r')(?![A-Za-z0-9_])'
        # 只接受直接数值陈述，不接受范围、表格列或关键词附近随意抓到的数。
        pattern = name + r'\s*(?:of|is|was|=|:|：|为|是|设为|设置为)\s*' + VALUE
        matches.extend(ParameterMatch(m.start(), m.end(), key) for m in re.finditer(pattern, text, re.I))
    return matches


def with_stages(text: str, section: str, matches: list[ParameterMatch]) -> list[ParameterMatch]:
    """只用同块明确阶段标题或唯一阶段小节标签，不把正文提及当作阶段。"""
    headings = []
    for key, name in STAGE_NAMES.items():
        pattern = r'(?:^|\n)[ \t]*(?:#{1,6}[ \t]+)?(' + name + r')[ \t]*(?:[.:：]|\n|$)'
        headings.extend((m.start(1), m.end(), key) for m in re.finditer(pattern, text, re.I))
    # 明确进入其它章节后，不把前一个训练阶段延伸到结果/消融。
    barrier = r'(?:^|\n)[ \t]*(?:#{1,6}[ \t]+)?(?:Evaluation|Results|Ablation|Limitations|实验结果|消融)[ \t]*(?:[.:：]|\n|$)'
    headings.extend((m.start(), m.end(), '') for m in re.finditer(barrier, text, re.I))
    headings.sort()
    section_stages = requested_stages(section)
    result = []
    for match in matches:
        prior = [h for h in headings if h[1] <= match.start]
        if prior:
            start, _, stage = prior[-1]
        elif len(section_stages) == 1:
            start, stage = None, section_stages[0]
        else:
            start, stage = None, ''
        result.append(ParameterMatch(match.start, match.end, match.key, stage, start))
    return result


def parameter_requests(questions: list[str], key_fn):
    requested = []
    previous_stages = []
    for index, question in enumerate(questions[:3], 1):
        stages = requested_stages(question)
        # 只承接前面明确命名的两阶段；独立说“两阶段”不猜阶段名称。
        if not stages and len(previous_stages) == 2 and re.search(r'两阶段|both stages', question, re.I):
            stages = previous_stages
        elif not stages and re.search(r'两阶段|both stages', question, re.I):
            stages = ['unspecified_comparison']
        if stages and 'unspecified_comparison' not in stages:
            previous_stages = stages
        for key in key_fn(question):
            for stage in stages or ['']:
                requested.append({'question': index, 'key': key, 'stage': stage})
    return requested


def covered_conditions(matches: list[ParameterMatch], requested: list[dict], left: int, right: int):
    return [r for r in requested if any(m.key == r['key'] and
            left <= (m.context_start if r['stage'] else m.start) and m.end <= right and
            (not r['stage'] or m.stage == r['stage']) for m in matches)]


def appendix_bounds(section: str, text: str):
    """References 混块仅恢复明确字母附录设置标题之后；前部参考文献不进入窗。"""
    from indexer.search import is_reference_section
    if not is_reference_section(section):
        return 0, len(text), {}
    marker = re.search(r'(?:^|\n)[ \t]*(?:Appendix[ \t]+)?[A-Z]\.?[ \t]*\n'
                       r'[ \t]*(Training Details|Experimental Setup|Implementation Details)[ \t]*\n', text)
    if not marker:
        return 0, 0, {}
    start = marker.start()
    next_heading = re.search(r'\n[ \t]*[A-Z]\.?[ \t]*\n[ \t]*[A-Z][^\n]{2,80}\n', text[marker.end():])
    end = marker.end() + next_heading.start() if next_heading else len(text)
    return start, end, {'start': start, 'end': end, 'heading': marker.group(1),
                        'reason': 'explicit_appendix_after_reference_label'}
