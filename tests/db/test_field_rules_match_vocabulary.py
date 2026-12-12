"""`FIELD_RULES` 的 label 必须**真的在库里的词表中**（2026-10-07）。

## 缺口

`db/arxiv_pull.py::FIELD_RULES` 那 12 条的 label 是
`rl` / `mas` / `rlhf` / `rag` / `intervention` / `robotics` …，
而真库 `categories.task` 的实际词表是
`rl_agents` / `llm_reasoning` / `rlhf_finetuning` / `interpretability` … ——
**零交集**。

实测后果（`scripts/papers/arxiv_pull.py --dry-run`）：

    订阅：default（3 条检索式）
       · reinforcement learning
       · multi-agent LLM
       · LLM agent
       注：没有标签达到阈值，用兜底订阅

⇒ 12 条规则**全部** 0 命中、全部不过阈值 ⇒ **永久走兜底**，
每晚去拉和用户订阅（steering / controllability / agent_rl）**毫无关系**的
三个通用检索式。而用户正要装的 launchd 定时任务正是这条路。

最讽刺的一条：原表里 `{"label": "intervention", "query": "representation
intervention steering"}` **正是** steering 方向，它失效纯粹是因为
label 叫 `intervention` 而库里那个词叫 `activation_steering`。

## 为什么原来的判据没抓到

`tests/db/test_arxiv_pull.py::test_每条规则都有query和阈值` 只查**结构完整**
（query / categories / min_count / label 都在）—— 12 条**全绿**，
而每一条都永远拉不到东西。

**全 PASS 的判据等于没有判据**：它证明的是「规则写得整齐」，
不是「规则对得上词表」。V1 就是补上后半句。

## 判据

| 判据 | 守什么 | 变异 |
|---|---|---|
| **V1** | **每条 label 都在真库词表里** | 改回 `rl` / `intervention` ⇒ 红 |
| **V2** | 真库派生出来的**不是**兜底订阅 | 规则全错 ⇒ 红 |
| **V3** | **steering 方向能派生出来** | 删掉 activation_steering 规则 ⇒ 红 |
| V4 | `missing` 与 `skipped` 分开报（病因不同） | 0 命中仍走 skipped ⇒ 红 |
| V5 | method 轴规则从 **method 轴**取数 | 只数 task ⇒ 红 |
| V6 | `max_subs` 真的控制上限 | 忽略该参数 ⇒ 红 |
| V7 | 每条规则声明了 `axis` | 删字段 ⇒ 红 |
"""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from db.arxiv_pull import (  # noqa: E402
    FALLBACK_SUBSCRIPTION,
    FIELD_RULES,
    _tag_counts,
    queries_from_library,
)

@pytest.fixture(scope="module")
def ro(real_library_evidence):
    with closing(sqlite3.connect(real_library_evidence.as_uri() + "?mode=ro", uri=True)) as conn:
        yield conn


# ── V1（承重）：词表守卫 ─────────────────────────────────────────
@pytest.mark.real_library
def test_V1_every_rule_label_exists_in_real_vocabulary(ro):
    """把 FIELD_RULES 的 label 换成库里不存在的词 ⇒ 立刻变红。

    这条就是当初漏掉的那句：**规则写得再整齐，label 对不上词表就全废。**
    """
    task_vocab = set(_tag_counts(ro, "task"))
    method_vocab = set(_tag_counts(ro, "method"))
    missing = []
    for r in FIELD_RULES:
        vocab = method_vocab if r.get("axis") == "method" else task_vocab
        if r["label"] not in vocab:
            missing.append("%s.%s" % (r.get("axis", "task"), r["label"]))
    assert not missing, (
        f"{len(missing)}/{len(FIELD_RULES)} 条规则的 label 在真库词表里不存在，"
        f"这些方向无法从当前快照派生：{missing}")


def test_V1b_steering_direction_is_represented():
    """用户订阅的是 steering / controllability / agent_rl。

    `activation_steering`(151) 与 `value_alignment`(64) 是这三个方向
    在词表里的落点 —— 没有规则指向它们，就等于**永远拉不到**。
    """
    labels = {r["label"] for r in FIELD_RULES}
    assert "activation_steering" in labels, \
        "steering 方向没有任何规则指向它"
    assert {"rl_agents", "rl_algorithms"} <= labels, \
        "agent_rl 方向没有规则指向它"


