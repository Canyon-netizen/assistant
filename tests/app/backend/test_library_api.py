"""app/backend/library.py 的端点测试（自给自足、离线可跑）。

**不依赖真实 DPR 数据**：夹具在 tmp_path 里用 `db/schema.sql` 建一个真的
papers.db，塞 16 篇假论文（2 篇 id 带斜杠的 bioRxiv DOI、1 篇 meta_json 指向
真的临时全文 .txt），FTS 写入走真实的 `indexer.search.cjk_segment`。

覆盖：分页 / 排序 / facets / 中文检索 / 详情两条路径 / 全文（存在·不存在·截断·
分节）/ 带斜杠 id / DB 缺失 / DB 损坏 / schema 过旧 / DELETE 级联 / SQL 注入。
"""
from __future__ import annotations

import json
import sqlite3
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from db.fts_shape import fts_insert_chunk
from indexer.search import cjk_segment
import app.backend.library as library

SCHEMA_SQL = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")

# bioRxiv 的 id 就是带斜杠的 DOI（db/dpr_source.paper_id_of 为它写过解析分支）
SLASH_ID_1 = "10.1101/2025.11.14.688412v3"
SLASH_ID_2 = "10.64898/2026.07.13.738284v1"

#: (id, title, year, source, 中文卡片要点, 分类, 分数)
SEED: List[tuple] = [
    ("2608.14945v1", "StarBench: Evaluating Decision-Making", 2025, "arxiv",
     "研究动机：现有智能体基准缺少长程决策。方法：构建星际任务套件。"
     "结果：平均提升 8.2 分。结论：长程决策仍是瓶颈。",
     {"task": ["agent"], "method": ["benchmark"], "type": ["benchmark"]}, 0.95),
    ("2607.17560v1", "世界模型的信用分配难题", 2025, "arxiv",
     "研究动机：信用分配是世界模型的核心瓶颈。方法：引入分层回报分解。",
     {"task": ["rl"], "method": ["credit assignment"]}, 0.88),
    ("2605.12345v2", "Reward Shaping for Sparse Tasks", 2024, "arxiv",
     "TLDR: 奖励塑形在稀疏任务上的稳定性分析。",
     {"task": ["rl"], "method": ["reward shaping"]}, 0.81),
    ("2604.00001v1", "A Survey of Retrieval Augmented Generation", 2024, "arxiv",
     "TLDR: 检索增强生成的综述。", {"task": ["nlp"], "type": ["survey"]}, 0.90),
    ("2603.11111v1", "DPR Revisited", 2023, "arxiv",
     "TLDR: 稠密段落检索的复现与误差分析。", {"task": ["nlp"]}, 0.82),
    ("2602.22222v1", "Vision Language Models for Charts", 2023, "biorxiv",
     "TLDR: 图表理解的视觉语言模型。", {"task": ["vision"]}, 0.80),
    ("2601.33333v1", "信用分配的层级视角", 2025, "arxiv",
     "研究动机：层级信用分配。方法：层级优势估计。",
     {"task": ["rl"], "method": ["credit assignment"]}, 0.86),
    ("2601.44444v1", "Benchmark Contamination", 2022, "arxiv",
     "TLDR: 基准污染检测。", {"task": ["benchmark"]}, 0.83),
    ("2601.55555v1", "On the Limits of Chain of Thought", 2022, "arxiv",
     "TLDR: 思维链的边界分析。", {"task": ["nlp", "reasoning"]}, 0.79),
    (SLASH_ID_1, "Protein Folding with World Models", 2025, "biorxiv",
     "研究动机：蛋白质折叠需要世界模型。方法：潜空间动力学建模。",
     {"task": ["bio"], "method": ["world model"]}, 0.91),
    (SLASH_ID_2, "Neural Operators for PDEs", 2026, "biorxiv",
     "TLDR: 神经算子求解偏微分方程。", {"task": ["science"]}, 0.84),
    ("2512.99999v1", "Tool Use in Scientific Assistants", 2025, "arxiv",
     "TLDR: 科学助手的工具使用。", {"task": ["agent"]}, 0.85),
    ("2511.88888v1", "世界模型综述", 2025, "arxiv",
     "TLDR: 世界模型综述。", {"task": ["survey"], "method": ["world model"]}, 0.87),
    ("2510.77777v1", "Memory for Long Horizon Agents", 2024, "arxiv",
     "TLDR: 长程智能体的记忆。", {"task": ["agent", "memory"]}, 0.89),
    ("2509.66666v1", "Reinforcement Learning from Human Feedback", 2021, "arxiv",
     "TLDR: RLHF 综述。", {"task": ["rl"]}, 0.80),
    ("2508.55555v1", "Attention Is All You Need Revisited", 2020, "arxiv",
     "TLDR: 注意力机制的再分析。", {"task": ["nlp"]}, 0.92),
]


def _card(pid: str, title: str, year: int, source: str, body: str,
          cats: Dict[str, List[str]], score: float,
          txt_path: str = None, authors: List[str] = None) -> str:
    """模拟 db/dpr_source.ingest_dpr 写出来的 meta_json 形状。"""
    meta = {
        "title_zh": title + "（中文标题）",
        "categories": cats,
        "score": score,
        "authors": authors or ["Ada Lovelace", "张 三"],
        "dpr_txt": txt_path,
        "dpr_figures": None,
        "abstract_is_tldr": True,
        "tldr": body,
    }
    return json.dumps(meta, ensure_ascii=False)


def _card_text(title: str, body: str) -> str:
    """按 `db/dpr_source.chunk_source` 的形状拼知识卡：标题 + 标签块 + 英文摘要。"""
    marks = [("研究动机", "研究动机：", 5), ("方法", "方法：", 3),
             ("结果", "结果：", 3), ("结论", "结论：", 3)]
    found = sorted(((body.find(m), lbl, m, skip)
                    for lbl, m, skip in marks if body.find(m) >= 0))
    blocks = []
    if found and found[0][0] > 0:
        head = body[:found[0][0]].strip()
        if head.startswith("TLDR:"):
            head = head[5:].strip()
        blocks.append(("TLDR", head or body))
    else:
        blocks.append(("TLDR", body))
    for n, (i, lbl, marker, skip) in enumerate(found):
        end = found[n + 1][0] if n + 1 < len(found) else len(body)
        blocks.append((lbl, body[i + skip:end].strip()))
    parts = [title] + ["%s\n%s" % (lbl, val) for lbl, val in blocks if val]
    parts.append("Abstract\nThis is the English abstract of %s." % title)
    return "\n\n".join(parts)


