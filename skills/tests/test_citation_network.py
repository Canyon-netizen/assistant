r"""Tests for citation_network skill — citation graph construction and export."""
from __future__ import annotations

import re
import sys

import pytest
from unittest.mock import patch, MagicMock

from skills.research.citation_network import (
    to_mermaid,
    to_dot,
    summarize,
    _label,
    _sanitize_id,
    _edge_pairs,
    _fmt_failures,
    build_network,
    run,
)

# 用真的引擎判定，不自己另写一套（与 tests/skills/test_paper_deep_read_chain.py 同约定）
from workflows.engine import _classify_result


# ─── Helpers ───────────────────────────────────────────────────────────────


class TestHelpers:
    def test_label_truncation(self):
        node = {"title": "A" * 100, "year": 2024}
        result = _label(node, max_len=40)
        # 实际输出为 40 个 A + "…" + " (2024)" = 47
        assert len(result) <= 50  # 40 + ellipsis + " (2024)" + margin
        assert "2024" in result

    def test_label_no_title(self):
        node = {"paperId": "abc123"}
        assert _label(node) == "abc123"

    def test_sanitize_id(self):
        # Safe numeric IDs
        assert _sanitize_id("abc123").startswith("p")
        assert _sanitize_id("abc:def/ghi").startswith("p")

    def test_edge_pairs(self):
        graph = {
            "edges": [
                {"source": "A", "target": "B"},
                {"source": "C", "target": "D"},
            ]
        }
        pairs = _edge_pairs(graph)
        assert pairs == [("A", "B"), ("C", "D")]


# ─── Export formats ────────────────────────────────────────────────────────


class TestToMermaid:
    def test_basic_graph(self):
        graph = {
            "nodes": [
                {"paperId": "p1", "title": "Paper One", "year": 2023},
                {"paperId": "p2", "title": "Paper Two", "year": 2024},
            ],
            "edges": [("p1", "p2")],
        }
        result = to_mermaid(graph)
        assert result.startswith("graph LR")
        assert 'Paper One' in result
        assert "-->" in result

    def test_empty_graph(self):
        result = to_mermaid({"nodes": [], "edges": []})
        assert "graph LR" in result

    def test_sanitize_special_chars(self):
        graph = {
            "nodes": [{"paperId": "paper:with:colons", "title": "Test", "year": 2024}],
            "edges": [],
        }
        result = to_mermaid(graph)
        assert "with:colons" not in result  # sanitized


class TestToDot:
    def test_basic_graph(self):
        graph = {
            "nodes": [
                {"paperId": "p1", "title": "Paper One", "year": 2023},
                {"paperId": "p2", "title": "Paper Two", "year": 2024},
            ],
            "edges": [("p1", "p2")],
        }
        result = to_dot(graph)
        assert 'digraph citation_network' in result
        assert "Paper One" in result
        assert "->" in result

    def test_empty_graph(self):
        result = to_dot({"nodes": [], "edges": []})
        assert 'digraph citation_network' in result
        assert result.endswith("}\n")


# ─── Summarize ────────────────────────────────────────────────────────────


class TestSummarize:
    def test_top_cited(self):
        graph = {
            "nodes": [
                {"paperId": "p1", "title": "Paper One"},
                {"paperId": "p2", "title": "Paper Two"},
                {"paperId": "p3", "title": "Paper Three"},
            ],
            # 使用 dict 格式而不是 tuple
            "edges": [
                {"source": "p2", "target": "p1"},
                {"source": "p3", "target": "p1"},
                {"source": "p1", "target": "p2"},
            ],
        }
        result = summarize(graph, top_n=2)
        assert "top_cited" in result
        assert len(result["top_cited"]) <= 2
        # p1 has 2 inbound edges (most cited)
        top = result["top_cited"][0]
        assert top["paper_id"] == "p1"
        assert top["in_degree"] == 2

    def test_isolated_nodes(self):
        graph = {
            "nodes": [
                {"paperId": "p1", "title": "Connected"},
                {"paperId": "p2", "title": "Isolated"},
            ],
            "edges": [],
        }
        result = summarize(graph)
        assert result["isolated_nodes"] == 2

    def test_year_histogram(self):
        graph = {
            "nodes": [
                {"paperId": "p1", "year": 2023},
                {"paperId": "p2", "year": 2023},
                {"paperId": "p3", "year": 2024},
            ],
            "edges": [],
        }
        result = summarize(graph)
        assert result["year_histogram"]["2023"] == 2
        assert result["year_histogram"]["2024"] == 1


