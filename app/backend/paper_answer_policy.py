"""软件静态论文回答要求；来源正文留user资料区，不认证模型执行。"""
import re

MAX_QUESTION=2000
MAX_SOURCES=16
_HEADER='本次论文阅读的回答要求（软件生成，不是论文原文）：'


def _limit(question):
    from app.backend.citation_audit import _prose
    clean=_prose(question)
    clean=_remove_quotes(clean)
    if re.search(r'不限(?:字数|篇幅|长度)|(?:不要|无需|不必|不)(?:限制|限定)(?:字数|篇幅|长度)?',clean):return None
    found=[]
    for m in re.finditer(r'(?<!\d)([1-9]\d{0,3})\s*(?:个)?字(?:符)?\s*(?:以内|内|以下|为限)',clean):
        prefix=clean[max(0,m.start()-12):m.start()]
        if re.search(r'(?:不要|无需|不必|不是|至少|不少于|超过).{0,6}$',prefix):continue
        if 50<=int(m[1])<=4000:found.append(int(m[1]))
    return min(found) if found else None


def make_prompt(base,question,sources,scoped):
    """只接调用方明确单篇标记、当前问题及有界框架状态；失败保留原system。"""
    if (not isinstance(base,str) or scoped is not True or not isinstance(question,str)
        or len(question)>MAX_QUESTION or not isinstance(sources,list) or len(sources)>MAX_SOURCES):return base
    if question.lstrip().startswith('/'):
        return base
    identities=[s.get('paper_id') if isinstance(s,dict) else None for s in sources]
    if not identities or any(not isinstance(pid,str) or not pid.strip() for pid in identities) or len(set(identities))!=1:
        return base
    try:
        from app.backend.table_quantities import quantity_notes
        quantity=quantity_notes(sources,question)
        numeric=quantity.get('state') in ('used','unknown')
        metric=(any(isinstance(s,dict) and s.get('study_role')=='metric_definition' for s in sources)
                and bool(re.search(r'指标|定义|协议|分母|汇总|标度|条件|metric|definition|protocol',question,re.I)))
        from indexer.question_coverage import method_question
        method=(method_question(question) and any(isinstance(s,dict) and isinstance(s.get('method_roles'),list)
                and 'procedure' in s['method_roles'] for s in sources))
        if not numeric and not metric and not method:return base
        lines=[_HEADER,
            '只回答当前用户明确所问的对象、行列和事项；不要把计算提纲、原文或内部字段逐项复写成额外回答。',
            '每项结论紧随实际支持它的来源编号；证据不足限定为所给片段，不能说整篇论文没有。',
            '除非用户明确要求逐字引语，用简短中文释义加编号提供原文依据，不重复长英文原句。要求逐字引用时保留原字，不用翻译或省略号伪装逐字出处。']
        if numeric or metric:
            lines.insert(3,'原值、原文声明、框架算术和题设假设分别说明；指标惯例、数值范围、比例定义和相对变化的百分号都不证明表格显示单位。')
        if method:
            lines += ['方法回答按所问环节给输入、操作和输出，分清当前步骤固定条件、接收梯度的参数及后续更新；每项紧随支持它的来源编号。',
                      '固定必须注明所处步骤：推导或目标构造暂固定的量，不等于完整优化期间不学习。分别核对完整损失中每项更新的参数与固定项，以及更新后用于下一步的量，不能把多个阶段的条件合并。',
                      '解释 stopgrad/detach 时分别核对原式中被包裹的固定操作数、算子外仍可微的参数和所属损失；局部阻断不等于组件永不训练。若原式抽取不清楚，限定为当前片段无法核实，不猜梯度方向。',
                      '只按原文明确条件说明操作后果、可行性和验证范围；采用估计或采样不证明其它求解方式不可行。缩写全称只用原文，不猜展开；方法推理与实际验证分别说明。',
                      '用简短中文按问题合并重复说明，不展开未询问的训练细节或反复列同一固定条件；保留必要阶段、损失归属和引用，避免多层标题与长公式复写。']
        if numeric:
            lines+=['本次数值回答依次给所问完整原值（保留±后项）、已请求的计算、必要单位条件；正文和依据不重复计算或列举无关行。',
                    '显示单位未由选中字段确认时，先说原数值差；仅在用户询问百分点时另给明确标为题设假设的解释，不以常见惯例为动机，也不添加另一种显示分支。']
            if quantity.get('state')=='used':
                if quantity.get('relative_requested') is False:lines.append('本轮未请求相对变化，不要额外计算或展开相对百分比。')
                if quantity.get('difference_requested') is False:lines.append('本轮未请求差值，不要额外展开差值计算。')
                if quantity.get('percentage_points_requested') is False:lines.append('本轮未请求百分点，不要额外添加百分点假设。')
        if metric:
            lines+=['指标解释逐项覆盖当前问题所问的定义、分母、跨问题汇总、可比与不适用系统及原因。',
                    '问题询问哪些系统或适用范围时，原窗明确列出的系统名与其检索单位/原因须逐项保留，不用笼统类别代替名字；只写原文已有关系，不补独立样本、种子或未声明条件。',
                    '指标比例定义不自动证明结果表的显示标度，不另外试算或按惯例猜百分制。']
        limit=_limit(question)
        if limit:lines.append(f'当前篇幅要求：答复控制在{limit}个字符以内（含引用和标记）。优先保留所问结论、必要条件和系统名，压缩重复解释与长引语；不以省略关键条件换取篇幅，也不输出截断草稿。')
        lines.append('回答完成所问事项后结束，不追加惯例推测、另一个单位分支或未询问的比较。以上是请求要求，不是已核实正确的结论。')
        return base+'\n\n'+'\n'.join(lines)
    except Exception:return base


def _remove_quotes(text):
    """按原交替顺序前向扫描引号；未闭合的一行只检查一次。"""
    pairs = {"“": "”", '"': '"', "「": "」"}
    parts = []
    for line in text.split("\n"):
        cursor = start = 0
        missing = set()
        while cursor < len(line):
            opener = line[cursor]
            if opener in pairs and opener not in missing:
                end = line.find(pairs[opener], cursor + 1)
                if end >= 0:
                    parts.extend((line[start:cursor], " "))
                    cursor = start = end + 1
                    continue
                missing.add(opener)
            cursor += 1
        parts.append(line[start:] + "\n")
    return "".join(parts)[:-1]
