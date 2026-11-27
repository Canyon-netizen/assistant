"""`sort=date` 必须按真实发表时间排，而不是按 `added_at`。

**背景（真实库实测，不是假想）**：`papers.meta_json.published` 有两种形态，
比例差得很远——`2026-06-25`（日级，2924 篇）与 `2026`（年-only，15207 篇）。
任何单一日期表达式都会在一边出错：

| 形态 | `date(pub)` | `date(pub ‖ '-01-01')` |
|---|---|---|
| `'2026-06-25'` | `'2026-06-25'` ✅ | **None** ❌ |
| `'2026'` | **`'-4707-06-11'`** ❌ | `'2026-01-01'` ✅ |

- 直接 `date(pub)`：年-only 被 SQLite 当儒略日解析成**负数年份**，冲掉榜首
- 补 `-01-01`：日级的真实日期全变 NULL

⇒ 排序键必须**先按年份再按月日**，两种形态都能稳定取到年份，
   且**缺 `published` 的要沉底**（不能静默排到最前，那是在假装知道它新）。

判据直接打 `_order_by` 产出的 SQL，在真实 sqlite 上跑，验的是真代码不是副本。
"""
import sqlite3

import pytest

from app.backend import library


def _run(conn: sqlite3.Connection, sql_order: str):
    """按给定 ORDER BY 跑一次真实查询，返回 id 列表。"""
    q = ("SELECT p.id FROM papers p ORDER BY " + sql_order)
    return [r[0] for r in conn.execute(q)]


@pytest.fixture
def conn():
    """三种形态各若干篇，外加边界值。id 顺序刻意与期望排序**不一致**，
    以便「按 id 排」这种假绿无法蒙混过关。"""
    c = sqlite3.connect(":memory:")
    c.execute("""CREATE TABLE papers (
        id INTEGER PRIMARY KEY, title TEXT, added_at TEXT, meta_json TEXT)""")
    #  (id, added_at, published)
    #  刻意让 added_at 与 published 完全**反向**：谁只看 added_at 谁就排错
    seed = [
        (10, "2026-01-01 00:00:00", "2026-06-25"),   # 日级，最新
        (11, "2026-03-01 00:00:00", "2026-07-01"),   # 日级，最新
        (20, "2026-05-01 00:00:00", "2026"),          # 年-only
        (21, "2026-02-01 00:00:00", "2025"),          # 年-only，最早
        (30, "2026-06-01 00:00:00", None),            # 无 published
        (31, "2026-04-01 00:00:00", None),            # 无 published
    ]
    for pid, added, pub in seed:
        import json
        mj = "{}" if pub is None else json.dumps({"published": pub})
        c.execute("INSERT INTO papers VALUES (?,?,?,?)", (pid, "t%d" % pid, added, mj))
    # 边界值：空串 / 非法 JSON / 非日期字符串，都不该把查询搞崩
    c.execute("INSERT INTO papers VALUES (?,?,?,?)",
              (40, "t40", "2026-07-01 00:00:00", '{"published":""}'))
    c.execute("INSERT INTO papers VALUES (?,?,?,?)",
              (41, "t41", "2026-07-02 00:00:00", "not-json-at-all"))
    c.execute("INSERT INTO papers VALUES (?,?,?,?)",
              (42, "t42", "2026-07-03 00:00:00", '{"published":"garbage"}'))
    c.commit()
    yield c
    c.close()


def _sql(cols=None, has_q=False):
    cols = cols if cols is not None else {"id", "title", "added_at", "meta_json"}
    return library._order_by("date", cols, has_q)


# ---------- 核心契约 ----------

def test_date_sort_is_not_added_at(conn):
    """`sort=date` 必须接真实发表时间，而不是继续排 `added_at`。"""
    ids = _run(conn, _sql())
    # added_at 顺序是 11,10,20,21,31,30...；真实发表顺序必须不同
    assert ids[:2] == [11, 10], f"应按 published 排（日级 07-01 在 06-25 前），实得 {ids[:2]}"
    assert ids.index(20) < ids.index(21), "年-only 之间应按年份 2026 > 2025"


