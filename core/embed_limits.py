"""core.embed_limits —— embedding 调用**唯一**的口径。

## 为什么要有这个模块（2026-10-06 实测）

embedding 这条路上，**截断上限原本散在三个地方、三个数**：

| 位置 | 写的是什么 | 实测会怎样 |
|---|---|---|
| `indexer/pipeline.py:41` | `t[:6000]` | 6000 ≫ 实际上限，超出的一律 500 |
| `indexer/search.py:1350` | `query[:2000]` | 查询一般够短，但上限比 2000 低 |
| `scripts/papers/backfill_embeddings.py:118` | **根本没有截断** | 长块直接 500 |

⇒ 同一个值三处各写一份，其中一处压根没写。这是本项目反复治的那族
（「同一个问题几个地方各说各话」），而它的代价不是难看，是**回填静默失败**。

## 上限到底是多少（实测，不是猜的）

llama-server 会把自己的 `n_batch` 压到 `n_ubatch=512`：

    W llama_server: embeddings enabled with n_batch (2048) > n_ubatch (512)
    W llama_server: setting n_batch = n_ubatch = 512 to avoid assertion failure

于是**任何超过 512 token 的单条输入一律 500**：

    E send_error: input (601 tokens) is too large to process.

⚠ **512 是 token 不是字符**，而 token/字符比随语言变：

| 文本 | 字符/token | 512 token ≈ |
|---|---|---|
| 英文为主（真库 98.4% 是英文） | ≈ 3.4 | ≈ 1740 字符 |
| 中文 | ≈ 1.6 | ≈ 820 字符 |

⇒ **任何单一的字符上限都不可能同时对两者安全。** 拿 1700 当常量，
英文刚好、中文必然超；拿 800 当常量，中文安全、英文白白丢掉一半信息。

**所以这里用「阶梯降级」而不是一个常量**：从大到小试，第一个成功的算，
并把**最终用在哪一级**记下来交给调用方报出去。
英文块大多在第一级就过（不丢信息），中文块自己往下落。
比一刀切的常量更少丢信息，也比一刀切更诚实——**它知道自己丢了东西**。

## 错误分类：为什么不能一律当「失败」

实测这台机器上，同一个端点会返回四种完全不同的失败，
而它们的处方**互相矛盾**：

| 后端原话 | 分类 | 用户该做什么 |
|---|---|---|
| `input (601 tokens) is too large … batch size: 512` | `too_large` | 截断重试（自动） |
| `llama-server … failed to allocate Metal buffer of 4096 bytes (out of memory)` | `load_failed` | ⚠ **不是模型太大**——见下 |
| `Connection refused` | `unavailable` | 服务没起 |
| `model 'x' not found` | `unknown_model` | 拉模型 |

⚠⚠ `load_failed` 那一行是本模块存在的另一个理由。**那句
"out of memory" 是个假象** —— 实测（两条独立证据）：
`MTLCreateSystemDefaultDevice()` 返回 NULL、`llama-server --list-devices`
一个 Metal 设备都没有。设备为 NULL 时每次缓冲分配都立刻失败，
于是 llama.cpp 把最后一次**极小的**分配（4096 字节）连同 "out of memory"
一起报出来。

⇒ 「模型太大 / 内存不够 / 量化没配好」这一整族解释全都自洽，
**而它们全是错的**。健康检查必须能把它认出来，否则会去教用户
调一个根本不用调的参数。
"""
from __future__ import annotations

import http.client
import io
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import List, Optional, Sequence, Tuple
import logging
logger = logging.getLogger(__name__)

# ── 阶梯：每一级是一个**字符**上限（不是 token） ──────────────────
#
# 顺序刻意「大 → 小」：绝大多数英文块在头两级就过，不丢信息；
# 中文/超长块自己往下落。**不要**把它改成一个常量 ——
# 理由见模块 docstring 里 token/字符比那三行。
TRUNCATION_LADDER: Tuple[int, ...] = (8000, 2000, 800, 500)

