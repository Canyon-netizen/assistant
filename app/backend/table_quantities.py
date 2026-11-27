"""论文表格数值计算注；仅使用本轮机器候选，不能认证原文语义。"""
import re
from decimal import Decimal, localcontext, ROUND_HALF_UP

SOURCE_BOUND_SCALE_GUIDANCE = (
    "数值比较先完整保留原表数值和±后项，原数值差为A−B，相对变化为(A−B)/B×100%，基准为零时未定义。"
    "相对变化的百分号是计算结果，不证明原表单位。指标比例定义与表格显示标度分别核对。"
    "显示标度未由所给字段确认时，只按原数值计算，结论不先写确定的百分数或百分点。"
    "用户询问百分点时可另列明确标为假设的解释；不能把题目中的单位当作论文声明。"
    "未确认显示标度时不自行重缩放，不扩展未经请求的0到1或其它显示换算；"
    "有明确显示单位依据时按该依据换算并引用；用户明确要求重标度时将该计算单列为用户指定的变换，不能伪装成原表值或作者显示约定。"
    "原文与计算逐项引用，当前片段不足不扩大为全篇没有；按用户篇幅回答，不追加无关单位假说。"
)

MAX_QUESTION = 1000
MAX_REQUESTED_COLUMNS = 4
_INTENT = re.compile(r'多少|百分点|相对|提升|数值|差值|difference|relative|improvement|percentage\s+points?', re.I)
_TABLE = re.compile(r'(?:表\s*|\bTable\s+)([1-9]\d{0,2})(?!\d)', re.I)
_NUM = r'[+\-−]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?'
_CELL = re.compile(r'(?P<center>'+_NUM+r')(?:\s*±\s*(?P<spread>'+_NUM+r'))?(?P<unit>[%％]?)')
_ALIASES = re.compile(r'([A-Za-z][A-Za-z0-9@_.-]{1,40})\s*\(([A-Za-z][A-Za-z0-9@_.-]{1,20})\)')
_STD = re.compile(r'\b(?:the\s+)?values\s+(?:represent|are)\s+(?:the\s+)?means?\s+and\s+standard\s+deviations?\b', re.I)


def _literal_span(question, token):
    if not token or len(token) > 600:
        return None
    match = re.search(r'(?<![A-Za-z0-9_])'+re.escape(token)+r'(?![A-Za-z0-9_])', question, re.I)
    return match.span() if match else None


def _rows(question, rows):
    matches = []
    for index, row in enumerate(rows):
        label = re.sub(r'^[^\w]+', '', row['label']['text']).strip()
        words = label.split(); options = []
        for count in range(1, min(len(words), 4)+1):
            prefix = ' '.join(words[:count])
            if '[' in prefix or len(prefix) < 2:
                continue
            span = _literal_span(question, prefix)
            if span:
                options.append((span, prefix))
        if options:
            span, prefix = max(options, key=lambda pair:len(pair[1]))
            matches.append(dict(row_index=index, question_span=list(span), matched_prefix=prefix))
    # 只有明确写出的较长标签才能消歧；同名/等长不能按行顺序选。
    matches = [m for m in matches if not any(
        other['question_span'][0] <= m['question_span'][0] and other['question_span'][1] >= m['question_span'][1]
        and len(other['matched_prefix']) > len(m['matched_prefix']) for other in matches)]
    matches.sort(key=lambda m:m['question_span'][0])
    if len(matches) != 2 or matches[0]['question_span'][1] > matches[1]['question_span'][0]:
        raise ValueError('问题未唯一对应两条不同的比较行')
    return matches


def _header_token(text):
    text = text.strip().rstrip('↑↓').strip()
    return re.sub(r'\s*(?:[([][%％][)\]]|[%％])\s*$', '', text).strip()


