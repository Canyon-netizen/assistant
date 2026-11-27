"""逐次生成请求的可公开留档；服务商模型名是报告值，不验证模型权重。"""
from copy import deepcopy
import threading
from urllib.parse import urlsplit, urlunsplit


def _name(value, secret=''):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return None
    value = value.strip()
    return None if secret and secret in value else value


def public_endpoint(value, secret=''):
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme not in {'http', 'https'} or not host:
            return None
        if ':' in host:host = '[' + host + ']'
        if parts.port:host += ':' + str(parts.port)
        path = parts.path
        if secret and secret in path:return None
        return urlunsplit((parts.scheme, host, path, '', ''))
    except ValueError:
        return None


class GenerationTrace:
    """每轮独立，线程安全；流式兼容回落保留全部实际调用。"""
    def __init__(self):
        self._lock = threading.Lock()
        self._attempts, self._secrets = [], []
        self._controls = {}

    def start(self, client):
        secret = getattr(client, 'api_key', '')
        secret = secret if isinstance(secret, str) else ''
        if getattr(client, '_runtime_provider', None) in {'ollama','llama_cpp'} and secret == getattr(client, '_runtime_provider', None):
            secret = ''  # 协议占位串不是凭证，不能抹掉提供方或同名模型。
        record = {'provider': _name(getattr(client, '_runtime_provider', None), secret),
            'requested_model': _name(getattr(client, 'model', None), secret),
            'base_url': public_endpoint(getattr(client, 'base_url', None), secret),
            'reported_models': [], 'status': 'running'}
        with self._lock:
            self._attempts.append(record);self._secrets.append(secret)
            return len(self._attempts)-1

    def observe(self, attempt, model):
        with self._lock:
            model = _name(model, self._secrets[attempt])
            reports = self._attempts[attempt]['reported_models']
            # 两个不同报告值已经足以自证歧义，不无限收集供应商元数据。
            if model and model not in reports and len(reports) < 2:reports.append(model)

    def finish(self, attempt, status):
        if status not in {'complete', 'failed', 'stopped', 'truncated'}:
            raise ValueError('未知生成请求状态')
        with self._lock:self._attempts[attempt]['status'] = status

    def request_controls(self,attempt,budget,total):
        from core.reasoning_budget import validate_budget
        validate_budget(budget,total,require_total=True)
        with self._lock:
            if type(attempt) is not int or not 0<=attempt<len(self._attempts):raise ValueError('请求序号不可用')
            self._controls[attempt]=dict(attempt=attempt,reasoning_budget_tokens=budget,max_tokens=total,execution_verified=False)

    def snapshot(self):
        with self._lock:
            out={'version':1,'attempts':deepcopy(self._attempts)}
            if self._controls:out['requested_controls']=[deepcopy(self._controls[i]) for i in sorted(self._controls)]
            return out


def answer_model(trace):
    """只解释本条回答的留档；缺失、混杂或未完成不能借当前设置补齐。"""
    if not isinstance(trace, dict) or type(trace.get('version')) is not int or trace['version'] != 1:
        return None, 'missing'
    attempts = trace.get('attempts')
    if not isinstance(attempts, list) or not attempts:
        return None, 'not_called'
    for record in attempts:
        if not isinstance(record, dict) or set(record) != {'provider', 'requested_model', 'base_url', 'reported_models', 'status'}:
            return None, 'invalid'
        if not isinstance(record['status'], str) or record['status'] not in {'running', 'complete', 'failed', 'stopped', 'truncated'}:
            return None, 'invalid'
        reports = record['reported_models']
        if not isinstance(reports, list) or len(reports) > 2 or any(not isinstance(v, str) or _name(v) != v for v in reports) or len(set(reports)) != len(reports):
            return None, 'invalid'
    last = attempts[-1]
    if not _name(last['provider']) or not _name(last['requested_model']) or public_endpoint(last['base_url']) != last['base_url'] or not last['base_url']:
        return None, 'unknown'
    if len(last['reported_models']) > 1:return None, 'ambiguous'
    if last['status'] != 'complete':return None, 'incomplete'
    return deepcopy(last), 'response_reported' if last['reported_models'] else 'request_only'
