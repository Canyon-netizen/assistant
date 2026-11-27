"""标题/摘要必须进检索索引（`papers_fts` 第三条腿）。

## 起因（2026-10-03 真库实测）

`chunks_fts` **只有 `text` 一列**。真库 837/837 有标题、833/837 有摘要，
而这些**一个字都搜不到**。BM25 只能按正文块排序，于是
「正文里顺带提了一次 attention mechanism 的论文」必然排得比
「标题就叫 Attention Is All You Need 的论文」高：

    现状（两腿）top1  RING: Retrieval-Internalized Generation …
    加腿（三腿）top1  **Attention Is All You Need**

改动后同一条查询的 top1 换了论文 ⇒ 这不是排序微调，是**够不够得到**的问题。

## 判据的分工

1. **行为**（合成库）：标题里的词要能被 `retrieve()` 找到；老库要能降级。
2. **写入**（合成库）：中文标题必须过 `cjk_segment` 才可查 —— 这是**踩出来的**，
   写侧不分词而查侧按短语查，两边对不上就静默命中 0 条。
3. **结构**：权重表必须与 `rankings` 同步增删（错位不报错，只会悄悄变差）。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.indexer.paper_schema import (init_db, rebuild_papers_fts,  # noqa: E402
                                     papers_fts_is_stale)
from indexer import search as S  # noqa: E402


# ── 夹具 ──────────────────────────────────────────────────────

def _add(conn, pid, title, abstract, body):
    """插一篇论文，**只写 papers / chunks / chunks_fts**。

    ⚠⚠ 刻意**不**往 `papers_fts` 插：那条路径由 `rebuild_papers_fts` 负责，
    而它里面有一个**必须过 `cjk_segment`** 的约束（unicode61 把连续汉字
    当一个 token，不分段则中文检索静默命中 0 条）。
    第一版夹具自己往 papers_fts 插、还自己过了分段 ⇒ 等于绕开了重建路径，
    于是把 `rebuild_papers_fts` 里的 `cjk_segment` 删掉，判据**照样全绿**
    （变异实测 M2 未判红）。这条注释就是那次失败的记录。
    """
    conn.execute("INSERT OR REPLACE INTO papers (id,title,abstract) VALUES (?,?,?)",
                 (pid, title, abstract))
    cur = conn.execute(
        "INSERT INTO chunks (paper_id,seq,section,text,tokens) VALUES (?,?,?,?,?)",
        (pid, 0, "Abstract", body, len(body) // 4))
    conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                 (S.cjk_segment(body), cur.lastrowid, pid))
    conn.commit()
    return pid


@pytest.fixture()
def lib(tmp_path):
    """一篇「标题是主题、正文完全不提」的论文 + 一篇噪音论文。

    这正是本缺陷的形状：**正文里根本没有那个词，只有标题里有。**
    只用 chunks_fts 的话第一篇永远搜不到。
    """
    p = tmp_path / "papers.db"
    conn = sqlite3.connect(str(p))
    init_db(conn)
    _add(conn, "topic", "Attention Is All You Need",
         "we study the attention mechanism in transformers",
         "本文正文通篇讲的是别的内容，与查询词毫无关系。")
    # 三篇「正文顺带提一次 attention、标题不提」的论文 ——
    # 这正是真库上把「Attention Is All You Need」挤出 top5 的那一类。
    # 放 3 篇（而不是 1 篇）是为了让**权重**真的分出高下：
    # `topic` 只在标题腿出现，1.0 权重时与这三篇同分（全是 1/(k+1)），
    # 2.0 时才严格高于它们。判据断的是**分数**不是名次。
    for i in range(3):
        _add(conn, "noise%d" % i, "Chess Playing Agent %d" % i,
             "a reinforcement learning agent for board games",
             "This paper studies board game agents. It uses an attention "
             "network over board states. Nothing else to report.")
    rebuild_papers_fts(conn)
    yield conn
    conn.close()


def _ids(lib, q, scoped=""):
    r = S.PaperRetriever()
    r.db_path = str(_path_of(lib))
    seen, out = set(), []
    for h in r.retrieve(q, top_k=10, paper_scope=scoped):
        pid = h.get("paper_id")
        if pid and pid not in seen:
            seen.add(pid)
            out.append(pid)
    return out


def _path_of(conn):
    return Path(conn.execute("PRAGMA database_list").fetchone()[2])


# ── 1. 行为：标题里的词必须够得到 ────────────────────────────

def test_只在标题里的词也要能搜到(lib):
    """核心断言：`topic` 的正文里**没有** "attention"，
    只有标题和摘要有。没有 papers_fts 它就永远搜不到。"""
    body = lib.execute(
        "SELECT text FROM chunks WHERE paper_id='topic'").fetchone()[0]
    assert "attention" not in body.lower(), \
        "夹具失效：正文里出现了 'attention'，那这��就测不出标题索引的作用"
    assert "topic" in _ids(lib, "attention mechanism"), \
        f"标题/摘要索引没起作用，搜 'attention mechanism' 拿不到 topic：{_ids(lib, 'attention mechanism')}"


def test_标题腿_能压过正文里的一次顺带提及(lib):
    """`noise` 的正文提到 attention 而标题不提 —— 那才是「顺带提及」。

    实测真库上这一类会把真正讲这个主题的论文挤出 top5。
    合成库里只断言 `topic` 出现在结果里，**不断言它必须排第 1**：
    两篇各命中一次时谁在前取决于打分细节，钉死位次会让判据
    变成「锁死一个数」而不是「守住一条性质」。
    """
    for i in range(3):
        assert "attention" in lib.execute(
            "SELECT text FROM chunks WHERE paper_id='noise%d'" % i
        ).fetchone()[0].lower(), \
            "夹具失效：noise%d 的正文里没有 attention，测不出「顺带提及」这一侧" % i
    assert "topic" in _ids(lib, "attention mechanism")


def test_库里没有的词仍然是零命中(lib):
    """⚠ 精度守卫。papers_fts 加进来之后**不能**让垃圾词也开始命中。"""
    assert _ids(lib, "zzzqqqxyzzy完全不存在的词wwwvvv") == []


# ── 2. 写入：中文必须两侧同分段 ──────────────────────────────

def test_中文标题要能按逐字短语查到(lib):
    """unicode61 把连续汉字当**一个** token。

    写侧不过 `cjk_segment` 的话，「注意力机制」只是一个 5 字长 token，
    而查询侧发的是 `"注 意 力 机 制"` ⇒ 永远 0 行。
    """
    _add(lib, "zh", "注意力机制综述", "本文综述注意力机制", "中文正文")
    rebuild_papers_fts(lib)
    ids = _ids(lib, "注意力机制")
    assert "zh" in ids, f"中文标题搜不到：{ids}"


def test_重建是幂等的(lib):
    before = lib.execute("SELECT count(*) FROM papers_fts").fetchone()[0]
    n1 = rebuild_papers_fts(lib)
    n2 = rebuild_papers_fts(lib)
    assert n1 == n2 == before, (n1, n2, before)
    assert not papers_fts_is_stale(lib)


def test_老库没重建过时必须如实报旧(lib):
    """`papers_fts` 缺行 ⇒ 必须**如实说旧**，而不是默默当新的用。"""
    lib.execute("DELETE FROM papers_fts")
    lib.commit()
    assert papers_fts_is_stale(lib) is True


def test_补了摘要没重建必须报旧_行数对得上也算旧(lib):
    """⚠⚠⚠ **行数对得上，不等于内容是新的。**

    2026-10-06 实测踩到：补完 6546 篇摘要后跑重建脚本，
    它打印「重建前：已是最新」——而当时索引 `abstract` 列只有
    **2939** 行非空，库里已经有 **9485** 篇带摘要。
    **行数 18142 == 18142 完全对得上，内容却是 12 小时前的。**

    ⚠ 这类假绿灯最伤的地方在于：库里有内容、界面搜不到，
      而**所有行数检查都是绿的** —— 没有任何一处会亮红灯。
    """
    _add(lib, "p_new", "新导入的一篇", "", "body")   # ⚠ 摘要为**空**
    rebuild_papers_fts(lib)
    assert not papers_fts_is_stale(lib), "前置条件：重建后必须不报旧"

    # 只往 papers 里补摘要，**不重建索引** —— 行数完全不变
    lib.execute("UPDATE papers SET abstract='新补的摘要' WHERE id='p_new'")
    lib.commit()
    n_fts = lib.execute("SELECT count(*) FROM papers_fts").fetchone()[0]
    n_pap = lib.execute("SELECT count(*) FROM papers").fetchone()[0]
    assert n_fts == n_pap, "前置条件：行数必须一致，否则这条测的是别的东西"
    assert papers_fts_is_stale(lib) is True, \
        "补了摘要没重建索引，却报『不旧』⇒ 行数检查被当成了内容检查"


def test_摘要被就地替换查不出来_这是已知边界不是通过(lib):
    """⚠⚠⚠ 边界要**钉成判据**，否则下一个人会以为 stale 检查是万能的。

    `papers_fts_is_stale` 比的是「`abstract` **非空**的篇数」。
    把一篇**已经有摘要**的论文的摘要换成**另一个非空的**摘要，
    两边非空篇数不变 ⇒ 报「不旧」。

    ⚠ 这个洞**本轮不修**：抓它要比对内容摘要值，代价是全表扫，
      而补摘要流程里最常见、最伤的是「空 → 非空」那一类，已经覆盖。
      这条判据的作用是**让边界可见**，不是假装它不存在。
    """
    _add(lib, "p_x", "标题", "原来的摘要", "body")
    rebuild_papers_fts(lib)
    lib.execute("UPDATE papers SET abstract='换成了另一个摘要' WHERE id='p_x'")
    lib.commit()
    assert papers_fts_is_stale(lib) is False, \
        "若这条转绿，说明 stale 检查升级成了内容哈希——"\
        "那时请把本条改成断言 True 并更新 docstring 的边界说明"


# ── 3. 降级：老库没有这张表时不能崩 ──────────────────────────

def test_没有_papers_fts_的库退化成两腿而不是报错(tmp_path):
    """老库（本表加进来之前建的）没有 `papers_fts`。
    检索必须**照常工作**，只是少了第三条腿 —— 本项目硬约束：
    任何新功能都必须能降级。"""
    p = tmp_path / "old.db"
    conn = sqlite3.connect(str(p))
    init_db(conn)
    _add(conn, "p1", "Attention Is All You Need", "abstract", "body")
    conn.execute("DROP TABLE IF EXISTS papers_fts")
    conn.commit()

    r = S.PaperRetriever()
    r.db_path = str(p)
    out = r.retrieve("attention mechanism", top_k=5)     # 不许抛
    assert isinstance(out, list)
    assert papers_fts_is_stale(conn) is True
    conn.close()


# ── 4. 结构：权重表必须与 rankings 同步 ──────────────────────

def test_rrf_fuse_不传权重时与改造前逐字节等价():
    """`weights` 缺省全 1.0。上面几笔改动**不能**悄悄改掉既有融合结果。"""
    rankings = [[3, 1, 2], [2, 9, 4]]
    assert S.rrf_fuse(rankings) == {
        3: 1 / 61, 1: 1 / 62, 2: 1 / 63 + 1 / 61, 9: 1 / 62, 4: 1 / 63}


def test_rrf_fuse_权重只放大不改名次方向():
    a = S.rrf_fuse([[7, 8]], weights=[1.0])
    b = S.rrf_fuse([[7, 8]], weights=[2.0])
    assert a[7] > a[8] and b[7] > b[8], "权重不该改变同一腿内部的名次"
    assert abs(b[7] / a[7] - 2.0) < 1e-9, "权重没有真的作用到分数上"


def test_作用域模式下不跑标题腿(lib):
    """作用域已确定「是哪一篇」，标题腿在这时**没有信息量**。

    ⚠ 第一版这条断言写反了（写成「作用域检索不该返回这篇」）——
      那会把作用域本身给否掉。重写成能真正区分的形态：

    `zh` 这篇的正文里**没有**「强化学习」。若标题腿在作用域下也跑，
    它会因为「强化学习」出现在**别的**论文标题里而召回那一批，
    再按 `paper_id` 过滤时**恰好**可能捞到 `zh` 的开头 ——
    于是「这篇里没有这个主题」被回答成「这篇的��篇」。

    正确行为：该篇 0 命中 ⇒ 走 `scoped_fallback`（如实说给的是开篇）。
    """
    _add(lib, "zh", "注意力机制综述", "本文综述注意力机制", "中文正文")
    rebuild_papers_fts(lib)
    got = _ids(lib, "强化学习", scoped="zh")
    assert got == [], \
        f"作用域内 0 命中却返回了 {got} —— 标题腿在作用域下不该跑"


def test_标题腿的权重必须真的压过正文腿(lib):
    """⚠ 权重 2.0 → 1.0 时判据必须变红（第一版没这条，M3 实测未判红）。

    `topic` 的正文里**没有** attention ⇒ 它只出现在标题腿；
    三篇 `noise` 只出现在正文腿。权重 1.0 时四者同为 1/(k+1)，
    2.0 时 `topic` 严格更高。

    断**分数**而不是名次：同分时的先后取决于字典插入顺序，
    断名次会把判据变成「锁死一个数」，换个实现就假红。
    """
    r = S.PaperRetriever()
    r.db_path = str(_path_of(lib))
    hits = r.retrieve("attention mechanism", top_k=10)
    score = {}
    for h in hits:
        pid = h.get("paper_id")
        if pid and pid not in score:
            score[pid] = h.get("score", 0.0)
    assert "topic" in score, f"topic 没进结果：{sorted(score)}"
    for i in range(3):
        pid = "noise%d" % i
        if pid in score:
            assert score["topic"] > score[pid], (
                f"topic({score['topic']:.6f}) 没有严格高于 {pid}"
                f"({score[pid]:.6f}) —— 标题腿的权重没起作用，"
                f"它会被正文腿压住、真库上等于没接（_META_LEG_WEIGHT）")
