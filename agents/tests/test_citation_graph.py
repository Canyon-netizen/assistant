r"""Tests for agents.citation_graph — C-022 citation graph."""
from __future__ import annotations

import pytest

from agents.citation_graph import (
    CitationEdge,
    CitationGraph,
    CitationNode,
    RELATION_WEIGHT,
)


# ─── 节点增删 ────────────────────────────────────────────────────────────


class TestAddNodes:
    def test_add_claim_idempotent(self):
        g = CitationGraph()
        id1 = g.add_claim("地球是圆的")
        id2 = g.add_claim("地球是圆的")
        assert id1 == id2
        assert len(g.nodes) == 1

    def test_add_source_with_reliability(self):
        g = CitationGraph()
        sid = g.add_source("https://example.com", "Example", reliability=0.9)
        assert sid.startswith("source:")
        assert g.nodes[sid].score == 0.9
        assert g.nodes[sid].metadata["url"] == "https://example.com"

    def test_add_entity(self):
        g = CitationGraph()
        eid = g.add_entity("Transformer")
        assert eid.startswith("entity:")
        assert g.nodes[eid].node_type == "entity"

    def test_add_node_constructor(self):
        g = CitationGraph()
        node = CitationNode(
            node_id="custom:123", node_type="claim",
            content="manual node", score=0.7,
        )
        g.add_node(node)
        assert "custom:123" in g.nodes
        g.add_node(node)  # 幂等
        assert len(g.nodes) == 1

    def test_remove_node_removes_edges(self):
        g = CitationGraph()
        cid = g.add_claim("test")
        sid = g.add_source("https://x.com", "X")
        g.link(cid, sid)
        assert len(g.edges) == 1
        g.remove_node(cid)
        assert cid not in g.nodes
        assert len(g.edges) == 0  # 边也清理
        # 邻接表重建后 stats 正确
        s = g.stats()
        assert s["node_count"] == 1
        assert s["edge_count"] == 0

    def test_remove_missing_node_returns_false(self):
        g = CitationGraph()
        assert g.remove_node("ghost") is False


# ─── 边 ──────────────────────────────────────────────────────────────────


class TestLink:
    def test_link_basic(self):
        """link(source, target): source 是被引用方（基础）, target 是引用方。

        测试惯例：cid (claim) cites sid (source)，所以 link(sid, cid) 表示
        "sid 被 cid 引用"，incoming 到 cid 是 sid。
        """
        g = CitationGraph()
        cid = g.add_claim("claim")
        sid = g.add_source("https://x.com")
        assert g.link(sid, cid) is True
        assert len(g.edges) == 1

    def test_link_dedup(self):
        g = CitationGraph()
        cid = g.add_claim("c")
        sid = g.add_source("https://x.com")
        g.link(sid, cid, relation="cites")
        # 重复边（同 source→target + 同 relation）应被去重
        assert g.link(sid, cid, relation="cites") is False
        assert len(g.edges) == 1

    def test_different_relation_not_dedup(self):
        g = CitationGraph()
        cid = g.add_claim("c")
        sid = g.add_source("https://x.com")
        g.link(sid, cid, relation="cites")
        # 不同 relation → 不是重复
        g.link(sid, cid, relation="supports")
        assert len(g.edges) == 2

    def test_link_unknown_node_raises(self):
        g = CitationGraph()
        cid = g.add_claim("c")
        with pytest.raises(ValueError):
            g.link(cid, "ghost")
        with pytest.raises(ValueError):
            g.link("ghost", cid)

    def test_confidence_clamped(self):
        g = CitationGraph()
        cid = g.add_claim("c")
        sid = g.add_source("https://x.com")
        g.link(cid, sid, confidence=1.5)
        assert g.edges[0].confidence == 1.0
        g2 = CitationGraph()
        cid2 = g2.add_claim("c2")
        sid2 = g2.add_source("https://y.com")
        g2.link(cid2, sid2, confidence=-0.5)
        assert g2.edges[0].confidence == 0.0


# ─── get_provenance ──────────────────────────────────────────────────────