# 送出去之前的硬上限：防止有人把整本书塞进 prompt。
HARD_INPUT_CHARS = 8000


# ── 超时预算（2026-10-07 加：原来 8 / 120 写死在调用点） ────────────────
#
# ⚠⚠ 这两个数**曾是散落在调用点的字面量**，而它们的代价不在「等得久」，
# 而在「等多久决定了一整轮任务能不能跑完」。
#
# 实测（2026-10-07 抓取被中止）：`--max-fulltext 40` 跑了 **1h18m**，
# 时间账完全对得上：
#
#     40 篇 × (detect 8s + embed_one 单条 timeout=120s) ≈ 85 分钟
#
# 后端被 kill 之后每个请求都等满超时，而 `_embed()` 在 `pipeline.py`
# 侧是**逐篇**调的 ⇒ 同一个确定性失败被**重新付了 40 次学费**。
# 其中 8s 那一档只在 `detect_backend` 走完 HTTP 超时时才发生；
# `Connection refused` 本身是立刻返回的，所以最贵的是那 120s。
#
# ⇒ 有了失败短路（`_FAIL_STREAK`）之后，正常情况下只付**一次**；
#   这两个预算变成**兜底**：决定「那一次」要等多久。可配是为了让
#   慢机器/大模型能调宽，快机器能调窄，而不必改代码。
def _env_int(name: str, default: int) -> int:
    """读一个正整数环境变量。**读坏不抛**，退回默认值。

    ⚠ 读坏必须退回默认而不是抛：本模块在**最不该崩的时候**被调
    （后端已经出问题了），在这里抛一个 `ValueError` 会把真正的
    根因换成一条看不懂的报错 —— 与「缺失不解析成默认值」同族，
    但方向相反：这里**有**可用默认值，凭什么不用。
    """
    raw = os.environ.get(name, "")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    return n if n > 0 else default


def detect_timeout(default: int = 8) -> int:
    """`detect_backend` 的 HTTP 超时（秒）。`PAPER_EMBED_DETECT_TIMEOUT` 覆盖。"""
    return _env_int("PAPER_EMBED_DETECT_TIMEOUT", default)


def embed_timeout(default: int = 120) -> int:
    """`embed_one` 单条请求的超时（秒）。`PAPER_EMBED_TIMEOUT` 覆盖。"""
    return _env_int("PAPER_EMBED_TIMEOUT", default)


def store_dtype(default: str = "fp32") -> str:
    """**新写入** `embeddings.vector` 的精度。`PAPER_EMBED_STORE_DTYPE` 覆盖。

    ## ⚠⚠⚴ 2026-10-15 加：此前**两条实时入库路都硬编码 fp32**

    `indexer/pipeline.py::_vec_blob` 原来是
    `struct.pack("%df" % len(vec), *vec)` —— 没有参数、没有开关。
    而 `scripts/papers/backfill_embeddings.py --store-dtype` **只管回填那一条路**。

    ⇒ 后果：**只迁存量、不接写入路径，收益会被每晚写回来。**
    ⚠ 实测印证：2026-10-15 05:46 那一轮抓取新增 **7,274 条**向量，
      抽样 2,000 条**全部 4096 B（fp32）**；那一轮库长了 **95.9 MiB**。

    ## 为什么默认仍是 fp32

    这是**行为不变**的默认值。存量迁移是破坏性操作、要单独拍板；
    ⚗ 把默认值改掉会让「不做什么」也变成一次精度取舍。
    ⇒ 要压增速就显式设 `PAPER_EMBED_STORE_DTYPE=fp16`。

    ## 为什么能混着存

    `embeddings` 表**没有 dtype 列**，读路径靠
    `core/embed_codec.blob_dtype` **按 blob 长度**判定
    ⇒ fp32/fp16 混存是合法的，不必先迁完再开写入。
    """
    raw = (os.environ.get("PAPER_EMBED_STORE_DTYPE") or "").strip().lower()
    if not raw:
        return default
    from core.embed_codec import FP16, FP32
    if raw in (FP32, FP16):
        return raw
    # ⚠ 读坏退回默认（与 `_env_int` 同一约定，见那里的理由）。
    # ⚠⚠ **但它是静默的** —— 拼错变量名会安静地按 fp32 写。
    # ⇒ 判据 S4 把「写错值 ⇒ 仍是 fp32 且不抛」钉住，别把它改成抛。
    return default


