"""SQL skill 的降级契约：**查不到就一个数据行都不给**。

## 为什么这批判据整个重写了（2026-10-03）

原来这三个文件的判据是**断言会返回 mock 数据**：

    def test_mock_result():
        result = postgres_query.run('SELECT 1')
        assert 'columns' in result and 'rows' in result
        assert '_warning' in result
        assert 'mock' in result.get('server_version', '').lower()

而产品当时返回的是：

    rows = [{"id":1,"name":"sample_1","value":100}, … 三行]
    row_count = 3
    server_version = "mock"
    _warning = "psycopg2-binary not installed, returning mock data"

**判据把「编造实验数据」钉成了预期行为。** 两条理由说明为什么必须改：

1. **项目底线**：降级要显式标注、绝不显示假数据。科研工具在查不到时
   返回**长得像查询结果的假行**，那三行会顺着报告流进结论、
   变成「实验数据」。抛异常或返回空都比它好。
2. **`_warning` 绕过了引擎的检测**：信号写在带下划线的 `_warning` 里，
   而 `workflows/engine.py::_ERROR_KEYS` 是
   `("error","errors","write_error","warning","warnings")` ——
   **下划线开头一个都不匹配** ⇒ 步骤判 `ok`。
   （同族的 `postgres_inspect.py:78,85` 做对了，返回 `{"error": …}`。）

新判据不是「把断言反过来」而已 —— 它比原来**更强**：
原来只检查「有个警告键」，现在检查三件事：

  ① `rows` 真的为空、`row_count` 为 0（不给假行）
  ② 有**引擎认得的** `error` 键（不是 `_warning`）
  ③ `_classify_result` 判 **failed** 而不是 ok（真的能被引擎接住）
"""
import pytest

from skills.data import mysql_query, postgres_query
from workflows.engine import _classify_result    

_FABRICATED = "sample_1"   # 编造行里的特征值，任何一条真数据都不会长这样


def _assert_honest(result, label):
    """三个 skill 共用的降级契约。"""
    assert not (result.get("rows") or []), \
        "%s 在不可用时返回了数据行：%r" % (label, result.get("rows"))
    assert result.get("row_count") == 0, \
        "%s 报了 row_count=%r 但一行都没给" % (label, result.get("row_count"))
    assert "error" in result, \
        "%s 没有 error 键（只有下划线开头的键是**绕过了**引擎检测）" % label
    assert "_warning" not in result, \
        "%s 仍在用 _warning —— 它不匹配 engine._ERROR_KEYS" % label
    state, _msg = _classify_result(result)
    assert state == "failed", \
        "%s 被引擎判成 %r —— 不可用却看起来成功了" % (label, state)


# ────────────────────────── postgres_query ──────────────────────────

def test_pg_没装驱动时不给任何数据行():
    _assert_honest(postgres_query.run("SELECT 1"), "postgres_query")


def test_pg_没有DSN时不给任何数据行(monkeypatch):
    monkeypatch.delenv("PG_DSN", raising=False)
    _assert_honest(postgres_query.run("SELECT * FROM users"), "postgres_query")


def test_pg_max_rows再小也不给数据行(monkeypatch):
    """`max_rows=2` 以前会返回 2 行**编造**数据。
    现在行数与 max_rows 无关 —— 可用性不该由截断参数决定。"""
    monkeypatch.delenv("PG_DSN", raising=False)
    r = postgres_query.run("SELECT * FROM users", max_rows=2)
    assert r.get("rows") == [] and r.get("row_count") == 0, r


def test_pg_返回里不含任何编造特征值():
    r = postgres_query.run("SELECT 1")
    assert _FABRICATED not in repr(r), \
        "返回值里出现了编造行的特征值 %r" % _FABRICATED


def test_pg_to_dict():
    d = postgres_query.to_dict(None)
    assert d["name"] == "postgres_query"
    assert d["version"] == "1.0.0"


# ────────────────────────── mysql_query ──────────────────────────

def test_mysql_没装驱动时不给任何数据行():
    _assert_honest(mysql_query.run("SELECT 1"), "mysql_query")


def test_mysql_没有DSN时不给任何数据行(monkeypatch):
    monkeypatch.delenv("MYSQL_DSN", raising=False)
    _assert_honest(mysql_query.run("SELECT * FROM users"), "mysql_query")


def test_mysql_max_rows再小也不给数据行(monkeypatch):
    monkeypatch.delenv("MYSQL_DSN", raising=False)
    r = mysql_query.run("SELECT * FROM users", max_rows=2)
    assert r.get("rows") == [] and r.get("row_count") == 0, r


def test_mysql_返回里不含任何编造特征值():
    r = mysql_query.run("SELECT 1")
    assert _FABRICATED not in repr(r)


def test_mysql_to_dict():
    d = mysql_query.to_dict(None)
    assert d["name"] == "mysql_query"
    assert d["version"] == "1.0.0"


# ─────────────────── 三个 SQL skill 的跨技能一致性 ───────────────────

@pytest.mark.parametrize("mod,name,args", [
    (postgres_query, "postgres_query", ("SELECT 1",)),
    (mysql_query, "mysql_query", ("SELECT 1",)),
])
def test_两个SQL引擎的降级形状完全一致(mod, name, args):
    """两个 skill 各自演化，形状很容易分叉。
    形状分叉 = 有人的调用方只对其中一个生效。"""
    r = mod.run(*args)
    assert set(r) >= {"error", "columns", "rows", "row_count", "unavailable"}, \
        "%s 的降级形状缺键：%s" % (name, sorted(r))
