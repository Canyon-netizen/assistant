"""Skill router — 用 LLM 自动选 skill + 抽参数 + 执行。

架构：
    user_query
       ↓
    router.route()
       ↓
    describe_for_llm() → LLM → JSON {selected_skill, params}
       ↓
    reg.call(skill, **params) → result
       ↓
    {selected_skill, params, result}

LLM client 抽象成可插拔：用户配置 LLM_BASE_URL + LLM_API_KEY + LLM_MODEL 即可。
两套协议，两个客户端，对外接口一致（`chat(system, user, temperature) -> str`）：
- `LLMClient`     —— OpenAI 兼容协议：`{base}/chat/completions`（OpenAI / Ollama / 各类第三方）
- `AnthropicClient` —— Anthropic 原生协议：`{base}/v1/messages` + `x-api-key`（Claude / MiniMax 的 /anthropic 端点）
选错协议的表现是 404 而不是报错提示（网关只认自己那套路径），
所以两边都把 HTTP 状态码和服务端原文带出来，见 `_friendly_llm_error`。

Usage:
    from skills.router import SkillRouter
    router = SkillRouter()
    out = router.route("搜索关于 transformer 的最新论文")
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit
import logging
logger = logging.getLogger(__name__)

# 让 router.py 能 import skills 包
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skills.registry import SkillRegistry, SkillDef  # noqa: E402


ROUTER_SYSTEM_PROMPT = """你是科研助手的 Skill 路由器。根据用户的请求，从可用 skills 中选最合适的 1 个并抽取参数。

可用 skills：

{skills_description}

用户请求："{user_query}"

只输出 JSON（不要任何其他文字、Markdown 代码块、解释）：
{{
  "selected_skill": "<skill_name 或 null（如果不匹配任何 skill）>",
  "confidence": <0-1 之间的小数>,
  "reasoning": "<一句话理由>",
  "params": {{ ... }}
}}

- selected_skill 必须是上面列出的 skill 之一（snake_case），不能编造
- 如果用户请求与所有 skill 都不相关，selected_skill = null
- params 是 selected_skill 的 input_schema 字段，缺失字段省略
- confidence < 0.5 表示不确定"""


# ────────────────────────── LLM Client ──────────────────────────


# Anthropic 原生协议固定用这个版本号；不发会被服务端拒。
ANTHROPIC_VERSION = "2023-06-01"


def _http_error_detail(exc: Exception) -> str:
    """把 HTTPError 的服务端原始正文取出来（截断，别把整页 HTML 灌进日志）。"""
    try:
        return (exc.read() or b"").decode("utf-8", errors="replace")[:300].strip()
    except Exception:
        return ""


def _friendly_llm_error(exc: Exception, url: str, protocol: str, *, detail=None) -> RuntimeError:
    """把 urllib 的 HTTPError 翻成一条「人话 + 原文」的 RuntimeError。

    用户被 404 坑过：只说"端点不存在"等于让他猜。这里保证三件事都在消息里：
      1. 状态码（401/403/404/5xx 各有各的排查方向）
      2. 实际打到的 URL（路径层级对不对一眼可见）
      3. 服务端返回的原始正文（很多网关的报错比状态码信息量大得多）
    """
    code = getattr(exc, "code", None)
    if detail is None:
        detail = _http_error_detail(exc)
    if code in (401, 403):
        hint = "鉴权被拒 —— 地址能通，但 API Key 不对 / 没权限 / 没额度"
    elif code == 404:
        hint = (f"端点不存在 —— {protocol} 的路径是 {url}；"
                f"检查 Base URL 填的层级（别自己加协议路径）")
    elif code == 429:
        hint = "触发限流（429）—— 稍后再试或检查额度"
    elif isinstance(code, int) and 500 <= code < 600:
        hint = "服务端错误（5xx）—— 服务端的问题，检查模型名/稍后重试"
    else:
        hint = f"服务端返回 HTTP {code}"
    msg = f"HTTP {code} @ {url} —— {hint}"
    if detail:
        msg += f"\n服务端原文：{detail}"
    return RuntimeError(msg)


# ───────────────────────── 深度思考（thinking） ─────────────────────────
#
# 为什么要单独抽一层：**三条协议的思考内容长得完全不一样**，
# 早先前端只认行内 `<think>` 标签，于是 Anthropic 协议下
# （思考是独立的 content block）思考内容被整段丢弃，UI 上什么都不显示。
#
#   Anthropic 原生 : content[] 里 type=="thinking" 的块，字段是 .thinking
#   OpenAI 兼容    : message.reasoning_content（字符串）
#                    或 message.reasoning_details[]（type=="thinking" 的 .text）
#                    或没开 reasoning_split 时行内 `<think>…</think>`
#   Ollama         : message.thinking
#
# 统一成「(正文, 思考)」返回给上层。

_THINK_TAG_RE = None


def _strip_inline_think(text: str) -> Tuple[str, str]:
    """把行内 `<think>…</think>` 摘出来。返回 (正文, 思考)。

    没有标签时原样返回。标签不闭合（模型被截断）时按「到结尾」兜底，
    否则剩下的半截标签会以字面量漏进正文。
    """
    global _THINK_TAG_RE
    if not text or "<think>" not in text and "</think>" not in text:
        return text or "", ""
    if _THINK_TAG_RE is None:
        import re as _re
        _THINK_TAG_RE = _re.compile(r"<think>(.*?)</think>", _re.DOTALL)
    chunks: List[str] = []
    out = _THINK_TAG_RE.sub(lambda m: (chunks.append(m.group(1)) or ""), text)
    if "<think>" in out or "</think>" in out:
        idx = out.find("<think>")
        if idx >= 0:
            # 不闭合：按开标签切到结尾，那一段算思考
            tail = out[idx + len("<think>"):]
            if "</think>" in tail:
                tail = tail.split("</think>", 1)[0]
            chunks.append(tail)
            out = out[:idx]
        else:
            # ⚠ 2026-10-03 修：这里原来只有 `out = out[:idx] if idx >= 0 else ""`。
            #   只有孤立 `</think>`（模型输出不规范）时 `idx = -1`，
            #   于是**整段回答被清成空字符串** —— 用户看到的是「模型什么都没说」，
            #   而模型明明答了。标签是控制符不是内容：摘掉它，正文必须留下。
            out = out.replace("</think>", "")
    return out.strip(), "\n\n".join(c.strip() for c in chunks if c.strip()).strip()


def _extract_reasoning(message: Dict[str, Any]) -> str:
    """从 OpenAI 兼容协议的单条 message 里抽思考内容（各种形态都兜住）。"""
    if not isinstance(message, dict):
        return ""
    parts: List[str] = []
    rc = message.get("reasoning_content")
    if isinstance(rc, str) and rc.strip():
        parts.append(rc.strip())
    details = message.get("reasoning_details")
    if isinstance(details, list):
        for d in details:
            if isinstance(d, dict) and d.get("type") == "thinking" and d.get("text"):
                parts.append(str(d["text"]).strip())
    th = message.get("thinking")
    if isinstance(th, str) and th.strip():
        parts.append(th.strip())
    # 去重（reasoning_content 和 reasoning_details 常常是同一份）
    seen: List[str] = []
    for p in parts:
        if p and p not in seen:
            seen.append(p)
    return "\n\n".join(seen)


def split_thinking(text: str) -> Tuple[str, str]:
    """从「可能混着行内 think 标签」的文本里拆出 (正文, 思考)。"""
    return _strip_inline_think(text or "")


class _ThinkStripper:
    """**边收边**把行内 `<think>` 摘出来 —— 流式专用。

    为什么不能沿用 `split_thinking`：那是事后对整段文本做的，
    而流式必须「收到多少剥多少」。直接透传的后果实测过：
    用户的聊天气泡里直接出现

        The user wants me to explain Retrieval-Augmented Generation...

    —— 那比「假流式」难看得多，等于把模型的内心戏糊在答案上面。

    ## 为什么必须留尾巴

    标签**会被切断在两个分片之间**（这一片结尾是 `<thi`，下一片开头是
    `nk>`）。所以每片末尾都要留 `len(标签)-1` 个字符不处理，等下一片补齐。
    少留 ⇒ 标签漏进正文；多留 ⇒ 正文卡着不出来。

    `feed()` 返回 `(正文增量, 思考增量)`；`flush()` 收尾把残留的
    缓冲按当前状态结算（模型被 max_tokens 截断时 `</think>` 可能根本没来）。
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False
        self._emitted_think = False

    def _open_think(self, out: List[str], think: List[str]) -> None:
        """进入一段思考。段与段之间补 `\\n\\n` —— 阻塞路径用的是同一个分隔符
        （`"\\n\\n".join(...)`），两条路不一致会让「同一个问题、流式和阻塞
        看到的思考排版不同」这种没法解释的差异。"""
        if self._emitted_think:
            think.append("\n\n")
        self._emitted_think = True
        self._in_think = True

    @staticmethod
    def _holdback(buf: str, tags) -> int:
        """末尾有多少字符**可能是半个标签**，必须扣住不发。

        ## 为什么不能无脑扣固定长度

        第一版是 `keep = len(标签) - 1` 无条件扣 7 个字符，后果实测到：
        逐字流式变成「最后 7 个字憋到结束才一起出来」——
        `['你','好','，世界']` 变成 `['你好，世界']`。扣尾是必需的
        （标签会被切断在两片之间），但只该扣**真的是半个标签**的那几个。

        ⇒ 改成：只扣那些「是某个标签的真前缀」的后缀。
        `'，世界'` 不是任何标签的前缀 ⇒ 一个都不用扣。
        """
        maxk = max(len(t) for t in tags) - 1
        for k in range(min(maxk, len(buf)), 0, -1):
            tail = buf[-k:]
            if any(t.startswith(tail) for t in tags):
                return k
        return 0

    def feed(self, chunk: str) -> Tuple[str, str]:
        if not chunk:
            return "", ""
        self._buf += chunk
        out: List[str] = []
        think: List[str] = []

        while True:
            if self._in_think:
                i = self._buf.find(self._CLOSE)
                if i < 0:
                    keep = self._holdback(self._buf, (self._CLOSE,))
                    if len(self._buf) > keep:
                        # ⚠ `buf[:-keep]` 在 keep==0 时等于 `buf[:0]` —— **空串**
                        #   （Python 里 -0 就是 0），那会把整段内容吃掉。
                        #   实测症状：逐字喂 `<think>abc</think>正文` 得到 ('', '')。
                        #   所以 keep==0 必须单独走「整段都发」这条路。
                        cut = len(self._buf) if keep == 0 else -keep
                        think.append(self._buf[:cut])
                        self._buf = self._buf[cut:]
                    break
                think.append(self._buf[:i])
                self._buf = self._buf[i + len(self._CLOSE):]
                self._in_think = False
                continue

            i_open = self._buf.find(self._OPEN)
            i_close = self._buf.find(self._CLOSE)
            if i_open < 0 and i_close < 0:
                keep = self._holdback(self._buf, (self._OPEN, self._CLOSE))
                if len(self._buf) > keep:
                    cut = len(self._buf) if keep == 0 else -keep  # 见上面的 -0 陷阱
                    out.append(self._buf[:cut])
                    self._buf = self._buf[cut:]
                break
            if i_open < 0:
                # 孤立的闭合标签（模型输出不规范，例如开头就是 `</think>`）。
                # 它是**控制符不是内容** ⇒ 摘掉它，但**绝不能连正文一起丢**。
                # ⚠ 阻塞路径 `_strip_inline_think` 这里原来写的是
                #   `out = out[:idx] if idx >= 0 else ""`
                #   idx=-1 时整段回答变成空字符串 —— 那是数据丢失。
                out.append(self._buf[:i_close])
                self._buf = self._buf[i_close + len(self._CLOSE):]
                continue
            if 0 <= i_close < i_open:
                out.append(self._buf[:i_close])
                self._buf = self._buf[i_close + len(self._CLOSE):]
                continue
            if i_open > 0:
                out.append(self._buf[:i_open])
            self._buf = self._buf[i_open + len(self._OPEN):]
            self._open_think(out, think)

        return "".join(out), "".join(think)

    def flush(self) -> Tuple[str, str]:
        """收尾：残留缓冲按当前状态结算。

        收在思考里 ⇒ 那是模型被截断、闭合标签没来，**算思考不算正文**
        （放正文里用户会看到半句内心戏）。
        """
        left = self._buf
        self._buf = ""
        if not left:
            return "", ""
        if self._in_think:
            # ⚠ 这里**不能再加分隔符**：段间分隔是在 `_open_think` 进入新块时
            #   加的，而残留属于**当前这一块**的尾巴。
            #   多加一次的后果实测过：`<think>只有开标签没闭合` 会被切成
            #   `只\n\n有开标签没闭合` —— 一段连续的思考中间凭空多个空行。
            return "", left
        return left, ""


