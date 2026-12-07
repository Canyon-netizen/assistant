"""守卫：「每天自动扫论文 + 分析」必须真的做，且三处不许说谎。

## 起因（2026-10-06 用户直接问出来的）

用户问「我让你每天自动扫论文分析你做了吗」。查出来的答案是**没做**，
而且界面上有个比「没做」更糟的东西：

    `_ensure_state()` 预置 5 条硬编码 demo 论文 + 写死的订阅
    `("default", ["retrieval","rag"], ["Lewis"])`
    经 `/api/proactive/paper-alerts` 以 `status: ok` 返回

⇒ 用户在界面上看到「命中 2 条订阅关键词」和两篇看起来很真的论文，
**而他从来没有订阅过任何东西**。

假数据比没有数据更糟：它让用户以为「系统在帮我盯着」，
于是他不会去订自己真正关心的方向。

## 零件其实早就有了，只没被接上（实测）

`skills/research/arxiv_daily.py` 真能跑：`add` 落盘订阅、`digest` 真查 arXiv、
按 seen 去重、再跑一次 `fetched_count=0`。
所以缺的不是零件，是**每天调它的那一下**和**分析那一层**。

## 本文件钉的五件事

1. **没有订阅就是没有订阅** —— 不造默认订阅、不拿关键词猜一个
2. **扫不到就说扫不到**，带上 arXiv 给的真实原因，不返回空列表冒充
3. **分析层降级要显式** —— 论文是真的，`analysis: null` + `analysis_status`
   也要说出来。说「分析了」才是假的。
4. **端点不许回落到假数据** —— 读不到就报 error，不许回填 demo 论文
5. **调度器真的每天调那一下** —— 而且推过的论文不重播

⚠ 第 5 条里那个「不重播」是本轮**我自己写出来又自己抓住的 bug**：
真实扫描每天一次、广播循环 60 秒一轮，队列不清空就是一天 1440 遍重播。
"""
import ast
import inspect
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ────────────────────────── 被测模块 ──────────────────────────

def _mod(name: str):
    import importlib
    return importlib.import_module(name)


@pytest.fixture()
def dp():
    m = _mod("app.backend.daily_papers")
    return m


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """把落盘位置指到临时目录 —— 不许碰真数据目录。"""
    m = _mod("app.backend.daily_papers")
    monkeypatch.setattr(m, "store_path", lambda: tmp_path / "daily_papers.json")
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(tmp_path / "arxiv_daily.json"))
    return tmp_path


@pytest.fixture()
def fake_arxiv(monkeypatch):
    """把 `skills.research.arxiv_daily.run` 换成可控假件。

    ⚠ **为什么是 `monkeypatch.setattr(ad, "run", ...)` 而不是
      `monkeypatch.setitem(sys.modules, "skills.research.arxiv_daily", fake)`** ——
      两种写法我都试过，前者稳定、后者会**单跑绿、全跑红**：

      `sys.modules` 那条路上，`scan_once` 内部的
      `import skills.research.arxiv_daily as ad` 拿的是**缓存里的那一项**。
      第一条用例把真模块换成假件、teardown 时「还原」——
      但还原的到底是真件还是上一个假件，取决于执行顺序；
      一旦顺序不利，后一条用例拿到的就是**上一个用例的残留**。
      症状是「每条单跑都过、一起跑有红」，极易误判成产品 bug
      （我在这上面绕了三轮，怀疑过产品、怀疑过夹具、最后才发现是夹具）。

      直接改真模块的属性不碰 `sys.modules`，撤销交给 pytest，
      没有「还原成谁」这个问题。
    """
    import importlib
    ad = importlib.import_module("skills.research.arxiv_daily")
    holder = {"ad": ad, "calls": []}

    def _set_run(fn):
        def _wrapped(**kwargs):
            holder["calls"].append(kwargs)
            return fn(**kwargs)
        monkeypatch.setattr(ad, "run", staticmethod(_wrapped))

    holder["set_run"] = _set_run
    yield holder


# ============================================================
# 1. 没有订阅就是没有订阅
# ============================================================

