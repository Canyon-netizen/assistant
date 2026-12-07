"""app.backend.config — 应用配置模型 (A-022-1)

集中定义配置结构，支持：
- 通用设置（主题/字体/语言/启动行为）
- 持久化到 JSON 文件

用法：
    from app.backend.config import config, GeneralSettings
    config.general.theme = "dark"
    save_config()
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
from dataclasses import is_dataclass, asdict, dataclass, field
from pathlib import Path
import copy
import threading

logger = logging.getLogger(__name__)

_CONFIG_LOCK = threading.RLock()
from typing import Any, Dict, Optional

try:
    from pydantic import BaseModel
    HAS_PYDANTIC = True
except ImportError:
    HAS_PYDANTIC = False

# FastAPI 同样是可选依赖：A-025-1 的导入端点需要读原始请求体（Request），
# 缺 fastapi 时降级为 None —— 那种情况下 register_config_routes 根本不会被调用。
try:
    from fastapi import Request as _Request  # type: ignore
except ImportError:  # pragma: no cover
    _Request = None  # type: ignore


# 上下文窗口的出厂默认值。
# 刻意放在模型定义之前被引用：它只是**兜底分母**，不代表模型真实上限 ——
# 真实上限优先向服务商接口探测（见 app/backend/chat.py 的 probe_provider_context_window），
# 探不到才用这里 / 用户设置的值。
DEFAULT_CONTEXT_WINDOW = 32768


# ────────────────────────── 配置模型 ──────────────────────────

if HAS_PYDANTIC:
    from pydantic import BaseModel as _BM, conint as _conint
    _ReasoningBudget = _conint(strict=True,ge=0,le=32767)

    class GeneralSettings(_BM):
        """通用设置。"""
        theme: str = "system"          # system / light / dark
        font_size: str = "medium"      # small / medium / large / xlarge
        font_family: str = "system"    # system / monospace / chinese
        accent_color: str = "blue"     # blue / green / purple / ...
        language: str = "zh-CN"        # zh-CN / en-US
        auto_start: bool = False       # 开机自启
        minimize_to_tray: bool = True  # 关闭时最小化到托盘
        auto_check_update: bool = True
        skip_update_version: str = ""
        server_port: int = 7860
        auto_find_free_port: bool = False
        chat_send_during_stream: str = "queue"   # queue / steer

    class LLMSettings(_BM):
        """LLM 设置 (A-023-1)。"""
        provider: str = "ollama"       # ollama / llama_cpp / openai / anthropic
        ollama_model: str = "qwen3:8b"
        llm_base_url: str = ""
        llm_api_key: str = ""
        llm_model: str = ""
        temperature: float = 0.7
        top_p: float = 0.9
        max_tokens: int = 2048
        context_window: int = DEFAULT_CONTEXT_WINDOW   # 上下文窗口（A-038 上下文条的分母）
        # ── 推理档位（6 档） ──────────────────────────────────────
        # default / low / medium / high / xhigh / max，与 MiniMax 官方客户端同名。
        # 每档同时下发两样东西，缺一不可：
        #   ① reasoning_effort（服务端若采纳则思考强度随之变化）
        #   ② max_tokens 按倍率逐档抬高 —— 这一条是**实测生效**的
        # 实测依据（同一道长任务）：
        #   2048 → stop_reason=max_tokens，正文被砍到 5452 字
        #   4096 → 仍然 max_tokens，6334 字
        #   16384→ end_turn 完整答完，12044 字（2.2 倍）
        # ⚠ 但 reasoning_effort 实测**未被采纳**（/anthropic 上六档思考字数
        #   9509/9438/10034/10264/9943/9541，无单调性）。所以才必须靠 ② 兜底，
        #   否则 6 个档位会退化成 6 个等价按钮。
        #
        # 为什么默认 default：同一个 MiniMax-M3 走两条协议默认行为**相反** ——
        # OpenAI 兼容端点（/v1）省略 thinking 就是**开**，Anthropic 端点
        # （/anthropic）官方明确「默认关闭、需显式 adaptive 开启」。
        # 默认打开会让走 /v1 的用户白付思考的 token 与延迟。
        reasoning_mode: str = "default"
        # 旧字段（0.20 的单开关 / 三档 off-think-ultra）：只为读旧配置，
        # 读取时由 chat.resolve_reasoning 映射到新档位，保存时不再使用。
        thinking_enabled: bool = False
        # 档位阶梯的基数：各档 max_tokens = max_tokens 配置值 × {0,2,4,8,16,32}。
        # 单独留一个字段，是为了让用户能整体调档位强度而不必动基础 max_tokens
        # （基础值同时被 default 档和 Anthropic 协议必填参数使用）。
        effort_base_max_tokens: int = 2048
        paper_reasoning_budget_tokens: Optional[_ReasoningBudget] = None
        # ── 联网搜索（A-0xx）──────────────────────────────
        # 为什么不只靠环境变量：打包成 .app 之后用户没法方便地设 env，
        # 搜索源就会永远处于「没配置」状态。放进配置才能在设置面板里改。
        web_search_enabled: bool = True    # 对话前是否先联网搜（默认开启）
        # 默认走 arXiv：唯一一个免 Key 且本机可达的源，装完就能用，不用先去注册。
        # 想搜网页再改成 auto / bocha（auto 也会先试 arXiv）。
        # auto / arxiv / openalex / crossref / academic_fusion / minimax_web /
        # bocha / duckduckgo / searxng / google_cse / bing
        web_search_provider: str = "arxiv"
        web_search_include_blogs: bool = True   # 对话检索是否纳入本地已订阅科研博客缓存
        record_external_sources: bool = True    # 是否将每轮联网/博客/外部网页来源随会话持久记录
        record_file_context: bool = True        # 是否在会话中记录模型文件访问与资料引用留痕
        web_search_bocha_key: str = ""     # BOCHA_API_KEY（博查，国内可达）
        web_search_bing_key: str = ""      # BING_SEARCH_KEY（Bing 搜索 API 已于 2025-08-11 退役）
        web_search_cse_key: str = ""       # GOOGLE_CSE_KEY
        web_search_cse_cx: str = ""        # GOOGLE_CSE_CX
        web_search_searxng_url: str = ""   # SEARXNG_URL
        # ── 嵌入模型（论文库向量那条腿）───────────────────────
        # ⚠⚠ 2026-10-04 加。**这个字段以前整个配置模型里都没有**，
        #   而 `chat.py` 建检索器时不传 `embed_model`，于是
        #   `PaperRetriever` 一直用构造函数的默认值 `bge-m3`：
        #   界面上怎么改都改不动，用户换嵌入模型的唯一途径是改源码。
        #   为什么非得在配置里：`.app` 打包后用户没法方便地设环境变量
        #   （与上面 web_search 一节同一条理由）。
        #
        # 口径必须与库里存的**同名**：`indexer/search.py` 的
        # `has_embeddings()` 与 `_vector_search` 都是 `WHERE model=?` 过滤，
        # 对不上时向量腿一条都召不回来，而检索会静默退化成纯 FTS。
        embed_model: str = "bge-m3"
        # ⚠⚠ 2026-10-09 加。与上面 `embed_model` 同一条理由：
        #   `.app` 打包后没法方便地设环境变量，所以端点也得进配置。
        #
        #   背景是本项目第 5 例「假绿灯」：`resolve_embed_url()` 的回退
        #   **只探 loopback**（`degradation.py:376` 已写死，理由是环境变量
        #   可能指向远程机器，挨个去探等于替用户刷别人的服务），
        #   而默认值 `11434` 在本机根本没人听 ⇒ 库里躺着几万条向量、
        #   检索侧一条都用不上，`retrieve()` 静默退化成纯 FTS、界面上
        #   一个字的降级提示都没有。
        #
        #   ⇒ **指向远程嵌入服务（本项目的 zju-46）只能靠显式配置**，
        #     而在打包版里「显式配置」就只剩这一个地方。
        #   落成环境变量的动作见 `apply_embed_url_env()`。
        embed_url: str = ""

    class AppConfig(_BM):
        """应用总配置。"""
        general: GeneralSettings = GeneralSettings()
        llm: LLMSettings = LLMSettings()
        schema_version: int = 1
else:
    # 降级：dataclass 版本
    @dataclass
    class GeneralSettings:  # type: ignore
        theme: str = "system"
        font_size: str = "medium"
        font_family: str = "system"
        accent_color: str = "blue"
        language: str = "zh-CN"
        auto_start: bool = False
        minimize_to_tray: bool = True
        auto_check_update: bool = True
        skip_update_version: str = ""
        server_port: int = 7860
        auto_find_free_port: bool = False
        chat_send_during_stream: str = "queue"

    @dataclass
    class LLMSettings:  # type: ignore
        provider: str = "ollama"
        ollama_model: str = "qwen3:8b"
        llm_base_url: str = ""
        llm_api_key: str = ""
        llm_model: str = ""
        temperature: float = 0.7
        top_p: float = 0.9
        max_tokens: int = 2048
        context_window: int = DEFAULT_CONTEXT_WINDOW   # 上下文窗口（A-038 上下文条的分母）
        # ── 推理档位（6 档） ──────────────────────────────────────
        # default / low / medium / high / xhigh / max，与 MiniMax 官方客户端同名。
        # 每档同时下发两样东西，缺一不可：
        #   ① reasoning_effort（服务端若采纳则思考强度随之变化）
        #   ② max_tokens 按倍率逐档抬高 —— 这一条是**实测生效**的
        # 实测依据（同一道长任务）：
        #   2048 → stop_reason=max_tokens，正文被砍到 5452 字
        #   4096 → 仍然 max_tokens，6334 字
        #   16384→ end_turn 完整答完，12044 字（2.2 倍）
        # ⚠ 但 reasoning_effort 实测**未被采纳**（/anthropic 上六档思考字数
        #   9509/9438/10034/10264/9943/9541，无单调性）。所以才必须靠 ② 兜底，
        #   否则 6 个档位会退化成 6 个等价按钮。
        #
        # 为什么默认 default：同一个 MiniMax-M3 走两条协议默认行为**相反** ——
        # OpenAI 兼容端点（/v1）省略 thinking 就是**开**，Anthropic 端点
        # （/anthropic）官方明确「默认关闭、需显式 adaptive 开启」。
        # 默认打开会让走 /v1 的用户白付思考的 token 与延迟。
        reasoning_mode: str = "default"
        # 旧字段（0.20 的单开关 / 三档 off-think-ultra）：只为读旧配置，
        # 读取时由 chat.resolve_reasoning 映射到新档位，保存时不再使用。
        thinking_enabled: bool = False
        # 档位阶梯的基数：各档 max_tokens = max_tokens 配置值 × {0,2,4,8,16,32}。
        # 单独留一个字段，是为了让用户能整体调档位强度而不必动基础 max_tokens
        # （基础值同时被 default 档和 Anthropic 协议必填参数使用）。
        effort_base_max_tokens: int = 2048
        paper_reasoning_budget_tokens: Optional[int] = None
        # ── 联网搜索（A-0xx）──────────────────────────────
        # 为什么不只靠环境变量：打包成 .app 之后用户没法方便地设 env，
        # 搜索源就会永远处于「没配置」状态。放进配置才能在设置面板里改。
        web_search_enabled: bool = True    # 对话前是否先联网搜（默认开启）
        # 默认走 arXiv：唯一一个免 Key 且本机可达的源，装完就能用，不用先去注册。
        # 想搜网页再改成 auto / bocha（auto 也会先试 arXiv）。
        # auto / arxiv / openalex / crossref / academic_fusion / minimax_web /
        # bocha / duckduckgo / searxng / google_cse / bing
        web_search_provider: str = "arxiv"
        web_search_include_blogs: bool = True   # 对话检索是否纳入本地已订阅科研博客缓存
        record_external_sources: bool = True    # 是否将每轮联网/博客/外部网页来源随会话持久记录
        record_file_context: bool = True        # 是否在会话中记录模型文件访问与资料引用留痕
        web_search_bocha_key: str = ""     # BOCHA_API_KEY（博查，国内可达）
        web_search_bing_key: str = ""      # BING_SEARCH_KEY（Bing 搜索 API 已于 2025-08-11 退役）
        web_search_cse_key: str = ""       # GOOGLE_CSE_KEY
        web_search_cse_cx: str = ""        # GOOGLE_CSE_CX
        web_search_searxng_url: str = ""   # SEARXNG_URL
        # 与 pydantic 那份**逐字段对齐**（见上面 104 行后的注释）：
        # 两份 `LLMSettings` 靠 `HAS_PYDANTIC` 二选一，只改一份
        # 就等于让「没装 pydantic 的降级环境」悄悄退回硬编码默认。
        embed_model: str = "bge-m3"
        embed_url: str = ""

    @dataclass
    class AppConfig:  # type: ignore
        general: GeneralSettings = field(default_factory=GeneralSettings)
        llm: LLMSettings = field(default_factory=LLMSettings)
        schema_version: int = 1


# ────────────────────────── 配置存储 ──────────────────────────

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = data_root() / "config.json"

# 「哪些 llm 字段是用户/接口真正**改过**的」。
#
# 用途：区分「context_window 是用户自己设的」与「它只是出厂默认值 32768」——
# 两者数值可能一样，但意义完全不同（默认值可能远小于模型真实上限）。
# /api/chat/context 靠 loaded_llm_keys() 决定 max_tokens_source 报 config 还是 default。
#
# 判定规则：**当前值与出厂默认值不同**，就算用户设过。
# 不用「配置文件里出现过这个键」来判 —— save_config 每次都写整份模型，
# 任何一次保存都会让全部键出现在文件里，那样这条规则永远成立、区分不出任何东西。
# 已知取舍：用户手动把值设成恰好等于默认值（如 32768）时会被判成 default；
# 提示语仍然成立（那个值本来就是保守默认），只是不体现「他主动选过」。
_loaded_llm_keys: frozenset = frozenset()


def _llm_field_names() -> frozenset:
    """llm 分组下真实存在的字段名。

    两种模型表示方式都不认 `hasattr(LLMSettings, k)`：pydantic 的字段挂在
    model_fields 上（不是类属性），只有 dataclass 才把字段做成类属性。
    这里按 model_fields → __fields__ → __dataclass_fields__ 依次取。
    """
    try:
        llm = AppConfig().llm
        for attr in ("model_fields", "__fields__", "__dataclass_fields__"):
            fields = getattr(type(llm), attr, None)
            if fields:
                return frozenset(fields)
        return frozenset(vars(llm))
    except Exception:
        return frozenset()


def _refresh_explicit_llm_keys(cfg: Optional[AppConfig] = None) -> None:
    """按「值 != 出厂默认」重算哪些 llm 键被显式改过。

    加载和保存后都要调：用户在设置面板里改完 context_window 后，
    同一次运行里 /api/chat/context 就该报 config，而不是要重启 app 才对。
    """
    global _loaded_llm_keys

    target = cfg or config
    try:
        factory = AppConfig().llm
        _loaded_llm_keys = frozenset(
            key for key in _llm_field_names()
            if getattr(target.llm, key, None) != getattr(factory, key, None)
        )
    except Exception as e:
        print(f"[config] 统计显式设置项失败（忽略）: {type(e).__name__}: {e}")


def loaded_llm_keys() -> frozenset:
    """当前被认为「被显式改过」的 llm 键名。"""
    return _loaded_llm_keys


def load_config() -> AppConfig:
    """从磁盘加载配置。"""
    if not CONFIG_PATH.exists():
        _refresh_explicit_llm_keys(AppConfig())
        return AppConfig()

    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if HAS_PYDANTIC:
            loaded = AppConfig(**data)
        else:
            # dataclass 版本
            general = GeneralSettings(**data.get("general", {}))
            llm = LLMSettings(**data.get("llm", {}))
            loaded = AppConfig(general=general, llm=llm)
        _refresh_explicit_llm_keys(loaded)
        return loaded
    except Exception as exc:
        logger.warning("加载配置文件失败，已回退默认配置 (%s): %s: %s", CONFIG_PATH, type(exc).__name__, exc)
        _refresh_explicit_llm_keys(AppConfig())
        return AppConfig()


def save_config(cfg: Optional[AppConfig] = None) -> bool:
    """保存配置到磁盘。"""
    cfg = cfg or config
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if HAS_PYDANTIC:
            data = cfg.dict()
        else:
            data = asdict(cfg)
        from core.file_io import atomic_json_write
        atomic_json_write(CONFIG_PATH, data)
        _refresh_explicit_llm_keys(cfg)
        return True
    except Exception as e:
        print(f"[config] 保存失败: {e}")
        return False


def _assert_llm_secret_origin_isolated(current_llm, candidate_llm, *, key_explicitly_set: bool) -> None:
    if not getattr(current_llm, "llm_api_key", "") or key_explicitly_set:
        return
    # 与运行时一致：未识别的提供方也会走 OpenAI 兼容客户端并发送密钥。
    candidate_provider = getattr(candidate_llm, "provider", "")
    provider = str(candidate_provider or "").strip().lower() or "ollama"
    if provider in {"ollama", "codex_cli", "minimax_code", "claude_code", "antigravity_cli", "pi_cli", "hermes_cli"}:
        return
    current_url = str(getattr(current_llm, "llm_base_url", "") or "").rstrip("/")
    candidate_url = str(getattr(candidate_llm, "llm_base_url", "") or "").rstrip("/")
    if candidate_provider != getattr(current_llm, "provider", "") or candidate_url != current_url:
        raise ValueError("服务地址或来源已改变，请填写新服务的 API Key 或先清除原密钥")


def apply_flat_updates(payload):
    """先保存候选配置，再更新原对象；不让写盘失败产生假成功或丢掉旧设置。"""
    with _CONFIG_LOCK:
        if "paper_reasoning_budget_tokens" in payload:
            from core.reasoning_budget import validate_budget
            validate_budget(payload["paper_reasoning_budget_tokens"])
        if "server_port" in payload:
            ok_port, coerced_port = _coerce_value("server_port", payload["server_port"])
            if not ok_port:
                raise ValueError("server_port 必须为 1 到 65535 的整数")
            payload = {**payload, "server_port": coerced_port}
        if "auto_find_free_port" in payload:
            ok_auto, coerced_auto = _coerce_value("auto_find_free_port", payload["auto_find_free_port"])
            if not ok_auto:
                raise ValueError("auto_find_free_port 必须为布尔值")
            payload = {**payload, "auto_find_free_port": coerced_auto}
        if "chat_send_during_stream" in payload:
            raw_send_mode = str(payload["chat_send_during_stream"] or "").strip().lower()
            if raw_send_mode not in {"queue", "steer"}:
                raise ValueError("chat_send_during_stream 必须为 queue 或 steer")
            payload = {**payload, "chat_send_during_stream": raw_send_mode}
        candidate = copy.deepcopy(config)
        changes = []
        for key, value in payload.items():
            if key.startswith("_") or (key in _SECRET_FIELDS and is_masked(value)):
                continue
            for group in ("general", "llm"):
                target = getattr(candidate, group)
                if hasattr(target, key) and not callable(getattr(target, key)):
                    setattr(target, key, value)
                    changes.append((group, key, value))
                    break
        if not changes:
            return 0
        key = payload.get("llm_api_key")
        _assert_llm_secret_origin_isolated(config.llm, candidate.llm,
                                           key_explicitly_set=isinstance(key, str) and not is_masked(key))
        if save_config(candidate) is not True:
            raise OSError("配置未保存，磁盘不可写或写入失败；原配置仍在使用")
        # 同时发布地址、提供方和密钥，避免并发建连读到半套新配置。
        replace_llm = any(group == "llm" and key in {"provider", "llm_base_url", "llm_api_key"}
                          for group, key, _ in changes)
        if replace_llm:
            config.llm = candidate.llm
        for group, key, value in changes:
            if group != "llm" or not replace_llm:
                setattr(getattr(config, group), key, value)
        return len(changes)


# ────────────────────────── 全局单例 ──────────────────────────

config: AppConfig = load_config()


# ────────────────────────── 重置为默认（A-028-1） ──────────────────────────


def default_config() -> AppConfig:
    """出厂默认配置（每次新建，避免共享可变对象）。"""
    return AppConfig()


def reset_to_defaults() -> None:
    """把当前配置恢复为默认值。

    原地逐字段覆写，不重新绑定 `config` —— server / profile / llm 等模块
    通过 `config.general.xxx` 访问，重新绑定会让它们继续看到旧对象。
    """
    with _CONFIG_LOCK:
        defaults = default_config()

        for group_name in ("general", "llm"):
            target = getattr(config, group_name, None)
            source = getattr(defaults, group_name, None)
            if target is None or source is None:
                continue
            for key, value in _model_dict(source).items():
                if hasattr(target, key):
                    setattr(target, key, value)

        if hasattr(config, "schema_version"):
            config.schema_version = getattr(defaults, "schema_version", 1)

        # 重置后所有值都等于出厂默认 → 没有任何字段算"用户设过"
        _refresh_explicit_llm_keys(config)


# ────────────────────────── 配置导入导出（A-025-1） ──────────────────────────

EXPORT_FORMAT_VERSION = "1.0"   # 导出文件的格式版本（与 schema_version 独立）
MASKED_SECRET = "***"           # API Key 打码后的占位符

# 导入时的类型语义表：类型不对但"可救"的值按此转换，救不回来的跳过
_INT_FIELDS = frozenset({"max_tokens", "context_window", "server_port"})
_FLOAT_FIELDS = frozenset({"temperature", "top_p"})
_BOOL_FIELDS = frozenset({
    "auto_start",
    "minimize_to_tray",
    "auto_check_update",
    "auto_find_free_port",
    "web_search_enabled",
    "web_search_include_blogs",
    "record_external_sources",
    "record_file_context",
    "thinking_enabled",
})
_SECRET_FIELDS = frozenset({
    "llm_api_key",
    "web_search_bocha_key",
    "web_search_bing_key",
    "web_search_cse_key",
})


def apply_embed_url_env(cfg: Optional[AppConfig] = None) -> str:
    """把配置里的 ``llm.embed_url`` 落成 ``PAPER_EMBED_URL`` 环境变量。

    返回**最终生效的值**（空串 = 没配、也没环境变量）。

    ## 为什么需要这一层桥（2026-10-09 加）

    `indexer/search.py::resolve_embed_url()` 的优先级是
    **显式参数 > 环境变量 `PAPER_EMBED_URL` > 本机探测 > 默认 11434**，
    而它的回退探测**只探 loopback**（`degradation.py:376` 写死了理由：
    环境变量可能指向远程机器，挨个去探等于替用户刷别人的服务）。

    ⇒ **指向一台远程嵌入服务只能靠显式配置**，而打包成 `.app` 之后
    用户没有方便的手段设环境变量（这与 `embed_model` 当初进配置是
    同一条理由，见 `LLMSettings.embed_model` 的注释）。
    ⇒ 于是「配置里那一格」必须变成 `resolve_embed_url` 认得的东西。

    非空环境变量优先于配置；已有变量为空串或纯空白时，使用配置值。
    重复调用保持幂等。配置为空时原样保留环境变量。
    """
    target = cfg or config
    try:
        url = str(getattr(getattr(target, "llm", None), "embed_url", "") or "").strip()
    except Exception:
        return os.environ.get("PAPER_EMBED_URL", "") or ""
    if not url:
        # ⚠ 没配就**原样保留**环境变量：擦掉它等于静默退回默认 11434。
        return os.environ.get("PAPER_EMBED_URL", "") or ""
    existing = (os.environ.get("PAPER_EMBED_URL") or "").strip()
    if existing:
        return existing
    os.environ["PAPER_EMBED_URL"] = url
    return url


def mask_secrets(data: Dict[str, Any]) -> Dict[str, Any]:
    """把 dict 里的密钥字段替换成 ``***``，返回**新** dict（不改原对象）。

    ⚠ 为什么 GET 类端点必须走这里：``export_settings`` 早就有打码，
      但 ``GET /api/settings/llm`` 和 ``GET /settings`` 这两条更常用的读路径
      一直是 ``config.llm.dict()`` / ``_settings_as_flat_dict()`` **原样返回**，
      于是 API Key 明文出现在任何能访问本机端口的进程/网页面前。
      本地优先的桌面应用不等于「只有自己能看」——同机任何浏览器页面都能取。
    """
    out = dict(data)
    for key in _SECRET_FIELDS:
        if out.get(key):
            out[key] = MASKED_SECRET
    return out


def is_masked(value: Any) -> bool:
    """这个值是不是打码占位符（=「沿用已存值」而不是「覆盖成 ***」）。"""
    return value == MASKED_SECRET

_TRUE_WORDS = frozenset({"1", "true", "yes", "on", "y", "t", "是", "开"})
_FALSE_WORDS = frozenset({"0", "false", "no", "off", "n", "f", "否", "关", ""})


def _model_dict(model) -> Dict[str, Any]:
    """把配置分组模型转成普通 dict（支持 pydantic / dataclass / 普通对象）。"""
    if hasattr(model, "model_dump"):
        return dict(model.model_dump())
    if hasattr(model, "dict"):
        return dict(model.dict())
    if is_dataclass(model):
        return dict(asdict(model))
    return dict(getattr(model, "__dict__", {}) or {})


def _config_snapshot() -> Dict[str, Any]:
    """当前配置快照（供前端导入后刷新界面，密钥字段始终脱敏）。"""
    return {
        "general": _model_dict(config.general),
        "llm": mask_secrets(_model_dict(config.llm)),
        "schema_version": getattr(config, "schema_version", 1) or 1,
    }


def _truthy(value: Any) -> bool:
    """宽松真值判断（用于 ?include_secrets=1 / true / yes 等写法）。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in _TRUE_WORDS


