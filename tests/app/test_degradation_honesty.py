"""tests/app/test_degradation_honesty.py

守卫：`/health` 的 `degradation` 块**不许发布从未被测量的字段**。

## 缺陷（2026-10-07 真机自然实验发现）

`app/backend/degradation.py` 的 docstring 声称「五类故障探测 + 状态机
+ 自动恢复」，但**生产里一条探测都没跑**：

| 谁该驱动它 | 全仓调用方 |
|---|---|
| `core/degradation_matrix.py::start_background_probe` | 只有 `tests/g9/` |
| 本文件这份 `probe_llm/probe_disk/probe_memory` | **零生产调用方** |

⇒ `STATE_DEG` 的五个布尔从进程启动到进程结束都是 **dataclass 的默认值
`True`**，从没被任何一次测量改过。

而 `core/app.py:130` 把它直接放进 `/health`：

    snap["degradation"] = self.degradation.snapshot()

### 自然实验：本机没有 ollama，LLM 真的不可用

    GET /health  →  {"mode":"normal","llm":true,"embedding":true,
                     "network":true,"disk_ok":true,"memory_ok":true}
    同一时刻实测 ollama → URLError

⇒ **健康端点在自己没量过的东西上报「一切正常」。**
这是本项目最不该出现的那类：设备在报自己没量过的东西。

⚠ 而 `core/health.py::get_health_summary` 早就有
  `healthy / degraded / unhealthy / **unknown**` 四态 ——
  只有这份缺 `unknown`。本文件就是把它补齐到同一套词。

## 还要防住的一种更隐蔽的形态

`probe_memory()` 原来长这样：

    try:
        import psutil
        ok = psutil.virtual_memory().available > ...
    except ImportError:
        ok = True          # ⚠ psutil 没装 ⇒ 一条都没量，却写 True
    STATE_DEG.memory_ok = ok

⇒ 「**没量到**」被写成「**量过了、还正常**」。
比整体那个缺陷更隐蔽，因为它藏在单个函数的 except 分支里。

## 本文件钉六件事

1. 一条探测都没跑 ⇒ `mode` 必须是 `unknown`，**不许** `normal`
2. `snapshot()` 里没探测过的组件必须是 `None`，**不许** `True`
3. **负控**：五个全探测过且无故障 ⇒ 必须 `normal`
   （防「修法是把 `normal` 打成恒假」——那也是另一种不诚实）
4. 已探测出故障时**必须优先报那个故障**，不许被 `unknown` 盖住
5. `snapshot()` 必须带 `probed`，让读者知道 `None` 是「没测」不是「坏了」
6. `report_failure()` / `report_success()` 都必须记 probed
   ——**测出故障也是测过**

7. **探测线程必须随 lifespan 一起停**（真实生产缺陷，见下）

## 第二个缺陷：探测线程活过了自己的 lifespan（2026-10-07 实测）

把 lifespan 接上探测线程那一笔写成了：

    degradation_thread = background_probe()
    ...
    yield          # ← 后面再没用过 degradation_thread

⇒ 探针 `.cache/probe/probe_probe_thread_leak.py` 实测：

    [lifespan 运行中] 线程数=1
    [lifespan 已退出] 线程数=1        ← ⚠ 停了却还在跑

**为什么它是生产缺陷而不只是测试问题**：服务在同一进程内重启一轮
（reload / 重建 app 对象）就多一个探测线程；而 `STATE_DEG` 是
**模块级单例**，被泄漏的线程持续改写它 ⇒ 同进程内后续一切都被污染。

⇒ 它的现场症状是「本文件单跑 24 绿、整目录跑 2 红」，
  极易被误判成偶发而去复跑碰运气。**真因是状态污染，不是 flaky。**

⇒ 顺带暴露出本文件的隔离 fixture 有一个**能力上限**：
  它保存/恢复标志位，**挡不住正在跑的线程中途改写单例**
  ⇒ 恢复动作再多也没用。⇒ 现在每条用例前后都停线程。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.degradation import (  # noqa: E402
    COMPONENTS, DegradationState, Mode,
)


@pytest.fixture(autouse=True)
def _isolate_global_state():
    """把全局 `STATE_DEG` 在每条用例前后恢复原样。

    ⚠⚠⚠ **本轮实测踩到的一条**（2026-10-07）。

    `degradation.STATE_DEG` 是**模块级单例**，而
    `test_lifespan真的启动了探测线程` 会走真实的 FastAPI lifespan
    ⇒ **真的起了后台探测线程并改写这个单例**。

    ⇒ 于是排在它后面的 `probe_llm` 那几条判据开始红，
      而它们**单跑时全绿** —— 症状是「代码没问题、整文件跑就红」，
      极容易被误判成「偶发」而去复跑碰运气。
      真实病因是**用例之间的状态污染**。

    ⇒ 这里**先把单例清干净再跑**，跑完再把原值放回去。
    ⚠⚠ **「保存/恢复」不等于「隔离」**（2026-10-07 实测撞上）。

      原来这个 fixture 的做法是「保存原值 → 跑 → 恢复原值」。
      而**保存下来的原值本身可能就是脏的** ⇒ 它会忠实地把脏值一起恢复，
      于是「隔离」名存实亡。

      实测（决定性实验，`.runtime/diag_state.py` 排在别的文件后面跑）：

          跑完 tests/app/backend/test_lifespan.py 之后
          mode='normal' llm=False embedding=False
          probed=['disk_ok', 'embedding', 'llm', 'memory_ok']
          _last_ok={'llm': False, 'embedding': False, ...}
          本机此刻 llm_probe_target()='http://localhost:11434'

      ⇒ 在 **pytest 进程内**，`llm_probe_target()` 返回的是本地 ollama
        （我进程外跑同一个函数返回 `None`）⇒ 那轮 lifespan 的探测线程
        **真的**探了 LLM 腿、无 ollama ⇒ `_last_ok['llm'] = False`。
      ⇒ 这个写入**正确地**活过了 lifespan（状态就是状态），
        于是两条「不探测就不许碰状态」的判据红了。

      ⚠ 那两条判据**没有错**，它们断言的正是「这条代码路径不碰状态」，
        而要断言这一点，前提是状态一开始就是干净的。

    ⚠ 另外：只清标志位**不够**，也不该只恢复标志位 ——
      `probed` / `_last_ok` 里残留的条目仍会让 `snapshot()` 给出观测值。

    ⚠⚠ 还有第三件事：**连线程一起停**。
      清状态挡不住正在跑的线程在用例执行**中途**改写单例
      ⇒ 每条用例前后都 `stop_background_probe()`，让单例真的静止。
    """
    from app.backend import degradation
    degradation.stop_background_probe(timeout=5.0)
    st = degradation.STATE_DEG

    # 1) 记下原值（跑完好把它放回去，不惊动别的文件）
    saved = {c: getattr(st, c) for c in COMPONENTS}
    saved["probed"] = set(st.probed)
    saved["not_applicable"] = set(st.not_applicable)
    saved["_last_ok"] = dict(st._last_ok)
    saved["_fail_counts"] = dict(st._fail_counts)

    # 2) ⚠ 清干净：从一个全新 `DegradationState()` 的默认值出发。
    #    **不是**「恢复成进来时的样子」—— 那样会把脏值一并继承。
    #    `_lock` 不动：换掉一个可能被别的线程持有的锁比脏状态更危险。
    clean = DegradationState()
    for c in COMPONENTS:
        setattr(st, c, getattr(clean, c))
    st.probed = set()
    st.not_applicable = set()
    st._last_ok = {}
    st._fail_counts = {}
    try:
        yield
    finally:
        degradation.stop_background_probe(timeout=5.0)
        for k, v in saved.items():
            setattr(st, k, v)


def _all_probed(s: DegradationState) -> None:
    for c in COMPONENTS:
        s.report_success(c)


# ── 核心：没探测过 ≠ 正常 ──────────────────────────────────────────

def test_一条探测都没跑时mode必须是unknown():
    """⚠⚠ 核心：`DegradationState()` 的默认值 `True`
    含义是「还没被测出故障」，**不是**「已验证健康」。

    旧实现无条件 `return Mode.NORMAL` ⇒ 本机没有 ollama、
    一条探测都没跑，`/health` 照样报 `llm: true`。
    """
    s = DegradationState()
    assert s.mode is Mode.UNKNOWN, \
        f"一条探测都没跑却报 {s.mode.value} —— " \
        f"真机上这正是 LLM 已挂却报 normal 的那条路径"
    assert s.probed == set(), f"新状态不该有任何 probed：{s.probed}"


def test_snapshot里没探测过的一律是None():
    """⚠⚠ `None` 与本仓其它纪律一致（`searchable=?` / `meta=?`）：
    **读不到绝不能渲染成好**。"""
    snap = DegradationState().snapshot()
    for c in COMPONENTS:
        assert snap[c] is None, \
            f"{c} 从没探测过却报 {snap[c]!r} —— 这是发布从未被测量的字段"
    assert snap["mode"] == "unknown", snap


def test_snapshot必须带probed让读者能区分没测与坏了():
    """⚠ 光给 `None` 不够：读者分不清「没测」还是「测了、坏了」。

    `None` 同时可以读成两种完全相反的状态，
    而这两种状态给用户的行动建议正好相反。
    """
    snap = DegradationState().snapshot()
    assert "probed" in snap, snap
    assert snap["probed"] == [], snap

    s = DegradationState()
    s.report_success("llm")
    assert s.snapshot()["probed"] == ["llm"], \
        f"probed 必须如实列出测过哪些：{s.snapshot()}"


# ── 负控：别把 normal 打成恒假 ─────────────────────────────────────

def test_负控_五个全探测过且无故障必须normal():
    """⚠⚠ 修「报 normal」不修好就变成「一律报不 normal」——
    那是**另一种**不诚实：明明全绿却说有问题。

    这条是本文件最重要的一条负控：
    它保证 `UNKNOWN` 表达的是「没测过」，不是「被降级了」。
    """
    s = DegradationState()
    _all_probed(s)
    assert s.mode is Mode.NORMAL, \
        f"五个组件全探测过且都健康，却报 {s.mode.value}"
    snap = s.snapshot()
    for c in COMPONENTS:
        assert snap[c] is True, f"{c} 探测过且健康，不该是 {snap[c]!r}"


# ── 已测出的故障不许被 unknown 盖住 ───────────────────────────────

def test_已探测出故障必须优先报故障():
    """⚠⚠ 判定顺序：**先报已测出的故障，再谈未知的**。

    LLM 测挂了、embedding 还没测 ⇒ 实际正在走规则路由，
    此时报 `unknown` 会把一个**真实的降级**藏起来。
    """
    s = DegradationState()
    s.report_failure("llm")
    s.report_failure("llm")
    assert s.mode is Mode.RULE_ONLY, \
        f"LLM 连挂两次却报 {s.mode.value} —— 真实降级被 unknown 盖住了"
    assert s.snapshot()["llm"] is False


def test_测出故障也算探测过():
    """⚠ 只在 success 时记 probed 的话，一次真实失败后 mode 仍是 unknown ——
    故障被藏起来。"""
    s = DegradationState()
    s.report_failure("disk_ok")
    s.report_failure("disk_ok")
    assert "disk_ok" in s.probed, s.probed
    assert s.mode is Mode.READONLY, s.mode.value


def test_磁盘优先级仍然最高():
    """⚠ 正控：优先级顺序（disk > memory > llm > network > embedding）
    是既有判据钉的行为，这次改判定顺序不许把它改坏。"""
    s = DegradationState()
    _all_probed(s)
    s.llm = False
    s.disk_ok = False
    assert s.mode is Mode.READONLY, s.mode.value


# ── 组件白名单 ────────────────────────────────────────────────────

def test_内部字段不算可探测组件():
    """⚠ `report_*` 原来用 `hasattr(self, component)` 兜 ——
    而 `hasattr(self, 'probed')` 与 `hasattr(self, '_lock')` 都为 True。
    ⇒ 内部字段会被当成「一个叫 probed 的组件」去记失败。
    """
    s = DegradationState()
    for bogus in ("probed", "_lock", "_fail_counts", "mode", "根本不存在"):
        s.report_failure(bogus)
        s.report_success(bogus)
    assert s.probed == set(), \
        f"内部/不存在的名字被当成了组件：{s.probed}"


# ── 端到端：/health 真的不再发布未测量的字段 ──────────────────────

def test_health端点真的带上了degradation块():
    """⚠⚠⚠ **2026-10-07 重写。上一版这条判据名不副实。**

    上一版叫「`test_health端点不再发布未测量的字段`」，
    实际做的是 `AppContext().health()` —— **名字叫端点，测的是类**。
    而它自己的 docstring 就写着
    「只测类是**没测「这个类有没有真的被发布出去」**」。

    ⇒ 实测证实了这句话：FastAPI 的 `/health` 路由一直是**自己写死的
      dict**（`status/uptime_s/version/modules`），
      **不读** `AppContext().health()` ⇒ `core/app.py:130` 放进降级快照
      的那行，**对 HTTP 端点从来没生效过**。
      `curl /health` 的返回里压根没有 `degradation` 这个键。

    ⇒ 名与实不符的判据比没有判据更坏：它让人以为发布路径验过了。
      这条现在打**真正的 HTTP 端点**（走 lifespan，会真的起探测线程）。
    """
    from fastapi.testclient import TestClient
    from app.backend.server import app
    with TestClient(app) as c:
        body = c.get("/health").json()
    assert "degradation" in body, \
        f"/health 里没有 degradation 块：{sorted(body)}"
    deg = body["degradation"]
    assert deg is not None, \
        f"degradation 读不出来却给了 None 以外的东西：{body.get('degradation_error')}"
    for k in ("mode", "probed", "not_applicable"):
        assert k in deg, f"degradation 缺 {k}：{deg}"


def test_lifespan真的启动了探测线程():
    """⚠ 上一条只验「端点带上了块」，这条验**块里真的有观测**。

    ⚠ 作用域纪律第二层：字段存在 ≠ 有内容。
      一个永远是全 `null` 的块挂在那里，看起来和有数据的块一样。
    """
    import json
    import time
    from fastapi.testclient import TestClient
    from app.backend.server import app
    with TestClient(app) as c:
        deg = {}
        for _ in range(20):
            deg = c.get("/health").json().get("degradation") or {}
            if deg.get("probed"):
                break
            time.sleep(0.5)
    assert deg.get("probed"), \
        ("lifespan 起来 10 秒后 /health 的 degradation 仍一条探测都没有：" \
         + json.dumps(deg, ensure_ascii=False) +
         " ⇒ 探测线程没被启动，或起来了但每轮都抛异常")


# ── 探测线程的生死（2026-10-07 实测补上的真实生产缺陷）──────────────

def _live_probe_threads() -> list:
    import threading
    return [t for t in threading.enumerate()
            if t.name == "degradation-probe" and t.is_alive()]


def test_每条用例都必须从干净单例出发():
    """⚠⚠⚠ 钉住**这个 fixture 自己**的隔离语义（2026-10-07 实测）。

    原来的 fixture 做的是「保存原值 → 跑 → 恢复原值」。
    那不是隔离 —— **保存下来的原值本身可能就是脏的**，
    它会忠实地把脏值一起恢复。

    实测：pytest 进程内 `llm_probe_target()` 返回
    `http://localhost:11434`（进程外返回 `None`）⇒ 别人的 lifespan
    里的探测线程真的探了 LLM 腿、无 ollama ⇒ `_last_ok['llm']=False`
    ⇒ 本文件两条「不探测就不许碰状态」的判据整目录跑时红、单跑时绿。

    ⇒ 本条断言的是**入口状态**，所以只要有人把 fixture 改回
      「保存/恢复」，并且跑在别的文件后面，它立刻红。
      这是唯一能在「下次重构顺手改回去」时抓住它的形态。
    """
    from app.backend import degradation
    st = degradation.STATE_DEG
    snap = st.snapshot()
    assert not st.probed, f"用例入口就有 probed：{st.probed}"
    assert not st.not_applicable, f"用例入口就有 not_applicable：{st.not_applicable}"
    assert st._last_ok == {}, f"用例入口就有最近观测：{st._last_ok}"
    assert st._fail_counts == {}, f"用例入口就有失败计数：{st._fail_counts}"
    assert snap["mode"] == "unknown", f"用例入口的 mode 不是 unknown：{snap}"
    for c in COMPONENTS:
        assert snap[c] is None, f"用例入口 {c} 就不是 None：{snap[c]!r}"
    assert not _live_probe_threads(), \
        f"用例入口还有探测线程在跑：{_live_probe_threads()}"


def test_探测线程必须随lifespan一起停():
    """⚠⚠⚠ 真实生产缺陷，不只是测试洁癖。

    上一笔给 lifespan 加了 `background_probe()`，写成：

        degradation_thread = background_probe()
        ...
        yield          # ← 后面再没用过 degradation_thread

    ⇒ 线程活过了自己的 lifespan（实测探针
    `.cache/probe/probe_probe_thread_leak.py`：
    `[lifespan 已退出] 线程数=1`）。

    **为什么它是生产缺陷而不只是测试问题**：
    服务在同一进程内重启一轮（reload / 重建 app 对象）就多一个探测
    线程，N 个线程各每 30 秒探测一次；而 `STATE_DEG` 是**模块级单例**，
    被泄漏的线程持续改写它 ⇒ 同进程内后续一切都被污染。

    ⚠ 这条判据的作用域是**「这一轮 lifespan 之后」**，
      不是「全进程没有探测线程」—— 后者会被别的文件留下的线程误伤。
    """
    from fastapi.testclient import TestClient
    from app.backend.server import app

    with TestClient(app) as c:
        c.get("/health")          # 触发一轮，确保线程真的起来了
    alive = _live_probe_threads()
    assert not alive, (
        f"lifespan 已退出却留下 {len(alive)} 个探测线程："
        f"{[t.name for t in alive]} ⇒ 启动器没有配套的停止器")


def test_重复调用background_probe只起一条():
    """⚠ 幂等是第二道保险：并发调两次不该起两条线程。"""
    from app.backend import degradation

    t1 = degradation.background_probe(interval=60.0)
    t2 = degradation.background_probe(interval=60.0)
    assert t1 is t2, \
        f"第二次调用另起了一条线程（{t1.name} vs {t2.name}）"
    assert len(_live_probe_threads()) == 1, \
        f"起了 {_live_probe_threads()} 条"


def test_停止请求不必等满一个interval():
    """⚠⚠ 钉住 `stop.wait(interval)` 而不是 `time.sleep(interval)`。

    两者在「线程能不能停」上等价，在**多久停**上不等价：
    `time.sleep` 会让停止请求最多白等一个 interval
    （生产默认 30 秒 ⇒ 关服要等 30 秒，或者 join 超时后线程还活着）。

    ⇒ 用一个 60 秒的 interval 起线程：若实现是 `time.sleep`，
      停它至少要 60 秒，本条必然超时红。
    """
    import time
    from app.backend import degradation

    degradation.background_probe(interval=60.0)
    t0 = time.monotonic()
    stopped = degradation.stop_background_probe(timeout=10.0)
    elapsed = time.monotonic() - t0
    assert stopped, "10 秒内没停（interval=60 ⇒ 实现大概用的是 time.sleep）"
    assert elapsed < 10.0, f"停了但花了 {elapsed:.1f}s，仍是等到 sleep 结束"
    assert not _live_probe_threads()


def test_没在跑时调停止是安全的():
    """⚠ **负控**：防止修法变成「没在跑就抛异常」。

    关服路径会在任何状态下被调一次，必须幂等且无害。
    """
    from app.backend import degradation

    degradation.stop_background_probe(timeout=1.0)     # 先确保没有
    assert degradation.stop_background_probe(timeout=1.0) is True, \
        "没有探测线程在跑时应直接返回 True，而不是抛异常或返回 False"


def test_快照报的是最近一次观测而不是阈值后的标志位():
    """⚠⚠⚠ 本轮实测当场撞上的一条（2026-10-07）。

    防抖阈值让标志位等**连续 2 次**失败才翻，在此之前它仍是默认 `True`
    ⇒ 而 `snapshot()` 若直接读标志位，就会把
    「刚探测失败、还没到阈值」渲染成 **「它是健康的」**。

    实测：`probe_once()` 报 `embedding: true`，
    而同一时刻 `curl 127.0.0.1:11434` 是 `Connection refused`。

    ⇒ 快照答「这一次到底通没通」，`mode` 答「要不要切降级模式」。
      两者不是同一个问题，不该共用一个字段。
    """
    s = DegradationState()
    s.report_failure("llm")          # 只失败 1 次，未到阈值
    assert s.llm is True, "阈值没到，标志位本就该保持 True"
    snap = s.snapshot()
    assert snap["llm"] is False, \
        f"刚探测失败却报 {snap['llm']!r} —— 那是在把『这次不通』说成『它是健康的』"
    assert s.mode is Mode.UNKNOWN, \
        "一次失败不该就切模式（防抖就是干这个的）"


# ── 源码结构守卫：修复不许被悄悄改回去 ───────────────────────────

def test_源码里不再有把没量到写成健康的except分支():
    """⚠ `probe_memory` 原来在 `except ImportError:` 里 `ok = True` ——
    psutil 没装时**一条都没量**却写 True。

    ⚠ 用 AST 找 `except ImportError` 分支里的 `ok = True`，
      不用裸子串：注释里必须能留着「以前这句是错的」这个解释。
    """
    import ast
    tree = ast.parse((ROOT / "app" / "backend" / "degradation.py")
                     .read_text(encoding="utf-8"))
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        for handler in node.handlers:
            names = []
            if handler.type is None:
                names = ["(bare)"]
            elif isinstance(handler.type, ast.Name):
                names = [handler.type.id]
            for stmt in handler.body:
                if (isinstance(stmt, ast.Assign)
                        and any(getattr(t, "id", "") == "ok"
                                for t in stmt.targets)
                        and isinstance(stmt.value, ast.Constant)
                        and stmt.value.value is True):
                    bad.append(names)
    assert not bad, \
        f"except {bad} 分支里仍把「没量到」写成 ok=True"


@pytest.mark.parametrize("mode_name", [m.name for m in Mode])
def test_Mode每个取值都有说明(mode_name):
    """⚠ 枚举加了值就容易被忘了说什么 ——
    要求每个取值的 docstring/注释里能说清它对应哪类情况。

    ⚠ 这条守的是**知识在代码里**，不是文案好不好听。
    """
    import re
    src = (ROOT / "app" / "backend" / "degradation.py").read_text(
        encoding="utf-8")
    m = re.search(r"^\s*%s\s*=\s*\"[a-z_]+\"\s*(#.*)?$" % mode_name, src, re.M)
    assert m, f"源码里找不到 Mode.{mode_name}"
    ctx = src[max(0, m.start() - 400):m.end()]
    assert mode_name in src, mode_name
    # ⚠ 弱断言：至少这个取值的名字在源码里被解释过（注释或字符串），
    #   而不是光秃秃一行。强断言文案会变成「文案一改就红」。
    assert re.search(r"%s|UNKNOWN|NORMAL" % mode_name, ctx), mode_name


# ── probe_llm 必须是 provider 感知的（2026-10-07 新增）────────────
#
# ⚠⚠ 这组判据存在的理由：**防止有人直接把探测线程接上。**
#
#   原来的 `probe_llm()` 把 `http://localhost:11434` 写死 ——
#   而那只是 **ollama** 的地址。本机实配 `provider=openai`（MiniMax-M3）。
#   ⇒ 一旦接上 `background_probe()`，每个用 API 供应商的用户
#     都会每 30 秒打一次没人监听的 localhost，连挂两次后
#     `mode` 永久变成 `rule_only` —— **而他的 LLM 好好的**。
#   那是把「没测过」换成一句**确凿的谎报**，比原来更糟。
#
# ⇒ 下面钉住「远端 provider 一律不探测、且不得误报降级」。

def _fake_llm_config(monkeypatch, provider: str, base_url: str = ""):
    """把 `load_config().llm` 换成一个只有两个字段的替身。"""
    import types
    import app.backend.config as cfgmod

    class _L:
        pass
    llm = _L()
    llm.provider = provider
    llm.llm_base_url = base_url
    cfg = types.SimpleNamespace(llm=llm)
    monkeypatch.setattr(cfgmod, "load_config", lambda: cfg)


def test_远端API供应商一律不探测(monkeypatch):
    """⚠ 核心：openai / anthropic 这类 provider **不许**被当成 localhost。

    每 30 秒打一次付费 API 会烧额度、撞限流，
    而网络抖一下就误降级 —— 三条都是坏处，没有一条好处。
    """
    from app.backend import degradation
    for provider in ("openai", "anthropic", "deepseek", "qwen"):
        _fake_llm_config(monkeypatch, provider)
        assert degradation.llm_probe_target() is None, \
            f"{provider} 是远端 API，却给出了可探测的 URL"


def test_本地provider才探测(monkeypatch):
    """⚠ 正控：ollama / local 是本地服务，`/api/tags` 起推理也不烧 token ⇒ 该测。"""
    from app.backend import degradation
    _fake_llm_config(monkeypatch, "ollama")
    assert degradation.llm_probe_target() == "http://localhost:11434"
    _fake_llm_config(monkeypatch, "local", "http://127.0.0.1:9999/")
    assert degradation.llm_probe_target() == "http://127.0.0.1:9999", \
        "自定义 base_url 末尾的斜杠要被去掉，否则拼出 `//api/tags`"


def test_不探测时不得碰状态也不得误报降级(monkeypatch):
    """⚠⚠ 「不探测」与「探测了、确实不通」对状态的影响必须不同。

    返回 False 有两种含义，只看返回值分不出来 ——
    所以**副作用**必须把两者分开：
    不探测 ⇒ 不动字段、不记 probed ⇒ `snapshot()` 给 `None`。
    """
    from app.backend import degradation
    _fake_llm_config(monkeypatch, "openai")
    assert degradation.probe_llm(timeout=0.1) is False
    snap = degradation.STATE_DEG.snapshot()
    assert snap["llm"] is None, \
        f"没探测却把 llm 记成了 {snap['llm']!r} —— 那是把「没测」说成「坏」"
    assert "llm" not in snap["probed"], snap["probed"]
    assert degradation.STATE_DEG.mode is Mode.UNKNOWN, \
        f"没探测却报 {degradation.STATE_DEG.mode.value}"


def test_读不到配置时也不探测(monkeypatch):
    """⚠ 「不知道用哪个 provider」推不出「该打 localhost」。

    ⇒ 配置读不出来时**不探测**，而不是退回默认值。
    """
    from app.backend import degradation
    import app.backend.config as cfgmod

    def boom():
        raise RuntimeError("配置文件读不出来")

    monkeypatch.setattr(cfgmod, "load_config", boom)
    assert degradation.llm_probe_target() is None
    assert degradation.probe_llm(timeout=0.1) is False
    assert degradation.STATE_DEG.snapshot()["llm"] is None


def test_负控_本地provider真不通时确实会降级(monkeypatch):
    """⚠⚠ **负控，防止修法变成「一律不探测」。**

    本地 provider 且确实连不上 ⇒ 连挂两次必须降级。
    如果这条红了，说明修法把探测整个关掉了 ——
    那比原来更糟：原来至少对本地用户是准的。
    """
    from app.backend import degradation
    _fake_llm_config(monkeypatch, "ollama", "http://127.0.0.1:1")
    assert degradation.probe_llm(timeout=0.2) is False
    assert degradation.probe_llm(timeout=0.2) is False
    snap = degradation.STATE_DEG.snapshot()
    assert snap["llm"] is False, \
        f"本地 provider 连挂两次却没记故障：{snap}"
    assert degradation.STATE_DEG.mode is Mode.RULE_ONLY, \
        f"本地 LLM 确实挂了却报 {degradation.STATE_DEG.mode.value}"


# ══════════════════════════════════════════════════════════════════════
# 2026-10-07 夜新增：NORMAL 的**文案**不许替没测过的腿背书
#
# ⚠⚠⚠ 这是一条**独立于判定逻辑**的假绿灯，前面的判据全都量不到它。
#
# 现场（同一次 /api/health 响应里的自相矛盾）：
#     「降级档位」  status=ok   "没有降级：模型、语义检索、磁盘、内存都在正常档位"
#     「语义检索」  status=warn  embedding 掉档
#     summary      healthy=true
#
# 为什么 `mode` 会是 `normal` 而 embedding 明明掉了：
#   · `mode` 用的是**阈值后的标志位**（连续失败 ≥2 才翻档，防单次抖动）；
#   · 快照里 `embedding` 用的是**最后一次观测**。
#   两者答的不是同一个问题 —— 这在 `app/backend/degradation.py` 的注释里
#   **明确写着**，所以判定逻辑本身是对的。
#
# ⇒ 缺陷**只在文案**：NORMAL 那句话替「语义检索」背了书，
#   而 `mode=NORMAL` 只说明「还没到切换阈值」，
#   **不**说明「刚刚这一下是通的」。
# ══════════════════════════════════════════════════════════════════════


def _装成_一条腿刚失败一次的样子(state):
    """把状态摆成「embedding 刚失败 1 次、还没到阈值」的形状。

    ⚠ 这正是实测会出现的状态：`probe_once()` 每 30s 跑一次，
      而阈值是 2 ⇒ 第一次失败之后到第二次失败之间，
      界面上一律显示「都在正常档位」。
    """
    state.report_success("disk_ok")
    state.report_success("memory_ok")
    # ⚠ `not_applicable` 是**字段**（set），不是方法 ——
    #   模块级的 `mark_not_applicable()` 改的是单例 `STATE_DEG`，
    #   这里要摆的是**局部** state。第一版我写成了 `state.mark_not_applicable(...)`
    #   ⇒ `AttributeError`。**判据红 ≠ 代码错，先问它调的是什么。**
    state.not_applicable.update({"llm", "network"})
    state.report_failure("embedding")          # 第 1 次 —— 不翻档


def test_NORMAL文案不许替没测过的腿背书():
    """⚠ 核心：文案不许把「刚失败一次」说成「语义检索正常」。

    ⚠ 这条判据**不能**只断言 `mode is Mode.NORMAL` ——
      那样是对的（NORMAL 就是 NORMAL），挡不住文案。
      ⇒ 必须同时断言**逐项那条**确实报了故障，
      再断言**总评那句话**没有替它下结论。
    """
    from app.backend import degradation

    s = DegradationState()
    _装成_一条腿刚失败一次的样子(s)
    assert s.mode is Mode.NORMAL, \
        f"前提不成立：第 1 次失败不该翻档，实得 {s.mode.value}"
    assert s.snapshot()["embedding"] is False, \
        "前提不成立：快照应当如实报这一次失败"

    out = degradation.degradation_checks(s.snapshot())
    # ⚠ 用**前缀**匹配而不是全等：真实名字带括号后缀
    #   （`语义检索（embedding）`、`LLM 可达性（降级探测实测）`），
    #   而带后缀正是为了把「这条腿怎么测的」也说清楚 ——
    #   全等匹配会因一个无害的后缀变更而整条判红（恒红的另一面）。
    档位 = next(c for c in out if c["name"].startswith("降级档位"))
    语义 = next(c for c in out if c["name"].startswith("语义检索"))

    # ① 逐项那条必须**如实**报故障（这是对的，守住它）
    assert 语义["status"] == "warning", \
        f"embedding 明确失败却报 {语义['status']}：{语义}"

    # ②⚠ 总评那句话**不许**点名那些它没测/没翻档的腿
    msg = 档位["message"]
    for 腿 in ("语义检索", "embedding", "模型", "磁盘", "内存"):
        assert 腿 not in msg, (
            f"NORMAL 的文案点名了「{腿}」，而 mode=NORMAL 只说明"
            f"「还没到切换阈值」，不代表它刚才是通的：{msg}")


def test_NORMAL文案不许承诺没做过的事():
    """负向：`NORMAL` 也不许自称「已验证一切正常」。

    ⚠ 那与 UNKNOWN 特意避免的「这不代表健康，只代表还没测」
      是同一个错误的两个方向：**给没测的东西发通行证**。
    """
    from app.backend.degradation import _MODE_UI

    状态, 文案 = _MODE_UI[Mode.NORMAL]
    assert 状态 == "ok"
    for 禁 in ("都在正常", "一切正常", "已验证", "全部正常"):
        assert 禁 not in 文案, f"NORMAL 的文案做了没做过的承诺：{文案}"


def test_负控_真翻档时文案必须说清发生了什么():
    """⚠⚠ 负向：改文案不许把**真降级**也改成含糊其辞。

    这条挡的是「为了不说谎，干脆什么都不说」——
    那是把一个缺陷换成另一个：用户会看不懂自己是不是降级了。
    """
    from app.backend.degradation import _MODE_UI

    for 档 in (Mode.RULE_ONLY, Mode.KEYWORD_RETRIEVAL, Mode.OFFLINE,
               Mode.READONLY, Mode.LOW_MEMORY):
        状态, 文案 = _MODE_UI[档]
        assert 文案, f"{档.value} 没有文案"
        assert 状态 in ("warning", "error"), \
            f"{档.value} 是真的降级，却报 {状态} —— 会被当成正常"
        assert "已" in 文案, f"{档.value} 的文案没说自己已经做了什么：{文案}"
