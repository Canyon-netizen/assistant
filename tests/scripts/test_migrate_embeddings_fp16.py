#!/usr/bin/env python3
# tests/scripts/test_migrate_embeddings_fp16.py
#
# 判据：`scripts/papers/migrate_embeddings_fp16.py` 的四条性质
#   ① 真的转：fp32 行变 fp16，别的行一个都不许动
#   ② 幂等：再跑一次是 no-op（**中断续跑靠的就是这条**）
#   ③ 预演真的什么都没写
#   ④ `--vacuum` 是一次**独立**操作：没有 fp32 要迁时它照样要跑
#
# ⚠ ④ 是实测打出来的：第一版在「没有 fp32 行要迁」处 early-return，
#   于是「迁完的库再跑一次 --vacuum」打印「没有 fp32 行要迁」然后 exit 0
#   —— 命令说做了、实际一字节没还盘。**哑参数**。
#
# ## 台架实测出来的两条「变异体等价」，已按规矩撤掉而不是硬凑
# 跑 `.runtime/mut_migrate_fp16.py` 时有两条变异杀不动任何断言，
# 查下来**都不是判据没牙齿**，是变异体在全部输入上与原实现等价：
#
#   · 「幂等跳过被摘掉」：`len(blob) == nbytes(FP16)` 那道 continue 只是
#     **省一次解码**。去掉它，fp16 行被 unpack 成 float32 再 pack 回 fp16
#     —— fp16 → float32 → fp16 是**无损**往返，数据一模一样。
#     ⇒ 那行是性能优化，不是正确性守卫。
#   · 「预演却提交了」：预演不写库是**两道**闸 ——
#     `if apply:` 不发 UPDATE、`conn.rollback()` 兜底。
#     只拆一道，另一道还在 ⇒ 要真写进库得**两道一起去**。
#     所以台架里那条改成组合变异，判据守的是「预演不写」这个**性质**。
#
# 「造不出能区分的输入 = 变异体等价」时该换守卫，不是继续找输入
# （与 test_mutation_guard.py 里「非arXiv又被折成一条」同一处理）。
"""fp16 迁移脚本的判据。"""

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.embed_codec as codec  # noqa: E402
from db.indexer.paper_schema import init_db  # noqa: E402

_SCRIPT = ROOT / "scripts" / "papers" / "migrate_embeddings_fp16.py"