def _type_name(value: Any) -> str:
    """值的中文类型名（错误提示用）。"""
    return {
        bool: "布尔值", int: "整数", float: "小数", str: "字符串",
        list: "数组", dict: "对象", type(None): "空值",
    }.get(type(value), type(value).__name__)


def _expect_name(key: str) -> str:
    if key == "paper_reasoning_budget_tokens":
        return "0到32767的整数或空值"
    if key == "server_port":
        return "1 到 65535 的整数"
    if key in _BOOL_FIELDS:
        return "布尔值"
    if key in _INT_FIELDS:
        return "整数"
    if key in _FLOAT_FIELDS:
        return "小数"
    return "字符串"


def _coerce_value(key: str, value: Any):
    """按字段语义把导入值转成正确类型。

    返回 (ok, converted)；ok=False 表示无法转换，调用方应跳过该键。
    """
    if key=='paper_reasoning_budget_tokens':
        from core.reasoning_budget import validate_budget
        try:return True,validate_budget(value)
        except ValueError:return False,None

    # 布尔字段："true" / 1 / "是" 都能救
    if key in _BOOL_FIELDS:
        if isinstance(value, bool):
            return True, value
        if isinstance(value, int):
            return True, bool(value)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in _TRUE_WORDS:
                return True, True
            if low in _FALSE_WORDS:
                return True, False
        return False, None

    if key == "server_port":
        if isinstance(value, bool) or isinstance(value, (list, dict)):
            return False, None
        if isinstance(value, float) and not value.is_integer():
            return False, None
        try:
            raw_str = str(value).strip()
            if not raw_str:
                return False, None
            port_val = int(value) if isinstance(value, (int, float)) else int(raw_str)
        except (TypeError, ValueError):
            return False, None
        if not 1 <= port_val <= 65535:
            return False, None
        return True, port_val

    # 数值字段：字符串数字也能救（"0.7" → 0.7）
    if key in _FLOAT_FIELDS or key in _INT_FIELDS:
        if isinstance(value, bool) or isinstance(value, (list, dict)):
            return False, None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return False, None
        if num != num or num in (float("inf"), float("-inf")):  # NaN / inf 拒收
            return False, None
        return True, (int(round(num)) if key in _INT_FIELDS else float(num))

    # 其余按字符串处理：标量转字符串，数组/对象跳过
    if isinstance(value, str):
        return True, value
    if isinstance(value, bool):
        return True, ("true" if value else "false")
    if isinstance(value, (int, float)):
        return True, str(value)
    return False, None


