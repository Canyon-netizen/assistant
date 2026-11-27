#!/usr/bin/env python3
"""判据：venue 可否用作打分信号 —— 分「官方收录」与「作者自称」两档。

## 为什么必须分档（2026-10-07 实测真库 18131 篇）

`venue_status.level` 分布：

| level | 篇数 |
|---|---|
| accepted | 17475 |
| unknown | 650 |
| mentioned | 6 |

看着「96.5% 都被 ICML/CVPR/ACL 收录了」，**但 accepted 内部证据强度差一个量级**：

| evidence | level | 篇数 | 可信度 |
|---|---|---|---|
| `官方 proceedings 收录（pmlr_official）` | accepted | 6552 | **高**：官方索引里真有 |
| `官方 proceedings 收录（acl_anthology_official）` | accepted | 4613 | **高** |
| `CVF Open Access 官方索引` | accepted | 4042 | **高** |
| `Accepted by CVPR2026` / `Accepted to ECCV 2026` … | accepted | **2299** | **低**：arXiv comment |
| (空) | unknown | 625 | — |

⚠ 低档那 2299 篇（占 accepted 的 12.9%）的危险：arXiv 的 comment 字段
是**作者自己写的**，且写法有几十种变体（`by`/`to`/`at` × 有无空格 × 年份写法）。
录用后撤稿、期刊拒稿改投、笔误都留在那儿，而库里会一直显示「accepted」。
⇒ 它不是「按证据等级排」，而是**按一句作者自述排**。

⚠ 这是本项目反复治的那族：「端点能通 ≠ 有人在看」的近亲 ——
`level=accepted` 只说了**布尔**，没说是**哪来的 accepted**。
混在一起用，就是拿 2299 篇自述去和 15207 篇官方收录同权比较。

⇒ 打分若用 venue，**必须按 evidence 分档加权**，不能只看 `level`。

⚠ 第一版这里写的是「~250 篇」，**低估了约 9 倍** —— 成因是只看了
evidence 分组的 top5，长尾几十种会议写法没数进来。
⇒ 「按分组抽样估算总量」是不可靠的，要么全量数，要么不写数字。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
DB = _ROOT / "memory_store" / "papers.db"

# 官方索引才算硬证据。**列出具体来源而不是「不含某些词」** ——
# 反向写法在某天多出新格式时会静默把真证据降级。
OFFICIAL_MARKERS = (
    "pmlr_official",
    "acl_anthology_official",
    "cvf_open_access",
    "官方 proceedings",
    "官方索引",
)


def evidence_strength(ev: str | None) -> str:
    """accepted 的证据强度：official / self_reported / none。

    ⚠ 缺证据**不解析成默认值**：
    `unknown` 与「作者自称 accepted」是两回事，不能都当成 official。
    """
    e = (ev or "").lower()
    if any(m.lower() in e for m in OFFICIAL_MARKERS):
        return "official"
    if e.strip():
        return "self_reported"
    return "none"


def test_官方收录与作者自称必须能分开():
    """这条守的是**分档函数本身**，不是真库的现状。"""
    assert evidence_strength("官方 proceedings 收录（pmlr_official）") == "official"
    assert evidence_strength("CVF Open Access 官方索引（?day=all）") == "official"
    assert evidence_strength("Accepted by CVPR2026") == "self_reported"
    assert evidence_strength("Accepted to ECCV 2026") == "self_reported"
    # ⚠ 缺证据不许变成 official，也不许变成 self_reported
    assert evidence_strength(None) == "none"
    assert evidence_strength("") == "none"
    assert evidence_strength("   ") == "none"


def test_自述档绝不能被当成官方档():
    """两者若相等，整个分档就没意义了。"""
    a = evidence_strength("Accepted by CVPR2026")
    b = evidence_strength("官方 proceedings 收录（pmlr_official）")
    assert a != b, "自述与官方必须不同档，否则加权时无法区分"
    assert a == "self_reported" and b == "official"


def test_真库自述档的真实数量():
    """⚠ 钉住「2299」这个量级，因为它曾被**低估 9 倍**。

    第一版写「~250」，成因是只看了 evidence 分组的 top5 ——
    而 `Accepted by X` 有几十种会议 × 多种写法（by/to/at × 有无空格），
    分布在长尾里。

    ⇒ 「按分组抽样估算总量」不可靠：要么全量数，要么不写数字。
    这条判据存在的意义就是让下一次有人抽样时**当场红掉**。
    """
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        rows = [r[0] for r in c.execute(
            "SELECT meta_json FROM papers "
            "WHERE json_extract(meta_json,'$.venue_status.level')='accepted'")]
    finally:
        c.close()
    if not rows:
        print("    跳过：真库无 accepted")
        return
    n_self = sum(
        1 for s in rows
        if evidence_strength((json.loads(s).get("venue_status") or {})
                             .get("evidence")) == "self_reported")
    total = len(rows)
    ratio = n_self / total
    print("    实测：accepted %d 篇中自述 %d 篇 (%.1f%%)"
          % (total, n_self, ratio * 100))
    # ⚠ 断言的是**量级**而不是精确值 —— 它变高变低都可能合理，
    #   但「回到几百」意味着有人又用分组抽样估了一遍
    assert n_self > 1000, (
        "自述档只剩 %d 篇 —— 若这是真的（已剔除或已核实）请改写本用例；"
        "若不是，说明又有人用分组抽样估了总量" % n_self)
    assert ratio < 0.20, (
        "自述档占 accepted 的 %.1f%%，已超过 20%% —— "
        "「少数可疑」这个前提不成立了，venue 分档的权重设计要重做"
        % (ratio * 100))


# ⚠ 这里原本有一条 `assert "作者自己写的" in src` 的判据，已删：
#   变异台精确改掉那个字面量后它**照样全绿** —— 它只证明
#   「我自己在文档里写了某个词」，与被测系统毫无关系。
#   同型判据（`assert "结论" in src`）在本项目出现多次，
#   要么让它真的验行为，要么别留 —— 留着只给虚假的安全感。

def test_真库两档都存在():
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        rows = [r[0] for r in c.execute(
            "SELECT meta_json FROM papers "
            "WHERE json_extract(meta_json,'$.venue_status') IS NOT NULL")]
    finally:
        c.close()
    if not rows:
        print("    跳过：真库无 venue_status")
        return
    cnt = {"official": 0, "self_reported": 0, "none": 0}
    for s in rows:
        st = (json.loads(s).get("venue_status") or {})
        cnt[evidence_strength(st.get("evidence"))] += 1
    print("    实测：官方 %d · 作者自称 %d · 无证据 %d"
          % (cnt["official"], cnt["self_reported"], cnt["none"]))
    assert cnt["self_reported"] > 0, (
        "真库已没有「作者自称」档了 —— 若这是好事（已剔除或已核实），"
        "请改写本用例；若不是，说明分级判据坏了")


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))