class TestProvenance:
    def test_empty(self):
        g = CitationGraph()
        cid = g.add_claim("alone")
        assert g.get_provenance(cid) == []

    def test_single_source(self):
        g = CitationGraph()
        cid = g.add_claim("claim")
        sid = g.add_source("https://x.com")
        # claim cites source → edge source=sid → target=cid；incoming to cid = sid
        g.link(sid, cid)
        prov = g.get_provenance(cid)
        assert len(prov) == 1
        assert prov[0].node_id == sid

    def test_chain(self):
        """A ← B ← C 路径：A 溯源到 B 和 C。"""
        g = CitationGraph()
        a = g.add_claim("A")
        b = g.add_source("https://b.com")
        c = g.add_source("https://c.com")
        # a is supported by b; b is supported by c
        g.link(b, a)   # b → a (incoming to a)
        g.link(c, b)   # c → b (incoming to b)
        prov = g.get_provenance(a)
        assert {n.node_id for n in prov} == {b, c}

    def test_cycle_handled(self):
        """A → B → A 形成循环，溯源不会无限递归。

        注意边的方向：cites 是 incoming 关系（A 被 B 引用 = B → A）。
        """
        g = CitationGraph()
        a = g.add_source("https://a.com")
        b = g.add_source("https://b.com")
        g.link(b, a)  # b → a
        g.link(a, b)  # a → b
        # 不会 stack overflow
        prov = g.get_provenance(a)
        assert any(n.node_id == b for n in prov)
        # b 不应重复出现
        assert len([n for n in prov if n.node_id == b]) == 1

    def test_missing_node_returns_empty(self):
        g = CitationGraph()
        assert g.get_provenance("ghost") == []


# ─── get_confidence ──────────────────────────────────────────────────────


class TestConfidence:
    def test_no_source_returns_neutral(self):
        g = CitationGraph()
        cid = g.add_claim("alone")
        # 无 incoming 边 → 0.5
        assert g.get_confidence(cid) == 0.5

    def test_uses_node_score_first(self):
        g = CitationGraph()
        cid = g.add_claim("rated", score=0.9)
        assert g.get_confidence(cid) == 0.9

    def test_propagates_from_source_reliability(self):
        g = CitationGraph()
        cid = g.add_claim("claim")
        sid = g.add_source("https://x.com", reliability=0.8)
        # claim cites source → edge source=sid → target=cid
        g.link(sid, cid, confidence=1.0)
        # source.score=0.8 优先于 propagation
        assert g.get_confidence(cid) == 0.8

    def test_propagates_via_intermediate(self):
        """A ← B(score=0.6) ← C(score=0.4)：A 沿 B → C 递归取均值。

        边的方向：c 是支撑方，incoming 到 b；b 是支撑方，incoming 到 a。
        """
        g = CitationGraph()
        a = g.add_claim("a")
        b = g.add_claim("b", score=0.6)
        c = g.add_source("https://c.com", reliability=0.4)
        g.link(b, a)
        g.link(c, b)
        # a 沿 incoming → b(0.6) → 应 ≈ 0.6
        assert g.get_confidence(a) == pytest.approx(0.6)

    def test_missing_node_returns_zero(self):
        g = CitationGraph()
        assert g.get_confidence("ghost") == 0.0

    def test_cycle_in_confidence(self):
        """confidence 传播遇到循环不应无限递归。"""
        g = CitationGraph()
        a = g.add_claim("a")
        b = g.add_claim("b")
        # 用 link 而不是构造奇怪状态
        g.link(a, b)
        g.link(b, a)
        # 都不带 score，循环应终止
        out_a = g.get_confidence(a)
        out_b = g.get_confidence(b)
        # 0.5 fallback 因为没有任何 source-typed 节点（claim 都无 score）
        assert out_a == 0.5
        assert out_b == 0.5


# ─── stats ──────────────────────────────────────────────────────────────


