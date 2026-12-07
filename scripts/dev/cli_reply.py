"""有限llama-cli原生封套解析；原始数据保留，不修正文或把退出当完整生成。"""
import re

START='[Start thinking]\n\n'
END='[End thinking]\n\n'


def parse_output(raw,user):
    if not isinstance(raw,str) or not isinstance(user,str):raise ValueError('原生输出或输入不可读')
    native_user=user[:-1] if user.endswith('\n') else user
    prefix='User:\n'+native_user+'\n\nAssistant:\n'
    if not raw.startswith(prefix):raise ValueError('实际输入回显不匹配')
    rest=raw[len(prefix):];thinking=''
    if rest.startswith(START):
        if rest.count(START)!=1 or rest.count(END)!=1:raise ValueError('推理封套不完整或歧义')
        thinking,rest=rest[len(START):].split(END,1)
        if not thinking.strip():raise ValueError('空推理封套')
    elif START in rest or END in rest:raise ValueError('未绑定的推理封套')
    text=rest.strip()  # CLI仅外层输出留白；不改内部原字或截断正文。
    if not text:raise ValueError('没有最终正文，不能借推理内容交付回答')
    return dict(text=text,thinking=thinking,thinking_chars=len(thinking),input_echo_matches=True)


def decoded_tokens(stderr,max_tokens):
    if not isinstance(stderr,str) or type(max_tokens) is not int or max_tokens<=0:raise ValueError('token边界不可读')
    values=re.findall(r'(?<!prompt )eval time =[^\n]*?/\s*(\d+) tokens',stderr)
    if len(values)!=1:raise ValueError('单次输出token计数未知')
    count=int(values[0])
    return dict(decoded_tokens=count,output_limit_reached=count>=max_tokens,
                completion_verified=False)  # 未收到协议finish_reason，不把计数或truncated=0当完成认证。


def validate_observation(raw,user,record):
    """固定封套+原生SSE终态/字节数互证；未观测stop不认证完整。"""
    if not isinstance(record,dict) or type(record.get('stream_error')) is not bool or type(record.get('transport_error')) is not bool:
        raise ValueError('原生终态观测无法判读')
    n=record.get('final_content_bytes');r=record.get('reasoning_bytes')
    if type(n) is not int or type(r) is not int or not 0<n<=1_000_000 or not 0<=r<=1_000_000:
        raise ValueError('原生正文或推理字节数未知')
    prefix=('User:\n'+(user[:-1] if user.endswith('\n') else user)+'\n\nAssistant:\n').encode()
    data=raw.encode()
    if not data.startswith(prefix):raise ValueError('实际输入回显不匹配')
    rest=data[len(prefix):];reason=b''
    if r:
        opening=START.encode();closing=END.encode()
        if not rest.startswith(opening):raise ValueError('缺少推理封套')
        reason=rest[len(opening):len(opening)+r];rest=rest[len(opening)+r:]
        if not rest.startswith(closing):raise ValueError('推理字节边界不匹配')
        rest=rest[len(closing):]
    body=rest[:n];tail=rest[n:]
    if len(body)!=n or tail!=((b'\n' if not body.endswith(b'\n') else b'')+b'\n'):
        raise ValueError('正文原字或CLI尾部封套不匹配')
    parsed=dict(text=body.decode().strip(),thinking=reason.decode(),thinking_chars=len(reason.decode()),input_echo_matches=True)
    if not parsed['text']:raise ValueError('最终正文为空')
    finish=record.get('finish_reason')
    if finish not in ('stop','length',None):raise ValueError('原生结束原因未知')
    parsed.update(finish_reason=finish,truncated=finish=='length',completion_observed=(finish=='stop' and not record['stream_error'] and not record['transport_error']))
    return parsed