def _apply_import(data: Dict[str, Any], target_config=None):
    """校验后应用导入数据（未知键忽略、类型纠正、失败跳过）。

    返回 (applied, skipped)：applied 为成功写入的键数，skipped 为中文原因列表。
    """
    target_config = config if target_config is None else target_config
    candidate_llm = copy.deepcopy(target_config.llm)
    general_changes = []
    llm_applied = 0
    skipped: list = []

    for group_name in ("general", "llm"):
        target = getattr(target_config, group_name, None)
        if target is None:
            continue
        fields = _model_dict(target)

        section = data.get(group_name)
        if section is None:
            continue  # 该分组没提供：保持原值
        if not isinstance(section, dict):
            skipped.append(f"{group_name}: 期望 JSON 对象，实际是{_type_name(section)}，已跳过")
            continue

        for key, value in section.items():
            if key not in fields:
                skipped.append(f"{group_name}.{key}: 未知配置项，已忽略")
                continue
            # 打码后的密钥：保留原值，避免"导出再导入"把自己的 Key 洗掉
            if key in _SECRET_FIELDS and value == MASKED_SECRET:
                skipped.append(f"{group_name}.{key}: 密钥已打码（{MASKED_SECRET}），保留原值")
                continue
            ok, converted = _coerce_value(key, value)
            if not ok:
                skipped.append(
                    f"{group_name}.{key}: 类型不匹配（{_type_name(value)} → 期望{_expect_name(key)}），已跳过"
                )
                continue
            if group_name == "general":
                general_changes.append((key, converted))
                continue
            try:
                setattr(candidate_llm, key, converted)
            except Exception as e:
                skipped.append(f"{group_name}.{key}: 写入失败（{type(e).__name__}），已跳过")
                continue
            llm_applied += 1

    llm_data = data.get("llm")
    key = llm_data.get("llm_api_key") if isinstance(llm_data, dict) else None
    _assert_llm_secret_origin_isolated(target_config.llm, candidate_llm,
                                       key_explicitly_set=isinstance(key, str) and not is_masked(key))
    if llm_applied:
        target_config.llm = candidate_llm
    applied = llm_applied
    for key, converted in general_changes:
        try:
            setattr(target_config.general, key, converted)
        except Exception as e:
            skipped.append(f"general.{key}: 写入失败（{type(e).__name__}），已跳过")
            continue
        applied += 1
    return applied, skipped


