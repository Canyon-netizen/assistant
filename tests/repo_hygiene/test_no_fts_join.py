#!/usr/bin/env python3
# tests/repo_hygiene/test_no_fts_join.py
#
# 为什么需要**结构**守卫而不是功能测试
#
# `chunks_fts` 是 FTS5 虚表，`chunk_id` 声明成 UNINDEXED，所以
#     chunks LEFT JOIN chunks_fts ON f.chunk_id = c.id
# 对 chunks 的每一行都要全扫一遍 FTS 索引 ⇒ O(n²)。
# 实测（全文回填后的真实库 51124 块）：280 秒未完成，命令被超时杀掉。
# `NOT IN` / `NOT EXISTS` 两种替代写法在同一个库上同样挂死，已实测。
# 正确写法是 `db.fts_orphan_count()` —— 两列各读一次在 Python 里比，0.04s。
#
# 为什么功能测试抓不住：现有用例的夹具只有 2~4 个块，O(n²) 在那个规模
# 是**瞬时**的 —— 实测把 LEFT JOIN 放回去，全部 447 条照样绿。
# 规模是唯一变量，而测试不该为了抓它而造 5 万行。
# ⇒ 结构守卫是这里唯一诚实的手段。
#
import ast
import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

TARGETS = [
    _ROOT / "scripts" / "papers" / "rechunk_fulltext.py",
    _ROOT / "scripts" / "papers" / "rechunk_sections.py",
]
# 还要覆盖任何其它可能写出同样 SQL 的地方：全仓扫一遍。
SCAN_ROOTS = [_ROOT / "scripts", _ROOT / "db", _ROOT / "indexer", _ROOT / "app"]

# ⚠ 断言「源码里不许有某串」的头号敌人是**注释和文档字符串**：
#   本文件要禁的那段 SQL 在解释性注释里**必然**会被原样引用
#   （`db.fts_orphan_count` 的 docstring 就把错误写法连同 280 秒实测一起记着）。
#   沿用 tests/ci/test_workflow_hardening.py 的 `_code_lines`（剥整行 `#` 注释），
#   再补一层 **`ast` 剥 docstring** —— 只靠剥 `#` 不够，本仓大量说明写在 docstring 里。

def _docstring_lines(src: str):
    """这份源码里所有 docstring 占用的行号。"""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    行 = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            d = ast.get_docstring(node, clean=False)
            if d is None:
                continue
            # docstring 是 Expr 节点的第一行；用它在源码里的实际范围
            ds = node.body[0]
            for ln in range(ds.lineno, (ds.end_lineno or ds.lineno) + 1):
                行.add(ln)
    return 行


def _code_lines(src: str):
    """只保留真正会执行的代码行（整行注释与 docstring 均除外）。"""
    免检 = _docstring_lines(src)
    for i, line in enumerate(src.splitlines(), 1):
        s = line.strip()
        if s.startswith("#") or not s or i in 免检:
            continue
        yield line


# 归一化：SQL 可能被拆成多行字符串拼接，这里先把换行和多余空白压掉
def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip().lower()


def _危险(line_n: str) -> bool:
    """这一行是不是「拿未索引的 chunk_id 去连接虚表」。

    ⚠ 判据为什么不是「出现 join chunks_fts 就算」：
    `app/backend/library.py` 里有 `JOIN chunks_fts f ON f.paper_id = p.id`，
    那是**由 MATCH 驱动**的（FTS 先用索引找出命中行，再按 papers 主键回连），
    实测正常。而危险的是把真实表 `chunks` 放在外层、拿虚表的
    `UNINDEXED` 列 `chunk_id` 做连接 —— 虚表没有可查找的 B 树，
    只能对每一行全扫一遍 ⇒ O(n²)。
    """
    if "chunks_fts" not in line_n:
        return False
    if "join" not in line_n:
        return False
    # 连接键用了未索引的 chunk_id ⇒ 危险
    return ("chunk_id=" in line_n or "chunk_id =" in line_n
            or "f.chunk_id" in line_n)



@pytest.mark.parametrize("path", TARGETS, ids=lambda p: p.name)
def test_自检不许拿chunks去join虚表(path):
    for line in _code_lines(path.read_text(encoding="utf-8")):
        n = _norm(line)
        if _危险(n):
            pytest.fail(
                "%s 里出现了 chunks JOIN chunks_fts：chunks_fts 是 FTS5 虚表、"
                "chunk_id 是 UNINDEXED 列，这个 JOIN 是 O(n²)。"
                "实测 51124 块时 280 秒没跑完。改用 db.fts_orphan_count()。\n"
                "    %s" % (path.name, line.strip()))


@pytest.mark.parametrize("path", TARGETS, ids=lambda p: p.name)
def test_自检不许用NOT_IN或NOT_EXISTS代替(path):
    """这两种写法实测同样挂死（SQLite 对虚表逐行重扫，不物化子查询）。"""
    for line in _code_lines(path.read_text(encoding="utf-8")):
        n = _norm(line)
        if "not in (select chunk_id from chunks_fts)" in n \
                or "not exists" in n and "chunks_fts" in n:
            pytest.fail(
                "%s 里用了 NOT IN / NOT EXISTS 对 chunks_fts 做存在性判断，"
                "实测在 51124 块上同样挂死。改用 db.fts_orphan_count()。\n"
                "    %s" % (path.name, line.strip()))


def test_共用的孤儿检查函数存在且被两个脚本都用了():
    """守卫不能只禁写法，还要确认**正确写法真的在那儿**。

    上一条家族的经验：检查器坏掉时的表现和它该防的情况一模一样。
    """
    from db import fts_ghost_count, fts_orphan_count
    assert callable(fts_orphan_count) and callable(fts_ghost_count)
    for p in TARGETS:
        src = p.read_text(encoding="utf-8")
        assert "fts_orphan_count(conn)" in src, \
            "%s 没有调用 db.fts_orphan_count()" % p.name


def test_全仓扫一遍_别处也没写这个JOIN():
    """TARGETS 是已知的两处；这里防的是**第三处**悄悄长出来。"""
    命中 = []
    for root in SCAN_ROOTS:
        for p in root.rglob("*.py"):
            if "tests" in p.parts or p in TARGETS:
                continue
            try:
                src = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for line in _code_lines(src):
                if _危险(_norm(line)):
                    命中.append((p, line.strip()))
    assert not 命中, "以下位置也在拿 chunks JOIN chunks_fts（虚表 ⇒ O(n²)）：%s" % 命中
