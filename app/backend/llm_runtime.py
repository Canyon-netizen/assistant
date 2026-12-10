"""G-008-3：同一配置目标与短期生成观测；不保存请求、响应或密钥。"""
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
from ipaddress import ip_address
import json
import threading
import time
from urllib.parse import urlsplit, urlunsplit

OBSERVATION_TTL = 90.0
MAX_OBSERVATIONS = 8
_guard = threading.Lock()
_observations = OrderedDict()


def normalize_base_url(provider, base_url):
    url = str(base_url or '').strip().rstrip('/')
    if provider == 'ollama':
        url = url or 'http://localhost:11434'
        if not url.endswith('/v1'):
            url += '/v1'
    elif provider == 'llama_cpp':
        if url.endswith('/chat/completions'):url=url[:-len('/chat/completions')]
        if url and not url.endswith('/v1'):url+='/v1'
    elif provider == 'anthropic':
        for suffix in ('/v1/messages', '/v1', '/messages'):
            if url.endswith(suffix):
                url = url[:-len(suffix)]
                break
    return url


def model_service_recovery_hint(provider: str, public_base_url: str = "") -> str:
    from core.cli_agents import is_cli_agent_provider

    if provider == "ollama":
        service = f"Ollama 服务 {public_base_url}" if public_base_url else "Ollama 服务"
        return (f"检查 {service} 是否在运行、所选模型是否已经下载。"
                "使用自定义地址时，请核对服务端口。")
    if is_cli_agent_provider(provider):
        return "确认本机已安装对应的命令行工具，并完成该工具要求的登录后重试。"
    return "检查此服务的地址、所需凭证和模型名。服务端错误可稍后重试。"


@dataclass(frozen=True)
class LLMTarget:
    provider: str
    model: str
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)
    reason: str = ''

    @classmethod
    def from_settings(cls, settings):
        def get(key):
            value = settings.get(key) if isinstance(settings, dict) else getattr(settings, key, '')
            return value.strip() if isinstance(value, str) else ''
        provider = get('provider').lower() or 'ollama'
        from core.cli_agents import CLI_AGENT_SPECS, find_agent_binary, is_cli_agent_provider
        if is_cli_agent_provider(provider):
            spec = CLI_AGENT_SPECS[provider]
            binary = find_agent_binary(provider)
            model = get('llm_model') or spec['default_model']
            reason = '' if binary else f"未在本机找到 {spec['label']}（{spec['binary']}），请先安装并登录"
            return cls(provider, model, f"cli://{provider}", 'cli', reason)
        model = get('ollama_model') if provider == 'ollama' else get('llm_model')
        base = normalize_base_url(provider, get('llm_base_url'))
        key = 'ollama' if provider == 'ollama' else get('llm_api_key')
        if provider == 'llama_cpp' and not key:key='llama_cpp'
        reason = ''
        try:
            parts = urlsplit(base)
            parts.port  # 无效端口会抛 ValueError。
            if not base:
                reason = '未配置 Base URL'
            elif parts.scheme not in {'http', 'https'} or not parts.hostname:
                reason = 'Base URL 需为有效的 HTTP/HTTPS 地址'
            elif not key:
                reason = '未配置 API Key'
            elif not model:
                reason = '未选择本地 Ollama 模型' if provider == 'ollama' else '未配置模型名'
        except ValueError:
            reason = 'Base URL 无法解析'
        return cls(provider, model, base, key, reason)

    @property
    def public_base_url(self):
        try:
            parts = urlsplit(self.base_url)
            host = parts.hostname or ''
            if ':' in host: host = '['+host+']'
            if parts.port: host += ':'+str(parts.port)
            return urlunsplit((parts.scheme,host,parts.path,'',''))
        except ValueError:
            return ''

    @property
    def identity(self):
        # 只持有哈希；模型名也参与，不借同一服务另一模型的成功作证。
        return hashlib.sha256(json.dumps([self.provider,self.base_url,self.api_key,self.model]).encode()).hexdigest()

    @property
    def execution_source(self):
        parts = urlsplit(self.base_url)
        if parts.scheme == "cli":
            return "cli"
        host = parts.hostname or ""
        if host == "localhost":
            return "loopback"
        try:
            if ip_address(host).is_loopback:
                return "loopback"
        except ValueError:
            pass
        return "api"

    def build_client(self, max_tokens=4096):
        if self.reason: return None, self.reason
        from core.cli_agents import CLI_AGENT_SPECS, CLIAgentClient, is_cli_agent_provider
        if is_cli_agent_provider(self.provider):
            default_model = CLI_AGENT_SPECS[self.provider]['default_model']
            custom_model = '' if self.model == default_model else self.model
            client = CLIAgentClient(provider=self.provider, model=custom_model)
            client._runtime_status_key = self.identity
            client._runtime_provider = self.provider
            client._runtime_source = self.execution_source
            return client, ''
        from skills.router import LLMClient, AnthropicClient
        if self.provider == 'anthropic':
            try: max_tokens = int(max_tokens or 4096)
            except (ValueError,TypeError): max_tokens = 4096
            client = AnthropicClient(base_url=self.base_url,api_key=self.api_key,model=self.model,max_tokens=max_tokens)
        else:
            client = LLMClient(base_url=self.base_url,api_key=self.api_key,model=self.model)
        client._runtime_status_key = self.identity
        client._runtime_provider = self.provider
        client._runtime_source = self.execution_source
        return client, ''