# ── V2：真库派生出来的不是兜底 ───────────────────────────────────
@pytest.mark.real_library
def test_V2_real_db_does_not_fall_back(ro):
    r = queries_from_library(ro)
    assert r["subscription"] != FALLBACK_SUBSCRIPTION, \
        (f"真库竟然走兜底：{r['subscription']['keywords']}\n"
         f"note={r.get('note')}\nmissing={r.get('missing')}")
    assert r["derived"], "真库一个有方向都没派生出来"
    assert r["subscription"]["name"] == "from-library"


@pytest.mark.real_library
def test_V2b_derived_queries_are_not_the_generic_fallback(ro):
    # ⚠ 我第一版签名写成 `(r=None, ro=None)`，pytest 会把连接塞进 `r`
    #   而 `ro` 留 None ⇒ `queries_from_library(None)` 抛
    #   AttributeError: 'NoneType' object has no attribute 'execute'。
    #   读起来像「派生逻辑坏了」，其实是我多写了个参数。
    r = queries_from_library(ro)
    for q in r["subscription"]["keywords"]:
        assert q not in FALLBACK_SUBSCRIPTION["keywords"], \
            f"派生结果里混进了兜底检索式：{q}"


# ── V3：steering 真的在派生结果里（够到 max_subs 就得在）──────────
@pytest.mark.real_library
def test_V3_steering_survives_generation(ro):
    """把上限放开到规则总数，steering 必须在里面。

    ⚠⚠ **「`max_subs=8` 时 steering 会被砍掉」只在首轮成立** ——
    两种情形实测（2026-10-15，`_tag_counts` 对真库）：

        无 `recently_served`（首轮）→ 排序键全相等 ⇒ 退回 `-count` **降序**
                                  ⇒ 上位是 8 个**最厚**的方向
                                  ⇒ `activation_steering` 被砍，
                                    reason = 「超过单订阅上限 8，**按篇数排在后面**」
        有 `recently_served`（稳态）→ `_prio` 主导（`db/arxiv_pull.py:308`）
                                  ⇒ 上位是**最久没服务**的方向
                                  ⇒ `activation_steering` ✅ 在里面

    ⇒ 旧 docstring 只写了首轮那种，**读起来像是常态行为**；
    ⚠ 2026-10-15 实测 `--dry-run` 的那一轮它**是上位的**。
    ⚗ 「按篇数排在后面」这个 reason 本身是对的（`db/arxiv_pull.py:329`），
    ⚗ 但它只在**并列时**才可能出现 —— 稳态下 steering 被让位的原因是「N 轮前刚服务过」。
    """
    r = queries_from_library(ro, max_subs=len(FIELD_RULES) + 1)
    labels = {d["label"] for d in r["derived"]}
    steering_reasons = [
        rule["reason"]
        for rule in r["skipped"] + r.get("missing", [])
        if rule["label"] == "activation_steering"
    ]
    assert "activation_steering" in labels, (
        f"当前快照未派生 steering，已派生方向：{sorted(labels)}。"
        f"原因：{steering_reasons}"
    )


@pytest.mark.real_library
def test_V3b_max_subs_cap_actually_caps(ro):
    """上限必须真的起作用 —— 否则「调大它」这个建议就是假的。"""
    few = queries_from_library(ro, max_subs=3)
    assert len(few["derived"]) == 3, few["derived"]
    assert len(few["subscription"]["keywords"]) == 3, few["subscription"]


@pytest.mark.real_library
def test_V3c_dropped_rules_are_reported_with_reason(ro):
    """被上限砍掉的必须能查到为什么，不能静默消失。"""
    r = queries_from_library(ro, max_subs=3)
    assert r["skipped"], "砍掉的规则没进 skipped ⇒ 用户无从知道"
    assert all(s.get("reason") for s in r["skipped"]), r["skipped"]


