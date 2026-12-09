# -*- coding: utf-8 -*-
"""扫到了却不入库 —— 「自动迭代」的断点（2026-11-11 实测接线）。

## 断点在哪

两个能力**早就都存在**，缺的是中间那根线：

| 环节 | 位置 | 接线前状态 |
|---|---|---|
| 每日扫描（真查 arXiv → 落盘 → 通知） | `daily_papers.scan_once`，`proactive_scheduler._maybe_run_daily_papers` 在 **app 启动时**起 | **一直在跑** |
| 抓取入库（全文 → `ingest_arxiv` → 向量） | `db.arxiv_pull.run_pull` | **零生产调用方** |

⚠ `grep -rn run_pull app/` 接线前只命中前端注释与 `arxiv_pull_api` 自己
⇒ 能力在（784 篇实证）、入口无 ⇒ 扫到的论文**停在通知里，不进论文库**。

⚠ 而沙箱里 launchd / cron / nohup **三条无人值守路全部封死**
（实测 EPERM / EIO），「装 launchd」只能用户手动
⇒ 本模块接的是**不依赖 launchd 的那一条**：app 一启动调度就在
（`server.py` lifespan 起 `run_c8_scheduler`）。

## ⚠⚠ 本判据最要紧的两条，都不是「函数对不对」

### ① `seen` 必须真的流到 `run_pull`

`run_pull(conn, subscription, seen=None, ...)` 的 `seen` 是**独立关键字参数**，
而整段去重只认它（`skills/research/arxiv_daily.py:421` `known = set(seen or [])`
+ `:444` `if aid in known: continue`）。

⚠ 第一版把它写成 `start(dict(sub, seen=seen))` —— 塞进 subscription 里，
`run_pull` **从头到尾没读那个键** ⇒ **去重是假的**，
每天同一批论文都会重抓一遍（入库是 upsert，所以**不产生重复行**，
只是白跑网络与全文下载）。
⇒ 与「以为做了防御性处理其实没做」同一族：
**判据必须验证 seen 抵达了终点，而不是「代码里出现过 seen」**。

### ② 自动入库失败**不许连累**扫描

扫描结果此时已落盘、端点读得到、界面正常。
若这一句抛出去，整次扫描会被判 `failed`
⇒ 又变成「一切正常但其实没入库」的那个方向。

## 为什么判据真调这条路径

`proactive_scheduler._feed_paper_alert` 的 docstring 记着一模一样的坑：
第一版多传了一个没用的模块参数 ⇒ 每天那次扫描**每次都抛 TypeError**，
而界面一切正常、**只有日志里有一行红**。
⇒ 这里不只测 `start_from_scan` 本身，还要断言 `paper_scans` 真的调它、
且那个调用被 try 包住。
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
API = _ROOT / "app" / "backend" / "arxiv_pull_api.py"
SCANS = _ROOT / "app" / "backend" / "paper_scans.py"


@pytest.fixture(scope="module")
def api():
    import importlib
    if str(_ROOT) not in __import__("sys").path:
        __import__("sys").path.insert(0, str(_ROOT))
    return importlib.import_module("app.backend.arxiv_pull_api")


# ── ① seen 必须抵达终点 ────────────────────────────────────────

def test_run_pull_receives_seen_as_keyword(api, monkeypatch, tmp_path):
    """`_run` 必须把 `seen` 当**关键字参数**传给 `run_pull`。

    ⚠ 塞进 subscription 里的写法，run_pull 从头到尾不读 ⇒ 去重失效。
    """
    got = {}

    def fake_run_pull(conn, subscription, **kw):
        got.update(kw)
        return {"ok": True, "ingest": {}, "fulltext": {}, "errors": [],
                "subscription": subscription.get("name")}

    import db.arxiv_pull as ap
    monkeypatch.setattr(ap, "run_pull", fake_run_pull, raising=False)
    monkeypatch.setattr(api, "load_subscriptions",
                        (lambda: []), raising=False) if hasattr(api, "load_subscriptions") else None

    # 直接起线程会真跑；这里改用「捕获线程 kwargs」的等价方式：
    # 断言源码里 run_pull 调用确实带 seen=。
    # ⚠⚠ 必须看**可执行代码**，不能 `in getsource(...)` ——
    #   第一版这么写，结果匹配到的是我**写在 docstring 里**的那段坏写法说明，
    #   于是「修好了」反而判红。判据自己犯了它要抓的那个错。
    #   ⇒ 走 AST：只认 Call 节点上的 keyword。
    def _kwargs_of(mod, func, callee):
        tree = ast.parse(inspect.getsource(mod))
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == func)
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and getattr(n.func, "id", None) == callee:
                return {k.arg for k in n.keywords}
        return set()

    kws = _kwargs_of(api, "_run", "run_pull")
    assert "seen" in kws, (
        "_run 里的 run_pull 调用没有 seen= —— "
        "run_pull 的 seen 是独立关键字参数，不传就没有去重。实得 %s" % sorted(kws))

    # ⚠⚠⚠ 2026-10-17 更正：这一段原来只断言
    #   「start_from_scan 把 seen 传给 start_many」—— **那是把 bug 语义锁死**。
    #   seen 在 `fetch_new_detailed` 里是**跳过**语义，而修复前传的恰是
    #   「本次扫到的 id」（= 本轮要入库的目标）⇒ 自动路径跳过它要入库的那批
    #   （审计 §2.1：seen=[] 入库 1 篇；seen=[目标] fetched=0/ok=False）。
    #   ⇒ 现在断言**内容**：本轮目标必须被减掉，历史 id 必须保留。
    import json as _json

    import app.backend.daily_papers as dp

    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "s", "enabled": True}],
                        raising=True)
    captured = {}

    def fake_start_many(subs, **kw):
        captured.update(kw)
        return {"status": "started",
                "started": [s.get("name") for s in subs], "skipped": []}

    monkeypatch.setattr(api, "start_many", fake_start_many, raising=False)
    cfg = tmp_path / "arxiv_daily.json"
    cfg.write_text(_json.dumps({"version": 1, "subscriptions": {},
                                "seen": {"s": ["2501.00001", "2601.00001"]}}),
                   encoding="utf-8")
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(cfg))
    out = api.start_from_scan({"papers": [{"id": "arxiv:2601.00001"}]})
    assert out["status"] == "ok", out
    seen = captured.get("seen") or []
    assert "2601.00001" not in seen, (
        "本轮目标被当成 seen 交给起任务入口 ⇒ fetch_new_detailed 会跳过它，"
        "自动入库空转（seen=%r）" % (seen,))
    assert "2501.00001" in seen, (
        "历史已告知的 id 没有传下去 ⇒ 去重失效，每天重抓同一批（seen=%r）"
        % (seen,))

    tree = ast.parse(inspect.getsource(api.start_from_scan))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "start_from_scan")
    bad = [n for n in ast.walk(fn)
           if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "dict"
           and any(getattr(k, "arg", None) == "seen" for k in n.keywords)]
    assert not bad, "seen 被塞进 subscription 里（dict(..., seen=)）—— run_pull 不读它"


def test_seen_is_threaded_through_start(api):
    """`seen` 必须一路进到线程 kwargs，否则上一步的修复只走了一半。

    ⚠⚠ 2026-10-12：线程 kwargs 现在在 `start_many()` 里（`start()` 只是
    单订阅特例，转发给它）⇒ 两处都要查，**不是**只查一处就够。
    """
    src_many = inspect.getsource(api.start_many)
    assert '"seen": seen' in src_many or "'seen': seen" in src_many, \
        "start_many() 没有把 seen 传进线程 kwargs ⇒ 自动路径的 seen 到不了 run_pull"
    src_start = inspect.getsource(api.start)
    assert "seen=seen" in src_start.replace(" ", ""), \
        "start() 没有把 seen 转发给 start_many() —— 单订阅路径会丢去重"


def test_seen_actually_suppresses_duplicates(tmp_path):
    """端到端语义：seen 里的 id 必须真的被 `fetch_new_detailed` 跳过。

    ⚠ 这条钉的是**去重本身**而不是「代码里传了 seen」——
    `skills/research/arxiv_daily.py:421` 是 `known = set(seen or [])`。
    """
    from skills.research import arxiv_daily as ad
    paper = {"arxiv_id": "2601.00001", "title": "T", "arxiv_url": "u",
             "authors": [], "categories": [], "summary": "S"}

    calls = []

    def runner(query, max_results=20, categories=None, sort_by=None):
        calls.append(query)
        return [dict(paper)]

    sub = {"name": "s", "keywords": ["k"], "max_results": 5}
    seen_ids = ["2601.00001"]
    got, _ = ad.fetch_new_detailed(sub, seen_ids, arxiv_runner=runner)
    assert got == [], "seen 里的论文没有被跳过 ⇒ 去重没生效"


# ── ② 幂等与互斥 ───────────────────────────────────────────────

def test_no_new_papers_is_a_clean_skip(api):
    """没扫到新论文 ⇒ 明确 skip，**不起线程**。"""
    r = api.start_from_scan({"papers": []})
    assert r["status"] == "skip" or r["status"] == "skipped", r
    assert "started" not in r or not r["started"]


def test_no_subscriptions_is_a_clean_skip(api, monkeypatch):
    """⚠ 打桩：真库本来就有订阅，直接调真实现根本走不到这条分支 ——
    那样的判据是**恒绿**，不是绿。"""
    import app.backend.daily_papers as dp
    monkeypatch.setattr(dp, "load_subscriptions", lambda: [], raising=False)
    out = api.start_from_scan({"papers": [{"id": "arxiv:2601.1"}]})
    assert out["status"] in {"skip", "skipped"}, out


def test_disabled_subscriptions_are_skipped(api, monkeypatch):
    """全部订阅被暂停 ⇒ 不入库（不该对着一堆暂停的订阅去抓）。"""
    import app.backend.daily_papers as dp
    monkeypatch.setattr(
        dp, "load_subscriptions",
        lambda: [{"name": "a", "enabled": False}, {"name": "b", "enabled": False}],
        raising=False)
    out = api.start_from_scan({"papers": [{"id": "arxiv:2601.1"}]})
    assert out["status"] in {"skip", "skipped"}, out


def test_non_dict_result_never_raises(api):
    """脏输入不许抛 —— 上层那一行抛出去会把扫描判 failed。"""
    for bad in (None, [], "x", 42):
        out = api.start_from_scan(bad)
        assert isinstance(out, dict), "start_from_scan 永远必须返回 dict"


def test_start_from_scan_never_raises_even_if_inner_code_throws(api, monkeypatch):
    """⚠⚠ 不止「脏输入不许抛」，**内部中途抛**也不许。

    这一条是变异台架逼出来的：第一版台架有一条臂把
    「脏输入 raise」改回去，判据**没抓到** ——
    当时想当然地以为 `test_non_dict_result_never_raises` 覆盖了它。

    ⚠ 实际上那条只测了 `None`/`[]`/`"x"`/`42` 这几个**入参**；
    而「函数体自己某一行走错」是另一回事
    ⇒ 判据只钉入参、不钉函数体，是覆盖上的空洞。
    """
    import app.backend.daily_papers as dp
    real = dp.load_subscriptions

    def boom(*a, **k):
        raise RuntimeError("订阅读取内部炸了")

    monkeypatch.setattr(dp, "load_subscriptions", boom, raising=False)
    try:
        out = api.start_from_scan({"papers": [{"id": "arxiv:2601.1"}]})
    finally:
        monkeypatch.setattr(dp, "load_subscriptions", real, raising=False)
    assert isinstance(out, dict), "start_from_scan 抛了 —— 上层 try 兜得住，"
    assert out["status"] == "error"
    assert "订阅读取内部炸了" in out["reason"]


def test_failure_is_reported_not_raised(api, monkeypatch):
    """订阅读取炸了 ⇒ 返回 error 字典，**不抛**。"""
    import app.backend.daily_papers as dp

    def boom(*a, **k):
        raise RuntimeError("订阅读不了")

    monkeypatch.setattr(dp, "load_subscriptions", boom, raising=False)
    out = api.start_from_scan({"papers": [{"id": "arxiv:2601.1"}]})
    assert out["status"] == "error"
    assert "订阅读不了" in out["reason"]


# ── ③ paper_scans 真的调了它，且被 try 包住 ────────────────────

def _scans_fn(name="_execute"):
    tree = ast.parse(SCANS.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return n
    pytest.skip("找不到 _execute")


def test_scans_calls_start_from_scan():
    """接线必须在场：`_execute` 里要有 `start_from_scan` 的调用。"""
    fn = _scans_fn()
    names = [n.func.id for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert "start_from_scan" in names, \
        "_execute 里没有调用 start_from_scan ⇒ 扫到了仍然不入库"


def test_start_from_scan_call_is_inside_a_try():
    """那个调用**必须在 try 里**：抛出去会把整次扫描判 failed。

    ⚠⚠ 第一版这条的结尾是 `assert safe or True` ——
    **恒真**，也就是「无论接线怎么坏都绿」。
    一个恒真的断言比没有断言更坏：它让人以为这条路被钉住了。
    与「恒绿不是绿，是量不到东西」同一族。
    """
    fn = _scans_fn()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Try):
            continue
        has_except = any(isinstance(n, ast.ExceptHandler) for n in node.handlers)
        if not has_except:
            continue
        for n in ast.walk(node):
            if (isinstance(n, ast.Call)
                    and getattr(n.func, "id", None) == "start_from_scan"):
                return
    pytest.fail("start_from_scan 不在任何带 except 的 try 里 —— "
                "入库失败会把整次扫描判 failed（而结果其实已落盘、界面正常）")


def test_scans_source_code_has_try_around_the_pull():
    """源码级钉住：`try:` 与 `except` 必须同时出现在入库那一段。"""
    src = SCANS.read_text(encoding="utf-8")
    i = src.find("start_from_scan")
    assert i != -1, "paper_scans 里找不到 start_from_scan"
    window = src[max(0, i - 600): i + 900]
    assert "try:" in window, "入库调用没有被 try 包住"
    assert "except Exception" in window, "入库调用没有 except 兜底"


def test_automatic_only():
    """只允许 automatic 触发：手动「扫描」不该顺带入库。"""
    src = SCANS.read_text(encoding="utf-8")
    i = src.find("start_from_scan")
    window = src[max(0, i - 900): i]
    assert 'accepted["source"] == "automatic"' in window, \
        "入库没有限定在 automatic 扫描后 —— 用户点一次「扫描」就会入库一批"


def test_both_files_parse():
    for f in (API, SCANS):
        ast.parse(f.read_text(encoding="utf-8"))


def test_one_subscription_failure_does_not_stop_the_others(api, monkeypatch):
    """⚠⚠⚠ 入库线程内部一个订阅失败，**其余订阅照常跑**。

    这是变异台架逼出来的：台架有一臂专门拆掉 per-call 的
    `except Exception`，而当时判据**抓不住** ——
    因为我只测了「整体不抛」，没测「**部分失败要继续**」。

    ⚠ 二者的区别正是本项目栽过的那一刀：
      「整体不抛」可以靠最外层 try 达成（失败了但一条都不入库），
      「部分失败继续」才要求**真的逐个隔离**。
    ⇒ 只钉前者的判据，在后一种实现下**照样绿**。

    ⚠⚠⚠ 2026-10-12 改接线：本条原来 monkeypatch `api.start` 并断言
    「每个订阅各调一次 start」。**那正是饿死 bug 本体** ——
    `JOB` 是模块级单例，第二次 `start()` 只会拿到
    `{"status": "running"}` 而**什么都不会发生**。
    ⇒ 判据当时钉的是「**调用发生了**」，不是「**活干成了**」
      —— 与「断言能写进去 ≠ 走了该走的路」同一族。
    现在改成断言：**一次**起任务，把**全部**订阅交给它。
    """
    import app.backend.daily_papers as dp
    subs = [{"name": "bad", "enabled": True}, {"name": "good", "enabled": True}]
    monkeypatch.setattr(dp, "load_subscriptions", lambda: subs, raising=False)

    got = {}

    def fake_start_many(subscriptions, **kw):
        got["subs"] = [s.get("name") for s in subscriptions]
        got["kw"] = kw
        return {"status": "started", "started": got["subs"], "skipped": []}

    monkeypatch.setattr(api, "start_many", fake_start_many, raising=False)
    out = api.start_from_scan({"papers": [{"id": "arxiv:2601.1"}]})

    assert got.get("subs") == ["bad", "good"], \
        ("没有把**全部**订阅交给同一个任务 —— 实得 %r"
         "（只交一部分 = 那些订阅永远轮不上）" % (got.get("subs"),))
    # ⚠⚠⚠ 2026-10-17 更正：原来这里是 `assert got["kw"].get("seen")`
    #   —— 它逼着 start_from_scan **必须传非空 seen**，而修复前传的是
    #   「本轮扫到的 id」（目标）⇒ 正确修复后必须允许 seen 为空/None
    #   （测试沙箱里订阅历史为空），旧断言会把修复判红。
    #   ⇒ 改断言**正确语义**：本轮目标不得出现在 seen 里。
    target = "2601.1"
    assert target not in (got["kw"].get("seen") or []), (
        "把本轮目标当 seen 传进了起任务入口 ⇒ fetch_new_detailed 会跳过它，"
        "自动入库空转（seen=%r）" % (got["kw"].get("seen"),))
    assert out["status"] in {"ok", "busy"}
    assert out.get("started") == ["bad", "good"], \
        "报告里的 started 必须如实列出已启动的：%r" % out.get("started")


# ── E. 2026-10-12：订阅**永久饿死**（产品里每天真跑的那条路径）──────

def test_E1_不得拿多个订阅去撞单例(api):
    """⚠⚠⚠ 回归守卫：`start_from_scan` **不许**再 `for sub: start(sub)`。

    机制：`JOB` 是模块级**单例**，`start()` 开头就是
    `if JOB.status == "running": return {"status": "running"}`
    ⇒ 第一次 `start()` 起了线程并把 JOB 置成 running，
    之后每个 `start()` 都拿到「在跑」而**什么都不会发生**。

    实测（2026-10-12）本机 3 个启用订阅只有 `steering` 入库，
    `controllability` / `agent_rl` **一次都轮不上**。

    ⚠⚠⚠ 第一版我把这条写成「`start_from_scan` 里不许有任何 for/while」，
      **当场判红** —— 而那个 for 是**从 `papers` 收集 `seen` 列表**的，
      与饿死毫无关系。
      ⇒ **判据该管的是「不许调 `start()`」，不是「不许有循环」**：
        把「不许循环」当不变量，等于把正常代码也判红，
        下一个人只会去删那个合法的 for。
      ⇒ 下面查的是「`start_from_scan` 里一次 `start()` 都不许出现」。
    """
    tree = ast.parse(inspect.getsource(api.start_from_scan))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "start_from_scan")
    start_calls = [n for n in ast.walk(fn)
                   if isinstance(n, ast.Call)
                   and getattr(n.func, "id", None) == "start"]
    assert not start_calls, \
        ("start_from_scan 里又出现了 start() 调用 —— "
         "多订阅必须由**一个**任务顺序跑完；循环调 start() 会被 JOB 单例"
         "挡成「只有第一个能跑」")
    calls = [n for n in ast.walk(fn)
             if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "start_many"]
    assert len(calls) == 1, \
        "start_many 应当被调用**恰好一次**（一次带上全部订阅），实得 %d 次" % len(calls)


def test_E2_报告不许把已启动的说成跳过(api, monkeypatch):
    """⚠⚠ 回归守卫：`started` 为空但明明起了任务 = **谎报**。

    原实现里 `start()` 刚起线程就返回 `JOB.payload()`，
    那时 `status` 正是 `"running"` ⇒ 被 `start_from_scan` 当成
    「已有拉取任务在跑，本次跳过」——
    实测报出 `started=[]` + 三条 skipped，而事实是起了 1 个。
    「已启动」与「被挡住」是**两件事**，不许混成同一句话。
    """
    import app.backend.daily_papers as dp
    subs = [{"name": "a", "enabled": True}, {"name": "b", "enabled": True}]
    monkeypatch.setattr(dp, "load_subscriptions", lambda: subs, raising=False)
    monkeypatch.setattr(
        api, "start_many",
        lambda subscriptions, **kw: {"status": "started",
                                    "started": [s["name"] for s in subscriptions],
                                    "skipped": []}, raising=False)
    out = api.start_from_scan({"papers": [{"id": "arxiv:2601.1"}]})
    assert out["status"] == "ok", out
    assert out.get("started") == ["a", "b"], \
        "起了任务却报 started=%r" % (out.get("started"),)
    assert not out.get("skipped"), \
        "起了任务却报 skipped=%r —— 「已启动」与「被挡住」不许混" % (out.get("skipped"),)


def test_E3_后台任务必须把每个订阅都跑一遍(api, monkeypatch):
    """⚠⚠⚴ **行为**守卫：E1 只查接线，这里查**真的逐个跑**。

    与 E1 的关系正是本项目反复强调的那条：
    「断言函数被调用了」≠「活干成了」。
    E1 能挡住「又去循环调 start()」，但挡不住
    「`start_many` 把订阅收了，转手只跑 `subscriptions[0]`」——
    那种实现照样全绿，而另两个方向照样饿死。

    ⇒ 这里让 `_run` 真跑一遍（`run_pull` 换成计数器桩），数它调了几次。
    """
    ran = []

    def fake_run_pull(conn, subscription, **kw):
        ran.append(subscription.get("name"))
        return {"ok": True, "ingest": {"papers": 3},
                "fulltext": {"attempted": 2}, "errors": []}

    import db.arxiv_pull as ap_mod
    import db as db_mod
    monkeypatch.setattr(ap_mod, "run_pull", fake_run_pull, raising=False)

    class _FakeConn:
        def close(self):
            pass

    monkeypatch.setattr(db_mod, "connect", lambda p: _FakeConn(), raising=False)

    names = ["s1", "s2", "s3"]
    api._run([{"name": n} for n in names], fulltext_limit=None,
             embed=False, db_path=":memory:", seen=None)

    assert ran == names, (
        "三个订阅只跑了 %r —— 期望 %r"
        "（只跑第一个 = 其余方向永久饿死，与 `queries_from_library` 那个同族）"
        % (ran, names))
    # ⚠ 顺带钉住「结果是累加不是覆盖」：多个订阅的入库数必须合起来。
    p = api.JOB.payload()
    assert p["ingested"] == 9, "三个订阅各入库 3 篇，应为 9，实得 %r" % p["ingested"]
    assert p["done"] == 6, "三个订阅各尝试 2 篇全文，应为 6，实得 %r" % p["done"]
    assert p["status"] == "done", p["status"]


def test_E4_真实的start_many不许谎报已启动(api, monkeypatch):
    """⚠⚠⚴ 守卫缺口（变异台 M4 逼出来的）。

    E2 与 `test_one_subscription_failure…` 都 **monkeypatch 掉 `start_many`
    本身** ⇒ 它们**测不到** `start_many` 自己的返回值里
    `started` 有没有被谎报。
    ⇒ 「把真函数替换成桩」的判据，只证明了**接线**，没证明**被接的那个**。

    ⇒ 这里用**真的** `start_many`，只把 `_run` 换成不落库的桩。
    """
    import threading as _th
    got = {}

    def _call():
        try:
            got["out"] = api.start_many([{"name": "a"}, {"name": "b"},
                                         {"name": "c"}])
        except Exception as e:                       # noqa: BLE001
            got["err"] = "%s: %s" % (type(e).__name__, e)

    monkeypatch.setattr(api, "_run", lambda *a, **k: None, raising=False)
    # ⚠⚠ 同 E5：**一次性** `JOB`，且调用必须放进**带超时的线程**。
    # ⚠ 变异台 M6（把 `JOB.reset()` 放回锁里）会让 `start_many` **真死锁**；
    #   而 E4 排在 E5 **之前** —— 若它在主线程上直调，死锁会挂住整场 pytest
    #   ⇒ 台子看到的是「0 条红」而不是「E5 红」。
    # ⇒ 「谁先死谁遭殃」⇒ 每条会调 `start_many` 的判据都得自带超时护栏。
    monkeypatch.setattr(api, "JOB", api._PullState(), raising=False)

    t = _th.Thread(target=_call, daemon=True)
    t.start()
    t.join(timeout=5)
    assert not t.is_alive(), \
        "start_many 5 秒没返回（死锁？）—— 见 E5 的锁不可重入说明"
    assert "err" not in got, got["err"]
    out = got["out"]
    assert out["status"] == "started", out
    assert out["started"] == ["a", "b", "c"], \
        ("真实 start_many 谎报 started=%r —— "
         "「起了哪些」必须如实列出，否则界面上看不出谁没轮到" % (out.get("started"),))
    assert out.get("skipped") == [], \
        "全起了却报 skipped=%r" % (out.get("skipped"),)


def test_E5_reset必须在锁外面调(api, monkeypatch):
    """⚠⚠⚴ 防**死锁**：`_PullState.reset()` 自己 `with self.lock:`，
    而 `threading.Lock` **不可重入** ⇒ 在 `with JOB.lock:` 里调它会**当场挂死**。

    ⚠ 我第一版就是把 `JOB.reset()` 挪进锁里的，症状是
    **进程安静地不返回、零报错**（第一次探针直接跑到 300s 超时）。
    ⚠ 这类 bug 判据抓不到（死锁时测试也一起挂着），
    所以这里用**带超时的线程**做探针：调不回来就判红。

    ⚠⚠⚴⚠ 但第一版这里直接用**模块级 `JOB`** 做探针，结果是：
    一旦真的死锁，那把锁就被探针线程**永久持有** ⇒
    同一次 pytest 里**后面每一条碰到 `JOB` 的判据全都跟着挂死**
    ⇒ 变异台 M6 看到的是「0 条红」，而不是「E5 红」。
    ⚠ **守卫自己把报告渠道搞坏了** —— 它确实抓到了死锁，
      却让「抓到了」这件事**无法被看见**。
    ⇒ 这里改用**一次性的 `_PullState`**：死锁只污染那个临时实例。
    """
    import threading as _th
    res = {}

    # ⚠ 用一次性实例，不碰模块级 JOB（理由见上面）
    monkeypatch.setattr(api, "JOB", api._PullState(), raising=False)

    def probe():
        try:
            res["out"] = api.start_many([{"name": "x"}], db_path=":memory:")
        except Exception as e:                       # noqa: BLE001
            res["err"] = "%s: %s" % (type(e).__name__, e)

    monkeypatch.setattr(api, "_run", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(api, "_papers_db", lambda: ":memory:", raising=False)

    t = _th.Thread(target=probe, daemon=True)
    t.start()
    t.join(timeout=5)
    assert not t.is_alive(), \
        ("start_many 5 秒没返回 —— 极可能是在 `with JOB.lock:` 里调了 "
         "JOB.reset()（threading.Lock 不可重入 ⇒ 死锁）")
    assert "err" not in res, res["err"]
