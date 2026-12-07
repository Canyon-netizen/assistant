"""Test hf_dataset_loader skill — _jsonable and graceful degradation."""
import pytest

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

from skills.research.hf_dataset_loader import _jsonable


class TestJsonable:
    def test_primitives(self):
        assert _jsonable("hello") == "hello"
        assert _jsonable(123) == 123
        assert _jsonable(45.6) == 45.6
        assert _jsonable(True) is True
        assert _jsonable(None) is None

    def test_list(self):
        assert _jsonable([1, "two", 3.0]) == [1, "two", 3.0]

    def test_dict(self):
        assert _jsonable({"a": 1, "b": "two"}) == {"a": 1, "b": "two"}

    def test_none_in_dict(self):
        assert _jsonable({"a": None}) == {"a": None}

    @pytest.mark.skipif(not HAS_NUMPY, reason="numpy not installed")
    def test_numpy_array(self):
        """numpy arrays should be converted to lists"""
        result = _jsonable(np.array([1, 2, 3]))
        assert result == [1, 2, 3]

    @pytest.mark.skipif(not HAS_NUMPY, reason="numpy not installed")
    def test_nested_numpy(self):
        result = _jsonable({"arr": np.array([[1, 2], [3, 4]])})
        assert result == {"arr": [[1, 2], [3, 4]]}

    def test_unknown_type_to_string(self):
        class CustomObj:
            def __str__(self):
                return "custom"

        assert _jsonable(CustomObj()) == "custom"


class TestLoadDatasetRows:
    def test_missing_datasets_package(self):
        """When datasets is not installed, should return error gracefully"""
        from skills.research.hf_dataset_loader import load_dataset_rows
        import sys

        # Temporarily remove datasets from sys.modules
        saved = sys.modules.pop("datasets", None)
        saved_loader = sys.modules.pop("datasets.load_dataset", None)

        try:
            result = load_dataset_rows("test/dataset")
            assert "error" in result
            assert "datasets" in result["error"].lower()
        finally:
            if saved:
                sys.modules["datasets"] = saved
            if saved_loader:
                sys.modules["datasets.load_dataset"] = saved_loader


class TestColumnStats:
    def test_basic_stats(self):
        from skills.research.hf_dataset_loader import _column_stats
        rows = [
            {"name": "Alice", "age": 30},
            {"name": "Bob", "age": 25},
            {"name": "Charlie", "age": 35},
        ]
        stats = _column_stats(rows)
        assert "name" in stats
        assert "age" in stats
        assert stats["name"]["non_null"] == 1.0
        assert stats["age"]["non_null"] == 1.0
        assert stats["age"]["min"] == 25
        assert stats["age"]["max"] == 35

    def test_null_handling(self):
        from skills.research.hf_dataset_loader import _column_stats
        rows = [
            {"name": "Alice", "score": 90},
            {"name": "Bob", "score": None},
        ]
        stats = _column_stats(rows)
        assert stats["score"]["non_null"] == 0.5
        assert stats["score"]["null_count"] == 1

    def test_empty_rows(self):
        from skills.research.hf_dataset_loader import _column_stats
        assert _column_stats([]) == {}


class TestPreviewDataset:
    def test_preview_with_data(self):
        from skills.research.hf_dataset_loader import preview_dataset
        rows = [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]
        result = preview_dataset(rows)
        assert result["row_count"] == 2
        assert "stats" in result
        assert "sample" in result
        assert len(result["sample"]) == 2

    def test_preview_empty(self):
        from skills.research.hf_dataset_loader import preview_dataset
        result = preview_dataset([])
        assert "warnings" in result
        assert any("0 行" in w for w in result["warnings"])
