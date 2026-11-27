"""新复核中的限定待核状态；字面差异不判语义错误，模型建议仍保留。"""
from copy import deepcopy

from app.backend import method_qualifiers
from app.backend.citation_audit import is_title_only

MAX_HINTS=8
NOTE='同句原文有限定差异仍待核实；模型支持建议未作为支持结论采用。字面差异本身不证明语义错误。'


def apply_qualifier_scope(entries, sources, *, scoped):
    """只用本轮实际提供的同句引用；不改原答、旧报告或原模型分项。"""
    pending=blocked=0
    if scoped is not True or not isinstance(entries,list) or not isinstance(sources,dict):return pending,blocked
    for entry in entries:
        if not isinstance(entry,dict) or entry.get('verdict') not in {'supported','insufficient','contradicted'}:continue
        text=entry.get('text');cited=entry.get('citations')
        if not isinstance(text,str) or not 1<=len(text)<=2000 or not isinstance(cited,list):continue
        selected=[sources[n] for n in cited if type(n) is int and n in sources and isinstance(sources[n],dict) and not is_title_only(sources[n])]
        # 新报告重新检查当前输入片段；不覆盖已保存的citation_audit提示。
        report=method_qualifiers.review_for_reply(text,selected)
        hints=method_qualifiers.bound_entries(report,text,selected)
        if not hints:continue
        trimmed=deepcopy(report);trimmed['entries']=trimmed['entries'][:MAX_HINTS];trimmed['attention']=len(trimmed['entries'])
        partial=report['coverage']=='partial' or len(hints)>MAX_HINTS
        for hint in trimmed['entries']:
            left=2
            for check in hint['source_checks']:
                original=check['candidates'];check['candidates']=original[:left];left-=len(check['candidates'])
                if len(check['candidates'])<len(original):partial=True
                if check['state']=='literal_candidate' and not check['candidates']:
                    check['state']='unknown';check.pop('source_identity',None)
        if partial:trimmed['coverage']='partial'
        if method_qualifiers.bound_entries(trimmed,text,selected) is None:continue
        previous=entry['verdict'];entry['scope_review']=dict(version=1,state='pending',meaning_verified=False,previous_verdict=previous,qualifier_report=trimmed)
        pending+=1
        if previous=='supported':
            entry.setdefault('model_verdict','supported');entry['verdict']='unknown';blocked+=1
            entry['reason']=(entry.get('reason') or '')+'；'+NOTE
        else:
            entry.setdefault('warnings',[]).append('同句原文的限定差异仍待人工确认；字面差异本身不判语义错误。')
    return pending,blocked


def bound_scope_entries(entry,sources):
    """历史/导出仅重绑保存记录，不重新生成或把来源漂移当已核实。"""
    record=entry.get('scope_review') if isinstance(entry,dict) else None
    if (not isinstance(record,dict) or type(record.get('version')) is not int or record['version']!=1
            or record.get('state')!='pending' or record.get('meaning_verified') is not False):return None
    if not isinstance(sources,list):return None
    return method_qualifiers.bound_entries(record.get('qualifier_report'),entry.get('text'),sources)