# ─── build_network ────────────────────────────────────────────────────────


class TestBuildNetwork:
    @patch("skills.research.semantic_scholar.get_paper")
    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_citations")
    def test_basic_build(self, mock_cit, mock_ref, mock_paper):
        mock_paper.return_value = {"paperId": "seed", "title": "Seed Paper", "year": 2024}
        mock_ref.return_value = {"data": [{"paperId": "ref1", "title": "Ref 1", "year": 2023}]}
        mock_cit.return_value = {"data": [{"paperId": "cit1", "title": "Cit 1", "year": 2025}]}

        result = build_network(seeds=["seed"], depth=1, direction="both", max_nodes=10)
        assert "nodes" in result
        assert "edges" in result
        assert isinstance(result["nodes"], list)

    @patch("skills.research.semantic_scholar.get_paper")
    def test_graceful_paper_error(self, mock_paper):
        mock_paper.side_effect = Exception("API error")
        result = build_network(seeds=["seed"], depth=1)
        # Should return empty graph, not crash
        assert "nodes" in result
        assert "edges" in result

    @patch("skills.research.semantic_scholar.get_paper")
    @patch("skills.research.semantic_scholar.get_references")
    def test_truncation(self, mock_ref, mock_paper):
        # 模拟返回多个论文以触发截断
        def mock_get_paper(pid):
            idx = int(pid.replace("seed", "0"))
            if idx < 5:
                return {"paperId": f"seed{idx}", "title": f"Paper {idx}", "year": 2024}
            return None
        mock_paper.side_effect = mock_get_paper
        mock_ref.return_value = {"data": [{"paperId": "seed1"}, {"paperId": "seed2"}, {"paperId": "seed3"}]}

        result = build_network(seeds=["seed0"], depth=2, max_nodes=2)
        # 验证截断
        assert len(result["nodes"]) <= 2
        assert "truncated" in result


# ─── run() ────────────────────────────────────────────────────────────────


class TestRun:
    @patch("skills.research.citation_network.build_network")
    def test_run_json_format(self, mock_build):
        mock_build.return_value = {
            "nodes": [{"paperId": "p1", "title": "Test", "year": 2024}],
            "edges": [],
            "truncated": False,
        }
        result = run(seeds=["seed"], format="json")
        assert "graph" in result
        assert result["graph"]["truncated"] is False

    @patch("skills.research.citation_network.build_network")
    def test_run_mermaid_format(self, mock_build):
        mock_build.return_value = {
            "nodes": [{"paperId": "p1", "title": "Test", "year": 2024}],
            "edges": [],
            "truncated": False,
        }
        result = run(seeds=["seed"], format="mermaid")
        assert "mermaid" in result
        assert "graph LR" in result["mermaid"]

    @patch("skills.research.citation_network.build_network")
    def test_run_dot_format(self, mock_build):
        mock_build.return_value = {
            "nodes": [{"paperId": "p1", "title": "Test", "year": 2024}],
            "edges": [],
            "truncated": False,
        }
        result = run(seeds=["seed"], format="dot")
        assert "dot" in result
        assert "digraph" in result["dot"]

    @patch("skills.research.citation_network.build_network")
    def test_run_all_formats(self, mock_build):
        mock_build.return_value = {
            "nodes": [{"paperId": "p1", "title": "Test", "year": 2024}],
            "edges": [],
            "truncated": False,
        }
        result = run(seeds=["seed"], format="all")
        assert "mermaid" in result
        assert "dot" in result
        assert "graph" in result