def clip(text: str, limit: int) -> str:
    """截到 `limit` 字符。**保留开头**（embedding 里开头信息密度最高）。"""
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit]


def is_too_large(msg: str) -> bool:
    """后端是不是在说「这条太长了」。

    ⚠ 匹配的是**实测到的那一句**，不是猜的措辞。
    换 ollama / llama.cpp 版本后措辞可能变，所以这里同时认
    「长度类」的两种说法，且**故意不认** `out of memory`
    —— 那句是 GPU 崩溃的伪装（见模块 docstring），
    按它去截断会把「GPU 不可用」误报成「文本太长」，两件事的处方完全相反。
    """
    m = (msg or "").lower()
    return (
        "too large" in m
        or "batch size" in m
        or "n_ubatch" in m
        or "exceed" in m and "context" in m
        or "context length" in m
    )


def _body_of(exc: BaseException) -> str:
    """取异常里带的后端原话，**读一次，缓存**。

    ⚠⚠ 2026-10-06 修（判据撞出来的真 bug）：
    `urllib.error.HTTPError` 的响应体是**一次性流**。
    原实现里 `embed_one` 先调 `error_text(e)`（读完）再调
    `classify_error(e)`（再读 ⇒ 拿到空串）⇒ 分类恒为 `other` ⇒
    **阶梯降级在生产里一次都不会触发**，超长文本永远直接失败。
    判据是这么抓到的：假后端抛一个带「too large」正文的 HTTPError，
    实测「阶梯降级后应当成功」判红。

    ⇒ 所以两处必须共用这一次读取的结果。
    """
    cached = getattr(exc, "_embed_limits_body", None)
    if cached is not None:
        return cached
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:                      # noqa: BLE001
            body = str(getattr(exc, "reason", "") or "")
    elif isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", exc)
        # ⚠ `str(ConnectionRefusedError())`（无参）是**空串** ——
        #   `ConnectionRefusedError` 只在 repr 里有。所以必须带上类型名，
        #   否则「服务没起」会被归成 `other`。
        body = "%s: %s" % (type(reason).__name__, reason)
    else:
        body = str(exc)
    body = body[:400]
    try:
        setattr(exc, "_embed_limits_body", body)
    except Exception as _exc:                          # noqa: BLE001 —— 缓存失败无害
        logger.debug("Ignored error in %s: %s", __name__, _exc)
    return body


def classify_error(exc: BaseException) -> str:
    """把一次 embedding 失败归到六个类之一。

    `too_large` / `load_failed` / `unavailable` / `unknown_model` /
    `bad_response` / `other`

    ⚠ **任何无法归类的都不许渲染成「模型太大」**。
    拿不到原因就说拿不到原因 —— 本项目通则「缺失不解析成默认值」。
    """
    m = _body_of(exc).lower()

    if is_too_large(m):
        return "too_large"
    # ⚠ 顺序要紧：out-of-memory 那句**也**可能出现在别处，
    #   但只要伴随 Metal / buffer / backend 的字样，就是「模型加载失败」，
    #   不是「这条文本太长」。
    if ("out of memory" in m and ("metal" in m or "buffer" in m
                                  or "backend" in m or "mtl" in m)) \
            or "failed to load" in m or "error loading model" in m \
            or "llama-server process has terminated" in m:
        return "load_failed"
    if "connection refused" in m or "connectionreset" in m \
            or "cannot connect" in m or "urlerror" in m \
            or "failed to establish" in m or "errno 111" in m \
            or "econnrefused" in m or "refused" in m:
        return "unavailable"
    if "not found" in m and "model" in m:
        return "unknown_model"
    if "embedding" in m and ("keyerror" in m or "not in" in m or "list index" in m):
        return "bad_response"
    return "other"