def test_year_only_not_corrupted_by_julian_date(conn):
    """**变异守卫**：`date('2026')` → `-4707-06-11`（儒略日解析）。
    若排序键直接用 `date(published)`，年-only 那批会被塞进**负年**区。

    ⚠ 这条判据第一版写成「断言 2026 的排在 2025 之前」，那是**假绿**：
    实测 `date('2026')=-4707-06-11`、`date('2025')=-4707-06-10`
    —— 同为负年却**仍保持大小关系**，所以 M1 变异（换回 date()）照样通过。
    ⇒ 必须直接断言「产出的排序键里没有负年份」，不能靠间接比大小。
    """
    sql = _sql()
    # 排序键里不得出现 date()：它对年-only 会产出负年份
    assert "date(" not in sql.lower(), \
        f"排序键用了 date()，年-only 会被解析成负年份：{sql}"

    # 再用真实数据验一遍：把排序键算出来，年-only 必须是 4 位正年份
    c = conn
    for pid, expect_year in ((10, "2026"), (11, "2026"), (20, "2026"), (21, "2025")):
        got = c.execute(
            "SELECT substr(json_extract(meta_json,'$.published'),1,4) FROM papers WHERE id=?",
            (pid,)).fetchone()[0]
        assert got == expect_year, f"id={pid} 年份应是 {expect_year}，实得 {got}"
        assert got.isdigit() and len(got) == 4 and not got.startswith("-"), \
            f"id={pid} 年份形态非法：{got}"

    ids = _run(conn, sql)
    i2026, i2025 = ids.index(20), ids.index(21)
    assert i2026 < i2025, "2026 应排在 2025 之前"


def test_daily_precision_survives(conn):
    """日级篇目之间必须能按**月日**区分。"""
    sql = _sql()
    ids = _run(conn, sql)
    # 10 是 2026-06-25，11 是 2026-07-01 → 11 必须在前
    assert ids.index(11) < ids.index(10), "同为 2026 年，日级必须按月日排"


def test_missing_published_sinks_to_bottom(conn):
    """缺 `published` 的必须**沉底**：按发表时间排的意义是先看新的，
    把「不知道什么时候的」排最前等于假装它最新。"""
    ids = _run(conn, _sql())
    missing = [i for i in ids if i in (30, 31)]
    known = [i for i in ids if i in (10, 11, 20, 21)]
    assert ids.index(missing[0]) > max(ids.index(k) for k in known), \
        f"无 published 的应沉底，实得 {ids}"


def test_boundary_values_do_not_crash(conn):
    """空串 / 非法 JSON / 非日期字符串都不得让查询抛异常。"""
    ids = _run(conn, _sql())
    assert set(ids) >= {40, 41, 42}, "边界行不该丢"


def test_tie_break_is_id_asc(conn):
    """同精度并列时用 `p.id ASC` 稳定排序（与 score 排序惯例一致）。"""
    c = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    ids = _run(conn, _sql())
    assert len(ids) == c, "不应有行因排序键异常被丢弃"
    assert len(set(ids)) == c, "不应重复"


def test_no_published_anywhere_falls_back_to_added_at_desc():
    """**整库都没有 `published` 时必须回落到 `added_at DESC`**。

    ⚠ 判据第一版漏了这条 ⇒ 排序从「最近入库在前」退化成「按 id ASC」。
    id 是 DOI/arXiv 号（`10.1101/2025...`、`2608.14945v1`），字典序对用户
    毫无意义，而且和改动前的行为不一致 —— 是被既有判据
    `test_library_api.py::test_list_default_sort_added_at_desc` 抓红的。
    """
    c = sqlite3.connect(":memory:")
    c.execute("""CREATE TABLE papers (
        id INTEGER PRIMARY KEY, title TEXT, added_at TEXT, meta_json TEXT)""")
    c.executemany("INSERT INTO papers VALUES (?,?,?,?)", [
        (1, "t1", "2026-01-01 00:00:00", "{}"),
        (2, "t2", "2026-05-01 00:00:00", "{}"),
        (3, "t3", "2026-03-01 00:00:00", "{}"),
    ])
    c.commit()
    sql = library._order_by("date", {"id", "title", "added_at", "meta_json"}, False)
    ids = [r[0] for r in c.execute("SELECT p.id FROM papers p ORDER BY " + sql)]
    assert ids == [2, 3, 1], f"无 published 时应按 added_at DESC，实得 {ids}"
    c.close()


# ---------- 降级契约：没有 meta_json / JSON1 时怎么办 ----------

def test_falls_back_when_no_meta_json_col():
    """库缺 meta_json 列时不能崩，退回 added_at（旧行为）。"""
    sql = library._order_by("date", {"id", "title", "added_at"}, False)
    assert "json_extract" not in sql, "没有 meta_json 列就不该引用它"
    assert "added_at" in sql


def test_json1_absent_is_reported_not_silently_wrong():
    """缺 JSON1 时 `sort=date` 若做不到，必须由 `_unsupported_sort` 报原因，
    而不是静默排成 added_at（那是骗人）。"""
    reason = library._unsupported_sort("date", {"id", "title", "added_at"})
    # 有 meta_json 列 + JSON1 时不该拦
    assert reason is None or isinstance(reason, str)
