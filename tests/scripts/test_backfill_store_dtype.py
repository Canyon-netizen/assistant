# -*- coding: utf-8 -*-
"""`tests/scripts/test_backfill_store_dtype.py` —— `--store-dtype` 不许是**死开关**

## 为什么要有这个文件（2026-10-12 实测发现）

全量正文回填会产生约 **57 万条**新向量。而 `pack(vec)` 的默认是 **fp32**，
`backfill_embeddings.py` **原来根本没有精度开关** ⇒ 那 3.4 小时的向量回填
会**一条不落地全写成 fp32**。

⚠⚠ 实测空间代价（本库 `page_size=8192`，`dbstat` 按 `pagetype` 量）：

    embeddings 表 326707 页 / 369597 行 ⇒ **1.13 行/页**
    推得：fp32 行 ≈ 1 行/页（一条 4KB 向量独占一整页 8192B）
          fp16 行 ≈ 3.9 行/页（一行约 2070B）

    ⇒ 57 万条走 fp32 ≈ 570000 × 8192 = **4.44 GB**
      57 万条走 fp16 ≈ 570000/3.9 × 8192 = **1.14 GB**
      ⇒ 差 **3.3 GB**

⚠⚠⚠ 而「每页 1 行」这件事**根本不是 fp32 的固有属性**：
`scripts/papers/migrate_embeddings_fp16.py` 的 docstring 早就记了同一个坑——
在 **4K 页**的库上 fp16 也只省 5%（两行 2070B 塞不进一页）；
**换 8K 页**才见收益。本库已经是 8K 页 ⇒ 收益是可用的。

## 精度代价**不是拍脑袋**

`core/embed_codec.py` 顶部记着实测：8 条查询 top-10 重合 **1.00**，
余弦漂移最大 **1.51e-05**，预登记阈值 1e-3（低两个数量级，非擦边）。
读路径靠 **`len(blob)` 无歧义判精度**（`dim*4` = fp32 / `dim*2` = fp16），
**没有 dtype 列** ⇒ 存量行不用重算、混存期间完全可读。

## 本文件盯的三件事

① **默认逐字节不变**（不传开关仍是 fp32）—— 这是「加开关」不等于「改行为」
② **开关真的接到了写库那一步**（⚠ 解析了不等于用上了 —— 死开关本项目栽过）
③ **写进去的东西读得回来**，且与存量 fp32 行**同库共存**

## ⚠⚠⚴ ② 第一版**恒绿，而开关确实是死的**（2026-10-15 实测并修）

第二版的守卫只解析 `_flush` **一个函数**的语法树。单块兜底重试那条路
（批失败时逐块重试，写 `pack(v)` 无 dtype）在**另一个函数**里
⇒ 用户传 `--store-dtype fp16`，重试出来的块仍落成 fp32，
而脚本**自检四项全绿、退出码 0**。

⚠⚠ 这与本文件开头写的警告是同一个病：
「死开关本项目栽过」—— 当时只修了**出现过的那个**调用点，
没把「怎么保证下一个不再漏」变成结构。

⇒ 现由 `test_D3c_模块内每处写库的pack都必须接开关` 兜住：
扫**整个模块**而不是按函数圈定 ⇒ 新加写路径时绕不过去。

⚠⚠ **可复用的判别式**：
> ⚠ 守卫**圈定范围**的那一刻，就决定了它能漏多少。
> 只按「已知出问题的那个函数」圈 ⇒ 下一个写路径必然漏。
> ⇒ **能扫全模块就扫全模块**，把「找漏」交给 AST 而不是靠记忆。
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"


@pytest.fixture(scope="module")
def m():
    spec = importlib.util.spec_from_file_location("_be_dtype", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_be_dtype"] = mod
    spec.loader.exec_module(mod)
    return mod


def _codec():
    import core.embed_codec as c
    return c


def _db(tmp_path, name="papers.db"):
    conn = sqlite3.connect(str(tmp_path / name))
    conn.execute("PRAGMA page_size=8192")      # 与真库一致
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, "
                 "dim INTEGER NOT NULL, vector BLOB, model TEXT)")
    conn.commit()
    return conn


# ── ① 默认逐字节不变（读**真**解析器，不许复刻）──────────────────────

def _store_dtype_arg():
    """从**真脚本**的语法树里取出 `--store-dtype` 那条 add_argument。

    ⚠⚠ 第一版这里写的是「在测试里再搭一个 argparse，只带 --store-dtype」
    再测它 —— 那是**复刻**，不是被测对象。
    本项目栽过同款：`backfill_proceedings.py::select_candidates` 当初抽出来
    正是因为「判据在测试里复刻一遍同样的 SQL ⇒ 把 LIKE 拼错这类变异
    判据完全看不见」。
    ⚠ 而且复刻品有个致命的假绿灯：**真脚本里压根没这个开关时，
      这条照样绿。**
    ⇒ 这里直接读 `scripts/papers/backfill_embeddings.py` 的语法树。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr == "add_argument"):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) \
                and node.args[0].value == "--store-dtype":
            return node
    return None


