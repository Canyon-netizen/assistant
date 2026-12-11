"""app.backend.llm — LLM 连接检测 (A-015-1)

检测本地 Ollama 服务、云端 OpenAI 兼容 API、Anthropic 原生端点的连接状态。
不依赖 aiohttp（用 urllib + asyncio.to_thread 实现，减少依赖）。

用法：
    status = await LLMStatus.check_ollama()
    status = await LLMStatus.check_openai(api_key, base_url)
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import os
import json
import threading
import time
import urllib.error
import urllib.request
import weakref
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

# 环境探测的异常 → 人话映射器。与 `app/backend/monitor.py` 同一份，
# 不另造一套（抄一份就会与健康面板那份慢慢分家）。
# ⚠ monitor.py 只依赖 `core.paths` + 标准库，import 它不会成环。
from app.backend.monitor import _friendly_check_error
from app.backend.llm_runtime import LLMTarget, normalize_base_url, runtime_status


def _reason_text(e: BaseException) -> str:
    """把 `URLError.reason` 归一化成一句能给人看的短文本。

    ## 为什么要多这一步（2026-10-04 实测）

    ⚠ **先更正一版我自己的错误结论**：第一版 docstring 写的是
      「`e.reason` 是异常对象，直接插值会把 **Python repr** 交给界面」。
      **那句话是错的** —— 它是用 `%r` 打印量出来的，而 `f"{e.reason}"`
      走的是 `__str__`。实测真值：

          URLError(ConnectionRefusedError(61, 'Connection refused'))
            旧写法 f"{e.reason}"   → '无法连接: [Errno 61] Connection refused'
            本函数 _reason_text(e)  → '无法连接：Connection refused'

      ⇒ 旧写法漏掉的是 **`[Errno 61]` 这个 errno 前缀**，不是 repr。

    本函数真正解决三件事：

    1. **剥掉 errno 前缀**：`OSError(61, 'Connection refused')` 的
       `str()` 是 `'[Errno 61] Connection refused'`，而 `strerror`
       （或 `args[1]`）才是那句人话。
    2. **空 reason 不变空串**：实测 `URLError('')` 的 `reason` 就是 `''`，
       直接插值会让界面那一行**变成空白** ——「读不出来」被渲染成
       「什么都没说」。`settings.js` 那侧靠 `|| '连接失败'` 兜住，别处不一定。
    3. **没有 reason 时退回异常类型名**：`URLError()` 的 `reason` 是 `None`，
       直接插值会显示字面量 `'None'`。

    ⚠ `HTTPError.reason` 反而**是**字符串（`'Not Found'`），两条分支
      不能一视同仁，这里已按类型分开。
    ⚠ `TimeoutError('timed out')` 的 `args` **长度是 1**，
      按「≥2 才取 args[1]」会把诊断信息弄丢 —— 判据实测抓到过那一版。
    """
    r = getattr(e, "reason", None)
    if isinstance(r, BaseException):
        # OSError(61, 'Connection refused') → args[1] 是那句话
        # TimeoutError('timed out')          → args[0] 才是（长度是 1，不是 2）
        msg = getattr(r, "strerror", None)
        if not msg and r.args:
            msg = r.args[1] if len(r.args) > 1 else r.args[0]
        return str(msg)[:80] if msg else type(r).__name__
    if isinstance(r, str) and r.strip():
        return r[:80]
    # 空串 / 没有 reason ⇒ 只留类型名。
    # ⚠ 不能返回空串：`settings.js` 那侧靠 `|| '连接失败'` 兜住，
    #   而别处不一定 —— 空串会被渲成一行空白。
    return type(e).__name__

# 协议常量只有一份 —— 探测用的版本号必须和实际发消息时一致，
# 否则「探测通过、发消息被拒」，比探测失败更难查。
from skills.router import ANTHROPIC_VERSION  # noqa: E402


class _SameOriginAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    _ports = {"http": 80, "https": 443}
    _auth_headers = {"authorization", "x-api-key"}

    # Python 3.10 的 urllib 没有注册 HTTP 308。
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_307

    def _origin(self, url):
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port
        return scheme, (parts.hostname or "").lower(), self._ports.get(scheme) if port is None else port

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = self._origin(newurl)
        if target[0] not in self._ports:
            raise urllib.error.HTTPError(req.full_url, code, "探测重定向仅支持 HTTP(S)", headers, fp)

        method = req.get_method()
        if code in (307, 308) and method == "POST":
            # urllib 默认拒绝重定向 POST，探测使用可重发的 JSON 字节串。
            redirected = urllib.request.Request(
                newurl, data=req.data, method="POST",
                headers={name: value for name, value in req.headers.items()
                         if name.lower() not in {"host", "content-length"}},
                origin_req_host=req.origin_req_host, unverifiable=True,
            )
        else:
            # Python 3.10 的 GET/HEAD 跳转校验也只识别 307。
            redirect_code = 307 if code == 308 and method in ("GET", "HEAD") else code
            redirected = super().redirect_request(req, fp, redirect_code, msg, headers, newurl)

        if redirected is not None and self._origin(req.full_url) != target:
            for mapping in (redirected.headers, redirected.unredirected_hdrs):
                for name in tuple(mapping):
                    if name.lower() in self._auth_headers:
                        del mapping[name]
        return redirected


_PROBE_OPENER = urllib.request.build_opener(_SameOriginAuthRedirectHandler)


async def _fetch_json(url: str, headers: Optional[Dict[str, str]] = None,
                      timeout: float = 5.0) -> Dict[str, Any]:
    """异步 HTTP GET + JSON 解析（不依赖第三方库）。"""
    loop = asyncio.get_event_loop()

    def _do():
        req = urllib.request.Request(url, headers=headers or {})
        with _PROBE_OPENER.open(req, timeout=timeout) as resp:
            body = resp.read()
            return json.loads(body.decode("utf-8"))

    return await loop.run_in_executor(None, _do)


# ── 状态探测缓存 ────────────────────────────────────────────────────────
#
# 为什么必须有：/api/llm/status 前端每 15 秒打一次（实际有两份定时器），
# 而它**真的**跨网请求服务商的 {base}/models —— 画一个状态栏 = 每分钟 8 次
# 真实外部 API 调用。用户抱怨「老是告诉我触发限流了」，根因就在这里：
# 探测流量本身把配额吃掉了。
#
# 成功和失败**都**缓存。只缓存成功毫无意义：LLM 真挂了的时候前端每 15 秒
# 重试一次真连，比正常时更狠。
#
# 进程内即可，不引入 redis 之类的外部依赖：缓存缺失的后果只是多打几次外网，
# 不值得为它加一个运维组件。

LLM_STATUS_CACHE_TTL = 90.0  # 秒


@dataclass
class _StatusCacheEntry:
    """一份探测快照。只存**当前**这一份，不存历史列表（否则无界增长）。"""

    fingerprint: str
    probes: Dict[str, Any]   # {"ollama": {...}, "openai": {...}}
    checked_at: float        # time.time() —— 给人看「这结论是什么时候的」
    checked_at_mono: float   # time.monotonic() —— 判过期用它，墙钟会跳（NTP）


_status_cache: Optional[_StatusCacheEntry] = None

# 按事件循环惰性建锁，弱引用回收。
# 为什么不用模块级单例 asyncio.Lock：Python 3.9 的 asyncio.Lock 在**构造时**
# 就绑定了 get_event_loop()，同一个锁对象被第二个 loop 复用（两次 asyncio.run、
# 测试里反复起跑）会直接抛 "is bound to a different event loop"。
_status_locks: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_status_locks_guard = threading.Lock()


_STATUS_FINGERPRINT_KEY = os.urandom(32)


def _status_fingerprint(llm_base_url: str, llm_api_key: str,
                        ollama_base_url: str, provider: str = "") -> str:
    """探测配置的指纹。

    存哈希而不是把 api_key 明文再留一份：既不多留第二份明文，又顺带解决
    「用户刚改完 Key，状态栏还显示旧配置的结论」——指纹一变就必然重探。

    `provider` 也要进指纹：同一个 base_url 在 OpenAI 兼容协议和 Anthropic
    原生协议下探的是**两个不同的端点**（`/models` vs `/v1/messages`），
    不带 provider 的话，从 openai 切到 anthropic 会复用上一份「404」的缓存。
    """
    raw = "\x00".join([llm_base_url or "", llm_api_key or "",
                       ollama_base_url or "", (provider or "").lower()])
    return hashlib.pbkdf2_hmac(
        "sha256", raw.encode("utf-8"), _STATUS_FINGERPRINT_KEY, 100_000,
    ).hex()


def _status_lock() -> asyncio.Lock:
    """取**当前事件循环**专属的探测锁。"""
    loop = asyncio.get_running_loop()
    with _status_locks_guard:
        lock = _status_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            _status_locks[loop] = lock
        return lock


def invalidate_llm_status_cache() -> None:
    """清空状态缓存。

    供「必须拿实时结果」的路径调用：/api/llm/test 每次都会调它，
    让用户点完「测试连接」之后，状态栏下一轮就重探，
    而不是继续显示最多 90 秒前的旧结论。
    """
    global _status_cache
    with _status_locks_guard:
        _status_cache = None


def _get_fresh_entry(fingerprint: str) -> Optional[_StatusCacheEntry]:
    """命中且未过期才返回；配置指纹对不上也当作没命中（宁可多探一次）。"""
    entry = _status_cache
    if entry is None or entry.fingerprint != fingerprint:
        return None
    if (time.monotonic() - entry.checked_at_mono) >= LLM_STATUS_CACHE_TTL:
        return None
    return entry


def read_cached_status(llm_base_url: str = "", llm_api_key: str = "",
                       llm_model: str = "",
                       ollama_base_url: str = "http://localhost:11434",
                       provider: str = "") -> Optional[Dict[str, Any]]:
    """**同步、只读**地取一份仍在 TTL 内的探测结论；没有就返回 None。

    ## 为什么需要它

    `LLMStatus.check_all` 是 async（要发真实网络请求），而
    `monitor.health()` 与 `chat.llm_status()` 都是**同步**的，
    拿不到事件循环。这里**不发任何请求** —— 只读前端 15 秒轮询
    `/api/llm/status` 已经把缓存热起来的那一份。

    ⇒ 没有新鲜缓存时返回 `None`，让调用方**如实说「未探测」**。

    ## 它要顶替的那条错误推理

    原来的判断是「客户端能不能构造出来」：

    ```python
    client, reason = build_llm_client()
    return {"available": client is not None, ...}
    ```

    而 `LLMClient(base_url=..., api_key=..., model=...)` 的构造
    **完全不碰网络** —— 端口是死的照样构造成功。
    实测（真机未装 ollama）：同一时刻三处自相矛盾

        /api/llm/status    → 无法连接: [Errno 61] Connection refused
        /api/chat/status   → available: true
        monitor.health()   → {"llm": {"ok": true}, "ollama": {"ok": false, "未安装"}}
                            ↑ 同一份 JSON 里自己打自己的脸

    ⇒ 「能构造」不是「能用」。凡是拿 `build_llm_client` 的结果当
    **可用性**结论的地方，都是这一族假绿灯。
    """
    target = _target_for_status(llm_base_url,llm_api_key,llm_model,provider)
    fingerprint = _status_fingerprint(llm_base_url,llm_api_key,ollama_base_url,provider)
    entry = _get_fresh_entry(fingerprint)
    if entry is None:
        if runtime_status(target)['evidence'] != 'generation':
            return None
        return _build_all_result({},llm_model,checked_at=None,cached=True,target=target)
    return _build_all_result(entry.probes,llm_model,checked_at=entry.checked_at,cached=True,target=target)


def _store_entry(fingerprint: str, probes: Dict[str, Any]) -> float:
    """写入快照（整体替换，天然有界），返回探测发生的墙钟时刻。"""
    global _status_cache
    checked_at = time.time()
    _status_cache = _StatusCacheEntry(
        fingerprint=fingerprint,
        probes=probes,
        checked_at=checked_at,
        checked_at_mono=time.monotonic(),
    )
    return checked_at


def _target_for_status(base, key, model, provider):
    if not provider:
        return LLMTarget('',model,base,key,'未标明当前配置通道，仅有目录诊断')
    return LLMTarget.from_settings({'provider':provider,'llm_base_url':base,'llm_api_key':key,
                                   'llm_model':model,'ollama_model':model})


def _build_all_result(probes: Dict[str, Any], llm_model: str, *,
                      checked_at: Optional[float], cached: bool, target=None) -> Dict[str, Any]:
    """目录与真实回复独立；active 不表示自动挑选一个碰巧可达的服务。"""
    from core.cli_agents import scan_installed_cli_agents

    target = target or _target_for_status('','',llm_model,'')
    directory = probes.get('ollama' if target.provider == 'ollama' else 'openai') or {}
    runtime = runtime_status(target,directory)
    return {'ollama':copy.deepcopy(probes.get('ollama') or {}),
        'openai':copy.deepcopy(probes.get('openai') or {}),
        'detected_cli_agents':scan_installed_cli_agents(),
        'active':target.provider if runtime['status'] == 'ok' else None,
        'configured_provider':target.provider,'model':llm_model,'runtime':runtime,
        'cached':cached,'age_seconds':round(max(0,time.time()-checked_at),3) if checked_at is not None else None,
        'checked_at':checked_at,'ttl_seconds':LLM_STATUS_CACHE_TTL}


class LLMStatus:
    """LLM 连接状态检测。"""

    @staticmethod
    async def check_ollama(base_url: str = "http://localhost:11434") -> Dict[str, Any]:
        """检查本地 Ollama 服务状态。

        Returns:
            {"status": "ok"|"error", "models": int, "model_names": [...], "message": str}
        """
        try:
            data = await _fetch_json(f"{base_url}/api/tags", timeout=5.0)
            if not isinstance(data,dict) or not isinstance(data.get('models'),list):
                raise ValueError('Ollama 模型目录响应结构错误')
            models = data['models']
            if any(not isinstance(m, dict) or not isinstance(m.get('name'), str) for m in models):
                raise ValueError('Ollama 模型目录记录结构错误')
            names = [m.get("name", "?") for m in models]
            return {
                "status": "ok",
                "models": len(models),
                "model_names": names,
                "message": f"模型目录可达（{len(models)} 个模型），未验证生成回复",
                "suggestion": None,
            }
        except urllib.error.URLError as e:
            return {
                "status": "error",
                "models": 0,
                "model_names": [],
                "message": f"无法连接：{_reason_text(e)}",
                "suggestion": "确保 Ollama 已启动（ollama serve）",
            }
        except Exception as e:
            # ⚠ 这里原来直接交 `str(e)`。实测（探针 mvs_probe_llm_health_msg.py）
            #   会漏出 `[Errno 104] Connection reset by peer` /
            #   `[Errno 13] Permission denied: '/Users/<家目录>/…'`，
            #   而且 `asyncio.TimeoutError` 的 `str(e)` 是**空串** ——
            #   上面 URLError 那支反而是人话，**紧挨着的这一支不是**。
            #   出口：`app/frontend/js/settings.js:935` 把 `d.message`
            #   直接渲成 `❌ …`，用户直接看得见。
            return {
                "status": "error",
                "models": 0,
                "model_names": [],
                "message": _friendly_check_error("ollama", e),
                "suggestion": "确保 Ollama 已安装并启动",
            }

    @staticmethod
    async def check_openai(api_key: str, base_url: str) -> Dict[str, Any]:
        """检查 OpenAI 兼容 API 连通性。

        Args:
            api_key: API key
            base_url: API base URL（如 https://api.openai.com/v1）
        """
        if not api_key:
            return {
                "status": "error",
                "message": "未配置 API Key",
                "suggestion": "在设置中填入 API Key",
            }
        if not base_url:
            return {
                "status": "error",
                "message": "未配置 Base URL",
                "suggestion": "在设置中填入 API 地址",
            }

        try:
            # 和 skills/router.LLMClient 保持一致：Bearer 与 X-Api-Key 一起发。
            # 实测 MiniMax 的 anthropic 端点只认后者，只发 Bearer 会被 401 拒掉
            # （"login fail: Please carry the API secret key in the X-Api-Key field"）。
            headers = {"Authorization": f"Bearer {api_key}", "X-Api-Key": api_key}
            data = await _fetch_json(f"{base_url.rstrip('/')}/models", headers=headers, timeout=5.0)
            if not isinstance(data,dict) or not isinstance(data.get('data'),list):
                raise ValueError('模型目录响应结构错误')
            models = data['data']
            if any(not isinstance(m,dict) or not isinstance(m.get('id'),str) for m in models):
                raise ValueError('模型目录记录结构错误')
            return {
                "status": "ok",
                "models": len(models),
                "model_names": [m.get("id", "?") for m in models[:20]],
                "message": f"模型目录可达（{len(models)} 个模型），未验证生成回复",
                "suggestion": None,
            }
        except urllib.error.HTTPError as e:
            # 按状态码分清「谁的错」。原来的写法是一律归到
            # 「请检查 API 地址和 Key」—— 这对 429 是**错的**：
            # 地址写错是 404，Key 写错是 401/403，429 明确是配额/速率限制。
            # 把 429 说成「地址或 Key 配错」会把人引到完全错误的方向去改配置。
            if e.code == 429:
                return {
                    "status": "error",
                    "message": "触发速率/配额限制 (429)",
                    "suggestion": (
                        "服务商在限流，不是地址或 Key 配错了。可执行的下一步："
                        "(1) 等 1~2 分钟再重试；"
                        "(2) 换一个有剩余额度的 Key；"
                        "(3) 换成更便宜的模型降消耗；"
                        "(4) 减少并发/批量请求。"
                        "若频繁出现，先确认是不是有别的程序在用同一个 Key。"
                    ),
                    "http_status": 429,
                }
            if e.code in (401, 403):
                return {
                    "status": "error",
                    "message": f"认证失败 ({e.code})",
                    "suggestion": (
                        "地址能通，但 Key 不被接受 —— 检查 API Key 是否正确、"
                        "是否已过期、是否还有剩余额度"
                    ),
                    "http_status": e.code,
                }
            if e.code == 404:
                return {
                    "status": "error",
                    "message": "地址不存在 (404)",
                    "suggestion": (
                        "Base URL 路径段可能不对；OpenAI 兼容端点通常形如 "
                        "https://host/v1（少了 /v1 就会 404）"
                    ),
                    "http_status": 404,
                }
            if e.code >= 500:
                # 服务端自己挂了，不是限流，方向完全不同：等一会儿再试即可
                return {
                    "status": "error",
                    "message": f"服务端错误 ({e.code})",
                    "suggestion": (
                        "服务商侧故障（不是限流，也不是本机配置问题），"
                        "稍后重试；持续出现可查该服务商的状态页"
                    ),
                    "http_status": e.code,
                }
            return {
                "status": "error",
                "message": f"HTTP {e.code}",
                "suggestion": f"服务商返回了非预期的 HTTP {e.code}，可稍后重试",
                "http_status": e.code,
            }
        except Exception as e:
            return {
                "status": "error",
                "message": _friendly_check_error("llm", e),
                "suggestion": "请检查网络连接和 API 地址",
            }

    @staticmethod
    async def test_connection(provider: str, base_url: str, api_key: str,
                              model: str = "") -> Dict[str, Any]:
        """手动查询当前填写的模型目录；不尝试聊天不会使用的替代路径。"""
        from core.cli_agents import is_cli_agent_provider, probe_agent

        target = _target_for_status(base_url, api_key, model, provider or 'ollama')
        if is_cli_agent_provider(target.provider):
            result = await asyncio.to_thread(probe_agent, target.provider)
            result.update(provider=target.provider, probed_url=result.get('binary', ''))
            return result
        base = target.base_url
        if target.provider == 'ollama':
            root = base.removesuffix('/v1')
            result = await LLMStatus.check_ollama(root)
            path = root + '/api/tags'
        elif target.provider == 'anthropic':
            result = await LLMStatus.check_anthropic(api_key, base)
            path = base + '/v1/models'
        else:
            result = await LLMStatus.check_openai(target.api_key, base)
            path = base + '/models'
        result.update(provider=target.provider, probed_url=path if base else '')
        return result

    @staticmethod
    async def probe_chat_path(provider: str, base_url: str, api_key: str,
                              model: str) -> Dict[str, Any]:
        """仅用户点击测试时发一个短请求。HTTP 200 还须有协议内的有效正文。"""
        from core.cli_agents import is_cli_agent_provider

        target = _target_for_status(base_url, api_key, model, provider or 'ollama')
        if target.reason:
            return {'status': 'skip', 'message': target.reason, 'url': ''}
        if is_cli_agent_provider(target.provider):
            from app.backend.llm_runtime import record_client_result

            client, err = target.build_client()
            if client is None:
                return {'status': 'error', 'protocol': 'cli', 'url': target.base_url, 'message': err or '无法构造 CLI Agent'}

            def _cli_ping():
                out = client.chat_full('', 'Reply with ONLY OK', max_tokens=32)
                return bool(str(out.get('text') or '').strip())

            try:
                valid = await asyncio.to_thread(_cli_ping)
                record_client_result(client, valid, 'empty_reply')
                return {
                    'status': 'ok' if valid else 'error',
                    'protocol': 'cli',
                    'url': client.binary,
                    'message': f'收到 {client.model} 测试回复，本机 CLI Agent 可用' if valid else '本地 CLI Agent 返回空内容',
                }
            except Exception as exc:
                record_client_result(client, False)
                return {
                    'status': 'error',
                    'protocol': 'cli',
                    'url': client.binary,
                    'message': f'本地 CLI Agent 测试失败：{exc}'[:220],
                }
        protocol = 'anthropic' if target.provider == 'anthropic' else 'openai'
        url = target.base_url + ('/v1/messages' if protocol == 'anthropic' else '/chat/completions')
        payload = {'model': target.model, 'max_tokens': 1,
                   'messages': [{'role': 'user', 'content': 'ping'}]}
        if target.provider in ('ollama','llama_cpp'):
            from skills.router import _reasoning_fields
            payload.update(_reasoning_fields(target.provider,False,None))
        headers = {'Content-Type': 'application/json'}
        if protocol == 'anthropic':
            headers.update({'x-api-key': target.api_key, 'anthropic-version': ANTHROPIC_VERSION})
        else:
            headers.update({'Authorization': 'Bearer '+target.api_key, 'X-Api-Key': target.api_key})

        def request():
            req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method='POST')
            with _PROBE_OPENER.open(req, timeout=8.0) as resp:
                body = resp.read(1048577)
            if len(body) > 1048576:
                raise ValueError('测试响应过大')
            data = json.loads(body.decode('utf-8'))
            if protocol == 'anthropic':
                text = ''.join(block.get('text', '') for block in data.get('content', [])
                               if isinstance(block, dict) and block.get('type') == 'text')
            else:
                text = data['choices'][0]['message']['content']
            return isinstance(text, str) and bool(text.strip())

        from app.backend.llm_runtime import record_client_result
        client, _ = target.build_client()
        try:
            valid = await asyncio.get_running_loop().run_in_executor(None, request)
            record_client_result(client, valid, 'empty_reply')
            return {'status': 'ok' if valid else 'error', 'protocol': protocol, 'url': url,
                    'message': '收到短测试回复；尚未验证科研回答的正确性' if valid else '测试返回空正文，生成未通过'}
        except urllib.error.HTTPError as exc:
            record_client_result(client, False)
            return {'status': 'auth' if exc.code in (401, 403) else 'error',
                    'message': f'生成测试失败（HTTP {exc.code}）', 'url': url,
                    'http_status': exc.code, 'protocol': protocol, 'tried': [url]}
        except Exception as exc:
            record_client_result(client, False)
            return {'status': 'error', 'message': f'未收到有效测试回复（{type(exc).__name__}）',
                    'url': url, 'protocol': protocol, 'tried': [url]}

    @staticmethod
    async def check_all(
        llm_base_url: str = "",
        llm_api_key: str = "",
        llm_model: str = "",
        ollama_base_url: str = "http://localhost:11434",
        use_cache: bool = True,
        provider: str = "",
    ) -> Dict[str, Any]:
        """检查所有 LLM 通道，返回汇总状态。

        Args:
            use_cache: False 时跳过缓存直接真探。/api/llm/test 这类
                「用户刚点了按钮、就是要知道现在通不通」的路径必须走
                use_cache=False —— 给缓存结果等于骗人。

        Returns:
            {
                "ollama": {...},
                "openai": {...},
                "active": "ollama"|"openai"|None,
                "model": str,
                "cached": bool,        # 这次是复用缓存还是真探的
                "age_seconds": float,  # 探测距今多久
                "checked_at": float,   # 探测发生的墙钟时刻
                "ttl_seconds": float,
            }
        """
        provider = str(provider or '').strip().lower()
        target = _target_for_status(llm_base_url,llm_api_key,llm_model,provider)
        if not use_cache:
            probes = await LLMStatus._probe_all(llm_base_url, llm_api_key,
                                            ollama_base_url, provider)
            return _build_all_result(probes, llm_model,
                                     checked_at=time.time(), cached=False,target=target)

        fingerprint = _status_fingerprint(llm_base_url, llm_api_key, ollama_base_url, provider)

        # 快路径：不加锁直接读。并发同刻最多让一个请求白跑一次探测
        # （下面持锁后的双检会把结果并回缓存），换来的是常态零锁开销。
        entry = _get_fresh_entry(fingerprint)
        if entry is not None:
            return _build_all_result(entry.probes, llm_model,
                                     checked_at=entry.checked_at, cached=True,target=target)

        # 慢路径：串行化探测，保证并发请求只发一次外网请求。
        #
        # 选 asyncio.Lock 而不是 threading.Lock：探测本身是同步阻塞的
        # urllib，被 run_in_executor 丢到线程池里跑。若在协程里直接
        # threading.Lock.acquire()，会把整个事件循环卡住；若把 acquire
        # 也丢进 executor，则等锁的请求会占满线程池，死等探测用的两个
        # 线程 —— 这是拿固定线程池做互斥时的经典死锁。asyncio.Lock 在
        # await 边界上让出控制权，既不阻塞事件循环也不吃线程。
        #
        # 代价是**必须持锁跨过整个网络 IO**，没有更细的粒度可选：
        # 探测结果只在拿到之后才知道，放开锁再探测就失去了意义
        # （两个请求都会真发一次外网，缓存也就没起到限流保护作用）。
        # 等待者是 StatusBar 级别的并发量（每 15 秒一个），
        # 单次探测有 5s 超时兜底，锁不会长期被占。
        async with _status_lock():
            # 双检：等锁的这段时间里，前一个请求可能刚探完并写好了缓存
            entry = _get_fresh_entry(fingerprint)
            if entry is not None:
                return _build_all_result(entry.probes, llm_model,
                                         checked_at=entry.checked_at, cached=True,target=target)
            probes = await LLMStatus._probe_all(llm_base_url, llm_api_key,
                                            ollama_base_url, provider)
            checked_at = _store_entry(fingerprint, probes)
            return _build_all_result(probes, llm_model,
                                     checked_at=checked_at, cached=False,target=target)

    @staticmethod
    async def _probe_all(llm_base_url: str, llm_api_key: str,
                         ollama_base_url: str, provider: str = "") -> Dict[str, Any]:
        """自动只读目录，不自动生成；只探当前配置通道。"""
        from core.cli_agents import is_cli_agent_provider, probe_agent

        skipped = {'status':'not_selected','message':'未选择该通道，未探测','suggestion':None}
        provider = (provider or '').strip().lower()
        if is_cli_agent_provider(provider):
            info = await asyncio.to_thread(probe_agent, provider)
            return {'ollama': skipped, 'openai': info, 'cli': info}
        if provider == 'ollama':
            base = normalize_base_url('ollama',llm_base_url).removesuffix('/v1')
            return {'ollama':await LLMStatus.check_ollama(base),'openai':skipped}
        if provider:
            remote = await (LLMStatus.check_anthropic(llm_api_key,llm_base_url) if provider == 'anthropic'
                            else LLMStatus.check_openai(llm_api_key or ('llama_cpp' if provider=='llama_cpp' else ''),normalize_base_url(provider,llm_base_url)))
            return {'ollama':skipped,'openai':remote}
        # 没声明配置的旧目录诊断：只列观察，不推断 active 或生成能力。
        local,remote = await asyncio.gather(LLMStatus.check_ollama(ollama_base_url),
                                           LLMStatus.check_openai(llm_api_key,llm_base_url))
        return {'ollama':local,'openai':remote}

    @staticmethod
    async def check_anthropic(api_key: str, base_url: str) -> Dict[str, Any]:
        """Anthropic 官方目录 GET /v1/models；400 不是鉴权或推理成功证据。"""
        if not api_key or not base_url:
            return {'status':'error','message':'未配置 API Key 或 Base URL','suggestion':'补齐当前通道配置'}
        base = normalize_base_url('anthropic',base_url)
        try:
            data = await _fetch_json(base+'/v1/models',headers={'x-api-key':api_key,'anthropic-version':ANTHROPIC_VERSION},timeout=5)
            if not isinstance(data,dict) or not isinstance(data.get('data'),list):
                raise ValueError('模型目录响应结构错误')
            models = data['data']
            if any(not isinstance(m,dict) or not isinstance(m.get('id'),str) for m in models):
                raise ValueError('模型目录记录结构错误')
            return {'status':'ok','models':len(models),'model_names':[m['id'] for m in models[:20]],
                    'message':'模型目录可达，未生成测试消息','suggestion':None}
        except urllib.error.HTTPError as exc:
            message = ('认证失败' if exc.code in (401, 403) else '触发速率/配额限制' if exc.code == 429
                       else '模型目录查询失败')
            return {'status': 'error', 'http_status': exc.code,
                    'message': f'{message}（HTTP {exc.code}），生成尚未验证',
                    'suggestion': '兼容网关可能未提供目录接口，可手动测试当前模型'}
        except Exception as exc:
            return {'status':'error','message':f'模型目录无法确认（{type(exc).__name__}），生成能力未知',
                    'suggestion':'检查当前通道或发起实际对话'}


# ── FastAPI 路由注册 ──

def register_llm_routes(app, state_getter=None):
    """注册 LLM 状态路由（由 server.py 调用）。

    Args:
        app: FastAPI 实例
        state_getter: 可选，返回 settings dict 的函数
    """
    if state_getter is None:
        def state_getter():
            return {}

    @app.get("/api/llm/status")
    async def llm_status(refresh: bool = False):
        """检查 LLM 连接状态（读**已保存**的配置）。

        这个端点被前端 15 秒级轮询，而它会真的跨网请求服务商的 /models。
        探测结果走 90 秒 TTL 缓存（见 LLM_STATUS_CACHE_TTL），成功和失败
        都缓存 —— 否则画一个状态栏就等于每分钟 8 次真实外部调用。
        响应里带 cached / age_seconds / checked_at，如实说明这份结论有多旧。

        传 ``?refresh=1`` 可强制跳过缓存重探；要测生成请用 /api/llm/test。
        """
        settings = state_getter() or {}
        target = LLMTarget.from_settings(settings)
        return await LLMStatus.check_all(
            llm_base_url=settings.get("llm_base_url", ""),
            llm_api_key=settings.get("llm_api_key", ""),
            llm_model=target.model,
            use_cache=not refresh,
            # 目录探测协议与聊天的配置来源一致。
            provider=target.provider,
        )

    @app.post("/api/llm/test")
    async def llm_test(body: dict):
        """用**传入的**配置测连通性（不读已保存的设置）。

        为什么需要这个端点：用户是在设置面板的**表单里**填 Base URL / API Key，
        还没点「保存」。而 /api/llm/status 只读已保存配置，于是「填完却测不了」——
        用户看到的是一条毫不相干的旧配置探测结果（比如「ollama 不可用」），
        完全对应不上自己刚填的东西。

        这里把表单当前值原样接过来测，并回传**实际探测的 URL**与原始错误，
        让「为什么测不通」能一眼看懂，而不是只给一个笼统的失败。

        body: {provider, base_url, api_key, model}
        """
        body = body or {}
        provider = str(body.get("provider") or "").strip().lower()
        base_url = str(body.get("base_url") or "").strip()
        api_key = str(body.get("api_key") or "").strip()
        model = str(body.get("model") or "").strip()

        # 前端在「Key 框留空 = 沿用已保存的」时传这个哨兵值：
        # 浏览器的 password 框拿不到已存的明文（这是对的，本来就不该回显），
        # 所以让后端去读已保存的那份。不能用空串去测 —— 那样必然 401，
        # 用户会以为是自己 Key 配错了。
        from core.cli_agents import is_cli_agent_provider

        if api_key == "__SAVED__" and not is_cli_agent_provider(provider):
            saved = state_getter() or {}
            if (provider != saved.get("provider")
                    or base_url.rstrip("/") != str(saved.get("llm_base_url") or "").strip().rstrip("/")):
                return {
                    "provider": provider, "status": "error",
                    "message": "服务地址或来源已改变，需要填写该服务的 API Key",
                    "suggestion": "已保存的密钥只用于原来的服务地址",
                    "probed_url": "",
                }
            api_key = str(saved.get("llm_api_key") or "").strip()
            if not api_key:
                return {
                    "provider": provider, "status": "error",
                    "message": "本机还没有保存过 API Key",
                    "suggestion": "填写该服务的 API Key 后重试连接。",
                    "probed_url": "",
                }

        result = await LLMStatus.test_connection(
            provider=provider, base_url=base_url, api_key=api_key, model=model,
        )

        # 这条路径**不读**状态缓存（test_connection 走自己的实时探测，
        # 不经过 check_all），所以点「测试连接」拿到的永远是现在的情况。
        # 这里顺手把缓存清掉：用户刚拿到一份实时结论，状态栏就不该继续
        # 显示最多 90 秒前的旧探法。下一次轮询会重探一次，属用户主动行为。
        invalidate_llm_status_cache()

        # 目录接口缺失不阻断手动生成测试；自动轮询始终只有 GET。
        result["chat_path"] = await LLMStatus.probe_chat_path(
            provider=provider, base_url=base_url, api_key=api_key, model=model,
        )
        return result