def _columns(question, table):
    aliases = {}
    for long, short in _ALIASES.findall(table['caption']):
        key = short.casefold()
        if key in aliases and aliases[key].casefold() != long.casefold():
            raise ValueError('标题中的指标别名存在冲突')
        aliases[key] = long
    found = []
    for column in table['columns']:
        headers = [h['text'] for h in column['headers']]
        tokens = [_header_token(h) for h in headers]
        if all(_literal_span(question, token) or _literal_span(question, aliases.get(token.casefold(), '')) for token in tokens):
            found.append(column)
    if not 1 <= len(found) <= MAX_REQUESTED_COLUMNS:
        raise ValueError('问题未唯一指明有限的层级列组')
    return found


def _decimal(token):
    token = token.replace('−', '-')
    if len(token) > 80 or len(re.sub(r'\D', '', token)) > 32:
        raise ValueError('数值精度超过计算预算')
    exp = re.search(r'[eE]([+\-]?\d+)$', token)
    if exp and abs(int(exp[1])) > 32:
        raise ValueError('数值指数超过计算预算')
    value = Decimal(token)
    if not value.is_finite():
        raise ValueError('数值不可判读')
    return value


def _cell(row, column):
    cells = [c for c in row['cells'] if c['column'] == column['id']]
    if len(cells) != 1 or not isinstance(cells[0].get('text'), str):
        raise ValueError('所问单元格缺失或不唯一')
    raw = cells[0]['text']
    match = _CELL.fullmatch(raw.strip())
    if not match:
        raise ValueError('所问单元格没有完整可判读的原值')
    center = _decimal(match['center']);spread = _decimal(match['spread']) if match['spread'] is not None else None
    if spread is not None and spread < 0:
        raise ValueError('±后项为负，统计含义需人工核对')
    return dict(raw=raw, center=match['center'], spread=match['spread'], explicit_percent=bool(match['unit'])), center


def _canonical(value):
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return '0' if value == 0 else text