def test_D1_默认必须是fp32且真解析器里存在(m):
    """⚠ 加开关 ≠ 改行为。不传 `--store-dtype` 时必须仍是 fp32。

    否则所有既有脚本/习惯用法都会静默换精度 ——
    而精度是一个**应当在报告里可见**的口径，不是默认悄悄变的东西。
    """
    node = _store_dtype_arg()
    assert node is not None, \
        "真脚本里没有 `--store-dtype` ⇒ 这份判据测的是一个不存在的开关"
    kw = {k.arg: k.value for k in node.keywords if k.arg}
    assert "default" in kw, "没写 default ⇒ argparse 默认 None，写库会炸"
    assert kw["default"].value == "fp32", \
        "默认 dtype 变成了 %r ⇒ 不传开关的行为变了" % kw["default"].value
    choices = kw.get("choices")
    assert choices is not None and \
        {c.value for c in choices.elts} == {"fp32", "fp16"}, \
        "choices 没锁成 {fp32, fp16} ⇒ 拼错的值会被默默接受"
    # 双保险：pack 自身的默认值也必须是 fp32
    assert m.pack.__defaults__ == ("fp32",), \
        "pack() 的默认 dtype 变了：%r" % (m.pack.__defaults__,)


def test_D2_help里必须说清默认与收益(m):
    """⚠ 精度是**运维口径** —— 不写在 `--help` 里就等于没有。
    用户只看得到 help，看不到源码。"""
    node = _store_dtype_arg()
    assert node is not None
    kw = {k.arg: k.value for k in node.keywords if k.arg}
    help_txt = kw["help"].value if "help" in kw else ""
    assert "fp32" in help_txt and "fp16" in help_txt, help_txt
    assert "默认" in help_txt, "help 没写哪个是默认：%s" % help_txt


# ── ② 开关真的接到了写库那一步（死开关守卫）──────────────────────────

def test_D3_flush必须把store_dtype传给pack(m):
    """⚠⚠⚠ **死开关守卫**：argparse 认了 `--store-dtype`，可 `_flush` 要是还写死
    `pack(v)`，那这个开关就是纯装饰 —— 用户传了 fp16，库里还是 fp32，
    而**自检（行数/dim/覆盖率/md5）照样全绿、退出码 0**。

    这与本项目反复治的「入库了 ≠ 能用」「判据断言能写进去 ≠ 走了该走的路」同族。
    ⇒ 这里不看运行结果，直接看**语法树**：`pack()` 的第二个实参
      必须是 `args.store_dtype`，不能是常量。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    flush = next(n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == "_flush")
    calls = [n for n in ast.walk(flush)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id == "pack"]
    assert calls, "_flush 里根本没有 pack() 调用"
    bad = [c for c in calls
           if len(c.args) < 2 or not (
               isinstance(c.args[1], ast.Attribute)
               and c.args[1].attr == "store_dtype")]
    assert not bad, \
        ("_flush 里的 pack() 没有接 args.store_dtype（可能是常量或压根没传）"
         "⇒ --store-dtype 是死开关")


def test_D3c_模块内每处写库的pack都必须接开关():
    """⚠⚠⚴ `test_D3` **曾经恒绿，而开关确实是死的**（2026-10-15 实测）。

    `test_D3` 只解析 `_flush` **一个函数**的语法树。而单块兜底重试那条路
    （`INSERT OR REPLACE INTO embeddings … pack(v)`，批失败时逐块重试用）
    在**另一个函数**里，写死 `pack(v)` ⇒ 传了 `--store-dtype fp16`，
    重试出来的块仍然是 fp32。

    ⇒ **「按函数名圈定范围」的守卫天生漏**：再加一条写路径就又漏一条。
    ⇒ 这条改成扫**整个模块**：任何 `pack()` 调用都必须要第二个实参是
      `args.store_dtype`。新加写路径时**想绕过去就会当场判红**。

    ⚠ 这条判据**故意不接受**「这里就是要 fp32」的例外 ——
    真要硬编码精度，得先把 `pack(v, "fp32")` 显式写出来，
    那是可读的、被 review 看得见的，而不是漏掉一个参数。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id == "pack"]
    assert calls, "脚本里根本没有 pack() 调用 ⇒ 判据量的是一个不存在的对象"
    bad = []
    for c in calls:
        ok = len(c.args) >= 2 and isinstance(c.args[1], ast.Attribute) \
            and c.args[1].attr == "store_dtype"
        if not ok:
            bad.append((c.lineno, ast.dump(c)[:90]))
    assert not bad, (
        "这些 pack() 没接 args.store_dtype（行号: 片段）⇒ --store-dtype 对它们是死开关：\n  "
        + "\n  ".join("L%d %s" % (ln, s) for ln, s in bad))


