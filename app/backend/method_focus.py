"""从已投递原窗摘出过程关系及限定句；字词候选，不判论文语义。"""
import re

from core.scientific_text import literal_ranges
from indexer._method_process import _process_request

_LABELS = {
    'input_action': '输入状态与动作编码原句候选',
    'execution_return': '执行步骤与返回原句候选',
    'gradient_scope': '梯度条件与适用范围原句候选',
}
_INPUT = re.compile(r'(?is)\b(?:observations?|observed\s+state)\b.{0,180}\b(?:encod\w*|condition\w*|feed\w*|map\w*|convert\w*|generat\w*|produc\w*|select\w*|choos\w*)\b.{0,80}\bactions?\b|观测.{0,80}(?:映射|编码|生成|选择).{0,40}(?:动作|行动)')
_RETURN = re.compile(r'(?is)\bvalidat\w*\b.{0,80}\b(?:advanc\w*|execut\w*)\b.{0,80}\breturns?\b.{0,160}\b(?:observations?|rewards?|flags?)\b|验证.{0,40}执行.{0,40}返回')
_SCOPE = re.compile(r'(?is)(?:\bno\b.{0,40}\b(?:task|actor|critic|policy|value|reward)\b.{0,30}\bgradient\w*\b|\b(?:task|actor|critic|policy|value|reward)\b.{0,30}\bgradient\w*\b.{0,30}\bzero\b|(?:任务|策略|价值|奖励).{0,12}梯度.{0,12}(?:零|没有))')
# 只在完整句尾处分段，Eq. 9/小数/缩写不充当句界；不补断句字符。
_END = re.compile(r'[!?。！？](?=\s|$)|\.(?=\s+[A-Z]|$)')


def _sentences(text):
    start = 0
    for m in _END.finditer(text):
        if m.group() == '.' and re.search(r'\b(?:Eq|Fig|Dr|Mr|Prof|vs|e\.g|i\.e)$', text[max(start,m.start()-12):m.start()]):
            continue
        end = m.end()
        a = start
        while a < end and text[a].isspace(): a += 1
        yield a, end
        start = end
    # 尾部无完整句标点时不摘出；截断证据不能伪装完整限定句。


def focus_quotes(sources, question):
    """最多三条、单条900字；引用编号和偏移指向原snippet，不跨来源拼接。"""
    if not isinstance(question,str) or len(question)>6000 or not isinstance(sources,list) or not 1<=len(sources)<=16:
        return []
    topics,_ = _process_request(question)
    wanted = []
    if 'observation_action' in topics: wanted += [('input_action',_INPUT),('execution_return',_RETURN)]
    if 'credit_assignment' in topics: wanted += [('gradient_scope',_SCOPE)]
    if not wanted: return []
    if any(not isinstance(s,dict) or type(s.get('n')) is not int or not 1<=s['n']<=16 for s in sources): return []
    if len({s['n'] for s in sources}) != len(sources): return []
    paper_ids={s.get('paper_id') for s in sources if isinstance(s.get('paper_id'),str) and s['paper_id']}
    if len(paper_ids)!=1 or any(not isinstance(s.get('paper_id'),str) or s['paper_id'] not in paper_ids for s in sources): return []
    candidates=[]
    for source in sources:
        text=source.get('snippet')
        if not isinstance(text,str) or not text or len(text)>4000: continue
        if source.get('evidence_origin')=='summary_or_note': continue
        section=str(source.get('section',''))
        if re.search(r'references|bibliography|参考文献',section,re.I): continue
        if not source.get('method_roles'): continue
        protected=literal_ranges(text)
        for start,end in _sentences(text):
            if not 8<=end-start<=900 or any(a<end and b>start for a,b in protected): continue
            heading=re.match(r'(?:\d+(?:\.\d+)*[ \t]*\n[A-Z][A-Z –-]{3,}\n)+',text[start:end])
            if heading: start+=heading.end()
            raw=text[start:end]
            for key,pattern in wanted:
                if pattern.search(raw):
                    # 长枚举句仅截取完整的末尾执行条款，条件仍在该条款内。
                    if key=='execution_return':
                        clause=re.search(r'(?is)\ban?\s+(?:RL\s+)?step\s+that\s+validat\w*',raw)
                        if clause and not re.search(r'\b(?:if|unless|when|only|except|provided|not|no|never|neither|without|cannot|may|might|could|would|will|should)\b',raw[:clause.start()],re.I): start2=start+clause.start()
                        else: start2=start
                    else: start2=start
                    candidates.append(dict(kind=key,n=source['n'],quote=text[start2:end],span=[start2,end],meaning_verified=False))
    result=[]
    for key,_ in wanted:
        options=[c for c in candidates if c['kind']==key]
        if options: result.append(min(options,key=lambda c:(len(c['quote']),c['n'],c['span'][0])))
    return result


def format_focus_quotes(sources,question):
    quotes=focus_quotes(sources,question)
    if not quotes: return ''
    lines=['本轮所问关系的原字重点候选（沿用原片段编号；字词定位不证明语义或完整性）：']
    for row in quotes:
        lines.append(f"[{row['n']}] {_LABELS[row['kind']]}，原片段字符{row['span'][0]}–{row['span'][1]}：\n{row['quote']}")
    lines.append('按原句说明输入、动作、执行后返回及条件限定；保留否定、条件和梯度对象，不能把局部梯度扩大为所有梯度。没有明确依据的关系说明未核实。仍遵守用户字数与逐项引用要求。')
    return '\n'.join(lines)