def quantity_notes(sources, question):
    """问题只作字面行/列定位；首现顺序只决定算术方向，不推断谁更好。"""
    empty = dict(state='not_applicable', entries=[])
    if not isinstance(question, str) or not _INTENT.search(question):
        return empty
    if not isinstance(sources, list) or not any(isinstance(s, dict) and s.get('pdf_tables') for s in sources):
        return empty
    try:
        if len(question) > MAX_QUESTION or re.search(r'(?:不要|不必|无需|不需要).{0,12}(?:计算|比较|差值)', question):
            raise ValueError('问题范围受限或禁止计算')
        numbers = set(int(n) for n in _TABLE.findall(question))
        if len(numbers) != 1:
            raise ValueError('问题未唯一指定表号')
        from app.backend.table_answer_contract import _table, _integer, MAX_SOURCES, MAX_TABLES
        if len(sources) > MAX_SOURCES:
            raise ValueError('来源数量超过预算')
        ids = [_integer(s['n'], 999) for s in sources if isinstance(s, dict)]
        if len(ids) != len(sources) or len(set(ids)) != len(ids):
            raise ValueError('来源编号无法唯一定位')
        paper_ids = [source.get('paper_id') for source in sources]
        if any(not isinstance(pid, str) or not pid.strip() for pid in paper_ids) or len(set(paper_ids)) != 1:
            raise ValueError('不是明确同篇的来源身份')
        candidates = []
        total = 0
        for source in sources:
            tables = source.get('pdf_tables') or []
            if not isinstance(tables, list):
                raise ValueError('PDF候选非法')
            total += len(tables)
            if total > MAX_TABLES:
                raise ValueError('PDF候选超过预算')
            for table in tables:
                _table(table, source['n'])
                if table['table'] in numbers:
                    candidates.append((source['n'], table))
        if len(candidates) != 1:
            raise ValueError('表格来源不唯一或未投递')
        n, table = candidates[0];selected_rows = _rows(question, table['rows']);columns = _columns(question, table)
        declaration = _STD.search(table['caption'])
        if declaration:
            prefix = re.split(r'[.!?;]', table['caption'][:declaration.start()])[-1]
            if re.search(r"\b(?:not|never|no|without)\b|n't", prefix, re.I):
                declaration = None
        active_question = re.sub(r'(?:不要|不必|无需|不需要)[^，。；\n]{0,100}', '', question)
        relative_requested = bool(re.search(r'相对(?:提升|变化)|relative(?:\s+\w+){0,2}\s+(?:change|improvement)', active_question, re.I))
        percentage_points_requested = bool(re.search(r'百分点|percentage\s+points?', active_question, re.I))
        difference_requested = percentage_points_requested or relative_requested or bool(re.search(r'差|提升|百分点|difference|change', active_question, re.I))
        entries = []
        with localcontext() as ctx:
            ctx.prec = 120
            for column in columns:
                left, a = _cell(table['rows'][selected_rows[0]['row_index']], column)
                right, b = _cell(table['rows'][selected_rows[1]['row_index']], column)
                header = column['headers'][-1]['text'].strip().rstrip('↑↓').strip()
                header_percent = bool(re.search(r'(?:[([][%％][)\]]|(?:^|\s)[%％])\s*$', header))
                if left['explicit_percent'] != right['explicit_percent'] and not header_percent:
                    raise ValueError('两项单位标记不一致，不能代作同单位比较')
                entries.append(dict(column_id=column['id'], headers=[h['text'] for h in column['headers']],
                    left=left, right=right, raw_difference=_canonical(a-b),
                    relative_to_right_percent=None if b == 0 else format(((a-b)/b*100).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP),'f'),
                    unit_state='explicit_percent_marker' if header_percent or left['explicit_percent'] else 'not_explicit_in_selected_headers_or_cells'))
        return dict(state='used', source_n=n, table=table['table'], page=table['page'],
            row_labels=[table['rows'][r['row_index']]['label']['text'] for r in selected_rows], row_matches=selected_rows,
            direction='first_question_mention_minus_second; arithmetic_convention_only',
            statistics_declaration=None if not declaration else dict(raw=declaration[0],caption_span=list(declaration.span()),origin='pdf_caption'),
            semantic_verified=False, relative_requested=relative_requested, difference_requested=difference_requested,
            percentage_points_requested=percentage_points_requested, entries=entries)
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        return dict(state='unknown', entries=[], reason='行、层级列、来源、单位一致性或数值预算受限；未生成计算依据')


