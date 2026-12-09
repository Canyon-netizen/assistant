r"""arxiv_daily skill — arXiv 订阅配置持久化与每日摘要。

依赖 pyyaml（pip install pyyaml）。

订阅配置存储在 JSON 文件，支持 add / list / remove / digest 四个动作。
digest 动作由 B-011-2 实现：调 arxiv_search，按订阅 seen 历史去重，
写一份 markdown 到磁盘，再把新论文的 arxiv_id 追加到 seen。

v1.0.0: add / list / remove
v1.1.0: digest action + dedupe via seen history

（2026-10-01 行为修正，版本号未动）配置损坏不再降级成空配置 —— 否则下一次
add 会把用户全部订阅连同 seen 历史一起抹掉，而 list/add 两步都判 ok。
现在损坏时所有动作返回顶层 error 且拒绝写入，_save 前留 .bak 备份。

（2026-10-06 路径修正，版本号未动）配置从硬编码的 ``~/.research-assistant/``
迁到 ``<data_root>/arxiv_daily.json``，与其余全部状态同根（见 _config_path）。
旧位置仍有配置且新位置没有时按旧路径读，不让升级把订阅和 seen 历史清空。
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import tempfile
import threading
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILL_NAME = "arxiv_daily"
SKILL_VERSION = "1.1.0"

# 旧路径（2026-10-06 前）：硬编码在 home 下，不受 data_root 管理，
# 打包版也不会跟着走 —— 与 core/paths.py 的设计意图相反。
# 保留它只为**一次性迁移**读回老配置，见 _config_path。
LEGACY_CONFIG = Path.home() / ".research-assistant" / "arxiv_daily.json"


def _default_config() -> Path:
    """默认配置路径：**跟着 data_root 走**（config.json / papers.db / 扫描结果都在那儿）。

    为什么必须跟着 data_root（2026-10-06 实测）：
    - 其余全部状态都归 data_root 管，这个文件是唯一例外 ⇒ 打包版升级不丢、
      多实例（ASSISTANT_DATA_DIR）互相污染，测试也没法隔离；
    - 写 home 下会在受限运行环境里 PermissionError，而 daily_papers 把异常
      吞进 daily_papers.json 不抛 ⇒ **每天静默失败，界面上完全看不出来**。

    ⚠ 不能在 import 期就解析成常量：data_root() 读环境变量，测试会在
    import 之后才设 ASSISTANT_DATA_DIR，绑死会拿到旧路径。
    """
    try:
        from core.paths import data_root  # 延迟导入：skills 可独立于 core 运行
        return data_root() / "arxiv_daily.json"
    except Exception:
        # core 不可用时退回项目根下的 memory_store，仍不在 home 里裸写
        return Path(__file__).resolve().parents[2] / "memory_store" / "arxiv_daily.json"


# 空骨架，确保每次加载都有完整字段
_EMPTY_CONFIG = {"version": 1, "subscriptions": {}, "seen": {}}

# 每个订阅保留的去重历史条数；只保留尾部避免 JSON 无限膨胀
SEEN_CAP = 2000
_CONFIG_LOCK = threading.RLock()


def _serialize_config_actions(fn):
    @wraps(fn)
    def guarded(*args, **kwargs):
        action = kwargs.get("action", args[0] if args else "list")
        if action == "digest":
            return fn(*args, **kwargs)  # 网络请求不持有配置锁。
        with _CONFIG_LOCK:
            return fn(*args, **kwargs)
    return guarded


class ConfigCorruptError(RuntimeError):
    """配置文件**存在**但读不出来（JSON 损坏 / 不可读 / 顶层不是对象）。

    与「文件不存在 → 合法空配置」严格区分：前者必须拒绝一切写入。
    """


def _config_path(override: Optional[str] = None) -> Path:
    """优先级：显式参数 > 环境变量 > data_root 下的默认路径。

    ⚠ 旧位置的配置**不在这里**处理。曾经的写法是「新位置没有就回退去读
    `~/.research-assistant/` 那个」—— 那是错的：旧文件一旦存在就会**永远**
    存在，于是回退永远命中，迁移等于没做（2026-10-06 判据实测 7 条全红）。
    正确做法是**一次性迁移**，见 _load。
    """
    raw = override or os.environ.get("ARXIV_DAILY_CONFIG")
    if raw:
        return Path(raw).expanduser()
    return _default_config()


def _load(path: Path) -> Dict[str, Any]:
    """读配置；文件不存在返回空骨架，**读不出来则抛 ConfigCorruptError**。

    ⚠ 这里原来把「JSON 损坏」也降级成空骨架，于是 list 报 count=0（看着像
    「你没订阅」），紧接着的 add 把空骨架当权威写回 —— 实测（2026-10-01）
    用户原有的 a、b 两条订阅连同 seen 历史一起被抹掉，而 list 和 add
    **两步都被工作流引擎判成 ok**。降级只能降级成「如实说不行」，
    不能降级成拿空骨架覆盖用户的真实数据。

    ⚠ 本函数**只读传进来的这一个文件**，不存在就是空骨架，绝不去别处翻。
    旧位置（``~/.research-assistant/``）的迁移刻意放在 `run()` 而不放在这里
    —— 2026-10-06 实测在这两处各踩了一次：
    1. `daily_papers.scan_once(config_path=...)` 传一个**确实不存在**的
       路径，本意是表达「这里没有订阅」，却会捡到旧位置的真实订阅，把
       「没订阅」谎报成「今天没新论文」——界面上这两件事要用户做的动作
       完全相反（去订阅 vs 等着），见
       tests/app/test_daily_papers_truth.py::test_a_没有订阅时…；
    2. `skills/tests/test_arxiv_daily_config_guard.py` 直接调
       `_load(tmp_path)` 断言空骨架，被同一个惊喜打中（6 条红）。
    ⇒ 读哪、读什么由调用方决定；迁移只在 `run()` 的默认路径上做一次。
    """
    if not path.exists():
        return _copy_empty()
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigCorruptError(f"读不出来（{type(e).__name__}: {e}）") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ConfigCorruptError(
            f"JSON 解析失败（第 {e.lineno} 行第 {e.colno} 列）: {e.msg}") from e
    if not isinstance(data, dict):
        raise ConfigCorruptError(
            f"顶层不是 JSON 对象，实际是 {type(data).__name__}")
    # 确保必填字段存在
    for key, default in _EMPTY_CONFIG.items():
        if key not in data:
            data[key] = json.loads(json.dumps(default))
    if not isinstance(data["subscriptions"], dict) or not isinstance(data["seen"], dict):
        raise ConfigCorruptError("subscriptions 与 seen 须为对象")
    return data


def _corrupt_result(path: Path, exc: Exception, action: str) -> Dict[str, Any]:
    """配置损坏时的统一返回：顶层 error，且不碰原文件。"""
    return {
        "error": (f"配置文件损坏，已拒绝写入: {path}（{exc}）。"
                  f"原文件未被修改，请手动修复或备份后删除该文件再重试"),
        "config": str(path),
        "action": action,
        "config_corrupt": True,
    }


def _copy_empty() -> Dict[str, Any]:
    """返回空骨架的深拷贝（避免共享引用）。"""
    return json.loads(json.dumps(_EMPTY_CONFIG))


def _save(path: Path, data: Dict[str, Any]) -> None:
    """原子写：先备份旧文件到 .bak，再落 .tmp 最后 replace。

    备份是最后一道防线：即使将来又有一条路径绕过 ConfigCorruptError 检查，
    用户最坏也只是退回 .bak，而不是订阅凭空消失。
    """
    with _CONFIG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, path.with_name(path.name + ".bak"))
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".arxiv-writing-", delete=False) as handle:
                temp = Path(handle.name)
                handle.write(json.dumps(data, ensure_ascii=False, indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            if temp is not None and temp.exists():
                temp.unlink()


def _migrate_legacy_once(path: Path) -> Optional[Dict[str, Any]]:
    with _CONFIG_LOCK:
        return _migrate_legacy_locked(path)


def _migrate_legacy_locked(path: Path) -> Optional[Dict[str, Any]]:
    """把旧位置的订阅配置**一次性**搬进 ``path``（仅默认路径调用，见 run）。

    返回值语义（`None` = 不用管，继续正常 `_load(path)`）：
    - 目标已有配置 / 无旧文件 / 旧文件损坏 → ``None``（正常走 _load）
    - 搬完了 → ``None``（数据已在 path 里，_load 读得到）
    - **搬不动**（不可写 / 磁盘满）→ 旧配置的 dict，本次仍按它工作

    旧版本硬编码 ``~/.research-assistant/arxiv_daily.json``。那份文件
    **留在原地不动**——静默删除用户 home 目录里的东西不该做，而留着它
    也无害（它只是不再被读）。

    为什么必须搬而不是「新位置没有就回退去读」：旧文件一旦存在就会永远
    存在，回退会**永远命中**，等于迁移没做（2026-10-06 判据实测 7 条红）。

    ⚠⚠ 目标已有配置时**必须直接返回**（2026-10-06 判据实测抓到我自己写的
    这个 bug）：第一版漏了这个检查，于是每次 `run()` 都拿旧内容覆盖一遍
    data_root —— `add` 刚写进去的订阅被**下一次** `list` 抹掉。
    症状是「add 报成功、list 看不见」，而这两步都被判成 ok。
    这与本文件 docstring 里记的 2026-10-01 事故是同一族：拿旧数据覆盖权威。
    """
    if path.exists():
        return None                     # 已有配置：绝不覆盖
    legacy = LEGACY_CONFIG
    if legacy == path or not legacy.is_file():
        return None
    try:
        data = _load(legacy)
    except ConfigCorruptError:
        return None                     # 旧文件本身损坏：如实不迁
    try:
        _save(path, data)
    except OSError:
        return data                     # 搬不动：本次仍按旧内容工作
    return None


@_serialize_config_actions
def run(
    action: str = "list",
    name: Optional[str] = None,
    keywords: Optional[str] = None,
    categories: Optional[List[str]] = None,
    max_results: int = 20,
    config_path: Optional[str] = None,
    out: Optional[str] = None,
    abstract_chars: int = 300,
    mark_seen: bool = True,
    today: Optional[str] = None,
    arxiv_runner: Optional[Any] = None,
) -> Dict[str, Any]:
    """统一入口：add | list | remove | digest。

    Args:
        action: add（添加订阅）/ list（列出）/ remove（删除）/ digest（抓取并写摘要）
        name: 订阅名（唯一标识；digest 必填）
        keywords: arXiv 查询词
        categories: arXiv 分类列表
        max_results: 每次最多返回条数（1-50）
        config_path: 配置路径覆盖
        out: digest 输出路径，支持 {date} / {name} 占位
        abstract_chars: 摘要截断字符数（0 = 不输出摘要）
        mark_seen: digest 是否回写 seen 历史
        today: 注入的日期字符串（YYYY-MM-DD），便于测试
        arxiv_runner: 注入的 arxiv_search.run，digest 内部使用（测试时避免真实网络）
    """
    path = _config_path(config_path)
    # 旧位置 → data_root 的**一次性**迁移，只在走默认路径时做。
    # 显式指定（参数或环境变量）的路径由调用方说了算，不做迁移 ——
    # 传一个不存在的路径就是「这里没有订阅」的意思，见 _load 的 docstring。
    seeded: Optional[Dict[str, Any]] = None
    if not (config_path or os.environ.get("ARXIV_DAILY_CONFIG")):
        seeded = _migrate_legacy_once(path)
    try:
        data = _load(path) if seeded is None else seeded
    except ConfigCorruptError as e:
        return _corrupt_result(path, e, action)

    if action == "add":
        if not (name and keywords):
            return {
                "error": "add 需要 --name 与 --keywords 参数",
                "valid_actions": ["add", "list", "remove", "digest"],
            }
        if not isinstance(categories, list):
            categories = []
        previous = data["subscriptions"].get(name, {})
        data["subscriptions"][name] = {
            "name": name,
            "keywords": keywords,
            "categories": categories,
            "max_results": max(1, min(int(max_results), 50)),
            "enabled": data["subscriptions"].get(name, {}).get("enabled", True),
        }
        # 只保留原有画像；开关关着时不加载新推荐代码，其余字段仍按原逻辑更新。
        if "profile" in previous:
            data["subscriptions"][name]["profile"] = previous["profile"]
        _save(path, data)
        return {
            "subscription": data["subscriptions"][name],
            "config": str(path),
            "count": len(data["subscriptions"]),
        }

    if action == "remove":
        if not name:
            return {"error": "remove 需要 --name 参数"}
        removed = data["subscriptions"].pop(name, None) is not None
        # 顺带清掉去重历史
        data["seen"].pop(name, None)
        _save(path, data)
        return {
            "removed": removed,
            "name": name,
            "config": str(path),
            "count": len(data["subscriptions"]),
        }

    if action == "list":
        return {
            "config": str(path),
            "count": len(data["subscriptions"]),
            "subscriptions": list(data["subscriptions"].values()),
        }

    if action == "digest":
        return run_digest(
            name=name or "",
            config_path=path,
            out=out,
            abstract_chars=abstract_chars,
            mark_seen=mark_seen,
            today=today,
            arxiv_runner=arxiv_runner,
        )

    return {
        "error": f"未知 action: {action}",
        "valid_actions": ["add", "list", "remove", "digest"],
    }


# ──────────────────────── digest (B-011-2) ────────────────────────


def _normalize_runner_result(raw: Any) -> Tuple[List[Dict[str, Any]], str]:
    """把 `arxiv_search.run` 的返回统一成 ``(papers, error)``。

    ⚠ `run` 的返回类型是**不一致**的（实测踩到）：
      · 成功 → 直接返回 list
      · 失败 → 返回 ``{"papers": [], "error": "..."}``
      · 导出 bibtex 成功时 → 又是 ``{"papers": [...], "bibtex_path": ...}``

    原来的 `fetch_new` 直接 `[p for p in papers ...]` 迭代它。失败时
    迭代 dict 拿到的是**键名字符串**，`p.get("arxiv_id")` 当场
    AttributeError；而上层 `run_digest` 的 except 把它包成
    「arXiv 抓取失败: 'str' object has no attribute 'get'」——
    真实原因（限流/超时）被吃成一句天书，而限流恰恰是夜间任务最常遇到的。

    统一在这里收口，下游就只面对一种形状。
    """
    if isinstance(raw, list):
        return [p for p in raw if isinstance(p, dict)], ""
    if isinstance(raw, dict):
        papers = raw.get("papers")
        err = str(raw.get("error") or "")
        if not isinstance(papers, list):
            papers = []
        return [p for p in papers if isinstance(p, dict)], err
    return [], "arxiv_search 返回了无法识别的类型：%s" % type(raw).__name__


def queries_of(subscription: Dict[str, Any]) -> List[str]:
    """订阅的检索式列表。

    `keywords` **可以是字符串，也可以是字符串列表**。列表是必须的：
    一条检索式里只要有一个中文词不在 85 条术语表内，安全闸门就会
    让**整条**查询作废（实测「扩散模型 + 检索增强」→ 0 条，因为
    「检索增强」不在表里）。把领域拆成若干条独立检索式分别跑，
    一条失败只损失那一条，其余照常。
    """
    kw = subscription.get("keywords")
    if isinstance(kw, str):
        kw = [kw]
    if not isinstance(kw, (list, tuple)):
        return []
    return [str(q).strip() for q in kw if str(q or "").strip()]


def fetch_new(
    subscription: Dict[str, Any],
    seen: List[str],
    arxiv_runner: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """按订阅查 arXiv，丢弃已见过的 arxiv_id。

    Args:
        subscription: 单条订阅配置（来自 subscriptions[name]）；
            `keywords` 可以是 str 或 list[str]（见 `queries_of`）
        seen: 该订阅历史上已推送过的 arxiv_id 列表
        arxiv_runner: 注入的 arxiv_search.run；测试时用，避免真实网络

    一条检索式失败**不影响其余**：失败的原因为何会被丢掉见下方说明 ——
    这里选择「部分成功也算成功」，因为 digest 少一篇远好过整轮没有。
    调用方想知道哪条失败时，用 `fetch_new_detailed`。
    """
    papers, _err = fetch_new_detailed(subscription, seen,
                                      arxiv_runner=arxiv_runner)
    return papers


def _is_rate_limited(exc: BaseException) -> bool:
    """这条异常是不是「被 arXiv 限流」？

    ⚠ 判据是 **`isinstance`** 而不是 `"429" in str(exc)`。
      后者的两个毛病都真实发生过：
        ① 脆 —— 错误文案一改（「限流」两个字挪个位置），判断静默失效，
           而失效的方向是「不再停手」= 又开始在被限流的 IP 上加压；
        ② 宽 —— 只要文案里出现过 "429" 就当真，
           而 `_retry_failure_message(rate_limited=True)` 那条
           （重试打完了、最后一次是超时、但**之前**见过 429）
           恰恰不该停整条腿？—— 错，它**该**停。
           真正不该被误判的是别的病，而它们不会带这个类型。

    ⚠⚠ 刻意**只认这个类型，不认字符串形态**：
      链路已逐层查实 `RateLimitedError` 能活着到这一层 ——
        `_fetch_with_retry` 抛 → `_search_one` 第 21 行在 try **之外**调用它
        （except 只接 `ET.ParseError` / `AttributeError`，都不匹配）
        → `run()` 没有包 try/except，直接往上抛
        → 到达本循环的 `except Exception`
      所以这里不需要「兜住任何字符串形态」的防御分支 ——
      加了就是**零生产调用方的死代码**，而本仓明确不为假想路径写分支
      （见 `db/dpr_source` / `insert_embedding` 那两条记录）。

    ⚠ 延迟 import：`skills/` 下没有模块在 import 时拉起 arxiv_search 的网络依赖，
      保持这个方向，别为了一个 isinstance 改成模块级 import。
    """
    try:
        from skills.research.arxiv_search import RateLimitedError
    except Exception:  # noqa: BLE001 —— 拿不到类型就当「不是限流」，退化而非崩
        return False
    return isinstance(exc, RateLimitedError)


def fetch_new_detailed(
    subscription: Dict[str, Any],
    seen: List[str],
    arxiv_runner: Optional[Any] = None,
    min_interval: Optional[float] = None,
    sleep: Optional[Any] = None,
    clock: Optional[Any] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """`fetch_new` 的详细版：额外返回每条检索式的成败。

    返回 ``(新论文, [{query, error}...])``。多条检索式时**逐条独立**执行：
    合并去重后，每篇论文带上 `matched_query`，便于回答「这篇为什么
    被拉进来」。

    为什么逐条独立而不是拼成一条 `OR`：
    `arxiv_search` 的中文闸门是「宁可查不到也不要查错」——残留一个
    不认识的检索语义就整条拒绝。拼成 OR 只会让一条坏词拖垮全部。

    ## ⚠⚠ `min_interval`：arXiv 的 3 秒节流（2026-10-13 实测加）

    `db/arxiv_source.ARXIV_MIN_INTERVAL = 3.0` 那条注释写得很清楚：
    **arXiv 条款：每 3 秒最多 1 个请求，低于这个间隔会被 429。**
    ⚠ 但它**只**被 `fetch_fulltexts`（全文 PDF 下载那条腿）用上了；
    **本函数的查询循环一直没有节流** ⇒ 8–14 条检索式**背靠背**打出去。

    2026-10-13 22:5x 实测（把脚本真正发的 URL 抓出来逐条重放）：

        第 1 次   HTTP **429**  Unknown Error（1.1 秒）
        第 2 次   TimeoutError: The read operation timed out（17.1 秒）
        第 3 次   TimeoutError（15.7 秒）
        单独重放  timeout=45s → HTTP **429**

    ⇒ 第一个请求就被拒了；之后 arXiv 把连接拖住，超时**盖住**了限流这个真因
    （`_http_with_retry` 只报**最后一次**异常）。
    ⇒ 而 429 与「网络断了」的处方**完全不同**：
    429 是「等窗口过去 / 自己降速」，断网是「查 DNS、查防火墙」。

    ⚠ 同一天 17:16 的 `--max-subs 14` 那次**成功**了（36 篇命中）
    ⇒ 这是**贴边**触发，不是必然失败 ⇒ 症状是「有时成功有时全灭」，
    **最难自查的那种**。

    `min_interval=None` ⇒ 取 `ARXIV_MIN_INTERVAL`；
    传 `0` ⇒ 显式关掉（测试用，别在生产用）。
    ⚠ `sleep` / `clock` 可注入 ⇒ 判据不用真等 3 秒。
    """
    if arxiv_runner is None:
        from skills.research.arxiv_search import run as arxiv_runner
    if min_interval is None:
        from db.arxiv_source import ARXIV_MIN_INTERVAL
        min_interval = ARXIV_MIN_INTERVAL
    if sleep is None:
        import time as _time
        sleep = _time.sleep
    if clock is None:
        import time as _time
        clock = _time.monotonic

    queries = queries_of(subscription)
    if not queries:
        return [], [{"query": "", "error": "订阅没有可用的 keywords"}]

    max_results = int(subscription.get("max_results", 20))
    categories = subscription.get("categories") or None
    known = set(seen or [])
    found: Dict[str, Dict[str, Any]] = {}
    problems: List[Dict[str, str]] = []

    #: 上一次**发出请求**的时刻（monotonic）。⚠ 成功与失败**都**要记 ——
    #: 失败那次同样占用了 arXiv 的配额，不记就等于把重试加成倍打出去，
    #: 而重试正是最容易撞 429 的地方。
    last_sent = None
    #: ⚠⚠ 2026-10-13：`RateLimitedError` **不再与其它异常同命**。
    #:
    #: 下面 `except Exception` 的注释写着「一条不行不影响其余」——
    #: 对网络抖动 / 单条检索式语法错，这句话是**对的**（那确实是单条的事）。
    #: 但 429 不是「这条检索式不行」，是「这台机器现在不被允许发请求」
    #: ⇒ 继续 `continue` 会把**剩余全部检索式**背靠背打在被限流的 IP 上。
    #:
    #: 实测代价（8–14 条检索式 × 每次最多 3 次尝试）：
    #:     最多 **42 次**请求，全部 429，每次都在消耗配额 ——
    #:     而延长窗口正是继续加压的直接后果。
    #:
    #: ⇒ 见到限流就**停止整条腿**，并且必须把「哪几条没跑、为什么」透出去：
    #:   悄悄少做而只报「失败 N 条」，是在把「我们没做」说成「这些没有结果」
    #:   （本仓反复治的那族：故障渲染成肯定结论）。
    rate_limited_at: Optional[int] = None

    for q_idx, q in enumerate(queries):
        if min_interval and last_sent is not None:
            gap = min_interval - (clock() - last_sent)
            if gap > 0:
                sleep(gap)
        try:
            raw = arxiv_runner(query=q, max_results=max_results,
                               categories=categories,
                               sort_by="submittedDate")
        except Exception as e:  # noqa: BLE001 —— 一条不行不影响其余
            last_sent = clock()
            # ⚠ 限流**单独一类**：停掉整条腿，不 continue。
            # `isinstance` 而非 `"429" in str(e)` —— 靠字符串识别是脆的，
            # 文案一改就静默失效（错误信息里出现 "429" 未必是被限流）。
            if _is_rate_limited(e):
                rate_limited_at = q_idx
                problems.append({
                    "query": q,
                    "error": "被 arXiv 限流（HTTP 429）· 已停止本订阅剩余检索式 · %s"
                             % str(e)[:200],
                })
                break
            problems.append({"query": q,
                             "error": "%s: %s" % (type(e).__name__, str(e)[:160])})
            continue
        last_sent = clock()
        papers, err = _normalize_runner_result(raw)
        if err:
            problems.append({"query": q, "error": err})
            continue
        for p in papers:
            aid = p.get("arxiv_id")
            if not aid or aid in known:
                continue
            if aid in found:
                # 同一篇被多条检索式命中：记下来，但只留一份
                prev = found[aid].setdefault("matched_queries", [])
                if q not in prev:
                    prev.append(q)
                continue
            rec = dict(p)
            rec["matched_query"] = q
            # 必须在这里就初始化：否则同一篇被第二条命中时走
            # `setdefault("matched_queries", [])` 拿到的是**空**列表，
            # 结果 matched_queries 里只剩后面的 query，第一条凭空消失
            # （2026-10-02 被用例当场抓到：断言 ['rl','mas'] 实得 ['mas']）。
            rec["matched_queries"] = [q]
            found[aid] = rec

    out = list(found.values())
    out.sort(key=lambda p: str(p.get("published") or ""), reverse=True)

    # ⚠⚠ 「因为被限流而没跑」的那些检索式，**必须逐条列出来**。
    # 不列 = 用户以为「所有订阅都试过了，只是没什么新的」，
    # 而事实是「剩下的根本没发出去」—— 故障渲染成了肯定结论。
    # 与 `_rate_limited_message` 同源：不能停手而不说停了什么。
    if rate_limited_at is not None:
        skipped = queries[rate_limited_at + 1:]
        problems.append({
            "query": "（未执行）",
            "error": "因被 arXiv 限流，%d 条检索式**没有发出任何请求**：%s。"
                     "等窗口过去后重跑本订阅即可补上。"
                     % (len(skipped), "、".join(skipped) if skipped else "无"),
        })
    return out, problems


def _truncate_abstract(text: str, abstract_chars: int) -> str:
    """摘要清理：合并空白 + 按字符数截断 + 末尾省略号。

    Args:
        text: 原始摘要
        abstract_chars: 0 = 不输出；>0 = 截断到该字符数
    """
    if abstract_chars <= 0 or not text:
        return ""
    # 合并连续空白（换行/制表/多空格）成单个空格
    cleaned = " ".join(text.split())
    if len(cleaned) > abstract_chars:
        return cleaned[:abstract_chars] + "..."
    return cleaned


def build_digest(
    name: str,
    papers: List[Dict[str, Any]],
    date: str,
    abstract_chars: int = 300,
) -> str:
    """生成 markdown digest：标题 + 元信息 + 截断摘要。"""
    lines = [f"# arXiv digest · {name} · {date}", "",
             f"共 {len(papers)} 篇新论文", ""]
    for p in papers:
        lines.append(f"## [{p.get('title', '(no title)')}]({p.get('arxiv_url', '')})")
        authors = ", ".join(p.get("authors") or []) or "unknown"
        cats = ", ".join(p.get("categories") or [])
        lines.append(f"- Authors: {authors}")
        if cats:
            lines.append(f"- Categories: {cats}")
        if p.get("published"):
            lines.append(f"- Published: {p['published']}")
        abstract_text = _truncate_abstract(p.get("abstract", "") or "", abstract_chars)
        if abstract_text:
            lines.append(f"- Abstract: {abstract_text}")
        lines.append("")
    return "\n".join(lines)


def _merge_seen(path, name, subscription, ids):
    """结果已保存之后合并去重；不把旧订阅复活或覆盖新编辑。"""
    with _CONFIG_LOCK:
        current = _load(path)
        if current["subscriptions"].get(name) != subscription:
            return "subscription_changed"
        seen = current["seen"].setdefault(name, [])
        seen.extend(id for id in ids if id and id not in seen)
        current["seen"][name] = seen[-SEEN_CAP:]
        _save(path, current)
        return "saved"


def run_digest(
    name: str,
    config_path: Optional[Path | str] = None,
    out: Optional[str] = None,
    abstract_chars: int = 300,
    mark_seen: bool = True,
    today: Optional[str] = None,
    arxiv_runner: Optional[Any] = None,
) -> Dict[str, Any]:
    """抓取 + 去重 + 写 markdown；seen 只在写文件成功后才回写。

    Args:
        name: 订阅名
        config_path: 配置路径（默认 ``<data_root>/arxiv_daily.json``）
        out: 输出路径模板，含 {date} / {name} 占位
        abstract_chars: 摘要截断字符数
        mark_seen: true 才回写 seen
        today: 注入的日期字符串，便于测试
        arxiv_runner: 注入的 arxiv_search.run
    """
    if config_path is None:
        path = _config_path()
    elif isinstance(config_path, str):
        path = Path(config_path).expanduser()
    else:
        path = config_path
    try:
        data = _load(path)
    except ConfigCorruptError as e:
        return _corrupt_result(path, e, "digest")
    sub = data["subscriptions"].get(name)
    if not sub:
        return {"error": f"没有名为 {name} 的订阅，先 action=add"}
    if sub.get("enabled", True) is False:
        return {"error": "订阅已暂停，本次没有检索", "status": "paused", "name": name}

    date = today or datetime.date.today().isoformat()
    fresh, problems = fetch_new_detailed(sub, data["seen"].get(name, []),
                                         arxiv_runner=arxiv_runner)
    # 全线失败才算失败。用 fetch_new（吞掉 problems 的那个）会让这里
    # 把「arXiv 限流，一条没拉到」当成「成功，今天没有新论文」——
    # 2026-10-02 实测踩过：`run_digest` 因此报成功并写出一份 0 篇的
    # digest，seen 照常推进，于是那批论文**永久丢失**（下次不再拉）。
    if problems and not fresh:
        return {
            "error": "arXiv 抓取失败：%s" % "；".join(
                "%s → %s" % (p.get("query") or "(空)", p.get("error"))
                for p in problems),
            "name": name, "date": date,
            "query_errors": problems,
        }

    markdown = build_digest(name, fresh, date, abstract_chars)

    # ⚠⚠ 2026-10-07 修：默认输出**必须是绝对路径**。
    #
    # 原来是相对路径 `digests/{date}-{name}.md`，两个后果：
    #   ① **依赖 cwd**。手工跑时人在项目根，落在项目里看起来对；
    #      launchd 定时任务的 cwd 不是项目根（见 plist 的 WorkingDirectory），
    #      于是同一份配置会写到别处 —— 手工跑得到、定时跑拿不到，
    #      而两边都不报错。
    #   ② 落在源码目录里。`digests/` 既没被 .gitignore 也没被跟踪，
    #      每天新增一个 .md 文件，很容易被 `git add` 顺手带进仓库。
    #
    # ⇒ 与 `arxiv_daily.json` 同根：`data_root()` 之下，不跟源码混在一起。
    out_path = Path(
        (out or str(_config_path().parent / "digests"
                    / "{date}-{name}.md"))
        .format(date=date, name=name)).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8")

    # 关键：只在写文件成功后才回写 seen，写失败时论文不能被吞掉
    seen_update = "not_requested" if not mark_seen else "no_new"
    if mark_seen and fresh:
        seen_update = _merge_seen(path, name, sub, [p.get("arxiv_id") for p in fresh])

    result = {
        "name": name,
        "date": date,
        "out": str(out_path),
        "fetched_count": len(fresh) if fresh is not None else 0,
        "new_count": len(fresh),
        "seen_update": seen_update,
        "subscription_snapshot": sub,
        "markdown": markdown,
        "papers": [
            {
                "arxiv_id": p.get("arxiv_id"),
                "title": p.get("title"),
                "published": p.get("published"),
                "arxiv_url": p.get("arxiv_url"),
                "matched_query": p.get("matched_query"),
                "authors": p.get("authors", []),
                "summary": p.get("summary", ""),
                "categories": p.get("categories", []),
            }
            for p in fresh
        ],
    }
    if problems:
        # 部分失败要显式带出来：多检索式时只报「成功」会让用户以为
        # 领域内的新论文都覆盖到了，实际缺的正是那几条。
        result["query_errors"] = problems
    return result


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument(
        "--action",
        default="list",
        choices=["add", "list", "remove", "digest"],
        help="add=添加订阅, list=列出, remove=删除, digest=抓取并写摘要"
    )
    ap.add_argument("--name", help="订阅名（如 rlhf）")
    ap.add_argument("--keywords", help="arXiv 查询词，支持 au:/ti:/abs: 语法")
    ap.add_argument(
        "--categories",
        nargs="+",
        help="arXiv 分类过滤，如 cs.LG cs.CL"
    )
    ap.add_argument(
        "--max-results",
        dest="max_results",
        type=int,
        default=20,
        help="每次最多返回条数（1-50）"
    )
    ap.add_argument(
        "--config",
        dest="config_path",
        help="覆盖配置路径（测试时用）"
    )
    ap.add_argument(
        "--out",
        help="digest 输出路径模板，含 {date} / {name} 占位"
    )
    ap.add_argument(
        "--abstract-chars",
        dest="abstract_chars",
        type=int,
        default=300,
        help="摘要截断字符数（0 = 不输出摘要）"
    )
    ap.add_argument(
        "--no-mark-seen",
        dest="mark_seen",
        action="store_false",
        default=True,
        help="不回写 seen，可重复生成 digest"
    )
    args = ap.parse_args()

    result = run(
        action=args.action,
        name=args.name,
        keywords=args.keywords,
        categories=args.categories,
        max_results=args.max_results,
        config_path=args.config_path,
        out=args.out,
        abstract_chars=args.abstract_chars,
        mark_seen=args.mark_seen,
    )

    if "error" in result:
        print(f"❌ {result['error']}")
        if "valid_actions" in result:
            print(f"   可用动作: {', '.join(result['valid_actions'])}")
    else:
        if args.action == "list":
            if result["subscriptions"]:
                print(f"📋 共 {result['count']} 个订阅：")
                for sub in result["subscriptions"]:
                    cats = ", ".join(sub.get("categories", []) or ["无分类"])
                    print(f"  • {sub['name']}: {sub['keywords']}")
                    print(f"    分类: {cats} | 最大条数: {sub.get('max_results', 20)}")
            else:
                print("📋 暂无订阅，使用 --action add 添加")
        elif args.action == "add":
            print(f"✅ 已添加订阅: {result['subscription']['name']}")
            print(f"   关键词: {result['subscription']['keywords']}")
        elif args.action == "remove":
            if result["removed"]:
                print(f"🗑️  已删除订阅: {result['name']}")
            else:
                print(f"⚠️  订阅不存在: {result['name']}")
        elif args.action == "digest":
            print(f"📝 digest 已生成: {result['out']}")
            print(f"   新论文: {result['new_count']} 篇（共 {result['fetched_count']} 条）")
            if not args.mark_seen:
                print("   ⚠️  --no-mark-seen：未回写 seen")


if __name__ == "__main__":
    main()