def test_a_没有订阅时返回_no_subscription_而不是空列表(dp):
    """⚠ 钉的是**性质**不是实现：状态必须自报「没有订阅」。

    负控意义：返回 `papers: []` + `status: ok` 就能过「不返回假论文」那条，
    但界面会把「你没订阅」显示成「今天没新论文」——
    而这两件事要用户做的动作完全相反（去订阅 vs 等）。
    """
    r = dp.scan_once(config_path="/nonexistent/never.json")
    assert r["status"] == "no_subscription"
    assert r["papers"] == []
    # 必须告诉用户**怎么做**，而不是只说「没有」
    assert r.get("how_to"), "没有订阅时必须给出怎么订阅"
    assert "arxiv_daily" in r["how_to"]


def test_a_没有订阅时绝不凭空造订阅(dp, monkeypatch):
    """即使 arxiv_daily 读不出来，也**不许**造一个默认订阅。"""
    monkeypatch.setattr(dp, "load_subscriptions", lambda *a, **k: [])
    r = dp.scan_once()
    assert r["status"] == "no_subscription"
    assert r.get("subs") == [], "凭空造了一份订阅"


def test_a_负控_有订阅时不该报_no_subscription(dp, monkeypatch, fake_arxiv):
    """正负控成对：状态判据不能对所有输入都返回 `no_subscription`。

    ⚠ 这里也用 `fake_arxiv` 夹具：早先版本自己 `monkeypatch.setitem(sys.modules, ...)`，
      与夹具的 setitem/teardown 交错，**单跑绿、全跑红**（症状最像产品 bug）。
    """
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "dpr", "keywords": "dense retrieval",
                                          "categories": ["cs.IR"], "max_results": 2}])
    # 让 digest 抛错 —— 我们只关心 status **不是** no_subscription
    fake_arxiv["set_run"](lambda **k: (_ for _ in ()).throw(RuntimeError("网络")))
    r = dp.scan_once(force=True)
    assert r["status"] == "error"
    assert len(r["subs"]) == 1, "有订阅时 subs 必须如实报出来"


# ============================================================
# 2. 扫不到就说扫不到
# ============================================================

def test_a_订阅扫描失败时状态是_error_带真实原因(dp, monkeypatch, fake_arxiv):
    """失败不能塌成「今天没有新论文」，且必须带真实原因。"""
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "dpr", "keywords": "x",
                                          "categories": [], "max_results": 5}])
    fake_arxiv["set_run"](
        lambda **k: (_ for _ in ()).throw(RuntimeError("arXiv 503")))

    r = dp.scan_once(force=True)
    assert r["status"] == "error"
    assert "503" in r["reason"], f"真实原因被吞了：{r['reason']!r}"


def test_a_今天真没新论文时状态是_no_new_且明说(dp, monkeypatch, fake_arxiv):
    """⚠ 这一条最容易混：`no_new` 和 `error` 在界面上必须不同。"""
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "dpr", "keywords": "x",
                                          "categories": [], "max_results": 5}])
    fake_arxiv["set_run"](lambda **k: {"new_count": 0, "fetched_count": 30,
                                        "markdown": "# 今日更新\n\n没有新论文。"})

    r = dp.scan_once(force=True)
    assert r["status"] == "no_new"
    assert "没有新论文" in r["reason"]


def test_a_负控_有论文时状态是_ok_不是_no_new(dp, monkeypatch, fake_arxiv):
    md = ("# 今日更新\n\n## [A Real Paper](https://arxiv.org/abs/2510.00001)\n"
          "- Authors: Zhou, Li\n- Categories: cs.IR\n- Abstract: 摘要内容\n")
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "dpr", "keywords": "x",
                                          "categories": [], "max_results": 5}])
    fake_arxiv["set_run"](lambda **k: {"new_count": 1, "fetched_count": 30,
                                        "markdown": md})

    r = dp.scan_once(force=True, llm_client=None)
    assert r["status"] == "ok"
    assert len(r["papers"]) == 1
    assert r["papers"][0]["title"] == "A Real Paper"
    assert r["papers"][0]["id"] == "arxiv:2510.00001"


# ============================================================
# 3. 分析层降级要显式
# ============================================================

