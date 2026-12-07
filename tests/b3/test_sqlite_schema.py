"""Tests for sqlite_schema skill."""
import sqlite3
import pytest

from skills.data import sqlite_schema


@pytest.fixture
def temp_db(tmp_path):
    """Create a temporary SQLite database with test data."""
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER)")
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL)")
    conn.execute("CREATE VIEW user_orders AS SELECT u.name, o.amount FROM users u JOIN orders o ON u.id = o.user_id")
    conn.commit()
    conn.close()
    return str(db_path)


def test_list_all_tables(temp_db):
    """Test listing all tables."""
    result = sqlite_schema.run(temp_db)
    assert result["table_count"] == 3  # 2 tables + 1 view
    table_names = [t["table"] for t in result["tables"]]
    assert "users" in table_names
    assert "orders" in table_names
    assert "user_orders" in table_names


def test_table_columns(temp_db):
    """Test that column information is correct."""
    result = sqlite_schema.run(temp_db)
    users_table = next(t for t in result["tables"] if t["table"] == "users")
    assert len(users_table["columns"]) == 3  # id, name, age
    col_names = [c["name"] for c in users_table["columns"]]
    assert "id" in col_names
    assert "name" in col_names
    assert "age" in col_names


def test_column_types(temp_db):
    """Test column type information."""
    result = sqlite_schema.run(temp_db)
    users_table = next(t for t in result["tables"] if t["table"] == "users")
    id_col = next(c for c in users_table["columns"] if c["name"] == "id")
    assert id_col["pk"] is True
    assert id_col["type"] == "INTEGER"


def test_specific_table(temp_db):
    """Test querying specific table."""
    result = sqlite_schema.run(temp_db, table="users")
    assert result["table_count"] == 1
    assert result["tables"][0]["table"] == "users"


def test_nonexistent_table(temp_db):
    """Test error for nonexistent table."""
    with pytest.raises(ValueError) as exc_info:
        sqlite_schema.run(temp_db, table="nonexistent")
    assert "nonexistent" in str(exc_info.value).lower()


def test_include_row_count(temp_db):
    """Test row count inclusion."""
    # First add some data
    conn = sqlite3.connect(temp_db)
    conn.execute("INSERT INTO users (name, age) VALUES ('Test', 20)")
    conn.commit()
    conn.close()

    result = sqlite_schema.run(temp_db, include_row_count=True)
    users_table = next(t for t in result["tables"] if t["table"] == "users")
    assert users_table["row_count"] == 1


def test_indexes(temp_db):
    """Test index listing."""
    result = sqlite_schema.run(temp_db)
    users_table = next(t for t in result["tables"] if t["table"] == "users")
    # Primary key creates an index - may or may not be listed depending on SQLite version
    assert "indexes" in users_table


def test_view_kind(temp_db):
    """Test that views are identified correctly."""
    result = sqlite_schema.run(temp_db)
    view = next(t for t in result["tables"] if t["table"] == "user_orders")
    assert view["kind"] == "view"


def test_to_dict():
    """Test to_dict method."""
    d = sqlite_schema.to_dict(None)
    assert d["name"] == "sqlite_schema"
    assert d["version"] == "1.0.0"