# ── ③ 写进去读得回来，且能与存量 fp32 共存 ──────────────────────────

def test_D3b_fp16写出的行长度是dim乘2(m, tmp_path):
    conn = _db(tmp_path)
    v = [0.5] * 1024
    conn.execute("INSERT OR REPLACE INTO embeddings VALUES (?,?,?,?)",
                 (1, 1024, m.pack(v, "fp16"), "bge-m3"))
    conn.commit()
    L = conn.execute("SELECT LENGTH(vector) FROM embeddings").fetchone()[0]
    assert L == 2048, "dim=1024 的 fp16 应为 2048 字节，实得 %d" % L
    conn.close()


def test_D4_fp32与fp16同库共存且都读得回(m, tmp_path):
    """⚠ 存量 305213 条是 fp32、新写的可以是 fp16 ⇒ **必须能混存**。

    靠 `len(blob)` 判精度（dim*4 / dim*2）⇒ 无歧义、不需要 dtype 列。
    """
    c = _codec()
    conn = _db(tmp_path)
    a = [0.25] * 1024
    b = [0.75] * 1024
    conn.execute("INSERT OR REPLACE INTO embeddings VALUES (?,?,?,?)",
                 (1, 1024, m.pack(a, "fp32"), "bge-m3"))
    conn.execute("INSERT OR REPLACE INTO embeddings VALUES (?,?,?,?)",
                 (2, 1024, m.pack(b, "fp16"), "bge-m3"))
    conn.commit()
    rows = list(conn.execute("SELECT chunk_id, dim, vector, model "
                             "FROM embeddings ORDER BY chunk_id"))
    conn.close()
    assert len(rows) == 2
    dtypes = []
    for _cid, dim, blob, _m in rows:
        dtypes.append(c.blob_dtype(blob, dim))       # 不得抛
        v = c.unpack_np(blob, dim, _np())
        assert v.shape == (1024,), v.shape
        assert v.dtype.name == "float32", v.dtype    # 两种都解成 fp32 供点积用
    assert sorted(dtypes) == ["fp16", "fp32"], dtypes
    # 读回的值应当接近原值（fp16 是**截断存储**，不是换内容）
    for (_cid, _dim, blob, _m), orig, dt in zip(rows, (a, b), dtypes):
        v = c.unpack(blob, 1024)
        drift = max(abs(x - y) for x, y in zip(v, orig))
        tol = 1e-3 if dt == "fp16" else 1e-7
        assert drift < tol, "%s 读回漂移 %g（容差 %g）" % (dt, drift, tol)


def _np():
    import numpy as np
    return np


# ── ④ 省多少：把「省了 4/5」这个说法钉住，不许变成口号 ───────────────

def test_D5_8K页上fp16确实装得下更多行(tmp_path):
    """⚠⚠ 空间收益**依赖页大小**：4K 页上 fp16 也省不到 5%（`migrate_embeddings_fp16.py`
    的 docstring 记着：两行 2070B = 4140 > 4096 ⇒ 仍每行独占一页）。

    ⇒ 这条判据证明「页够大时 fp16 才有效」，防止把「fp16 省 4/5」
    当成无条件成立的话到处抄。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA page_size=8192")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v BLOB)")
    conn.executemany("INSERT INTO t VALUES (?,?)",
                     [(i, b"\0" * 4096) for i in range(200)])
    conn.commit()
    pages32 = conn.execute("PRAGMA page_count").fetchone()[0]

    conn2 = sqlite3.connect(":memory:")
    conn2.execute("PRAGMA page_size=8192")
    conn2.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v BLOB)")
    conn2.executemany("INSERT INTO t VALUES (?,?)",
                      [(i, b"\0" * 2048) for i in range(200)])
    conn2.commit()
    pages16 = conn2.execute("PRAGMA page_count").fetchone()[0]
    conn.close()
    conn2.close()

    assert pages16 < pages32, (
        "同样的 200 行，fp16 占了 %d 页反而 ≥ fp32 的 %d 页 —— "
        "省空间的说法在当前页大小下不成立" % (pages16, pages32))
    assert pages16 * 1.5 <= pages32, (
        "只省了 %.1f%%，达不到「约 4/5」的说法（%d → %d 页）"
        % (100.0 * (pages32 - pages16) / pages32, pages32, pages16))