def test_a_没有LLM时论文仍是真的_但分析标降级(dp):
    """论文真的与分析层降级**是两件事**，不许因为没模型就把论文也丢掉。"""
    papers = [{"title": "T", "summary": "s"}]
    out = dp._analyze(papers, "kw", None)
    assert out["analysis_status"] == "degraded"
    assert out["notes"] == {}
    assert out.get("reason"), "降级必须带原因"


def test_a_模型抛异常时降级_不冒泡(dp):
    class Boom:
        def chat(self, **kw):
            raise RuntimeError("模型炸了")
    out = dp._analyze([{"title": "T"}], "kw", Boom())
    assert out["analysis_status"] == "degraded"
    assert "模型炸了" in out["reason"]


def test_a_模型返回垃圾时不谎称已分析(dp):
    """模型回了但解析不出来 ⇒ degraded，不是 ok。"""
    class Junk:
        def chat(self, **kw):
            return "抱歉，我是搜索助手，无法完成。"
    out = dp._analyze([{"title": "T"}], "kw", Junk())
    assert out["analysis_status"] == "degraded"
    assert out["notes"] == {}


def test_a_分析成功时按标题对回论文(dp):
    class Good:
        def chat(self, **kw):
            return json.dumps([
                {"title": "A", "note": "做了X", "relevance": "高度相关", "why": "命中方向"},
                {"title": "B", "note": "做了Y", "relevance": "基本无关", "why": "偏题"},
            ], ensure_ascii=False)
    papers = [{"title": "A"}, {"title": "B"}]
    out = dp._analyze(papers, "kw", Good())
    assert out["analysis_status"] == "ok"
    assert out["notes"]["A"]["relevance"] == "高度相关"
    assert out["notes"]["B"]["relevance"] == "基本无关"


def test_a_负控_模型打乱顺序时按标题对而不是按下标(dp):
    """⚠ 钉的是「按标题对」这个性质。

    若按下标对，模型把 B 写在前面就会把 B 的话安到 A 头上 ——
    那比不给分析更糟（用户会照着错的结论读论文）。
    """
    class Reordered:
        def chat(self, **kw):
            return json.dumps([
                {"title": "B", "note": "B的话", "relevance": "基本无关"},
                {"title": "A", "note": "A的话", "relevance": "高度相关"},
            ], ensure_ascii=False)
    out = dp._analyze([{"title": "A"}, {"title": "B"}], "kw", Reordered())
    assert out["notes"]["A"]["note"] == "A的话"
    assert out["notes"]["B"]["note"] == "B的话"


def test_a_模型编造的标题不被采信(dp):
    class Halluc:
        def chat(self, **kw):
            return json.dumps([{"title": "不存在的论文", "note": "x",
                                "relevance": "高度相关"}], ensure_ascii=False)
    out = dp._analyze([{"title": "A"}], "kw", Halluc())
    assert out["analysis_status"] == "degraded", "一条都对不上却报 ok"
    assert out["notes"] == {}


# ============================================================
# 4. 端点不许回落到假数据
# ============================================================

def test_a_端点源码里不再有假论文(dp):
    stubs = (ROOT / "app/backend/proactive_api.py").read_text(encoding="utf-8")
    tree = ast.parse(stubs)

    # 找 paper_feed 的赋值：它必须恒为空列表，不能来自任何写死的候选表
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "feed":
                    v = node.value
                    # `feed: List[...] = []` 是对的；
                    # 任何 append/extend/来自列表字面量的都不是
                    if isinstance(v, (ast.List, ast.Call)) and \
                            isinstance(v, ast.List) and v.elts:
                        offenders.append(ast.dump(node))
    assert not offenders, f"feed 又被塞了东西：{offenders}"


def test_paper_alerts端点不再调_fallback_papers():
    stubs = (ROOT / "app/backend/proactive_api.py").read_text(encoding="utf-8")
    tree = ast.parse(stubs)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "get_paper_alerts":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    fn = sub.func
                    name = getattr(fn, "attr", None) or getattr(fn, "id", None)
                    if name == "_fallback_papers":
                        bad.append(ast.dump(sub))
    assert not bad, "端点又回落到假数据了"