class TestStats:
    def test_empty(self):
        s = CitationGraph().stats()
        assert s["node_count"] == 0
        assert s["edge_count"] == 0
        assert s["by_type"] == {}

    def test_basic_counts(self):
        g = CitationGraph()
        g.add_claim("a")
        g.add_claim("b")
        g.add_source("https://x.com")
        g.add_entity("E")
        s = g.stats()
        assert s["node_count"] == 4
        assert s["by_type"]["claim"] == 2
        assert s["by_type"]["source"] == 1
        assert s["by_type"]["entity"] == 1

    def test_edge_relation_distribution(self):
        g = CitationGraph()
        a = g.add_claim("a")
        b = g.add_source("https://b.com")
        c = g.add_source("https://c.com")
        g.link(b, a, relation="cites")
        g.link(c, a, relation="supports")
        s = g.stats()
        assert s["by_relation"]["cites"] == 1
        assert s["by_relation"]["supports"] == 1

    def test_degree_counts(self):
        g = CitationGraph()
        a = g.add_claim("hub")
        x = g.add_source("https://x.com")
        y = g.add_source("https://y.com")
        # 两条边都从 source → a
        g.link(x, a)
        g.link(y, a)
        s = g.stats()
        assert s["in_degree"][a] == 2
        assert s["max_in_degree"] == 2


# ─── components ──────────────────────────────────────────────────────────


class TestComponents:
    def test_empty(self):
        assert CitationGraph().components() == []

    def test_single_component(self):
        g = CitationGraph()
        a = g.add_claim("a")
        b = g.add_source("https://b.com")
        g.link(a, b)
        comps = g.components()
        assert len(comps) == 1
        assert set(comps[0]) == {a, b}

    def test_two_components(self):
        g = CitationGraph()
        a = g.add_claim("a")
        b = g.add_source("https://b.com")
        c = g.add_claim("c")
        d = g.add_source("https://d.com")
        g.link(b, a)
        g.link(d, c)
        comps = g.components()
        assert len(comps) == 2
        sizes = sorted(len(c) for c in comps)
        assert sizes == [2, 2]

    def test_isolated_nodes_are_singletons(self):
        g = CitationGraph()
        a = g.add_claim("a")
        b = g.add_claim("b")
        c = g.add_source("https://c.com")
        g.link(c, a)  # c → a 连通；b 孤立
        comps = g.components()
        nodes_in_comps = {nid for c in comps for nid in c}
        assert nodes_in_comps == {a, b, c}
        # b 应该是单节点分量
        assert any(c == [b] for c in comps)


# ─── 序列化 ──────────────────────────────────────────────────────────────


class TestSerialization:
    def test_to_from_dict_roundtrip(self):
        g = CitationGraph()
        cid = g.add_claim("a", metadata={"src": "x"}, score=0.5)
        sid = g.add_source("https://x.com", reliability=0.9)
        g.link(sid, cid, relation="supports", confidence=0.8)
        data = g.to_dict()
        g2 = CitationGraph.from_dict(data)
        assert g2.nodes[cid].score == 0.5
        assert g2.nodes[cid].metadata["src"] == "x"
        assert g2.nodes[sid].score == 0.9
        assert len(g2.edges) == 1
        assert g2.edges[0].relation == "supports"
        assert g2.edges[0].confidence == 0.8


# ─── from_papers ─────────────────────────────────────────────────────────


class TestFromPapers:
    def test_builds_from_paper_dicts(self):
        papers = [
            {"id": "p1", "title": "Paper 1", "year": 2024,
             "citations": ["p2"], "url": "https://arxiv.org/abs/p1"},
            {"id": "p2", "title": "Paper 2", "year": 2023, "citations": []},
        ]
        g = CitationGraph.from_papers(papers)
        assert "p1" in g.nodes
        assert "p2" in g.nodes
        assert len(g.edges) == 1
        # p1 → p2 是 cites
        assert g.edges[0].relation == "cites"

    def test_skips_papers_without_id(self):
        papers = [
            {"title": "no id"},  # 缺 id
            {"id": "p1", "title": "P1"},
        ]
        g = CitationGraph.from_papers(papers)
        assert "p1" in g.nodes
        assert len(g.nodes) == 1

    def test_dangling_citations_ignored(self):
        papers = [
            {"id": "p1", "citations": ["p_ghost"]},  # p_ghost 不在 papers 里
        ]
        g = CitationGraph.from_papers(papers)
        assert len(g.edges) == 0


# ─── relation 权重 ───────────────────────────────────────────────────────


class TestRelationWeight:
    def test_default_weights(self):
        assert RELATION_WEIGHT["cites"] > 0
        assert RELATION_WEIGHT["contradicts"] < 0

    def test_unknown_relation_neutral(self):
        assert RELATION_WEIGHT.get("unknown_rel", 0.0) == 0.0