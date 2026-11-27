"""tests/benchmarks/test_gate_corpus_consistency.py

守卫：**门禁不得在语料不同的两批结果之间下「退步/进步」结论。**

## 为什么需要它（2026-10-07 实测出来的缺口）

两份 runner 都在**逐条**记录检索语料指纹，而且都写明了为什么：

    benchmarks/baselines/runner.py:65-74
        「检索语料指纹」—— rag 与 bare 可能在**语料不同**的情况下被对比，
         而**没有任何地方会提示**。

⚠⚠ 而 `benchmarks/gate.py` 是这些指纹的**唯一消费方**，它却一个 `corpus`
  字都不读（实测 `grep -c corpus benchmarks/gate.py` = **0**）。
  更靠前一层：`load_results()`（`gate.py:362-371`）逐行只挑
  `qid / score / fallback_score / answer` 四个键 —— **`corpus` 在读进来
  的那一刻就被丢掉了**。

⇒ 后果不是「少一个字段」，而是**一个静默的错误结论**：

    现存唯一那份 `bare-MiniMax-M3.jsonl`（实测 50 行、无一条带 `corpus`）
    跑在 **786 篇**的库上；今天重跑一份 RAG 是 **18142 篇**的库
    （仅摘要 17335 / 有正文块 799）。
    门禁会拿它们算 `delta = win_rate - baseline_win_rate`，
    然后要么报「通过」要么报「退步 X 个百分点」——
    **而这个数字跨了两套完全不同的语料，没有任何人被告知。**

## 本文件钉四件事

① `load_results()` 必须把 `corpus` 透出来（否则 gate 拿不到，后面三条都是空谈）
② 两批的 `ids_sha256` 不一致 ⇒ **不得**判 PASS/FAIL，必须 INCONCLUSIVE
③ 两批一致 ⇒ 不得因为它判红（**负控**：证明这批判据不是一刀切）
④ 指纹**缺失/不可用**时 ⇒ **跳过退步判定**并在 `reasons` 里说明，
   但**不**把 verdict 改成 INCONCLUSIVE（见下面「为什么缺指纹不等于不可信」）

## ⚠ 为什么「缺指纹」只是跳过比较，而不是 INCONCLUSIVE

`INCONCLUSIVE` 在这个项目里的语义是**「本次数字不可用作质量结论」**
（`gate.py:174-177` 原文：判分器不可信）。语料指纹缺失**不影响本次数字
自身是否可信** —— judge 可信、胜率达标与否照常成立。

⇒ 所以正确处置是：**收窄结论的范围**（不做退步比较），
  而不是**否定整批数字**。把两件事混成一个 INCONCLUSIVE，
  会让人以为「这批题白跑了」。

⚠ 但**不一致**（两边都读了、都 ok、指纹不同）是另一回事：
  那不是信息缺失，是**已知的不可比**，必须硬判 INCONCLUSIVE。

## 比对依据为什么是 `ids_sha256`

`corpus_fingerprint()` 返回
`{db, papers, chunks, searchable_papers, meta_indexed, ids_sha256, status}`
（`benchmarks/harness/corpus.py:140-158`）。

⚠ `papers` / `chunks` **不能**当依据：重新切块会让 `chunks` 变而
  论文集合没变，那种情况两批其实可比。`ids_sha256` 才是「论文集合」的指纹。

⚠ `status` 不为 `ok` 时（`no_db` / `error`）**不得**参与比对 ——
  那是「读不到」，不是「一样」（本项目通则：「读不到 ≠ 0」）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks import gate as G  # noqa: E402


def _corpus(ids_sha256: str, papers: int = 100, status: str = "ok") -> dict:
    """造一个形状与 `corpus_fingerprint()` 一致的指纹。

    ⚠ 字段名必须**逐字**对齐 `harness/corpus.py:143-147`，否则这条判据
    钉的是一个产品里不存在的形状（那正是它自己会假绿的方式）。
    """
    return {
        "db": "/tmp/papers.db",
        "papers": papers,
        "chunks": papers * 10,
        "searchable_papers": min(papers, 7),
        "meta_indexed": min(papers, 7),
        "ids_sha256": ids_sha256,
        "status": status,
    }


#: ⚠⚠ **不能全用 1.0**。第一版夹具全是满分，结果 5 条判据红的原因
#: 与 corpus 无关 —— `assess_judge` 看到「10 条全部 >= 0.5」会判
#: **区分度不足（saturated_high）** ⇒ 整批 INCONCLUSIVE，
#: 而那是一条**同样有效**的判据，撞上它就是**假红**。
#:
#: 这里取 7×1.0 + 3×0.0：既有区分度让 judge 判可信，
#: 胜率 0.7 又高于 `DEFAULT_MIN_WIN_RATE=0.60`（`:56`）不会因胜率 FAIL。
#: 改动这个夹具前先想清楚这两条同时满足。
MIXED = [1.0] * 7 + [0.0] * 3
MIXED_WIN_RATE = 0.7


def _rows(scores, corpus=None) -> list:
    """一批结果行。⚠ corpus 为 None 时**不放那个键**，
    以复现现存那份文件的样子（实测 50 行无一条带 corpus）。"""
    out = []
    for i, s in enumerate(scores):
        r = {"qid": "q%02d" % i, "score": s, "answer": "答案 %d" % i}
        if corpus is not None:
            r["corpus"] = corpus
        out.append(r)
    return out


# ── ① load_results 必须透出 corpus ────────────────────────────


def test_load_results_keeps_corpus(tmp_path):
    """⚠ 这是**第一层**缺口：`load_results` 逐行只挑 4 个键，
    `corpus` 在读进来时就被丢了 —— gate 连看都看不到它。

    不先钉这条，后面三条判据都是「在一个假想的字段上断言」。
    """
    p = tmp_path / "r.jsonl"
    p.write_text(
        json.dumps({"qid": "q1", "score": 1.0, "answer": "a",
                    "corpus": _corpus("abc123")}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    rows = G.load_results(str(p))
    assert len(rows) == 1
    assert rows[0].get("corpus"), (
        "load_results 把 corpus 丢了 —— 后端逐条记了指纹，"
        "门禁这一层却读不到；实际字段：%s" % sorted(rows[0])
    )
    assert rows[0]["corpus"].get("ids_sha256") == "abc123"


# ── ② 不一致 ⇒ 不得下结论 ──────────────────────────────────────


def _verdict(results, baseline):
    return G.gate(results, baseline)


def test_corpus_mismatch_is_inconclusive():
    """⚠⚠ 本文件的核心：786 篇库的基线 vs 18142 篇库的新结果，
    门禁**不得**拿它们算退步。

    ⚠ 这里刻意让两批分数完全一样（win_rate 都是 1.0），
    因为若把分数拉开，判据可能被「本来就该 FAIL」蒙过去而假绿。
    """
    base = {"win_rate": MIXED_WIN_RATE, "mean_score": MIXED_WIN_RATE,
            "n": 10, "meta": {"corpus": _corpus("sha-old-786-papers", papers=786)}}
    cur = _rows(MIXED, corpus=_corpus("sha-new-18142-papers", papers=18142))
    rep = _verdict(cur, base)
    assert rep.verdict == G.INCONCLUSIVE, (
        "语料指纹不同（786 篇 vs 18142 篇）却判了 %s —— "
        "这是一个跨两套语料的结论，没有任何依据。reasons=%s"
        % (rep.verdict, rep.reasons)
    )
    assert rep.delta is None, (
        "跨语料不该给出 delta，却算出了 %r" % (rep.delta,)
    )
    assert any("语料" in r for r in rep.reasons), \
        "INCONCLUSIVE 必须说清是语料问题：%s" % rep.reasons


# ── ③ 一致 ⇒ 不得误判红（负控） ──────────────────────────────


def test_same_corpus_does_not_trip_the_check():
    """⚠ 负控：这批判据不是「凡有 corpus 就红」。

    指纹相同 + 胜率达标 ⇒ 必须照常 PASS。
    """
    c = _corpus("sha-same", papers=18142)
    base = {"win_rate": 0.5, "mean_score": 0.5, "n": 10, "meta": {"corpus": c}}
    cur = _rows(MIXED, corpus=dict(c))
    rep = _verdict(cur, base)
    assert rep.verdict == G.PASS, (
        "同语料、胜率 100%% 却被判 %s：%s" % (rep.verdict, rep.reasons)
    )
    assert rep.delta is not None and rep.delta > 0


def test_recut_chunks_do_not_count_as_corpus_change():
    """⚠ 比对依据必须是 `ids_sha256`，不是 `chunks` 计数。

    重新切块会让 `chunks` 从 46881 变成别的数，而**论文集合没变** ——
    那种情况两批完全可比。若按 `chunks` 比，会把「可比的」判成「不可比」。
    """
    a = _corpus("sha-identical", papers=18142)
    b = _corpus("sha-identical", papers=18142)
    b["chunks"] = 999999          # 只有块数变了
    b["searchable_papers"] = 3
    base = {"win_rate": 0.4, "mean_score": 0.4, "n": 10, "meta": {"corpus": a}}
    cur = _rows(MIXED, corpus=b)
    rep = _verdict(cur, base)
    assert rep.verdict == G.PASS, (
        "论文集合相同（只有块数变了）被判 %s —— "
        "比对依据用错了字段，那不是语料变了：%s" % (rep.verdict, rep.reasons)
    )


# ── ④ 缺失 / 不可用 ⇒ 跳过比较，但说清 ────────────────────────


def test_missing_corpus_skips_baseline_comparison_but_says_so():
    """⚠ 现存那份 `bare-MiniMax-M3.jsonl` 就是这个形态（实测 0 条带 corpus）。

    处置必须是「**收窄结论**」而不是「否定整批数字」：
      · delta 不给（无法确认同库，不算）
      · verdict 不因它变（judge 可信、胜率达标照常成立）
      · reasons 必须写明「无法确认与基线同库」
    """
    base = {"win_rate": MIXED_WIN_RATE, "mean_score": MIXED_WIN_RATE,
            "n": 10}          # 旧基线没有 meta
    cur = _rows(MIXED, corpus=None)                     # 本批也没有
    rep = _verdict(cur, base)
    assert rep.verdict == G.PASS, (
        "语料缺失不影响本次数字自身可信度，不该把整批判成 INCONCLUSIVE："
        "%s / %s" % (rep.verdict, rep.reasons)
    )
    assert rep.delta is None, "无法确认同库时不得给出 delta：%r" % (rep.delta,)
    assert any("语料" in r for r in rep.reasons), \
        "跳过比较必须说清为什么：%s" % rep.reasons


@pytest.mark.parametrize("bad_status", ["no_db", "error"])
def test_unreadable_corpus_is_not_treated_as_identical(bad_status):
    """⚠⚠ `status != "ok"` 是「**读不到**」，不是「一样」。

    两批都 `no_db` 时指纹字段可能都是空/None —— 若按「没读出来就跳过」
    处理，它们会被当成可比；本条要求这种情况**必须说出来**。
    """
    base = {"win_rate": MIXED_WIN_RATE, "mean_score": MIXED_WIN_RATE, "n": 10,
            "meta": {"corpus": _corpus("", status=bad_status)}}
    cur = _rows(MIXED, corpus=_corpus("", status=bad_status))
    rep = _verdict(cur, base)
    assert rep.delta is None, \
        "指纹读不到（status=%s）却算出了 delta：%r" % (bad_status, rep.delta)
    assert any("语料" in r for r in rep.reasons), \
        "读不到语料指纹必须说出来，不能静默：%s" % rep.reasons


def test_baseline_snapshot_must_persist_corpus(tmp_path):
    """⚠ `save_baseline` 存的是「退步判定的尺子」。
    尺子上不记语料 ⇒ 下一个语料不同的 run 会拿它当同库比较。
    """
    c = _corpus("sha-saved", papers=18142)
    cur = _rows([1.0] * 8 + [0.0] * 2, corpus=c)
    rep = G.gate(cur, None)
    out = tmp_path / "baseline.json"
    G.save_baseline(str(out), rep, {"source": "r.jsonl"})
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert (saved.get("meta") or {}).get("corpus"), (
        "基线快照没有存语料指纹：%s" % sorted(saved.get("meta") or {})
    )


# ── ⑤ 输出必须说清「为什么不确定」 ─────────────────────────────


def test_inconclusive_render_names_the_real_cause():
    """⚠⚠ 同一个 verdict，成因不同，**输出必须说不同的话**。

    `render()` 原先对一切 INCONCLUSIVE 一律印「judge 不可信，
    请先修判分链路」。语料不一致时那句**指向的原因不是真正那个原因**：
    用户会去修一条根本没坏的判分链路，而真正该做的是在同一语料上重跑基线。

    ⇒ 这条钉的是「归因不许张冠李戴」，与上面四条性质不同：
    上面管**判得对不对**，这条管**说得对不对**。
    """
    base = {"win_rate": MIXED_WIN_RATE, "mean_score": MIXED_WIN_RATE,
            "n": 10, "meta": {"corpus": _corpus("sha-old", papers=786)}}
    cur = _rows(MIXED, corpus=_corpus("sha-new", papers=18142))
    text = _verdict(cur, base).render()

    assert "语料" in text, "语料不一致时输出必须点明语料：\n%s" % text
    assert "判分链路" not in text, (
        "语料问题却让人去修判分链路 —— 归因张冠李戴：\n%s" % text
    )
    # 既有判据 `test_gate.py::test_render_shows_inconclusive_warning`
    # 要求 INCONCLUSIVE 一律含这两句；这里确认没把它们一起删掉。
    assert "无法判定" in text and "不是「通过」" in text, \
        "INCONCLUSIVE 的专属措辞不能丢：\n%s" % text


def test_judge_inconclusive_still_blames_the_judge():
    """⚠ **负控**：改归因不许把 judge 那种也改成说语料。

    两边都无语料 + judge 挂掉 ⇒ 成因是 judge，输出就该说 judge。

    ⚠⚠ 写这条时我先用了「全 `-1.0`」，那**证明不了本条**：
    全判不出分走的是「没有可用数字」分支（`inconclusive_kind="data"`），
    而那本来就是**更准**的归因 —— judge 挂了只是它的一种成因。
    ⇒ 这里必须挑一个真的「judge 不可信」的形态：**全 1.0 饱和**
    （`assess_judge` 判 `saturated_high`、区分度 0）。
    """
    rows = [{"qid": "q%02d" % i, "score": 1.0} for i in range(10)]
    rep = G.gate(rows, None)
    assert rep.inconclusive_kind == "judge", (
        "全 1.0 饱和应判 judge 不可信，实际 kind=%r" % rep.inconclusive_kind
    )
    text = rep.render()
    assert "judge 不可信" in text and "判分链路" in text, \
        "judge 不可信时却改了归因：\n%s" % text


def test_all_judge_failures_are_not_blamed_on_the_judge_link():
    """⚠ 上面那条的**另一半**：三种成因必须各说各的。

    「全部判不出分」与「judge 判得不可信」是**不同的病**：
    前者一个数都没有，后者有数但不可信。把两者混成同一句
    「请先修判分链路」，会让「这批题压根没产出数字」被误读成
    「判分器需要调一调」—— 两者要做的动作完全不同。
    """
    rows = [{"qid": "q%02d" % i, "score": -1.0} for i in range(10)]
    rep = G.gate(rows, None)
    assert rep.inconclusive_kind == "data", (
        "全判不出分应归因为「没有可用数字」，实际 kind=%r"
        % rep.inconclusive_kind
    )
    text = rep.render()
    assert "没有可用数字" in text, "归因文本缺失：\n%s" % text
    assert "判分链路" not in text, \
        "一个数都没有却让人去修判分链路 —— 归因张冠李戴：\n%s" % text