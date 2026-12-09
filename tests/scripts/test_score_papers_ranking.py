"""打分榜单的两个实测缺口：同分并列不��破 + 中文词表指路失效（2026-10-07）。

## 为什么这两个是同一族

前一个 commit（`af76659` / `90127bb`）把「区分度低」的根因判成
「单标签 ⇒ `tag_score` 只有 {0,1}」，并给出结论「**多标签即有区分度、
不用改代码**」。

**本文件的实测把那个结论推翻了一��。** 真库跑 `score_papers.py`：

    --tags llm_foundation            → 前 8 名 total 全部 = 1.0，tag 全部 = 1.0
    --tags llm_foundation llm_reasoning → 前 7 名 total 全部 = 1.0，tag 全部 = 1.0

⇒ 多标签**没有**带来头部区分度。真正的原因是**天花板**：
`total = 0.6×tag + 0.4×venue` 里 venue 只有两档非零（1.0 / 0.3），
而全库 15207 篇是 `official`；于是「全命中 + official」这一格
**必然堆积上千篇并全部并列 1.0**。多标签只是给 `tag_score`
多添了几档（0.5 ⇒ total 0.7），那一档**排在 1.0 之后，top-N 根本看不到**。

⇒ 分辨率不是参数问题，是**输入的离散性**问题：
`tag` 只有 62 个封闭词（46 task + 16 method）、`venue` 只有 2 档非零。
加权求和在这种输入上，**头部同分是必然**，不是 bug。

## 缺口 A：并列的头部被当成有序榜单

`main()` 按 `total` 排序就打印。它没说破「这 8 条是并列的」。
用户看到 1..8 的编号，会读成「有优劣顺序」——
而实际上块内**没有任何相关性差异**（`tag_score` 全为 1.0）。
这与本项目记过无数次的那个形状一致：**缺失被渲染成默认值**
（这里连默认值都没有，是把「无差异」渲染成了「有序」）。

## 缺口 B：中文兴趣词拿到 0 条建议

`suggest_terms` 的全部作用就是「与其让用户盯着一个假排序猜，
不如直接告诉他该用哪个词」（它自己的 docstring）。
但词表是英文 snake_case，匹配方式是**子串双向命中**：

    suggest_terms(["大模型对齐"], vocab) → []      # 库里明明有 llm_alignment
    suggest_terms(["检索增强"],   vocab) → []      # 库里明明有 retrieval_augmented
    suggest_terms(["多模态"],     vocab) → []      # 库里明明有 multimodal_fusion

⇒ 中文科研用户按���己的母语描述兴趣 ⇒ **一条建议都拿不到**，
只能自己去跑 `--list-tags` 看 62 个英文词。
**`suggest_terms` 存在的那件事，在它唯一真正需要的场景里没做成。**

## 每条判据的「什么样的坏数据能让它变红」

| 判据 | 变异 | 方向 |
|---|---|---|
| A1 三条同分 ⇒ CLI **明说**并列/块内无差异 | 去掉 tie 提示 | 正控 |
| A2 三条**不同分** ⇒ **不**提示并列 | 无条件提示 | 负控 |
| A3 并列提示里给出**并列块的条数** | 提示不带条数 | 正控 |
| B1 中文兴趣词 ⇒ **至少一条**建议 | 删掉中文别名表 | 正控 |
| B2 建议里的每个词都**真实存在于词表** | 允许凭空造词 | 正控 |
| B3 完全无关的中文（量子拓扑色动力学）⇒ **空** | 无脑给热门词 | 负控 |

⚠ A 用 **subprocess 真跑 CLI**（缺口就在打印这一层，import 验不到）。
  B 调生产函数 `suggest_terms`（它就是纯函数，不必起进程）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "score_papers.py"

sys.path.insert(0, str(ROOT))


# ── 小库 fixture ──────────────────────────────────────────────────
# 故意造出「三条同分」与「三条不同分」两种世界，负控才有意义。
def _mk_db(tmp_path: Path, rows) -> Path:
    from db import connect
    db = tmp_path / "p.db"
    conn = connect(str(db))
    for pid, title, tags, evidence, cit in rows:
        meta = {
            "categories": {"task": tags},
            "venue_status": {"evidence": evidence},
            "citation_count": cit,
        }
        conn.execute(
            "INSERT INTO papers(id,title,abstract,year,venue,url,pdf_path,"
            "citation_count,source,added_at,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pid, title, "abs", 2026, "", "", None, cit, "test", "2026-01-01",
             json.dumps(meta, ensure_ascii=False)),
        )
    conn.commit()
    conn.close()
    return db


# 十二条**完全同分**：tag 都命中、venue 都 official ⇒ total 全部 = 1.0
# ⚠ 必须是 12 条而 `--top 10` —— 判据要能区分「按全量算并列」与
#   「只按打印出的 N 条算并列」。第一版这个 fixture 只有 3 条、top=10，
#   截断根本不发生 ⇒ 「并列块规模」那条判据在坏实现下**照样绿**，
#   属于判据桩没有分辨力。
TIE_N = 12
TIE_ROWS = [
    ("tie-%02d" % i, "paper %d" % i, ["llm_foundation"],
     "官方 proceedings 收录（pmlr_official）", 0)
    for i in range(TIE_N)
]

# 三条**不同分**：全命中但 venue 分三档 ⇒ total = 1.0 / 0.42 / 0.12
SPREAD_ROWS = [
    ("sp-a", "A", ["llm_foundation"], "官方 proceedings 收录（pmlr_official）", 0),
    ("sp-b", "B", ["llm_foundation"], "Accepted by CVPR2026", 0),
    ("sp-c", "C", ["llm_foundation"], "", 0),
]

TOP = 10


def _run_cli(db: Path, tags, top: int = TOP) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db), "--tags", *tags,
         "--top", str(top), "--json"],
        capture_output=True, text=True, timeout=180, cwd=str(ROOT),
    )


# ── 缺口 A：并列的头部 ────────────────────────────────────────────

def test_tie_head_is_reported_as_tied(tmp_path):
    """A1 正控：多条同分 ⇒ 必须明说它们并列、块内无差异。"""
    db = _mk_db(tmp_path, TIE_ROWS)
    out = _run_cli(db, ["llm_foundation"])
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    totals = [r["total"] for r in data["results"]]
    # ⚠ `results` 本来就只含 top-N（12 条里只打印 10 条）——
    #   这里断言的是「打印出来这批全同分」，全体规模由 A3 断言。
    # ⚠⚠ 2026-10-19 数值变了：口径改成「A 相关优先」
    #   （`0.6×标签 + 0.25×venue + 0.15×证据档`），
    #   而本 fixture 的论文**没有正文**（basis=metadata ⇒ 证据档权重 0）
    #   ⇒ total = 0.6×1.0 + 0.25×1.0 + 0.15×0 = **0.85**（原 1.0）。
    #   ⚖ **并列这个语义没变**（12 条输入完全相同 ⇒ 名次完全相同）✅
    assert totals == [0.85] * TOP, f"打印出的 %d 条必须真同分，实际 {totals}" % TOP
    assert data.get("tie"), (
        "%d 条同分（打印 %d 条），输出里却没有 tie 信息 ⇒ "
        "并列被渲染成了有序榜单（缺 '并列'/'无差异' 之类的字段）"
        % (TIE_N, TOP))


def test_tie_block_size_is_reported(tmp_path):
    """A3 正控：并列块**全体**有多大必须说出来，不能只算打印出来的那几条。

    12 条并列、只打印 10 条 ⇒ 报 10 是**低报**，报 12 才是真的。
    """
    db = _mk_db(tmp_path, TIE_ROWS)
    data = json.loads(_run_cli(db, ["llm_foundation"]).stdout)
    tie = data["tie"]
    assert tie["size"] == TIE_N, (
        f"并列块全体应是 {TIE_N} 条，实际报 {tie.get('size')!r} "
        f"⇒ 只对 top-N 算并列，系统性低报并列规模")
    assert tie["in_shown"] == TOP, (
        f"其中进入 top-{TOP} 的应是 {TOP} 条，实际 {tie.get('in_shown')!r}")
    assert tie["at_rank"] == 1, f"该块从第 1 名开始，实际 {tie.get('at_rank')!r}"


def test_tie_reason_names_the_block(tmp_path):
    """A3 正控之二：人读的提示里必须带**条数**，不能只说「有并列」。"""
    db = _mk_db(tmp_path, TIE_ROWS)
    data = json.loads(_run_cli(db, ["llm_foundation"]).stdout)
    reason = data["tie_reason"]
    assert str(TIE_N) in reason, f"提示里没有并列条数：{reason!r}"
    assert "不表示优劣" in reason or "无相关性差异" in reason, (
        f"提示没说清并列意味着什么：{reason!r}")


def test_spread_scores_are_not_reported_as_tied(tmp_path):
    """A2 负控：分不同的三条**不许**被说成并列。"""
    db = _mk_db(tmp_path, SPREAD_ROWS)
    data = json.loads(_run_cli(db, ["llm_foundation"]).stdout)
    totals = [r["total"] for r in data["results"]]
    assert len(set(totals)) == 3, f"fixture 必须真不同分，实际 {totals}"
    assert not data.get("tie"), (
        f"total 各不相同 {totals}，却被判成并列 ⇒ 提示是无条件的（假警报）")


def test_single_hit_is_not_a_tie(tmp_path):
    """A2 负控之二：库里只有一篇命中 ⇒ 没有「并列」这回事。"""
    db = _mk_db(tmp_path, TIE_ROWS[:1])
    data = json.loads(_run_cli(db, ["llm_foundation"]).stdout)
    assert not data.get("tie"), "只有 1 条结果时不得报并列"


# 头部块 2 条（tag 命中 + official ⇒ 1.0）、中间 1 条**唯一**
# （tag 命中 + 自述 venue ⇒ 0.72）、**更大的块在后面**（9 条 tag 不命中
# + official ⇒ 0.4）。
#
# 这是真库实测到的那个形状：`--tags llm_foundation` 的最大块在第 2988 名
# （9427 条），而用户盯着的前几名全在第 1 名的块里。
#
# ⚠ 三组的 total 是按生产公式算的，不是随手填的：
#   total = 0.6×tag + 0.4×venue，且 `vweight > 0` 才有 total。
#   ⇒ 想造 0.4 只能「tag 不命中 + official」；想造「唯一一档」用 0.3 档 venue。
#   （第一版给尾部空标签，结果 total=None，全被 `scored` 过滤掉，
#     9 条根本没进并列统计 —— fixture 自己骗了自己。）
HEAD_NOT_LARGEST_ROWS = [
    ("hn-head-%d" % i, "head %d" % i, ["llm_foundation"],
     "官方 proceedings 收录（pmlr_official）", 0)
    for i in range(2)
] + [
    ("hn-mid", "mid", ["llm_foundation"], "Accepted by CVPR2026", 0),
] + [
    ("hn-tail-%d" % i, "tail %d" % i, ["diffusion_models"],
     "官方 proceedings 收录（pmlr_official）", 0)
    for i in range(9)
]


def test_head_block_wins_over_a_larger_block_behind_it(tmp_path):
    """A4 正控：必须报**用户正在看的**那块，不是后面更大的那块。

    只报最大块 ⇒ 提示会写「第 4 名起 9 篇并列」，
    而用户眼前这 2 条（同样并列）一个字都没被告知。
    """
    db = _mk_db(tmp_path, HEAD_NOT_LARGEST_ROWS)
    data = json.loads(_run_cli(db, ["llm_foundation"]).stdout)
    totals = [r["total"] for r in data["results"]]
    # 12 条里只打印 top-10 ⇒ 尾部那档只剩 7 条在 `results` 里
    # ⚠⚠ 2026-10-19 数值随口径改了（「A 相关优先」）：
    #   头两条（标签全中 + 官方 venue，无正文）= 0.6×1 + 0.25×1 + 0.15×0 = **0.85**
    #   中间一条（标签全中 + 自述 venue 0.30）  = 0.6×1 + 0.25×0.3 = **0.675**
    #   尾部九条（标签**不**中 + 官方 venue）      = 0 + 0.25×1 = **0.25**
    #   （原口径是 1.0 / 0.72 / 0.4）
    # ⚖ **梯队顺序这个语义没变** ✅
    assert totals == [0.85, 0.85, 0.675] + [0.25] * (TOP - 3), (
        f"fixture 的分数梯队必须是 0.85/0.675/0.25，实际 {totals}")
    tie = data["tie"]
    assert tie["at_rank"] == 1 and tie["size"] == 2, (
        f"头部块是第 1 名起的 2 条，实际报 {tie!r}")
    lg = tie.get("largest")
    assert lg and lg["size"] == 9 and lg["at_rank"] == 4, (
        f"更大的那块（第 4 名起 9 条）必须**一并**说破，实际 {lg!r}")


# ── 缺口 B：中文词表指路 ──────────────────────────────────────────

@pytest.fixture()
def vocabulary_db(tmp_path):
    # 2026-10-12：词表能力通过真实 SQLite 验，不绑定用户机器的实时标签。
    tags = ['llm_alignment', 'retrieval_augmented', 'multimodal_fusion',
            'reinforcement_learning', 'diffusion_models']
    return _mk_db(tmp_path, [('vocabulary', 'Fixture', tags, '', 0)])


@pytest.mark.parametrize("zh,expect_substr", [
    ("大模型对齐", "alignment"),
    ("检索增强", "retrieval"),
    ("多模态", "multimodal"),
    ("强化学习", "reinforcement"),
    ("扩散模型", "diffusion"),
])
def test_chinese_interest_word_gets_suggestions(zh, expect_substr, vocabulary_db):
    """B1+B2 正控：中文兴趣词 ⇒ 至少一条建议，且每条都真是词表里的词。"""
    from scripts.papers.score_papers import library_vocabulary, suggest_terms
    vocab = library_vocabulary(vocabulary_db)
    hits = suggest_terms([zh], vocab)
    assert hits, f"「{zh}」一条建议都没给（词表是英文 snake_case，中文必然匹配不上）"
    real = {t for group in ("task", "method") for t, _ in vocab.get(group, [])}
    for h in hits:
        assert h in real, f"建议「{h}」不在真词表里 ⇒ 凭空造词"
    assert any(expect_substr in h for h in hits), (
        f"「{zh}」的期望词（{expect_substr}）没出现，实际给了 {hits}")


def test_unrelated_chinese_gets_no_fabrication(vocabulary_db):
    """B3 负控：完全无关的中文 ⇒ 必须空。绝不能「反正给点热门词吧」。"""
    from scripts.papers.score_papers import library_vocabulary, suggest_terms
    vocab = library_vocabulary(vocabulary_db)
    for probe in ("量子拓扑色动力学", "中微子振荡", "古生物化石"):
        assert suggest_terms([probe], vocab) == [], (
            f"「{probe}」与词表毫无关系，却给了建议 ⇒ 在瞎猜")


def test_english_substring_still_works(vocabulary_db):
    """B1 负控：英文子串匹配（原有能力）不许被中文层改坏。"""
    from scripts.papers.score_papers import library_vocabulary, suggest_terms
    vocab = library_vocabulary(vocabulary_db)
    assert suggest_terms(["alignment"], vocab), "英文子串匹配失效了"


def test_known_alias_does_not_invent_a_tag_missing_from_fixture(tmp_path):
    from scripts.papers.score_papers import library_vocabulary, suggest_terms
    db = _mk_db(tmp_path, [('only-diffusion', 'Fixture', ['diffusion_models'], '', 0)])
    assert suggest_terms(['大模型对齐'], library_vocabulary(db)) == []