# ────────── 桌面 app 注入点 ──────────
#
# 2026-10-01 实测出来的坑：桌面 app 从不设 LLM_BASE_URL / LLM_API_KEY /
# LLM_MODEL 这三个环境变量（用户是在设置界面里配的，存在 app 自己的配置里）。
# 于是 skills 里任何 `LLMClient()` 无参构造都会落到硬编码默认值
# —— https://api.openai.com/v1 + gpt-4o-mini + key="ollama"。
#
# 后果不是报错，是**30 秒超时**：paper_review 那一层在真机上稳定报
# `URLError: <urlopen error timed out>`，审稿人视角的 review 100% 拿不到，
# 模板的 structured_review 步骤对所有 app 用户永远是 skipped。
#
# skills 刻意不依赖 app.*（见 set_rewrite_hook 的同款约定），所以由 app 侧
# 在启动时把**真实配置注入进来**，而不是在这里反向 import。
_CLIENT_FACTORY: Optional[Callable[[], Any]] = None
_PARAMS_PROVIDER: Optional[Callable[[], Dict[str, str]]] = None


def set_default_client_factory(fn: Optional[Callable[[], Any]]) -> None:
    """注入「当前该用哪个 LLM 客户端」。由 app 侧在启动时调用。

    返回的对象只需有 `.chat(system, user, temperature=...)`——
    LLMClient 与 AnthropicClient 签名一致（AnthropicClient 自己的 docstring
    写着「接口与 LLMClient 一致（可互换）」），所以协议由 app 侧决定，
    skill 不需要知道自己连的是 OpenAI 兼容端点还是 Anthropic 原生端点。
    """
    global _CLIENT_FACTORY
    _CLIENT_FACTORY = fn


def set_llm_params_provider(fn: Optional[Callable[[], Dict[str, str]]]) -> None:
    """注入 base_url / api_key / model，供 `LLMClient()` 无参构造兜底。

    拿不到就别返回 —— 走原来的环境变量/硬编码路径。
    **注意**：Anthropic 原生协议不能走这里（路径和认证头都不一样），
    app 侧应当在 provider=="anthropic" 时返回空 dict。
    """
    global _PARAMS_PROVIDER
    _PARAMS_PROVIDER = fn


def get_default_client() -> Any:
    """拿当前该用的 LLM 客户端：有注入的用注入的，否则退回 LLMClient()。"""
    from core.model_context import scoped_client
    if _CLIENT_FACTORY is not None:
        try:
            c = _CLIENT_FACTORY()
            if c is not None:
                return scoped_client(c)
        except Exception as _exc:
            # 注入方自己坏了不能让 skill 整体崩，退回旧路径
            logger.debug("Ignored error in %s: %s", __name__, _exc)
    return scoped_client(LLMClient())


def _injected_params() -> Dict[str, str]:
    if _PARAMS_PROVIDER is None:
        return {}
    try:
        d = _PARAMS_PROVIDER() or {}
    except Exception:
        return {}
    # 一律 strip()：设置里留空可能存成 "   "，那不等于配了。
    # 与 skills/network/web_search.py 里的凭据处理是同一个坑 —— 当天修过一次。
    out = {}
    for k, v in d.items():
        sv = str(v or "").strip()
        if sv:
            out[k] = sv
    return out