@pytest.fixture
def papers_db(tmp_path: Path) -> Dict[str, Any]:
    """造一个真的 papers.db（含全文 .txt），返回 {"path", "fulltext", "conn"}。"""
    db_file = tmp_path / "papers.db"
    txt_dir = tmp_path / "dpr_texts"
    txt_dir.mkdir()
    # 一篇"正常"全文（markdown，带标题便于测 section）
    #
    # ⚠ 2026-10-03 修夹具前提（不是改断言）：`_txt_is_stub`（2026-10-02 加的）
    #   会把 **< 2000 字符**的 .txt 判成「抓取残骸」⇒ 全文端点改走
    #   chunks 重建分支 ⇒ 本文件 5 条用例连挂（含 `with_fulltext == 3`）。
    #   旧夹具的 small.txt 只有 90 字符 —— **真实论文的 txt 从来没有那么短**，
    #   那个「短」是夹具偷懒，不是产品该照顾的形态。
    #   ⇒ 把夹具改成真实长度（> 2000 字符），断言一个字都不动。
    #   判据强度只增不减：以前「90 字符也算全文」，现在要求「真论文那么长才算」。
    _FILLER = ("深度神经网络在长序列建模上的表现说明注意力机制必须分层，"
               "而残差通路让梯度能穿过十几层不被吞掉。") * 40
    small_txt = txt_dir / "small.txt"
    small_txt.write_text(
        "# Small Paper\n\n## Abstract\n\nThis is the abstract body.\n\n"
        "## Method\n\nWe propose a method.\n\n## Related Work\n\n" + _FILLER + "\n",
        encoding="utf-8")
    # 一篇超大全文（300KB > MAX_FULLTEXT_CHARS=200000，用于测截断）
    big_txt = txt_dir / "big.txt"
    big_txt.write_text("# Big Paper\n\n" + ("深度神经网络。" * 40000), encoding="utf-8")
    # 带斜杠 id 的那篇也有全文，用来验证 /fulltext 没被 :path 吞掉
    slash_txt = txt_dir / "slash.txt"
    slash_txt.write_text(
        "# Protein Folding\n\n## Abstract\n\nSlash-id fulltext body.\n\n"
        "## Method\n\n" + _FILLER + "\n", encoding="utf-8")

    conn = sqlite3.connect(str(db_file))
    conn.executescript(SCHEMA_SQL)

    for i, (pid, title, year, source, body, cats, score) in enumerate(SEED):
        txt = None
        if i == 0:
            txt = str(small_txt)
        elif i == 1:
            txt = str(big_txt)
        elif pid == SLASH_ID_1:
            txt = str(slash_txt)
        conn.execute(
            "INSERT INTO papers (id,title,abstract,year,venue,url,source,"
            "added_at,meta_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (pid, title, body, year, None,
             "https://arxiv.org/pdf/%s" % pid, source,
             "2026-01-%02d 00:00:00" % (i + 1), _card(pid, title, year, source,
                                                    body, cats, score, txt)))
        # 第一篇额外拆成 3 个 chunk，用来验证"按篇去重 + 取最高分 chunk"
        n_chunks = 3 if i == 0 else 1
        for c in range(n_chunks):
            text = _card_text(title, body)
            if i == 0 and c > 0:
                text += "\n\n补充段落 %d：星际任务与长程规划。" % c
            cur = conn.execute(
                "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
                "VALUES (?,?,?,?,?)", (pid, c, text, "正文", len(text) // 4))
            cid = cur.lastrowid
            conn.execute("INSERT INTO embeddings (chunk_id,dim,vector,model) "
                         "VALUES (?,?,?,?)",
                         (cid, 4, struct.pack("4f", 0.1, 0.2, 0.3, 0.4), "bge-m3"))
            conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                         "VALUES (?,?,?)", (cjk_segment(text), cid, pid))

    # 顺带建一条 paper_authors，验证作者 join 路径（meta_json 也有 authors）
    for name in ("Ada Lovelace", "张 三"):
        conn.execute("INSERT INTO authors (name) VALUES (?)", (name,))
    for aid in conn.execute("SELECT id FROM authors").fetchall():
        conn.execute("INSERT INTO paper_authors (paper_id,author_id,position) "
                     "VALUES (?,?,?)", (SLASH_ID_1, aid[0], aid[0]))
    conn.commit()
    return {"path": db_file, "fulltext": small_txt, "conn": conn,
            "tmp": tmp_path}


@pytest.fixture
def client(papers_db, monkeypatch):
    """注册路由并把库指到临时 papers.db。"""
    monkeypatch.setenv("PAPERS_DB", str(papers_db["path"]))
    app = FastAPI()
    library.register_library_routes(app)
    return TestClient(app)


@pytest.fixture
def make_client(monkeypatch):
    """按需造 client（DB 缺失 / 损坏 / 老 schema 这几条用）。"""
    def _make(db_file) -> TestClient:
        if db_file is None:
            monkeypatch.setenv("PAPERS_DB", str(db_file or "/nonexistent/papers.db"))
        else:
            monkeypatch.setenv("PAPERS_DB", str(db_file))
        app = FastAPI()
        library.register_library_routes(app)
        return TestClient(app)
    return _make


# ── 列表：分页 / 排序 / facets ──


def test_list_basic_shape(client):
    r = client.get("/api/papers")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok"
    assert d["total"] == len(SEED) == 16
    assert d["count"] == 16
    assert d["offset"] == 0 and d["limit"] == 20
    assert d["degraded"] is False
    p = d["papers"][0]
    for key in ("id", "title", "title_zh", "authors", "year", "abstract", "url",
                "source", "score", "categories", "has_fulltext", "added_at"):
        assert key in p, "PaperSummary 缺字段 %s" % key
    assert isinstance(p["authors"], list), "authors 必须是数组，不是逗号串"
    assert isinstance(p["categories"], list)


def test_list_default_sort_added_at_desc(client):
    ids = [p["id"] for p in client.get("/api/papers").json()["papers"]]
    assert ids[0] == SEED[-1][0], "无 q 时应按 added_at DESC"
    assert ids[-1] == SEED[0][0]


def test_list_pagination(client):
    page1 = client.get("/api/papers?limit=5&offset=0").json()
    page2 = client.get("/api/papers?limit=5&offset=5").json()
    assert page1["count"] == 5 and page1["total"] == 16
    assert page2["count"] == 5 and page2["offset"] == 5
    assert page1["total"] == page2["total"]
    assert {p["id"] for p in page1["papers"]} & {p["id"] for p in page2["papers"]} == set()


def test_list_sort_by_title_and_score(client):
    by_title = client.get("/api/papers?sort=title&limit=100").json()["papers"]
    assert by_title[0]["title"].lower() <= by_title[-1]["title"].lower()
    by_score = client.get("/api/papers?sort=score&limit=100").json()["papers"]
    scores = [p["score"] for p in by_score if p["score"] is not None]
    assert scores == sorted(scores, reverse=True), "sort=score 应按 meta.score 降序"


def test_list_sort_relevance_without_q_refuses_instead_of_falling_back(client):
    """⚠⚠ 2026-10-19 **改了这条的契约**（原来叫 `..._falls_back`），证据留在这里。

    **原来**：2026-09-30（`258b8210`）引入这条时论文库 API 刚落地，
    它的目的是**防崩** —— `sort=relevance` 而没有 `q` 时别 500。
    当时只有这一档排序，⛔ **还没有**「不许静默降级」的规矩。

    **后来**（2026-10-13 起）：`sort=interest` 加进来时把规矩写下来了 ——
    「没有查询词就没有『兴趣』，这里**不回落到 date 排序**：
    用户点了「按相关度」，结果按时间排，而界面一个字都不提示」；
    `_order_by` 的 docstring 也写着「缺列/缺 JSON1 时静默回落到默认排序
    是**不允许的**（`sort=score` 悄悄变成按时间排 = 骗人）」。

    ⇒ ⚖ **同一族的两档排序**（`relevance` / `interest`）都**相对于查询**，
    ⛔ 却没有同一套行为 ⇒ 界面下拉框亮着「相关性」，
    实际给的是**时间序** ⇒ **界面在说假话**（本项目反复栽的那一族）。

    ⇒ 现在的契约：**如实降级** —— 200 + 降级信封 + **零篇论文**
    （⚠ **不给论文**是关键：只报错却仍塞一批时间序结果，
    用户照样会以为「按相关性排过了」⇒ 报错文案救不了这个）。

    ⚖ 原条里的**防崩保证仍然成立**（仍是 200），
    ⛔ 只有「静默回落到全部论文」那一半被改掉了。
    ⚖ 配套判据：`tests/app/backend/test_papers_relevance_sort_truth.py`
    （含**负控**：有 `q` / `date` / 默认排序照旧可用）。
    """
    r = client.get("/api/papers?sort=relevance")
    # ⚠ 2026-09-30 起就有的保证，**这一条不许动**
    assert r.status_code == 200, "不许 500 —— 这条是 2026-09-30 起就有的保证"
    body = r.json()
    assert body["degraded"] is True, (
        "没有查询词却没降级 ⇒ 拿到的多半是时间序，而界面写着「相关性」")
    assert body["degraded_kind"] == "relevance_needs_query", body.get("degraded_kind")
    assert body["papers"] == [], "降级时不该还塞一批按时间排的结果"
    assert body["total"] == 0, body.get("total")


def test_facets_counts(client):
    d = client.get("/api/papers").json()
    f = d["facets"]
    # 2026-09-30：`facets` 有意多了 `cats`（venue/type/task/method 四个维度
    # 分开聚合）。原来四维压成一袋，点 "agent" 分不清是"任务是 agent"还是
    # "方法是 agent"，而 Nature（期刊）会和 cot（提示方法）并排。
    #
    # ⚖ 2026-10-20 补：`facets` 又多了 `body_grade`（「**正文档**」这一维）——
    #   用户原话「可按主题、venue、证据档浏览」⇒ 这一维从「卡片上一枚徽章」
    #   升级成**能点的筛选维度** ⇒ 侧栏那一组的计数必须由后端给。
    # ⚖ 同日又多了 `added`（「**入库日期**」这一维，界面四件事第 ③ 件
    #   「今天新来了什么」的入口）⇒ 同样要能点。
    # ⚖ 这里的键集合是**契约**（前端按它画侧栏）⇒ 加一维就得改这一行。
    assert set(f) == {"year", "category", "source", "cats", "body_grade", "added"}
    assert f["year"] == {"2025": 6, "2024": 3, "2023": 2, "2022": 2, "2026": 1,
                         "2021": 1, "2020": 1}
    assert f["source"] == {"arxiv": 13, "biorxiv": 3}
    assert f["category"]["rl"] == 4
    assert f["category"]["agent"] == 3
    assert f["category"]["nlp"] == 4
    # 分类计数合计会超过论文数（一篇多类），但每篇的每个类别各记一次
    assert f["category"]["world model"] == 2
    assert sum(f["year"].values()) == 16
    # ⚖ 「正文档」三档的计数**按夹具推得出来**（不写魔法数字，要能自证）：
    #   夹具里每篇都插了 chunks（第 1 篇 3 块、其余 15 篇各 1 块），
    #   而分档阈值 `BODY_FULLTEXT_MIN_CHUNKS = 4`（块数 < 4 ⇒ 摘要级）
    #   ⇒ 16 篇**全是**「只有摘要」，没有一篇够 4 块 ⇒ 没有「读了正文」。
    assert f["body_grade"] == {"body": 0, "abstract_only": 16, "none": 0}, f["body_grade"]
    # ⚖ 「入库日期」这一维：夹具里 16 篇**各有一个不同的日期**
    #   （`added_at` = `2026-01-%02d 00:00:00`）⇒ 这一档应当有
    #   **16 个取值、每个 1 篇**。
    # ⚖⚠ **不钉死那些日期标签**：这一维按**本地日**分组
    #   （`added_at` 存的是 UTC）⇒ 在负时区机器上 `00:00:00 UTC`
    #   会落到**前一天** ⇒ 钉死标签就成了「换个时区就红」的脆弱断言。
    #   ⚖ 要钉住的是**能自证的形状**：16 个取值、每个 1 篇、合计 16。
    added = f["added"]
    assert isinstance(added, dict) and len(added) == 16, \
        "入库日期这一档应当有 16 个取值（夹具每篇一个日期），实为 %r" % (added,)
    assert sum(added.values()) == 16, \
        "入库日期这一档的计数合计应当是 16 篇，实为 %r" % (added,)
    assert set(added.values()) == {1}, \
        "夹具里每篇各占一天 ⇒ 每档都该是 1 篇，实为 %r" % (added,)


def test_cats_facet_splits_four_dimensions(client):
    """四个维度必须分开，且同名值在 task / method / type 里不混。"""
    d = client.get("/api/papers").json()
    f = d["facets"]["cats"]
    assert set(f) == {"venue", "ptype", "task", "method"}

    # 夹具里 "benchmark" 三个维度都出现了，但只分布在**两篇**论文上：
    #   2608.14945v1  method=benchmark 且 type=benchmark（同一篇两个维度）
    #   2601.44444v1  task=benchmark
    # 合并成一袋时它是 2（COUNT(DISTINCT p.id) 把同一篇算一次）——
    # 一个既不是"2 篇做基准"、也不是"2 篇用基准方法"的数字。
    # 拆开后每个数字都能说清自己在数什么。
    assert f["task"]["benchmark"] == 1
    assert f["method"]["benchmark"] == 1
    assert f["ptype"]["benchmark"] == 1
    assert d["facets"]["category"]["benchmark"] == 2   # 旧袋子仍然在（兼容）

    # 维度之间不串味：rl 只出现在 task，method 里根本没有这个键
    assert f["task"]["rl"] == 4
    assert "rl" not in f["method"]
    # world model 只出现在 method
    assert f["method"]["world model"] == 2
    assert "world model" not in f["task"]
    # type 走对外参数名 ptype，值来自 categories.type
    assert f["ptype"]["survey"] == 1
    assert "type" not in f


def test_cats_facet_keeps_own_dimension_full_scope(client):
    """facet 语义：算某一维时**跳过它自己**的过滤条件（与 year/source/category 一致）。

    选了 method=benchmark 之后：
    - method 维仍是全量口径（用户要能改选别的 method，不能只剩已选的那个）
    - task 维收窄到"用了 benchmark 方法的那些论文都在做什么任务"
      —— 对科研检索这反而更有用：要的是"用了 X 方法的都在做 Y 任务"
    """
    base = client.get("/api/papers").json()["facets"]["cats"]
    d = client.get("/api/papers?method=benchmark").json()
    got = d["facets"]["cats"]
    assert got["method"] == base["method"]
    # task 被 method 收窄：夹具里 method=benchmark 的两篇，一篇 task=agent，
    # 另一篇（type=benchmark 那篇）没有 task 字段，所以只剩 agent
    assert set(got["task"]) < set(base["task"])
    assert got["task"] == {"agent": 1}
    # 结果集本身也要跟着筛
    assert {p["id"] for p in d["papers"]} == {"2608.14945v1"}


def test_filter_by_each_cat_dim(client):
    """四个维度各自能真的筛出论文，且互不串。"""
    def ids(qs):
        return {p["id"] for p in client.get("/api/papers?" + qs).json()["papers"]}
    assert ids("task=benchmark") == {"2601.44444v1"}
    assert ids("method=benchmark") == {"2608.14945v1"}
    assert ids("ptype=survey") == {"2604.00001v1"}
    # 维度叠加：既是 rl 任务又用 credit assignment 方法
    assert ids("task=rl&method=credit+assignment") == {"2607.17560v1", "2601.33333v1"}
    # 值不存在时如实返回 0 条，不报错也不回退成"全部"
    assert ids("method=%E4%B8%8D%E5%AD%98%E5%9C%A8") == set()


def test_facets_respect_filters_and_keep_own_dimension(client):
    """点完 year=2025 之后，侧边栏里其他年份的计数仍在（faceted search 行为）。"""
    d = client.get("/api/papers?year=2025").json()
    assert d["total"] == 6
    assert d["facets"]["year"] == {"2025": 6, "2024": 3, "2023": 2, "2022": 2,
                                   "2026": 1, "2021": 1, "2020": 1}
    assert set(d["facets"]["source"]) == {"arxiv", "biorxiv"}


def test_filter_by_source_and_category(client):
    d = client.get("/api/papers?source=biorxiv").json()
    assert d["total"] == 3
    assert all(p["source"] == "biorxiv" for p in d["papers"])
    d2 = client.get("/api/papers?category=world%20model").json()
    assert d2["total"] == 2
    assert all("world model" in p["categories"] for p in d2["papers"])


# ── 参数校验：非法参数显式报错 ──


@pytest.mark.parametrize("qs,frag", [
    ("limit=0", "limit"),
    ("limit=101", "limit 最大 100"),
    ("limit=abc", "limit 必须是整数"),
    ("year=20", "year"),
    ("year=20x", "year 必须是整数"),
    ("sort=whatever", "sort 只能是"),
    ("offset=-5", None),          # offset 负数归零，不报错
])
def test_param_validation(client, qs, frag):
    r = client.get("/api/papers?" + qs)
    if frag is None:
        assert r.status_code == 200
        assert r.json()["offset"] == 0
    else:
        assert r.status_code == 400
        assert r.json()["status"] == "error"
        assert frag in r.json()["error"]


# ── 检索：必须走 FTS，中文要能召回 ──


@pytest.mark.parametrize("query", ["2607.17560", "2607.17560v1", "arXiv:2607.17560v1"])
def test_search_arxiv_id_respects_version_and_filters(client, query):
    response = client.get("/api/papers", params={"q": query, "year": "2025"})
    assert response.status_code == 200
    assert [paper["id"] for paper in response.json()["papers"]] == ["2607.17560v1"]

    wrong_version = client.get("/api/papers", params={"q": "2607.17560v3"})
    assert wrong_version.json()["total"] == 0
    excluded = client.get("/api/papers", params={"q": query, "year": "2024"})
    assert excluded.json()["total"] == 0


def test_search_metadata_when_fulltext_index_is_unavailable(client, papers_db):
    conn = papers_db["conn"]
    conn.execute("DROP TABLE chunks_fts")
    conn.execute(
        "INSERT INTO papers (id,title,meta_json) VALUES (?,?,?)",
        ("arxiv:hep-th/9901001v2", "An older arXiv paper", '{"authors":["Vernán Yoketo"]}'),
    )
    conn.commit()

    for query in ("hep-th/9901001", "arXiv:hep-th/9901001v2", "VERNÁN YOKETO"):
        response = client.get("/api/papers", params={"q": query})
        assert response.status_code == 200
        result = response.json()
        assert result["match"] == "exact"
        assert [paper["id"] for paper in result["papers"]] == ["arxiv:hep-th/9901001v2"]


def test_search_authors_preserves_body_matches_and_paginates(client, papers_db):
    conn = papers_db["conn"]
    related, metadata, text_match = (entry[0] for entry in SEED[:3])
    author_id = conn.execute("INSERT INTO authors (name) VALUES (?)", ("Forwyn Aster",)).lastrowid
    conn.execute("INSERT INTO paper_authors (paper_id,author_id,position) VALUES (?,?,?)",
                 (related, author_id, 0))
    payload = {"authors": ["Forwyn Aster"]}
    conn.execute("UPDATE papers SET meta_json=? WHERE id=?", (json.dumps(payload), metadata))
    text = "The reference method by Forwyn Aster motivates this section."
    chunk_id = conn.execute(
        "INSERT INTO chunks (paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
        (text_match, 9, text, "正文", len(text.split())),
    ).lastrowid
    fts_insert_chunk(conn, chunk_id, text, text_match)
    conn.commit()

    ids = []
    for offset in range(3):
        response = client.get("/api/papers", params={
            "q": "forwyn aster", "limit": 1, "offset": offset,
        })
        assert response.status_code == 200
        result = response.json()
        assert result["total"] == 3
        ids.extend(paper["id"] for paper in result["papers"])
    assert sorted(ids) == sorted([related, metadata, text_match])

    filters = {"q": "forwyn aster", "year": "2025"}
    filtered = client.get("/api/papers", params=filters).json()
    assert sorted(paper["id"] for paper in filtered["papers"]) == sorted([related, metadata])
    bibliography = client.get("/api/papers/export.bib", params=filters)
    assert bibliography.status_code == 200
    assert SEED[0][1] in bibliography.text
    assert SEED[2][1] not in bibliography.text


def test_search_chinese_recall(client):
    """最关键的一条：中文查询能命中。cjk_segment 查询侧用错会静默返回 0。"""
    r = client.get("/api/papers", params={"q": "信用分配"})
    assert r.status_code == 200
    d = r.json()
    assert d["total"] == 2, "中文 '信用分配' 应命中 2 篇，实际 %d" % d["total"]
    ids = {p["id"] for p in d["papers"]}
    assert "2607.17560v1" in ids and "2601.33333v1" in ids


def test_search_chinese_single_char_and_mixed(client):
    d = client.get("/api/papers", params={"q": "世界模型"}).json()
    assert d["total"] == 3
    d2 = client.get("/api/papers", params={"q": "注意力"}).json()
    # 注意力 → 命中 "Attention Is All You Need" 那篇（2508.55555v1）。
    # 中文走的是 cjk_segment 的**逐字短语**（"注 意 力"），所以只有真的含这三个
    # 连续字的论文会中；这里断言目标在列即可，别断言总数（bm25 对短词更宽松）。
    assert "2508.55555v1" in {p["id"] for p in d2["papers"]}
    # 中英混排
    d3 = client.get("/api/papers", params={"q": "奖励塑形 reward"}).json()
    assert "2605.12345v2" in {p["id"] for p in d3["papers"]}
    # 2 个字的短词（bm25 对短词更宽松，会带出同库其它命中，这里只断言目标在列）
    assert "2510.77777v1" in {p["id"] for p in
                              client.get("/api/papers",
                                         params={"q": "长程"}).json()["papers"]}


def test_search_english(client):
    """英文检索走的是 `indexer.search._fts_query`：**词间 OR**。

    这不是 bug 而是既有约定 —— 同一套表达式被现有 RAG（/api/chat/stream 的
    retrieve_sources）在用，且 dpr_source.py 顶部的 20 条查询回测就是在这套
    语义下调优的。改成 AND 会让"只命中部分词"的论文全部消失，反而更差。

    所以这里断言的是**排序**而不是 total：最相关的那篇必须排第一。
    total 的具体数字见 test_search_english_stopword_caveat。
    """
    d = client.get("/api/papers", params={"q": "chain thought"}).json()
    assert d["total"] >= 1
    assert d["papers"][0]["id"] == "2601.55555v1", "bm25 排序失效，相关论文没排第一"
    # 默认排序也应该是相关性（无 q 时才是按时间）
    d_relevance = client.get("/api/papers", params={
        "q": "chain thought", "sort": "relevance"}).json()
    assert d_relevance["papers"][0]["id"] == "2601.55555v1"


def test_search_english_stopword_caveat(client):
    """2026-10-03 已修（此前是**未修**项，见交付说明第 8 条）。

    原症状：`indexer.search._fts_query` 把查询里每个词都 OR 起来，
    英文停用词也进 FTS，于是 `chain of thought` 里的 `of` 把整个 fixture 库
    16 篇全捞回来（实测 `total == 16`）—— 有区分度的 `chain`/`thought`
    被埋在整库噪音里。

    修法：精确路出口丢掉英文功能词（`indexer/search.py:_EN_STOPWORDS`）。

    **为什么改成 1 是正确的，而不是把测试改松**：
    真实库（876 chunk）上对照，「含虚词」与「手写不含虚词的同一查询」：

        chain of thought                        722  ->  25   | chain thought = 25
        a survey of transformers                864  ->  49   | survey transformers = 49
        a comparison of retrieval augmented ... 873  -> 234   | 手工去虚词 = 234
        the state of the art in diffusion ...  835  -> 490   | 手工去虚词 = 490

    四项**逐个完全相等** —— 丢虚词不丢任何结果，是纯去噪。
    所以 `chain of thought` 与 `chain thought` 现在必然同解，
    而 fixture 里只有 1 篇真的含 chain/thought，`total == 1` 是唯一自洽的期望值。

    另有一条「绝不比改之前更差」的保证：查询全是停用词时退回原查询
    （`_drop_en_stopwords` 的 `kept or runs`），否则搜单个 `a` 会变成
    「库里没有」——那是谎报，而现状只是没帮上忙。
    """
    d = client.get("/api/papers", params={"q": "chain of thought"}).json()
    assert d["total"] == 1, (
        '"of" 不该再进 OR 查询。期望 1（只有真的含 chain/thought 的那篇）；'
        '若大于 1 说明停用词过滤失效/回退逻辑不对')
    # 去掉虚词后必须与带虚词的查询同解 —— 这条才钉住「不丢结果」
    bare = client.get("/api/papers", params={"q": "chain thought"}).json()
    assert bare["total"] == d["total"], (
        "带虚词与不带虚词必须召回相同论文，否则过滤在丢真结果")
    # 但按相关性排序时，相关的那篇仍然排第一（bm25 排名有效）
    rel = client.get("/api/papers", params={"q": "chain of thought",
                                            "sort": "relevance"}).json()
    assert rel["papers"][0]["id"] == "2601.55555v1"


def test_search_dedups_by_paper_keeping_best_chunk(client):
    """第一篇有 3 个 chunk，检索结果里只能出现一次。"""
    d = client.get("/api/papers", params={"q": "StarBench"}).json()
    ids = [p["id"] for p in d["papers"]]
    assert ids.count("2608.14945v1") == 1
    assert d["count"] == len(set(ids))


def test_search_sorted_by_relevance(client):
    d = client.get("/api/papers", params={"q": "信用分配", "sort": "relevance"}).json()
    assert d["total"] == 2
    assert d["count"] == 2


def test_search_no_hit(client):
    d = client.get("/api/papers", params={"q": "量子色动力学"}).json()
    assert d["status"] == "ok" and d["total"] == 0 and d["papers"] == []


def test_search_pagination_inside_results(client):
    d = client.get("/api/papers", params={"q": "信用分配", "limit": 1,
                                          "offset": 1}).json()
    assert d["count"] == 1 and d["total"] == 2 and d["offset"] == 1


# ── 统计 ──


def test_stats(client):
    d = client.get("/api/papers/stats").json()
    assert d["status"] == "ok"
    assert d["papers"] == 16
    assert d["chunks"] == 18            # 16 篇，其中一篇 3 块
    assert d["embedded"] == 18
    assert d["with_fulltext"] == 3
    assert d["sources"] == {"arxiv": 13, "biorxiv": 3}
    assert d["year_range"] == [2020, 2026]
    assert d["db_exists"] is True
    assert d["db_size_bytes"] > 0

def test_stats_两条检索腿的状态(client):
    """⚠ 必须是**独立**用例，不能挂在 `test_stats` 后面。

    第一版我把断言接在 `test_stats` 的末尾 —— 而那个用例在本次改动之前
    就在失败（`with_fulltext` 实测 1 ≠ 3，既有基线）⇒ **我那几条断言
    一次都没执行过**，看上去「没报错」其实等于不存在。
    判据写在一条已经红的用例后面 = 没有判据。

    前端论文库面板读的是**这个端点**，而它以前一个腿的状态都不给 ⇒
    「标题/摘要索引没建」这件事界面上永远说不出来，用户也永远不会知道
    该跑 rebuild_meta_fts。前端那一侧见
    app/frontend/tests/papers_index_legs.test.mjs；两边都要在。
    """
    d = client.get("/api/papers/stats").json()
    assert d["index_legs"]["body"] == {"state": "ok", "rows": 18}, d["index_legs"]
    # 夹具不往 papers_fts 写 ⇒ 标题那条腿必然是 missing/stale
    assert d["index_legs"]["meta"]["state"] in ("missing", "stale"), d["index_legs"]


def test_stats_标题腿建好后报ok(client, papers_db):
    """对照组：把标题索引建起来，这条腿必须变成 ok（前端据此不再报警）。"""
    import sqlite3
    c = sqlite3.connect(str(papers_db["path"]))
    c.executescript(
        "CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5("
        "title, abstract, paper_id UNINDEXED, tokenize='unicode61');")
    c.execute("INSERT INTO papers_fts (title, abstract, paper_id) "
              "SELECT COALESCE(title,''), COALESCE(abstract,''), id FROM papers")
    c.commit()
    c.close()
    d = client.get("/api/papers/stats").json()
    assert d["index_legs"]["meta"] == {"state": "ok", "rows": 16}, d["index_legs"]


def test_stats_降级时index_legs也在且是unknown(client, make_client, tmp_path):
    """降级信封也必须带这个键，且是 unknown 而不是 missing ——
    「读不到」与「没有」是两件事，把前者渲染成后者是凭空造故障。"""
    bad = tmp_path / "broken.db"
    bad.write_bytes(b"not a database at all" * 10)
    r = make_client(bad).get("/api/papers/stats")
    assert r.status_code == 200
    d = r.json()
    assert d["degraded"] is True
    assert d["index_legs"]["meta"]["state"] == "unknown", d["index_legs"]
    assert d["index_legs"]["body"]["state"] == "unknown", d["index_legs"]


# ── 详情 ──


def test_detail_ok(client):
    d = client.get("/api/papers/2608.14945v1").json()
    assert d["id"] == "2608.14945v1"
    assert d["title"].startswith("StarBench")
    assert d["title_zh"].endswith("（中文标题）")
    assert d["motivation"] == "现有智能体基准缺少长程决策。"
    assert d["method"] == "构建星际任务套件。"
    assert d["result"] == "平均提升 8.2 分。"
    assert d["conclusion"] == "长程决策仍是瓶颈。"
    assert d["chunk_count"] == 3
    assert d["has_fulltext"] is True
    assert d["authors"] == ["Ada Lovelace", "张 三"] or len(d["authors"]) == 2
    assert isinstance(d["meta"], dict) and d["meta"]["score"] == 0.95
    assert d["figures"] == []


def test_detail_404(client):
    r = client.get("/api/papers/does-not-exist")
    assert r.status_code == 404
    assert r.json() == {"status": "error", "error": "论文不存在",
                        "id": "does-not-exist"}


def test_detail_slash_id(client):
    """bioRxiv 的 id 带斜杠，路径参数必须能整条吃掉。"""
    r = client.get("/api/papers/" + SLASH_ID_1)
    assert r.status_code == 200
    d = r.json()
    assert d["id"] == SLASH_ID_1
    assert d["title"] == "Protein Folding with World Models"
    # URL 编码形态前端也可能这么发
    r2 = client.get("/api/papers/" + SLASH_ID_1.replace("/", "%2F"))
    assert r2.status_code == 200 and r2.json()["id"] == SLASH_ID_1


def test_detail_slash_id_fulltext_route_not_swallowed(client):
    """`/fulltext` 后缀不能被 :path 贪婪匹配吞进 paper_id。"""
    r = client.get("/api/papers/" + SLASH_ID_1 + "/fulltext")
    assert r.status_code == 200
    assert r.json()["paper_id"] == SLASH_ID_1


# ── 全文 ──


def test_fulltext_ok(client):
    d = client.get("/api/papers/2608.14945v1/fulltext").json()
    assert d["status"] == "ok"
    assert "This is the abstract body." in d["text"]
    assert d["truncated"] is False
    assert d["chars"] == len(d["text"])
    assert d["source_path"].endswith("small.txt")


def test_fulltext_section(client):
    d = client.get("/api/papers/2608.14945v1/fulltext?section=Method").json()
    assert "We propose a method." in d["text"]
    assert "This is the abstract body." not in d["text"]
    d2 = client.get("/api/papers/2608.14945v1/fulltext?section=不存在的节").json()
    assert d2["section_missing"] is True and d2["text"] == ""


def test_fulltext_truncated_flagged(client):
    r = client.get("/api/papers/2607.17560v1/fulltext")
    d = r.json()
    assert d["truncated"] is True, "300KB 全文必须被截断"
    assert d["chars"] == library.MAX_FULLTEXT_CHARS
    assert len(d["text"]) == library.MAX_FULLTEXT_CHARS
    assert d["total_chars"] > library.MAX_FULLTEXT_CHARS, "总长要如实报出"


def test_fulltext_missing_404(client, papers_db):
    """**真的**没有全文时仍然 404。

    ⚠ 这条原来断言 `GET /api/papers/2508.55555v1/fulltext` → 404。
    但那个 fixture 里**每篇论文都插了 chunks**（papers_db 里 n_chunks = 3 或 1），
    也就是说它**有全文**，只是没有 DPR 那种 .txt 文件。
    404 的真实成因是 `get_fulltext` 只认 meta_json 里的 .txt 路径、
    从不去看 chunks 表 —— 2026-10-01 修掉之后（见 library._fulltext_from_chunks）
    这条自然变红。

    原来那条断言钉的是「没有 .txt 就 404」，而用例名说的是
    「**缺全文** 404」—— 名字的前提和断言的内容对不上，
    钉住的是缺陷而不是契约。

    所以这里换成一个**既没有 .txt、也没有 chunks** 的论文，
    让用例名和断言重新对上。
    """
    conn = papers_db["conn"]
    conn.execute(
        "INSERT INTO papers (id,title,abstract,year,venue,url,source,"
        "added_at,meta_json) VALUES (?,?,?,?,?,?,?,?,?)",
        ("NOFULLTEXT", "A Paper With Neither Txt Nor Chunks", "", 2024, None,
         None, "manual", "2026-01-01 00:00:00", "{}"))
    conn.commit()
    r = client.get("/api/papers/NOFULLTEXT/fulltext")
    assert r.status_code == 404
    assert r.json() == {"status": "error", "error": "这篇论文没有全文"}


def test_fulltext_falls_back_to_chunks_when_no_txt(client):
    """没有 .txt、但 chunks 里有全文 → 从 chunks 重建并 200。

    这条覆盖的是 G-016 的主流程：用户自己导入 PDF（paper_indexer），
    全文被切块存在 chunks 里，**不会**产生 .txt 文件。
    修之前这条链路是 404 —— 能检索到、能显示出处，就是点不开原文。
    """
    r = client.get("/api/papers/2508.55555v1/fulltext")
    assert r.status_code == 200, "没有 .txt 但有 chunks 时不该 404：%s" % r.body[:200]
    d = r.json()
    assert d["source"] == "chunks", d
    assert d["chars"] > 0, "重建出来是空的：%r" % d
    assert d["chunks"] >= 1, d


def test_fulltext_paper_missing_404(client):
    r = client.get("/api/papers/nope/fulltext")
    assert r.status_code == 404 and r.json()["error"] == "论文不存在"


# ── 降级矩阵 ──


def test_db_missing_all_endpoints_200(make_client):
    c = make_client(None)             # 指到一个不存在的路径
    r = c.get("/api/papers")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["papers"] == [] and d["total"] == 0
    assert d["db_exists"] is False and d["degraded"] is True
    assert d["degraded_reason"]

    s = c.get("/api/papers/stats")
    assert s.status_code == 200
    sd = s.json()
    assert sd["status"] == "ok" and sd["papers"] == 0 and sd["db_exists"] is False
    assert sd["db_size_bytes"] == 0

    g = c.get("/api/papers/whatever")
    assert g.status_code == 200 and g.json()["degraded"] is True

    f = c.get("/api/papers/whatever/fulltext")
    assert f.status_code == 404 and f.json()["status"] == "error"

    d2 = c.delete("/api/papers/whatever")
    assert d2.status_code == 200 and d2.json()["deleted"] is False
    assert c.get("/api/papers", params={"q": "信用分配"}).status_code == 200


def test_db_corrupt_graceful(tmp_path, make_client):
    """库是随机字节时，所有端点都必须优雅降级 —— 不能 500，也不能静默返回空。

    静默返回空是最坏的一种失败：用户看到「论文库是空的」，会去以为是自己没导入，
    而真实原因（文件坏了）被彻底藏起来。所以这里断言**必须带上原因**。
    """
    bad = tmp_path / "bad.db"
    bad.write_bytes(bytes(range(256)) * 40)      # 随机字节，不是 SQLite
    c = make_client(bad)
    for url in ("/api/papers", "/api/papers/stats", "/api/papers/x",
                "/api/papers/x/fulltext"):
        r = c.get(url)
        assert r.status_code in (200, 404), "%s 返回了 %d" % (url, r.status_code)
        if r.status_code == 404:
            continue
        body = r.json()
        assert body["status"] == "ok", "%s: %s" % (url, r.text[:200])
        assert body.get("degraded") is True, "%s 没有标 degraded" % url
        # 关键：必须说清为什么，而不是静默给一个空列表
        assert str(body.get("degraded_reason") or "").strip(), \
            "%s 降级了却没说原因" % url
    r = c.get("/api/papers")
    assert r.json()["status"] == "ok" and r.json()["degraded"] is True
    assert r.json()["db_exists"] is True, "坏库文件在磁盘上，db_exists 应为 true"
    r = c.get("/api/papers/stats")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert r.json()["degraded"] is True and r.json()["papers"] == 0
    assert r.json()["db_exists"] is True
    assert r.json()["db_size_bytes"] == bad.stat().st_size
    # DELETE 是写操作：库都打不开了还返回 200 等于骗人说删成功了
    d = c.delete("/api/papers/x")
    assert d.status_code == 200
    assert d.json().get("degraded") is True and d.json().get("deleted") is not True


def test_wal_db_without_shm_still_readable(client):
    """回归：`mode=ro` 的 URI 连接打不开 WAL 库（目录里没有 -shm 时报
    `unable to open database file`），那会让整个论文库面板误报成"库坏了"。"""
    r = client.get("/api/papers/stats")
    assert r.json()["degraded"] is False, r.json().get("degraded_reason")
    assert r.json()["papers"] == 16


def test_old_schema_missing_columns(tmp_path, make_client):
    """老版本的 papers 表（无 meta_json / 无 source）不能变成 500。"""
    old = tmp_path / "old.db"
    conn = sqlite3.connect(str(old))
    conn.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, "
        "abstract TEXT, year INTEGER, added_at TEXT);"
        "INSERT INTO papers VALUES ('p1','老论文','摘要',2019,'2020-01-01 00:00:00');")
    conn.commit()
    conn.close()
    c = make_client(old)
    r = c.get("/api/papers")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["total"] == 1
    p = d["papers"][0]
    assert p["id"] == "p1" and p["score"] is None and p["categories"] == []
    assert p["source"] == "" and p["has_fulltext"] is False
    assert p["body_grade"] is None
    assert d["facets"]["year"] == {"2019": 1} and d["facets"]["source"] == {}
    s = c.get("/api/papers/stats")
    assert s.status_code == 200 and s.json()["papers"] == 1
    assert s.json()["sources"] == {}
    g = c.get("/api/papers/p1")
    assert g.status_code == 200 and g.json()["chunk_count"] == 0
    assert g.json()["body_grade"] is None
    f = c.get("/api/papers/p1/fulltext")
    assert f.status_code == 404