# ── V4：两种病因必须分开报 ───────────────────────────────────────
@pytest.mark.real_library
def test_V4_vocabulary_mismatch_is_separate_from_threshold(ro):
    """`missing` 记录未观测标签，`skipped` 记录本轮未入选方向。"""
    r = queries_from_library(ro)
    assert "missing" in r, "返回值里没有 missing 一路"
    for m in r["missing"]:
        assert "词表" in m["reason"], m
    for s in r["skipped"]:
        assert "词表里没有" not in s["reason"], \
            f"词表问题被塞进了 skipped：{s}"


@pytest.mark.real_library
def test_V4b_missing_is_populated_when_a_rule_is_absent(ro, monkeypatch):
    """塞一条库里不存在的规则 ⇒ 必须出现在 `missing`，且 `skipped` 里没有。"""
    import db.arxiv_pull as M
    monkeypatch.setattr(M, "FIELD_RULES", M.FIELD_RULES + [{
        "label": "definitely_not_a_real_tag_xyz",
        "axis": "task", "query": "q",
        "categories": ["cs.LG"], "min_count": 1,
    }])
    r = M.queries_from_library(ro)
    miss = {m["label"] for m in r["missing"]}
    skip = {s["label"] for s in r["skipped"]}
    assert "definitely_not_a_real_tag_xyz" in miss, r["missing"]
    assert "definitely_not_a_real_tag_xyz" not in skip, \
        "词表问题混进了 skipped（那是阈值问题的位置）"


# ── V5：method 轴规则从 method 轴取数 ────────────────────────────
@pytest.mark.real_library
def test_V5_tag_counts_is_per_axis(ro):
    task = _tag_counts(ro, "task")
    method = _tag_counts(ro, "method")
    assert task and method, (len(task), len(method))
    assert task.keys() != method.keys(), "两个轴返回了同一份数据"
    assert "activation_steering" in method, \
        "activation_steering 不在 method 轴 —— method 规则会永远失效"
    assert "rl_agents" in task, "rl_agents 不在 task 轴"


@pytest.mark.real_library
def test_V5b_steering_rule_reads_method_axis(ro, monkeypatch):
    """把 method 计数打成 0（模拟「只数 task」）⇒ steering 必须派生不出来。"""
    import db.arxiv_pull as M
    real = M._tag_counts
    monkeypatch.setattr(M, "_tag_counts",
                        lambda c, axis="task": ({} if axis == "method"
                                                else real(c, axis)))
    r = M.queries_from_library(ro, max_subs=len(M.FIELD_RULES) + 1)
    assert "activation_steering" not in {d["label"] for d in r["derived"]}, \
        "method 轴被忽略了 —— 说明规则其实在读 task 轴"


# ── V6 / V7：CLI 与结构 ──────────────────────────────────────────
def test_V6_max_subs_flag_reaches_the_derivation(tmp_path):
    from db import connect

    db_path = tmp_path / "papers.db"
    tags = ["rl_agents", "rl_algorithms", "llm_reasoning", "interpretability"]
    metadata = json.dumps({"categories": {"task": tags}})
    with closing(connect(str(db_path))) as conn, conn:
        conn.executemany(
            "INSERT INTO papers (id, title, meta_json) VALUES (?, ?, ?)",
            [(f"paper-{i}", f"Sample {i}", metadata) for i in range(30)],
        )

    p = subprocess.run(
        [sys.executable, "scripts/papers/arxiv_pull.py", "--dry-run",
         "--db", str(db_path), "--max-subs", "3"],
        cwd=ROOT,
        env=dict(os.environ, ASSISTANT_DATA_DIR=str(tmp_path), PAPERS_DB=str(db_path)),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "订阅：from-library（3 条检索式）" in p.stdout, p.stdout


def test_V7_every_rule_declares_axis_and_fields():
    for r in FIELD_RULES:
        assert r.get("axis") in ("task", "method"), \
            f"{r['label']} 没声明 axis —— 会默认按 task 找，可能永远找不到"
        assert r.get("query"), r
        assert isinstance(r.get("categories"), list), r
        assert r.get("min_count", 0) > 0, r