def test_alerts_payload_永远不含编造的论文(dp):
    """空 store 时 payload 的 alerts 必须是空列表，且自报没扫过。"""
    p = dp.alerts_payload()
    assert p["alerts"] == []
    assert p["status"] == "never_scanned"
    assert p.get("reason")


def test_alerts_payload_状态映射(dp):
    """⚠ `no_new` 与 `ok` 都映射到顶层 `ok`，但**必须带 reason** ——
    否则界面只能显示「暂无匹配的新论文」，而那正是本轮要治的病。"""
    dp._persist({"status": "no_new", "reason": "今天没有新论文",
                 "date": "2026-10-06", "papers": [], "subs": []})
    p = dp.alerts_payload()
    assert p["status"] == "ok"
    assert "没有新论文" in p["reason"]
    assert p["date"] == "2026-10-06"


def test_alerts_payload_错误时是_error_不是_ok(dp):
    dp._persist({"status": "error", "reason": "arXiv 503",
                 "date": "2026-10-06", "papers": []})
    p = dp.alerts_payload()
    assert p["status"] == "error"
    assert "503" in p["reason"]


def test_alerts_payload_带出分析状态(dp):
    dp._persist({"status": "ok", "papers": [{"id": "x", "title": "T", "analysis": None}],
                 "analysis_status": "degraded", "reason": "没有 LLM 客户端",
                 "date": "2026-10-06"})
    p = dp.alerts_payload()
    assert p["analysis_status"] == "degraded"
    assert p["alerts"][0]["analysis"] is None


# ============================================================
# 5. 调度器真的每天调那一下，且不重播
# ============================================================

def test_a_调度器主循环真的调用了每日扫描():
    import app.backend.proactive_scheduler as m
    src = inspect.getsource(m.run_c8_scheduler)
    assert "_maybe_run_daily_papers" in src, "主循环没调每日扫描 —— 这就是「没做」"


def test_a_每日扫描一天只跑一次():
    """⚠ 不是每 60 秒一次。60 秒一次会把 arxiv_daily 的 seen 去重吃光，
    于是**永远**得到 0 篇 —— 那正是「扫了但界面说没新论文」的成因之一。"""
    import app.backend.proactive_scheduler as m
    src = inspect.getsource(m._maybe_run_daily_papers)
    assert "_last_daily_scan_date" in src


def test_a_每日扫描不阻塞事件循环():
    """同步的网络请求必须放线程，否则每 60 秒卡死一次 event loop。"""
    import app.backend.proactive_scheduler as m
    src = inspect.getsource(m._maybe_run_daily_papers)
    assert "to_thread" in src
    assert "wait_for" in src, "没有超时预算，一个卡住的 arXiv 会吊住调度器"


def test_a_每日扫描失败不影响其它主动能力():
    """⚠ 钉的是「扫描自己吞异常」——
    论文源挂了就让闲置提醒和任务提醒一起停，是不可接受的耦合。"""
    import app.backend.proactive_scheduler as m
    src = inspect.getsource(m._maybe_run_daily_papers)
    assert "except Exception" in src


def test_a_同一篇论文不会被重播():
    """⚠ 本轮我自己写出来又自己抓住的 bug：扫描一天一次、广播 60 秒一轮，
    队列不清空 = 一天 1440 遍重播。"""
    import app.backend.proactive_scheduler as m
    m.reset_c8_singletons()
    try:
        payload = {"papers": [{"id": "arxiv:1", "title": "A"},
                              {"id": "arxiv:2", "title": "B"}]}
        m._feed_paper_alert(payload)
        first = m._pop_announced_papers()
        assert len(first) == 2
        # 再来一次（模拟第二天 seen 没清干净的 arxiv_daily）
        m._feed_paper_alert(payload)
        second = m._pop_announced_papers()
        assert second == [], f"同一批论文被重复推送了：{second}"
    finally:
        m.reset_c8_singletons()


def test_a_没有稳定id的论文不被推送():
    """拿标题当去重 key 会把同一条当成两条推两次。"""
    import app.backend.proactive_scheduler as m
    m.reset_c8_singletons()
    try:
        m._feed_paper_alert({"papers": [
            {"title": "NoId"}, {"id": "ok", "title": "HasId"}]})
        out = m._pop_announced_papers()
        assert len(out) == 1 and out[0]["id"] == "ok"
    finally:
        m.reset_c8_singletons()