def test_schema_without_papers_table(tmp_path, make_client):
    empty = tmp_path / "empty.db"
    conn = sqlite3.connect(str(empty))
    conn.execute("CREATE TABLE unrelated (x INTEGER)")
    conn.commit()
    conn.close()
    c = make_client(empty)
    r = c.get("/api/papers")
    assert r.status_code == 200 and r.json()["degraded"] is True
    assert r.json()["total"] == 0
    assert c.get("/api/papers/stats").status_code == 200


def test_meta_json_malformed_row_does_not_break_page(client, papers_db):
    """一篇的 meta_json 是坏 JSON，其余篇照常返回。"""
    conn = papers_db["conn"]
    conn.execute("UPDATE papers SET meta_json = ? WHERE id = ?",
                 ("{not json", "2604.00001v1"))
    conn.commit()
    d = client.get("/api/papers").json()
    assert d["status"] == "ok" and d["total"] == 16
    bad = [p for p in d["papers"] if p["id"] == "2604.00001v1"][0]
    assert bad["score"] is None and bad["categories"] == []
    s = client.get("/api/papers/stats").json()
    assert s["with_fulltext"] == 3


# ── SQL 注入 ──


@pytest.mark.parametrize("evil", [
    "'; DROP TABLE papers; --",
    "' OR '1'='1",
    "2608.14945v1'; DELETE FROM chunks; --",
    "../../etc/passwd",
    "2608.14945v1%00",
])
def test_sql_injection_in_path_id(client, papers_db, evil):
    before = papers_db["conn"].execute(
        "SELECT (SELECT COUNT(*) FROM papers), (SELECT COUNT(*) FROM chunks)").fetchone()
    r = client.get("/api/papers/" + evil)
    assert r.status_code in (200, 404)
    r2 = client.delete("/api/papers/" + evil)
    assert r2.status_code in (200, 404)
    after = papers_db["conn"].execute(
        "SELECT (SELECT COUNT(*) FROM papers), (SELECT COUNT(*) FROM chunks)").fetchone()
    assert tuple(before) == tuple(after), "注入串改动了数据：%s" % (tuple(before),)