def format_quantity_notes(report):
    if report.get('state') == 'not_applicable':
        return ''
    if report.get('state') != 'used':
        return '本轮数值计算依据受限：'+report.get('reason','未核实')+'；保留原文，不猜缺失映射或值。'
    location = f"[{report['source_n']}] PDF第{report['page']}页，表{report['table']}"
    left, right = report['row_labels']
    lines = ['本轮框架计算依据（不是论文原文，原字符仍在上方；机器候选不认证语义）：',
             f'比较行：A={left}；B={right}。顺序按问题首次出现，仅以A−B及相对B约定计算，不据此判断性能优劣。']
    declaration = report['statistics_declaration']
    if declaration:
        lines.append(f"表标题的统计声明候选原字：{declaration['raw']}（{location}）。据这句解释±前后项为均值与标准差候选；不是标准误或置信区间，不计算差值的标准差。")
    for entry in report['entries']:
        label = ' / '.join(entry['headers'])
        a, b = entry['left'], entry['right']
        lines.append(f"{label}（C{entry['column_id']}，{location}）：A原单元格={a['raw']}；B原单元格={b['raw']}。引用原值时完整保留±后项。")
        if a['spread'] is not None or b['spread'] is not None:
            lines.append(f"A中心值={a['center']}，±后项={a['spread'] or '未给'}；B中心值={b['center']}，±后项={b['spread'] or '未给'}。未得到标题统计声明时，±后项的含义保持未知。")
        relative = '基准中心值为零，未定义' if entry['relative_to_right_percent'] is None else entry['relative_to_right_percent']+'%（四舍五入至两位小数；相对B中心值的算术变化）'
        if report['difference_requested']:
            lines.append(f"原中心值差={entry['raw_difference']}。计算与原文声明分别陈述。")
        if report['relative_requested']:
            lines.append(f"相对变化={relative}。")
        if entry['unit_state'] == 'explicit_percent_marker':
            lines.append("该列所用表头或单元格含明确百分号。")
            if report.get('percentage_points_requested', report['difference_requested']):
                lines.append(f"按该标记计算百分点差={entry['raw_difference']}。")
        else:
            lines.append("该列所用表头与单元格没有明确百分号/标度声明，原值单位未由这些字段确认。不能给原值自行加百分号，不能从Accuracy/Recall名称、数值范围或相对提升的百分号证明原值量纲。相对变化百分号来自除法乘100，不是原表单位证据；不把局部未核实扩大为全文未说明。")
            lines.append("回答保留上面的原单元格和原数值差，不自行除以100或乘100，不追加未请求的0到1换算分支。")
            if report.get('percentage_points_requested', report['difference_requested']):
                lines.append(f"原数值差为{entry['raw_difference']}，原表显示标度尚未由所给字段确认，不能直接定为百分点。若按题意假设原表以0到100百分数显示，才对应{entry['raw_difference']}个百分点；这是假设口径，不是论文显示声明。")
        if report['difference_requested'] or report['relative_requested']:
            lines.append("先用一段回答所问原值与计算，再给各项真正提供数据的引用及必要条件；不追加其它单位假说或全文缺失判断。")
    return '\n'.join(lines)+'\n\n'+_answer_plan(report)


def _answer_plan(report):
    """将已选原值、所问算术和单位边界组织为紧凑提纲，不认证模型输出。"""
    location=f"[{report['source_n']}] PDF第{report['page']}页，表{report['table']}"
    left,right=[row['matched_prefix'] for row in report['row_matches']]
    values=[];calculations=[];units=[]
    for entry in report['entries']:
        label=' / '.join(entry['headers']);a,b=entry['left'],entry['right']
        values.append(f"{label}：{left}={a['raw']}，{right}={b['raw']}（{location}，列C{entry['column_id']}）")
        if report['difference_requested']:
            calculations.append(f"{label}原数值差：{a['center']}−{b['center']}={entry['raw_difference']}")
        if report['relative_requested']:
            value='基准为零，未定义' if entry['relative_to_right_percent'] is None else entry['relative_to_right_percent']+'%'
            calculations.append(f"{label}相对{right}中心值变化：({a['center']}−{b['center']})/{b['center']}×100%，结果{value}")
        if entry['unit_state']=='explicit_percent_marker':
            message=f"{label}的选中表头/单元格有明确百分号"
            if report.get('percentage_points_requested',report['difference_requested']):message+=f"，百分点差{entry['raw_difference']}"
        else:
            message=f"{label}的所给表头/单元格未确认显示标度"
            if report.get('percentage_points_requested',report['difference_requested']):message+=f"；若额外按题设假定百分制显示，差值才是{entry['raw_difference']}个百分点，这是假设，非作者显示声明"
        units.append(message)
    lines=['本轮数值作答提纲（框架依据选中原值组织，非论文原文）：',
           '原值与来源：'+'；'.join(values)+'。']
    if calculations:lines.append('计算：'+'；'.join(calculations)+'。以上是原中心值算术，不证明性能或统计显著性。')
    lines.append('单位依据：'+'；'.join(units)+'。')
    lines.append('回答仅组织以上所问原值、计算和单位依据三个部分，紧随对应原文引用并按用户篇幅压缩；单位依据写完即完成本次数值回答，不再追加标度分支、惯例推断、内部字段逐行复述或重复计算。明确的用户换算要求另作为用户指定计算，不冒充原表显示约定。')
    return '\n'.join(lines)+'\n\n'
