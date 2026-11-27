"""有限过程词语线索，只定位所问原文，不认证方法覆盖或实体含义。"""
import re

_PATTERNS={
 # 输入方向与执行返回分开定位；next observation不能代表观测编码成行动。
 'observation_action':(r'观测[^?？。;\n]{0,30}(?:行动|动作)|\bobservations?\b[^?？.;\n]{0,60}\bactions?\b',r'(?is)\b(?:observations?|observed[ \t]+state)\b.{0,180}\b(?:encod\w*|condition\w*|feed\w*|map\w*|convert\w*|generat\w*|produc\w*|select\w*|choos\w*)\b.{0,80}\bactions?\b|观测.{0,80}(?:映射|编码|生成|选择).{0,40}(?:动作|行动)'),
 'state_flow':(r'观测.{0,30}(?:行动|动作|状态)|输入.{0,25}输出|observation.{0,30}action',r'\b(?:observed state|hidden state|next observation|state transitions?|simulator.{0,35}advances)\b|观测|状态转移'),
 'action_validation':(r'无效|越界|动作验证|\binvalid|validat',r'\b(?:invalid|out-of-range|unknown levers)\b|无效|越界'),
 'forecast_commit':(r'\bcommit|rolling forecast|不可逆|滚动预测|提交',r'\b(?:commit\w*|rolling forecasts?|immutable|irreversible)\b|不可逆|提交'),
 'credit_assignment':(r'归因|延迟奖励|credit assignment|delayed reward',r'\b(?:credit|advantages?|bootstrapp\w*|GAE|group-relative)\b|归因|延迟奖励'),
 'target_density':(r'目标分布|目标密度|target (?:density|distribution)',r'\b(?:target|densit\w*)\b|目标分布'),
 'forward_fit':(r'forward[- ]KL|actor.{0,20}拟合|forward fit',r'forward[- ]KL|forward fit|maximum-likelihood|前向'),
 'candidate_sampling':(r'候选采样|采样.{0,12}衔接|\bSNIS|candidate sampl',r'\b(?:SNIS|candidate actions?|draw\w*|self-normalized importance)\b|候选采样'),
 'fixed_items':(r'固定|冻结|\bfixed|\bfrozen',r'\b(?:(?:fi|ﬁ)xed|frozen|detached|stopgrad)\b|固定|冻结'),
 'actor_update_context':(r'(?:每次|each).{0,24}actor[ \t]+update',r'(?is)\bcritic\b.{0,90}\brollout\b.{0,70}\b(?:fi|ﬁ)xed\b.{0,80}\bactor[ \t\r\n]+update'),
 'update_sequence':(r'(?:固定|冻结|fixed).{0,80}(?:后续|下一|乘子|学习|learn|multiplier)|更新顺序|后续更新|next (?:target|update)|update sequence|(?:更新|学习)后[^?？。;\n]{0,35}(?:用于|使用|用在|用途|构建|哪里|何处)|where[^?？.;\n]{0,60}updated[^?？.;\n]{0,60}(?:used|applied)',r'(?is)\b(?:updated|learned|adapted)\b.{0,100}\b(?:next|subsequent|following)\b.{0,50}\b(?:weights?|targets?|updates?|iterations?)\b|(?:更新|学习).{0,30}(?:下一|后续).{0,20}(?:权重|目标|步骤)'),
 'critic_derivatives':(r'导数|梯度|\bderivatives?|\bgradient',r'\b(?:derivatives?|gradients?|pathwise)\b|导数|梯度'),
 'multipliers':(r'乘子|\bmultipliers?',r'\b(?:multipliers?|temperature)\b|乘子'),
}
REQUESTS={k:re.compile(a,re.I) for k,(a,b) in _PATTERNS.items()}
CUES={k:re.compile(b,re.I) for k,(a,b) in _PATTERNS.items()}

def _process_request(query):
 from indexer.formula_evidence import _STOP
 topics=[key for key,p in REQUESTS.items() if p.search(query)]
 terms=list(dict.fromkeys(m.group() for m in re.finditer(r'(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]{1,31}(?![A-Za-z0-9_])',query) if m.group().casefold() not in _STOP and (len(m.group())>=3 or m.group().isupper())))[:12]
 return topics,terms if topics else []

def _process_cues(text,topics):
 return [key for key in topics if CUES[key].search(text)]

def _process_terms(text,terms):
 return [term for term in terms if re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+(r'(?![A-Za-z0-9_])' if term.isupper() else r'[a-z]{0,4}(?![A-Za-z0-9_])'),text,re.I)]

def _process_anchors(text,topics):
 return sorted({max(0,m.start()-180) for key in topics for m in list(CUES[key].finditer(text))[:6]})[:48]

def _process_status(topics,terms,texts):
 found=set();words=set()
 for text in texts:found.update(_process_cues(text,topics));words.update(_process_terms(text,terms))
 return dict(basis='bounded_literal_stems_and_flow_cues',requested_topics=topics,candidate_topics=[t for t in topics if t in found],missing_topics=[t for t in topics if t not in found],requested_terms=terms,candidate_terms=[t for t in terms if t in words],missing_terms=[t for t in terms if t not in words],meaning_verified=False)