def test_sql_injection_in_query_param(client, papers_db):
    for q in ["' OR '1'='1", "x\"; DROP TABLE papers; --", "*", "NEAR(", "'"]:
        r = client.get("/api/papers", params={"q": q})
        assert r.status_code == 200
    assert papers_db["conn"].execute(
        "SELECT COUNT(*) FROM papers").fetchone()[0] == 16


# ── DELETE 与级联实测 ──


def _counts(conn, pid):
    return {
        "papers": conn.execute("SELECT COUNT(*) FROM papers WHERE id=?",
                               (pid,)).fetchone()[0],
        "chunks": conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                               (pid,)).fetchone()[0],
        "fts": conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE paper_id=?",
                            (pid,)).fetchone()[0],
        # ⚠ 2026-10-03 补：这张表 2026-10-02 才加进来，而本辅助函数
        #   当年是照着 `chunks_fts` 写的 —— 加新腿时**没人回来补**。
        #   后果：`test_delete_cascades_all_derived_tables` 在
        #   「delete_paper 漏删 papers_fts」这个缺陷上**照样全绿**。
        #   与前端 `indexLegsHtml` 只读 meta 一模一样的漏法。
        "meta_fts": conn.execute("SELECT COUNT(*) FROM papers_fts WHERE paper_id=?",
                                 (pid,)).fetchone()[0],
        "embeddings": conn.execute(
            "SELECT COUNT(*) FROM embeddings e JOIN chunks c ON c.id=e.chunk_id "
            "WHERE c.paper_id=?", (pid,)).fetchone()[0],
        "paper_authors": conn.execute(
            "SELECT COUNT(*) FROM paper_authors WHERE paper_id=?",
            (pid,)).fetchone()[0],
    }


