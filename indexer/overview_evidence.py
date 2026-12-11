"""单篇概述的结构证据分配；候选段落不等于答案已经完整。"""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import re
import sqlite3

_OVERVIEW = re.compile(r'概述|概括|总结|核心(?:思想|贡献|问题)|主要(?:贡献|内容|解决)|研究什么问题|解决(?:什么|的问题)|研究问题|介绍.{0,24}(?:论文|本文|贡献|问题)|(?:overview|summari[sz]e|summary|main contributions?|main idea|research problem)', re.I)
_DETAIL = re.compile(r'参数|超参|表\s*[一二三四五六七八九十\d]|公式|方程|计算(?!成本|开销|效率|资源)|多少|样本量|伦理|耗电|功耗|碳排|回溯|附录|提示词|引用清单|参考文献|继续|续读|R/E/C|Recall\s*@|\b(?:critic|actor|MAPPO|Wh|CO2e|Tmax|vmax|ptrack)\b|(?:训练|实验)(?:配置|设置|范式)|(?:具体|详细|复现).{0,16}(?:方法|算法|步骤|流程)|(?:方法|算法)(?:的)?(?:步骤|细节|实现|流程)|(?:概述|介绍|总结)(?:一下)?(?:本文|这篇论文)?(?:的)?(?:方法|实验|结果)[。？?]?\s*$|(?:table|equation)\s*\d|(?:training|experimental)\s+(?:setup|details|algorithm)', re.I)
_LIMIT_REQUEST = re.compile(r'局限|限制|不足|代价|适用(?:范围|条件)|limitations?|drawbacks?|applicability|scope|trade.?offs?', re.I)
_INTRO_CLAIM = re.compile(r'\bwe\s+(?:propose|present|introduce|develop|contribute)|\bour\s+(?:results|contributions)\b|本文(?:提出|贡献)|我们(?:提出|发现)', re.I)
_RESULT_CLAIM = re.compile(r'\bour\s+results\b|我们发现|结果表明',re.I)
_SELF_LIMIT = re.compile(r'\b(?:our|this|the proposed)\s+(?:work|method|model|approach|framework|study).{0,70}\b(?:limitations?|limited)\b|\blimitations?\s+(?:of|in)\s+(?:our|this)\b|\bas for the\s+[\w-]+[’\']s\s+limitations\b|本文.{0,35}局限|我们的.{0,35}(?:局限|限制)', re.I|re.S)
_ABSTRACT_HEADER = re.compile(r'^\s*(?:#{1,6}\s*)?(?:Abstract|摘要)(?:\s+\d{1,4})?(?:\s*[:—–-]\s*|\s*$)',re.I|re.M)
_LIMIT_HEADER = re.compile(r'^\s*(?:#{1,6}\s*)?(?:Limitations?|局限性?|限制)(?:\s+\d{1,4})?\s*$',re.I|re.M)
_CHECKLIST = re.compile(r'(?:Question:\s*(?:Have you|Does the paper)|Guidelines:|Answer:\s*\[?(?:Yes|No|N/?A)\b|the authors should)',re.I)


def overview_request(query):
    """明确整篇概述才分配；具体参数、方法、小节读法保持原路径。"""
    q=str(query or '').strip()
    if not q or len(q)>6000 or _DETAIL.search(q): return None
    from indexer.search import _WANTS_OVERVIEW
    if not (_OVERVIEW.search(q) or _WANTS_OVERVIEW.search(q)): return None
    return {'limitations':bool(_LIMIT_REQUEST.search(q))}


def _section(name):
    name=re.sub(r'^\s*(?:#{1,6}\s*)?\d+(?:\.\d+)*\.?\s*','',str(name or ''))
    return re.sub(r'\s+\d+$','',name).strip().lower()


