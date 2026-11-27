# -*- coding: utf-8 -*-
"""**名次那一轴**（证据档 vs 正文档）：口径、影响面、以及「换不换」这个决定的闸门。

## 为什么有这条（2026-10-20 第十轮实测，zju-53，18,962 篇）

⚖ 名次分 = `0.60×标签 + 0.25×venue + 0.15×证据档`，
而**那一轴**有两种口径：

| | 是什么 | 从哪来 |
|---|---|---|
| **证据档** `chunk_basis` | 「这篇的块是从正文切的还是从摘要切的」⇒ **来源** | `meta_json`，**入库那一刻**记的 |
| **正文档** `body_grade` | 「库里现在有没有正文」⇒ **当前能力** | **按块数现算**（卡片徽章用的那一维） |

⚖⚖ 实测（`.runtime/probe_rank_axis.py`，真库逐字节副本）：

    两条轴打架       **7 篇**（0.037%）· 4 篇证据档说读过正文而徽章说只有摘要
    分值变          **11 篇**（0.058%）
    名次号变    13,822 篇（**90.27%**）
    位置变      12,839 篇（**83.85%**）
    先后被调换  **44,540 对**

⇒ ⚖⚖ **「分数只变 0.06% ⇒ 影响很小」是错的推论**（本轮最值钱的一条）：
名次分只有 **32** 个取值、最大同分组 **6,137** 篇
⇒ **一篇论文改分就能跨过整个同分组** ⇒ 后面全体的名次号与位置平移。

## 这些判据钉住的东西

| 判据 | 钉住 |
|---|---|
| D1 | 映射出来的档必须都在 `BASIS_WEIGHT` 里（不许出现权重 0 的新档） |
| D2 | 映射的语义不许自相矛盾（只有摘要 ⇒ 绝不能是 fulltext） |
| D3 | 换轴**只**影响证据档那一项（分值差 = `0.15 × Δ权重`，逐位） |
| D4 | **当前生效的轴是证据档**（换轴是产品决定 ⇒ 未拍板不擅自改） |
| D5 | 名次号是**累计计数**（机制守卫：改它也是拍板） |
| D6 | 名次号与排序必须自洽 |

⚖ **尺子住在产品之外**：期望值由本文件自己算；
唯一借用产品的是 `core.research_rank` 与 `app.backend.library`
（**本条要守的对象本身**）。
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(_ROOT))

from core.research_rank import (  # noqa: E402
    BASIS_WEIGHT, W_BASIS, W_TAG, W_VENUE,
    basis_from_body_grade, research_focus_labels, score_paper,
)

_LIBRARY = _ROOT / "app" / "backend" / "library.py"


def _夹具_meta(chunk_basis: str) -> str:
    """一篇「标签命中 + venue 官方」的论文（这样才有 total）。"""
    focus = research_focus_labels()
    return json.dumps({
        "categories": {"task": [focus[0]], "method": []},
        "venue_status": {"level": "accepted", "evidence": "pmlr_official"},
        "chunk_basis": chunk_basis,
    })


# ────────── D1/D2：映射本身 ──────────

def test_D1_映射出来的档必须都在权重表里():
    """⚖ 映射到一张**权重表里没有**的档 ⇒ 权重会取 0 ⇒ 那篇被静悄悄降权。

    ⚖ 这就是「拼错 PRAGMA 名 / 拼错档名」那一族坑的同款：
    **名字对不上 ⇒ 不报错，只是悄悄变成 0**。
    """
    for grade in ("body", "abstract_only", "none"):
        b = basis_from_body_grade(grade)
        assert b in BASIS_WEIGHT, (
            "正文档 %r 映射到证据档 %r，而它不在 BASIS_WEIGHT 里 ⇒ "
            "权重会取 0（BASIS_WEIGHT 的键：%s）"
            % (grade, b, sorted(BASIS_WEIGHT)))


def test_D2_映射的语义不许自相矛盾():
    """⚖ 「只有摘要」⇒ 绝不能是 `fulltext`（那会谎称读过正文）。

    ⚖ 同理「什么都没有」⇒ 不能是 `abstract`（那会谎称有摘要块）。
    """
    assert basis_from_body_grade("body") == "fulltext"
    assert basis_from_body_grade("abstract_only") == "abstract"
    assert basis_from_body_grade("none") == "metadata"
    # ⚖ 未知档位**不猜**：权重 0 + 理由里如实说「不知道」
    assert basis_from_body_grade("") == "unknown"
    assert basis_from_body_grade("胡说的") == "unknown"
    # ⚖⚖ **不许把「只有摘要」说成「读过正文」**（这条是本轮存在的理由）
    assert basis_from_body_grade("abstract_only") != "fulltext"


# ────────── D3：换轴只影响证据档那一项 ──────────

def test_D3_换轴只影响证据档那一项():
    """⚖⚖ 换轴**只许**改 `0.15 × 证据档权重` 那一项。

    ⚖ 为什么要钉这条：换轴是最容易「顺手多改了别的」的改动
    （比如把标签权重也调一下）⇒ 而那会**悄悄**改掉全库的名次。

    ⚖⚖ **第一版只核对了「差值」⇒ 是瞎的**（变异台 M4 抓到的）：
    差值对「两轴**同时**受影响」的改动不敏感
    （把 `tag_score` 乘 1.1 ⇒ 两边一起变 ⇒ 差值不动 ⇒ 判据照样绿）。
    ⇒ 所以这里**先逐位核对 total 本身**（期望值自己手算），
    **再**核对换轴的差值。
    """
    mj = _夹具_meta("api")
    focus = research_focus_labels()
    a = score_paper(mj, False, focus, paper_id="p", chunk_basis="fulltext")
    b = score_paper(mj, False, focus, paper_id="p", chunk_basis="abstract")
    assert a.total is not None and b.total is not None

    # ⚖ 期望值**手算**：命中 1 个标签（权重全 1）÷ 关注集 13 个 ⇒ 1/13；
    #   venue 官方 ⇒ 1.00；证据档 fulltext ⇒ 1.00。
    期望_tag = 1.0 / len(focus)
    期望_total = round(W_TAG * 期望_tag + W_VENUE * 1.0
                        + W_BASIS * BASIS_WEIGHT["fulltext"], 4)
    assert a.total == 期望_total, (
        "total 与**声明的公式**对不上：实测 %r，手算 %r"
        "（= %.2f×%.6f + %.2f×1.00 + %.2f×%.2f）⇒ "
        "**多改了别的东西**（标签/venue 那一轴被动过？）"
        % (a.total, 期望_total, W_TAG, 期望_tag, W_VENUE,
           W_BASIS, BASIS_WEIGHT["fulltext"]))

    # ⚖ 换轴的差值必须**恰好**是证据档那一项
    期望差 = round(W_BASIS * (BASIS_WEIGHT["fulltext"]
                            - BASIS_WEIGHT["abstract"]), 4)
    实得差 = round(a.total - b.total, 4)
    assert 实得差 == 期望差, (
        "换轴后分值差了 %.4f，期望恰好 %.4f（= %.2f × Δ权重）"
        % (实得差, 期望差, W_BASIS))
    # ⚖ 负控：同一档自己跟自己比 ⇒ 差 0
    c = score_paper(mj, False, focus, paper_id="p", chunk_basis="fulltext")
    assert c.total == a.total


# ────────── D4：当前生效的是哪一轴（拍板闸门） ──────────

def test_D4_当前生效的轴是正文档_2026_10_21_用户拍板():
    """⚖⚠ **2026-10-21 用户拍板：名次那一轴从「证据档」换成「正文档」。**

    ⚖⚠ **为什么换**（不是「证据档错了」，是**两条轴会打架**）：
    证据档 = `meta_json.chunk_basis`（入库那一刻记的**来源**）；
    正文档 = **按块数现算**的「库里现在有没有正文」（**当前能力**）。
    ⚖ 真库实测两条轴打架 **7 篇** ⇒ 同一张卡片上会出现
    「徽章：只有摘要」＋「名次来源：读过正文」⇒ **自相矛盾**。
    ⚖⇒ 换到正文档 ⇒ 名次那一轴与卡片徽章**永远同源**。

    ⚖⚠ **换轴不是零影响**（zju-53 真库逐字节副本，18,962 篇）：
        分值变 **11 篇**（0.058%）· 名次号变 **13,822 篇（90.27%）**
        位置变 **12,839 篇（83.85%）** · 先后被调换 **44,540 对**
    ⚖ ⇒ 「分数只变 0.06% ⇒ 影响很小」是**错的推论**（名次号是累计计数）。

    ⚖ 本条的作用是**闸门**：换回去要**同时**改这一行 + 改 `app/backend/library.py`
    ⇒ 并在账本里记下拍板。⛔ 不许「顺手换回去、判据也跟着悄悄改绿」。

    ⚖ **AST 级**（只看 `Call` 节点）⇒ 注释 / docstring / import 行都不算。
    """
    tree = ast.parse(_LIBRARY.read_text(encoding="utf-8"))
    调用 = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            名 = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if 名 in ("basis_of", "basis_from_body_grade", "body_grade_of"):
                调用.append(名)
    assert 调用, "library.py 里找不到名次那一轴的调用 ⇒ 判据的锚点变了"
    assert "basis_from_body_grade" in 调用, (
        "名次那一轴**没有**走正文档 ⇒ 与 2026-10-21 的拍板不符\n"
        "⇒ 要改的话：① 改 `app/backend/library.py` ② **同时改这一条判据**\n"
        "  ③ 在 `CLAUDE.md` 记下拍板与影响面")
    assert "basis_of" not in 调用, (
        "名次那一轴还在走**证据档**（`meta_json.chunk_basis`）⇒ "
        "与卡片徽章不是同源 ⇒ 会重新出现「徽章说只有摘要、名次说读过正文」\n"
        "⚖ 换轴前的真库实测：打架 7 篇；换轴后必须是 0（见 D7）")
    assert "body_grade_of" in 调用, (
        "名次那一轴没有用**档位判定的那一份**（`body_grade_of`）⇒ "
        "阈值/档位会散成两份 ⇒ 迟早漂")


# ────────── D5/D6：名次号的机制 ──────────

def _排名(条目) -> dict:
    """本文件**自己**的一份竞争排名（不借产品那份来证明产品那份）。"""
    有分 = [(pid, float(e["total"])) for pid, e in 条目.items()
            if e.get("total") is not None]
    有分.sort(key=lambda x: -x[1])
    名次 = {}
    累计 = 0
    i = 0
    while i < len(有分):
        j = i
        while j + 1 < len(有分) and abs(有分[j + 1][1] - 有分[i][1]) < 1e-12:
            j += 1
        组 = [p for p, _ in 有分[i:j + 1]]
        for p in 组:
            名次[p] = 累计 + 1
        累计 += len(组)
        i = j + 1
    return 名次


def test_D5_名次号是累计计数_一篇改分会平移后面所有名次号():
    """⚖⚖ **名次号是累计计数**，不是「稠密的第几」。

    ⚖ 这条把**机制**钉住：竞争排名下，名次号 = 「严格比我分高的篇数 + 1」
    ⇒ **一篇论文改分 ⇒ 它后面所有论文的名次号都会平移**。

    ⚖⚠ 2026-10-20 真库实测就是这个机制的放大版：
    改 11 篇（0.058%）的分数 ⇒ **90.27%** 的名次号变了
    ⇒ 因为分值只有 32 组、最大同分组 6,137 篇。
    ⇒ ⚖ **改成稠密排名也是拍板**（那会让 6,137 篇同分的看起来"各有各的名次"）。
    """
    from app.backend.library import _assign_research_ranks

    条目 = {
        "a": {"total": 0.6}, "b": {"total": 0.4},
        "c": {"total": 0.4}, "d": {"total": 0.2},
    }
    _assign_research_ranks(条目)
    assert 条目["a"]["rank"] == 1
    assert 条目["b"]["rank"] == 条目["c"]["rank"] == 2, (
        "同分必须同名次（竞争排名）⇒ %r" % 条目)
    assert 条目["d"]["rank"] == 4, (
        "竞争排名下一个不同分值要跳号（1, 2, 2, 4）⇒ %r" % 条目)
    assert 条目["b"]["tied"] == 2 and 条目["a"]["tied"] == 1

    # ⚖⚖ **平移**：把 d 从 0.2 抬到 0.7（越过所有人）
    # ⇒ 它后面**所有**论文的名次号都要 +1
    # ⚖ 第一版我把这句写错了（写成「把 c 抬到 0.6 ⇒ d 变 3」）
    # ⇒ 实际 c 进 0.6 组后是 a/c 并列 1、b 变 3、**d 仍是 4**
    # ⇒ **产品是对的、我算错了** ⇒ 这条判据的期望值必须自己算一遍。
    条目2 = {
        "a": {"total": 0.6}, "b": {"total": 0.4},
        "c": {"total": 0.4}, "d": {"total": 0.7},
    }
    _assign_research_ranks(条目2)
    assert 条目2["d"]["rank"] == 1
    assert 条目2["a"]["rank"] == 2, (
        "d 越过 a ⇒ a 的名次号必须从 1 平移到 2 ⇒ %r" % 条目2["a"])
    assert 条目2["b"]["rank"] == 条目2["c"]["rank"] == 3, (
        "b/c 都在 d 后面 ⇒ 名次号必须从 2 平移到 3 ⇒ %r" % 条目2)

    # ⚖ 自检：本文件自己那份排名算法与产品那份一致
    assert _排名(条目) == {p: e["rank"] for p, e in 条目.items()}


def test_D6_名次号与排序必须自洽():
    """⚖ 名次号必须**跟着分值走**：分高的名次号一定更小。

    ⚖ 这是「界面上的名次与列表顺序自相矛盾」的那道门
    （名次 1 的排在名次 5 的后面 ⇒ 用户看到的就是胡说）。
    """
    from app.backend.library import _assign_research_ranks

    条目 = {
        "x": {"total": 0.2}, "y": {"total": 0.9}, "z": {"total": 0.5},
        "w": {"total": 0.9}, "v": {"total": 0.1},
    }
    _assign_research_ranks(条目)
    序 = sorted(条目.items(), key=lambda pe: -float(pe[1]["total"]))
    名次 = [e["rank"] for _p, e in 序]
    assert 名次 == sorted(名次), (
        "名次号与分值顺序不自洽：%r" % 名次)
    # ⚖ 名字次号的论文必须同分
    分组 = {}
    for _p, e in 序:
        分组.setdefault(e["rank"], set()).add(round(float(e["total"]), 6))
    for 名, 分 in 分组.items():
        assert len(分) == 1, "同名次却不同分：%r" % 分组


# ══════════════════════════════════════════════════════════════
# 第十一轮（2026-10-21）：换轴落地 + **文本提及**信号
# ══════════════════════════════════════════════════════════════
#
# ⚖⚖ 第十一轮做完两件事：
#
# ① **那一轴换成「正文档」**（用户 2026-10-21 拍板）⇒ D4 已改成闸门。
# ② **给没有标签的论文也排上名次** —— 真库 3,650 篇（19.3%）没有
#    task/method 标签 ⇒ 老规矩 `total=None` ⇒ 19.3% 的库沉底。
#    ⇒ 现在走**文本提及**信号（标题/摘要里出现了关注方向的检索式词）。
#
# ⚖⚖ **这个信号的准确度是量出来的**（zju-53 真库，`.runtime/probe_tier_precision.py`）：
#
# | 层 | 负集假阳性率 | 严格精确率 | 覆盖（3,650 篇里） |
# |---|---:|---:|---:|
# | **A 标题/摘要共现** | **6.83%** | **82.65%** | **388 篇（10.63%）** |
# | B 正文连续 | 20.30% | 53.69% | 903 篇 |
# | C 正文共现 | 46.44% | 59.84% | 1,993 篇 |
#
# ⇒ **只用 A 层**（B/C ≈ 抛硬币 ⇒ 排了也是噪声；
#   仓库自己的规矩：「宁可少，不要用『量大』当『相关』」）。
#
# ⚖ **负集 = 7,506 篇只打非关注标签的论文**（`diffusion_models` /
#   `image_recognition` / `object_detection` …）⇒ 它们的方向明确不在
#   用户的 13 个方向里 ⇒ 检测器在它们身上点火 = **真·假阳性**。
#
# ⚖⚠ **这批判据的牙口由 `.runtime/mut_rank_axis.py` 证明**（每条判据
#   都有对应的变异 ⇒ 变异后必红）。

import sqlite3  # noqa: E402
# ⚠ 2026-10-22（清 F811）：`import pytest` 在文件头（第 47 行）已有 ⇒
#   这里再 import 一次是**完全等价**的重复 ⇒ 删掉。

from app.backend import library  # noqa: E402
from core.research_rank import (  # noqa: E402
    # ⚠ 2026-10-22（清 F811）：`BASIS_WEIGHT` / `basis_from_body_grade` /
    #   `score_paper` 在文件头（第 52-56 行）已经 import 过 ⇒ 这份是
    #   **完全等价**的重复导入 ⇒ 删掉；只保留这一份**新增**的名字。
    MENTION_DISCOUNT, body_grade_of,
    mention_directions, research_focus_queries,
)

_FOCUS = research_focus_labels()
_检索式 = research_focus_queries()


def _造库(path, 论文, 块数表=None):
    """造一个小库：`论文` = `[(id, title, abstract, meta_json)]`。"""
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, "
        "abstract TEXT, year INTEGER, url TEXT, source TEXT, "
        "meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
        "seq INTEGER, text TEXT);")
    for i, (pid, title, abstract, mj) in enumerate(论文):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, title, abstract, 2026, "u", "arxiv", mj, float(i)))
        for seq in range((块数表 or {}).get(pid, 5)):
            c.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                      (pid, seq, "正文块 %d" % seq))
    c.commit()
    c.close()


def _元(task=None, venue="accepted", evidence="pmlr_official", **extra):
    m = {"venue_status": {"level": venue, "evidence": evidence}}
    if task is not None:
        m["categories"] = {"task": task, "method": []}
    m.update(extra)
    return json.dumps(m, ensure_ascii=False)


# ────────── D7：换轴后徽章与名次**同源**（打架 0 篇） ──────────

def test_D7_徽章与名次同源_换轴后打架必须是零(tmp_path, monkeypatch):
    """⚖⚠ 换轴的**全部意义**就在这一条：同一张卡片上，
    「读了正文 / 只有摘要」徽章与名次来源那一行**说的是同一件事**。

    ⚖⚠ 换轴前（证据档）真库有 **7 篇**打架 ⇒ 界面上会出现
    「徽章：只有摘要」＋「名次来源：读过正文」。

    ⚖⇒ 判据：名次那一档必须是**卡片徽章那一档**的**同一个函数**
    （`body_grade_of` ⇒ `basis_from_body_grade`）⇒ 结构上就不可能打架。
    """
    论文 = [
        ("b1", "读过正文那篇", "abstract",
         _元(task=[_FOCUS[0]])),
        ("b2", "只有摘要那篇", "abstract",
         _元(task=[_FOCUS[0]])),
    ]
    块 = {"b1": 6, "b2": 2}
    p = tmp_path / "papers.db"
    _造库(p, 论文, 块)
    monkeypatch.setenv("PAPERS_DB", str(p))

    res = library.list_papers(sort="research", limit=10)
    for card in res["papers"]:
        r = card["research"]
        徽章 = card["body_grade"]                 # 卡片上的正文档徽章
        # ⚖⚖ 徽章 ⇒ 名次那一档，**逐篇**必须是同一条链
        assert r["basis"] == basis_from_body_grade(徽章), (
            "%s：徽章是 %r，名次那一档却是 %r ⇒ 两条轴打架了"
            % (card["id"], 徽章, r["basis"]))
        assert r["body_grade"] == 徽章, card["id"]
        # ⚖ 档位判定必须是**同一份**（阈值散成两份就会漂）
        assert 徽章 == body_grade_of(块[card["id"]]), card["id"]
    # ⚖ 具体档位也对得上（≥4 块 ⇒ body；1~3 块 ⇒ abstract_only）
    by = {c["id"]: c for c in res["papers"]}
    assert by["b1"]["body_grade"] == "body", by["b1"]["body_grade"]
    assert by["b2"]["body_grade"] == "abstract_only", by["b2"]["body_grade"]
    assert by["b2"]["research"]["basis"] == "abstract", by["b2"]["research"]


# ────────── D8：量不到 ≠ 0（老库没有 chunks 表） ──────────

def test_D8_量不到块数时那一轴给unknown_不是metadata(tmp_path):
    """⚖⚠ **量不到 ≠ 0**：老库没有 `chunks` 表 ⇒ 量不到块数
    ⇒ 那一轴必须给 `unknown`（权重 0，理由说「量不到」）。

    ⚖⚠ ⛔ **不许**给 `metadata`（= 0.35 或 0.00 的确定值）：
    那等于把「测不到」说成「这批论文没有正文」⇒ **编了一个结论**。

    ⚖ 这正是本项目反复治的那族：缺失被渲染成默认值。
    """
    c = sqlite3.connect(str(tmp_path / "nochunks.db"))
    c.executescript("CREATE TABLE papers (id TEXT PRIMARY KEY, "
                     "title TEXT, abstract TEXT, meta_json TEXT);")
    c.commit()
    c.close()
    conn = sqlite3.connect(str(tmp_path / "nochunks.db"))
    档位 = library._body_grades(conn, ["p1"])
    conn.close()
    assert 档位 is None, (
        "没有 chunks 表 ⇒ 必须返回 None（量不到）⇒ 实得 %r" % (档位,))
    # ⚖ 而 `unknown` 的权重是 0，且理由里要如实说「量不到」
    br = score_paper(_元(task=[_FOCUS[0]]), False, _FOCUS,
                     paper_id="p", chunk_basis="unknown", basis_axis="body")
    assert br.basis == "unknown"
    assert br.basis_weight == 0.0
    理由 = " ".join(br.reasons)
    assert "量不到" in 理由, 理由


# ────────── D9：提及信号**只用标题/摘要** ──────────

def test_D9_提及信号只用标题摘要_正文里出现也不许触发(tmp_path, monkeypatch):
    """⚖⚠ 正文里出现检索式词 ⇒ **不许**触发提及。

    ⚖⚖ 为什么（实测，zju-53 真库）：
    ⚖   标题/摘要共现 ⇒ 负集假阳性率 **6.83%**（严格精确率 82.65%）
    ⚖   正文共现     ⇒ 负集假阳性率 **46.44%**（严格精确率 59.84%）
    ⚖ ⇒ 正文那一层≈抛硬币 ⇒ **不采用**（且正文扫描 1.29 GB，也进不了请求路径）。
    """
    论文 = [
        ("d1", "扩散模型里的去噪", "high quality image synthesis",
         _元(task=None)),
    ]
    p = tmp_path / "papers.db"
    _造库(p, 论文, {"d1": 5})
    # ⚖ 把检索式写进**块**里（正文），标题/摘要里没有
    conn = sqlite3.connect(str(p))
    词 = " ".join(_检索式[_FOCUS[0]])
    conn.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                 ("d1", 9, "正文里提到 %s" % 词))
    conn.commit()
    conn.close()
    monkeypatch.setenv("PAPERS_DB", str(p))

    res = library.list_papers(sort="research", limit=10)
    d1 = [c for c in res["papers"] if c["id"] == "d1"][0]
    assert d1["research"]["rank"] is None, d1["research"]
    assert d1["research"]["tag_source"] == "none", d1["research"]


# ────────── D10：提及**必须折算**（弱信号不许冒充强信号） ──────────

def test_D10_提及信号必须折算_弱信号不许冒充强信号():
    """⚖⚖ 同样命中 1 个方向：**标签**的信号必须**高于**提及的信号。

    ⚖⚠ 否则用户会以为「文本里提了一句」≈「打标器认定它属于这个方向」
    ⇒ 而实测两者的可信度差着一大截（82.65% vs 100%）。
    """
    标签元 = _元(task=[_FOCUS[0]])
    标签分 = score_paper(标签元, False, _FOCUS, paper_id="p",
                        chunk_basis="fulltext")
    提及分 = score_paper(_元(task=None), False, _FOCUS, paper_id="p",
                        chunk_basis="fulltext",
                        mention_labels=[_FOCUS[0]])
    assert 标签分.total is not None and 提及分.total is not None
    assert 提及分.total < 标签分.total, (
        "提及分的总分 %.4f ≥ 标签分 %.4f ⇒ 弱信号冒充了强信号"
        % (提及分.total, 标签分.total))
    # ⚖⚠ 且折算必须是**真的折算**（不是取整后碰巧差一点）
    期望 = round(W_TAG * (1.0 / len(_FOCUS)) * MENTION_DISCOUNT
                 + W_VENUE * 1.00 + W_BASIS * BASIS_WEIGHT["fulltext"], 4)
    assert 提及分.total == 期望, (
        "提及分与**声明的公式**对不上：实测 %r，手算 %r" % (提及分.total, 期望))


# ────────── D11：提及**必须标出来**（不许假装是标签） ──────────

def test_D11_提及必须标出来_不许假装成标签():
    """⚖⚠ `tag_source` 必须区分 `label` / `mention`，
    理由里必须**明说**「没有人工标签」。

    ⚖⚠ 这是「不许把缺的说成有的」那族：把「文本提及」渲染成「标签命中」
    ⇒ 用户以为打标器认定它属于这个方向 ⇒ **界面在骗人**。
    """
    提及 = score_paper(_元(task=None), False, _FOCUS, paper_id="p",
                      chunk_basis="fulltext", mention_labels=[_FOCUS[0]])
    assert 提及.tag_source == "mention", 提及.tag_source
    assert 提及.mention_labels == [_FOCUS[0]]
    理由 = " ".join(提及.reasons)
    assert "没有人工标签" in 理由, 理由
    assert "文本提及" in 理由, 理由
    # ⚖⛔ 不许出现「标签命中」那四个字（那是强信号的说法）
    assert "标签命中" not in 理由, 理由

    标签 = score_paper(_元(task=[_FOCUS[0]]), False, _FOCUS, paper_id="p",
                      chunk_basis="fulltext")
    assert 标签.tag_source == "label", 标签.tag_source
    assert "标签命中" in " ".join(标签.reasons)


# ────────── D12：没有提及 ⇒ **仍然无名次**（不许硬给） ──────────

def test_D12_既没标签也没提及_仍然无名次():
    """⚖⚠ 「缺信号 ≠ 0 分」这条**不许因为加了提及信号就破掉**：
    既没有人工标签、文本里也没有你的方向 ⇒ 仍然 `total=None`。

    ⚖⚠ 否则 3,262 篇（3,650 − 388）会被硬塞一个名次 ⇒ 那是在排噪声。
    """
    br = score_paper(_元(task=None), False, _FOCUS, paper_id="p",
                     chunk_basis="fulltext", mention_labels=[])
    assert br.tag_score is None, br.tag_score
    assert br.total is None, br.total
    assert br.tag_source == "none", br.tag_source
    理由 = " ".join(br.reasons)
    assert "标签" in 理由, 理由


# ────────── D13：折算系数**钉住**（实测值，改它要重测） ──────────

def test_D13_折算系数钉住_它是实测出来的():
    """⚖⚠ `MENTION_DISCOUNT` = **实测的严格精确率**（0.8265 ⇒ 取 0.83）。

    ⚖ 改它 ⇒ 必须重跑 `.runtime/probe_tier_precision.py` 并改这里。
    ⛔ 不许为了「多给几篇有名次」而随手调大 ⇒ 那是拿准确率换覆盖率。
    """
    assert MENTION_DISCOUNT == 0.83, (
        "折算系数被改了（现值 %r）⇒ **这是实测值**（严格精确率 82.65%）\n"
        "⇒ 要改：① 重跑 `.runtime/probe_tier_precision.py` ② 把实测值写进 "
        "`core/research_rank.py` 的注释 ③ 改这一条判据"
        % (MENTION_DISCOUNT,))
    assert 0.0 < MENTION_DISCOUNT < 1.0, (
        "折算系数必须在 0 与 1 之间（=1 意味着「提及与标签等价」⇒ 撒谎）")


# ────────── D14：同一把尺子（分母 = 关注集大小） ──────────

def test_D14_提及与标签同一把尺子_分母都是关注集大小():
    """⚖⚖ 提及信号与标签信号**分母相同**（关注集大小）⇒ 同一把尺子。

    ⚖⚠ 不许用「命中数 / 命中数」这种自比的分母
    ⇒ 那样「命中 1 个」与「命中 1 个（关注集 13 个）」没法比。
    """
    提及 = score_paper(_元(task=None), False, _FOCUS, paper_id="p",
                      chunk_basis="fulltext", mention_labels=[_FOCUS[0]])
    期望 = round(1.0 / len(_FOCUS) * MENTION_DISCOUNT, 4)
    assert 提及.tag_score == 期望, (
        "提及分的分母不是关注集大小（%d）：实测 %r，手算 %r"
        % (len(_FOCUS), 提及.tag_score, 期望))


# ────────── D15：提及判据与生产**同一份实现** ──────────

def test_D15_提及判据只认那串检索式():
    """⚖⚖ 提及判据用的词**就是订阅检索式里的词** —— 一字不多、一字不少。

    ⚖⚠ 判据与产品必须**读同一个定义**（`research_focus_queries()`）
    ⇒ 不许在判据里另抄一份词表（抄一份必然漂）。

    ⚖⚠ 为什么钉**词表本身**而不只钉行为：
    行为检查（「命中 / 少一个词就不命中」）在词表**退化成一个词**时会失灵
    ⇒ 变异台 M16（`words = ["learning"]`）当时就**没被抓到**
    ⇒ 补上「词表必须等于 FIELD_RULES 的检索式词」这条，它抓得住。
    """
    import re as _re
    from db.arxiv_pull import FIELD_RULES

    原始 = {str(r.get("label")): str(r.get("query") or "")
            for r in FIELD_RULES if r.get("label")}
    词表 = research_focus_queries()
    assert 词表, "关注方向的检索式词不能为空"
    for label, words in 词表.items():
        期望 = set(_re.findall(r"[a-z0-9]+", 原始[label].lower()))
        期望 -= {"and", "or", "all", "abs", "ti"}      # 检索式语法词不算
        assert set(words) == 期望, (
            "%s 的提及词表与订阅检索式对不上：实得 %r，期望 %r"
            % (label, sorted(words), sorted(期望)))

    # ⚖ 行为侧：命中 / 少一个词就不命中 / 无关文本不命中
    多词 = [(l, w) for l, w in 词表.items() if len(w) >= 2]
    assert 多词, "至少要有一条方向是两个词以上的（否则「少一个词」这检查没有意义）"
    label, 词 = 多词[0]
    assert label in mention_directions("标题里有 %s" % " ".join(词), "")
    少一个 = mention_directions("标题里有 %s" % " ".join(词[:-1]), "")
    assert label not in 少一个, (少一个, 词)
    # ⚖ 无关文本 ⇒ 不许命中
    assert mention_directions("high quality image synthesis", "") == []


# ══════════════════════════════════════════════════════════════
# 第十九轮（2026-10-21/22）：**轴的名字不许在前端硬写**
# ══════════════════════════════════════════════════════════════
#
# ⚖⚠⚠ **起因是一次真实事故**（2026-10-21 实测）：
#
#   名次那一轴换过（证据档 → 正文档，2026-10-21 用户拍板）
#   ⇒ 而「哪一轴在用」这个事实**散在三处**：
#       ① `app/backend/library.py` 两处 `basis_axis="body"`（字面量）
#       ② `app/frontend/js/papers.js` 口径行里字面量「0.15×**证据档**」
#       ③ `core/research_rank.py::BASIS_AXIS_LABEL`（标签表）
#   ⇒ ⇒ 换轴时**改了 ①③，忘了 ②**
#   ⇒ ⇒ **界面说的名字与算的轴不是一回事**
#   ⇒ ⇒ 判据 `papers_rank_honesty.test.mjs` **6 条红**当场抓住。
#
# ⚖ **这次修法**（不是把 ② 改对就完事 —— 那样下次还会漂）：
#   ① 事实**收成一个常量**：`core/research_rank.BASIS_AXIS`
#   ② 后端**下发**轴名（`_research_summary` ⇒ `basis_axis_label`）
#   ③ 前端**渲染后端给的名字**
#   ④ **守卫**：前端必须**跟着后端变**（D16）
#
# ⚖ **为什么 D16 是运行期而不是扫源码**：
#   ⚖ `正文档` / `证据档` 这两个词在 `papers.js` 里**另有正当用途**
#   ⚖ （facet 维名「正文档」· 逐篇档位 `researchBasisLabel`）
#   ⚖ ⇒ 扫源码必然误伤 ⇒ ⇒ **扫行为**：喂两个不同的轴名，
#   ⚖ **渲染结果必须跟着变** ⇒ ⇒ 前端只要硬写一个字，**当场就露**。

def _渲染口径行(轴名: str, tmp_path) -> str:
    """用 node 真跑前端，把 `basis_axis_label=轴名` 时渲染出的口径行拿回来。

    ⚖ 走的是**产品的**那个函数（`Papers.renderResearchInfoHtml`），
    ⚖ 装置用前端判据**共用**的那份（`app/frontend/tests/_load_papers.mjs`）。
    """
    import json as _json
    import subprocess as _sp
    import sys as _sys

    _ROOT = Path(__file__).resolve().parents[3]
    if str(_ROOT) not in _sys.path:
        _sys.path.insert(0, str(_ROOT))
    from tests.nodeenv import find_node

    node = find_node()
    assert node, (
        "找不到 node ⇒ 这一条**没跑** ⇒ 这一层**没有证据**（不许静默跳过）。\n"
        "⚖ 定位规则只有一份：tests/nodeenv.py::find_node")

    脚本 = tmp_path / "口径行.mjs"
    脚本.write_text(
        "import { loadPapersExports } from %s;\n"
        "const P = loadPapersExports();\n"
        "const lib = { listData: { research_rank: {\n"
        "  candidates: 18962, ranked: 15312, unranked: 3650,\n"
        "  distinct_scores: 32, largest_tie: 6137,\n"
        "  basis_axis: %s, basis_axis_label: %s,\n"
        "}, research_focus: ['rl_agents'] }, sort: 'research', sortTouched: true, q: '' };\n"
        "process.stdout.write(P.renderResearchInfoHtml(lib));\n"
        % (_json.dumps(str(_ROOT / "app/frontend/tests/_load_papers.mjs")),
           _json.dumps("body"), _json.dumps(轴名)),
        encoding="utf-8")
    proc = _sp.run([node, str(脚本)], capture_output=True, text=True,
                   timeout=120, cwd=str(_ROOT))
    assert proc.returncode == 0, (
        "前端口径行渲染跑挂了：\n%s\n%s" % (proc.stdout[-800:], proc.stderr[-800:]))
    return proc.stdout


def test_D16_前端的口径行必须跟随后端给的轴名(tmp_path):
    """⚖⚖ **前端不许硬写轴的名字** ⇒ 喂什么它说什么。

    ⚖ **期望值来自后端那一份**（`BASIS_AXIS_LABEL`）⇒ 与前端**不同来源**
    ⇒ ⇒ 两端不可能一起错。

    ⚖ **这条为什么必须运行期**：前端里「正文档」「证据档」另有正当用途
    （facet 维名 · 逐篇档位）⇒ 扫源码必然误伤 ⇒ ⇒ 只能验**行为**。

    ⚖⚠ **牙口**：前端只要把轴名**硬写**成一句（哪怕是对的），
    ⇒ 喂另一个轴名时它**不会跟着变** ⇒ ⇒ **当场红**。
    """
    from core.research_rank import BASIS_AXIS, BASIS_AXIS_LABEL

    for 轴 in ("正文档", "证据档"):
        文本 = _渲染口径行(轴, tmp_path)
        assert "0.15×" + 轴 in 文本, (
            "喂给它「%s」，渲染出的口径行里却没有「0.15×%s」⇒ ⇒ "
            "**前端把轴名硬写了**（换轴时它不会跟着变 ⇒ 界面就会说错）\n"
            "渲染结果：%s" % (轴, 轴, 文本[:300]))

    # ⚖ 负控：后端当前生效的那一轴，渲染出来**必须**是后端给的那个名字
    生效 = BASIS_AXIS_LABEL[BASIS_AXIS]
    文本 = _渲染口径行(生效, tmp_path)
    assert "0.15×" + 生效 in 文本, 文本[:300]


def test_D17_后端下发的轴名必须等于那一个常量():
    """⚖ 后端摘要里的 `basis_axis_label` **不许**与常量分家。

    ⚖ 判据的两端：`core.research_rank.BASIS_AXIS`（常量）
    vs `app.backend.library._research_summary`（产物）⇒ 不同来源。
    """
    from app.backend.library import _research_summary
    from core.research_rank import BASIS_AXIS, BASIS_AXIS_LABEL

    摘要 = _research_summary({}, [])
    assert 摘要.get("basis_axis") == BASIS_AXIS, (
        "后端下发的轴是 %r，而常量是 %r ⇒ 分家了"
        % (摘要.get("basis_axis"), BASIS_AXIS))
    assert 摘要.get("basis_axis_label") == BASIS_AXIS_LABEL[BASIS_AXIS], (
        "后端下发的轴名是 %r，而常量算出来的是 %r ⇒ 分家了"
        % (摘要.get("basis_axis_label"), BASIS_AXIS_LABEL[BASIS_AXIS]))
