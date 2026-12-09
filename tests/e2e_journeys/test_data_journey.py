"""E2E 旅程测试 - 数据分析场景。

测试场景：
- 用户输入"查询 SQLite 中所有表"
- 验证：sqlite_schema skill 被调用
- 用户输入"运行 SELECT * FROM papers LIMIT 10"
- 验证：sqlite_query skill 被调用

说明：sqlite_schema / sqlite_query 属于 B2-B4 批 skill，入口是模块级
`run(db_path=..., ...)`，由 `registry.yaml` 驱动 `SkillRegistry` 加载；
它们不是 `register(router)` 风格，因此不在 `SkillRouterRegistry` 里
（分类仍用 `SkillRouterRegistry.category_for`）。
本文件不再 patch `sqlite_schema.get_schema` / `sqlite_query.execute`
（这两个函数从来不存在），改为在 tmp 里建真 SQLite 库跑真 skill。

运行方式：
    pytest tests/e2e_journeys/test_data_journey.py -v
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

# 与 skills/tests/test_smoke.py 一致：用绝对路径，避免依赖 pytest 的 cwd
SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


@pytest.fixture
def temp_root(tmp_path):
    """创建临时目录用于测试"""
    return tmp_path


@pytest.fixture
def papers_db(temp_root):
    """真 SQLite 库：papers / citations 两张表，papers 3 行。"""
    db_path = temp_root / "test.db"
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE papers (
            id INTEGER PRIMARY KEY,
            title TEXT,
            abstract TEXT,
            year INTEGER
        )
    """)
    cursor.execute("""
        CREATE TABLE citations (
            paper_id INTEGER,
            cited_paper_id INTEGER
        )
    """)
    cursor.executemany(
        "INSERT INTO papers (title, abstract, year) VALUES (?, ?, ?)",
        [
            ("RAG Paper", "Retrieval-augmented generation for knowledge-intensive NLP", 2023),
            ("Transformer Paper", "Attention is all you need", 2017),
            ("BERT Paper", "Pre-training of deep bidirectional transformers", 2018),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


class TestDataJourney:
    """数据分析场景测试"""

    @pytest.mark.e2e_journey
    def test_sqlite_schema_skill_invoked(self, temp_root, papers_db):
        """验证 sqlite_schema skill 被真实调用"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        assert "sqlite_schema" in {s.name for s in registry.list()}

        schema = registry.call("sqlite_schema", db_path=str(papers_db))

        assert schema["table_count"] == 2
        tables = schema["tables"]
        assert len(tables) == 2
        # 真实字段是 "table"（不是 "name"）
        assert [t["table"] for t in tables] == ["citations", "papers"]

        papers = next(t for t in tables if t["table"] == "papers")
        assert papers["kind"] == "table"
        assert [c["name"] for c in papers["columns"]] == ["id", "title", "abstract", "year"]
        assert papers["columns"][0]["pk"] is True
        assert papers["columns"][1]["pk"] is False

    @pytest.mark.e2e_journey
    def test_sqlite_schema_single_table_and_row_count(self, temp_root, papers_db):
        """sqlite_schema 支持单表过滤与行数统计"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        schema = registry.call("sqlite_schema", db_path=str(papers_db),
                               table="papers", include_row_count=True)

        assert schema["table_count"] == 1
        assert schema["tables"][0]["table"] == "papers"
        assert schema["tables"][0]["row_count"] == 3

    @pytest.mark.e2e_journey
    def test_sqlite_query_skill_invoked(self, temp_root, papers_db):
        """验证 sqlite_query skill 被真实调用"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        assert "sqlite_query" in {s.name for s in registry.list()}

        result = registry.call("sqlite_query", db_path=str(papers_db),
                               query="SELECT * FROM papers LIMIT 10")

        assert result["columns"] == ["id", "title", "abstract", "year"]
        assert result["row_count"] == 3
        assert result["truncated"] is False
        assert result["execution_ms"] >= 0
        rows = result["rows"]
        assert len(rows) == 3
        assert rows[0]["title"] == "RAG Paper"
        assert rows[0]["year"] == 2023

    @pytest.mark.e2e_journey
    def test_sqlite_query_rejects_write(self, temp_root, papers_db):
        """sqlite_query 只放行只读语句（skill 的安全边界）"""
        import pytest as _pytest

        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        with _pytest.raises(PermissionError, match="只允许只读语句"):
            registry.call("sqlite_query", db_path=str(papers_db),
                          query="DELETE FROM papers")

    def test_data_journey_full_flow(self, temp_root, papers_db):
        """完整数据分析旅程：查表结构 → 查数据"""
        from skills.registry import SkillRegistry
        from memory.short_term import ShortTermMemory

        session_id = "test_data_session"
        registry = SkillRegistry.from_dir(SKILLS_DIR)

        memory = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 1) 用户查询表结构
        schema = registry.call("sqlite_schema", db_path=str(papers_db))

        assert schema["table_count"] >= 1
        assert "papers" in [t["table"] for t in schema["tables"]]

        # 2) 存储表结构
        memory.set("db_schema", schema)

        # 3) 用户查询数据
        query_result = registry.call("sqlite_query", db_path=str(papers_db),
                                     query="SELECT * FROM papers LIMIT 10")

        assert query_result["row_count"] >= 1
        data = query_result["rows"]

        # 4) 存储查询结果
        memory.set("query_result", data)

        # 5) 验证
        saved_schema = memory.get("db_schema")
        assert "tables" in saved_schema
        assert "papers" in [t["table"] for t in saved_schema["tables"]]

        saved_data = memory.get("query_result")
        assert len(saved_data) >= 1
        assert saved_data[0]["title"] == "RAG Paper"

        # schema 里声明的列和 query 返回的列对得上
        papers_cols = next(t for t in saved_schema["tables"] if t["table"] == "papers")
        assert [c["name"] for c in papers_cols["columns"]] == query_result["columns"]

    def test_sqlite_skills_category(self, temp_root):
        """验证 SQLite 相关 skills 分类正确"""
        from skills.router_registry import SkillRouterRegistry

        registry = SkillRouterRegistry()
        registry.scan()

        # 验证 sqlite_* 属于 data 分类
        assert registry.category_for("sqlite_schema") == "data"
        assert registry.category_for("sqlite_query") == "data"

    def test_data_skills_registered(self, temp_root):
        """验证所有数据相关 skills 已注册"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        registered = {s.name for s in registry.list()}

        expected_skills = [
            "sqlite_query", "sqlite_schema",
            "postgres_query", "postgres_inspect",
            "mysql_query", "mysql_schema",
            "duckdb_query", "duckdb_export",
        ]
        for skill in expected_skills:
            assert skill in registered, f"{skill} should be registered"

    def test_sqlite_integration_with_real_db(self, temp_root):
        """直接调 skill 模块的 run()，绕开 registry，验证真实返回结构"""
        import skills.data.sqlite_query as sqlite_query_mod
        import skills.data.sqlite_schema as sqlite_schema_mod

        db_path = temp_root / "integration.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("""
            CREATE TABLE papers (
                id INTEGER PRIMARY KEY,
                title TEXT,
                abstract TEXT,
                year INTEGER
            )
        """)
        conn.execute("INSERT INTO papers (title, abstract, year) VALUES (?, ?, ?)",
                     ("Test Paper", "Test Abstract", 2024))
        conn.commit()
        conn.close()

        # 真实的 sqlite_schema.run
        schema = sqlite_schema_mod.run(str(db_path))
        assert "papers" in [t["table"] for t in schema["tables"]]
        assert schema["table_count"] == 1

        # 真实的 sqlite_query.run
        result = sqlite_query_mod.run(str(db_path), "SELECT * FROM papers")
        assert result["row_count"] == 1
        assert result["rows"][0]["title"] == "Test Paper"
        assert result["columns"] == ["id", "title", "abstract", "year"]

        # to_dict 暴露的是 skill 元信息
        assert sqlite_schema_mod.to_dict(None)["name"] == "sqlite_schema"
        assert sqlite_query_mod.to_dict(None)["name"] == "sqlite_query"