def record_client_result(client, ok, error_code='generation_failed'):
    identity = getattr(client,'_runtime_status_key',None)
    if not isinstance(identity,str) or len(identity) != 64 or type(ok) is not bool:
        return
    allowed = {'generation_failed','stream_failed','empty_reply','cancelled','rate_limited','auth_failed',
               'not_found','provider_error','timeout','connection_failed','output_limit'}
    # 不接受原异常文本，网络代理可能把密钥/正文拼进错误信息。
    code = '' if ok else error_code if error_code in allowed else 'generation_failed'
    with _guard:
        _observations[identity] = {'ok':ok,'error_code':code,'checked_at':time.time(),'monotonic':time.monotonic()}
        _observations.move_to_end(identity)
        while len(_observations)>MAX_OBSERVATIONS: _observations.popitem(last=False)


def clear_observations():
    with _guard: _observations.clear()


def runtime_status(target, directory=None):
    directory = directory if isinstance(directory,dict) else {}
    out = {'provider':target.provider,'model':target.model,'base_url':target.public_base_url,
           'configured':not bool(target.reason),'status':'unknown','reachable':None,
           'reason':'已配置，尚未观测当前模型的生成回复','directory_status':directory.get('status','unknown'),
           'checked_at':None,'age_seconds':None,'ttl_seconds':OBSERVATION_TTL,'evidence':'none'}
    if target.reason:
        return dict(out,status='unconfigured',reachable=False,reason=target.reason)
    with _guard:
        entry = _observations.get(target.identity)
        if entry is not None: entry = dict(entry)
    if entry is not None and time.monotonic()-entry['monotonic'] < OBSERVATION_TTL:
        if entry['error_code'] == 'output_limit':
            out.update(status='unknown', reachable=None, evidence='generation_limited',
                       checked_at=entry['checked_at'], age_seconds=round(max(0,time.monotonic()-entry['monotonic']),3),
                       reason='最近回答达到输出上限，内容未完成；未验证完整生成')
            return out
        if entry['error_code'] == 'cancelled':
            out.update(status='unknown', reachable=None, evidence='generation_cancelled',
                       checked_at=entry['checked_at'], age_seconds=round(max(0,time.monotonic()-entry['monotonic']),3),
                       reason='最近生成已停止，未观测到完整回复')
            return out
        ok = entry['ok']
        out.update(status='ok' if ok else 'error',reachable=ok,evidence='generation',
                   checked_at=entry['checked_at'],age_seconds=round(max(0,time.monotonic()-entry['monotonic']),3),
                   reason='最近收到有效生成回复' if ok else {'empty_reply':'最近调用返回空回复','stream_failed':'最近流式回复失败',
                          'generation_failed':'最近生成调用失败', 'rate_limited':'最近生成被限流或额度不足（429）',
                          'auth_failed':'最近生成鉴权被拒绝','not_found':'最近调用端点或模型不存在',
                          'provider_error':'最近生成被服务端拒绝','timeout':'最近生成超时',
                          'connection_failed':'最近生成无法连接服务'}[entry['error_code']])
    elif directory.get('status') == 'ok':
        out.update(reason='模型目录可达，当前模型的生成回复尚未验证',evidence='directory')
    elif directory.get('status') not in {None,'unknown','not_selected'}:
        out['reason'] = '模型目录查询未成功，当前模型的生成能力尚未验证'
    return out