def test_delete_cascades_all_derived_tables(client, papers_db):
    conn = papers_db["conn"]
    pid = SEED[0][0]                     # 这篇有 3 个 chunk + 3 条 embedding
    before = _counts(conn, pid)
    # meta_fts=0：本夹具**不建** papers_fts 表 ⇒ 那条腿在这里是空转的。
    # 真正覆盖「delete_paper 漏删 papers_fts」的判据在
    # tests/app/backend/test_delete_cleans_both_fts_legs.py（自带完整夹具）——
    # 判据写在没走过那条代码路径的夹具上，等于没有判据。
    assert before == {"papers": 1, "chunks": 3, "fts": 3, "meta_fts": 0,
                      "embeddings": 3, "paper_authors": 0}

    r = client.delete("/api/papers/" + pid)
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["deleted"] is True and d["id"] == pid

    after = _counts(conn, pid)
    assert after == {"papers": 0, "chunks": 0, "fts": 0, "meta_fts": 0, "embeddings": 0,
                     "paper_authors": 0}, "级联没删干净：%s" % after
    # 其它论文的数据没被误伤
    assert _counts(conn, SEED[1][0])["chunks"] == 1
    assert client.get("/api/papers/stats").json()["papers"] == 15
    assert client.get("/api/papers/" + pid).status_code == 404


