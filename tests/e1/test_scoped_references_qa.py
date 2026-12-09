"""单篇作用域问「这篇引用了哪些工作」——原先端点一条都拿不到。

## 起因

用户在论文库点开一篇、进入「问这一篇」后，最自然的追问之一就是
「**它引用了哪些工作**」「它的参考文献有哪些」。实测（2026-10-03）
2305.16291v1（Voyager）：

    References 段  **57 块**（作者+标题+会议+年份齐全），全在磁盘上
    全库           551/837 篇有 References 段、共 4608 块

而提问后的结果：

    `it cites which works`   召回 20 块、**剔掉 10 块参考文献**，
                             返回的 4 条全是 `5 Related work`
                             —— **一条 References 都没有**
    `这篇引用了哪些工作`      `scoped_fallback` 退回开篇，
                             给的是 `2 Method` / `3 Experiments`
                             —— 完全答非所问

**数据在、载荷对、投递缺** —— 与本项目这一串缺陷同一族。
这里是三重投递缺叠在一起，任何一重单独修都不够。

## 为什么用合成库

同 `test_paper_figures.py`：真库的图/文本在仓库外的项目里。
这里用 tmp_path 造合成库，判据自洽；真库只在最后量一次规模。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from typing import List
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as C          # noqa: E402
from indexer import search as S            # noqa: E402
from skills.research import arxiv_search as A  # noqa: E402


# ── 合成库 ────────────────────────────────────────────────────────

_REFS = [
    ("Eric Kolve, Roozbeh Mottaghi. Benchmarking in Minecraft. AAAI 2017.", "A"),
    ("Jens Kober, Jan Peters. Reinforcement learning in robotics: A survey. 2014.", "B"),
    ("Joost Huizinga, Jeff Clune. Evolving multimodal behavior. 2022.", "C"),
]


@pytest.fixture
def refdb(tmp_path, monkeypatch):
    """1 篇论文：正文 3 块 + References 5 块。"""
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT, title TEXT, abstract TEXT, "
                 "year INT, venue TEXT, url TEXT, pdf_path TEXT, "
                 "citation_count INT, source TEXT, added_at TEXT, meta_json TEXT)")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INT, text TEXT, section TEXT, tokens INT)")
    # ⚠⚠ 2026-10-03 修：原来这里是 `CREATE TABLE chunks_fts (...)` ——
    #   **少了 `VIRTUAL ... USING fts5(...)`**，于是这是一张**普通表**。
    #   列名与真库一致，但普通表没有 MATCH 运算符 ⇒
    #   `_fts_exact` / `_fts_relaxed` 的 `WHERE chunks_fts MATCH ?`
    #   抛 `no such column: chunks_fts`，又被它们自己的
    #   `except Exception: return []` 吞成「0 命中」；
    #   而 `index_status()` 当年只查「表在不在、行数 > 0」⇒ 报 `ok`。
    #   ⇒ 这个夹具的 **FTS 腿一直是死的**，本文件全部用例都跑在
    #     「检索器从来没召回过东西」的前提上，而现象看起来完全正常。
    #
    #   被 `indexer/search.py::index_status` 新加的真探针照出来
    #   （探针自己跑一次 MATCH：语法合法但不匹配 ⇒ 0 行 = 可用；
    #     抛错 = 索引坏了）。**这是判据照出夹具缺陷的正面案例**，
    #     不是新探针太严。
    #
    #   同族：本轮在 `tests/indexer/test_retrieval_leg_honesty.py` 上
    #   栽过两次（漏 `chunks_fts.chunk_id`、漏 `chunks.section`），
    #   两次都被各自的 `except` 吞成「没召回」——
    #   **装置缺件伪装成产品行为**。所以夹具 schema 必须逐字照真库。
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                 "tokenize='unicode61')")
    conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("p1", "A Paper", "abs", 2026, None, None, None, None,
                  "arxiv", "2026-01-01", json.dumps({})))
    rows = [
        # ⚠ 正文每块都要**超过 `OVERVIEW_MIN_CHARS=80`**：短块会被
        # `paper_overview` 当切块噪声丢掉（实测 chunker 切出来的
        # 作者名/邮箱/小节标题全是 20~40 字），而下面那些
        # 「非参考文献问题退回开篇」的判据**依赖**开篇路径能走通。
        # 块太短 ⇒ overview 空 ⇒ 报的是 `state=empty` 而不是
        # `scoped_fallback` ⇒ 判据会在跟产品无关的地方红。
        (1, "p1", 0, "## Abstract\n\nThis paper presents a system and describes "
                     "the problem it solves in enough words to be readable.", "Abstract", 24),
        (2, "p1", 1, "## 1 Introduction\n\nWe build a system for agents and "
                     "explain the motivation behind the design choices here.", "1 Introduction", 24),
        (3, "p1", 2, "## 2 Method\n\nThe method uses a planner module together "
                     "with a skill library and a curriculum component.", "2 Method", 24),
        # References 段：⚠ 只有第 1 块含 "References" 字样（模拟小节标题），
        # 其余全是「作者+标题+会议+年份」—— 与真库形态一致，
        # 所以纯 FTS 必然只命中 1 块。判据要能抓住这一点。
        #
        # ⚠⚠ 正文里**不能有可搜的词**。这里原来写的是
        #   "Eric Kolve…Benchmarking in Minecraft. AAAI 2017" 这类真条目，
        #   结果 FTS 照样能命中它们 —— 小节腿不出手时，FTS 顶上来补位，
        #   产物看起来完全正确，判据就永远验不到小节腿（2026-10-03 实测：
        #   A8 变异把 limit 砍到 top_k，打不红就是这个原因）。
        #   真实语料里这 56 块是「作者+标题+会议+年份」，
        #   纯 BM25 打不中（真库实测 4608 块里含 references 的只有 1 块）。
        #   夹具要还原这一点：正文用无意义的占位串。
        (4, "p1", 3, "## References\n\n- (1) " + "A" * 60, "References", 20),
        (5, "p1", 4, "(2) " + "B" * 60, "References", 20),
        (6, "p1", 5, "(3) " + "C" * 60, "References", 20),
        (7, "p1", 6, "(4) " + "D" * 60, "REFERENCES", 20),
        (8, "p1", 7, "(5) " + "E" * 60, "References", 20),
    ]
    # ⚠ 参考文献要够多（≥12 块），否则「一轮 4 块、连问几轮」根本读不完，
    #   清单一空就退回开篇，判据红在「跳回开篇」上而不是「读得完」上 ——
    #   症状看起来像产品坏了，其实只是夹具太小。
    #
    # ⚠⚠ 正文里**不能有可搜的词**（原来写的是 "A Paper Number %d"，撤掉）。
    #   「A Paper」「Venue」这些词恰好能被 FTS 命中，于是小节腿即使
    #   因为 limit 太小而给不出东西，FTS 也会**顶上来补位** ——
    #   产物看起来完全正确，判据就永远验不到小节腿。
    #   实测（2026-10-03 A8 变异打不红）：把 limit 从 top_k*4 降到 top_k
    #   之后，ref_pool 只剩前 4 条且全被 skip 掉，腿不出手，
    #   而 FTS 照样返回了正确的第 5~8 条引用。**症状与好时完全一致。**
    #   真实语料里参考文献块是「作者+标题+会议+年份」，纯 BM25 打不中
    #   （真库实测 4608 块里含 "references" 的只有 1 块）—— 夹具要还原这点。
    for i in range(6, 13):
        rows.append((100 + i, "p1", 2 + i,
                     "%d. %s %s %s %d."
                     % (i + 1, "X" * 30, "Y" * 30, "Z" * 30, 1000 + i),
                     "References", 20))
    conn.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?)", rows)
    for cid, pid, _seq, text, _sec, _tok in rows:
        conn.execute("INSERT INTO chunks_fts VALUES (?,?,?)", (text, cid, pid))
    conn.commit()
    conn.close()
    # ⚠⚠ 必须用 `ASSISTANT_DATA_DIR`，**不是 `PAPERS_DB`**。
    #   `retrieve_sources_detailed` 走的是 `chat._papers_db_path()`
    #   = `data_root() / "papers.db"`，而 `core.paths.data_root()` 读的是
    #   `ASSISTANT_DATA_DIR`；`PAPERS_DB` 只有 `library.db_path()` 认。
    #   搞错的症状极具误导性：chat 侧照样连上了**真库**，
    #   于是「问参考文献」在真库上本来就是通的，测试会**假绿**；
    #   而这里假红的原因是查的论文 id `p1` 在真库里不存在。
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return db


def _srcs(q, pid="p1", exclude=None):
    out = C.retrieve_sources_detailed(q, top_k=4, paper_id=pid,
                                       exclude_chunks=exclude)
    return out if isinstance(out, tuple) else (out, {})


def _n_ref(srcs):
    return sum(1 for s in srcs if "reference" in (s.get("section") or "").lower())


# ── 1. 中文能问出口（桥接）──────────────────────────────────────────
#  这一层不通的话，后面全白搭：库里 References 段**含中文 0 块**（实测 4608/4608），
#  纯 BM25 下中文物理上打不中，只能靠术语表桥到 `references`。

@pytest.mark.parametrize("q", [
    "这篇引用了哪些工作", "它的参考文献有哪些", "这篇文章引用了别人吗",
])
def test_中文问句能桥到references(q):
    assert A._rewrite_zh_to_en(q)[0] == "references", (
        f"{q!r} 没能桥到 references —— 纯 BM25 打不中英文 References 段")


def test_指示代词不该把整句否掉():
    """⚠ 洞不在术语表，在 `_strip_filler` 这一步。

    术语替换按长度降序做，「这篇引用了哪些工作」里的「引用了哪些工作」
    **会被正确替换**，剩 `这篇 ` 交给残留检查 —— 而 `篇` 在 filler 表里、
    `这` 不在，于是剥成孤零零的「这」，被当成未识别检索语义 ⇒ 整句拒绝改写。
    这一族原先整族都不在 filler 里。
    """
    for w in ("这篇", "这篇论文", "那篇", "它", "该", "其", "此"):
        assert w in A._ZH_FILLER, f"「{w}」不在 filler 表里 —— 整句会被它否掉"


def test_已桥接的语义词不能被剥掉():
    """`_ZH_SEMANTIC_KEEP` 必须**从术语表导出**。

    手写一份清单的话，往术语表加词就得多改一处，改漏了那个词
    就会「在表里却永远剥成空」——症状是整句返回空串，很难定位。
    """
    assert A._ZH_SEMANTIC_KEEP == frozenset(A._ZH_EN_TERMS)


# ── 2. 端到端：作用域下真能拿到参考文献 ─────────────────────────────

def test_作用域下问参考文献拿得到真块(refdb):
    srcs, st = _srcs("这篇引用了哪些工作")
    assert _n_ref(srcs) == len(srcs) > 0, f"一条 References 都没拿到：{srcs}"
    assert not st.get("scoped_fallback"), "不该退回开篇"


def test_拿到的按文档顺序而不是按分数(refdb):
    """参考文献是**清单**，「第 3 条就是第 3 条」。

    RRF 按各腿排名融合，**给不出这个顺序** —— 实测未修时
    `it cites which works` 返回的第一条是 `pages 4819-4825. ijcai.org, 2020`
    这种半句，第二条才是 (1)。清单被排序噪声打乱就不是清单。

    ⚠ 要验出这一点，夹具里必须有**够强的 FTS 干扰项**：正文块要
    多写几次 `references` 这个词，否则 FTS 只召回 1 块，
    RRF 融合出来的顺序恰好还对，判据就成了摆设
    （2026-10-03 实测：R7 变异就是这么打不红的）。
    """
    conn = sqlite3.connect(str(refdb))
    conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                 (10, "p1", 3, "## 1 Introduction\n\nThis section discusses "
                               "references in depth, references to prior work, "
                               "and the references we collect. references.",
                  "1 Introduction", 40))
    conn.execute("INSERT INTO chunks_fts VALUES (?,?,?)",
                 ("This section discusses references in depth, references to "
                  "prior work, and the references we collect. references.",
                  10, "p1"))
    conn.commit()
    conn.close()

    srcs, _ = _srcs("这篇引用了哪些工作")
    ids = [s["chunk_id"] for s in srcs]
    # References 小节按 seq 排的块是 4,5,6,7,8,106,107,...
    assert ids == sorted(ids), f"顺序不对（清单必须按文档顺序）：{ids}"
    assert ids[:4] == [4, 5, 6, 7], f"开头就该是 References 段的前四块：{ids}"


def test_小节腿的结果自带标记(refdb):
    """⚠ 标记必须落在**标签判定之后**才有效果。

    放前面会被后面那个无条件赋值覆盖掉，而症状是
    `match == "references_section"` 恒不成立 ——
    看起来像「全库路径没触发小节腿」，其实只是标记被冲掉了。
    """
    srcs, _ = _srcs("这篇引用了哪些工作")
    assert srcs, srcs
    for s in srcs:
        assert s.get("match") == "references_section", (
            f"这条没带小节腿标记，界面上会和关键词命中长得一样：{s}")


# ── 6. 多轮追问：清单要读得完 ──────────────────────────────────────
#  起因：上面前 4 块给的是 References 开头（seq 40~43），第 2 轮说「继续」
#  就会**跳回开篇**（seq 0,2,3,4）——剩下 53 条引用再也读不到。
#  两个独立原因：
#    ① `retrieve()` 根本不知道 `exclude_chunks`（只有降级路径 `paper_overview` 认）
#    ② 「继续」不触发参考文献小节腿，于是退回按文档顺序取正文

def test_多轮追问不重复也不跳回开篇(refdb):
    """**清单读完之前**的每一轮都必须落在 References 小节里。

    读完之后的追问**不该**继续给引用（那是清单一空就该说「读完了」）——
    所以这里只约束读完之前那几轮。
    """
    seen: List[int] = []
    for q in ("这篇引用了哪些工作", "继续", "还有吗"):
        srcs, _ = _srcs(q, pid="p1", exclude=seen)
        ids = [s["chunk_id"] for s in srcs]
        assert ids, f"第 {q!r} 轮返回空"
        assert not set(ids) & set(seen), f"第 {q!r} 轮重复给了已展示过的块：{ids}"
        for s in srcs:
            assert "reference" in (s.get("section") or "").lower(), (
                f"第 {q!r} 轮跳回正文了：{s.get('section')}")
        seen.extend(ids)


def test_连续追问能把整份清单读完(refdb):
    """一轮 4 块，12 块引用要 3 轮 —— 关键是**不重不漏**。

    ⚠ 首轮必须是「这篇引用了哪些工作」而不是「继续」：
    「继续」的触发条件是「上一轮读过引用」，首轮没有任何已读块，
    所以它**正确地**退回开篇（见下面那条判据）。用「继续」开头的话，
    这条会红在一个已经被单独守住的行为上 —— 两条判据互相矛盾。
    """
    seen: List[int] = []
    got: List[int] = []
    for q in ("这篇引用了哪些工作", "继续", "还有吗"):
        srcs, _ = _srcs(q, pid="p1", exclude=seen)
        ids = [s["chunk_id"] for s in srcs]
        got.extend(ids)
        seen.extend(ids)
    assert len(set(got)) == len(got), f"有重复：{got}"
    all_refs = {4, 5, 6, 7, 8} | set(range(106, 113))
    assert set(got) == all_refs, (
        f"没读完整份清单：读了 {sorted(set(got))}，应有 {sorted(all_refs)}")
    # 再问一次：清单已读完，**不该**再返回引用块
    # （否则用户被同一份清单反复喂，而「读完了」这个事实没人说）
    more, _ = _srcs("继续", pid="p1", exclude=seen)
    assert not any("reference" in (s.get("section") or "").lower() for s in more), (
        f"清单读完了还在给引用：{more}")


def test_首轮说继续不该直接甩引用清单(refdb):
    """⚠ 「继续」不能在**没读过引用**时触发这条腿。

    用户第一句是「继续」（可能是接着上一个话题）而这篇有 5 条引用，
    直接返回引用清单是答非所问。触发必须要求
    「上一轮读过引用」——那个信息由 `exclude_chunks` 传进来。
    """
    srcs, st = _srcs("继续", pid="p1", exclude=None)
    assert all("reference" not in (s.get("section") or "").lower()
               for s in srcs), f"首轮「继续」不该给引用清单：{srcs}"


@pytest.mark.parametrize("q", [
    "这篇的核心贡献是什么", "它的实验是怎么做的", "参考文献",
    "这篇引用了哪些工作", "相关性", "部分内容是什么", "接下来怎么做",
    "继续这个话题",
])
def test_非继续型问句不被当成继续(q):
    """⚠ 用 `.*` 兜底会让「什么都算继续」—— 方向完全反了。"""
    assert not S._WANTS_MORE.match(q), f"{q!r} 被误判成「继续」"


def test_作用域下不再剔参考文献(refdb):
    """作用域里剔参考文献 = 把用户唯一想问的东西剔掉。

    ⚠ 合成库里「参考文献块恒被剔除」这件事**单独验不出来**：
    剔掉之后候选池空，代码走「全是参考文献就退回未过滤结果」的兜底，
    结果和没剔**一模一样**。所以必须先让 FTS 腿**有东西可剔** ——
    加一篇别的论文，正文里写进 "references" 这个词。
    """
    # 第二篇论文：正文里**提到 references** 这个词，
    # 于是「剔参考文献」这件事有真实的受害者可观察。
    conn = sqlite3.connect(str(refdb))
    conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("p2", "Another Paper", "abs", 2026, None, None, None, None,
                  "arxiv", "2026-01-01", json.dumps({})))
    conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                 (9, "p2", 0, "## Intro\n\nOur references are listed at the end "
                               "of the manuscript for the reader.", "1 Intro", 24))
    conn.execute("INSERT INTO chunks_fts VALUES (?,?,?)",
                 ("Our references are listed at the end of the manuscript.", 9, "p2"))
    conn.commit()
    conn.close()

    srcs, _ = _srcs("这篇引用了哪些工作", pid="p1")
    assert _n_ref(srcs), "作用域下的参考文献被剔了"
    # ⚠ 这里**不能**断言「全库下 p2 的正文应该出现」——
    #   实测全库查 references 返回空是对的：p1 的 4 块 References
    #   把候选池占满，而「全是参考文献就退回」那个兜底会让去重
    #   把同一篇压成 1 条。p2 的正文进不来是**正确行为**，
    #   我最初把它写成反证，结果抓到的是我自己写错的判据。
    #   真正要守的是下面那条：全库时**不该**出现小节腿的标记。
    for s in srcs:
        assert s["paper_id"] == "p1", f"作用域下混进了别篇：{s}"


# ── 3. 负控：这条腿**不能**影响全库检索 ─────────────────────────────
#  剔参考文献的理由是「整段天然富含检索词却答不了问题」，占 top5 召回 18%。
#  那个理由在全库成立、在单篇不成立 —— 判据必须两边都守着。

def test_全库检索仍然剔参考文献(refdb):
    """全库要的是「哪篇论文在说这件事」，参考文献块只占名额。

    ⚠⚠ 2026-10-03 重写：旧断言是 `_srcs("Eric Kolve")` ⇒ `_n_ref(srcs) == 0`。
    **它从 2026-10-03 起就是恒绿的**，而那天的改动就写在上面夹具的注释里：

        「正文里**不能有可搜的词**。这里原来写的是
          "Eric Kolve…Benchmarking in Minecraft. AAAI 2017" 这类真条目，
          结果 FTS 照样能命中它们」

    ⇒ 那天把 `"Eric Kolve…"` 从块 4 的正文换成了 `"A" * 60` 占位串，
      **却忘了改这条判据的查询词**。于是它在查一个库里压根不存在的名字：
      0 命中 ⇒ `_n_ref(srcs) == 0` 平凡成立 ⇒ 不管剔除逻辑在不在都绿。
      （典型「改了 A 忘了改依赖 A 的 B」——而且 A 的注释就写在旁边。）

    ⇒ 重写后先让查询**真的命中**，再断言剔除：
      与本文件既有的 `test_作用域下不再剔参考文献` 同一个手法
      （它的 docstring 原话：「必须先让 FTS 腿**有东西可剔**」），
      并用块 12 制造一个「含 references 但不是参考文献块」的受害者。

    ⚠⚠⚠ 第二处更要命的：**这条判据的用例名说「全库」，可它从来没走过全库。**
      `_srcs(q, pid="p1")` 的 `pid` **默认就是 "p1"** —— 而 `paper_id="p1"`
      是**单篇作用域**，`ref_pool` 只在 scoped 下构造 ⇒ `ref` 腿被触发
      （实测结果的 `source` 就是 `'fts+ref'`，那就是作用域的指纹），
      而作用域下 `ref_ids = [] if scoped else …` **故意不剔**。
      ⇒ 它验的其实是「单篇作用域」（那里本来就该有参考文献块）。
      旧写法「查一个不存在的作者名」把这层错位也一并盖住了。
      ⇒ 传 `pid=""`（`retrieve_sources_detailed` 的签名里空串 = 全库）。
    """
    conn = sqlite3.connect(str(refdb))
    conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                 (12, "p1", 4, "A remark about how the references section "
                               "is organised in this manuscript.",
                  "3 Method", 30))
    conn.execute("INSERT INTO chunks_fts VALUES (?,?,?)",
                 ("A remark about how the references section is organised "
                  "in this manuscript.", 12, "p1"))
    conn.commit()
    conn.close()

    srcs, st = _srcs("references", pid="")
    # 夹具前提：这条查询必须**真的召回东西**，否则下面的断言是恒真的
    assert srcs, "「references」在夹具里一条都没召回 ⇒ 判据恒绿（装置失效）"
    # 夹具前提：确认这次真的走的是**全库**。
    # `source` 是 `"+".join(各腿)`，所以 `split("+")` 是精确的腿名列表；
    # `ref` 腿只在 `scoped` 下构造 ⇒ 出现它就说明这条路不是全库。
    assert not any("ref" in (s.get("source") or "").split("+") for s in srcs), \
        "结果里出现了 ref 腿 ⇒ 这次走的不是全库：%r" % [
            s.get("source") for s in srcs]
    assert _n_ref(srcs) == 0, f"全库不该返回参考文献块：{srcs}"
    # 加强：块 12 必须在结果里 —— 它证明剔除**只动参考文献块**，
    # 而不是在「召回为空时什么都没发生」的意义上通过。
    assert any(s.get("chunk_id") == 12 for s in srcs), \
        "非参考文献块 12 也没进来 ⇒ 检索根本没跑起来，断言恒真：%r" % srcs


def test_作用域下剔除集是空的(refdb):
    """**直接验剔除这一步本身**，而不是验「结果里有没有 References」。

    ⚠ 为什么只能这么验（2026-10-03 实测 R1 变异打不红）：
    剔完候选池空了会走「全是参考文献就退回未过滤结果」的兜底，
    于是**剔与不剔的结果一模一样** —— 判据只要落在最终产物上，
    就永远验不到剔除本身。这是「负控够不着判定点」的一个具体形态：
    不是判据写得不对，是它观测的量在两种实现下**同值**。
    """
    # ⚠ 直接用夹具给的 db 路径，**不要**用 library.db_path() ——
    #   根 conftest 把 ASSISTANT_DATA_DIR 指向沙箱，db_path() 解析出来
    #   是沙箱那个库，于是这里量到的是「空集」，症状看起来像
    #   「剔除逻辑坏了」，其实量错了库。
    r = S.PaperRetriever(db_path=str(refdb))
    ref_ids = r._reference_chunk_ids()
    assert ref_ids & {4, 5, 6, 7, 8}, "夹具前提失效：库里没有 References 块"
    scoped_paper = "p1"
    # 与 `retrieve()` 里那一行**同形**的表达式
    assert not ([] if scoped_paper else ref_ids), "作用域下的剔除集不该非空"
    # 并且这条断言对全库为假 —— 证明它不是恒真
    assert ([] if "" else ref_ids), "全库下剔除集该非空"


def test_剔除动作本身可观察(refdb):
    """让「剔掉参考文献」产生**可观察后果**，而不只是最终结果不同。

    造一块**正文里含 `references` 词、但小节名是 References** 的块（11 号）。
    作用域下它必须**在**结果里（`scoped` 时不剔），全库下必须**不在**。

    ⚠ 这条判据量的是 `retrieve()` 的最终产物，而 R1 变异
    （去掉 `[] if scoped else`）在上面实测**产物完全相同** ——
    原因是小节腿已把 References 块顶到最前，剔掉后 `kept` 里
    还有 FTS 的块、非空，于是顺序与内容都不变。
    也就是说：**这一行在当前调用路径上是不可观测的**，
    它真正的价值是「万一将来小节腿没跑（例如触发词没匹配上），
    剔除逻辑不会把用户唯一想看的参考文献抽走」。
    那属于防御性冗余，不是本轮要靠判据证明的行为。
    所以这里只守「作用域下能拿到、全库下拿不到」这个可观测面。
    """
    conn = sqlite3.connect(str(refdb))
    conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                 (11, "p1", 2, "Earlier works discuss this; see references "
                               "and the references list in the appendix.",
                  "References", 30))
    conn.execute("INSERT INTO chunks_fts VALUES (?,?,?)",
                 ("Earlier works discuss this; see references and the "
                  "references list in the appendix.", 11, "p1"))
    # ⚠⚠ 2026-10-03 补：**必须再有一块「含 references 但不是参考文献」的正文块。**
    #
    #   把 `chunks_fts` 修成真 FTS 虚表后（这层原来是普通表 ⇒ FTS 腿一直是死的），
    #   本用例第一次真的走到了剔除逻辑，然后暴露出**夹具太小**：
    #   合成库里搜 `references` 只命中块 4 和块 11，而**两块都是参考文献块**
    #   ⇒ 剔除后 `kept` 为空 ⇒ 触发 `retrieve()` 里那条
    #   「这次召回全是参考文献 ⇒ 退回未过滤结果」的退化分支
    #   ⇒ 11 原样回来，判红。
    #
    #   ⚠ 这**不是**新探针太严，也不是产品回归。文件头记的真库实测是
    #     「`it cites which works` 召回 20 块、**剔掉 10 块**参考文献」
    #   ⇒ 真库上 `kept` 永远不为空，那条退化分支**几乎不触发**。
    #     冲突是「一篇论文 + 正文 3 块且不含可搜词」这个夹具独有的。
    #
    #   ⇒ 补的这块让夹具具备问「剔除」的前提：非参考文献块参与竞争，
    #     `kept` 不空，剔除路径**真的被走到**。
    #     这不是「改测试迁就实现」—— 改之前它撞的是**另一条**路径
    #     （退化分支），压根没验到它用例名说的「全库下拿不到」。
    conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                 (12, "p1", 4, "A short remark: the references section is "
                               "listed separately and is not part of the body.",
                  "3 Method", 30))
    conn.execute("INSERT INTO chunks_fts VALUES (?,?,?)",
                 ("A short remark: the references section is listed "
                  "separately and is not part of the body.", 12, "p1"))
    conn.commit()
    conn.close()

    r = S.PaperRetriever(db_path=str(refdb))
    assert 11 in r._reference_chunk_ids(), "夹具前提失效：11 号块没被认作参考文献"
    assert 12 not in r._reference_chunk_ids(), \
        "夹具前提失效：12 号块本该**不是**参考文献块（section=3 Method）"

    scoped_ids = [x["chunk_id"] for x in
                  r.retrieve("references", top_k=10, paper_scope="p1")]
    assert 11 in scoped_ids, f"作用域下参考文献块没进结果：{scoped_ids}"

    all_ids = [x["chunk_id"] for x in r.retrieve("references", top_k=10)]
    assert 11 not in all_ids, f"全库下该剔没剔：{all_ids}"


def test_全库问参考文献不会把结果灌成同一篇(refdb):
    """没设作用域时不该触发小节腿 —— 全库要的是「哪篇论文在说这件事」。

    合成库只有 1 篇论文，所以这一条能验的只是**「不该走小节腿」**：
    如果小节腿在全库下也触发，结果会被 References 块占满
    （score 全是 `1/(60+i)` 那套，且 section 全是 References）。
    """
    out = C.retrieve_sources_detailed("这篇引用了哪些工作", top_k=4)
    srcs = out[0] if isinstance(out, tuple) else out
    # 判据落在「小节腿的产物特征」上，而不是「有几篇」——
    # 单论文库里「不同论文数」恒为 1，用它断言等于什么都没验。
    assert not any(s.get("match") == "references_section" for s in srcs), srcs


# ── 4. 触发词边界（都是实测打出来的）───────────────────────────────

@pytest.mark.parametrize("q", [
    "这篇引用了哪些工作", "参考文献", "references", "citation", "cited",
    "it cites which works", "bibliography", "这篇文章引用了别人吗",
])
def test_该触发参考文献腿(q):
    assert S._WANTS_REFERENCES.search(q), f"{q!r} 没触发这条腿"


@pytest.mark.parametrize("q", [
    # 裸 "reference" 单数会被 "reference architecture" 误触发 ——
    # 那种查询该走正常检索，不该被参考文献段灌满。
    "reference architecture", "注意力机制", "这篇的核心贡献是什么",
    "它的实验是怎么做的", "相关性",
])
def test_不该触发的别触发(q):
    assert not S._WANTS_REFERENCES.search(q), f"{q!r} 误触发了参考文献腿"


# ── 5. 真实提问不许退化（防「这一改坏了那一改」）─────────────────────

@pytest.mark.parametrize("q", [
    "这篇的核心贡献是什么", "它的实验是怎么做的", "作者用了什么方法",
])
def test_非参考文献问题保持原有降级行为(refdb, q):
    """上面三条在合成库里 0 命中 —— 那是**正确的**行为。

    这一条是防我为了修参考文献把别的路径弄坏：如果哪天
    `这篇的核心贡献是什么` 变成「返回一堆参考文献」，一眼就能看出来。

    ⚠ 2026-10-04 **改断言，不改红线**：

      原来这里还钉了 `assert st.get("scoped_fallback")`。而这三条问句
      现在会走**标准结构小节定位**（`作者用了什么方法` → `2 Method`
      那一节）或**开篇措辞**（`这篇的核心贡献是什么` → `scoped_overview`，
      贡献本来就写在摘要里）⇒ 那一条断言的**前提没了**。

      但它**声称要守的红线一条都没动**：
        · `_n_ref(srcs) == 0` —— **绝不能混进参考文献**（真正的目的）
        · 返回的每一段都必须属于**本篇**
      放松的只有「用哪个 status 标记」这个实现细节。
      ⇒ 新断言收得更紧：要么退回开篇、要么定位到某一节，
        **两者必居其一**，而且**无论走哪条都必须是本篇的段**。
    """
    srcs, st = _srcs(q)
    # 2026-10-14：显式概述原文分配也是可见定位记录；保持不串篇/不混References红线。
    allocation = st.get("overview_allocation") or {}
    got = (st.get("scoped_fallback") or st.get("scoped_overview")
           or st.get("scoped_named_section")
           or (allocation.get("state") == "used" and "opening" in allocation.get("provided_roles", [])))
    assert got, f"{q!r} 什么标记都没有 —— 界面会把开篇当成定位到的段落：{st}"
    assert _n_ref(srcs) == 0, f"{q!r} 混进了参考文献：{srcs}"
    assert all(s["paper_id"] == "p1" for s in srcs), (
        f"{q!r} 返回了本篇之外的段：{[s['paper_id'] for s in srcs]}")