# ────────────────────────── 变更通知（A-030-1） ──────────────────────────

# 进程内监听器：设置项被改动时挨个回调。
# 用途：llm 模块重建 client、resource 调度器调整档位等"配置一变就要跟着变"的组件。
# 说明：本项目是单窗口桌面应用，所以不做跨窗口广播（spec 里的 broadcast()
#      基于 websocket，而本项目**没有** websocket 端点了 ——
#      /ws/chat 已于 2026-10-04 删除，见 app/backend/chat.py 文件头）。
#      前端"实时生效"是靠 PUT 响应里的新值 + 页面本地应用实现的。
_change_listeners: list = []


def register_change_listener(fn) -> None:
    """注册设置变更回调 fn(category, key, value)。"""
    if callable(fn) and fn not in _change_listeners:
        _change_listeners.append(fn)


def unregister_change_listener(fn) -> None:
    """移除变更回调。"""
    if fn in _change_listeners:
        _change_listeners.remove(fn)


def notify_change(category: str, key: str, value: Any) -> None:
    """通知所有监听器。单个监听器抛异常不影响其它监听器。"""
    for fn in list(_change_listeners):
        try:
            fn(category, key, value)
        except Exception as e:
            print(f"[config] 变更监听器失败 ({category}.{key}): {type(e).__name__}: {e}")