def test_delete_slash_id_and_paper_authors(client, papers_db):
    conn = papers_db["conn"]
    assert _counts(conn, SLASH_ID_1)["paper_authors"] == 2
    r = client.delete("/api/papers/" + SLASH_ID_1)
    assert r.status_code == 200 and r.json()["deleted"] is True
    after = _counts(conn, SLASH_ID_1)
    assert after == {"papers": 0, "chunks": 0, "fts": 0, "meta_fts": 0, "embeddings": 0,
                     "paper_authors": 0}


def test_delete_missing_paper_404(client):
    r = client.delete("/api/papers/nope")
    assert r.status_code == 404
    assert r.json()["status"] == "error"


def _fts_index_entries(conn) -> int:
    """FTS **索引**里有几条（= 索引自己的账本，不是内容表的行数）。

    ⚠⚠ 2026-10-20：`chunks_fts` 现在是 external content 形状
    ⇒ `SELECT COUNT(*) FROM chunks_fts` 数的是**内容表**的行数
    （实测：删掉一行内容 ⇒ 3→2，而索引条目还在）
    ⇒ 「虚表不参与外键级联」这条事实只能靠**索引条目数**表达。
    ⚖ 影子表 `chunks_fts_docsize` 是 FTS5 恒为每个**被索引的**文档建的那张
    ⇒ 两种形状下它都数「索引里有几条」。
    """
    return int(conn.execute(
        "SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0])


def test_fk_cascade_really_works_on_papers_delete(papers_db):
    """不经过 API、只删 papers 行，验证 schema 上的 ON DELETE CASCADE 真的生效
    （chunks / embeddings / paper_authors）。chunks_fts 是虚表，不在其列——
    这正是 delete_paper() 必须显式 DELETE chunks_fts 的原因。

    ⚠⚠ 2026-10-20：断言改成**形状无关**的表达。
    原来写的是「删完 papers 行后，那篇的 FTS 行还剩 3 条」——
    那在 external content 形状下**问不出来**（内容行没了，`paper_id`
    也就没了 ⇒ 残骸认不出属于哪篇）⇒ 改成「**索引条目数没变**」，
    这正是「虚表不参与外键级联」的意思。
    """
    conn = papers_db["conn"]
    pid = SEED[0][0]
    删前 = _fts_index_entries(conn)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("DELETE FROM papers WHERE id = ?", (pid,))
    conn.commit()
    after = _counts(conn, pid)
    # ⚠ 「fts」这一格在两种形状下**不是同一个数**（普通形状下 FTS 行还在
    #   ⇒ 3；external 形状下内容行没了 ⇒ 按 paper_id 数不到 ⇒ 0），
    #   所以它**不进**这条断言 —— 它要表达的事实由下面的「索引条目数」表达。
    assert {k: v for k, v in after.items() if k != "fts"} == {
        "papers": 0, "chunks": 0, "meta_fts": 0, "embeddings": 0,
        "paper_authors": 0}
    assert _fts_index_entries(conn) == 删前, (
        "虚表不参与外键级联，必须显式删（索引条目数不该变：%d → %d）"
        % (删前, _fts_index_entries(conn)))


# ── 路由注册顺序 ──


def test_stats_route_not_swallowed_by_path_param(client):
    assert client.get("/api/papers/stats").json()["papers"] == 16


def test_register_routes_on_real_app(tmp_path, monkeypatch):
    """挂到标准 create_app() 上也不冲突（本模块由 server.py 统一调用）。"""
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "none.db"))
    from app.backend.server import create_app
    app = create_app()
    library.register_library_routes(app)
    c = TestClient(app)
    assert c.get("/api/papers/stats").status_code == 200
    assert c.get("/api/papers").json()["papers"] == []