def _reasoning_fields(provider,thinking,effort,reasoning_budget_tokens=None,max_tokens=None):
    """只按明确配置的协议发控制；不从URL/模型名猜后端。"""
    if provider=='llama_cpp':
        out={}
        if type(thinking) is bool:out['chat_template_kwargs']={'enable_thinking':thinking}
        if effort and thinking is not False and effort!='default' and not (thinking is True and effort=='none'):out['reasoning_effort']=effort
        if thinking is True and reasoning_budget_tokens is not None:
            from core.reasoning_budget import validate_budget
            out['reasoning_budget_tokens']=validate_budget(reasoning_budget_tokens,max_tokens,require_total=True)
        return out
    if provider=='ollama':
        if thinking is False:return {'reasoning_effort':'none'}
        if thinking is True:return {'reasoning_effort':effort if effort and effort not in ('default','none') else 'high'}
        return {'reasoning_effort':effort} if effort else {}
    out={}
    if thinking is not None:out['thinking']={'type':'adaptive' if thinking else 'disabled'}
    if effort:out['reasoning_effort']=effort
    return out

class ToolCallingUnavailable(RuntimeError):
    """端点明确拒绝工具协议，尚未产生模型增量。"""


def _stream_options_rejected(status: int, detail: str) -> bool:
    return status in (400, 422) and "stream_options" in detail


def _tool_fields_rejected(detail: str) -> bool:
    return bool(re.search(r"\b(tools?|tool_choice|function[_ ]calling)\b", detail, re.I)
                and re.search(r"not support|unsupported|unknown|unrecognized|not (?:allowed|enabled)|"
                              r"unexpected|extra inputs|不支持", detail, re.I))


def _tool_stream_frames(url, payload, headers, timeout, protocol, control, *,
                        system_fallback=None) -> Iterator[Dict[str, Any]]:
    """读取 SSE 或端点忽略 stream 后返回的单次 JSON 响应。"""
    import urllib.error
    import urllib.request

    while True:
        if control is not None:
            control.check()
        try:
            response = urllib.request.urlopen(
                urllib.request.Request(
                    url, data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Accept": "text/event-stream", **headers},
                ),
                timeout=timeout,
            )
            break
        except urllib.error.HTTPError as exc:
            with exc:
                detail = _http_error_detail(exc)
            if "stream_options" in payload and _stream_options_rejected(exc.code, detail):
                payload.pop("stream_options")
                continue
            if exc.code in (400, 422, 501) and _tool_fields_rejected(detail):
                raise ToolCallingUnavailable(f"{protocol} 端点不支持原生工具调用（HTTP {exc.code}）") from exc
            if exc.code == 400 and system_fallback is not None:
                payload["system"], system_fallback = system_fallback, None
                continue
            raise _friendly_llm_error(exc, url, protocol, detail=detail) from exc

    try:
        if control is not None:
            control.bind_response(response)
            control.check()
        for raw in response:
            if control is not None:
                control.check()
            line = raw.strip()
            if line.startswith(b"data:"):
                data = line[5:].strip()
                if data == b"[DONE]":
                    yield {"type": "[DONE]"}
                    return
                if not data:
                    continue
                frame = json.loads(data)
            elif line.startswith(b"{"):
                frame = json.loads(raw + response.read())
            else:
                continue
            if not isinstance(frame, dict):
                raise RuntimeError(f"{protocol} 返回了无效的流式帧")
            if frame.get("type") == "error" or frame.get("error"):
                detail = str(frame.get("error") or "")[:400]
                if _tool_fields_rejected(detail):
                    raise ToolCallingUnavailable(f"{protocol} 端点不支持原生工具调用")
                raise RuntimeError(f"{protocol} 工具流出错：{detail}")
            yield frame
        if control is not None:
            control.check()
    except Exception:
        if control is not None:
            control.check()
        raise
    finally:
        if control is not None:
            control.unbind_response()
        try:
            response.close()
        except OSError:
            pass


def _tool_call(call_id: str, name: str, raw: str) -> Dict[str, Any]:
    try:
        arguments = json.loads(raw or "{}")
    except (ValueError, RecursionError):
        arguments = None
    call = {"id": call_id, "name": name, "arguments": {}, "raw_arguments": raw}
    if isinstance(arguments, dict):
        call["arguments"] = arguments
    else:
        call["arguments_valid"] = False
    return call


