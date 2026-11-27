"""ledger skill — 个人账本模型与报表。"""
from __future__ import annotations

import calendar
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "ledger"
SKILL_VERSION = "1.0.0"

CATEGORIES = [
    "餐饮", "交通", "购物", "居住", "通讯", "医疗", "教育", "娱乐",
    "人情", "旅行", "宠物", "其他支出", "工资", "奖金", "投资收益", "其他收入",
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    date       TEXT    NOT NULL,
    amount_cents INTEGER NOT NULL,
    direction  TEXT    NOT NULL CHECK (direction IN ('expense', 'income', 'transfer')),
    category   TEXT    NOT NULL,
    account    TEXT    NOT NULL DEFAULT 'default',
    note       TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL DEFAULT (datetime('now')),
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date);
CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category);
"""

_EXCLUDED_FROM_PNL = ("transfer",)
_MONTH_PATTERN = r"^\d{4}-\d{2}$"


def _connect(db_path: str) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _validate(entry: Dict[str, Any]) -> Dict[str, Any]:
    """校验并归一化单条账目；金额统一换算成分为单位。"""
    category = str(entry.get("category", "")).strip()
    if category not in CATEGORIES:
        raise ValueError(f"unknown category {category!r}; valid: {', '.join(CATEGORIES)}")
    direction = entry.get("direction", "expense")
    if direction not in ("expense", "income", "transfer"):
        raise ValueError(f"invalid direction: {direction!r}")
    amount = float(entry.get("amount", 0))
    if amount <= 0:
        raise ValueError("amount must be positive (use direction to express the sign)")
    return {
        "date": str(entry["date"]),
        "amount_cents": int(round(amount * 100)),
        "direction": direction,
        "category": category,
        "account": str(entry.get("account", "default")),
        "note": str(entry.get("note", "")),
    }


def add(db_path: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    """记一笔账，返回新条目的 id 与回显金额（元）。"""
    row = _validate(entry)
    with _connect(db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO transactions (date, amount_cents, direction, category, account, note) "
            "VALUES (:date, :amount_cents, :direction, :category, :account, :note)",
            row,
        )
        return {
            "entry_id": int(cursor.lastrowid),
            "amount_yuan": row["amount_cents"] / 100,
            "category": row["category"],
            "date": row["date"],
        }


def add_batch(db_path: str, entries: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """批量导入；整批同事务，任一条非法则全部回滚。"""
    rows = [_validate(e) for e in entries]
    with _connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO transactions (date, amount_cents, direction, category, account, note) "
            "VALUES (:date, :amount_cents, :direction, :category, :account, :note)",
            rows,
        )
    return {"inserted": len(rows), "categories": sorted({r["category"] for r in rows})}


def update(db_path: str, entry_id: int, patch: Dict[str, Any]) -> Dict[str, Any]:
    """局部更新；金额字段重新做分单位换算。"""
    fields, values = [], []
    if "amount" in patch:
        fields.append("amount_cents = ?")
        values.append(int(round(float(patch["amount"]) * 100)))
    for key in ("date", "direction", "category", "account", "note"):
        if key in patch:
            if key == "category" and patch[key] not in CATEGORIES:
                raise ValueError(f"unknown category {patch[key]!r}")
            fields.append(f"{key} = ?")
            values.append(str(patch[key]))
    if not fields:
        raise ValueError("patch must contain at least one field")
    values.append(int(entry_id))
    with _connect(db_path) as conn:
        cursor = conn.execute(
            f"UPDATE transactions SET {', '.join(fields)} WHERE id = ? AND deleted_at IS NULL",
            values,
        )
    return {"updated": int(cursor.rowcount)}


def delete(db_path: str, entry_id: int) -> Dict[str, Any]:
    """软删除。"""
    with _connect(db_path) as conn:
        cursor = conn.execute(
            "UPDATE transactions SET deleted_at = datetime('now') WHERE id = ? AND deleted_at IS NULL",
            (int(entry_id),),
        )
    return {"deleted": int(cursor.rowcount)}


def query(db_path: str, filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按条件查询未删除的账目。"""
    filters = filters or {}
    where = ["deleted_at IS NULL"]
    params: List[Any] = []
    if filters.get("date_from"):
        where.append("date >= ?"), params.append(str(filters["date_from"]))
    if filters.get("date_to"):
        where.append("date <= ?"), params.append(str(filters["date_to"]))
    for key in ("category", "direction", "account"):
        if filters.get(key):
            where.append(f"{key} = ?"), params.append(str(filters[key]))
    if filters.get("keyword"):
        where.append("note LIKE ?"), params.append(f"%{filters['keyword']}%")

    with _connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM transactions WHERE {' AND '.join(where)} ORDER BY date DESC, id DESC LIMIT 500",
            params,
        ).fetchall()

    entries = [
        {
            "entry_id": r["id"],
            "date": r["date"],
            "amount": r["amount_cents"] / 100,
            "direction": r["direction"],
            "category": r["category"],
            "account": r["account"],
            "note": r["note"],
        }
        for r in rows
    ]
    total = sum(e["amount"] * (1 if e["direction"] == "income" else -1) for e in entries)
    return {"entries": entries, "total_amount": round(total, 2), "count": len(entries)}


