"""Tests for agents.designer.feedback_aggregator — Multi-source feedback (C-048-1)."""
from __future__ import annotations

import pytest

from agents.designer.feedback_aggregator import (
    AggregatedFeedback,
    FeedbackAggregator,
    FeedbackRecord,
    FeedbackSource,
)


class TestFeedbackRecord:
    def test_defaults(self):
        r = FeedbackRecord(source=FeedbackSource.USER_RATING, score=0.8)
        assert r.weight == 1.0
        assert r.metadata == {}
        assert r.timestamp > 0


class TestFeedbackAggregator:
    def test_empty_aggregation(self):
        agg = FeedbackAggregator()
        result = agg.aggregate("target-1")
        assert result.final_score == 0.0
        assert result.confidence == 0.0
        assert result.sample_count == 0

    def test_single_source(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.6))
        result = agg.aggregate("t1")
        assert result.final_score == 0.7
        assert result.sample_count == 2
        assert "user_rating" in result.per_source

    def test_multi_source(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        agg.add("t1", FeedbackRecord(FeedbackSource.AUTO_METRIC, 0.6))
        result = agg.aggregate("t1")
        assert "user_rating" in result.per_source
        assert "auto_metric" in result.per_source
        assert result.sample_count == 2

    def test_weighted_aggregation(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 1.0, weight=3.0))
        agg.add("t1", FeedbackRecord(FeedbackSource.AUTO_METRIC, 0.0, weight=1.0))
        result = agg.aggregate("t1")
        # (1.0*3 + 0.0*1) / 4 = 0.75
        assert result.final_score == 0.75

    def test_confidence_grows_with_samples(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        result_1 = agg.aggregate("t1")
        for _ in range(20):
            agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        result_20 = agg.aggregate("t1")
        assert result_20.confidence > result_1.confidence
        assert result_20.confidence == 1.0  # 20+ samples → 满置信度

    def test_invalid_score_raises(self):
        agg = FeedbackAggregator()
        with pytest.raises(ValueError):
            agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 1.5))
        with pytest.raises(ValueError):
            agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, -0.1))

    def test_clear_specific_target(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        agg.add("t2", FeedbackRecord(FeedbackSource.USER_RATING, 0.5))
        agg.clear("t1")
        assert "t1" not in agg.list_targets()
        assert "t2" in agg.list_targets()

    def test_clear_all(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        agg.clear()
        assert agg.list_targets() == []

    def test_list_targets(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        agg.add("t2", FeedbackRecord(FeedbackSource.USER_RATING, 0.5))
        assert sorted(agg.list_targets()) == ["t1", "t2"]

    def test_get_records(self):
        agg = FeedbackAggregator()
        agg.add("t1", FeedbackRecord(FeedbackSource.USER_RATING, 0.8))
        agg.add("t1", FeedbackRecord(FeedbackSource.AUTO_METRIC, 0.6))
        records = agg.get_records("t1")
        assert len(records) == 2


class TestIntegrationSmoke:
    def test_aggregated_to_dict(self):
        agg = FeedbackAggregator()
        agg.add("answer-1", FeedbackRecord(FeedbackSource.USER_RATING, 0.9))
        agg.add("answer-1", FeedbackRecord(FeedbackSource.AUTO_METRIC, 0.7))
        agg.add("answer-1", FeedbackRecord(FeedbackSource.IMPLICIT, 0.5))
        result = agg.aggregate("answer-1")
        d = result.to_dict()
        assert d["target"] == "answer-1"
        assert d["sample_count"] == 3
        assert "user_rating" in d["per_source"]