"""统一降级管理（G-008）：五类故障探测 + 状态机 + 自动恢复。

降级矩阵：
    LLM 不可用      → RULE_ONLY（规则路由）
    embedding 不可用 → KEYWORD_RETRIEVAL（FTS5 全文）
    网络断          → OFFLINE（用本地库）
    磁盘 < 2GB      → READONLY（停写）
    内存 < 4GB      → LOW_MEMORY（降载）
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


class Mode(str, Enum):
    # ⚠⚠⚠ 2026-10-07 新增。**「没探测过」不是「正常」。**
    #
    #   实测：本文件声称探测五类故障，但**生产里一条探测都没跑**
    #     · `core/degradation_matrix.py::start_background_probe`
    #       —— 全仓只有 `tests/g9/` 调它
    #     · 本文件的 `probe_llm/probe_disk/probe_memory`
    #       —— 全仓没有生产调用方
    #   ⇒ `STATE_DEG` 的五个布尔从进程启动到进程结束都是
    #     **dataclass 的默认值 True**，从没被任何一次测量改过。
    #
    #   自然实验（2026-10-07，本机无 ollama）：
    #       /health → {"mode":"normal","llm":true,"embedding":true,…}
    #   同一时刻实测 ollama `URLError` 不可用。
    #   ⇒ `/health` 在**发布从未被测量的字段**，而它是健康端点。
    #
    #   与本仓 `core/health.py::get_health_summary` 的既有词汇一致：
    #   那边早有 `healthy/degraded/unhealthy/**unknown**` 四态，
    #   只有这边缺 `unknown`。⇒ 补上，用同一套词。
    UNKNOWN = "unknown"
    NORMAL = "normal"
    RULE_ONLY = "rule_only"
    KEYWORD_RETRIEVAL = "keyword_retrieval"
    OFFLINE = "offline"
    READONLY = "readonly"
    LOW_MEMORY = "low_memory"


#: 五个被探测的组件。⚠ 显式列出来，而不是用 `hasattr` 兜 ——
#:   `hasattr` 会把 `_probed` / `_lock` 这类内部字段也算成「组件」。
COMPONENTS = ("llm", "embedding", "network", "disk_ok", "memory_ok")

#: **设计上不会被后台线程主动探测**的腿（2026-10-07）。
#:
#: `network` 为什么不主动探：
#:   · 实测全仓有 **58 个文件**会出网（`skills/network/web_search.py`、
#:     `db/arxiv_source.py`、`skills/research/arxiv_search.py` …），
#:     **没有单一入口**可以挂一个统一的「成功/失败」上报；
#:   · 每 30 秒主动往外打一次，等于替用户消耗网络与对方的限流额度。
#: ⇒ 所以它只能**被动**测：哪条出网操作真的成功了 / 失败了，
#:   由那一侧调 `report_success("network")` / `report_failure("network")`。
#:   在那之前它是「不知道」，而不是「好」。
#:
#: ⚠ 与 `llm` / `embedding` 的区别：那两条有**便宜的本地探针**
#:   （打 `/api/tags`，不起推理、不烧 token），所以能主动测。
NOT_AUTO_PROBED = frozenset({"network"})


@dataclass
class DegradationState:
    # ⚠⚠ 下面五个默认值 `True` 的含义是「**还没被测出故障**」，
    #   **不是**「已验证健康」。`snapshot()` 不会再把它们直接当健康发出去 ——
    #   详见 `probed` 与 `snapshot()` 的注释。
    llm: bool = True
    embedding: bool = True
    network: bool = True
    disk_ok: bool = True
    memory_ok: bool = True
    #: 真正**测过**的组件。⚠ 空集 = 一条探测都没跑过。
    probed: set = field(default_factory=set)
    #: 本次配置下**测不了**的腿（远端 provider / 非 loopback 的 embedding
    #: 后端 / `NOT_AUTO_PROBED` 里的腿）。
    #: ⚠ 它与 `probed` 分开记：一个是「测了、结果是好」，
    #:   一个是「测不了」—— 后者**不是**前者。
    not_applicable: set = field(default_factory=set)
    #: ⚠ 2026-10-07 新增：`not_applicable` 的**原因**。
    #:
    #: 原来 `mark_not_applicable(component, reason)` 把 `reason` 接了**直接扔掉** ——
    #: 「旋钮接了不生效」那一族：调用方认真写了「远端 provider 或配置读不到」，
    #: 存下来却只有 `{'llm', 'network'}`，读者无从行动。
    _na_reasons: Dict[str, str] = field(default_factory=dict)
    #: ⚠⚠ **最近一次探测的原始观测**（2026-10-07）。
    #:
    #: 为什么必须单独记：防抖阈值让标志位 `self.llm` 等到**连续 2 次**
    #: 失败才翻。而在此之前它仍是默认值 `True` ——
    #: 于是 `snapshot()` 若直接读标志位，就会把
    #: 「刚探测失败、还没到阈值」渲染成 **「它是健康的」**。
    #:
    #: ⇒ 本轮实测当场撞上：`probe_once()` 报 `embedding: true`，
    #:   而同一时刻 `curl 127.0.0.1:11434` 是 `Connection refused`。
    #:
    #: ⇒ 分工：**快照报最后一次观测**（这一次到底通没通），
    #:   **`mode` 用阈值后的标志位**（要不要切换降级模式）。
    #:   两者答的不是同一个问题。
    _last_ok: Dict[str, bool] = field(default_factory=dict)
    _fail_counts: Dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def is_probed(self, component: str) -> bool:
        return component in self.probed

    @property
    def mode(self) -> Mode:
        """当前生效的降级模式。

        ⚠⚠ **判定顺序是「先报已测出的故障，再谈未知的」**：

        * 已测出故障 ⇒ 直接给那个模式。哪怕还有别的组件没测过 ——
          那也是**如实**的：LLM 确实挂了，正在走规则路由。
          此时报 `unknown` 会把一个真实的降级**藏起来**。
        * 一个故障都没测出，但**没测全** ⇒ ``UNKNOWN``。
          这是 2026-10-07 修的那一处：原来无条件 `return NORMAL`。
        * 五个**全测过**且都没故障 ⇒ `NORMAL`，这时它才真的是
          「已验证一切正常」。
        """
        if not self.disk_ok:
            return Mode.READONLY
        if not self.memory_ok:
            return Mode.LOW_MEMORY
        if not self.llm:
            return Mode.RULE_ONLY
        if not self.network:
            return Mode.OFFLINE
        if not self.embedding:
            return Mode.KEYWORD_RETRIEVAL
        # ⚠⚠ 2026-10-07 改：判定从「五个**全**测过」放宽到
        #   「**能测的都测过**」。
        #
        #   原来要求 COMPONENTS 全部在 `probed` 里才给 NORMAL ——
        #   而 `network` 没有探针（见 NOT_AUTO_PROBED），
        #   ⇒ 那条规则让 `mode` **永远**是 UNKNOWN，功能等于没有。
        #   「一个永远为假的判据」比「一条过严的判据」更坏：
        #   它不报错，只是永远不给答案。
        #
        #   ⇒ 现在：每条腿必须落在 `probed ∪ not_applicable` 里。
        #     落在 `not_applicable` 的腿在 `snapshot()` 里报 `null`，
        #     **不当成健康**——「测不了」仍然如实显示为「测不了」。
        if any(c not in self.probed and c not in self.not_applicable
               for c in COMPONENTS):
            return Mode.UNKNOWN
        return Mode.NORMAL

    def report_failure(self, component: str, threshold: int = 2) -> None:
        """连续 threshold 次失败才降级（防单次抖动误判）。"""
        # ⚠ `component not in COMPONENTS` 取代原来的 `not hasattr(self, …)`。
        #   `hasattr` 对 `probed` / `_lock` 也返回 True ——
        #   那是内部字段，不是可探测的组件。
        if component not in COMPONENTS:
            return
        with self._lock:
            # ⚠⚠ 记「测过」。**测出故障**也是测过 ——
            #   只在这里不加 probed 的话，一次真实失败之后
            #   mode 仍会报 unknown，把已发生的降级藏起来。
            self.probed.add(component)
            self._last_ok[component] = False
            n = self._fail_counts.get(component, 0) + 1
            self._fail_counts[component] = n
            if n >= threshold:
                setattr(self, component, False)

    def report_success(self, component: str) -> None:
        """一次成功即恢复该组件。"""
        if component not in COMPONENTS:
            return
        with self._lock:
            self.probed.add(component)
            self._last_ok[component] = True
            self._fail_counts[component] = 0
            setattr(self, component, True)

    def snapshot(self) -> Dict[str, object]:
        """健康快照。

        ⚠⚠⚠ **2026-10-07：没探测过的组件一律给 `None`，不给 `True`。**

        「一条探测都没跑过」与「探测过、确认健康」是**两件事**，
        而原来两者渲染出来**完全一样**（都是 `true`）。
        ⇒ `/health` 于是发布一组从未被测量的字段，
          而它恰恰是**健康端点** ——
          这是本项目最不该出现的那类：设备在报自己没量过的东西。

        `None` 与本仓其它地方的纪律一致（语料指纹的 `searchable=?`、
        `meta=?`、「读不到」与「0」必须分开）：
        **读不到绝不能渲染成好**。

        另加 `probed` 字段列出真正测过的组件 ——
        有了它，读者不必靠猜就能知道上面那些 `None` 是「没测」而不是「坏了」。
        """
        return {
            "mode": self.mode.value,
            # ⚠⚠ 读 `_last_ok`（最近一次原始观测），**不读** `getattr(self, c)`
            #   —— 后者带防抖阈值，会把「刚失败、还没到阈值」说成健康。
            **{c: self._last_ok.get(c) for c in COMPONENTS},
            "probed": sorted(self.probed),
            "not_applicable": sorted(self.not_applicable),
            # ⚠ 2026-10-07 补：`not_applicable` 只说「测不了」，
            #   不说**为什么**测不了 —— 而「为什么」才是用户能行动的部分。
            "not_applicable_reason": dict(self._na_reasons),
        }


STATE_DEG = DegradationState()


#: 只有这些 provider 能用「打个 HTTP 端点」判断存活。
#: ⚠ `ollama` / `local` 是**本地**服务，`/api/tags` 是个真实存在的
#:   便宜端点（不起推理、不烧 token）。
LOCAL_LLM_PROVIDERS = frozenset({"ollama", "local"})


def llm_probe_target() -> Optional[str]:
    """这次该不该探测 LLM？该的话返回要打的 URL，不该返回 ``None``。

    ⚠⚠⚠ **2026-10-07 新增。修的是「接上探测线程就会制造新假警报」**。

    原来的 `probe_llm()` 把 `http://localhost:11434` **写死**，
    而那只是 **ollama** 的地址。本机实配是 `provider=openai`
    （MiniMax-M3，走远端 API）⇒

    ⇒ 一旦把 `background_probe()` 接上，**每一个用 API 供应商的用户**
      都会每 30 秒打一次没人监听的 localhost:11434，连挂两次后
      `mode` 永久变成 `rule_only` ——
      **而他的 LLM 好好的**。
      那是把一个「没测过」换成一句**确凿的谎报**，比原来更糟。

    ⇒ 所以这里先问「这条腿能不能被便宜地测」：
      · `ollama` / `local` ⇒ 本地端点，可以测
      · 其余（openai / anthropic / …）⇒ **不测**
        每 30 秒打一次付费 API 会烧额度、会撞限流，
        而网络抖一下就误降级 —— 三条都是坏处，没有一条好处。
        不测就**如实不测**：`return None` ⇒ 调用方不改状态、不记 probed
        ⇒ `snapshot()` 给 `llm: None`、`mode` 不会误报 `RULE_ONLY`。
      · 读不到配置 ⇒ 同样不测。**「不知道用哪个 provider」
        推不出「该打 localhost」。**
    """
    try:
        from app.backend.config import load_config
        llm = load_config().llm
        provider = str(getattr(llm, "provider", "") or "").strip().lower()
    except Exception:
        return None
    if not provider:
        return None
    if provider not in LOCAL_LLM_PROVIDERS:
        return None
    base = str(getattr(llm, "llm_base_url", "") or "").strip().rstrip("/")
    return (base or "http://localhost:11434")


def _cancelled(stop_event: Optional[threading.Event]) -> bool:
    return stop_event is not None and stop_event.is_set()


def _probe_http(url: str, timeout: float, stop_event: Optional[threading.Event],
                allow_health: bool = False) -> bool:
    """便宜的可达性探测；只在 Ollama 端点 404 时尝试 llama-server 健康端点。"""
    import urllib.error
    import urllib.request
    paths = ("/api/tags", "/health") if allow_health else ("/api/tags",)
    for path in paths:
        if _cancelled(stop_event):
            return False
        try:
            endpoint = url.rstrip("/") + path
            if allow_health:
                from core.embed_limits import open_embed_request
                with open_embed_request(urllib.request.Request(endpoint), timeout=timeout):
                    return True
            with urllib.request.urlopen(endpoint, timeout=timeout):
                return True
        except urllib.error.HTTPError as error:
            error.close()
            if path != "/api/tags" or error.code != 404:
                return False
        except Exception:
            return False
    return False


def _publish_probe(component: str, ok: bool,
                   stop_event: Optional[threading.Event]) -> None:
    # 和停止事件在同一把锁下发布，停止后到达的结果不改写单例。
    with _PROBE_LOCK:
        if _cancelled(stop_event):
            return
        if ok:
            STATE_DEG.report_success(component)
        else:
            STATE_DEG.report_failure(component)


def probe_llm(base_url: Optional[str] = None, timeout: float = 3,
              stop_event: Optional[threading.Event] = None) -> bool:
    """探测 LLM 可达性。**不探测时返回 False 且不改任何状态。**

    ⚠ 返回 False 有两种完全不同的含义：
      · 探测了、确实不通
      · **根本没探测**（provider 是远端 API / 读不到配置）
    两者对状态的影响刻意不同 ——
    后者**不动字段、不记 probed**，所以 `snapshot()` 会给 `llm: None`，
    `mode` 不会变成 `RULE_ONLY`。

    ⚠ 调用方若把返回值当「探测了且不通」用，就是把「没测」说成「坏了」。
      `background_probe()` 里已经按 `target is None` 分流（见下）。
    """
    if _cancelled(stop_event):
        return False
    url = base_url if base_url is not None else llm_probe_target()
    if url is None:
        return False                      # 不探测 ⇒ 不碰状态
    ok = _probe_http(url, timeout, stop_event)
    _publish_probe("llm", ok, stop_event)
    return ok


def probe_disk(min_gb: float = 2.0, path: str = ".",
               stop_event: Optional[threading.Event] = None) -> bool:
    """磁盘剩余空间够不够。

    ⚠⚠⚠ `except Exception` 分支**不再** `ok = True`（2026-10-07 改）。

    原来这里是 `except Exception: ok = True` —— `shutil.disk_usage`
    抛了（路径不存在、权限…）就宣称「磁盘正常」，
    而那一刻**一条字节都没量到**。
    与 `probe_memory` 的 `except ImportError: ok = True` 是**同一个缺陷**。

    ⚠ 我第一版修复时在这里写了一句注释辩解说
      「读失败是『读不到』，不是『盘满了』，所以可以记 probed」
      —— **那句话本身是错的**：读失败恰恰**就是没量到**，
      而「可以记 probed」等于把「没量」记成「量过」。
      是判据 `test_源码里不再有把没量到写成健康的except分支`
      用 AST 当场把这处揪了出来 ——
      **写完修复要复查自己有没有在注释里把缺陷合理化。**

    ⇒ 现在：探测失败就 `return False`（这次探测没成功），
      但**不动** `disk_ok`、**不记** probed。
      ⇒ `snapshot()` 给 `disk_ok: None`，`mode` 不会误报 `READONLY`
        （那会让应用停在「停写」上，而盘其实完全正常）。
    """
    import shutil
    try:
        free_gb = shutil.disk_usage(path).free / (1024 ** 3)
        ok = free_gb > min_gb
    except Exception:
        return False
    # ⚠⚠ 2026-10-07 补：这条腿**直接设标志位**、不走 `report_*`
    #   （磁盘/内存是瞬时本地检查，没有防抖阈值可谈），
    #   所以 `_last_ok` 不会自动被填 ——
    #   而 `snapshot()` 现在读的是 `_last_ok` ⇒ 不补这里就会
    #   **明明量过却报 `null`**。
    #   ⚠ 低报的方向比高报安全，但同样是错的：
    #     「查不到」与「查到是 0/好」必须分开。
    with _PROBE_LOCK:
        if _cancelled(stop_event):
            return False
        STATE_DEG.disk_ok = ok
        STATE_DEG.probed.add("disk_ok")
        STATE_DEG._last_ok["disk_ok"] = ok
    return ok


def probe_memory(min_free_gb: float = 4.0,
                 stop_event: Optional[threading.Event] = None) -> bool:
    try:
        import psutil
        ok = psutil.virtual_memory().available > min_free_gb * (1024 ** 3)
    except ImportError:
        # ⚠⚠ psutil 没装 ⇒ **内存一条都没量**。
        #   原来这里 `ok = True` 之后照样把字段写成 True ——
        #   「没量到」被渲染成「量过了、还正常」。
        #   ⇒ 保持字段不动、**不记 probed**：
        #     snapshot 会给 `memory_ok: None`，mode 会是 unknown。
        return False
    with _PROBE_LOCK:
        if _cancelled(stop_event):
            return False
        STATE_DEG.memory_ok = ok
        STATE_DEG.probed.add("memory_ok")
        STATE_DEG._last_ok["memory_ok"] = ok
    return ok


def mark_not_applicable(component: str, reason: str = "",
                        stop_event: Optional[threading.Event] = None) -> None:
    """把某条腿标成「本次配置下测不了」。

    ⚠ 这**不是**「它是好的」。它进的是 `not_applicable`，
    `snapshot()` 里仍然是 `null`，读的人看到的是「测不了」。
    """
    if component not in COMPONENTS:
        return
    # ⚠ 原来 `reason` 接了直接扔掉（2026-10-07 补上）。
    #   「说这条腿测不了」而不说「为什么」，用户拿不到任何可行动的信息。
    with _PROBE_LOCK:
        if _cancelled(stop_event):
            return
        STATE_DEG.not_applicable.add(component)
        if reason:
            STATE_DEG._na_reasons[component] = str(reason)


def _is_loopback(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1", "[::1]")
    except Exception:
        return False


def embed_probe_target(stop_event: Optional[threading.Event] = None) -> Optional[str]:
    """embedding 后端这次该不该探测？该则返回 URL，不该返回 ``None``。"""
    try:
        from indexer.search import resolve_embed_url
        url = str(resolve_embed_url(stop_event=stop_event) or "").strip()
    except Exception:
        return None
    if not url:
        return None
    # ⚠⚠ 只有 **loopback** 才主动探。
    #   `PAPER_EMBED_URL` 可能指向一台远程机器（团队共用的嵌入服务），
    #   每 30 秒打它一次 = 替用户刷别人的服务。
    #   与 `llm_probe_target()` 对远端 provider 的处理同一条理由。
    return url if _is_loopback(url) else None


def probe_embedding(timeout: float = 3.0, base_url: Optional[str] = None,
                    stop_event: Optional[threading.Event] = None) -> bool:
    """探测 embedding 后端。不探测时返回 False 且不改状态。"""
    if _cancelled(stop_event):
        return False
    url = base_url if base_url is not None else embed_probe_target(stop_event=stop_event)
    if url is None or not _is_loopback(url):
        return False
    ok = _probe_http(url, timeout, stop_event, allow_health=True)
    _publish_probe("embedding", ok, stop_event)
    return ok


def probe_once(stop_event: Optional[threading.Event] = None) -> None:
    """跑一轮探测，并把**测不了的腿标成「不适用」**。

    ⚠⚠ 这一步是「`mode` 能给出答案」的前提（2026-10-07）。
    原来 `mode` 要求五条腿全在 `probed` 里才给 `NORMAL`，
    而远端 provider 的 llm、非 loopback 的 embedding、`network`
    **永远测不了** ⇒ `mode` 永远是 `unknown`，功能等于没有。
    ⇒ 现在每轮先判定一次「这条腿能不能测」：
      能测的照测；测不了的 `mark_not_applicable(...)`。
    ⚠ 标成「不适用」**不等于**「健康」——
      `snapshot()` 里那条腿仍然是 `null`，读的人看到的是「测不了」。
    """
    if _cancelled(stop_event):
        return
    llm_url = llm_probe_target()
    if llm_url is None:
        mark_not_applicable("llm", "远端 provider 或配置读不到", stop_event=stop_event)
    else:
        probe_llm(base_url=llm_url, stop_event=stop_event)

    if _cancelled(stop_event):
        return
    embed_url = embed_probe_target(stop_event=stop_event)
    if _cancelled(stop_event):
        return
    if embed_url is None:
        mark_not_applicable("embedding", "非 loopback 的嵌入后端", stop_event=stop_event)
    else:
        probe_embedding(base_url=embed_url, stop_event=stop_event)

    if _cancelled(stop_event):
        return
    # ⚠ `network` 没有探针（58 个出网站点、无单一入口）⇒ 恒为「不适用」。
    #   它只能被动测：由真的出网操作调 report_success/report_failure。
    mark_not_applicable("network", "无单一入口，只能被动测", stop_event=stop_event)

    probe_disk(stop_event=stop_event)
    if not _cancelled(stop_event):
        probe_memory(stop_event=stop_event)


_PROBE_LOCK = threading.Lock()
_PROBE_THREAD: Optional[threading.Thread] = None
_PROBE_STOP: Optional[threading.Event] = None


def background_probe(interval: float = 30.0) -> threading.Thread:
    """启动后台探测线程（daemon）。返回线程对象。**幂等**：已在跑就返回同一条。

    ⚠ **第一轮立即跑**，不等一个 interval ——
    否则刚启动的 30 秒里 `/health` 报的是「什么都没测过」，
    而那段时间足够用户截图发问「它凭什么说我健康」。

    ⚠⚠ **必须有配套的停止开关**（2026-10-07 实测补上的）。

    原来这函数**没有 stop**，lifespan startup 起了它、
    `degradation_thread = background_probe()` 赋了值，
    而 shutdown 段从头到尾没用过这个变量
    ⇒ 线程活过了它的 lifespan（探针
    `.cache/probe/probe_probe_thread_leak.py` 实测：
    `[lifespan 已退出] 线程数=1`）。

    ⇒ 后果有两个，**第二个是测试里最难查的那个**：
      1. 服务在同一进程内重启一轮（reload / 重建 app 对象）
         就多一个探测线程，N 个线程各每 30 秒探测一次；
      2. 本模块的 `STATE_DEG` 是**模块级单例**，被泄漏的线程持续改写
         ⇒ 排在后面的、假设单例静止的判据被污染。
         症状是「该文件单跑 24 绿、整目录跑 2 红」，
         很容易被误判成偶发而去复跑碰运气。

    ⇒ 幂等是第二道保险：并发调两次不会起两条。
    """
    global _PROBE_THREAD, _PROBE_STOP
    with _PROBE_LOCK:
        if _PROBE_THREAD is not None and _PROBE_THREAD.is_alive():
            return _PROBE_THREAD

        stop = threading.Event()

        def _loop():
            while not stop.is_set():
                try:
                    probe_once(stop_event=stop)
                except Exception as _exc:
                    # ⚠ 探测线程**绝不能**因为一轮异常而死掉：
                    #   它死了就退回「什么都没测过」，而没人会发现。
                    logger.debug("Ignored error in %s: %s", __name__, _exc)
                # ⚠ 用 `stop.wait()` 而不是 `time.sleep()`：
                #   sleep 让停止请求最多白等一个 interval（默认 30 秒）。
                stop.wait(interval)

        t = threading.Thread(target=_loop, daemon=True, name="degradation-probe")
        _PROBE_STOP, _PROBE_THREAD = stop, t
        t.start()
        return t


def stop_background_probe(timeout: float = 5.0) -> bool:
    """停掉探测线程。返回它是否真的停了（没在跑也算停）。

    ⚠ **lifespan shutdown 必须调它**，否则每进出一轮就泄漏一个线程。
    ⚠ `timeout` 之外不无限等：一轮 `probe_once()` 里最慢的是
      打 LLM/embedding 端点，那些探测各自有 timeout；
      万一卡住也不许把应用关闭拖住。
    """
    global _PROBE_THREAD, _PROBE_STOP
    with _PROBE_LOCK:
        thread, stop = _PROBE_THREAD, _PROBE_STOP
        # 等待期间仍登记旧线程，否则并发 startup 能起第二条。
        if stop is not None:
            stop.set()

    if thread is None:
        return True
    thread.join(timeout)
    alive = thread.is_alive()
    if not alive:
        with _PROBE_LOCK:
            if _PROBE_THREAD is thread:
                _PROBE_THREAD, _PROBE_STOP = None, None
    return not alive


# ── 给 /api/health 的翻译层（2026-10-07）─────────────────────────────

#: 腿 → (界面上的名字, 真的坏了会发生什么, 算不算「故障」, 怎么修)
#:
#: ⚠ **名字按「能力」而不是按组件**：`check_llm_service` 已经报了一条
#:   「LLM 服务」（配置与连通性），这条报的是**降级探测实测**的同一件事。
#:   两个都叫「LLM」会让人以为是重复项。
_LEG_UI = {
    "llm": ("LLM 可达性（降级探测实测）",
            "模型不可用：问答已切规则路由，不再调用模型",
            True,
            "设置 → LLM 里检查 Base URL / API Key；用本地 ollama 的话启动它"),
    "embedding": ("语义检索（embedding）",
                  "嵌入服务不可用：检索已退成 FTS5 关键词匹配，"
                  "换个说法问同一件事就可能搜不到",
                  False,
                  "确认嵌入服务在跑（本地 llama-server，或 PAPER_EMBED_URL）"),
    "network": ("网络（无探针，只能被动测）",
                "出网不可用：联网检索与远程模型都用不了",
                False,
                "恢复网络即可；不联网也能继续用本地库"),
    "disk_ok": ("磁盘余量（<2GB 会停写）",
                "磁盘不足：已停写，本地库只读",
                True,
                "清理磁盘到 2GB 以上，应用会自动恢复写入"),
    "memory_ok": ("内存余量（<4GB 会降载）",
                  "内存不足：已降载，长文与大结果集更容易失败",
                  False,
                  "关掉一些窗口；应用会自动恢复"),
}

#: 降级档位 → (状态, 人话)
#:
#: ⚠⚠ **`unknown` 不是 `ok`**。一条探测都没跑过时界面必须显示 `?`
#:   而不是绿勾 —— 那正是 `3b36c6c` 在 `/health` 上治的那件事，
#:   这里不能换个端点又犯一次。
#:
#: ⚠⚠⚠ 2026-10-07 改 `NORMAL` 那一条的**措辞**（判据
#:   `tests/app/test_degradation_honesty.py::test_normal文案不许替没测过的腿背书`）：
#:
#:   原文写的是「模型、语义检索、磁盘、内存都在正常档位」，实测**在说谎**：
#:
#:     embedding 失败 1 次 → `mode` 仍是 `normal`（阈值是 2，没翻）
#:     ⇒ 界面显示「**没有降级：语义检索…都在正常档位**」
#:     ⇒ 而**同一次响应**里 `快照` 明写 `embedding: false`
#:        （那是「最后一次观测」，与 `mode` 用的「阈值后标志位」不是同一份数据）
#:
#:   ⇒ 根因不是判定错，而是**文案替一个它没测过的腿背书**：
#:     `NORMAL` 只意味着「连续失败还没到阈值」，**不**意味着
#:     「刚刚这一下是通的」。
#:
#:   ⇒ 现在只说 `mode` 真正知道的：**没有触发切换**。
#:     「某条腿刚刚探成了什么样」由**下面那几条逐项**如实报，
#:     不在这里一并打包 —— 与「缺失不解析成默认值」一致：
#:     **没测的东西不许被一句总评带上绿灯。**
_MODE_UI = {
    Mode.NORMAL: ("ok", "没有触发降级切换"),
    Mode.UNKNOWN: ("unknown", "还没有任何一条探测跑过 —— "
                              "这不代表健康，只代表还没测"),
    Mode.RULE_ONLY: ("error", "已切规则路由：问答不再调用模型"),
    Mode.KEYWORD_RETRIEVAL: ("warning", "已切关键词检索：语义召回不可用"),
    Mode.OFFLINE: ("warning", "已离线：只用本地库"),
    Mode.READONLY: ("error", "已停写：磁盘不足，本地库只读"),
    Mode.LOW_MEMORY: ("warning", "已降载：内存不足"),
}


def degradation_checks(snapshot: Optional[Dict[str, object]] = None
                       ) -> List[Dict[str, Any]]:
    """把降级快照翻译成 `/api/health` 的 check 形状。

    ## 为什么要有这一层

    后端从 `01983b7` 起就在诚实上报降级状态，`3b36c6c` 让它**真的有观测**
    —— 但前端对它**零引用**：`grep -rn "degradation" app/frontend/` 零命中。

    ⇒ 用户检索结果变差、问答不再调用模型时，**没有任何地方告诉他**。
      那是「告知用户当前能力边界」这半一直没人做的直接原因。

    ## 为什么不新开一块 UI

    `/api/health` 已经是「环境检查」面板，它的渲染层**已经**按诚实口径写好了：
    认不出来的状态一律 `unknown`（`?` + 不带 `ok` class），不冒充绿勾。
    ⇒ 直接复用，比新造一个渲染器更不容易再谎一次。

    ## 三条不能省的语义

    1. **`unknown` ≠ `ok`**：没探测过的腿一律 `unknown`，并带上
       「为什么测不了」（`not_applicable_reason`）。
    2. **降级 ≠ 故障**：embedding 掉了是 `warning`（还能搜，只是搜得差）；
       模型掉了才是 `error`。全部标红会让人对红字脱敏。
    3. **没有数据时不得给默认值**：读不到快照就返回**一条** `unknown`，
       绝不返回空列表 —— 空列表在界面上与「一切正常」长得一模一样。
    """
    if snapshot is None:
        try:
            snapshot = STATE_DEG.snapshot()
        except Exception as e:  # noqa: BLE001
            return [{
                "name": "降级档位", "status": "unknown",
                "message": "读不到降级状态：%s: %s" % (type(e).__name__, e),
                "suggestion": None,
            }]

    snap: Dict[str, object] = dict(snapshot)
    out: List[Dict[str, Any]] = []

    raw_mode = str(snap.get("mode") or "unknown")
    try:
        mode = Mode(raw_mode)
    except ValueError:
        # ⚠ 认不出来的档位名一律当 unknown，**不许**退回 normal。
        mode = Mode.UNKNOWN
    status, msg = _MODE_UI[mode]
    out.append({"name": "降级档位", "status": status,
                "message": msg, "suggestion": None})

    na = set(snap.get("not_applicable") or ())
    reasons = dict(snap.get("not_applicable_reason") or {})  # type: ignore[arg-type]

    for leg, (name, consequence, is_error, fix) in _LEG_UI.items():
        value = snap.get(leg)
        if leg in na or value is None:
            why = reasons.get(leg)
            out.append({
                "name": name, "status": "unknown",
                "message": ("测不了：" + str(why)) if why else "还没有探测过",
                "suggestion": None,
            })
            continue
        if value:
            out.append({"name": name, "status": "ok",
                        "message": "最近一次探测正常", "suggestion": None})
        else:
            out.append({"name": name,
                        "status": "error" if is_error else "warning",
                        "message": consequence + _探测地址后缀(leg),
                        "suggestion": fix})
    return out


def _探测地址后缀(leg: str) -> str:
    """坏掉的那条腿，**它到底打的是哪个地址**。

    ⚠⚠ 2026-10-07 实测（本机）：`PAPER_EMBED_URL` 没设时，
    `resolve_embed_url()` 回落到 `http://localhost:11434`，而真机上
    11434 没人监听、真正在跑的是 **11450**（回填是显式 `--embed-url`
    指过去的）。

    ⇒ 只说「嵌入服务不可用」是不够的：用户会去启动 11434 上的 ollama，
      而那**根本不是**检索会用的那个服务。
    ⇒ `resolve_embed_url` 的 docstring 早就写过这个局面
      （「回填打通了，检索侧一次都召不回来」），只是没人把它说出来。
    """
    try:
        url = embed_probe_target() if leg == "embedding" else llm_probe_target()
    except Exception:  # noqa: BLE001
        return ""
    return "（这次探测打的地址：%s）" % url if url else ""
