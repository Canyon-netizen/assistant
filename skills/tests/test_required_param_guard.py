r"""必填参数守卫必须在 run() 里，不能只写在 _dispatch()（2026-10-01 A9 / A9b）。

缺陷（实测复现，修复前）：

    skills 有两条调用路径
      · chat / router  →  _dispatch(**kwargs)          （skills/research/citation_network.py:377）
      · 工作流引擎     →  registry.call() → run(**kwargs)（skills/registry.py:168-171）

    守卫只写在 _dispatch 上时，引擎路径完全看不到它：

    ┌─────────────────┬────────────────────────────────┬──────────────────┐
    │ skill / 参数    │ _dispatch                       │ run（引擎路径）   │
    ├─────────────────┼────────────────────────────────┼──────────────────┤
    │ citation_network│ {"error": "需要非空的 seeds…"}   │ {"graph": {       │
    │ seeds=[]        │          → failed               │   "nodes": [],    │
    │                 │                                │   "edges": []},   │
    │                 │                                │  "ok_count": 0,   │
    │                 │                                │  ...} → **ok**    │
    ├─────────────────┼────────────────────────────────┼──────────────────┤
    │ arxiv_search    │ {"error": "需要 query…"}        │ 真发一次请求 →    │
    │ query=""        │          → failed               │ HTTPError: HTTP   │
    │                 │                                │ Error 400: Bad    │
    │                 │                                │ Request → failed  │
    └─────────────────┴────────────────────────────────┴──────────────────┘

    ① citation_network：必填参数缺失被判**成功**（一张空图 + ok_count=0）。
       跑真引擎确认：`params: {seeds: []}` 的 workflow step status=ok、run.status=ok。
    ② arxiv_search：必填参数缺失**真的发一次网络请求**（`search_query=`），
       被 arXiv 用 400 拒掉。用户看到的是「400」，读不出是自己漏了 query。

修法：守卫下沉到 run()，_dispatch 退化成「白名单转发 + 异常兜底」。

本文件分四组，**接线组是重点**：
    TestRunLevelGuard        —— 直接打 run()（纯单元）
    TestWiringViaRegistry    —— 打 registry.call()，引擎真正的入口
    TestWiringViaEngine      —— 打真 run_workflow()，看 StepRun.status
    TestControls             —— 正常参数不受守卫影响（这组**抓不住回退**，
                                是对照组，故意留着防守卫写太宽）

跑法（必须按目录单跑，合跑会因 tests/test_skill_auto.py 的 mock 泄漏产生假红灯）：
    PYTHONDONTWRITEBYTECODE=1 python3 -m pytest skills/tests/ -q -p no:cacheprovider
"""
from __future__ import annotations

import sys
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import arxiv_search, citation_network  # noqa: E402
from skills.registry import SkillRegistry                   # noqa: E402
# 用真的引擎判定，不自己另写一套（与 test_citation_network.py 同约定）
from workflows.engine import _classify_result, run_workflow  # noqa: E402

SKILLS_DIR = ROOT / "skills"

# arXiv 空 search_query 的实测形态：urlopen 抛 HTTPError(400)。
# 不打真实外网（限流 + 不可复现），但抛的异常类型/状态码与实测一致。
def _arxiv_http_400(url, timeout=15):
    raise urllib.error.HTTPError(url, 400, "Bad Request", {}, None)


@pytest.fixture(scope="module")
def registry() -> SkillRegistry:
    return SkillRegistry.from_dir(SKILLS_DIR)


def _no_network(fn, *args, **kwargs):
    """跑 fn 并断言「一个网络请求都没发出去」。"""
    with patch("skills.research.arxiv_search._http_get",
               side_effect=AssertionError("空 query 也发了请求")) as m:
        r = fn(*args, **kwargs)
    assert not m.called, "请求已发出：%s" % m.call_args_list
    return r


# ═══════════════════════════════════════════════════════════════════════════
# 一、纯单元：run() 自身
# ═══════════════════════════════════════════════════════════════════════════