# ═══════════════════════════════════════════════════════════════════════════
# 失败可见性（2026-10-01 修复的假绿灯）
#
# 缺陷：build_network 里两处裸 `except Exception: continue`（修前 :166 / :188）
# 把每一次 Semantic Scholar 请求的失败都吞掉。Semantic Scholar 返回 429 时实测：
#     network 步骤 → status=ok
#     result = {"graph": {"nodes": [], "edges": [], "truncated": false},
#               "mermaid": "graph LR\n", "top_cited": [], ...}
# 一张节点都没爬到，_classify_result 判 ('ok', '')，前端画 ✅ ——
# 而这跟"种子论文确实没有参考文献"在返回值上完全无法区分。
# ═══════════════════════════════════════════════════════════════════════════


_MERMAID_LINE = re.compile(r'^\s*(graph LR|p\d+(\[".*"\])?|p\d+ --> p\d+)$')


def _assert_valid_mermaid(text: str) -> None:
    """Mermaid flowchart 只能由这三种行组成（第一行 + 节点声明 + 边）。

    异常文本一旦泄进 mermaid，长度/括号/引号就会破坏图形语法。
    """
    for line in text.strip().splitlines():
        assert _MERMAID_LINE.match(line), "非法 Mermaid 行：%r" % line


class TestAllSeedsFail:
    """所有 seed 都取不到 paper → 必须报错，且报的是真实原因。"""

    @patch("skills.research.semantic_scholar.get_citations")
    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_网络全挂时报error并判failed(self, mp, mr, mc):
        mp.side_effect = RuntimeError("S2 rate-limited (429)")
        mr.side_effect = TimeoutError("timed out")
        mc.side_effect = RuntimeError("S2 rate-limited (429)")

        r = run(seeds=["a", "b"], depth=1, direction="both", format="all")

        assert "error" in r, "一个节点都没取到却返回无 error 的结果"
        assert "429" in r["error"], \
            "报错必须带出真实原因，实测形态是 'S2 rate-limited (429)'，不能是'网络构建失败'：%r" % r["error"]
        assert "RuntimeError" in r["error"]
        assert r["ok_count"] == 0
        # get_paper 失败就不再取该节点的引用/被引，所以是 2 次而不是 6 次
        assert r["failed_count"] == 2, r["failed_count"]
        assert [e["stage"] for e in r["errors"]] == ["get_paper", "get_paper"]
        assert _classify_result(r)[0] == "failed", \
            "零产出 + 有 error 键应判 failed，却判成了 %r" % (_classify_result(r),)

    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_总失败时不导出mermaid和dot(self, mp, mr):
        """空图的 "graph LR" 是个非空字符串 → 会被 _has_substantive_output
        当成实质产出，把 failed 抬成 partial。全失败时干脆别导。"""
        mp.side_effect = RuntimeError("S2 rate-limited (429)")
        mr.side_effect = RuntimeError("S2 rate-limited (429)")

        r = run(seeds=["a"], format="all")
        assert "error" in r
        assert "mermaid" not in r and "dot" not in r
        assert _classify_result(r)[0] == "failed"

    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_seed写错也报失败(self, mp, mr):
        """请求成功但没给 paperId（ID 写错/论文不存在）不能和"取到了但无引用"混同。"""
        mp.return_value = {"title": "something"}
        r = run(seeds=["arxiv:9999.99999"], format="json")
        assert "error" in r
        assert "paperId" in r["error"]
        assert r["errors"][0]["type"] == "NoPaperId"
        assert _classify_result(r)[0] == "failed"

    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_失败明细有上限但总数不截断(self, mp, mr):
        mp.side_effect = RuntimeError("S2 rate-limited (429)")
        r = run(seeds=["s%d" % i for i in range(30)], format="json")
        assert r["failed_count"] == 30
        assert len(r["errors"]) == 20, "明细上限 20 条，总数必须照实给"

    def test_空异常信息不会退化成空字符串(self):
        """自定义异常忘了传 msg 时 str(exc) 是空的 —— 报错不能因此只剩 'X:'。"""
        assert "ValueError" in _fmt_failures(
            [{"type": "ValueError", "message": repr(ValueError())}])

    def test_同一条原因只出现一次并带次数(self):
        msg = _fmt_failures([{"type": "RuntimeError", "message": "429"}] * 3)
        assert msg == "RuntimeError: 429（×3）", msg