# ═══════════════════════════════════════════════════════════════════
# db_path 必须告诉前端"往哪个文件导"
# ═══════════════════════════════════════════════════════════════════
#
# 打包成 .app 后 data_root() 变成 ~/Library/Application Support/ResearchAssistant/，
# 而 `python3 scripts/papers/ingest_dpr.py` 在项目根跑默认写 memory_store/papers.db。
# 不是同一个文件 —— 前端不给准确路径的话，导入完 app 依然空库，
# 用户会以为是自己操作错了。


class TestDbPathDisclosure:
    def test_stats_reports_db_path(self, client, tmp_path):
        r = client.get("/api/papers/stats").json()
        assert r.get("db_path"), "stats 必须报 db_path，前端空态靠它拼导入命令"
        assert r["db_path"].endswith(".db")

    def test_list_reports_db_path(self, client):
        d = client.get("/api/papers").json()
        assert d.get("db_path"), "列表响应也要带 db_path（空态由列表驱动）"

    def test_degraded_envelope_reports_db_path(self, tmp_path, make_client):
        bad = tmp_path / "bad.db"
        bad.write_bytes(bytes(range(256)) * 40)
        c = make_client(bad)
        d = c.get("/api/papers").json()
        assert d.get("degraded") is True
        assert d.get("db_path"), "降级时更要给出路径，否则用户不知道去哪修"

    def test_db_path_is_the_file_backend_actually_reads(self, tmp_path, make_client):
        """不能报一个"看起来对"的路径：必须和后端真的读的那个是同一个。"""
        real = tmp_path / "the-real-one.db"
        c = make_client(real)
        reported = c.get("/api/papers/stats").json()["db_path"]
        import os
        assert os.path.realpath(reported) == os.path.realpath(str(real))