def test_a_重置会清掉去重集合():
    """⚠ 残留会让后一条判据的论文被当成「已推过」而静默消失 ——
    判据之间互相污染时，全绿也是假的。"""
    import app.backend.proactive_scheduler as m
    m._announced_ids.add("x")
    m.reset_c8_singletons()
    assert m._announced_ids == set()
    assert m._scanned_papers == []
    assert m._last_daily_scan_date is None


def test_a_推送载荷在分析降级时明说():
    import app.backend.proactive_scheduler as m
    msg = m._build_scanned_paper_message(
        {"id": "a", "title": "T", "sub": "dpr", "analysis": None})
    assert "未做模型分析" in msg["body"]
    assert msg["source"] == "arxiv_daily"


def test_a_推送载荷带分析结论():
    import app.backend.proactive_scheduler as m
    msg = m._build_scanned_paper_message(
        {"id": "a", "title": "T",
         "analysis": {"note": "做了X", "relevance": "高度相关"}})
    assert "高度相关" in msg["body"] and "做了X" in msg["body"]


def test_a_负控_有结论时不该出现降级文案():
    import app.backend.proactive_scheduler as m
    msg = m._build_scanned_paper_message(
        {"id": "a", "title": "T",
         "analysis": {"note": "做了X", "relevance": "高度相关"}})
    assert "未做模型分析" not in msg["body"]


# ============================================================
# 6. 降级矩阵：三层都要能单独降级而不互相伪装
# ============================================================

def test_arxiv层降级时论文层仍然自报_no_subscription(dp, monkeypatch):
    """订阅读不出来 → 报 no_subscription，而不是空列表。"""
    monkeypatch.setattr(dp, "load_subscriptions", lambda *a, **k: [])
    r = dp.scan_once()
    assert r["status"] == "no_subscription"
    assert r["analysis_status"] == "not_run"


def test_a_分析层降级不影响论文层状态(dp, monkeypatch, fake_arxiv):
    """⚠ 关键：`analysis_status == 'degraded'` 时 `status` 仍应是 `ok`。
    混起来的话，用户会以为「论文也没扫到」，而其实论文就在那儿。"""
    md = ("## [A Real Paper](https://arxiv.org/abs/2510.00001)\n"
          "- Authors: Zhou\n- Categories: cs.IR\n- Abstract: s\n")
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "dpr", "keywords": "x",
                                          "categories": [], "max_results": 5}])
    fake_arxiv["set_run"](lambda **k: {"new_count": 1, "fetched_count": 1,
                                       "markdown": md})

    r = dp.scan_once(force=True, llm_client=None)   # 故意不给模型
    assert r["status"] == "ok"
    assert len(r["papers"]) == 1
    assert r["analysis_status"] == "degraded"
    assert r["papers"][0]["analysis"] is None


# ============================================================
# 7. 落盘失败不许被说成「没扫到」
# ============================================================

def test_alerts_payload_订阅必须带关键词(dp, monkeypatch, fake_arxiv):
    """⚠ 钉住「订阅信息够界面显示」这个性质。

    起因（2026-10-06 真端到端实测抓到）：`per_sub` 原本只有
    `{name, new_count, status, fetched}`，**没有 keywords** ——
    前端 `_subLine` 于是渲染成只剩一个光秃秃的订阅名，
    用户在界面上看不到自己到底订了哪些关键词，
    也就没法确认系统替他在盯什么方向。
    """
    md = ("## [A Real Paper](https://arxiv.org/abs/2510.00001)\n"
          "- Authors: Zhou\n- Categories: cs.IR\n- Abstract: s\n")
    monkeypatch.setattr(dp, "load_subscriptions",
                        lambda *a, **k: [{"name": "dpr",
                                          "keywords": "dense retrieval",
                                          "categories": ["cs.IR"],
                                          "max_results": 5}])
    fake_arxiv["set_run"](lambda **k: {"new_count": 1, "fetched_count": 1,
                                       "markdown": md})

    dp.scan_once(force=True, llm_client=None)
    p = dp.alerts_payload()
    assert len(p["subscriptions"]) == 1
    s = p["subscriptions"][0]
    assert s["name"] == "dpr"
    assert s["keywords"] == "dense retrieval", f"订阅关键词丢了：{s!r}"
    assert s["categories"] == ["cs.IR"]


