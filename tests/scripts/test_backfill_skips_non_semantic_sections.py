# -*- coding: utf-8 -*-
"""参考文献列表不该被向量化（2026-11-11 实测：占缺口 20%，只换来召回噪声）。

## 起因

阶段2 要给 297026 块补向量，量缺口构成时发现：

    official_proceedings 296920 · arxiv 106
    按段名看：References 59180（91.6 M字符）、Method 26218、Introduction 25442…

而 References 块的内容长这样：

    "References   1. Rescorla, R. A. & Wagner, A. R. A Theory of Pavlovian
     Conditioning: Variations in the Effectiveness of Reinforcement and
     Nonreinforcement. in In A. H. Black, & W. F. Prokasy (Eds.), Classical
     Conditioning II: Current Research and Theory 64–99 …"

⚠ 这是**引用串**，没有任何可检索的语义。向量化它 = 拿 1.16 小时算力
  + 116 MB 空间，换回来一堆「这里引用了 [12]」这种召回噪声。

⚠ 而且这**不是优化，是已在发生的缺陷**：库里已有 6252 条这样的向量
  （6095 条来自 arxiv），也就是说噪声早就在检索结果里了。

## ⚠⚠⚠ 本判据最要紧的一条：空段名必须**留在**候选里

库里 10189 篇论文**总共只有 1 块**，那一块的 `section` 是空的，
内容是 800+ 字的**真摘要** —— 那是这些论文唯一的可检索内容。

第一版我把排除条件写成 `COALESCE(section,'') NOT IN (...)` 时，
如果哪天有人图省事改成「section 为空也排除」，
这 10189 篇会直接归零 —— 而**体检报告一条都不会报**：
它们不是「丢了向量」，是「按策略不该有向量」。

⚠ 与本项目栽过的那一刀同族：`clear_healed_vector_lost_markers`
第一版把 `if not lost: return` 放在函数开头 ⇒ 「上一轮丢、这一轮补」
的论文 `lost == 0` ⇒ 提前返回 ⇒ **告警永久挂着**。
⇒ 排除规则和补齐规则一样：**少做的动作比做错的更危险**。

## 为什么判据测行为而不是源码文本

候选 SQL 原来内联在 `main()` 里，**没法被单测碰到** ——
与 `worker_count` docstring 里记的「并发度退化静默通过」同一个形状。
先把它抽成 `select_missing_chunk_candidates`，判据才有东西可测。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:                      # tests/scripts 是允许的例外
    sys.path.insert(0, str(_ROOT))

SCRIPT = _ROOT / "scripts" / "papers" / "backfill_embeddings.py"


@pytest.fixture(scope="module")
def bf():
    """按文件路径加载被测脚本（它不是包模块）。"""
    spec = importlib.util.spec_from_file_location("_bf_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _conn(tmp_path):
    from db import connect
    conn = connect(str(tmp_path / "p.db"))
    conn.execute("INSERT OR REPLACE INTO papers (id, title, source) "
                 "VALUES ('p1','T','official_proceedings')")
    return conn


def _add(conn, section, text="正文内容"):
    cur = conn.execute(
        "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
        "VALUES ('p1',?,?,?,10)", (conn.execute(
            "SELECT COALESCE(MAX(seq),-1)+1 FROM chunks").fetchone()[0],
            text, section))
    conn.commit()
    return cur.lastrowid


# ── 排除真的生效 ──────────────────────────────────────────────

@pytest.mark.parametrize("section", [
    "References", "references", "REFERENCES",
    "  References  ",            # 前后空白
    "reference", "Reference",
    "bibliography", "Bibliography",
    "参考文献",
    # ⚠⚠ 带编号 / 带页码尾巴（2026-10-12 补）
    #
    # 这一组是**回归通道**，不是补充覆盖：三条入库路径已改用权威正则，
    # 这些块入库时**没有**向量；而本脚本原来用 SQL 等值表挑候选
    # ⇒ 下一轮回填会把它们**重新灌成噪声向量**，刚修好的入库排除被自己 undo。
    # 真库实测等值表漏掉 76 个块，其中 **33 个是「23 References」**这种形态。
    "23 References", "9. References", "7. References", "8 References",
    "8. REFERENCES", "7. REFERENCES", "6 references", "8 references",
    "References 635",
])
def test_reference_sections_are_not_selected(bf, tmp_path, section):
    """各种大小写/空白/别名/**带编号**的变体都不得进候选集。"""
    conn = _conn(tmp_path)
    cid = _add(conn, section)
    rows = bf.select_missing_chunk_candidates(conn, "bge-m3")
    assert cid not in [r[0] for r in rows], \
        "段名 %r 进了候选集 —— 会被白白向量化成引用串噪声" % section


def test_带编号形态的计数与清理口径一致(bf, tmp_path):
    """`--prune-non-semantic` 对外报的数字**不许少报**。

    ⚠ 破坏性操作报少了 ⇒ 用户以为删干净了，其实没删（真值 64,767 vs
    等值表口径 64,691）。count 与 prune 都走权威口径，二者必须相等。
    """
    from indexer.pipeline import _vec_blob
    conn = _conn(tmp_path)
    secs = ["References", "23 References", "8. REFERENCES", "References 635",
            "Abstract", None]
    for sec in secs:
        cid = _add(conn, sec)
        conn.execute("INSERT OR REPLACE INTO embeddings "
                     "(chunk_id, dim, vector, model) VALUES (?,1024,?,'bge-m3')",
                     (cid, _vec_blob([0.1] * 1024)))
    conn.commit()
    n_count = bf.count_non_semantic_vectors(conn, "bge-m3")
    n_del = bf.prune_non_semantic_vectors(conn, "bge-m3")
    assert n_count == n_del == 4, \
        "count=%d 但删了 %d 条（期望 4：四条 references 形态）" % (n_count, n_del)


def test_正文小节不被误杀(bf, tmp_path):
    """`Reference Architecture` 这类**真正文**小节绝不能被当成参考文献。

    ⚠ 权威口径是**整名**匹配（`is_reference_section`），前缀匹配会误杀
    真库 27 块 —— 这是它不用前缀匹配的理由，也是粗筛 LIKE 后面
    **必须**跟一遍 Python 精判的理由。
    """
    conn = _conn(tmp_path)
    cid = _add(conn, "Reference Architecture")
    rows = [r[0] for r in bf.select_missing_chunk_candidates(conn, "bge-m3")]
    assert cid in rows, "「Reference Architecture」被当成参考文献排除了（误杀）"


def test_normal_sections_are_still_selected(bf, tmp_path):
    """排除不能误伤正常段名。"""
    conn = _conn(tmp_path)
    keep = [_add(conn, s) for s in
            ("Abstract", "Introduction", "Method", "Results", "Conclusion")]
    rows = [r[0] for r in bf.select_missing_chunk_candidates(conn, "bge-m3")]
    assert set(keep) <= set(rows)


# ── ⚠⚠ 空段名：10189 篇单块论文的命 ──────────────────────────

@pytest.mark.parametrize("section", [None, "", "   "])
def test_empty_section_is_NOT_excluded(bf, tmp_path, section):
    """空/NULL 段名**必须**留在候选里。

    那 10189 篇「只有 1 块」的论文，块内容是 800+ 字真摘要，
    是它们唯一的可检索内容。排除掉 ⇒ 这 10189 篇静默归零。
    """
    conn = _conn(tmp_path)
    cid = _add(conn, section)
    rows = bf.select_missing_chunk_candidates(conn, "bge-m3")
    assert cid in [r[0] for r in rows], \
        "空段名块被排除了（section=%r）—— 10189 篇单块论文会静默归零" % (section,)


# ── 旧口径仍可达 ──────────────────────────────────────────────

def test_empty_section_tuple_disables_exclusion(bf, tmp_path):
    """`sections=()` ⇒ 一个都不排除（「全量重算」类调用方仍能走老口径）。"""
    conn = _conn(tmp_path)
    cid = _add(conn, "References")
    rows = [r[0] for r in bf.select_missing_chunk_candidates(
        conn, "bge-m3", sections=())]
    assert cid in rows


def test_already_vectorized_is_still_skipped(bf, tmp_path):
    """排除之外，原有的「已有向量就跳过」语义不能被改坏。"""
    from indexer.pipeline import _vec_blob
    conn = _conn(tmp_path)
    cid = _add(conn, "Abstract")
    conn.execute("INSERT OR REPLACE INTO embeddings (chunk_id, dim, vector, model) "
                 "VALUES (?,1024,?,'bge-m3')", (cid, _vec_blob([0.1] * 1024)))
    conn.commit()
    rows = [r[0] for r in bf.select_missing_chunk_candidates(conn, "bge-m3")]
    assert cid not in rows


def test_other_model_does_not_count_as_vectorized(bf, tmp_path):
    """别的模型的向量不算数（换模型重算的口径不能被排除逻辑顺带改掉）。"""
    from indexer.pipeline import _vec_blob
    conn = _conn(tmp_path)
    cid = _add(conn, "Abstract")
    conn.execute("INSERT OR REPLACE INTO embeddings (chunk_id, dim, vector, model) "
                 "VALUES (?,1024,?,'bge-large')", (cid, _vec_blob([0.1] * 1024)))
    conn.commit()
    rows = [r[0] for r in bf.select_missing_chunk_candidates(conn, "bge-m3")]
    assert cid in rows


# ── 降级：老库/精简 schema 没有 section 列时不许崩 ────────────

def _slim_conn(tmp_path, name="slim.db"):
    """只有 (id, text) 两列的 chunks —— 真实存在这种 fixture。

    ⚠ 2026-11-11 实测：`tests/scripts/test_backfill_embeddings.py` 造过这种库，
    而排除 SQL 直接写死 `COALESCE(c.section,'')` ⇒ `no such column`
    把那条判据打红。
    ⚠ 这里的教训不是「fixture 写错了」，而是**新代码不许假设列存在**：
    真实库的 `chunks.section` 是后加的，老库未必有。
    """
    import sqlite3
    conn = sqlite3.connect(str(tmp_path / name))
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("INSERT INTO chunks(id,text) VALUES (1,?)", ("正文" * 100,))
    # ⚠ `embeddings` 仍须存在：候选 SQL 是 LEFT JOIN 它来判断「有没有向量」。
    #   第一次写这个 fixture 漏了它，症状是 `no such table: embeddings` ——
    #   **报错来自 fixture 不完整，不是实现退化失败**，别顺手去改实现。
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, "
                 "dim INTEGER, vector BLOB, model TEXT)")
    conn.commit()
    return conn


def test_slim_schema_without_section_does_not_crash(bf, tmp_path):
    """缺 `section` 列 ⇒ 退回旧口径（不排除），而不是抛 OperationalError。"""
    conn = _slim_conn(tmp_path)
    rows = bf.select_missing_chunk_candidates(conn, "bge-m3")
    assert [r[0] for r in rows] == [1], "缺列时应照常返回候选（旧口径）"


def test_slim_schema_helpers_degrade_to_zero(bf, tmp_path):
    """缺列时 count/prune 都得 0，且 prune 不得删任何东西。"""
    conn = _slim_conn(tmp_path, name="slim2.db")
    conn.execute("INSERT INTO embeddings VALUES (1,1024,X'00','bge-m3')")
    conn.commit()
    assert bf.count_non_semantic_vectors(conn, "bge-m3") == 0
    assert bf.prune_non_semantic_vectors(conn, "bge-m3") == 0
    assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 1


def test_slim_schema_degrade_is_loud_not_silent(bf, tmp_path):
    """降级必须是**可观察**的：调用方要能知道「这一轮其实没排除」。"""
    conn = _slim_conn(tmp_path, name="slim3.db")
    assert bf.effective_non_semantic_sections(conn) == ()
    # 有列时才真的用默认表
    full = _conn(tmp_path / "full")
    assert bf.effective_non_semantic_sections(full) == bf.NON_SEMANTIC_SECTIONS


def test_explicit_sections_still_degrade(bf, tmp_path):
    """即使调用方点名要排除，缺列时也必须降级而不是崩。"""
    conn = _slim_conn(tmp_path, name="slim4.db")
    assert bf.select_missing_chunk_candidates(
        conn, "bge-m3", sections=("references",)) == [(1, "正文" * 100)]


# ── prune：清掉已存在的噪声，且只清 References ────────────────

def test_prune_removes_only_reference_vectors(bf, tmp_path):
    """--prune-non-semantic 删 References 的向量，**不碰**空段名的。"""
    from indexer.pipeline import _vec_blob
    conn = _conn(tmp_path)
    ref = _add(conn, "References")
    keep_abs = _add(conn, "Abstract")
    keep_empty = _add(conn, None, text="800 字真摘要")
    for cid in (ref, keep_abs, keep_empty):
        conn.execute("INSERT OR REPLACE INTO embeddings "
                     "(chunk_id, dim, vector, model) VALUES (?,1024,?,'bge-m3')",
                     (cid, _vec_blob([0.1] * 1024)))
    conn.commit()

    n_del = bf.prune_non_semantic_vectors(conn, "bge-m3")
    left = {r[0] for r in conn.execute("SELECT chunk_id FROM embeddings")}
    assert n_del == 1, "应当只删 1 条（References），实际删了 %d 条" % n_del
    assert ref not in left
    assert keep_abs in left, "Abstract 的向量被误删"
    assert keep_empty in left, "⚠ 空段名的向量被误删 —— 10189 篇会归零"


def test_count_matches_prune(bf, tmp_path):
    """count 报的数必须与 prune 真删的数一致（体检不能说谎）。"""
    from indexer.pipeline import _vec_blob
    conn = _conn(tmp_path)
    for sec in ("References", "bibliography", "参考文献", "Abstract", None):
        cid = _add(conn, sec)
        conn.execute("INSERT OR REPLACE INTO embeddings "
                     "(chunk_id, dim, vector, model) VALUES (?,1024,?,'bge-m3')",
                     (cid, _vec_blob([0.1] * 1024)))
    conn.commit()
    n_count = bf.count_non_semantic_vectors(conn, "bge-m3")
    n_del = bf.prune_non_semantic_vectors(conn, "bge-m3")
    assert n_count == n_del == 3, \
        "count=%d 但删了 %d 条 —— 体检报的数和真删的对不上" % (n_count, n_del)


def test_prune_is_idempotent(bf, tmp_path):
    """再删一次必须是 0 条（重复执行不能伤到别的东西）。"""
    from indexer.pipeline import _vec_blob
    conn = _conn(tmp_path)
    cid = _add(conn, "References")
    keep = _add(conn, "Abstract")
    for c in (cid, keep):
        conn.execute("INSERT OR REPLACE INTO embeddings "
                     "(chunk_id, dim, vector, model) VALUES (?,1024,?,'bge-m3')",
                     (c, _vec_blob([0.1] * 1024)))
    conn.commit()
    bf.prune_non_semantic_vectors(conn, "bge-m3")
    assert bf.prune_non_semantic_vectors(conn, "bge-m3") == 0
    assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 1

# ── ⚠⚠ main() 的接线：UnboundLocalError 的**静态**形态 ──────────

def test_prune_block_uses_a_connection_that_exists_by_then(bf):
    """`--prune-non-semantic` 的统计调用必须用**那时已存在**的连接。"""
    import ast
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    main_fn = [n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]
    calls = [n for n in ast.walk(main_fn)
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name)
             and n.func.id == "count_non_semantic_vectors"]
    assert calls, "main() 里没有 count_non_semantic_vectors 调用 —— prune 报告不见了"
    for c in calls:
        arg = c.args[0]
        name = arg.id if isinstance(arg, ast.Name) else None
        assert name == "ro", (
            "统计用的连接是 %r，不是只读连接 `ro`。"
            "⚠ `conn` 在 main 里更靠后才建，引用它就是 UnboundLocalError"
            "（第一版正是这么写的，23 条判据却全绿）" % (name,))


# ── ⚠⚠⚠「量不到」不许冒充「没有」 ─────────────────────────────

def test_closed_connection_raises_instead_of_reporting_zero(bf):
    """连接已关时必须**报错**，而不是静默降级成「0 条」。

    ⚠⚠⚠ 这是本项目第 N 例假绿灯的原样形态：
      `--prune-non-semantic` 的统计块被排在 `ro.close()` **下面 62 行**，
      于是查的是已关闭的连接；`chunks_have_column` 里的
      `except Exception: return False` 把
      `ProgrammingError: Cannot operate on a closed database`
      静默变成「库里没有 section 列」⇒ **报 0 条，真值 64691**。

    ⚠ 外层还有一层兜底（回填崩了但 receipt 正常落），让它看起来一切正常。
    ⚠ 而判据全绿 —— 因为判据拿到的是**活连接**，走不到这条路。

    ⇒ 这条判据必须**自己造一个已关闭的连接**。
    """
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    conn.close()                                   # ⚠ 复现 main() 的真实次序
    with pytest.raises(RuntimeError) as ei:
        bf.count_non_semantic_vectors(conn, "bge-m3")
    assert "量不到" in str(ei.value) or "不是" in str(ei.value), \
        "报错必须说清「这是量不到，不是没有那一列」，实际：%s" % ei.value


def test_genuinely_absent_column_still_degrades(bf, tmp_path):
    """⚠ 与上一条相反：**确实没有** section 列时，降级仍然是对的。

    两条一起钉，才不至于把「把降级整个删掉」当成修复 ——
    那是另一个方向的错：老库会直接崩。
    """
    conn = _slim_conn(tmp_path, name="absent.db")
    assert bf.chunks_have_column(conn, "section") is False
    assert bf.count_non_semantic_vectors(conn, "bge-m3") == 0


def test_closed_connection_is_detected_by_the_prune_probe(bf):
    """`effective_non_semantic_sections` 同样不许把「量不到」说成「不排除」。"""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.close()
    with pytest.raises(RuntimeError):
        bf.effective_non_semantic_sections(conn)


def test_prune_count_runs_before_the_baseline_connection_closes(bf):
    """⚠⚠ 统计块必须在 `ro.close()` **之前** —— 行号级钉住。

    这条是上面那个 bug 的**另一半**，函数级判据抓不到它
    （函数在任何连接上都对，错的只是**调用时机**）。

    ⚠ 第一版把它排在 `ro.close()` 下面 62 行：查的是已关闭的连接，
      `ProgrammingError` 又被 `except` 吞成「没有这一列」⇒ 报 0，真值 64691。
      而且外层兜底把它伪装成一次正常结束。
    """
    import ast
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    main_fn = [n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]

    close_line = None
    for n in ast.walk(main_fn):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "close"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "ro"):
            close_line = n.lineno
    count_line = None
    for n in ast.walk(main_fn):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "count_non_semantic_vectors"):
            count_line = n.lineno
    assert close_line is not None, "main() 里找不到 ro.close()"
    assert count_line is not None, "main() 里找不到 count_non_semantic_vectors 调用"
    assert count_line < close_line, (
        "统计在第 %d 行、ro.close() 在第 %d 行 —— 统计查的是**已关闭**的连接，"
        "异常会被 except 吞成「库里没有这一列」⇒ 报 0 而真值非 0"
        % (count_line, close_line))
