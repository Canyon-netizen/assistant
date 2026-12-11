"""Tests for mysql_schema skill."""
import json
from unittest.mock import MagicMock

import pytest

from skills.data import mysql_schema
from workflows.engine import _classify_result


@pytest.mark.parametrize(
    ("driver_installed", "dsn", "missing"),
    [(False, "mysql://reader@db.example/experiments", "PyMySQL"), (True, None, "MYSQL_DSN")],
)
def test_missing_prerequisite_fails_without_tables(monkeypatch, driver_installed, dsn, missing):
    driver = MagicMock()
    monkeypatch.setattr(mysql_schema, "pymysql", driver)
    monkeypatch.setattr(mysql_schema, "HAS_PYMysql", driver_installed)
    monkeypatch.delenv("MYSQL_DSN", raising=False)

    result = mysql_schema.run(dsn=dsn)

    assert result["database"] == ""
    assert result["table_count"] == 0
    assert result["tables"] == []
    assert result["unavailable"] is True
    assert missing in result["error"]
    assert missing.lower() in result["hint"].lower()
    assert _classify_result(result)[0] == "failed"
    driver.connect.assert_not_called()


def test_configured_query_returns_database_metadata(monkeypatch):
    driver = MagicMock()
    monkeypatch.setattr(mysql_schema, "pymysql", driver)
    monkeypatch.setattr(mysql_schema, "HAS_PYMysql", True)
    monkeypatch.setenv("MYSQL_DSN", "mysql://reader@db.example/experiments")
    connection = driver.connect.return_value
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [
        [{"tbl": "samples", "col": "id", "ctype": "int", "nullable": "NO",
          "ckey": "PRI", "cdefault": None}],
        [{"tbl": "samples", "eng": "InnoDB", "rrows": 3, "mb": 0.5}],
    ]

    result = mysql_schema.run(table="samples", include_row_count=True)

    assert result == {
        "database": "experiments",
        "table_count": 1,
        "tables": [{
            "name": "samples",
            "engine": "InnoDB",
            "row_count": 3,
            "data_mb": 0.5,
            "columns": [{
                "name": "id", "type": "int", "nullable": False,
                "key": "PRI", "default": None,
            }],
        }],
    }
    assert cursor.execute.call_args_list[0].args[1] == ["experiments", "samples"]
    connection.close.assert_called_once_with()


def test_cli_prints_missing_driver_error_and_exits_unsuccessfully(monkeypatch, capsys):
    monkeypatch.setattr(mysql_schema, "HAS_PYMysql", False)
    monkeypatch.setattr("sys.argv", ["mysql_schema"])

    with pytest.raises(SystemExit) as exc:
        mysql_schema.main()

    assert exc.value.code == 1
    result = json.loads(capsys.readouterr().out)
    assert "PyMySQL" in result["error"]
    assert result["tables"] == []


def test_to_dict():
    """Test to_dict method."""
    d = mysql_schema.to_dict(None)
    assert d["name"] == "mysql_schema"
    assert d["version"] == "1.0.0"