class LLMClient:
    """OpenAI 兼容协议客户端。环境变量：LLM_BASE_URL / LLM_API_KEY / LLM_MODEL。

    也支持 ollama（把 LLM_BASE_URL 设成 http://localhost:11434/v1）。

    查找顺序：显式入参 > 环境变量 > **app 侧注入的配置** > 硬编码默认值。
    注入这一层是桌面 app 用的：那里没有环境变量，只有设置界面里的配置。
    """

    supports_tool_loop = True
    tool_protocol = "openai"

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
    ):
        inj = _injected_params()
        self.base_url = (
            base_url
            or os.environ.get("LLM_BASE_URL")
            or inj.get("base_url")
            or "https://api.openai.com/v1"
        ).rstrip("/")
        self.api_key = (api_key or os.environ.get("LLM_API_KEY")
                        or inj.get("api_key") or "ollama")
        self.model = (model or os.environ.get("LLM_MODEL")
                      or inj.get("model") or "gpt-4o-mini")
        self.timeout = self._timeout_for(0)

    # ── 超时按本次请求要生成多少 token 缩放 ──────────────────────
    # ⚠ 2026-10-03 修：这里原来只有一句 `self.timeout = 30`。
    #
    # 后果（实测）：`AnthropicClient` 早就按 max_tokens 缩放超时了，
    # `LLMClient` 没有；而 `app/backend/chat.py:1779` 是用 **duck-typing**
    # 找 `_timeout_for` 的（写死类方法会在 OpenAI 兼容端点上抛 AttributeError），
    # 找不到就**什么都不做** ⇒ **OpenAI 兼容与 ollama 这两条路的超时永远是 30 秒**。
    # 而 30 秒对「读一篇论文并回答」这种场景必然不够：
    # 用户盯屏等 30 秒 → 超时 → 而且因为没有真流式（见 chat.py 的
    # `_fake_stream_chunks`，那是拿到完整答案后按 4 字切片的打字机模拟），
    # 这 30 秒里屏幕上什么都不出现。
    #
    # 为什么不复用 Anthropic 那套「在 chat.py 里改 client.timeout」：
    #   1. `chat.py:1774` 的 `effort_max_tokens()` 在档位或基值为空时返回
    #      **None**，那时 `if req_max_tokens` 直接短路，缩放压根不生效；
    #   2. `skills/media/translate.py:82`、`skills/office/email_draft.py:108`、
    #      `get_default_client()`（router.py:226）这些调用方**根本不经过 chat.py**。
    # ⇒ 缩放必须发生在**客户端自己身上、且用本次请求实际的 max_tokens**。
    #
    # 基值仍取 30：没有 max_tokens 的老调用方行为**一个字节都不变**。
    # ⚠ 2026-10-03 基值 30 → 120。**这不是拍脑袋，是实测**。
    #
    # 原来写 30 的理由是「没有 max_tokens 的老调用方行为一个字节都不变」。
    # 那条理由在一个前提上成立、而那个前提被证伪了：
    # 「没有 max_tokens」被当成了「生成量很小」。实测（36 次真实调用，
    # MiniMax-M3，数据 .cache/probe/calib_runs.jsonl）否掉了它：
    #   · 成功调用里 58% 耗时 ≥ 30s，最慢一次 **72 秒**；
    #   · 产出 227–3801 字符的中文报告/摘要，不是「一句话」级别；
    #   · 把 `client.timeout` 覆盖到 300 之后，同样几个任务 58.6–71.6s
    #     跑完并产出 2688–3780 字符 ⇒ **它们在 30s 下是必然失败的**。
    #
    # 换句话说 30 不是「保守的上限」，是**把能成功的任务判死**。
    #
    # 为什么 120 这个数：
    #   · 实测最慢成功 72s ⇒ 120 是它的 1.67 倍，留够网络与机器抖动；
    #   · 缩放后的常见档位落在同一量级（2000 tokens → 170s），不突兀；
    #   · **超时是上限、不是延迟** —— 短请求（实测 /api/papers 0.03s、
    #     全文分节 0.006s）响应一到就返回，调高对它们**零影响**；
    #     受影响的只有「本来会在 30s 处失败」的那批。
    #   真正变慢的是「服务器压根不应答」的情况：以前 30s 报错，现在 120s。
    #   本机场景（localhost + 本地/近端 LLM）可接受。
    #
    # 界面侧不因此变成「静默卡死」：前端有「读取中…」/「正在读取…」提示，
    # 超时后也如实说「请求超时（> 120s）」而不是假装没数据。
    TIMEOUT_BASE = 120
    TIMEOUT_TPS_DIVISOR = 20
    TIMEOUT_CEILING = 900

    @classmethod
    def _timeout_for(cls, max_tokens: Optional[int]) -> int:
        """本次请求该等多久。未知生成量时返回基值，不猜。"""
        try:
            mt = int(max_tokens or 0)
        except (TypeError, ValueError):
            mt = 0
        if mt <= 0:
            return cls.TIMEOUT_BASE
        return min(cls.TIMEOUT_BASE + mt // cls.TIMEOUT_TPS_DIVISOR,
                   cls.TIMEOUT_CEILING)

    def _request_timeout(self, max_tokens: Optional[int]) -> int:
        """实际用哪个超时：取「显式设过的 self.timeout」与「按本次生成量算的」里大的那个。

        取大而不是取后者：`chat.py:1783` 会把 `client.timeout` 显式抬高
        （那是调用方按档位判断过的），客户端不该把它按回去。
        """
        return max(int(self.timeout or 0), self._timeout_for(max_tokens))

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        """调 chat completions，返回 assistant 文本（保持旧契约，35 处调用点不动）。"""
        return self.chat_full(system, user, temperature)["text"]

    def chat_full(
        self,
        system: str,
        user: str,
        temperature: float = 0.0,
        thinking: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
        service_tier: Optional[str] = None,
        reasoning_budget_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        """调 chat completions，返回 {"text": 正文, "thinking": 思考, "truncated": bool, ...}。

        thinking=True 时按 OpenAI 兼容扩展发 `thinking: {"type":"adaptive"}`。
        ⚠ 注意各家默认不同：MiniMax 在 **/v1 省略 thinking 就是开的**，
          而同一个模型走 /anthropic 端点则**默认关闭**。所以「关」不能靠省略，
          要显式发 disabled，否则用户关了开关模型照样在思考。
        明确配置 Ollama / llama.cpp 时使用其推理协议；未知兼容端点沿用 thinking 扩展，是否支持仍需服务端确认。
        """
        import urllib.error
        import urllib.request

        url = f"{self.base_url}/chat/completions"
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
        }
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        payload.update(_reasoning_fields(getattr(self,'_runtime_provider',''),thinking,reasoning_effort,reasoning_budget_tokens,max_tokens))
        if service_tier:
            # ⚠ 服务端对**非法值静默忽略**（实测发 "ultra" 不报错），
            #   所以这里只发文档里有的 standard / priority，别指望报错来兜底。
            payload["service_tier"] = service_tier
        data = json.dumps(payload).encode("utf-8")
        # 同时发两个认证头：
        #   Authorization: Bearer  —— OpenAI 兼容协议（多数服务商）
        #   X-Api-Key              —— Anthropic 协议
        # 实测 MiniMax 的 anthropic 端点（https://api.minimaxi.com/anthropic）
        # 只认 X-Api-Key，只发 Bearer 会被拒：
        #   "login fail: Please carry the API secret key in the 'X-Api-Key' field"
        # 多发一个头对认 Bearer 的端点无害（它们会忽略不认识的 X-Api-Key）。
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "X-Api-Key": self.api_key,
            },
        )
        try:
            with urllib.request.urlopen(
                    req, timeout=self._request_timeout(max_tokens)) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise _friendly_llm_error(e, url, "OpenAI 兼容协议") from e
        message = (body.get("choices") or [{}])[0].get("message") or {}
        raw = message.get("content") or ""
        choice = (body.get("choices") or [{}])[0]
        # 三种来源都兜住：独立字段（reasoning_content / reasoning_details /
        # ollama 的 thinking）优先；都没有再从正文里摘行内 <think> 标签。
        reasoning = _extract_reasoning(message)
        if reasoning:
            text = (raw or "").strip()
        else:
            text, reasoning = split_thinking(raw)
        return {
            "text": text,
            "thinking": reasoning,
            "reported_model": body.get("model"),
            "truncated": choice.get("finish_reason") == "length",
            "stop_reason": choice.get("finish_reason") or "",
            **({"usage": body["usage"]} if isinstance(body.get("usage"), dict) else {}),
        }

    # ── 真流式 ──────────────────────────────────────────────────
    supports_stream_control = True

    def iter_chat_full(
        self,
        system: str,
        user: str,
        temperature: float = 0.0,
        thinking: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
        service_tier: Optional[str] = None,
        stream_control=None,
        reasoning_budget_tokens: Optional[int] = None,
    ):
        """真流式：模型吐一段就 yield 一段，**不等整段生成完**。

        逐个 yield `{"text": 增量, "thinking": 增量, "done": bool}`。

        ## 为什么必须有这个

        原来只有阻塞的 `chat_full`，而 `app/backend/chat.py` 拿到完整答案后
        用 `_fake_stream_chunks` 切片模拟打字机（每片 sleep 25ms）。
        那个"流式"的观感是**假的**：实测一次「读论文并回答」要 19.7 秒，
        这 19.7 秒里屏幕上**一个字都没有**，之后才开始假装逐字出现。

        ## 失败语义（很重要，别照抄着改）

        **任何异常都往上抛，不在这里降级。** 调用方负责决定怎么办：
        - 一个字都还没收到 → 可以回落到阻塞路径重来（用户什么都没看到）
        - 已经收到一半 → **绝不能重来**，那会让用户看到同一段回答出现两次
        本函数不替调用方做这个判断，因为它只有自己知道吐了多少。

        ## 端点差异

        - OpenAI 兼容：payload 带 `stream: true`，按 `data: {json}` 行读，
          以 `data: [DONE]` 收尾
        - 不支持流式的端点会**忽略** `stream` 直接返回一个普通 JSON
          （OpenAI 官方、Ollama 的早期版本都是这样）⇒ 本函数会把
          整个 JSON 当成一行读进来，**内容一个字都取不到**。
          调用方看到「流式跑完但一个字没有」就知道该回落了。
        """
        import urllib.error
        import urllib.request

        url = f"{self.base_url}/chat/completions"
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "stream": True,
            # ⚠ 2026-10-06 加：**要 token 计数就得显式要**。
            #   OpenAI 兼容协议默认**不在流里给 usage**（非流式路径才有，
            #   见下面 chat_completion 里 `body.get("usage")`）。
            #   少了这一行，整条链路上一个 token 数都没有 ——
            #   tok/s 就只能靠「字符数 ÷ 秒数」编出来，而那是估算不是测量。
            #   实测 api.minimax.cn/v1 会照办：在流的最后一个 chunk 里回 usage。
            #   ⚠ 代价是**只在这一条回答结束时才有值**，流式过程中拿不到。
            "stream_options": {"include_usage": True},
        }
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        payload.update(_reasoning_fields(getattr(self,'_runtime_provider',''),thinking,reasoning_effort,reasoning_budget_tokens,max_tokens))
        if service_tier:
            payload["service_tier"] = service_tier

        def _open():
            if stream_control is not None:
                stream_control.check()
            response = urllib.request.urlopen(
                urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {self.api_key}",
                        "X-Api-Key": self.api_key,
                        "Accept": "text/event-stream",
                    },
                ),
                timeout=self._request_timeout(max_tokens))
            if stream_control is not None:
                stream_control.bind_response(response)
            return response

        try:
            resp = _open()
        except urllib.error.HTTPError as e:
            # ⚠ 有些 OpenAI 兼容端点对**未知字段**是 400 而不是忽略。
            #   那样加 stream_options 就等于把整条对话路径搞挂 ——
            #   为了一个显示用的数字赔上能不能聊天。
            #   ⇒ 400 且像是冲着这个字段来的，去掉它重试一次，
            #     并且**如实标记 usage 不可得**（调用方据此显示「tok/s —」
            #     而不是拿字符数编一个）。降级记在 usage_stats["why"] 里。
            _usage_unavailable = ""
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:400]
            except Exception as _exc:
                logger.debug("Ignored error in %s: %s", __name__, _exc)
            if _stream_options_rejected(e.code, body):
                payload.pop("stream_options", None)
                try:
                    resp = _open()
                    _usage_unavailable = (
                        "端点不接受 stream_options（HTTP %s），这一轮拿不到真实 "
                        "token 计数，tok/s 未显示" % e.code)
                except urllib.error.HTTPError as terminal:
                    raise _friendly_llm_error(terminal, url, "OpenAI 兼容协议（流式）") from terminal
            else:
                raise _friendly_llm_error(e, url, "OpenAI 兼容协议（流式）") from e
        else:
            _usage_unavailable = ""

        # usage 收集。⚠ 它**可能出现在任何位置**：惯例是最后一个 chunk，
        # 但也有的端点每块都带、或夹在 [DONE] 之前那块。
        # 做法是**见到就存、见到就覆盖**，不看位置 —— 猜位置会在
        # 「有的端点插在倒数第二块」时静默拿到空值。
        usage: Optional[Dict[str, Any]] = None
        saw_finish = False
        truncated = False

        def _usage_stats() -> Dict[str, Any]:
            if usage:
                return dict(usage)
            return {"available": False, "why": _usage_unavailable or
                    "端点没有在流里返回 usage"}

        try:
            if stream_control is not None:
                stream_control.check()
            stripper = _ThinkStripper()
            for raw in resp:
                if stream_control is not None:
                    stream_control.check()
                line = raw.decode("utf-8", "replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if not body:
                    continue
                if body == "[DONE]":
                    tail_t, tail_k = stripper.flush()
                    if tail_t or tail_k:
                        yield {"text": tail_t, "thinking": tail_k, "done": False}
                    yield {"text": "", "thinking": "", "done": True, "completion_observed": True,
                           "truncated": truncated, "usage": _usage_stats()}
                    return
                try:
                    evt = json.loads(body)
                except json.JSONDecodeError:
                    # 有些端点把整个响应塞进一行，JSON 解析失败**不是**流式
                    continue
                if isinstance(evt.get("model"), str) and evt["model"].strip():
                    yield {"text": "", "thinking": "", "done": False, "reported_model": evt["model"]}
                if evt.get("usage"):
                    usage = dict(evt["usage"])
                    usage["available"] = True
                choices = evt.get("choices") or [{}]
                finish_reason = choices[0].get("finish_reason")
                saw_finish |= bool(finish_reason)
                # length 是终态，但正文未完成；后续 usage/[DONE] 不得清除。
                truncated |= finish_reason == "length"
                delta = choices[0].get("delta") or {}
                # 行内 <think> 边收边剥 —— 不剥的话用户的聊天气泡里会直接
                # 出现「The user wants me to…」，那比假流式难看得多。
                piece, inline_think = stripper.feed(delta.get("content") or "")
                think = (_extract_reasoning(delta)
                         or delta.get("reasoning_content") or "") + inline_think
                if piece or think:
                    yield {"text": piece, "thinking": think, "done": False}
                elif choices[0].get("finish_reason"):
                    # ⚠⚠ **这里绝对不能 return**（2026-10-06 实测踩出来的）。
                    #   OpenAI 兼容端点约定：先来一块带 finish_reason 的收尾块，
                    #   **usage 块排在它后面**，再之后才是 [DONE]。
                    #   早先在这里 return 的写法看着正常（照样出内容、照样 done），
                    #   但 usage 永远读不到 —— 实测同一份 payload 裸 urllib 探针
                    #   拿到 completion_tokens=45，走这条路 `available: false`。
                    #   而且这个 bug **完全不显形**：对话正常，只是 tok/s 永远算不出，
                    #   很容易被读成「端点不给 usage」而去换端点。
                    #   实测这个端点**根本不发 [DONE]**，流的唯一出口就是下面
                    #   循环跑完 —— 早先的 return 把两者都绕开了。
                    saw_finish = True

            if stream_control is not None:
                stream_control.check()
            # 流出正常结束（不少端点不发 [DONE]，靠迭代器耗尽收尾）：
            # 这一段是 flush + done 的**唯一**出口，必须保证走到。
            tail_t, tail_k = stripper.flush()
            if tail_t or tail_k:
                yield {"text": tail_t, "thinking": tail_k, "done": False}
            yield {"text": "", "thinking": "", "done": True, "completion_observed": saw_finish,
                   "truncated": truncated, "usage": _usage_stats()}
        except Exception:
            if stream_control is not None:
                stream_control.check()
            raise
        finally:
            if stream_control is not None:
                stream_control.unbind_response()
            try:
                resp.close()
            except OSError:
                pass

    def iter_turn_with_tools(
        self, system: str, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], *,
        temperature=0.0, thinking=None, reasoning_effort=None, max_tokens=None,
        service_tier=None, stream_control=None, reasoning_budget_tokens=None,
    ) -> Iterator[Dict[str, Any]]:
        """读取一次工具轮，原样保留续轮所需的协议字段。"""
        payload = {
            "model": self.model, "messages": [{"role": "system", "content": system}, *messages],
            "temperature": temperature, "tools": tools, "tool_choice": "auto",
            "stream": True, "stream_options": {"include_usage": True},
        }
        host = urlsplit(self.base_url).hostname
        if max_tokens:
            limit_key = "max_completion_tokens" if host == "api.openai.com" else "max_tokens"
            payload[limit_key] = int(max_tokens)
        reasoning = _reasoning_fields(getattr(self, "_runtime_provider", ""), thinking,
                                      reasoning_effort, reasoning_budget_tokens, max_tokens)
        if host in {"api.openai.com", "generativelanguage.googleapis.com"}:
            reasoning.pop("thinking", None)
        if host == "generativelanguage.googleapis.com" and reasoning_effort in {"xhigh", "max"}:
            reasoning["reasoning_effort"] = "high"
        if host == "api.deepseek.com" and thinking is not None:
            reasoning["thinking"] = {"type": "enabled" if thinking else "disabled"}
        if host == "openrouter.ai":
            reasoning = {}
            if thinking is not None or reasoning_effort:
                reasoning["reasoning"] = {"enabled": thinking} if thinking is not None else {}
                if reasoning_effort and thinking is not False:
                    reasoning["reasoning"]["effort"] = reasoning_effort
        payload.update(reasoning)
        if service_tier:
            payload["service_tier"] = service_tier
        frames = _tool_stream_frames(
            f"{self.base_url}/chat/completions", payload,
            {"Authorization": f"Bearer {self.api_key}", "X-Api-Key": self.api_key},
            self._request_timeout(max_tokens), "OpenAI 兼容协议（工具流式）", stream_control,
        )
        calls, reasoning_details = {}, {}
        content, reasoning_content = [], []
        stripper = _ThinkStripper()
        usage = {}
        model = stop_reason = ""
        completed = False
        try:
            for frame in frames:
                if frame.get("type") == "[DONE]":
                    completed = True
                    break
                model = frame.get("model") or model
                usage = frame.get("usage") or usage
                choices = frame.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                stop_reason = choice.get("finish_reason") or stop_reason
                completed |= bool(stop_reason)
                delta = choice.get("delta") or choice.get("message") or {}
                for index, call in enumerate(delta.get("tool_calls") or []):
                    entry = calls.setdefault(call.get("index", index), {
                        "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                    })
                    entry["id"] += call.get("id") or ""
                    function = call.get("function") or {}
                    entry["function"]["name"] += function.get("name") or ""
                    if isinstance(function.get("arguments"), dict):
                        entry["function"]["arguments"] += json.dumps(function["arguments"], ensure_ascii=False)
                    else:
                        entry["function"]["arguments"] += function.get("arguments") or ""
                    if call.get("extra_content"):
                        entry["extra_content"] = call["extra_content"]
                for index, detail in enumerate(delta.get("reasoning_details") or []):
                    key = detail.get("index", detail.get("id", index))
                    entry = reasoning_details.setdefault(key, {})
                    for field, value in detail.items():
                        if field in {"text", "summary", "data", "signature"} and isinstance(value, str):
                            entry[field] = entry.get(field, "") + value
                        elif value is not None:
                            entry[field] = value
                raw = delta.get("content") or ""
                content.append(raw)
                reason = delta.get("reasoning_content")
                if isinstance(reason, str):
                    reasoning_content.append(reason)
                if not isinstance(reason, str) or not reason:
                    reason = delta.get("reasoning") or _extract_reasoning(delta)
                piece, inline = stripper.feed(raw)
                thought = (reason if isinstance(reason, str) else "") + inline
                if piece or thought:
                    yield {"text": piece, "thinking": thought, "done": False}
        finally:
            frames.close()
        piece, thought = stripper.flush()
        if piece or thought:
            yield {"text": piece, "thinking": thought, "done": False}
        wire_calls = [calls[index] for index in sorted(calls)]
        normalized = []
        for index, call in enumerate(wire_calls):
            call["id"] = call["id"] or f"call_{len(messages)}_{index}"
            function = call["function"]
            normalized.append(_tool_call(call["id"], function["name"], function["arguments"]))
            function["arguments"] = function["arguments"] or "{}"
        assistant = {"role": "assistant", "content": "".join(content) or None, "tool_calls": wire_calls}
        if reasoning_content:
            assistant["reasoning_content"] = "".join(reasoning_content)
        if reasoning_details:
            assistant["reasoning_details"] = list(reasoning_details.values())
        yield {
            "text": "", "thinking": "", "done": True, "completion_observed": completed,
            "tool_calls": normalized, "assistant_message": assistant, "stop_reason": stop_reason,
            "reported_model": model, "truncated": stop_reason == "length",
            "usage": {**usage, "available": True} if usage else {
                "available": False,
                "why": ("端点没有在流里返回 usage" if "stream_options" in payload
                        else "端点不接受 stream_options，未返回 token 计数"),
            },
        }

    def has_streaming(self) -> bool:
        """能不能走真流式。OpenAI 兼容协议支持；子类可覆盖。"""
        return True


class AnthropicClient:
    """Anthropic 原生协议客户端。接口与 LLMClient 一致（可互换）。

    与 OpenAI 兼容协议的四处硬差异（少一处就 404/400）：
      - 路径是 `{base_url}/v1/messages`，不是 `{base_url}/chat/completions`
      - 认证头是 `x-api-key`，不是 `Authorization: Bearer`
      - `system` 是顶层参数，不是一条 message
      - 响应在 `content[]` 里（取第一个 type=="text"），没有 `choices`
    另外 `max_tokens` 是**必填**，不给会 400。

    Base URL 填到「协议前缀」这一层即可（如 https://api.anthropic.com、
    https://api.minimaxi.com/anthropic），`/v1/messages` 由本类拼。

    环境变量沿用 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL（换协议不用改配置来源）。
    """

    supports_tool_loop = True
    tool_protocol = "anthropic"

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        max_tokens: int = 4096,
    ):
        self.base_url = (
            base_url or os.environ.get("LLM_BASE_URL") or "https://api.anthropic.com"
        ).rstrip("/")
        # 用户把路径填全了（.../v1 或 .../v1/messages）也不该打出 /v1/v1/messages
        for suffix in ("/v1/messages", "/v1", "/messages"):
            if self.base_url.endswith(suffix):
                self.base_url = self.base_url[: -len(suffix)]
                break
        self.api_key = api_key or os.environ.get("LLM_API_KEY") or ""
        self.model = model or os.environ.get("LLM_MODEL") or "claude-sonnet-4-5"
        self.max_tokens = max_tokens
        self.timeout = self._timeout_for(max_tokens)

    # 超时必须随输出上限一起涨，否则「把上限调大」这个优化会直接变成
    # 「必然超时」。实测踩过：max_tokens=16384 在固定 60s 超时下 100% 超时。
    #
    # 估算依据：MiniMax-M3 输出速度约 100 tps，纯生成 16384 token 就要 ~164s，
    # 思考 token 也从上限里扣，所以留足余量。
    # ⚠ 上限从 420s 提到 900s：6 档体系里最高档是 2048×32=65536 token，
    #   按 60 + 65536//20 算是 3337s，420s 封顶会让**最高档永远超时**。
    #   900s 是权衡：既能覆盖 65536 的绝大多数情况，又不至于让"手滑配大"
    #   变成挂死 15 分钟无反馈。
    #
    # ⚠ 2026-10-03 基值 60 → 120，与 LLMClient 对齐。理由与实测见上面
    #   LLMClient.TIMEOUT_BASE 的注释：工作流的 prompt 步骤经
    #   `get_default_client()` 走，**provider 换成 anthropic 就落到这个类**。
    #   只改 LLMClient 的话，用户一换 provider 就把同一个坑再踩一遍 ——
    #   而这两个基值本来就不一致（30 vs 60），哪个才是对的没人说得清。
    #   实测最慢成功调用 72 秒 ⇒ 60 同样不够。
    TIMEOUT_BASE = 120
    TIMEOUT_TPS_DIVISOR = 20
    TIMEOUT_CEILING = 900

    @classmethod
    def _timeout_for(cls, max_tokens: int) -> int:
        try:
            mt = int(max_tokens or 0)
        except (TypeError, ValueError):
            mt = 0
        if mt <= 0:
            return cls.TIMEOUT_BASE
        return min(cls.TIMEOUT_BASE + mt // cls.TIMEOUT_TPS_DIVISOR, cls.TIMEOUT_CEILING)

    @property
    def chat_url(self) -> str:
        """实际请求的 URL（探测与报错都用它）。"""
        return f"{self.base_url}/v1/messages"

    def _thinking_fields(self, thinking: Optional[bool]) -> Dict[str, Any]:
        if thinking is None:
            return {}
        endpoint = urlsplit(self.base_url)
        # MiniMax 的 Flash 和 M4 按服务端策略固定启用思考。
        if (thinking is False and endpoint.path == "/anthropic"
                and endpoint.hostname in {"api.minimaxi.com", "api.minimax.cn", "api.minimax.io"}
                and self.model.casefold() in {"minimax-m3.1-flash", "minimax-m4"}):
            return {}
        return {"thinking": {"type": "adaptive" if thinking else "disabled"}}

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        """调 {base}/v1/messages，返回第一个文本块的内容（保持旧契约）。"""
        return self.chat_full(system, user, temperature)["text"]

    def chat_full(
        self,
        system: str,
        user: str,
        temperature: float = 0.0,
        thinking: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
        service_tier: Optional[str] = None,
    ) -> Dict[str, Any]:
        """调 {base}/v1/messages，返回 {"text": 正文, "thinking": 思考, "truncated": bool, ...}。

        ⚠ 这条协议上思考是**独立的 content block**（type=="thinking"），
          不是行内标签 —— 早先的实现直接跳过所有非 text 块，思考内容整段丢失，
          UI 上什么都不会显示。
        ⚠ MiniMax 在这条协议上**默认关闭思考**（/v1 那条相反，省略即开），
          所以必须显式发 `thinking: {"type":"adaptive"}` 才真的开起来。
          真 Anthropic 端点不认这个参数会忽略；M2.x 思考不可关。
        """
        import urllib.error
        import urllib.request

        url = self.chat_url
        # ⚠ max_tokens 是这条协议上的**必填**参数，不给会 400。
        #   它同时是**思考预算的容器** —— 思考 token 从这里扣，所以开思考时
        #   上限给小了会把正文挤没（实测 2048 时 out=2048/2048 被截断）。
        mt = int(max_tokens) if max_tokens else self.max_tokens
        payload: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": mt,
            "messages": [{"role": "user", "content": user}],
        }
        if system:
            payload["system"] = system  # 顶层参数，空串就别发
        if temperature is not None:
            payload["temperature"] = temperature
        payload.update(self._thinking_fields(thinking))
        if reasoning_effort:
            # 与 OpenAI 兼容端点同名字段，原样下发 MiniMax 的 6 档强度。
            payload["reasoning_effort"] = reasoning_effort
        if service_tier:
            # priority = 1.5 倍价格 + 排优先级。⚠ 服务端不回执是否采纳，
            #   非法值也静默忽略 —— 所以 UI 不能承诺"一定更快"，只能说"请求优先通道"。
            payload["service_tier"] = service_tier

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": ANTHROPIC_VERSION,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise _friendly_llm_error(e, url, "Anthropic 原生协议") from e
        r = self._extract_text_thinking(body, url)
        r["reported_model"] = body.get("model")
        r["stop_reason"] = body.get("stop_reason") or ""
        # ⚠ 这是最容易被丢掉的一个信号：stop_reason=max_tokens 意味着**回答被
        #   硬生生截断了**，但正文看起来是完整的一段，用户会以为模型答完了。
        #   实测默认 max_tokens=2048 时长任务必被截断（5452 字砍到一半）。
        r["truncated"] = r["stop_reason"] == "max_tokens"
        usage = body.get("usage")
        r["output_tokens"] = usage.get("output_tokens") if isinstance(usage, dict) else None
        if isinstance(usage, dict):
            r["usage"] = usage
        r["max_tokens"] = mt
        return r

    def iter_turn_with_tools(
        self, system: str, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], *,
        temperature=0.0, thinking=None, reasoning_effort=None, max_tokens=None,
        service_tier=None, stream_control=None, reasoning_budget_tokens=None,
    ) -> Iterator[Dict[str, Any]]:
        """读取 Messages 工具轮，保留签名和加密思考块供下一轮回传。"""
        mt = int(max_tokens) if max_tokens else self.max_tokens
        payload = {"model": self.model, "messages": messages, "tools": tools,
                   "max_tokens": mt, "stream": True}
        if system:
            payload["system"] = [{"type": "text", "text": system,
                                  "cache_control": {"type": "ephemeral"}}]
        payload.update(self._thinking_fields(thinking))
        if thinking is True and reasoning_budget_tokens is not None:
            from core.reasoning_budget import validate_budget
            budget = validate_budget(reasoning_budget_tokens, mt, require_total=True)
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        if temperature is not None and thinking is not True:
            payload["temperature"] = temperature
        if reasoning_effort:
            if urlsplit(self.base_url).hostname == "api.anthropic.com":
                payload["output_config"] = {"effort": reasoning_effort}
            else:
                payload["reasoning_effort"] = reasoning_effort
        if service_tier:
            payload["service_tier"] = service_tier
        frames = _tool_stream_frames(
            self.chat_url, payload, {"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION},
            max(self.timeout, self._timeout_for(mt)), "Anthropic 原生协议（工具流式）",
            stream_control, system_fallback=system or None,
        )
        blocks, partial_json, usage = {}, {}, {}
        stripper = _ThinkStripper()
        model = stop_reason = ""
        completed = False
        try:
            for frame in frames:
                kind = frame.get("type")
                piece = thought = ""
                if kind in {"message_stop", "[DONE]"}:
                    completed = True
                    break
                if kind == "message_start" or kind == "message":
                    message = frame.get("message") or frame
                    model = message.get("model") or model
                    usage.update(message.get("usage") or {})
                    if kind == "message":  # 普通 JSON 响应。
                        stop_reason = message.get("stop_reason") or ""
                        completed = bool(stop_reason)
                        blocks.update((i, dict(block)) for i, block in enumerate(message.get("content") or []))
                        for block in blocks.values():
                            if block.get("type") == "text":
                                piece, thought = stripper.feed(block.get("text") or "")
                                if piece or thought:
                                    yield {"text": piece, "thinking": thought, "done": False}
                            elif block.get("type") == "thinking" and block.get("thinking"):
                                yield {"text": "", "thinking": block["thinking"], "done": False}
                        continue
                elif kind == "message_delta":
                    stop_reason = (frame.get("delta") or {}).get("stop_reason") or stop_reason
                    usage.update(frame.get("usage") or {})
                elif kind == "content_block_start":
                    block = blocks[frame["index"]] = dict(frame["content_block"])
                    if block.get("type") == "text":
                        piece, thought = stripper.feed(block.get("text") or "")
                    elif block.get("type") == "thinking":
                        thought = block.get("thinking") or ""
                elif kind == "content_block_delta":
                    index, delta = frame["index"], frame["delta"]
                    block = blocks[index]
                    delta_type = delta.get("type")
                    if delta_type == "input_json_delta":
                        partial_json.setdefault(index, []).append(delta["partial_json"])
                    elif delta_type == "text_delta":
                        block["text"] = block.get("text", "") + delta["text"]
                        piece, thought = stripper.feed(delta["text"])
                    elif delta_type == "thinking_delta":
                        thought = delta["thinking"]
                        block["thinking"] = block.get("thinking", "") + thought
                    elif delta_type == "signature_delta":
                        block["signature"] = block.get("signature", "") + delta["signature"]
                if piece or thought:
                    yield {"text": piece, "thinking": thought, "done": False}
        finally:
            frames.close()
        piece, thought = stripper.flush()
        if piece or thought:
            yield {"text": piece, "thinking": thought, "done": False}
        calls = []
        for index, block in sorted(blocks.items()):
            if block.get("type") != "tool_use":
                continue
            raw = ("".join(partial_json[index]) if index in partial_json else
                   json.dumps(block.get("input", {}), ensure_ascii=False))
            call = _tool_call(block["id"], block["name"], raw)
            block["input"] = call["arguments"]
            calls.append(call)
        if "output_tokens" in usage:
            usage["completion_tokens"] = usage["output_tokens"]
        yield {
            "text": "", "thinking": "", "done": True, "completion_observed": completed,
            "tool_calls": calls, "assistant_message": {"role": "assistant", "content": [
                blocks[index] for index in sorted(blocks)
            ]}, "stop_reason": stop_reason, "reported_model": model,
            "usage": {**usage, "available": bool(usage)}, "truncated": stop_reason == "max_tokens",
        }

    @staticmethod
    def _extract_text(body: Dict[str, Any], url: str) -> str:
        """从 Anthropic 响应里取第一个 type=="text" 的块（兼容旧调用点）。"""
        return AnthropicClient._extract_text_thinking(body, url)["text"]

    @staticmethod
    def _extract_text_thinking(body: Dict[str, Any], url: str) -> Dict[str, Any]:
        """返回 {"text": 正文, "thinking": 思考内容}。

        思考是独立的 content block：`{"type":"thinking","thinking":"..."}`。
        顺带把多个 text 块拼起来（工具调用场景下正文会分好几段）。
        """
        texts: List[str] = []
        thinks: List[str] = []
        for block in body.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                t = block.get("text") or ""
                if t:
                    texts.append(t)
            elif btype == "thinking":
                t = block.get("thinking") or block.get("text") or ""
                if t:
                    thinks.append(t)
        if not texts:
            raise RuntimeError(
                f"{url} 返回里没有文本块 —— content={json.dumps(body.get('content'), ensure_ascii=False)[:200]}"
            )
        body_text = "\n\n".join(texts).strip()
        # 有些端点把思考混在文本里（没走独立 block），再摘一次行内标签
        body_text, inline = split_thinking(body_text)
        if inline and inline not in thinks:
            thinks.append(inline)
        return {"text": body_text,
                "thinking": "\n\n".join(t.strip() for t in thinks if t.strip())}


# ────────────────────────── Router ──────────────────────────


def _extract_json(text: str) -> Dict[str, Any]:
    """从 LLM 输出中抽 JSON（容忍 ```json ... ``` 包裹、markdown 干扰）。"""
    text = text.strip()
    # 去掉 ```json ... ``` 包裹
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    # 找第一个 { 到最后一个 }
    a, b = text.find("{"), text.rfind("}")
    if a >= 0 and b > a:
        text = text[a : b + 1]
    return json.loads(text)


# ────────────────────────── Rule Fallback ──────────────────────────

# 关键词 → skill 映射（按 tags + 关键词双匹配）
KEYWORD_RULES: List[Dict[str, Any]] = [
    {
        "skill": "arxiv_search",
        "tags": ["arxiv", "search"],
        "keywords": [
            "arxiv", "搜索", "找论文", "找一篇", "搜索文献", "找文献",
            "搜索论文", "paper search", "find paper", "find a paper", "literature",
            "搜一下", "搜一搜", "search for",
        ],
        "params_hint": {"query": "<extract from user>"},
    },
    {
        "skill": "pdf_parser",
        "tags": ["pdf", "parser"],
        "keywords": [
            "pdf", "解析pdf", "解析文档", "读pdf", "抽pdf", "parse pdf",
            "extract text", "pdf text",
        ],
        "params_hint": {"path": "<url or path>"},
    },
    {
        "skill": "python_sandbox",
        "tags": ["code", "python"],
        "keywords": [
            "跑一下", "运行", "执行", "python", "代码", "跑代码",
            "run code", "execute", "try this", "print(", "import ",
        ],
        "params_hint": {"code": "<extract code block>"},
    },
    {
        "skill": "latex_compile",
        "tags": ["latex", "compile"],
        "keywords": [
            "latex", "compile", "编译", "tex文件", ".tex", "xelatex",
            "pdflatex", "compile latex", "build latex",
        ],
        "params_hint": {"path": "<tex path>"},
    },
    {
        "skill": "semantic_scholar",
        "tags": ["s2", "citation"],
        "keywords": [
            "semantic scholar", "s2", "引用数", "被引", "citation count",
            "references", "参考文献", "引用了这篇",
        ],
        "params_hint": {"query": "<title or id>"},
    },
    {
        "skill": "paper_summarizer",
        "tags": ["paper", "summary"],
        "keywords": [
            "总结", "摘要", "概括", "讲什么", "主要内容", "summary",
            "summarize", "tl;dr", "tldr",
        ],
        "params_hint": {"arxiv_id": "<arxiv id if known>"},
    },
    {
        "skill": "citation_check",
        "tags": ["citation", "factcheck"],
        "keywords": [
            "引用", "检查引用", "引用格式", "citation check", "verify",
            "fact check", "check citations",
        ],
        "params_hint": {"text": "<text>"},
    },
    {
        "skill": "hf_hub_search",
        "tags": ["huggingface", "model"],
        "keywords": [
            "huggingface", "hf", "找模型", "找数据集", "hugging face",
            "model search", "find model", "find dataset",
        ],
        "params_hint": {"query": "<query>", "action": "models"},
    },
]


def _plan_by_rules(user_query: str) -> Dict[str, Any]:
    """无 LLM 时按关键词 + tags 匹配选 skill。

    Returns:
        {selected_skill, params, confidence, reasoning, source: "rules"}
    """
    q_lower = user_query.lower()
    matches: List[Dict[str, Any]] = []
    for rule in KEYWORD_RULES:
        score = 0
        # 关键词命中（每条 +1）
        for kw in rule["keywords"]:
            if kw.lower() in q_lower:
                score += 1
        # tag 命中（每条 +0.5，因为 tag 短）
        for tag in rule["tags"]:
            if tag.lower() in q_lower:
                score += 0.5
        if score > 0:
            matches.append((score, rule))

    if not matches:
        return {
            "selected_skill": None,
            "params": {},
            "confidence": 0.0,
            "reasoning": "no keyword matched any skill",
            "source": "rules",
        }

    matches.sort(key=lambda x: x[0], reverse=True)
    top_score, top_rule = matches[0]
    # 归一到 0-1（粗略）
    confidence = min(1.0, top_score / 3.0)
    return {
        "selected_skill": top_rule["skill"],
        "params": dict(top_rule["params_hint"]),  # 占位 hint，让上层知道怎么填
        "confidence": round(confidence, 2),
        "reasoning": f"matched {top_score} keyword(s) for skill '{top_rule['skill']}'",
        "source": "rules",
        "all_matches": [
            {"skill": r["skill"], "score": s} for s, r in matches[:5]
        ],
    }


class SkillRouter:
    """LLM-driven skill router（带 rule fallback）。"""

    def __init__(
        self,
        registry: Optional[SkillRegistry] = None,
        llm_client: Optional[LLMClient] = None,
        skills_dir: Optional[str] = None,
        use_llm: bool = True,
    ):
        self.reg = registry or SkillRegistry.from_dir(
            skills_dir or str(Path(__file__).resolve().parent)
        )
        self.llm = llm_client
        self.use_llm = use_llm
        self.skills_desc = self.reg.describe_for_llm()

    def _build_prompt(self, user_query: str) -> str:
        return ROUTER_SYSTEM_PROMPT.format(
            skills_description=self.skills_desc,
            user_query=user_query,
        )

    def plan(self, user_query: str) -> Dict[str, Any]:
        """生成 routing plan。优先级：LLM → rule fallback。"""
        # 1) LLM 不可用 → rule fallback
        if not self.use_llm or self.llm is None:
            return _plan_by_rules(user_query)

        # 2) LLM 可用 → 尝试 LLM
        try:
            system = self._build_prompt(user_query)
            chat_full = getattr(self.llm, "chat_full", None)
            if callable(chat_full):
                raw = chat_full(
                    system=system, user=user_query, thinking=False, reasoning_effort="low", max_tokens=512,
                )["text"]
            else:
                raw = self.llm.chat(system=system, user=user_query)
            plan = _extract_json(raw)
        except json.JSONDecodeError as e:
            # LLM 输出不是 JSON → fallback
            return {
                **_plan_by_rules(user_query),
                "llm_raw": raw if 'raw' in locals() else None,
                "llm_fallback_reason": f"JSON parse failed: {e}",
            }
        except Exception as e:
            # LLM 完全不通（网络/超时/认证）→ fallback
            return {
                **_plan_by_rules(user_query),
                "llm_fallback_reason": f"{type(e).__name__}: {e}",
            }

        # 3) 校验 skill 名
        skill_name = plan.get("selected_skill")
        if skill_name and not self.reg.get(skill_name):
            # LLM 编造了不存在的 skill → fallback
            return {
                **_plan_by_rules(user_query),
                "llm_raw": raw,
                "llm_fallback_reason": f"LLM 选了不存在的 skill: {skill_name}",
                "available_skills": [s.name for s in self.reg.list()],
            }

        plan["source"] = "llm"
        return plan

    def route(self, user_query: str) -> Dict[str, Any]:
        """完整流程：plan + 执行 + 汇总。"""
        plan = self.plan(user_query)
        skill_name = plan.get("selected_skill")
        result: Any = None
        skill_error: Optional[str] = None
        if skill_name and "error" not in plan:
            try:
                result = self.reg.call(skill_name, **(plan.get("params") or {}))
            except Exception as e:
                skill_error = f"{type(e).__name__}: {e}"
        return {
            "user_query": user_query,
            "selected_skill": skill_name,
            "confidence": plan.get("confidence"),
            "reasoning": plan.get("reasoning"),
            "params": plan.get("params"),
            "result": result,
            "skill_error": skill_error,
            "router_error": plan.get("error"),
            "llm_raw": plan.get("raw"),
        }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description="Skill router (LLM 自动选 skill)")
    ap.add_argument("query", help="用户请求，例如：'搜索 transformer 论文'")
    ap.add_argument("--plan-only", action="store_true",
                    help="只生成 routing plan，不执行 skill")
    ap.add_argument("--base-url", dest="base_url", default=None)
    ap.add_argument("--api-key", dest="api_key", default=None)
    ap.add_argument("--model", default=None)
    args = ap.parse_args()

    llm = LLMClient(
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
    ) if (args.base_url or args.api_key or args.model) else get_default_client()

    router = SkillRouter(llm_client=llm)
    if args.plan_only:
        out = router.plan(args.query)
    else:
        out = router.route(args.query)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
