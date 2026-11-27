# -*- coding: utf-8 -*-
"""带标注的真值集：任何改动 `is_plausible_section_name` 的规则都要先过这里。

## 这份数据是怎么来的（2026-10-04）

上一轮卡在「没有 ground truth，调阈值就是拍脑袋」。
于是从真实库（837 篇 / 43620 个过闸块）**分层抽样** 107 条小节名，逐条人工标注：

    real    32 条  它**就是**一篇论文的小节名/标题（可带页码、编号、连写小标题）
    junk    73 条  正文残片 / 公式·表格·图形残留 / 提示词 / 页眉页脚 / 作者·单位块
    unsure   2 条  **分不清**。允许且必要 —— 硬标一个再让阈值去迎合它，比承认
                  分不清诚实。测试里 `unsure` 不参与精确率/召回率。

抽样是**分层**的（`longtail` / `words8` / `tailpage` / `random` / `blocked` 五档），
其中：

· `random` 档是**过闸且四档都不沾**的对照组 —— 没有它，测出来的精确率会虚高
· `blocked` 档抽的是**当前被挡的** —— 只抽过闸的就只能验「有没有漏」，
  验不了「挡得对不对」，而「误杀真标题」恰恰是这一族最隐蔽的伤害

原始抽样脚本与探针在 `.cache/probe/`（gitignored）：
`mvs_sample_section_names.py` / `mvs_label_section_names.py` / `mvs_eval_section_rules.py`

## 这份数据当场否掉了一条「完美」规则（务必先读）

候选 C1「数字开头且长度 ≤15 字」在这 107 条上**零误杀**、精确率 1.00。
但全库实测：符合该形状且过闸的有 **1004 个 / 8560 块**，绝大多数是真标题 ——
`1 Introduction` 1496 块 / `2 Related Work` 433 / `6 Conclusion` 347 / `4 Experiments` 244。

⇒ **抽样只能界定样本内的精确率，界定不了总体。**
⇒ 任何新规则除了「标注集零误杀」，还必须报**全库爆炸半径**
   （会挡住多少块、块数最高的那几个长什么样）。见本文件末尾的用例。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.sections import is_plausible_section_name  # noqa: E402

DATA = ROOT / "tests" / "indexer" / "data" / "section_names_labeled.json"
_ROWS = json.loads(DATA.read_text(encoding="utf-8"))
REAL = [r for r in _ROWS if r["label"] == "real"]
JUNK = [r for r in _ROWS if r["label"] == "junk"]
UNSURE = [r for r in _ROWS if r["label"] == "unsure"]


# ── 数据本身的完整性 ──────────────────────────────────────────────

def test_真值集自身是完整的():
    assert len(_ROWS) >= 100, len(_ROWS)
    assert REAL and JUNK, (len(REAL), len(JUNK))
    for r in _ROWS:
        assert r["label"] in ("real", "junk", "unsure"), r
        assert r["why"].strip(), "%s 没写为什么这么标" % r["id"]
        assert r["name"].strip(), r["id"]
    ids = [r["id"] for r in _ROWS]
    assert len(set(ids)) == len(ids), "id 有重复"


def test_条数指纹_改标注必须显式改这里():
    """⚠ 这条是变异台逼出来的：把一条 `real` 的 label 改成 `junk`，
    **两个方向的覆盖里它同时消失** ——

        test_标注为真的小节名只跑 REAL ⇒ 它不在了
        test_被挡的确实都是脏的只跑 blocked 桶 ⇒ 它也不在

    ⇒ 判据毫无反应（实测 rc=0），真值集被悄悄改窄了却没人知道。

    修法是给条数加指纹。要改标注的人**必须**同时改这三个数并写清理由 ——
    这道刻意的摩擦正是要的效果（ground truth 被无声改动，比没有更危险）。
    """
    assert (len(REAL), len(JUNK), len(UNSURE)) == (32, 73, 2), (
        "标注条数变了 ⇒ 有人改过真值集。若确实要改，请更新这里的三个数，"
        "并在 git log 里写明改了什么、为什么。")


def test_每条标注都要有理由_且理由不能只是重复标签():
    """理由字段是这份数据的价值所在（复核与扩容都靠它）。

    ⚠ 第一版这里写的是 `len(why) >= 6`，实测把 30 条理由判红了 ——
      而那些理由是「正文残片」「标点」「纯数字」这类**完整且准确**的说法。
      ⇒ 一个长度阈值在这里是**错的代理**：它在逼我把标签改长来迎合判据，
      而不是让判据反映真实要求。已改成只守「不能只是把标签重说一遍」。
    """
    for r in _ROWS:
        w = r["why"].strip()
        assert w, "%s 没写为什么这么标" % r["id"]
        assert w not in ("real", "junk", "unsure", r["label"]), (
            "%s 的理由只是重复了标签：%r" % (r["id"], w))


def test_五档都在_否则抽样偏了():
    """`random`（对照组）与 `blocked`（验「挡得对不对」）缺一不可。"""
    buckets = {r["bucket"] for r in _ROWS}
    for b in ("longtail", "words8", "tailpage", "random", "blocked"):
        assert b in buckets, "缺 %s 档 —— 这份真值集会偏" % b


def test_对照组里几乎不该有真标题():
    """`random` 档实测 0 真 / 24 脏 / 1 分不清。

    这条断言的是**当前事实**，不是理想：它记录「现有闸对
    `0 min` / `0.1 (Fixed)` / `0.4KB` 这一整族完全没拦」。
    真有人把这一族修好时，这条会红 —— 那是**好事**，届时把数字改掉并写清原因。
    """
    rnd = [r for r in _ROWS if r["bucket"] == "random"]
    n_real = sum(1 for r in rnd if r["label"] == "real")
    assert n_real == 0, (
        "random 档里现在有 %d 条真标题了：%s —— 记下是什么变了"
        % (n_real, [r["name"] for r in rnd if r["label"] == "real"]))


# ── 核心守卫：真标题一个都不能误杀 ────────────────────────────────

@pytest.mark.parametrize("row", REAL, ids=[r["id"] for r in REAL])
def test_标注为真的小节名一个都不能被挡(row):
    assert is_plausible_section_name(row["name"]) is True, (
        "误杀真标题（%s）：%r —— %s" % (row["id"], row["name"], row["why"]))


@pytest.mark.parametrize("row", BLOCKED_OK := [
    r for r in _ROWS if r["bucket"] == "blocked"],
    ids=[r["id"] for r in _ROWS if r["bucket"] == "blocked"])
def test_被挡的确实都是脏的(row):
    assert is_plausible_section_name(row["name"]) is False, (
        "本该被挡却放过了（%s）：%r —— %s" % (row["id"], row["name"], row["why"]))


def test_零误杀是硬要求():
    killed = [r for r in REAL if not is_plausible_section_name(r["name"])]
    assert not killed, "误杀了 %d 条真标题：%s" % (
        len(killed), [(r["id"], r["name"][:40]) for r in killed])


# ── 已实测否决的规则：把「为什么」钉进判据 ─────────────────────────
#
# 每一条都**在标注集上零误杀**，但全库爆炸半径大到会毁掉常用小节名。
# 不加变异，注释很容易被下个会话「优化」掉。

def test_数字开头且短的规则曾被否决_因为会毁掉全库最常见的标题():
    """`1 Introduction`(1496 块) / `2 Related Work`(433) / `6 Conclusion`(347)。

    判据不连库跑（tests/ 不得读真库，见 conftest），所以这里守的是**形状**：
    真值集里最典型的真标题就是这一族，加规则的人必须先看见它们。
    """
    must_survive = ["1 Introduction", "2 Related Work", "6 Conclusion",
                    "4 Experiments", "5 Result", "3.1 Overview", "13 Appendix"]
    for t in must_survive:
        assert is_plausible_section_name(t) is True, t


RE_HPARAM = re.compile(r"\((Fixed|default|True|False)\)", re.I)


@pytest.mark.parametrize("junk", ["0 (Fixed)", "0.0 (Fixed)", "0.5 (Fixed)",
                                  "0.1 (Fixed)", "0.15 (Fixed)",
                                  "64 (default)", "0.1 (default)"])
def test_超参数表行判为脏(junk):
    """2026-10-04 实测：全库 10 个 / 15 块，块数最高的是
    `64 (default)`(4) / `0.0 (Fixed)`(2) …… 零真标题被误杀。

    ⚠ 这是**唯一**通过「标注集零误杀 + 全库爆炸半径 ≤1500 块」双关的规则。
       其余候选全部被否，原因见上面那条。
    """
    assert RE_HPARAM.search(junk), "形状变了，这条用例要重写：" + junk
    assert is_plausible_section_name(junk) is False, junk
