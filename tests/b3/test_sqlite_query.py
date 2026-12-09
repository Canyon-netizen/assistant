"""Tests for sqlite_query skill."""
import json
import sqlite3
import tempfile
from pathlib import Path

import pytest

from skills.data import sqlite_query


@pytest.fixture
def temp_db(tmp_path):
    """Create a temporary SQLite database with test data."""
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER)")
    conn.execute("INSERT INTO users (name, age) VALUES ('Alice', 30)")
    conn.execute("INSERT INTO users (name, age) VALUES ('Bob', 25)")
    conn.execute("INSERT INTO users (name, age) VALUES ('Charlie', 35)")
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL)")
    conn.execute("INSERT INTO orders (user_id, amount) VALUES (1, 100.5)")
    conn.execute("INSERT INTO orders (user_id, amount) VALUES (1, 200.0)")
    conn.commit()
    conn.close()
    return str(db_path)


def test_simple_select(temp_db):
    """Test basic SELECT query."""
    result = sqlite_query.run(temp_db, "SELECT * FROM users")
    assert result["columns"] == ["id", "name", "age"]
    assert result["row_count"] == 3
    assert len(result["rows"]) == 3
    assert result["truncated"] is False
    assert "execution_ms" in result


def test_select_with_limit(temp_db):
    """Test SELECT with row limit."""
    result = sqlite_query.run(temp_db, "SELECT * FROM users", max_rows=2)
    assert result["row_count"] == 2
    assert result["truncated"] is True


def test_select_with_params(temp_db):
    """Test parameterized query."""
    result = sqlite_query.run(
        temp_db,
        "SELECT * FROM users WHERE age > ?",
        params=[30]
    )
    # Filter out Alice (age 30) since > 30
    assert result["row_count"] == 1  # Only Charlie(35)


def test_select_count(temp_db):
    """Test aggregate function."""
    result = sqlite_query.run(temp_db, "SELECT COUNT(*) as cnt FROM users")
    assert result["rows"][0]["cnt"] == 3


def test_pragma_query(temp_db):
    """Test PRAGMA query."""
    result = sqlite_query.run(temp_db, "PRAGMA table_info(users)")
    assert result["row_count"] > 0


def test_reject_write(temp_db):
    """Test that write operations are rejected."""
    with pytest.raises(PermissionError):
        sqlite_query.run(temp_db, "DROP TABLE users")


def test_reject_insert(temp_db):
    """Test that INSERT is rejected."""
    with pytest.raises(PermissionError):
        sqlite_query.run(temp_db, "INSERT INTO users (name, age) VALUES ('Dave', 40)")


def test_nonexistent_db(tmp_path):
    """Test error handling for nonexistent database."""
    with pytest.raises(FileNotFoundError):
        sqlite_query.run(str(tmp_path / "nonexistent.db"), "SELECT 1")


def test_max_rows_boundary(temp_db):
    """Test max_rows boundary values."""
    result = sqlite_query.run(temp_db, "SELECT * FROM users", max_rows=0)
    # max_rows is capped at minimum 1
    assert result["row_count"] == 1

    result = sqlite_query.run(temp_db, "SELECT * FROM users", max_rows=100000)
    # max_rows is capped at 10000
    assert result["row_count"] <= 10000


def test_join_query(temp_db):
    """Test JOIN query."""
    result = sqlite_query.run(
        temp_db,
        "SELECT u.name, o.amount FROM users u JOIN orders o ON u.id = o.user_id"
    )
    assert result["row_count"] == 2


def test_to_dict():
    """Test to_dict method."""
    d = sqlite_query.to_dict(None)
    assert d["name"] == "sqlite_query"
    assert d["version"] == "1.0.0"
