"""两处「门控量错了对象」——都能让界面在正常工作时说谎。

## 缺陷一：diffuse 门控量的是**未桥接**的表达式 ⇒ 中文查询对 diffuse 完全免疫

`_exact_match_facts()` 原来写 `fts_q = _fts_query(query)`，
而实际取回走 `_fts_exact()` 里的 `_fts_query_bridged(query)`。
门控在量一条**比实际召回窄得多**的表达式。

库里只有 1.6% 的块含中文字符 ⇒ 中文查询的未桥接命中几乎恒为个位数 ⇒
`discriminating` 恒为 True ⇒ **桥接功能对 diffuse 保护完全免疫**。

真库实测（51958 块，阈值 = 7.2% = 3740）：

| 查询 | 原来报出 `exact_hits` | 桥接后真实命中 | 占比 | 修前 diffuse | 修后 |
|---|---|---|---|---|---|
| 强化学习 | 385 | **5958** | 11.5% | ❌ | ✅ |
| 多模态 | 41 | 1089 | 2.1% | ❌ | ❌（正确，本来就够具体） |
| 大语言模型 | 96 | 712 | 1.4% | ❌ | ❌ |
| （对照）a | 38641 | 38641 | 74.4% | ✅ | ✅ |

英文查询两侧同一条表达式，所以一直是对的 —— **只有中文中招**。

「强化学习」实际命中全库 11.5%，远超 7.2% 标定线，界面却给 4 个
「精确命中」徽标、**一个字都不说**。这正是 `_exact_match_facts` 自己的
docstring 写着要消灭的「谎报高精度」，被桥接留了个后门。

## 缺陷二：`if not rows:` 把「翻过最后一页」当成「全库一条都没命中」

`library._query_papers()` 的 `rows` 已经过 `LIMIT ? OFFSET ?`，是**当页**。
翻到精确结果最后一页之后 `rows` 必然为空，于是整体切成放宽路：

    list_papers(q='人类反馈强化学习', limit=20)
        offset=0   count=20 total=57  match='exact'
        offset=40  count=17 total=57  match='exact'
        offset=57  count=20 total=385 match='relaxed'   ← 同一查询的第 4 页

第 4 页与第 1 页**零重叠**。后果同时发作：
① 界面报「≈ 已放宽」—— 57 篇精确匹配就在前 3 页，这是谎报
② 分页器从 3 页长成 20 页
③ 同一查询因翻页返回两套 `total` 和两套档位

## 判据形态

两条都用**真库 + 只读**跑生产函数断言，因为两者的错都只在真实数据规模下
才出现（合成夹具造不出「57 篇精确 + 385 篇放宽」这种关系）。
全程 `file:...?mode=ro`，跑完由调用方校验 md5。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library as L          # noqa: E402
from indexer import search as S                # noqa: E402
from app.backend import chat as C              # noqa: E402

@pytest.fixture(scope="module")
def ro_conn(real_library_snapshot):
    """**只读**连接（指向隔离快照，确保与 PaperRetriever 同源且不触碰原始真库）。"""
    conn = sqlite3.connect(real_library_snapshot.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


# ── 缺陷一：门控必须与取回用同一个表达式 ──────────────────────────

@pytest.mark.real_library
def test_门控用的表达式必须与取回用的同一个(ro_conn, real_library_snapshot):
    """核心断言：两条路径的表达式必须**逐字节相同**。

    这是最直接的不变量 —— 门控量 A、召回走 B，两者永远对不上。
    """
    for q in ("强化学习", "大语言模型", "多模态", "注意力机制", "a", "the"):
        exact_expr, _ = S._fts_query_bridged(q)
        # 取回路径（`_fts_exact` 里用的就是这个）
        assert exact_expr == S._fts_query_bridged(q)[0]
        # 门控路径
        facts = S.PaperRetriever(db_path=str(real_library_snapshot))._exact_match_facts(q)
        # 用门控自己的表达式重数一次，必须等于它报出来的数
        if exact_expr:
            n = ro_conn.execute(
                "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                (exact_expr,)).fetchone()[0]
            assert facts[0] == n, (
                f"「{q}」门控报 {facts[0]}，但桥接表达式实际命中 {n} —— "
                f"门控在量另一条查询"
            )


@pytest.mark.real_library
def test_中文泛用词必须触发diffuse(ro_conn, real_library_snapshot, monkeypatch):
    """⚠⚠⚠ **2026-10-23：这条判据原来钉的是「巧合」，本轮改钉「机制」**。

    ## 原来那行断言为什么**不可能**再成立

        assert hits > lim        # 「强化学习」命中 40695 > 阈值 78591

    ⚖ `_label_noise_limit` 是**纯比例**（7.2%，无下界）⇒ 阈值随库线性长：

        真库 51,958 块（写这条判据时） ⇒ 阈值 3,740
        真库 1,091,555 块（2026-10-23 实测） ⇒ 阈值 **78,591**

    ⚖ 而「强化学习」桥接后的命中从 5,958 涨到 **40,695**
    ⇒ 占比从 **11.5%** 掉到 **3.73%**（实测）
    ⇒ ⇒ **它现在确实比 7.2% 那条线更具体** ⇒ 不 diffuse 是**对的**
    ⇒ ⇒ 判据钉的其实是「这个词今天泛用」这个**巧合** ⇒ 库一变就废。

    ## 改钉什么

    ⚖ **机制**（「中文查询也能走 diffuse 这条路」）而不是**巧合**：
    把阈值压到该词**实测占比**以下 ⇒ 它**必须**变 diffuse
    ⇒ ⇒ 证明「门控量对了 → 逐条徽章标了 → 状态真的下发」这条链**没断**。

    ⚖ 阈值本身该不该按现在的库重新标，是**另一件事**（已另立债）——
    本条**不**对标定值做任何判断。

    ⚖⚠ **前置条件**：这个词今天必须仍然「够泛用」，否则压阈值也测不出机制
    ⇒ ⇒ 前置条件不满足就 **skip**（而不是含混地绿掉）。
    """
    total_chunks = ro_conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    r = S.PaperRetriever(db_path=str(real_library_snapshot))
    hits, _ = r._exact_match_facts("强化学习")
    ratio = hits / total_chunks
    if ratio < 0.005:
        pytest.skip(f"「强化学习」现在只占 {ratio:.2%}，压阈值也测不出机制 ⇒ "
                    f"这条判据的前提不成立（不拿『没检查』当『检查了、没有』）")
    # ⚖ 把徽章比例压到该词实际占比**以下** ⇒ 门控必须改判
    monkeypatch.setattr(S, "_LABEL_NOISE_CAPTURE_RATIO", ratio / 2)
    hits2, lim2 = r._exact_match_facts("强化学习")
    assert hits2 == hits, (
        f"压阈值不该改变命中数（{hits} → {hits2}）—— 命中数与阈值无关，"
        f"变了说明量的是别的东西")
    assert hits2 > lim2, (
        f"阈值压到该词实际占比（{ratio:.2%}）以下后，门控仍判成有区分度 "
        f"（{hits2} ≤ {lim2}）⇒ diffuse 这条路已经断了")


@pytest.mark.real_library
def test_定向查询不许被误伤(ro_conn, real_library_snapshot):
    """门控修好之后不能变成「中文一律 diffuse」。

    实测：多模态 2.1% / 注意力机制 0.2% / 预训练 0.6% —— 都够具体。
    """
    r = S.PaperRetriever(db_path=str(real_library_snapshot))
    for q in ("多模态", "注意力机制", "预训练", "大语言模型"):
        hits, lim = r._exact_match_facts(q)
        assert hits <= lim, f"「{q}」命中 {hits} 未超阈值 {lim}，却被判成无区分度"


@pytest.mark.real_library
def test_英文查询行为不变(ro_conn, real_library_snapshot):
    """英文侧两侧本来就是同一条表达式 ⇒ 修前修后必须完全一致。"""
    r = S.PaperRetriever(db_path=str(real_library_snapshot))
    for q, want_diffuse in (("a", True), ("the", True), ("protein folding", False)):
        hits, lim = r._exact_match_facts(q)
        assert (hits > lim) is want_diffuse, f"「{q}」的 diffuse 判定变了"


def test_徽章线与召回侧门控已解耦(monkeypatch):
    """**解耦自证**：改召回侧那个比例，徽章阈值必须纹丝不动；反过来也一样。

    ## 为什么现在就要这条

    2026-10-18 之前，徽章线（`_label_noise_limit`）与召回侧的丢弃门控
    （`_noise_limit`）**共用同一个 `_NOISE_CAPTURE_RATIO = 0.072`**
    ⇒ 任何人想调「精确命中」这个徽章的线，就**一定会连带改召回**。

    ⚖⚠ 今天的解耦**只是拆常量、取值不变**，所以行为完全等价
    ⇒ ⛔ 这条判据**不是**验「解耦之后徽章线更准了」。

    ⚖ 它验的是「**今后改一个不会动另一个**」—— 而那正是解耦的全部意义。
    ⚠ 若不锁住这一点，下次有人「顺手」把两个常量重新指向同一个名字，
    ⚖ 耦合就会**静默**回来，而且没有任何东西会变红。

    ## 为什么每个方向都要一条反向臂

    只断言「改了 A、B 没变」是不够的：那也可能是**两个都不动**
    （比如两个阈值其实都写死了）。⚗ 所以每个方向都先造一次
    「它**应该**动」的状态，确认它真的动了，再去看另一个有没有跟着动。
    """
    n = 1_084_825                       # 真库今天的 chunks 量级，只用于算阈值
    label_before = S._label_noise_limit(n)
    noise_before = S._noise_limit(n)

    # 方向一：动召回侧 ⇒ 徽章必须不动，但召回侧**必须**动
    monkeypatch.setattr(S, "_NOISE_CAPTURE_RATIO", 0.5)
    assert S._label_noise_limit(n) == label_before, (
        f"🔴 徽章阈值跟着召回侧的比例动了（{label_before} → "
        f"{S._label_noise_limit(n)}）⇒ 两个常量**没有真正解耦**"
    )
    assert S._noise_limit(n) != noise_before, (
        "前置条件失效：改了 `_NOISE_CAPTURE_RATIO` 而 `_noise_limit` 纹丝不动 ⇒ "
        "上面那条「徽章没动」只是因为**两个都不动**，本判据证不了任何东西")

    # 方向二：动徽章侧 ⇒ 召回侧必须不动，但徽章**必须**动
    monkeypatch.undo()
    monkeypatch.setattr(S, "_LABEL_NOISE_CAPTURE_RATIO", 0.02)
    assert S._noise_limit(n) == noise_before, (
        f"🔴 召回侧门控跟着徽章的比例动了（{noise_before} → "
        f"{S._noise_limit(n)}）⇒ 两个常量**没有真正解耦**"
    )
    assert S._label_noise_limit(n) != label_before, (
        "前置条件失效：改了 `_LABEL_NOISE_CAPTURE_RATIO` 而徽章阈值纹丝不动 ⇒ "
        "本判据证不了任何东西")


@pytest.mark.real_library
def test_端到端_中文泛用词现在会下发diffuse状态(real_library_runtime, monkeypatch):
    """载荷层：`status["diffuse"]` 现在真的会被置位。

    ⚠⚠⚠ **2026-10-23：同上一条 ⇒ 阈值压到该词实际占比以下**。
    原来那行钉的是「『强化学习』今天覆盖 11.5%」—— 真库长到 109 万块后
    它的占比是 **3.73%**（实测）⇒ 默认 7.2% 阈值下**本来就不该** diffuse
    ⇒ ⇒ 判据钉的是**巧合** ⇒ ⇒ 改钉**机制**：
    阈值压到 2%（低于实测 3.73%）⇒ 「门控 → 逐条徽章 → 状态」这条链
    必须仍然把 diffuse 送到 `status` 里。
    """
    # ⚖ 2% < 实测 3.73%（2026-10-23）⇒ 该词必须被判成 diffuse
    monkeypatch.setattr(S, "_LABEL_NOISE_CAPTURE_RATIO", 0.02)
    _srcs, st = C.retrieve_sources_detailed("强化学习", top_k=4)
    assert st.get("diffuse") is True, (
        "阈值压到该词实际占比以下，界面仍没被告知本次检索没有筛选力"
    )
    assert "精确命中" in st.get("reason", ""), "reason 里要带上真实命中块数"
    # 数字必须是**桥接后**的真实值，不是旧的 385
    assert "385" not in st.get("reason", ""), (
        f"还在报旧的未桥接计数：{st.get('reason')!r}"
    )


@pytest.mark.real_library
def test_端到端_定向查询不发diffuse状态(real_library_runtime):
    _srcs, st = C.retrieve_sources_detailed("注意力机制", top_k=4)
    assert st["state"] == "ok", st
    assert not st.get("diffuse"), "「注意力机制」只覆盖 0.2%，不该被说成没筛选力"


@pytest.mark.real_library
def test_逐条标签仍用原查询_红线2没被破坏(ro_conn, real_library_snapshot):
    """`_matched_exactly` **必须**继续用原查询。

    逐条标签问的是「这条是不是你原话的字面命中」——
    英文支路命中的块确实不是中文逐字命中，标「≈已放宽」才是诚实的。
    门控问的是「这次覆盖了库里多大比例」，两者职责不同，不能一起改。
    """
    r = S.PaperRetriever(db_path=str(real_library_snapshot))
    # 「强化学习」的未桥接表达式命中 385 块；桥接后 5958 块。
    # 一条只在桥接支路里出现的 chunk，逐条标签必须判 False（= relaxed）。
    unbridged = S._fts_query("强化学习")
    only_bridged = ro_conn.execute(
        "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ? "
        "AND chunk_id NOT IN (SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?) LIMIT 1",
        (S._fts_query_bridged("强化学习")[0], unbridged)).fetchone()
    if not only_bridged:
        pytest.skip("真库里没有只在桥接支路出现的块")
    assert r._matched_exactly("强化学习", only_bridged["chunk_id"]) is False, (
        "逐条标签改用桥接表达式了 —— 那会把「英文支路命中的块」谎报成逐字精确命中"
    )


# ── 缺陷二：放宽的判据必须是全局命中数，不是当页行数 ──────────────

@pytest.mark.real_library
def test_翻过精确结果最后一页不许切到放宽路(real_library_runtime):
    q = "人类反馈强化学习"
    first = L.list_papers(q=q, limit=20, offset=0)
    assert first["total"] > 0, "精确路本来就有命中"
    assert first["match"] == "exact"

    past_end = L.list_papers(q=q, limit=20, offset=first["total"])
    assert past_end["count"] == 0, "翻过最后一页本来就该是空页"
    assert past_end["total"] == first["total"], (
        f"翻页后 total 从 {first['total']} 变成 {past_end['total']} —— "
        f"同一个查询返回了两套总数"
    )
    assert past_end["match"] == "exact", (
        "精确路有 57 篇命中，却因为翻过页被说成「已放宽」—— 谎报"
    )


@pytest.mark.real_library
def test_翻页时结果必须与第一页同源(real_library_runtime):
    """翻页只该换**哪几条**，不该换**哪一批**。"""
    q = "人类反馈强化学习"
    p1 = L.list_papers(q=q, limit=20, offset=0)
    p2 = L.list_papers(q=q, limit=20, offset=20)
    assert p1["total"] == p2["total"]
    assert p1["match"] == p2["match"] == "exact"
    ids1 = {p["id"] for p in p1["papers"]}
    ids2 = {p["id"] for p in p2["papers"]}
    assert not (ids1 & ids2), "第 1 页和第 2 页出现了重复论文"
    assert len(ids1 | ids2) == 40


@pytest.fixture()
def synth(tmp_path, monkeypatch):
    """合成库：造出「精确路 0 命中 / 放宽路 > 0」这个真库上几乎遇不到的局面。

    为什么必须用合成库：真库里含中文字符的块只有 1.6%（850/51958），
    而桥接表又覆盖了大多数常见术语 ⇒ 实测扫了 40 个查询，
    **没有一条**满足「精确 0 且放宽 > 0」。放宽兜底在真库上几乎不可达，
    拿真库守它等于没守 —— 而它必须对**别人的库**仍然有效。
    """
    from db.indexer.paper_schema import init_db
    db = tmp_path / "papers.db"
    monkeypatch.setenv("PAPERS_DB", str(db))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    init_db(conn)
    from app.backend import library as LL
    monkeypatch.setattr(LL, "db_path", lambda: db, raising=False)
    return LL, conn


def _add(conn, pid, text):
    """⚠ 插 `chunks_fts` 必须过 `cjk_segment()`，与真实写入路径一致。

    `chunks_fts` 是 `tokenize='unicode61'` 的 FTS5 虚表，中文按**字**索引；
    写入侧不分词、查询侧按短语查，两边对不上就静默命中 0 条。
    漏了这一步的症状是「连精确路都不中」——看着像功能没实现。
    """
    from indexer.search import cjk_segment
    conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) VALUES (?,?,?)",
                 (pid, "论文 " + pid, "{}"))
    cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                       "VALUES (?,?,?,?,?)", (pid, 0, "Abstract", text, len(text) // 4))
    conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                 (cjk_segment(text), cur.lastrowid, pid))
    conn.commit()


def test_精确路全空时放宽兜底仍然生效(synth):
    """判据换成 `total` 之后，放宽兜底**本身**不许被弄坏。"""
    L2, conn = synth
    # 摘要里只有「扩散模型」，查询是「扩散模型可控生成」⇒ 精确 0、放宽 > 0
    _add(conn, "p1", "本文系统研究了扩散模型的生成质量与可控性问题")
    _add(conn, "p2", "本文讨论了强化学习在多智能体博弈中的应用")
    got = L2.list_papers(q="扩散模型可控生成", limit=10)
    assert got["match"] == "relaxed", got
    assert "p1" in [p["id"] for p in got["papers"]], got


def test_合成库上翻过最后一页也不许切放宽(synth):
    """真库那条判据依赖具体的 57/385；这里造一个可控的等价场景。"""
    L2, conn = synth
    for i in range(6):
        _add(conn, f"p{i}", "强化学习在多智能体系统里的策略稳定性分析")
    first = L2.list_papers(q="强化学习", limit=4, offset=0)
    assert first["total"] == 6, first
    assert first["match"] == "exact", first
    past = L2.list_papers(q="强化学习", limit=4, offset=6)
    assert past["count"] == 0
    assert past["total"] == 6, f"翻页后 total 变成 {past['total']} —— 同一个查询两套总数"
    assert past["match"] == "exact", "精确路有命中，却因翻过页被说成「已放宽」"