class TestPartialFailure:
    """部分失败：图照常给（降级优先），但缺口要说清楚。"""

    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_混合成功失败判partial且计数正确(self, mp, mr):
        mp.side_effect = lambda pid: (
            {"paperId": pid, "title": "T", "year": 2024} if pid == "a"
            else (_ for _ in ()).throw(RuntimeError("S2 rate-limited (429)"))
        )
        mr.return_value = {"data": [{"paperId": "r1", "title": "R1", "year": 2020}]}

        r = run(seeds=["a", "b"], depth=1, direction="references", format="all")

        assert "error" not in r, "拿到了一部分节点就不该报 error（error 语义是'这次没干成'）"
        assert r["ok_count"] == 1
        assert r["failed_count"] == 1
        assert r["errors"][0]["paper_id"] == "b"
        assert r["errors"][0]["message"] == "S2 rate-limited (429)"
        assert _classify_result(r)[0] == "partial", \
            "图不完整时步骤该记 warning（前端 ⚠️），不能还是 ✅"
        # 可用的部分必须还在
        assert [n["paperId"] for n in r["graph"]["nodes"]] == ["a"]
        assert {"source": "a", "target": "r1"} in r["graph"]["edges"]

    @patch("skills.research.semantic_scholar.get_citations")
    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_异常文本不泄进mermaid和dot(self, mp, mr, mc):
        mp.return_value = {"paperId": "a", "title": 'Quote "In" Title', "year": 2024}
        mr.side_effect = RuntimeError("S2 rate-limited (429)\nTraceback (most recent call last):")
        mc.return_value = {"data": [{"paperId": "c1", "title": "C1", "year": 2025}]}

        r = run(seeds=["a"], direction="both", format="all")

        for key in ("mermaid", "dot"):
            # ⚠⚠ 2026-10-23（第三十七轮）：这里原来断言的是 **裸数字 "429"**。
            #   ⚖ **那是颗地雷**：图里的节点 id 是 `p{abs(hash(paper_id)) % 100000}`
            #   ⇒ ⇒ **str 的 `hash()` 每个进程都不同**（PYTHONHASHSEED 随机化）
            #   ⇒ ⇒ 那个 5 位数**撞上 "429"** 时 ⇒ ⇒ **这条判据随机红**
            #   ⚖ **实测**：`PYTHONHASHSEED=623` ⇒ 节点 id 变成 `p43258`
            #   ⇒ ⇒ 确定性失败（`assert '429' not in 'graph LR\n ...--> p43258\n'`）
            #   ⇒ ⇒ 约 **0.1%** 的概率 ⇒ ⇒ 一次全量回归里**偶尔**多一条红
            #   ⇒ ⇒ ⇒ 而「偶尔多一条红」会让**「红的数」不可信** ⇒ ⇒ 那正是本仓最恨的病
            # ⚖ **改尺子不改产品**：这条判据要查的是「**异常文本**不许泄进图」，
            #   而**特征片段** `rate-limited`（出自 "S2 rate-limited (429)"）
            #   **不可能**与 `p<5位数字>` 撞上 ⇒ ⇒ 意图一点没丢，撞车的可能没了。
            assert "rate-limited" not in r[key]
            assert "Traceback" not in r[key]
            assert "RuntimeError" not in r[key]
        _assert_valid_mermaid(r["mermaid"])
        assert r["mermaid"].startswith("graph LR")
        assert r["dot"].strip().startswith("digraph citation_network")
        assert r["dot"].strip().endswith("}")

    @patch("skills.research.semantic_scholar.get_citations")
    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_references挂掉不再连带吞掉citations(self, mp, mr, mc):
        """修复前两个方向共用一个 try：references 抛异常时 citations 根本没被调用，
        一次失败被记成"这一跳整个没成功"，图的缺口说不清在哪一侧。"""
        mp.return_value = {"paperId": "a", "title": "A", "year": 2024}
        mr.side_effect = TimeoutError("refs timed out")
        mc.return_value = {"data": [{"paperId": "c1", "title": "C1", "year": 2025}]}

        r = run(seeds=["a"], direction="both", format="json")

        assert mc.called, "get_citations 一次都没被调用 —— 双向里另一侧被连带吞掉了"
        assert {"source": "c1", "target": "a"} in r["graph"]["edges"]
        assert [e["stage"] for e in r["errors"]] == ["get_references"]
        assert r["ok_count"] == 1 and r["failed_count"] == 1

    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_全成功时没有errors键(self, mp, mr):
        mp.return_value = {"paperId": "a", "title": "A", "year": 2024}
        mr.return_value = {"data": [{"paperId": "r1", "title": "R1", "year": 2020}]}

        r = run(seeds=["a"], format="all")

        assert "error" not in r and "errors" not in r
        assert r["failed_count"] == 0 and r["ok_count"] == 1
        assert _classify_result(r)[0] == "ok"

    @patch("skills.research.semantic_scholar.get_references")
    @patch("skills.research.semantic_scholar.get_paper")
    def test_字段缺失的老graph不被误判成全挂(self, mp, mr):
        """外部/旧代码可能直接调 run() 之外拿到没有 ok_count 的 graph dict，
        '字段缺失' 不该被当成 '全挂'。"""
        from skills.research import citation_network as cn
        with patch.object(cn, "build_network",
                          return_value={"nodes": [{"paperId": "a", "title": "A"}],
                                        "edges": [], "truncated": False}):
            r = cn.run(seeds=["a"], format="json")
        assert "error" not in r
        assert r["ok_count"] == 1
        assert _classify_result(r)[0] == "ok"