# ────────────────────────── FastAPI 路由 ──────────────────────────

def register_config_routes(app):
    """注册通用设置路由（由 server.py 调用）。"""
    from fastapi import Depends
    from fastapi.responses import JSONResponse

    from app.backend.security import require_local_origin

    @app.get("/api/settings/general")
    async def get_general_settings():
        """获取通用设置。"""
        if HAS_PYDANTIC:
            return config.general.dict()
        return asdict(config.general)

    @app.put("/api/settings/general", dependencies=[Depends(require_local_origin)])
    async def update_general_settings(body: dict):
        """更新通用设置。"""
        from fastapi import HTTPException
        updates = {}
        for key, value in body.items():
            if key in _model_dict(config.general):
                ok, converted = _coerce_value(key, value)
                if not ok:
                    raise HTTPException(422, f"{key} 类型无效")
                updates[key] = converted
        try:
            apply_flat_updates(updates)
        except OSError as exc:
            raise HTTPException(503, _safe_client_error(exc)) from exc
        settings = _model_dict(config.general)
        return {"status": "ok", "settings": settings}

    @app.get("/api/settings/llm")
    async def get_llm_settings():
        """获取 LLM 设置。API Key 打码返回，绝不明文下发。"""
        if HAS_PYDANTIC:
            return mask_secrets(config.llm.dict())
        return mask_secrets(asdict(config.llm))

    @app.put("/api/settings/llm", dependencies=[Depends(require_local_origin)])
    async def update_llm_settings(body: dict):
        """更新 LLM 设置。

        收到 ``***`` 表示「沿用已存的 Key」而不是「把 Key 改成 ***」——
        前端拿到打码值后原样回传是很自然的事，这里必须挡住，
        否则一次普通的「改个温度」就会把用户的 Key 洗掉。
        """
        from fastapi import HTTPException

        skipped: list[str] = []
        updates = {}
        fields = _model_dict(config.llm)
        for key, value in body.items():
            if key not in fields:
                continue
            if key in _SECRET_FIELDS and is_masked(value):
                skipped.append(f"{key}: 密钥已打码（{MASKED_SECRET}），保留原值")
            else:
                updates[key] = value
        try:
            apply_flat_updates(updates)
        except (ValueError, OSError) as exc:
            raise HTTPException(400 if isinstance(exc, ValueError) else 503, _safe_client_error(exc)) from exc
        return {"status": "ok", "settings": mask_secrets(_model_dict(config.llm)), "skipped": skipped}

    # ── 本地服务空闲端口探测 ──

    @app.get("/api/settings/server-port/free")
    async def find_free_server_port(preferred: Optional[int] = None):
        """查找本机可用的空闲端口（从首选端口起按序探测）。"""
        from fastapi import HTTPException
        from core.background_service import PREFERRED_PORT, find_available_port, is_port_available

        with _CONFIG_LOCK:
            configured = getattr(config.general, "server_port", PREFERRED_PORT)
        target = preferred if preferred is not None else configured
        if type(target) is not int or not 1 <= target <= 65535:
            raise HTTPException(422, "preferred 端口必须为 1-65535 的整数")
        preferred_available = is_port_available(target)
        start = target if preferred_available else (target + 1 if target < 65535 else 1024)
        picked = target if preferred_available else find_available_port(start)
        return {
            "status": "ok",
            "port": picked,
            "preferred": target,
            "preferred_available": preferred_available,
        }

    # ── A-025-1：配置导入导出 ──

    @app.get("/api/settings/export", dependencies=[Depends(require_local_origin)])
    async def export_settings(include_secrets: str = ""):
        """导出全部配置为 JSON（A-025-1）。

        API Key 默认打码为 `***`；显式 `?include_secrets=1` 时才导出明文。
        仅允许本机同源调用，响应强制 `Cache-Control: no-store`。
        """
        from datetime import datetime  # 局部 import，避免动模块顶部

        with _CONFIG_LOCK:
            general = _model_dict(config.general)
            llm = _model_dict(config.llm)
            schema_ver = getattr(config, "schema_version", 1) or 1

        if not _truthy(include_secrets):
            llm = mask_secrets(llm)

        return JSONResponse(
            {
                "version": EXPORT_FORMAT_VERSION,
                "schema_version": schema_ver,
                "general": general,
                "llm": llm,
                "exported_at": datetime.now().isoformat(timespec="seconds"),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/settings/import", dependencies=[Depends(require_local_origin)])
    async def import_settings(request: _Request):
        """导入 JSON 配置（A-025-1）：校验 → 类型纠正 → 立即落盘 → 返回新快照。"""
        from fastapi.responses import JSONResponse

        def _bad(message: str, skipped=None, status_code: int = 400):
            return JSONResponse(
                {"status": "error", "message": message,
                 "applied": 0, "skipped": skipped or []},
                status_code=status_code,
            )

        try:
            raw = await request.body()
        except Exception as e:
            return _bad(_safe_client_error(e))

        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except UnicodeDecodeError:
            return _bad("配置文件编码不是 UTF-8，请另存为 UTF-8 后重试")
        except Exception as e:
            return _bad(_safe_client_error(e))

        if not isinstance(data, dict):
            return _bad(f"导入数据必须是 JSON 对象（实际是{_type_name(data)}）")

        with _CONFIG_LOCK:
            candidate = copy.deepcopy(config)
            try:
                applied, skipped = _apply_import(data, candidate)
            except ValueError as exc:
                return _bad(_safe_client_error(exc))
            if applied <= 0:
                detail = "；".join(str(s) for s in skipped[:3])
                msg = f"没有可应用的配置项：{detail}" if detail else "没有可应用的配置项（未知键已忽略）"
                return _bad(msg, skipped)
            if not save_config(candidate):
                return _bad("写入配置文件失败，请检查 memory_store/ 目录权限")
            if config.llm != candidate.llm:
                config.llm = candidate.llm
            for key, value in _model_dict(candidate.general).items():
                setattr(config.general, key, value)

        return {
            "status": "ok",
            "applied": applied,
            "skipped": skipped,
            "config": _config_snapshot(),
        }

    # ────────────────────────── 重置为默认（A-028-1） ──────────────────────────

    @app.post("/api/settings/reset", dependencies=[Depends(require_local_origin)])
    async def reset_settings():
        """一键恢复默认设置（A-028-1）。

        原地修改配置对象的字段，而不是重新绑定 `config` 全局——
        其他模块（server / profile / llm）可能持有对它的引用，
        重新绑定会让它们继续操作旧对象。
        """
        try:
            reset_to_defaults()
        except Exception as e:
            from fastapi.responses import JSONResponse

            return JSONResponse(
                {"status": "error", "message": _safe_client_error(e)},
                status_code=500,
            )

        if not save_config():
            from fastapi.responses import JSONResponse

            return JSONResponse(
                {"status": "error", "message": "已重置但写盘失败，请检查 memory_store/ 目录权限"},
                status_code=500,
            )

        return {
            "status": "ok",
            "message": "配置已重置为默认值",
            "config": _config_snapshot(),
        }

    # ────────────────────── 单个设置项实时更新（A-030-1） ──────────────────────

    @app.put("/api/settings/{category}/{key}", dependencies=[Depends(require_local_origin)])
    async def update_single_setting(category: str, key: str, body: dict = None):
        """更新单个设置项并立刻生效（A-030-1）。

        与整组 PUT 的区别：这里做键级校验 + 类型纠正，返回**新值**供前端立即应用，
        并通知进程内监听器（例如 llm 模块据此重建 client）。
        对密钥字段忽略 ``***`` 打码占位符覆盖，并在响应中对 ``value`` / ``previous`` 脱敏。
        """
        def _bad(message: str, status_code: int = 400):
            return JSONResponse({"status": "error", "error": message}, status_code=status_code)

        def _public_value(field_name: str, field_value: Any) -> Any:
            if field_name in _SECRET_FIELDS and field_value:
                return MASKED_SECRET
            return field_value

        if category not in ("general", "llm"):
            return _bad(f"未知配置分组：{category}（只支持 general / llm）")

        group = getattr(config, category, None)
        if group is None:
            return _bad(f"配置分组不可用：{category}")

        if not hasattr(group, key):
            return _bad(f"未知设置项：{category}.{key}")

        if not isinstance(body, dict) or "value" not in body:
            return _bad(f"请求体需要是 {{\"value\": ...}} 形式")

        value = body.get("value")
        if key in _SECRET_FIELDS and is_masked(value):
            return {
                "status": "ok",
                "category": category,
                "key": key,
                "value": MASKED_SECRET,
                "changed": False,
            }

        ok, converted = _coerce_value(key, value)
        if not ok:
            return _bad(f"{key} 需要{_expect_name(key)}，收到{_type_name(value)}")

        with _CONFIG_LOCK:
            group = getattr(config, category, None)
            if group is None:
                return _bad(f"配置分组不可用：{category}")
            old = getattr(group, key)
            if old == converted:
                # 值没变就不写盘、不通知，省得前端每次按键都触发一次 IO
                return {
                    "status": "ok",
                    "category": category,
                    "key": key,
                    "value": _public_value(key, converted),
                    "changed": False,
                }

            if category == "llm" and key in {"provider", "llm_base_url", "llm_api_key"}:
                try:
                    apply_flat_updates({key: converted})
                except ValueError as exc:
                    return _bad(_safe_client_error(exc))
                except OSError as exc:
                    return _bad(_safe_client_error(exc), status_code=500)
            else:
                setattr(group, key, converted)
                if not save_config():
                    setattr(group, key, old)
                    return _bad("保存配置失败，请检查 memory_store/ 目录权限", status_code=500)

        notify_change(category, key, converted)

        return {
            "status": "ok",
            "category": category,
            "key": key,
            "value": _public_value(key, converted),
            "previous": _public_value(key, old),
            "changed": True,
        }


def _safe_client_error(exc: Exception) -> str:
    """异常只记类型；客户端仅接收固定文案，保留已知领域校验提示。"""
    logger.warning("请求处理失败：%s", type(exc).__name__)
    if isinstance(exc, (ValueError, KeyError)):
        for message in (
            "科研项目不存在",
            "课题已归档，请先恢复再生成方案",
            "课题已归档，请先恢复再确认归类",
            "只接受 .pdf 文件",
            "model 名称不合法",
            "上传内容为空或不是 PDF",
            "内容不是 PDF（缺少 %PDF- 文件头）",
            "服务地址或来源已改变，请填写新服务的 API Key 或先清除原密钥",
            "server_port 必须为 1 到 65535 的整数",
            "auto_find_free_port 必须为布尔值",
            "progress 与 progress_path 须二选一",
            "文献材料快照无效",
            "模型输出被截断，本次方案或反馈不完整；未当作成功",
            "path 不能为空",
            "path 必须是绝对路径",
            "不是普通文件",
        ):
            if exc.args == (message,):
                return message
    return "请求处理失败，请稍后重试"


def _safe_route_errors(errors):
    """包装共享领域错误处理器，保留状态码与响应头并隐藏内部诊断。"""
    from contextlib import contextmanager
    from fastapi import HTTPException

    @contextmanager
    def guarded():
        try:
            with errors():
                yield
        except HTTPException as exc:
            raise HTTPException(exc.status_code, _safe_client_error(exc.__cause__ or exc),
                                headers=exc.headers) from exc

    return guarded