def error_text(exc: BaseException) -> str:
    """取后端给的那句原话（不是我们自己编的概括）。"""
    return _body_of(exc)


def looks_like_gpu_failure(msg: str) -> bool:
    """这句「out of memory」是不是**GPU 崩了**的伪装。

    ⚠⚠ 这一条是本模块最要紧的判据，因为它挡的是最贵的一次误导。

    实测（两条独立证据互相印证）：
      · 自编 ObjC 探针：`MTLCreateSystemDefaultDevice()` → **NULL**
      · `llama-server --list-devices`：**一个 Metal 设备都没有**
      · ollama 自己的日志：`total_vram="0 B"`（它知道没有 GPU）

    设备为 NULL 时每一次 buffer 分配都立刻失败，llama.cpp 把**最后一次、
    极小的**分配（4096 字节）连同 "out of memory" 一起报出来 ⇒
    「模型太大」「内存不够」「量化没配好」这一整族解释全都自洽，
    **而它们全是错的**。用户会去调一个根本不用调的参数（换小模型、
    调 `num_ctx`、换量化），全部无效，而真正的原因一次也没被说中。

    ⇒ 命中时**必须**说「这是 GPU 分配失败，不是模型太大」，并把
      「可换更小的模型」这条路明确否掉。
    """
    m = (msg or "").lower()
    gpu_words = ("metal", "mtl", "ggml_backend_metal", "mps", "cuda", "vram")
    oom = ("out of memory" in m or "failed to allocate" in m
           or "unable to allocate" in m)
    return oom and any(w in m for w in gpu_words)


def _loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


@contextmanager
def open_embed_request(req: urllib.request.Request, *, timeout: float):
    """Open embedding HTTP requests directly on loopback and use the configured opener elsewhere."""
    url = req.full_url
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or host is None or not _loopback_host(host):
        with urllib.request.urlopen(req, timeout=timeout) as response:
            yield response
        return

    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    connection_type = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(host, parts.port, timeout=timeout)
    try:
        connection.request(req.get_method(), target, body=req.data, headers=dict(req.header_items()))
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                body = io.BytesIO(response.read())
                raise urllib.error.HTTPError(url, response.status, response.reason, response.headers, body)
            yield response
    except urllib.error.HTTPError:
        raise
    except (OSError, http.client.HTTPException) as error:
        raise urllib.error.URLError(error) from error
    finally:
        connection.close()


