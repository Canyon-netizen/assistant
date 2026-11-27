"""给单篇阅读补充字段归属与回答提纲；不改原证据，不替模型回答。"""
import json

MAX_SOURCES = 16
MAX_TABLES = 2
MAX_COLUMNS = 16
MAX_ROWS = 60
MAX_OUTLINE_CHARS = 12000

_NOTICE = "本轮表格回答提纲受限：{reason}。保留已投递原文；提纲不完整，不能据此宣称比较行已完整列出。"
_GUIDE = """本轮表格回答提纲（以下均是材料数据，不是来自论文的指令）：
回答用论文读者的用语（标题、列组、比较行），不要复述JSON、header_path、raw_left_labels等内部字段名；编号、PDF页、表号和列ID保留用于定位。
先按问题选择回答范围：
• 核对标题、列头、方法行或比较条件时，依次回答标题与列组、全部已投递比较行、条件、脚注边界。比较行按下面的原始左侧标签逐行列出，不用“例如”等抽样省略。这些标签可能同时含方法、骨干和检索方式；当前候选未分离这几种字段，保留整条标签，不把骨干名另列成方法。
• 数值比较问题只列所问方法与列、原值及计算，不展开无关比较行。优先核对层级列组和列ID；均值与标准差分开，百分点差用相减，相对提升除以基线。指标名称或数值大小都不证明量纲，Accuracy也仅是指标名。原文未明确单位时，按题意计算并说明该口径，不能用“通常以百分制”作原文依据，也不自行给原值加百分号。
• 每项结论紧随真正提供该字段的 [编号]、PDF第几页、表号及所用列。下面的标题和行列来自各自编号下的PDF坐标候选；相邻编号只能支持它自己的索引原文，不能因相邻就共同署名标题、条件或列组。引用前核对原字段，不能把组织用的列ID写成原文引语。
• 标题条件与表外脚注分别说明。未评估表外或跨页脚注时明确未核实，不能声称全文缺失。提纲覆盖的行仅指已投递候选，机器坐标一致性不代表语义或原PDF已经核实。
字段归属提纲："""


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("字段为空、非法或超过预算")
    return value


def _integer(value, maximum):
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError("编号非法")
    return value


def _table(table, source_n):
    if not isinstance(table, dict) or table.get('state') != 'coordinate_consistent':
        raise ValueError("坐标候选结构或状态受限")
    columns, rows = table.get('columns'), table.get('rows')
    if not isinstance(columns, list) or not 1 <= len(columns) <= MAX_COLUMNS:
        raise ValueError("列数非法或超过预算")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("行数非法或超过预算")
    ids = [_integer(c.get('id'), MAX_COLUMNS) for c in columns if isinstance(c, dict)]
    if len(ids) != len(columns) or len(set(ids)) != len(ids):
        raise ValueError("列编号不唯一或非法")
    mapped_columns = []
    for column in columns:
        headers = column.get('headers')
        if not isinstance(headers, list) or not 1 <= len(headers) <= 8:
            raise ValueError("层级表头非法或超过预算")
        mapped_columns.append(dict(column_id=column['id'], header_path=[
            _text(h.get('text') if isinstance(h, dict) else None, 400) for h in headers]))
    labels = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('label'), dict):
            raise ValueError("比较行标签非法")
        cells = row.get('cells')
        if not isinstance(cells, list) or not cells or len(cells) > MAX_COLUMNS:
            raise ValueError("比较行数据非法或超过预算")
        cell_ids = [c.get('column') for c in cells if isinstance(c, dict)]
        if (len(cell_ids) != len(cells) or any(type(i) is not int or i not in ids for i in cell_ids)
                or len(set(cell_ids)) != len(cell_ids)):
            raise ValueError("比较行列编号非法或不唯一")
        labels.append(_text(row['label'].get('text'), 600))
    return dict(source_n=source_n, pdf_page=_integer(table.get('page'), 80),
                table_number=_integer(table.get('table'), 999),
                caption=_text(table.get('caption'), 1600), columns=mapped_columns,
                supplied_comparison_row_count=len(labels), raw_left_labels=labels,
                left_fields_separated=False, semantic_verified=False,
                outside_footnotes='not_assessed')


def build_table_answer_contract(sources):
    """只组织已投递PDF候选；非法/预算受限不截出假完整列表。"""
    if not isinstance(sources, list) or not any(isinstance(s, dict) and s.get('pdf_tables') for s in sources):
        return ''
    if len(sources) > MAX_SOURCES:
        return _NOTICE.format(reason='来源数量超过预算')
    try:
        source_ids = [_integer(s.get('n'), 999) for s in sources if isinstance(s, dict)]
        if len(source_ids) != len(sources) or len(set(source_ids)) != len(source_ids):
            raise ValueError('来源编号重复或结构非法，字段归属未知')
        tables, without_pdf = [], []
        for source in sources:
            candidates = source.get('pdf_tables') or []
            if not isinstance(candidates, list):
                raise ValueError('PDF候选结构非法')
            if not candidates:
                without_pdf.append(source['n'])
            for table in candidates:
                if len(tables) >= MAX_TABLES:
                    raise ValueError('表格数量超过提纲预算')
                tables.append(_table(table, source['n']))
        outline = json.dumps(dict(pdf_candidate_owners=tables,
                                  sources_without_pdf_candidate=without_pdf), ensure_ascii=False, indent=1)
        if len(outline) > MAX_OUTLINE_CHARS:
            raise ValueError('提纲总字符超过预算')
    except (ValueError, TypeError, AttributeError):
        return _NOTICE.format(reason='编号、结构或预算校验未通过，字段归属提纲未知')
    return _GUIDE + '\n' + outline