def test_a_落盘失败时结果仍在内存里_并带persist_error(dp, monkeypatch):
    def boom():
        raise OSError("磁盘满")
    monkeypatch.setattr(dp, "store_path", boom)
    r = dp._persist({"status": "ok", "papers": [{"id": "a"}]})
    assert r["status"] == "ok"
    assert "persist_error" in r
    assert "磁盘满" in r["persist_error"]


def test_a_读结果时文件损坏须报错_不能冒充没扫过(dp):
    p = dp.store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{ 不是 json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        dp.load_result()


def test_a_负控_文件正常时能读出来(dp):
    p = dp.store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"status": "ok", "papers": []}), encoding="utf-8")
    assert dp.load_result()["status"] == "ok"


# ============================================================
# 8. ★ 调度器那条路径必须**真调**（2026-10-06 真机起服务时抓到）
# ============================================================

def test_a_真调_调度器扫描后不会抛_TypeError(monkeypatch):
    """⚠⚠ 本轮真机起服务时从日志里抓到的真 bug：

        TypeError: _feed_paper_alert() takes 2 positional arguments but 3 were given

    成因：收尾时漏删一行旧调用 `_feed_paper_alert(daily_papers, result, logger)`。
    **为什么判据没抓住**：前面所有用例都是**直接调** `_feed_paper_alert(...)`，
    从没让 `_maybe_run_daily_papers()` 真跑一遍 ——
    「被调函数本身是对的」与「调用方传对了参数」是两件事。
    ⇒ 症状：扫描结果已落盘、端点读得到、界面一切正常，
      **只有日志里有一行红**。本项目最该消灭的那类失效。

    本条让调度器**真跑一次**，断言不抛异常**且**队列真的进了论文。

    ⚠⚠ 替换依赖必须打在**包属性**上，不能只改 `sys.modules`：
      `_maybe_run_daily_papers` 里写的是
      `from app.backend import daily_papers` ——
      那读的是包 `app.backend` 的**属性**，而 `sys.modules[...]` 只改模块缓存。
      两者各改一半时，import 拿到的仍是**真模块** ⇒
      `scan_once` 真连网、或 `build_llm_client` 真读配置，
      结果既慢又不确定。
      （第一版就栽在这：单跑「绿」是因为真模块恰好没副作用，
       而在 pytest 里真模块**已被别的用例导入过** ⇒ 立刻露馅。）
    """
    import asyncio
    import app.backend as backend_pkg
    import app.backend.proactive_scheduler as m

    md = {"status":"ok", "analysis_status":"degraded", "papers": [{"id": "arxiv:9", "title": "T", "analysis": None}]}

    class FakeDaily:
        load_result = staticmethod(lambda: {})
        @staticmethod
        def scan_once(force=False, config_path=None, llm_client=None, **control):
            return md

    fake_chat = type("M", (), {"build_llm_client": staticmethod(
        lambda: (None, "沙箱里没有可用客户端"))})

    m.reset_c8_singletons()
    monkeypatch.setattr(backend_pkg, "daily_papers", FakeDaily)
    monkeypatch.setattr(backend_pkg, "chat", fake_chat)
    try:
        asyncio.run(m._maybe_run_daily_papers())
        _join_scan_worker()
        # 不抛还不够：得真把论文送进队列，否则「静默不入队」也过
        got = m._pop_announced_papers()
        assert len(got) == 1 and got[0]["id"] == "arxiv:9", \
            f"调度器跑完了但队列是空的：{got!r}"
    finally:
        m.reset_c8_singletons()


