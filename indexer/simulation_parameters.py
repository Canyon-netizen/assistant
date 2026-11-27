"""模拟设置的有限名称/原文绑定；不改写 PDF 数字，不推断默认值。"""
from __future__ import annotations

import re

SIMULATION_ALIASES = {
    'agent_count': r'agent[\s_-]+count|number[\s_-]+of[\s_-]+agents|how\s+many\s+agents|智能体(?:数量|个数)|(?:多少|几个)智能体',
    'task_steps': r'episode[\s_-]+(?:length|horizon)|steps[\s_-]+per[\s_-]+episode|task[\s_-]+steps|(?:每)?回合(?:步数|长度|多少步)|任务步数',
    'arena_dimensions': r'arena(?:[\s_-]+(?:size|dimensions?))?|场地(?:大小|尺寸|多大)|环境尺寸',
    'maximum_speed': r'max(?:imum)?[\s_-]+speed|v_?max|最大速度',
    'tracking_probability': r'tracking[\s_-]+probability|p_?track|追踪概率',
}

# 只支持完整标量。允许 PDF 水平空格小数；范围、分数、拆开的指数不截半值。
_VALUE = (r'[+-]?(?:\d+(?:[ \t]*\.[ \t]*\d+)?|\.[ \t]*\d+)'
          r'(?:[eE][+-]?\d+)?'
          r'(?![\w^/]|[ \t]*\.[ \t]*\d|,[ \t]*\d|[ \t]*[×x]|[ \t]*[–−-][ \t]*\d|[ \t]+to\s+\d)')
_DIM_NUMBER = r'\d+(?:[ \t]*\.[ \t]*\d+)?'
_DIMENSIONS = (r'(?<![A-Za-z0-9_.+/–−-])' + _DIM_NUMBER + r'[ \t]*[×x][ \t]*' + _DIM_NUMBER +
               r'(?:[ \t]*[×x][ \t]*' + _DIM_NUMBER + r')?'
               r'(?![\w^/]|[ \t]*\.[ \t]*\d|,[ \t]*\d|[ \t]*[×x]|[ \t]*[–−-][ \t]*\d|[ \t]+to\s+\d)')
_CONNECTOR = r'\s*(?:of|is|was|=|:|：|为|是|设为|设置为)\s*'
_ARENA = r'(?:arena|grid|world|environment)'
_UNIT = r'(?:units?|metres?|meters?|m|km)'


def simulation_matches(text: str, keys: list[str]):
    """返回字面证据跨度；名称与数值必须同句直接相连，场地排除初始化子区域。"""
    from indexer.named_parameters import ParameterMatch
    result = []
    for key in keys:
        if key not in SIMULATION_ALIASES:
            continue
        name = r'(?<![A-Za-z0-9_])(?:' + re.escape(key) + '|' + SIMULATION_ALIASES[key] + r')(?![A-Za-z0-9_])'
        # 场地使用维数序列，其余用完整标量；不让通用单值分支截断尺寸或空格小数。
        value = _DIMENSIONS if key == 'arena_dimensions' else _VALUE
        patterns = [name + _CONNECTOR + value]
        if key == 'agent_count':
            patterns += [r'(?<![\w.+/–−-])(?:N\s*=\s*)?' + _VALUE +
                         r'\s+(?:(?:identical|homogeneous|simulated)\s+)?agents?\b']
        elif key == 'task_steps':
            # 数字后的单位必须是时间步，且同句有任务/智能体语境；不能把温度 T 当时长。
            patterns += [r'\b(?:agents?|episode|task|simulation)\b[^.;!?]{0,180}?\b(?:for|lasts?)\s+'
                         r'(?:T\s*=\s*)?' + _VALUE + r'\s+(?:discrete\s+)?'
                         r'(?:\d{1,4}[ \t]*\n\s*)?(?:time\s+)?steps?\b']
        elif key == 'arena_dimensions':
            patterns += [r'\b' + _ARENA + r'\s+(?:of|measuring|with\s+dimensions)\s+' + _DIMENSIONS,
                         _DIMENSIONS + r'\s+(?:' + _UNIT + r'\s+)?'
                         r'(?:(?:square|rectangular|cubic|continuous)\s+)?' + _ARENA + r'\b']
        for pattern in patterns:
            for m in re.finditer(pattern, text, re.I):
                # 同句明说初始化/局部区域时，不把它报成整个场地的尺寸。
                if key == 'arena_dimensions':
                    prefix = text[max(0,m.start()-100):m.start()]
                    # 不把四维序列的后三维或范围/分数尾部冒充完整场地。
                    if re.search(r'\d[ \t]*[×x][ \t]*$|[–−/][ \t]*$',prefix):
                        continue
                    clause = re.split(r'[.;!?\n]',prefix)[-1]
                    if re.search(r'initiali[sz]|starting\s+(?:area|region)|local\s+(?:area|region)|初始化',clause,re.I):
                        continue
                result.append(ParameterMatch(m.start(),m.end(),key))
    return result