class TestRunLevelGuard:
    """直接打 run()：守卫必须在 run() 里，否则这一组全红。"""

    # ── citation_network ──

    def test_citation_空seeds判failed(self):
        r = citation_network.run(seeds=[], format="all")
        assert "error" in r, "必填 seeds 缺失却返回无 error 的结果：%r" % r
        assert "seeds" in r["error"], "报错要说清缺的是 seeds：%r" % r["error"]
        assert _classify_result(r)[0] == "failed", \
            "必填参数缺失应判 failed，却判成 %r" % (_classify_result(r),)

    def test_citation_空seeds不调build_network(self):
        """守卫要在发请求之前：build_network 一次都不该被调用。

        format="all" 是最狠的形态 —— 修前会额外产出 "mermaid": "graph LR\\n"，
        非空字符串会被引擎的 _has_substantive_output 当成实质产出。
        """
        with patch("skills.research.citation_network.build_network",
                   side_effect=AssertionError("空 seeds 也建图了")) as m:
            r = citation_network.run(seeds=[], format="all")
        assert not m.called, "空 seeds 也建图了：%r" % m.call_args_list
        assert "error" in r
        assert "mermaid" not in r and "dot" not in r, \
            "必填缺失时别导出图，空图的 'graph LR' 会被当成产出"
        assert _classify_result(r)[0] == "failed"

    # ⚠️ 刻意不含 [None]：_as_seeds 对列表元素做 str(s)，
    #   [None] → ["None"]（当成一个字面叫 "None" 的论文 ID 去查），
    #   不是"空 seeds"。那属于 _as_seeds 的输入规整口径，不在守卫范围内，
    #   已作为发现项上报（见交接报告），不在这里用断言钉死。
    @pytest.mark.parametrize("seeds", [None, "", "   ", [], [""], ["  "], " , , "],
                             ids=["None", "空串", "空白串", "空列表", "空元素", "空白元素",
                                  "全空逗号串"])
    def test_citation_空seeds的各种写法都判failed(self, seeds):
        """修前 run(seeds=None) 直接抛 TypeError: 'NoneType' object is not iterable
        —— 引擎路径下这会变成一句没人看得懂的错误。

        ⚠️ 必须把网络断掉：守卫一旦被抹掉，seeds="   " 会被逐字符当论文 ID
        去查 Semantic Scholar，既让结果依赖外网/限流，又让本该红的用例
        因为「请求碰巧失败 → 返回 error」而假绿。
        """
        with patch("skills.research.semantic_scholar.get_paper",
                   side_effect=AssertionError("空 seeds 也去查了 S2")) as mp:
            r = citation_network.run(seeds=seeds, format="all")
        assert not mp.called, "seeds=%r 也发了请求：%r" % (seeds, mp.call_args_list)
        assert _classify_result(r)[0] == "failed", \
            "seeds=%r 应判 failed，却返回 %r" % (seeds, r)

    def test_citation_run规整逗号分隔字符串(self):
        """seeds 原样传字符串时，build_network 会逐字符当论文 ID 去查。
        规整（_as_seeds）原先也只在 _dispatch 上，引擎路径同样看不到。"""
        with patch("skills.research.semantic_scholar.get_paper") as mp, \
             patch("skills.research.semantic_scholar.get_references", return_value={"data": []}):
            mp.side_effect = lambda pid: {"paperId": pid, "title": pid, "year": 2024}
            r = citation_network.run(seeds=" a , b ")
        assert [c.args[0] for c in mp.call_args_list] == ["a", "b"], \
            "逗号串没被规整，实际请求了 %r" % [c.args[0] for c in mp.call_args_list]
        assert r["ok_count"] == 2
        assert _classify_result(r)[0] == "ok"

    # ── arxiv_search ──

    def test_arxiv_空query判failed(self):
        r = _no_network(arxiv_search.run, query="")
        assert isinstance(r, dict), "失败态必须是 dict（历史两态契约），实际 %s" % type(r)
        assert "error" in r, "必填 query 缺失却返回无 error 的结果：%r" % r
        assert "query" in r["error"], "报错要说清缺的是 query：%r" % r["error"]
        assert _classify_result(r)[0] == "failed", \
            "必填参数缺失应判 failed，却判成 %r" % (_classify_result(r),)

    def test_arxiv_空query的报错不是400(self):
        """修前错误来自 arXiv：'HTTP Error 400: Bad Request' —— 用户读不出是自己漏了参。"""
        r = _no_network(arxiv_search.run, query="")
        assert "400" not in str(r), "报错仍是 arXiv 的 400，不是可读的缺参提示：%r" % r
        assert "Bad Request" not in str(r)

    @pytest.mark.parametrize("query", ["", "   ", "\n", None],
                             ids=["空串", "空白", "换行", "None"])
    def test_arxiv_空query的各种写法都判failed(self, query):
        r = _no_network(arxiv_search.run, query=query)
        assert _classify_result(r)[0] == "failed", \
            "query=%r 应判 failed，却返回 %r" % (query, r)

    def test_arxiv_空白query被规整后再搜(self):
        """'  transformer  ' → 发出去的检索式里没有首尾空白。

        ⚠ 2026-10-07 更正：原来断言 `search_query=transformer&`，
          钉的是「裸词原样发出」。而裸词正是无关论文的来源 ——
          arXiv 的 `search_query` 要 `字段:值`，`language model reasoning`
          裸发会回来「中微子磁矩」「引力波噪声」（真库试跑实测）。
          补前缀后本用例守的**本意**（空白被规整）依然成立，
          检索式变成 `all:transformer`。
        """
        seen = {}

        def capture(url, timeout=15):
            seen["url"] = url
            return (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>')

        with patch("skills.research.arxiv_search._http_get", side_effect=capture):
            r = arxiv_search.run(query="  transformer  ")
        assert isinstance(r, list), r
        from urllib.parse import parse_qs, urlparse
        sent = parse_qs(urlparse(seen["url"]).query)["search_query"][0]
        assert sent == sent.strip(), "首尾空白没被规整：%r" % sent
        assert sent == "all:transformer", sent


# ═══════════════════════════════════════════════════════════════════════════
# 二、接线：registry.call() —— 引擎真正的入口（skills/registry.py:168）
#
# 这两组是「只测新函数本身、抓不住接线」的反面教材对照：
# 上面的 TestRunLevelGuard 全绿也不能证明引擎侧修好了，
# 下面这两条走的是引擎实际调用的那一行代码。
# ═══════════════════════════════════════════════════════════════════════════


class TestWiringViaRegistry:
    def test_citation_registry_call_空seeds判failed(self, registry):
        with patch("skills.research.semantic_scholar.get_paper",
                   side_effect=AssertionError("发了请求")) as m:
            r = registry.call("citation_network", seeds=[], format="all")
        assert not m.called, "空 seeds 也去请求 Semantic Scholar 了"
        assert _classify_result(r)[0] == "failed", \
            "引擎路径（registry.call）应判 failed，却判成 %r" % (_classify_result(r),)

    def test_arxiv_registry_call_空query判failed且不发请求(self, registry):
        r = _no_network(registry.call, "arxiv_search", query="")
        assert _classify_result(r)[0] == "failed", \
            "引擎路径（registry.call）应判 failed，却判成 %r" % (_classify_result(r),)

    def test_arxiv_dispatch_缺query键给可读error(self):
        """参数**根本没传**（不是传空串）时，适配器不能只回一句 TypeError。

        run() 的签名里 query 是必填位置参数，registry.call 直连 run 时
        缺 key 会先撞签名（见 TestWiringViaEngine 里记录的残留缺口）；
        _dispatch 这条路多一步 setdefault，能给出可读的缺参提示。
        """
        r = _no_network(arxiv_search._dispatch, max_results=3)
        assert _classify_result(r)[0] == "failed", r
        assert "query" in r["error"], r
        assert "TypeError" not in r["error"], \
            "缺参被翻成 TypeError，用户读不出要补什么：%r" % r["error"]


# ═══════════════════════════════════════════════════════════════════════════
# 三、接线：真 run_workflow() —— 看 StepRun.status / run.status
# ═══════════════════════════════════════════════════════════════════════════


class TestWiringViaEngine:
    def _write(self, tmp_path, name, body):
        p = tmp_path / ("%s.yaml" % name)
        p.write_text(body, encoding="utf-8")
        return str(p)

    def test_引擎跑citation_空seeds判failed(self, tmp_path, registry):
        path = self._write(tmp_path, "wf_citation", (
            "name: wf-citation\n"
            "steps:\n"
            "  - id: net\n"
            "    skill: citation_network\n"
            "    params:\n"
            "      seeds: []\n"
            "      format: all\n"))
        with patch("skills.research.semantic_scholar.get_paper",
                   side_effect=AssertionError("发了请求")) as m:
            r = run_workflow(path, registry=registry, outputs_dir="")
        assert not m.called, "空 seeds 也去请求 Semantic Scholar 了"
        assert r.steps[0].status == "failed", \
            "修前实测：step status=ok、run.status=ok（必填缺失被当成成功）"
        assert r.status == "failed"
        assert "seeds" in (r.steps[0].error or ""), r.steps[0].error

    def test_引擎跑arxiv_空query判failed且报错可读(self, tmp_path, registry):
        path = self._write(tmp_path, "wf_arxiv", (
            "name: wf-arxiv\n"
            "steps:\n"
            "  - id: search\n"
            "    skill: arxiv_search\n"
            "    params:\n"
            '      query: ""\n'))
        with patch("skills.research.arxiv_search._http_get", side_effect=_arxiv_http_400) as m:
            r = run_workflow(path, registry=registry, outputs_dir="")
        assert not m.called, "空 query 也真发了一次请求：%r" % m.call_args_list
        assert r.steps[0].status == "failed"
        assert r.status == "failed"
        err = r.steps[0].error or ""
        assert "query" in err, err
        assert "400" not in err, \
            "修前实测 step error='HTTPError: HTTP Error 400: Bad Request' —— 用户读不出是自己漏了参"

    def test_引擎跑arxiv_正常query仍然ok(self, tmp_path, registry):
        """对照组：守卫不能宽到把正常检索也拦下来（见 TestControls 说明）。"""
        feed = (b'<?xml version="1.0"?>'
                b'<feed xmlns="http://www.w3.org/2005/Atom">'
                b'<entry><id>http://arxiv.org/abs/2401.00001</id>'
                b'<title>T</title><summary>s</summary>'
                b'<author><name>A</name></author>'
                b'<published>2024-01-01T00:00:00Z</published>'
                b'<link title="pdf" href="https://arxiv.org/pdf/2401.00001"/>'
                b'</entry></feed>')
        path = self._write(tmp_path, "wf_arxiv_ok", (
            "name: wf-arxiv-ok\n"
            "steps:\n"
            "  - id: search\n"
            "    skill: arxiv_search\n"
            "    params:\n"
            '      query: "transformer"\n'
            "      max_results: 1\n"))
        with patch("skills.research.arxiv_search._http_get", return_value=feed) as m:
            r = run_workflow(path, registry=registry, outputs_dir="")
        assert m.called, "正常 query 根本没发请求"
        assert r.steps[0].status == "ok", r.steps[0].status
        assert r.status == "ok"

    # ── 残留缺口（记录用，抓不住本次回退）────────────────────────────
    #
    # 必填参数**键都不给**（params 里压根没写 query / seeds）时，
    # registry.call(name, **kwargs) 直连 run(**kwargs)，先撞 Python 签名：
    #   TypeError: run() missing 1 required positional argument: 'query'
    # 引擎照样判 failed（不是假绿灯），但错误信息是 TypeError 而不是缺参提示。
    # 守卫只能拦「传了空值」，拦不住「没传」——后者要改 run() 的签名
    # （给默认值），不在本次 A9/A9b 的最小改动范围内，故只记录不动。
    # ⚠️ 这两条在修复前后都是绿的，**不计入回归防护**。

    def test_引擎跑arxiv_完全没给query键判failed(self, tmp_path, registry):
        path = self._write(tmp_path, "wf_arxiv_nokey", (
            "name: wf-arxiv-nokey\n"
            "steps:\n"
            "  - id: search\n"
            "    skill: arxiv_search\n"
            "    params:\n"
            "      max_results: 1\n"))
        r = run_workflow(path, registry=registry, outputs_dir="")
        assert r.steps[0].status == "failed", r.steps[0].status
        assert "query" in (r.steps[0].error or ""), r.steps[0].error

    def test_引擎跑citation_完全没给seeds键判failed(self, tmp_path, registry):
        path = self._write(tmp_path, "wf_citation_nokey", (
            "name: wf-citation-nokey\n"
            "steps:\n"
            "  - id: net\n"
            "    skill: citation_network\n"
            "    params:\n"
            "      format: json\n"))
        r = run_workflow(path, registry=registry, outputs_dir="")
        assert r.steps[0].status == "failed", r.steps[0].status
        assert "seeds" in (r.steps[0].error or ""), r.steps[0].error


# ═══════════════════════════════════════════════════════════════════════════
# 四、对照组：正常参数不受守卫影响
#
# ⚠️ 这一组**抓不住守卫回退**（守卫被删掉时它们照样绿）——它们的作用是
#   防止守卫写太宽（把合法调用也拦了）。如实记账，不要当成回归防护。
# ═══════════════════════════════════════════════════════════════════════════


class TestControls:
    def test_citation_正常seeds判ok(self):
        with patch("skills.research.semantic_scholar.get_paper") as mp, \
             patch("skills.research.semantic_scholar.get_references", return_value={"data": []}):
            mp.return_value = {"paperId": "a", "title": "A", "year": 2024}
            r = citation_network.run(seeds=["a"], format="all")
        assert "error" not in r and r["ok_count"] == 1
        assert _classify_result(r)[0] == "ok"

    def test_arxiv_正常query返回论文list(self):
        feed = (b'<?xml version="1.0"?>'
                b'<feed xmlns="http://www.w3.org/2005/Atom">'
                b'<entry><id>http://arxiv.org/abs/2401.00001</id>'
                b'<title>Test Paper Title</title><summary>s</summary>'
                b'<author><name>A</name></author>'
                b'<published>2024-01-01T00:00:00Z</published>'
                b'<link title="pdf" href="https://arxiv.org/pdf/2401.00001"/>'
                b'</entry></feed>')
        with patch("skills.research.arxiv_search._http_get", return_value=feed):
            r = arxiv_search.run(query="transformer")
        assert isinstance(r, list) and len(r) == 1
        assert r[0]["arxiv_id"] == "2401.00001"
        assert _classify_result(r)[0] == "ok"

    def test_arxiv_其他参数校验没被守卫挤掉(self):
        """守卫插在 run() 最前面，不能改变后续校验的行为。"""
        with pytest.raises(ValueError, match="不能大于"):
            arxiv_search.run(query="x", year_start=2024, year_end=2023)


# ═══════════════════════════════════════════════════════════════════════════
# 五、适配器与 run() 判定一致（两条路径不该给出不同答案）
# ═══════════════════════════════════════════════════════════════════════════


class TestDispatchAgreesWithRun:
    def test_citation_dispatch与run对空seeds判定一致(self):
        a = citation_network._dispatch(seeds=[])
        b = citation_network.run(seeds=[])
        assert a == b, "两条路径返回不同：\n dispatch=%r\n run=%r" % (a, b)
        assert _classify_result(a)[0] == _classify_result(b)[0] == "failed"

    def test_citation_dispatch与run对合法参数判定一致(self):
        with patch("skills.research.semantic_scholar.get_paper") as mp, \
             patch("skills.research.semantic_scholar.get_references", return_value={"data": []}):
            mp.return_value = {"paperId": "a", "title": "A", "year": 2024}
            a = citation_network._dispatch(seeds="a", format="json")
            b = citation_network.run(seeds=["a"], format="json")
        assert a == b
        assert _classify_result(a)[0] == "ok"

    def test_arxiv_dispatch与run对空query判定一致(self):
        a = arxiv_search._dispatch(query="")
        b = _no_network(arxiv_search.run, query="")
        assert a == b, "两条路径返回不同：\n dispatch=%r\n run=%r" % (a, b)
        assert _classify_result(a)[0] == _classify_result(b)[0] == "failed"

    def test_arxiv_dispatch与run对合法query判定一致(self):
        feed = (b'<?xml version="1.0"?>'
                b'<feed xmlns="http://www.w3.org/2005/Atom">'
                b'<entry><id>http://arxiv.org/abs/2401.00001</id>'
                b'<title>T</title><summary>s</summary>'
                b'<author><name>A</name></author>'
                b'<published>2024-01-01T00:00:00Z</published>'
                b'<link title="pdf" href="https://arxiv.org/pdf/2401.00001"/>'
                b'</entry></feed>')
        with patch("skills.research.arxiv_search._http_get", return_value=feed):
            a = arxiv_search._dispatch(query="transformer")
            b = arxiv_search.run(query="transformer")
        assert a == b
        assert _classify_result(a)[0] == "ok"
