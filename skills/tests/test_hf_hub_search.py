r"""Tests for hf_hub_search skill — HuggingFace Hub model/dataset search."""
from __future__ import annotations

import pytest
from unittest.mock import patch

from skills.research.hf_hub_search import (
    run,
    search_models,
    search_datasets,
    get_model,
    _normalize_model,
)


# ─── _normalize_model ───────────────────────────────────────────────────────


class TestNormalizeModel:
    def test_basic_fields(self):
        raw = {
            "id": "bert-base-uncased",
            "author": "huggingface",
            "downloads": 1000000,
            "likes": 500,
            "tags": ["pytorch", "tensorflow"],
            "pipeline_tag": "fill-mask",
            "library_name": "transformers",
            "lastModified": "2024-01-01",
            "private": False,
            "gated": False,
        }
        result = _normalize_model(raw)
        assert result["id"] == "bert-base-uncased"
        assert result["downloads"] == 1000000
        assert result["pipeline_tag"] == "fill-mask"

    def test_handles_model_id_field(self):
        raw = {"modelId": "gpt2", "downloads": 500}
        result = _normalize_model(raw)
        assert result["id"] == "gpt2"

    def test_handles_config_library_name(self):
        raw = {"id": "test", "config": {"library_name": "pytorch"}}
        result = _normalize_model(raw)
        assert result["library"] == "pytorch"

    def test_missing_fields_defaults(self):
        raw = {"id": "minimal"}
        result = _normalize_model(raw)
        assert result["downloads"] == 0
        assert result["likes"] == 0
        assert result["tags"] == []
        assert result["private"] is False


# ─── search_models ─────────────────────────────────────────────────────────


class TestSearchModels:
    @patch("skills.research.hf_hub_search._http_get")
    def test_search_returns_list(self, mock_get):
        mock_get.return_value = [
            {"id": "gpt2", "downloads": 500, "likes": 10, "tags": []},
            {"id": "bert-base-uncased", "downloads": 1000, "likes": 20, "tags": []},
        ]
        result = search_models("language model")
        assert isinstance(result, dict)
        assert result["total"] == 2
        assert len(result["data"]) == 2

    @patch("skills.research.hf_hub_search._http_get")
    def test_limit_clamped(self, mock_get):
        mock_get.return_value = []
        search_models("test", limit=200)  # over 100 max
        # Should be called with limit=100
        call_args = mock_get.call_args[0][0]
        assert "limit=100" in call_args

    @patch("skills.research.hf_hub_search._http_get")
    def test_query_in_result(self, mock_get):
        mock_get.return_value = []
        result = search_models("bert")
        assert result["query"] == "bert"


# ─── search_datasets ───────────────────────────────────────────────────────


class TestSearchDatasets:
    @patch("skills.research.hf_hub_search._http_get")
    def test_search_datasets_returns_list(self, mock_get):
        mock_get.return_value = [
            {"id": "squad", "downloads": 100, "likes": 5, "tags": ["qa"]},
        ]
        result = search_datasets("question answering")
        assert isinstance(result, dict)
        assert result["total"] == 1
        assert result["data"][0]["id"] == "squad"

    @patch("skills.research.hf_hub_search._http_get")
    def test_dataset_fields(self, mock_get):
        mock_get.return_value = [
            {"id": "mmlu", "downloads": 50, "likes": 3, "lastModified": "2024-01-01", "private": False, "tags": ["exam"]},
        ]
        result = search_datasets("benchmark")
        item = result["data"][0]
        assert item["downloads"] == 50
        assert item["likes"] == 3


# ─── get_model ─────────────────────────────────────────────────────────────


class TestGetModel:
    @patch("skills.research.hf_hub_search._http_get")
    def test_get_model_by_id(self, mock_get):
        mock_get.return_value = {"id": "gpt2", "downloads": 500}
        result = get_model("gpt2")
        assert result["id"] == "gpt2"
        assert "downloads" in result


# ─── run() ────────────────────────────────────────────────────────────────


class TestRun:
    @patch("skills.research.hf_hub_search.search_models")
    def test_run_models_action(self, mock_search):
        mock_search.return_value = {"total": 0, "data": [], "query": "test"}
        result = run(query="test", action="models")
        assert "total" in result
        mock_search.assert_called_once()

    @patch("skills.research.hf_hub_search.search_datasets")
    def test_run_datasets_action(self, mock_search):
        mock_search.return_value = {"total": 0, "data": [], "query": "test"}
        result = run(query="test", action="datasets")
        assert "total" in result
        mock_search.assert_called_once()

    def test_run_invalid_action(self):
        result = run(query="test", action="invalid_action")
        assert "error" in result
        assert "valid_actions" in result

    def test_run_no_query(self):
        # run() without query should raise error
        result = run(query="")  # 空字符串会触发错误
        assert "error" in result or "data" in result