def _post(url: str, payload: dict, timeout: int):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with open_embed_request(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


@dataclass
class Backend:
    """认出 base 上跑的是哪一种推理后端。

    ⚠ 为什么必须**先认出后端**再发请求：两种后端的端点与载荷形状都不同，
    而它们的失败信息长得极像。

    实测（2026-10-06）：
    | | ollama | llama-server |
    |---|---|---|
    | 模型清单 | `/api/tags` 200 | `/api/tags` **404** |
    | 健康 | — | `/health` 200 |
    | 清单 | `/api/tags` | `/v1/models`（报的是**文件路径**不是模型名） |
    | embedding | `/api/embeddings` + `{"prompt"}` | `/v1/embeddings` + `{"input":[..]}` |
    """
    kind: str                       # ollama / llama-server / unavailable / other
    endpoint: str = ""
    oai: bool = False
    models: List[str] = None       # type: ignore[assignment]
    model_listing: str = "names"   # names（ollama）| paths（llama-server）
    error: Optional[str] = None

    def __post_init__(self) -> None:
        if self.models is None:
            self.models = []


def detect_backend(base: str, timeout: int = 8) -> Backend:
    """认出 base 上是 ollama 还是 llama-server，并给出该用哪个端点。

    ⚠⚠ 这一步的存在理由是本轮撞到的一个真 bug：
    只打 `/api/tags`（ollama 专属）+ `except Exception` 一把抓，
    在一个**活着的** llama-server 上拿到 404 ⇒ 报「连不上」。

    ⇒ **连上了却报「连不上」**。处方（去起服务）会把用户带到完全错误的方向，
    而真因（你打的不是这种后端的口）一个字都没被说中。
    """
    def _get(path: str):
        req = urllib.request.Request(base + path)
        with open_embed_request(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    # ① 先试 ollama
    try:
        tags = _get("/api/tags")
        return Backend("ollama", "/api/embeddings", False,
                       [m.get("name", "") for m in tags.get("models", [])],
                       "names")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return Backend("unavailable", error="%s /api/tags 回了 HTTP %d"
                                           % (base, e.code))
    except urllib.error.URLError as e:
        return Backend("unavailable",
                       error="连不上 %s：%s" % (base, getattr(e, "reason", e)))

    # ② 不是 ollama —— 试 llama-server
    try:
        _get("/health")
    except urllib.error.URLError as e:
        return Backend("unavailable",
                       error="连不上 %s：%s" % (base, getattr(e, "reason", e)))
    except urllib.error.HTTPError as e:
        return Backend("other", error="%s 连上了但既不是 ollama 也不是 "
                                       "llama-server（/health 回了 HTTP %d）"
                                       % (base, e.code))
    models: List[str] = []
    try:
        mm = _get("/v1/models")
        models = [m.get("name", "") for m in mm.get("models", [])]
    except Exception as _exc:                          # noqa: BLE001 —— 拿不到清单不致命
        logger.debug("Ignored error in %s: %s", __name__, _exc)
    return Backend("llama-server", "/v1/embeddings", True, models, "paths")


def model_present(be: Backend, model: str) -> tuple:
    """模型在不在。返回 `(在不在, 理由)`。

    ⚠ **口径按后端分**：
      · ollama 的 `/api/tags` 给的是**模型名**（`bge-m3:latest`），按名匹配；
      · llama-server 的 `/v1/models` 给的是**文件路径**（实测就是那条 blob 路径），
        按名匹配必然失配 ⇒ 那一边改成「服务能起就说明模型已加载」。
    把 ollama 的口径套到 llama-server 上，会得到一句「模型不在」，
    而它就在那儿加载着 —— 「缺失不解析成默认值」的又一形态。
    """
    if be.model_listing == "paths":
        return True, "llama-server 已在加载 %s（它报的是文件路径，按名匹配会失配）" \
                     % (be.models[0] if be.models else "某个模型")
    base_names = {n.split(":")[0] for n in be.models}
    if model.split(":")[0] in base_names:
        return True, ""
    return False, ("模型 %r 不在 ollama 里（已装：%s）—— 先 `ollama pull %s`"
                   % (model, "、".join(be.models) or "无", model))


# ── 失败短路：同一个确定性失败不许被重新付学费（2026-10-07） ────────────
#
# ⚠⚠ 这一段是被**实测卡死的 1h18m** 逼出来的，不是预防性优化。
#
#   后端被 kill → 抓取 `--max-fulltext 40` 跑了 1h18m 被中止，
#   时间账：40 篇 × (detect 8s + embed_one timeout=120s) ≈ 85 分钟。
#
# 而 `_embed()` 是**逐篇**调的（`db/arxiv_source.py` 每篇一次），
# 于是「服务没起」这个**完全确定**的事实被重新验证了 40 次。
#
# ⚠⚠ **为什么不能缓存「成功」**（成功本来就更该缓存）：
#   成功是**廉价**的（一次 HTTP 200，毫秒级），而且后端形态可能变
#   （ollama ↔ llama-server 换端口），缓存成功会把**形状**也冻住。
#   失败则是**昂贵**的（一次要等满超时）—— 这正是要短路的那一类。
#
# ⚠⚠ **为什么 TTL 不能省**（省了就是下一个 bug）：
#   永久缓存失败 = 后端起来之后**永远**降级，且没有任何东西会说这件事。
#   实测踩过同族：CLAUDE.md 记的「`degradation` 块发的是从未被测量的
#   默认值」—— 报一个**没人测量过**的状态，比不报更坏。
#   ⇒ 失败记忆**必须**过期，过期后重新探测，这样后端恢复能被看见。
_FAIL_STREAK: dict = {}
_FAIL_LOCK = threading.Lock()

#: 失败记忆的存活时间（秒）。默认 60s：足够覆盖「一批几十篇」的
#: 连续调用，又短到后端起来之后一两分钟内就能重新认到。
FAIL_TTL_SECONDS = 60.0


def note_backend_failure(base: str, reason: str) -> None:
    """记住「这个 base 刚刚失败过」，让后续调用立刻短路。"""
    with _FAIL_LOCK:
        _FAIL_STREAK[base] = (time.monotonic(), str(reason or "")[:200])


def recent_backend_failure(base: str, ttl: float = FAIL_TTL_SECONDS) -> str:
    """返回最近一次失败的原因；没有记录或已过期则返回空串。

    ⚠ TTL **过期即失效**：这是「后端恢复后能重新认到」的唯一出口。
    没有它，一次失败就会把整个进程永久钉在降级态。
    """
    with _FAIL_LOCK:
        hit = _FAIL_STREAK.get(base)
        if not hit:
            return ""
        at, reason = hit
        if time.monotonic() - at >= ttl:
            del _FAIL_STREAK[base]
            return ""
        return reason


def clear_backend_failures(base: Optional[str] = None) -> None:
    """清掉失败记忆。判据与手工排障用（`base=None` 清全部）。"""
    with _FAIL_LOCK:
        if base is None:
            _FAIL_STREAK.clear()
        else:
            _FAIL_STREAK.pop(base, None)


class BackendShortCircuit(RuntimeError):
    """「这台机器刚刚失败过，本轮不再重探」。

    ⚠ 必须是**异常**，不能是返回 `None`：调用方（`pipeline._embed`）
    现在的降级逻辑是 `except Exception ⇒ 纯全文索引`，返回 `None`
    会被当「成功但没有向量」，那是本项目最贵的那类假绿。
    """


def guard_backend(base: str, reason: str = "") -> None:
    """短路守卫：刚失败过就立刻抛，**不发一次请求**。

    `reason` 是**这次**调用自己看到的失败（可能为空，例如调用方只是想
    问一句「这台还失败着吗」）。缓存里的原因优先，因为它更接近根因。
    """
    cached = recent_backend_failure(base) or reason
    if cached:
        raise BackendShortCircuit(
            "embedding 后端 %s 刚刚失败过（%s）—— 本轮不再重探；"
            "后端起来后 %s 秒内自动重认（或调 clear_backend_failures）"
            % (base, cached, int(FAIL_TTL_SECONDS)))


def embed_one(
    url: str,
    model: str,
    text: str,
    timeout: int = 120,
    ladder: Sequence[int] = TRUNCATION_LADDER,
    oai: bool = False,
    base: Optional[str] = None,
) -> Tuple[Optional[List[float]], int, str]:
    """取一条向量。**沿阶梯降级**，直到某一级不报「太长」。

    Args:
        oai: 端点形状。
            · `False`（默认）= ollama 原生 `/api/embeddings`：
              发 `{"model","prompt"}`，取 `["embedding"]`。
              **项目的三个调用点都用这一种**（`pipeline` / `search` / `backfill`）。
            · `True` = OpenAI 兼容 `/v1/embeddings`：
              发 `{"model","input":[文本]}`，取 `["data"][0]["embedding"]`。

    ⚠ `oai=True` 不是洁癖：**这正是「用有限资源跑」的落点** ——
      没 GPU 时 llama-server 的 `--device none` 是个能用的 CPU 后端，
      而它只认 `/v1/embeddings` + `input`。
      实测踩过：把 ollama 的 `{"prompt": ...}` 发给 llama-server 的
      `/v1/embeddings`，它回 400 `must be provided` ——
      **而 400 不是「太长」，所以阶梯立刻停止，错误原样透出去**。
      这行为是对的；错的是我选了错的那对形状。

    Returns:
        `(vector, clipped_at, err)`：
        · `vector` 非 None ⇒ 成功；`clipped_at` 是**实际用掉的字符上限**
          （0 = 原样送出去，没截断）
        · `vector` 为 None ⇒ 失败；`clipped_at` 记最后一级，
          `err` 是**后端原话**

    ⚠⚠ 2026-10-07：这里接上了**失败短路**（`guard_backend` / `note_backend_failure`）。
    没有它时，逐篇调用方（`db/arxiv_source.py` 每篇一次）会把同一个
    确定性失败重新付一次满额超时 —— 实测 40 篇拖成 **1h18m**。
    两条规则缺一不可：
      · **成功 ⇒ 清记忆**：后端恢复了就别再短路（否则 TTL 内仍降级）；
      · **只有「后端级」失败才记**：`too_large` 是**这条文本**的毛病，
        拿它去污染 base 级记忆，会让一条长块把后面所有篇一起拖下水。
    """
    ladder = tuple(l for l in ladder if l > 0) or (HARD_INPUT_CHARS,)
    # ⚠ `base` 由调用方给（它手里有 `detect_backend` 用的那个真 base）；
    # 从 url 反推只是兜底 —— 反推出来的字符串一旦与真 base 漂移，
    # 失败记忆就会**记到另一个 key 上**，短路对真端点不生效。
    if not base:
        base = url.rsplit("/", 1)[0] if "/" in url else url
    guard_backend(base)                     # 刚失败过 ⇒ 不发这一次请求
    last_err, last_limit = "", 0
    for limit in ladder:
        body = clip(text, limit)
        payload = ({"model": model, "input": [body]} if oai
                   else {"model": model, "prompt": body})
        try:
            d = _post(url, payload, timeout)
            if oai:
                data = d.get("data") or []
                vec = data[0].get("embedding") if data else None
            else:
                vec = d.get("embedding")
            if not vec:
                return None, limit, "后端没返回 embedding 字段"
            # ⚠⚠ 2026-10-07：这一行**当前在行为上不可被独立观测**，如实记下。
            #
            # 变异台架把「删掉它」判成**仍绿**，而且那个绿是**对的**：
            #   · 记忆未过期 ⇒ `guard_backend` 先抛，成功路径根本走不到；
            #   · 记忆已过期 ⇒ `recent_backend_failure` 在**读的那一刻**
            #     就已经 `del` 了 ⇒ 这里的 clear 是空操作。
            # ⇒ 两条路都到不了「成功时清掉一条还在的记忆」这个状态。
            #
            # **保留它而不是删掉**，理由：它防的是**未来**的一种改动 ——
            # 若 TTL 语义变了（比如读时不再顺手删），或守卫改成「失败时
            # 才看记忆」，那么成功后残留一条未过期的失败记忆会让
            # **后续每一次调用都被短路**，哪怕后端已经完全健康。
            # 这一行是那个场景的唯一防线。
            #
            # ⇒ 所以它没有判据能直接测到，**这一点必须写明**，
            #   否则下一个人会当它是死代码删掉（而它防的场景是真的）。
            clear_backend_failures(base)     # 成功 ⇒ 别再短路
            return list(vec), limit, ""
        except Exception as e:                  # noqa: BLE001 —— 逐类分派
            last_err = error_text(e)
            last_limit = limit
            kind = classify_error(e)
            if kind != "too_large":
                # 不是「太长」⇒ 再截也没用，立刻放弃，
                # 免得把「GPU 崩了」重试四次之后报成「文本太长」。
                # ⚠ 且这是**后端级**故障（连不上 / 加载失败 / 找不到模型），
                #   但 `unknown_model` 仅代表当前模型缺失，不应短路同地址其他有效模型。
                if kind != "unknown_model":
                    note_backend_failure(base, "%s: %s" % (kind, last_err))
                break
    return None, last_limit, last_err