class TestBuildNetworkFailureCounting:
    """build_network 层面的计数与明细。"""

    @patch("skills.research.semantic_scholar.get_paper")
    def test_失败明细结构(self, mp):
        mp.side_effect = RuntimeError("S2 rate-limited (429)")
        g = build_network(seeds=["a", "b", "c"], depth=1)
        assert g["ok_count"] == 0
        assert g["failed_count"] == 3
        assert g["errors"] == [
            {"stage": "get_paper", "paper_id": p, "type": "RuntimeError",
             "message": "S2 rate-limited (429)"} for p in ("a", "b", "c")
        ]

    @patch("skills.research.semantic_scholar.get_paper")
    def test_真的一条引用都没有时不算失败(self, mp):
        """区分两种空图：取到了节点但确实没有引用 = 正常；取不到节点 = 失败。"""
        mp.return_value = {"paperId": "a", "title": "A", "year": 2024}
        with patch("skills.research.semantic_scholar.get_references",
                   return_value={"data": []}):
            g = build_network(seeds=["a"], depth=1)
        assert g["failed_count"] == 0 and g["errors"] == []
        assert [n["paperId"] for n in g["nodes"]] == ["a"]


class TestCliFailure:
    """CLI：一个节点都没取到时退出码非 0，且不写盘。"""

    def test_cli_全失败退出码1且不写文件(self, tmp_path, monkeypatch, capsys):
        from skills.research import citation_network as cn
        out = tmp_path / "net.mmd"
        monkeypatch.setattr(
            sys, "argv",
            ["citation_network", "--seeds", "a", "--format", "all", "--output", str(out)],
        )
        with patch("skills.research.semantic_scholar.get_paper",
                   side_effect=RuntimeError("S2 rate-limited (429)")):
            with pytest.raises(SystemExit) as e:
                cn.main()
        assert e.value.code == 1
        assert not out.exists(), "总失败时把空图当 mermaid 写盘 + 退出码 0"
        assert "429" in capsys.readouterr().err