def _load():
    spec = importlib.util.spec_from_file_location("_mig_fp16", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mig():
    return _load()


def _mk(path, rows):
    """rows: [(chunk_id, dim, [floats], dtype)]，dtype ∈ fp32/fp16/broken。"""
    con = sqlite3.connect(str(path))
    init_db(con)
    for cid, dim, vec, dt in rows:
        if dt == "fp32":
            blob = codec.pack(vec, codec.FP32)
        elif dt == "fp16":
            blob = codec.pack(vec, codec.FP16)
        else:
            blob = vec                      # 已经是 bytes：长度故意对不上
        con.execute("INSERT OR REPLACE INTO chunks (id,paper_id,seq,section,text,tokens)"
                    " VALUES (?,?,?,?,?,?)", (cid, "p0", 0, "S", "正文 %d" % cid, 4))
        con.execute("INSERT OR REPLACE INTO embeddings (chunk_id,dim,vector,model)"
                    " VALUES (?,?,?,?)", (cid, dim, blob, "bge-m3"))
    con.commit()
    con.close()
    return str(path)


def _lens(path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    out = con.execute("SELECT chunk_id, length(vector) FROM embeddings"
                      " ORDER BY chunk_id").fetchall()
    con.close()
    return dict(out)


# ───────────────────── ① 真的转 ─────────────────────

def test_fp32行被转成fp16且别的行一个不动(tmp_path, mig):
    db = _mk(tmp_path / "a.db", [
        (1, 4, [0.1, 0.2, 0.3, 0.4], "fp32"),
        (2, 4, [0.5, 0.6, 0.7, 0.8], "fp16"),      # 已是 fp16，值不该变
        (3, 9, b"\x00" * 11, "broken"),           # 长度认不出，一个字节都不许动
    ])
    assert mig.migrate(db, batch=10, apply=True) == 0
    lens = _lens(db)
    assert lens[1] == 4 * 2, "fp32 行应变 fp16（dim*2 字节），实际 %d" % lens[1]
    assert lens[2] == 4 * 2, "已是 fp16 的行长度不该变"
    assert lens[3] == 11, "认不出的行必须**原样保留**，实际 %d" % lens[3]

    # ⚠ 光看长度不够：长度对了但**数值**错了同样看不见。
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    got = codec.unpack(con.execute("SELECT vector FROM embeddings WHERE chunk_id=1")
                       .fetchone()[0], 4)
    con.close()
    for a, b in zip(got, [0.1, 0.2, 0.3, 0.4]):
        assert abs(a - b) < 1e-3, "迁过去的数值变了：%r vs %r" % (got, [0.1, 0.2, 0.3, 0.4])


def test_迁完的行仍能被codec读回来(tmp_path, mig):
    """迁移的意义就是「以后还读得懂」。这条直接验读路径。"""
    db = _mk(tmp_path / "b.db", [(1, 8, [i / 10.0 for i in range(8)], "fp32")])
    mig.migrate(db, batch=10, apply=True)
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    blob, dim = con.execute("SELECT vector, dim FROM embeddings WHERE chunk_id=1").fetchone()
    con.close()
    assert codec.blob_dtype(blob, dim) == codec.FP16
    assert len(codec.unpack(blob, dim)) == 8


# ───────────────────── ② 幂等 ─────────────────────

def test_再跑一次是no_op(tmp_path, mig):
    """**中断续跑靠的就是这条**：脚本被 kill 后重跑，不能把已迁的行搞坏。"""
    db = _mk(tmp_path / "c.db", [
        (1, 4, [0.1, 0.2, 0.3, 0.4], "fp32"),
        (2, 4, [0.5, 0.6, 0.7, 0.8], "fp32"),
    ])
    mig.migrate(db, batch=10, apply=True)
    first = _lens(db)
    assert mig.migrate(db, batch=10, apply=True) == 0
    assert _lens(db) == first, "第二次跑改变了数据"


def test_混着的库只补没迁的那些(tmp_path, mig):
    db = _mk(tmp_path / "d.db", [
        (1, 4, [0.1, 0.2, 0.3, 0.4], "fp16"),     # 已迁
        (2, 4, [0.5, 0.6, 0.7, 0.8], "fp32"),     # 没迁
    ])
    mig.migrate(db, batch=10, apply=True)
    lens = _lens(db)
    assert lens[1] == 8 and lens[2] == 8, lens


# ───────────────────── ③ 预演 ─────────────────────

def test_预演不写任何字节(tmp_path, mig, capsys):
    db = _mk(tmp_path / "e.db", [(1, 4, [0.1, 0.2, 0.3, 0.4], "fp32")])
    before = _lens(db)
    assert mig.migrate(db, batch=10, apply=False) == 0
    assert _lens(db) == before, "预演却写了库"
    assert "未写入" in capsys.readouterr().out


# ───────────────────── ④ --vacuum 是独立操作 ─────────────────────

def test_没有fp32要迁时_vacuum照样跑(tmp_path, mig, capsys):
    """⚠ 这条是被真 bug 打出来的。

    第一版在「没有 fp32 行要迁」处 `return 0`，于是「迁完的库再跑一次
    `--vacuum`」会打印「没有 fp32 行要迁」然后 exit 0 ——
    **命令说做了、实际一字节没还盘**。VACUUM 与迁移是两件独立的事。
    """
    db = _mk(tmp_path / "f.db", [(1, 4, [0.1, 0.2, 0.3, 0.4], "fp16")])
    # 人为造出可回收的空间：塞一张大表再删掉
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS junk (x BLOB)")
    con.execute("INSERT INTO junk VALUES (?)", (b"z" * 400000,))
    con.commit()
    con.execute("DELETE FROM junk")
    con.commit()
    con.close()

    size_before = mig.db_size_mb(_con(db))
    assert mig.migrate(db, batch=10, apply=True, vacuum=True) == 0
    size_after = mig.db_size_mb(_con(db))
    assert size_after < size_before, (
        "vacuum 之后库应变小：%s → %s" % (size_before, size_after))
    out = capsys.readouterr().out
    assert "没有 fp32 行要迁" in out, "本例就该走「没东西可迁」那条分支"
    assert "库体积" in out, "没有报告体积变化 —— 又是「做没做都看不出来」"


def test_vacuum不加apply就说破而不是默默跳过(tmp_path, mig, capsys):
    db = _mk(tmp_path / "g.db", [(1, 4, [0.1, 0.2, 0.3, 0.4], "fp16")])
    before = _lens(db)
    mig.migrate(db, batch=10, apply=False, vacuum=True)
    assert "需要 --apply" in capsys.readouterr().out
    assert _lens(db) == before


def test_备份是完整快照(tmp_path, mig):
    """⚠ WAL 下直接 `cp` 主文件会丢掉 -wal 里未 checkpoint 的部分。"""
    import os
    db = _mk(tmp_path / "h.db", [(1, 4, [0.1, 0.2, 0.3, 0.4], "fp32")])
    bak = tmp_path / "bak" / "h.db"
    mig.migrate(db, batch=10, apply=True, backup=str(bak))
    assert bak.exists(), "备份没生成"
    assert _lens(str(bak))[1] == 4 * 4, "备份里不该已经是 fp16"


def _con(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    return c