def select_overview_evidence(retriever,query,hits,paper_scope,section='',exclude_chunks=(),limit=4,text_limit=2400):
    """从真实正文保留摘要、贡献及被要求的局限；未定位不推断不存在。

    最多读开头/结尾各 128 块，每块只读前 6000 字；中部未扫描不报全篇没有。
    无需 LLM/embedding/网络，SQLite 不可读时保留原始检索结果。
    """
    if not paper_scope or section or limit<2:return hits,{}
    from indexer.search import _scope_ids,is_reference_section,PaperRetriever
    request=overview_request(query)
    scopes=_scope_ids(paper_scope)
    if not request or len(scopes)!=1 or section or limit<2:return hits,{}
    skipped=set()
    for cid in exclude_chunks or ():
        try: skipped.add(int(cid))
        except (TypeError,ValueError): pass
    try:
        uri=Path(retriever.db_path).resolve().as_uri()+'?mode=ro'
        with closing(sqlite3.connect(uri,uri=True,timeout=.5)) as con:
            sql='SELECT c.id,c.paper_id,c.seq,c.section,substr(c.text,1,6000),length(c.text),p.title FROM chunks c LEFT JOIN papers p ON p.id=c.paper_id WHERE c.paper_id=? ORDER BY c.seq '
            rows=con.execute(sql+'ASC LIMIT 128',scopes).fetchall()+con.execute(sql+'DESC LIMIT 128',scopes).fetchall()
    except (sqlite3.Error,OSError,ValueError,TypeError):
        return hits,{'state':'unavailable','requested_roles':['opening']+(['limitations'] if request['limitations'] else []),'missing_roles':[]}
    rows=sorted({row[0]:row for row in rows}.values(),key=lambda r:r[2])
    all_rows=rows
    rows=[r for r in rows if r[0] not in skipped and len((r[4] or '').strip())>=80
          and not is_reference_section(r[3])
          and r[3]!=PaperRetriever.OVERVIEW_FRONT_MATTER_SECTION
          and PaperRetriever.OVERVIEW_FRONT_MATTER_MARK not in (r[4] or '')]
    abstracts=[(r,0) for r in rows if _section(r[3]) in ('abstract','摘要')]
    if not abstracts:
        # PDF 小节名可能仍是作者行；只依据文档前部的独立 Abstract 标题恢复。
        for r in all_rows[:16]:
            marker=_ABSTRACT_HEADER.search(r[4] or '')
            if not marker:continue
            if r in rows and len(r[4][marker.end():].strip())>=80: abstracts.append((r,marker.end()));break
            following=next((n for n in rows if n[2]==r[2]+1),None)
            if following:abstracts.append((following,0));break
    intros=[r for r in rows if _section(r[3]) in ('introduction','引言','绪论')]
    claims=[r for r in intros if _INTRO_CLAIM.search(r[4])]
    claims.sort(key=lambda r:(not bool(_RESULT_CLAIM.search(r[4])),r[2]))
    selected=[];seen=set()
    def take(r,role,start=0,anchor=None):
        if r[0] in seen or len(selected)>=limit:return
        if anchor is not None:start=max(0,anchor.start()-180)
        end=min(len(r[4]),start+text_limit)
        selected.append({'chunk_id':r[0],'paper_id':r[1],'section':r[3] or '',
            'text':r[4][start:end],'title':r[6] or '', 'score':None,'match':'structure','source':'chunks',
            'score_basis':'overview_allocation','overview_role':role,
            'overview_excerpt':{'start':start,'end':end,'original_chars':r[5]}})
        seen.add(r[0])
    limit_rows=[]
    checklist_sections={r[3] for r in all_rows if _CHECKLIST.search(r[4] or '')}
    if request['limitations']:
        for r in rows:
            sec=_section(r[3]);anchor=_SELF_LIMIT.search(r[4]) or _LIMIT_HEADER.search(r[4])
            # 标题落在块末尾时没有局限正文；下一重叠块才可能承载它。
            if anchor is not None and len(r[4][anchor.end():].strip())<80:continue
            named=bool(re.match(r'(?:limitations?|局限|限制)(?:\b|$)',sec)) and not re.search(r'existing|prior|previous|related',sec)
            own_body=(bool(re.search(r'discuss|conclu|结论|讨论',sec)) and anchor is not None)
            if (named or own_body) and r[3] not in checklist_sections:limit_rows.append((r,anchor))
        limit_rows.sort(key=lambda pair:(pair[1] is None,pair[0][2]))
    requested=['opening']+(['limitations'] if request['limitations'] else [])
    opening_budget=min(3,limit-(1 if limit_rows else 0))
    if abstracts:take(abstracts[0][0],'abstract',abstracts[0][1])
    elif intros:take(intros[0],'opening')
    else:
        # 缺标准结构时不把中段/附录冒充开篇，保留原有取段。
        return hits,{'state':'no_structure','requested_roles':requested,'missing_roles':requested}
    for claim in claims:
        if len(selected)>=opening_budget:break
        take(claim,'contribution')
        continuation=next((r for r in intros if r[2]==claim[2]+1),None)
        if continuation and len(selected)<opening_budget:take(continuation,'contribution')
    for r in intros:
        if len(selected)>=opening_budget:break
        take(r,'opening')
    if limit_rows:take(limit_rows[0][0],'limitations',anchor=limit_rows[0][1])
    for hit in hits:
        if len(selected)>=limit:break
        if hit.get('chunk_id') not in seen and hit.get('chunk_id') not in skipped:
            selected.append(dict(hit,score=None,score_basis='overview_allocation',overview_role='query'))
            seen.add(hit.get('chunk_id'))
    # Preserve query matches before filling unused slots with local structure.
    for row in intros:
        if len(selected) >= limit:
            break
        take(row, 'opening')
    for row in rows:
        if len(selected) >= limit:
            break
        if _section(row[3]) in ('conclusion', 'conclusions', '结论', '总结') and row[3] not in checklist_sections:
            take(row, 'conclusion')
    provided=['opening']+(['contribution'] if any(h['overview_role']=='contribution' for h in selected) else [])+(['limitations'] if any(h['overview_role']=='limitations' for h in selected) else [])
    return selected,{'state':'used','requested_roles':requested,'provided_roles':provided,
        'missing_roles':[role for role in requested if role not in provided],
        'selected_chunks':[h['chunk_id'] for h in selected],'scanned_chunks':len(all_rows)}
