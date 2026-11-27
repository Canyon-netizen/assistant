"""思考预算是token请求值，不能由字符数推测实测使用量。"""
MAX_REASONING_BUDGET=32767


def validate_budget(value,total=None,*,require_total=False):
    if value is None:return None
    if type(value) is not int or not 0<=value<=MAX_REASONING_BUDGET:
        raise ValueError('论文思考预算须为0到32767的整数或留空')
    if require_total and (type(total) is not int or total<=0 or value>=total):
        raise ValueError('论文思考预算须小于本次明确的总输出token上限')
    return value
