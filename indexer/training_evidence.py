"""训练细节的原文字词线索；不推断训练阶段或参数状态已被验证。"""
import re

TOPICS = ('stages', 'objectives', 'updates', 'gradient_routing', 'fixed_items', 'deployment')
# 只为明确询问的细节分配位置；普通方法问题保留原来的相关性选择。
_REQUESTS = {
    'stages': r'训练阶段|阶段.{0,12}(?:依赖|前置|初始化|训练)|预训练|\b(?:training stages?|pretrain\w*|initialization|stage dependencies)\b',
    'objectives': r'训练(?:目标|损失)|损失(?:函数|项|权重)?|\b(?:loss(?:es)?|training objectives?)\b',
    'updates': r'参数.{0,12}(?:更新|训练)|(?:更新|训练).{0,12}参数|优化器|\b(?:parameter updates?|optimizer\w*)\b',
    'gradient_routing': r'梯度|停止梯度|\b(?:gradients?|stop[-_ ]gradient|detach\w*)\b',
    'fixed_items': r'(?:哪些|哪个|什么).{0,12}参数.{0,12}(?:固定|冻结)|(?:固定|冻结).{0,12}(?:对象|参数)|\b(?:frozen parameters?|fixed components?)\b',
    'deployment': r'推理阶段|训练.{0,12}(?:与|和|及|、|/).{0,5}推理|部署时|\b(?:inference|deployment|evaluation[- ]time)\b',
}
_CUES = {
    'stages': r'\b(?:stages?|phases?|pre[- ]?train\w*|initializ\w*|warm[- ]?up|checkpoint\w*|fine[- ]?tun\w*)\b|阶段|预训练|初始化|微调',
    'objectives': r'\b(?:loss\w*|objectives?|minimi[sz]\w*|maximi[sz]\w*)\b|损失|训练目标',
    'updates': r'\b(?:adam\w*|optimizer\w*|update\w*|learn\w*[ \t]+rate|parameter\w*.{0,70}train\w*)\b|参数更新|优化器|学习率',
    'gradient_routing': r'\b(?:gradients?|stop[-_ ]gradient|detach\w*)\b|梯度|阻断',
    'fixed_items': r'\b(?:frozen|freez\w*|held[ \t]+fixed|kept[ \t]+fixed|unchanged|fixed[ \t]+(?:parameters?|weights?|threshold\w*|router\w*))\b|冻结|保持不变|固定参数|固定门槛',
    'deployment': r'\b(?:inference|deployment|test[- ]time|evaluation|deterministic[ \t]+evaluation)\b|推理|部署|评估',
}
REQUESTS = {k:re.compile(v,re.I) for k,v in _REQUESTS.items()}
CUES = {k:re.compile(v,re.I) for k,v in _CUES.items()}


def training_topics(query):
    """明确细节问句才返回；普通“训练了哪些组件”不强行改变旧窗口。"""
    if not isinstance(query,str) or len(query)>6000:
        return []
    if re.search(r'(?:不|不要|无需)(?:讨论|解释|分析|展开).{0,8}训练|do not discuss training',query,re.I):
        return []
    if re.match(r'\s*(?:请)?(?:继续|接着|续读)|\s*(?:continue|keep reading|next)\b',query,re.I):
        return []
    return [topic for topic in TOPICS if REQUESTS[topic].search(query)]


def training_cues(text):
    """只标记当前实际原文窗中的线索；不对线索作实体/否定语义判断。"""
    return [topic for topic in TOPICS if CUES[topic].search(text or '')]


def training_anchors(text,topics):
    """最多48个候选起点，给行首与前置句留180字符；不改写原文。"""
    out=[]
    for topic in topics:
        for n,m in enumerate(CUES[topic].finditer(text)):
            if n>=8:break
            out.append(max(0,m.start()-180))
    return sorted(set(out))


def training_status(topics,texts):
    found=set()
    for text in texts:found.update(training_cues(text))
    return dict(basis='literal_window_cues',requested_topics=list(topics),
                candidate_topics=[t for t in TOPICS if t in found],
                missing_topics=[t for t in topics if t not in found])
