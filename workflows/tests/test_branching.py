"""Tests for workflows.branching — Conditional branch (C-062-1)."""
from __future__ import annotations

import pytest

from workflows.branching import (
    BranchCondition,
    BranchRouter,
    ConditionalNode,
)


class TestBranchCondition:
    def test_equality_string(self):
        c = BranchCondition("steps.x.status == 'ok'")
        assert c.evaluate({"steps": {"x": {"status": "ok"}}}) is True
        assert c.evaluate({"steps": {"x": {"status": "fail"}}}) is False

    def test_equality_with_number(self):
        c = BranchCondition("steps.x.score >= 0.5")
        assert c.evaluate({"steps": {"x": {"score": 0.8}}}) is True
        assert c.evaluate({"steps": {"x": {"score": 0.3}}}) is False

    def test_greater_than(self):
        c = BranchCondition("steps.x.count > 10")
        assert c.evaluate({"steps": {"x": {"count": 11}}}) is True
        assert c.evaluate({"steps": {"x": {"count": 10}}}) is False

    def test_less_than(self):
        c = BranchCondition("param.threshold < 100")
        assert c.evaluate({"param": {"threshold": 50}}) is True
        assert c.evaluate({"param": {"threshold": 150}}) is False

    def test_invalid_expression_returns_false(self):
        c = BranchCondition("this is not valid")
        assert c.evaluate({"steps": {"x": {"status": "ok"}}}) is False

    def test_missing_path_returns_false(self):
        c = BranchCondition("steps.nonexistent.status == 'ok'")
        assert c.evaluate({"steps": {}}) is False


class TestBranchRouter:
    def test_first_matching_branch_wins(self):
        r = BranchRouter()
        r.add_branch("a", "x.status == 'ok'")
        r.add_branch("b", "x.status == 'ok'")  # 永不会匹配
        assert r.route({"x": {"status": "ok"}}) == "a"

    def test_default_returned_when_none_match(self):
        r = BranchRouter(default="fallback")
        r.add_branch("a", "x == 1")
        assert r.route({"x": 2}) == "fallback"

    def test_no_default_returns_none(self):
        r = BranchRouter()
        r.add_branch("a", "x == 1")
        assert r.route({"x": 2}) is None

    def test_chainable(self):
        r = BranchRouter()
        result = r.add_branch("a", "x == 1")
        assert result is r

    def test_list_branches(self):
        r = BranchRouter()
        r.add_branch("ok", "status == 'ok'")
        r.add_branch("fail", "status == 'failed'")
        branches = r.list_branches()
        assert "ok" in branches
        assert "fail" in branches


class TestConditionalNode:
    def test_evaluate_returns_chosen_step(self):
        router = BranchRouter()
        router.add_branch("high", "x.score > 0.5")
        node = ConditionalNode(router)
        chosen = node.evaluate({"x": {"score": 0.9}}, ["high", "low"])
        assert chosen == "high"

    def test_evaluate_returns_none_if_chosen_not_in_candidates(self):
        router = BranchRouter()
        router.add_branch("nonexistent", "x == 1")
        node = ConditionalNode(router)
        result = node.evaluate({"x": 1}, ["step_a", "step_b"])
        assert result is None


class TestIntegrationSmoke:
    def test_three_way_branch(self):
        """三分支:high / medium / low。"""
        router = BranchRouter(default="low")
        router.add_branch("high", "score > 0.7")
        router.add_branch("medium", "score > 0.3")

        assert router.route({"score": 0.9}) == "high"
        assert router.route({"score": 0.5}) == "medium"
        assert router.route({"score": 0.1}) == "low"