def test_a_调度器调用参数与函数签名一致():
    """⚠ 静态侧的第二道：调用点传的实参个数必须等于形参个数。

    上一条能抓住「多传一个」，但如果哪天有人把签名改成必填三参、
    忘了改调用点，这条会先于运行时报警。
    """
    import ast
    import inspect
    import app.backend.proactive_scheduler as m
    from app.backend import paper_scans
    tree = ast.parse(inspect.getsource(m) + "\n" + inspect.getsource(paper_scans))
    sig = inspect.signature(m._feed_paper_alert)
    n_params = len(sig.parameters)
    found = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and \
                getattr(node.func, "id", None) == "_feed_paper_alert":
            found += 1
            n_args = len(node.args)
            assert n_args == n_params, (
                f"调用点传了 {n_args} 个实参，签名只收 {n_params} 个"
                f"（{sig}）")
    assert found, "调用点已经迁移时不能让静态判据恒绿"


def test_a_真调_同一天不会扫第二次(monkeypatch):
    """⚠ 一天只跑一次，**真跑两次**验。

    「每 60 秒重扫一次」的后果很隐蔽：`arxiv_daily` 的 seen 去重会把新论文
    吃光，于是界面**永远**显示「今天没有新论文」——
    而扫描日志里每次都成功，没有任何一行红。
    ⇒ 源码级断言（`if _last_daily_scan_date == today` 在不在）不够：
       必须真跑两次、看扫描器被调了几次。
    """
    import asyncio
    import app.backend as backend_pkg
    import app.backend.proactive_scheduler as m

    calls = {"n": 0}

    class CountingDaily:
        load_result = staticmethod(lambda: {})
        @staticmethod
        def scan_once(force=False, config_path=None, llm_client=None, **control):
            calls["n"] += 1
            return {"status":"ok", "papers": [{"id": f"arxiv:{calls['n']}", "title": "T"}]}

    fake_chat = type("M", (), {"build_llm_client": staticmethod(
        lambda: (None, "无客户端"))})

    m.reset_c8_singletons()
    monkeypatch.setattr(backend_pkg, "daily_papers", CountingDaily)
    monkeypatch.setattr(backend_pkg, "chat", fake_chat)
    try:
        async def _twice():
            await m._maybe_run_daily_papers()
            await m._maybe_run_daily_papers()
        asyncio.run(_twice())
        _join_scan_worker()
        assert calls["n"] == 1, \
            f"同一天扫了 {calls['n']} 次（应为 1）—— 每 60 秒重扫会把新论文去重吃光"
    finally:
        m.reset_c8_singletons()


def test_a_真调_扫描抛异常不冒泡_且不挡住其它主动能力(monkeypatch):
    """⚠ 扫描失败**不许**影响闲置提醒与任务提醒。

    这条原来只有源码级断言（`except Exception` 在不在），
    而变异台把那句改成 `raise` 之后判据照样绿 ——
    ⇒ 补一条真跑的：让 `scan_once` 抛，然后断言 `_maybe_run_daily_papers`
    自己把异常吃掉（不向外冒泡）。
    """
    import asyncio
    import app.backend as backend_pkg
    import app.backend.proactive_scheduler as m

    class Boom:
        load_result = staticmethod(lambda: {})
        @staticmethod
        def scan_once(force=False, config_path=None, llm_client=None, **control):
            raise RuntimeError("arXiv 挂了")

    fake_chat = type("M", (), {"build_llm_client": staticmethod(
        lambda: (None, "无客户端"))})

    m.reset_c8_singletons()
    monkeypatch.setattr(backend_pkg, "daily_papers", Boom)
    monkeypatch.setattr(backend_pkg, "chat", fake_chat)
    try:
        # 关键：不抛就算过 —— 抛出去会让主循环的 try/except 把它记成
        # 「C8 scheduler error」，本轮闲置/任务检查就一起被跳过。
        asyncio.run(m._maybe_run_daily_papers())
        _join_scan_worker()
    finally:
        m.reset_c8_singletons()


def _join_scan_worker():
    # 2026-10-11：每日扫描改为后台受理；断言旧入队契约前等待实际线程终结。
    from app.backend.paper_scans import ScanService, _WORKERS
    worker = _WORKERS.get(ScanService().key)
    assert worker is not None, "受理没有创建扫描线程"
    worker.thread.join(2)
    assert not worker.thread.is_alive(), "快假件不能泄漏后台线程"