# ── 报表功能 ─────────────────────────────────────────────────────────────


def _days_in_month(month: str) -> int:
    year, mon = (int(part) for part in month.split("-"))
    return calendar.monthrange(year, mon)[1]


def _shift_month(month: str, delta: int) -> str:
    year, mon = (int(part) for part in month.split("-"))
    index = (year * 12 + mon - 1) + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def monthly_report(db_path: str, month: str, top_n: int = 10) -> Dict[str, Any]:
    """月度收支汇总 + 分类占比 + Top 支出。"""
    if not re.match(_MONTH_PATTERN, month):
        raise ValueError(f"month must be YYYY-MM, got {month!r}")

    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM transactions WHERE deleted_at IS NULL AND substr(date, 1, 7) = ?",
            (month,),
        ).fetchall()

    income = sum(r["amount_cents"] for r in rows if r["direction"] == "income") / 100
    expense = sum(r["amount_cents"] for r in rows if r["direction"] == "expense") / 100
    days = max(_days_in_month(month), 1)

    by_category: Dict[str, float] = {}
    for row in rows:
        if row["direction"] in _EXCLUDED_FROM_PNL:
            continue
        signed = row["amount_cents"] / 100 * (1 if row["direction"] == "income" else -1)
        by_category[row["category"]] = by_category.get(row["category"], 0.0) + signed

    expense_rows = sorted(
        (r for r in rows if r["direction"] == "expense"),
        key=lambda r: r["amount_cents"],
        reverse=True,
    )
    return {
        "period": month,
        "income": round(income, 2),
        "expense": round(expense, 2),
        "balance": round(income - expense, 2),
        "savings_rate_pct": round((income - expense) / income * 100, 2) if income else None,
        "daily_average_expense": round(expense / days, 2),
        "categories": sorted(
            ({"category": k, "amount": round(abs(v), 2)} for k, v in by_category.items()),
            key=lambda item: item["amount"],
            reverse=True,
        ),
        "top_expenses": [
            {"date": r["date"], "amount": r["amount_cents"] / 100,
             "category": r["category"], "note": r["note"]}
            for r in expense_rows[: int(top_n)]
        ],
        "transaction_count": len(rows),
    }


def category_breakdown(db_path: str, month: str, group_by: str = "category") -> Dict[str, Any]:
    """分类/账户维度的占比与环比。"""
    current = monthly_report(db_path, month)
    previous_month = _shift_month(month, -1)
    previous = monthly_report(db_path, previous_month)
    prev_map = {item["category"]: item["amount"] for item in previous["categories"]}

    total = sum(item["amount"] for item in current["categories"]) or 1.0
    items = []
    for item in current["categories"]:
        prior = prev_map.get(item["category"], 0.0)
        items.append({
            **item,
            "share_pct": round(item["amount"] / total * 100, 2),
            "mom_pct": round((item["amount"] - prior) / prior * 100, 2) if prior else None,
        })
    return {
        "period": month,
        "compare_to": previous_month,
        "group_by": group_by,
        "categories": items,
        "total_expense": round(total, 2),
    }


def trend(db_path: str, months: int = 12, end_month: Optional[str] = None) -> Dict[str, Any]:
    """最近 N 个月的收入/支出/结余序列。"""
    end = end_month or datetime.now().strftime("%Y-%m")
    series = []
    for offset in range(int(months) - 1, -1, -1):
        month = _shift_month(end, -offset)
        report = monthly_report(db_path, month)
        series.append({
            "month": month,
            "income": report["income"],
            "expense": report["expense"],
            "balance": report["balance"],
        })
    return {"months": series, "end_month": end}


# ── 主入口 ─────────────────────────────────────────────────────────────


def run(
    action: str,
    db_path: str = "data/ledger.db",
    entry: Optional[Dict[str, Any]] = None,
    entries: Optional[Sequence[Dict[str, Any]]] = None,
    entry_id: Optional[int] = None,
    patch: Optional[Dict[str, Any]] = None,
    filters: Optional[Dict[str, Any]] = None,
    month: Optional[str] = None,
    top_n: int = 10,
    group_by: str = "category",
    months: int = 12,
    end_month: Optional[str] = None,
) -> Dict[str, Any]:
    """统一入口。"""
    if action == "add":
        return add(db_path, entry)
    if action == "add_batch":
        return add_batch(db_path, entries)
    if action == "update":
        return update(db_path, entry_id, patch)
    if action == "delete":
        return delete(db_path, entry_id)
    if action == "query":
        return query(db_path, filters)
    if action == "monthly_report":
        return monthly_report(db_path, month, top_n)
    if action == "category_breakdown":
        return category_breakdown(db_path, month, group_by)
    if action == "trend":
        return trend(db_path, months, end_month)
    raise ValueError(f"unknown action: {action}")


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.monthly_report", lambda **kw: monthly_report(kw.pop("db_path"), kw.pop("month"), kw.pop("top_n", 10)))
    router.register(f"{SKILL_NAME}.category_breakdown", lambda **kw: category_breakdown(kw.pop("db_path"), kw.pop("month"), kw.pop("group_by", "category")))
    router.register(f"{SKILL_NAME}.trend", lambda **kw: trend(kw.pop("db_path"), kw.pop("months", 12), kw.pop("end_month")))
