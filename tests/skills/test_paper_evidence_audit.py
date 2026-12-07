"""`paper_evidence_audit` 的判据。

## 这个判据要守住的到底是什么

v1（`paper_venue_score`）被删掉了，删的理由是**实测**：

    23 篇真实 ICML 2026 全文（2 篇 spotlight）对着 OpenReview 等级算
    AUC = 0.143 —— 比随机(0.5)更差，方向是反的。

逐维拆开后病灶很窄：只有 `B`（基线覆盖，权重 0.20）单独反向，
两个 spotlight 都是理论论文、不跟 baseline 比，于是拿 0 分。

⇒ 所以本文件钉的**不是**「各判据算得对不对」（那是实现细节，会变），
而是下面这几条**性质**：

| # | 性质 | 对应哪次翻车 |
|---|---|---|
| P1 | 输出里**没有**总分、没有会议分数 | v1 的 AUC 0.143 |
| P2 | 每条证据 span 都能拿回**原文** `find()` 到 | 归一化改了坐标就会碎 |
| P3 | 理论论文的证据充分性判 **N_A**，不是低分 | v1 的 B 维 bug |
| P4 | `N_A` / `NOT_ASSESSED` 的 confidence 恒为 1 | 判据没跑却报高置信 |
| P5 | 声明「机械可判」的判据**不许**静默退化成 NOT_ASSESSED | 实测 4 条判据中招 |
| P6 | fatal_risks 在报出前**先查附录** | rubric 硬要求 |
| P7 | 类型判定**不读** `categories.task` | 实测错标 |

## ⚠⚠ 关于这里的「合成文本」

本文件用**极简合成文本**测**路由性质**（P1/P3/P4/P5/P6/P7）——
它们是「给定这类输入，这类判据该不该这么判」，合成文本正当。

但本文件**不**用合成文本去测任何阈值/分布/区分度：
那是同义反复（阈值当然能分开我编的数）。
区分度类结论只能用 `.runtime/icml60/` 的真实全文另测，见文末。
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from skills.research import paper_evidence_audit as P

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "skills" / "research" / "paper_evidence_audit.py"


# ── 合成文本：只用于路由性质，不用于阈值 ────────────────────────────────
#
# ⚠ 这些文本是**为路由而构造**的，不是「编造的论文质量」：
#   THEORY 的目的是让 classify() 走进 theoretical 分支，
#   EMPIRICAL 的目的是让它走进 empirical 分支。
#   它们不参与任何「这个分数对不对」的断言。

THEORY = """
Sharp Bounds for Online Learning
1 Introduction
We study the following question in this paper. However prior work remains unclear.
Definition 1 A regret bound is defined as follows.
Theorem 1 We prove that the bound holds. Proof. Assume x is fixed.
Theorem 2 We prove the second claim. Proof. By induction.
Theorem 3 We prove the third claim. Proof. Immediate.
Assumption 1 We assume regularity.
1.1 Related Work
Unlike prior approaches, we differ from them. Conclusion. Counter-example discussed.
Limitations are discussed.
"""

EMPIRICAL = """
Our Method for Image Classification
1 Introduction
We study image classification in this paper. However prior work remains unclear.
1.1 Related Work
Unlike prior approaches, we differ from them.
2 Experiments
We compare against baselines and report the state of the art results.
Table 1 shows our results. We outperform prior methods by 3.2%.
We show an ablation of each component. Learning rate 3e-4, batch size 32.
We report p < 0.05 and standard deviation across five seeds on three datasets.
Our results show consistent gains. Code: https://github.com/example/repo
Limitations are discussed in Section 6.
"""

SURVEY = """
A Survey of Machine Learning Benchmarks
1 Introduction
We survey the field in this paper. However prior work remains unclear.
2 Method
We search Google Scholar and Semantic Scholar with a fixed search string.
Our inclusion criteria and exclusion criteria are listed. We screened all records.
1.1 Related Work
Unlike prior approaches, we differ from them. Limitations are discussed.
"""


def _run(text: str, title: str = "") -> dict:
    return P.run(text=text, title=title, basis="fulltext")


# ══════════════════════════════════════════════════════════════════════
# P1 —— 输出里没有总分、没有会议分数
# ══════════════════════════════════════════════════════════════════════

def test_P1_输出里不存在任何总分或会议分数() -> None:
    r = _run(EMPIRICAL)
    banned = ("composite", "total", "overall", "venue_prediction",
              "icml_pred", "venue_scores", "weighted_score")
    for k in r:
        assert not any(b in k.lower() for b in banned), f"输出仍含被删字段：{k}"


def test_P1_被删的四个函数真的不在模块里() -> None:
    """不是「不调用」，是**不存在** —— 留着就等于留了个能被人误用的出口。"""
    for name in ("composite", "to_venue", "_interp", "ABSTRACT_CAP",
                 "VENUE_SCALES", "WEIGHTS", "BANDS", "MIN_SCORE"):
        assert not hasattr(P, name), f"{name} 应已删除，仍在模块里"


def test_P1_旧skill的产物文件已不在盘上() -> None:
    assert not (ROOT / "skills" / "paper_venue_score.py").exists()
    assert not (ROOT / "skills" / "paper_venue_score.yaml").exists()


def test_P1_synthesis明确说明为什么不给分() -> None:
    s = _run(EMPIRICAL)["synthesis"]
    joined = " ".join(str(v) for v in s.values())
    assert "do not weight these dimensions by default" in joined
    assert "AUC=0.143" in joined


# ══════════════════════════════════════════════════════════════════════
# P2 —— 每条 span 都能拿回原文复核
# ══════════════════════════════════════════════════════════════════════

def test_P2_每条证据的quote都能在原文里find到() -> None:
    ev = P.collect_evidence(EMPIRICAL)
    n = 0
    for e in ev.values():
        for s in e.spans:
            assert s.quote in EMPIRICAL, f"{e.key} 的 span 不在原文里：{s.quote!r}"
            assert 0 <= s.start < s.end <= len(EMPIRICAL), f"{e.key} 坐标越界"
            n += 1
    assert n > 0, "阳性对照失败：一条 span 都没有，下面的断言全是空的"


def test_P2_归一化必须仍然产出可复核的span() -> None:
    """⚠ 阳性对照：带 \\xa0 与连字符断行的文本也必须过 P2。

    ⚠⚠ 这段文本**必须用 U+00A0**。第一版写的是普通空格
      （"Algorithm 1"、"learning rate" 原样就在 raw 里），
      于是坐标映射被坏掉也照样全绿 —— 变异臂 A2 抓不到它，
      判据在那一臂上是装饰。
      PDF 抽取的真实形态是 `Algorithm\\xa0\\n\\xa01`：
      归一化后 norm 里是单空格，切回 raw 必须是 \\xa0\\n\\xa0
      才能 find() 到 —— 这正是映射要保证的事。
    """
    tricky = ("we set learning\xa0\n\xa0rate to 3e-4 and "
              "Algorithm\xa0\n\xa01 runs with a co-\nntext split")
    ev = P.collect_evidence(tricky)
    spans = [s for e in ev.values() for s in e.spans]
    assert spans, "阳性对照失败：归一化后连一条都没命中"

    # ⚠ 再确认这段文本真的考验了映射：至少一条 span 的 quote 里带 \xa0
    assert any("\xa0" in s.quote for s in spans), \
        "这段文本没用到 \\xa0，坐标映射坏掉也测不出来"
    for s in spans:
        assert s.quote in tricky, f"span 不在原文里：{s.quote!r}"


def test_P2_内联正则信号不许冒充带span的ledger证据() -> None:
    """`source` 字段是「这条 yes 怎么来的」的唯一线索，不许混。"""
    r = _run(EMPIRICAL)
    for c in r["criteria"]:
        for ck in c["checks"]:
            for sig in ck["signals"]:
                assert sig["source"] in ("ledger", "inline_regex"), sig
                if sig["source"] == "inline_regex":
                    assert sig["key"] not in P.PATTERNS, (
                        f"{sig['key']} 明明在 PATTERNS 里却被当内联正则处理了")


# ══════════════════════════════════════════════════════════════════════
# P3 —— N_A 语义：这是 v1 B 维 bug 的直接修法
# ══════════════════════════════════════════════════════════════════════

def test_P3_理论论文的实证类判据判N_A而不是低分() -> None:
    r = _run(THEORY, "Sharp Bounds for Online Learning")
    assert r["paper_type"]["paper_type"] == "theoretical", r["paper_type"]
    by = {c["id"]: c for c in r["criteria"]}
    for cid in ("evidence_sufficiency", "statistical_reporting"):
        assert by[cid]["verdict"] == "N_A", (
            f"{cid} 对理论论文判了 {by[cid]['verdict']} —— 这正是 v1 把理论论文"
            f"压到全场最低分的机制")
        assert by[cid]["verdict"] not in ("DOES_NOT_MEET", "PARTLY_MEETS")


def test_P3_N_A的判据不进未决列表() -> None:
    """「不适用」不是「没做到」，不该出现在 repairable / unresolved 里。"""
    r = _run(THEORY)
    na = set(r["synthesis"]["not_applicable"])
    unres = set(r["synthesis"]["unresolved"])
    assert na, "阳性对照失败：一条 N_A 都没判出来"
    assert not (na & unres), f"N_A 同时进了未决列表：{na & unres}"


def test_P3_实证论文走实证判据而不是被判不适用() -> None:
    r = _run(EMPIRICAL, "Our Method for Image Classification")
    assert r["paper_type"]["paper_type"] == "empirical", r["paper_type"]
    by = {c["id"]: c for c in r["criteria"]}
    assert by["evidence_sufficiency"]["verdict"] == "MEETS", by["evidence_sufficiency"]
    assert by["statistical_reporting"]["verdict"] != "N_A"


def test_P3_不适用必须在输出里说明是哪些类型() -> None:
    r = _run(THEORY)
    by = {c["id"]: c for c in r["criteria"]}
    ea = by["evidence_sufficiency"]
    assert ea["reason"], "N_A 必须给出理由"
    assert "theoretical" in ea["reason"] or "不适用" in ea["reason"], ea["reason"]


def test_P3_类型不适用的检查不许去找信号() -> None:
    """⚠ 反向陷阱：理论论文里若恰好出现过一次 "baseline" 字样，
    「基线覆盖」就会变成 yes —— 用例外的偶然命中冒充适用性。"""
    poisoned = THEORY + "\n1.2 Note\nWe also compare against baselines in Appendix B.\n"
    r = _run(poisoned)
    ck = next(c for c in next(c for c in r["criteria"]
                              if c["id"] == "evidence_sufficiency")["checks"]
              if c["id"] == "has_comparison")
    assert ck["answer"] == "n_a", ck
    assert ck["signals"] == [], f"不适用却去找了信号：{ck['signals']}"


# ══════════════════════════════════════════════════════════════════════
# P4 —— 判据没跑就不许报高置信度
# ══════════════════════════════════════════════════════════════════════

def test_P4_N_A与NOT_ASSESSED的confidence恒为1() -> None:
    for txt in (THEORY, EMPIRICAL, SURVEY):
        for c in _run(txt)["criteria"]:
            if c["verdict"] in ("N_A", "NOT_ASSESSED"):
                assert c["confidence"] == 1, f"{c['id']}={c['verdict']} conf={c['confidence']}"


def test_P4_摘要基时confidence封顶2() -> None:
    r = P.run(text=EMPIRICAL, basis="abstract")
    for c in r["criteria"]:
        if c["mechanically_judgeable"]:
            assert c["confidence"] <= 2, f"{c['id']} conf={c['confidence']} 未封顶"
    assert r["evidence_basis"] == "abstract"


def test_P4_正则数不出的维度必须老实标NOT_ASSESSED() -> None:
    """新颖性/意义这类维度，**不许**硬凑一个分。"""
    r = _run(EMPIRICAL)
    by = {c["id"]: c for c in r["criteria"]}
    o = by["originality"]
    assert o["verdict"] == "NOT_ASSESSED"
    assert o["mechanically_judgeable"] is False
    assert o["reason"], "NOT_ASSESSED 必须说明为什么机器判不了"
    assert "originality" in r["synthesis"]["needs_human_reader"]


# ══════════════════════════════════════════════════════════════════════
# P5 —— 声明「机械可判」就不许静默退化
# ══════════════════════════════════════════════════════════════════════

def test_P5_标了机械可判的判据不能返回NOT_ASSESSED() -> None:
    """⚠ 实测踩过：argument_structure / literature_integration /
    statistical_reporting / conclusion_conservatism 四条全中招 ——
    检查项没标 core，_verdict_from 静默返回 NOT_ASSESSED，
    声明「机械可判」的判据一条都没判，而输出看起来一切正常。"""
    for txt in (THEORY, EMPIRICAL, SURVEY):
        for c in _run(txt)["criteria"]:
            if not c["mechanically_judgeable"]:
                continue
            assert c["verdict"] != "NOT_ASSESSED", (
                f"{c['id']} 声明机械可判却返回 NOT_ASSESSED —— "
                f"检查项数 {len(c['checks'])}")


def test_P5_退化路径必须在理由里自报() -> None:
    crit = {"id": "x", "name": "退化路径探测用", "mechanically_judgeable": True,
            "checks": [P._chk("a", "无核心标记的检查", "any", ["number"])]}
    ev = P.collect_evidence(EMPIRICAL)
    r = P._audit_criterion(crit, ev, EMPIRICAL, "fulltext", "empirical")
    assert r["verdict"] != "NOT_ASSESSED"
    assert "退化路径" in r["reason"], r["reason"]


# ══════════════════════════════════════════════════════════════════════
# P6 —— fatal_risks 必须先查附录
# ══════════════════════════════════════════════════════════════════════

def test_P6_句子被拆行时不得当成附录() -> None:
    """⚠ 实测踩到：PyMuPDF 会把一句话从中间切开，于是
        'Appendix F ' / 'provides a detailed comparison …'
      两行，**第一行长得完全像一个附录标题**（sun26x 实测）。

    ⇒ 单看「那行像不像标题」区分不了。判据是**下一行是不是新句子的开头**：
      标题后接新内容（大写/数字起头），句子中间切开则接小写。
    ⚠ 判错方向刻意选保守：不确定时**不切分**，宁可多报一条风险，
      也不把「附录里其实有答案」误当成已有答案而吞掉真风险。
    """
    split = ("We discuss this elsewhere. Appendix F \n"
             "provides a detailed comparison with several concurrent works.\n")
    norm, _, lines = P._normalize(split)
    apx = P._appendix_start(norm, lines)
    assert apx == -1 or not P._appendix_is_confident(norm, lines, apx), \
        "句子中间被切开的 'Appendix F ' 被当成了附录起点"

    # 真附录后面接的是新内容 ⇒ 应当确信
    real = ("We discuss this elsewhere.\nAppendix A. Proofs\n"
            "We give the full derivation here.\n")
    n2, _, l2 = P._normalize(real)
    a2 = P._appendix_start(n2, l2)
    assert a2 > 0 and P._appendix_is_confident(n2, l2, a2), "真附录反而没被认出来"


def test_P6_附录未定位时不许声称查过最强回答() -> None:
    """「先查最强回答」这句话不成立时就不许置 True。"""
    split = ("We show that our method outperforms prior work. "
             "Our results show large gains.\nAppendix F \n"
             "provides a detailed comparison.\n")
    norm, _, lines = P._normalize(split)
    risks = {r["id"]: r for r in P._check_fatal_risks(
        P.collect_evidence(split), norm, "empirical", lines)}
    assert risks["FR4"]["strongest_answer_checked_in_appendix"] is False, risks["FR4"]
    assert "附录未定位" in risks["FR4"]["detail"], risks["FR4"]


def test_P6_八条fatal_risk齐全且不自动拒稿() -> None:
    """rubric 原文：prompts for investigation, **not** automatic rejection triggers."""
    risks = _run(EMPIRICAL)["fatal_risks"]
    assert len(risks) == 8, [r["id"] for r in risks]
    assert [r["id"] for r in risks] == [f"FR{i}" for i in range(1, 9)]
    for r in risks:
        assert r["status"] != "rejected", r
        assert r["status"] in ("needs_human_review", "not_triggered",
                               "resolved_in_appendix", "flagged_for_investigation")


def test_P6_附录里有最强回答时风险被消解() -> None:
    """主文声称超过 SOTA 却没有对照，但附录里有 ⇒ 按 rubric 不保留该风险。"""
    main_only = ("We show that our method outperforms prior work. "
                 "Our results show large gains.")
    with_apx = (main_only + "\n5 Appendix\nIn the appendix we compare against "
                             "baselines on three datasets.\n")
    norm, _, lines = P._normalize(with_apx)
    ev = P.collect_evidence(with_apx)
    # ⚠ 阳性对照的前置：主文必须**真的**没有 baseline，否则 FR4 根本不触发，
    #   后面的断言会在错误的分支上「碰巧通过」（本文件第一版就这么中过招）。
    assert not P._slice_evidence(ev, P._appendix_start(norm, lines))["baseline"].found, \
        "构造的主文里已经有 baseline，这条阳性对照根本不成立"
    risks = {r["id"]: r for r in P._check_fatal_risks(ev, norm, "empirical", lines)}
    assert risks["FR4"]["status"] in ("resolved_in_appendix", "not_triggered"), risks["FR4"]
    assert risks["FR4"]["strongest_answer_checked_in_appendix"] is True


def test_P6_真触发时必须报出查过哪些键() -> None:
    no_evidence = "We show that our method outperforms all prior work."
    norm, _, lines = P._normalize(no_evidence)
    ev = P.collect_evidence(no_evidence)
    risks = {r["id"]: r for r in P._check_fatal_risks(ev, norm, "empirical", lines)}
    assert risks["FR4"]["status"] == "flagged_for_investigation", risks["FR4"]
    assert "baseline" in risks["FR4"]["detail"], risks["FR4"]


# ══════════════════════════════════════════════════════════════════════
# P7 —— 类型判定不许读 auto-tagger
# ══════════════════════════════════════════════════════════════════════

def _docstring_literal_ids(tree: ast.AST) -> set:
    """所有 docstring 字面量的 id —— 它们是**说明**，不是读取。"""
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                ids.add(id(body[0].value))
    return ids


def test_P7_类型判定只读结构证据不读tag() -> None:
    """实测：pmlr:abbadi26a（博弈论 spotlight）的 categories.task
    被标成 pose_estimation。类型判定若信 tag 就会全盘错。

    ⚠⚠ 这里用 **AST** 而不是子串匹配，走了两次才对：
      v1 `not in src` → 模块 docstring 里那句「不读 categories.task」的
        **说明本身**让判据变红（判据在检查说明文字，不是在检查行为）。
      v2 排除 docstring 再说 → `classify()` 返回的 `note` 字段里那句说明
        又让它变红（那是个普通字符串字面量，不是 docstring）。
      v3 查 `categories.task` 是否被当作**下标或调用实参** ——
        那才是「读」。纯说明文字里提到它不算读。
    """
    tree = ast.parse(SRC.read_text())
    reads = _tag_reads(tree)
    assert not reads, f"可执行代码里读了 categories.task：{reads}"


def _tag_reads(tree: ast.AST) -> list:
    """把 `categories.task` 当作「读取」的两种形态找出来。

    形态 1：`d["categories.task"]` / `d['categories.task']`（Subscript）
    形态 2：`d.get("categories.task")` / `getattr(d, "categories.task")`（Call 实参）
    """
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            sl = node.slice
            if isinstance(sl, ast.Constant) and sl.value == "categories.task":
                out.append("Subscript")
        elif isinstance(node, ast.Call):
            for arg in list(node.args) + [k.value for k in node.keywords
                                          if isinstance(k, ast.Constant)]:
                if isinstance(arg, ast.Constant) and arg.value == "categories.task":
                    out.append(f"Call:{getattr(node.func, 'attr', '?')}")
    return out


def test_P7_阳性对照_AST检查本身能抓到真读取() -> None:
    """⚠ 上面的判据若恒绿就毫无意义：三种读法都要被抓到，说明文字要放过。"""
    assert _tag_reads(ast.parse('X = d["categories.task"]\n')) == ["Subscript"]
    assert _tag_reads(ast.parse('X = d.get("categories.task")\n')) == ["Call:get"]
    assert _tag_reads(ast.parse(
        '"""我们不读 categories.task。"""\nN = "categories.task"\n')) == [], \
        "docstring 与普通说明字符串都不该被判成读取"


def test_P7_类型判定结果必须自带依据() -> None:
    pt = _run(THEORY)["paper_type"]
    for k in ("paper_type", "confidence", "decision_rule", "all_rules", "signals", "checks"):
        assert k in pt, k
    assert pt["signals"]["distinct_theorem_declarations"] >= 3


def test_P7_边界情况必须自报marginal() -> None:
    """阈值差 1 就换判据的论文，不能装作判定很确定。"""
    for txt in (THEORY, EMPIRICAL, SURVEY):
        pt = _run(txt)["paper_type"]
        assert pt["confidence"] in ("high", "marginal")
        if pt["confidence"] == "marginal":
            assert pt["near_boundary"], pt


# ══════════════════════════════════════════════════════════════════════
# P8 —— 路由不确定时不得静默丢掉判据
# ══════════════════════════════════════════════════════════════════════
#
# 实测依据（20 篇分层抽样，读标题+摘要做**银标**，非金标）：
#   · 分类器与银标一致率 75%（15/20）
#   · 5 处分歧**全部同向**（method_theory → empirical）—— 系统性高估理论性
#   · 调阈值修不了：最优门槛只多对 1 篇（拟合噪声）；两组信号区间重叠
#     （定理声明 method_theory {3,4,5,12,15} vs empirical {0,1,3,5}）
# ⇒ 类型判错 = 用错判据表 = 漏掉该查的东西。
# ⇒ 修法与 N_A 同源：不确定就并上另一种类型的判据，多判优于漏判。

def test_P8_marginal时必须并入另一类判据() -> None:
    for txt, title in ((THEORY, "Sharp Bounds for Online Learning"),
                       (EMPIRICAL, "Our Method for Image Classification")):
        r = _run(txt, title)
        pt = r["paper_type"]
        if pt["confidence"] == "marginal":
            assert r.get("routing_note"), f"{pt['paper_type']} marginal 却没有并判据"
            ids = {c["id"] for c in r["criteria"]}
            other = ("empirical" if pt["paper_type"] == "theoretical" else "theoretical")
            # ⚠ TYPE_EXTENSIONS 的值是 **dict 列表**，不能直接进 set（不可哈希）
            other_ids = {c["id"] for c in P.TYPE_EXTENSIONS[other]}
            assert other_ids & ids, (
                f"{pt['paper_type']} marginal 却没并入 {other} 的判据")


def test_P8_high时不得无故并判据() -> None:
    """反向对照：并判据是**异常处理**，不是常态。"""
    for txt, title in ((THEORY, "Sharp Bounds for Online Learning"),
                       (EMPIRICAL, "Our Method for Image Classification")):
        r = _run(txt, title)
        if r["paper_type"]["confidence"] == "high":
            assert r.get("routing_note") is None, r["routing_note"]


def test_P8_marginal理由非空且与confidence自洽() -> None:
    """⚠ 第一版只报 near_boundary，于是「实证论文却有证明块」这种
    near=[] 的 marginal 会显示成「距阈值仅差 1：[]」，自相矛盾。"""
    for txt, title in ((THEORY, "Sharp Bounds for Online Learning"),
                       (EMPIRICAL, "Our Method for Image Classification"),
                       (SURVEY, "A Survey of Machine Learning Benchmarks")):
        pt = _run(txt, title)["paper_type"]
        if pt["confidence"] == "marginal":
            assert pt["marginal_reason"], "marginal 却没有给理由"
        else:
            assert not pt["marginal_reason"], pt["marginal_reason"]


# ⚠⚠⚠ 下面这 20 条是**银标（silver standard），不是金标**：
#
#   谁标的：Mavis，读**标题 + 摘要**（不是全文）逐篇判断。
#   什么时候：2026-10-12。
#   怎么抽的：从 `.runtime/icml60/` 的 64 篇里分层抽样 ——
#     ① `random.Random(777)` 随机 10 篇
#     ② 定理声明数落在 1~5（阈值边界上）的 10 篇
#   为什么留在这里：它支撑了「路由不确定时并判据」这个设计决定，
#     不留可核验的出处，那个决定就只是一句断言。
#   ⚠ **它很弱**：只读了摘要；我自己的判断也可能前后不一致。
#     真要用它调阈值，必须换成人工金标。
#   ⚠ **你可以改**。若你认为某几条标错了，请直接改并说明理由 ——
#     你的异议本身就是这个测量该有的下一步。
#
# 实测结论：一致 15/20 = 75%，5 处分歧**全部同向**
# （method_theory → empirical，系统性高估理论性）。
SILVER_LABELS_20 = {
    "zhang26du": "method_theory",   # 扩散模型零样本逆问题的分级 D-P 遍历
    "thiel26a": "empirical",        # 比较 SFT 与 RL 后训练在质控通过率上的差异
    "he26v": "empirical",           # 混合多任务 RL 框架 + 实验
    "delattre26a": "method_theory",  # 随机平滑的认证鲁棒性 —— 有理论保证
    "dai26e": "empirical",          # 可解释理由抽取的蒸馏方法
    "leclerc26a": "method_theory",  # 推导标度律下界并做实验验证
    "azizian26a": "method_theory",  # ICL 的理论框架 + 分布性质分析
    "acharya26a": "empirical",      # CauSciBench 基准
    "shao26f": "empirical",         # VLM agent 生成可编辑科学插图
    "goel26b": "empirical",         # 训练 AI co-scientist
    "ruan26a": "method_theory",     # 扩散推理的几何视角 + 一致性方法
    "yao26p": "empirical",          # ⚠ 分类器判 method_theory（定理声明 5）
    "wang26bn": "empirical",        # ⚠ 同上（定理声明 5）
    "jiang26aw": "method_theory",   # 不动点式精修
    "li26bm": "method_theory",      # 摘要说「we formalize a theoretical …」
    "jia26d": "empirical",          # ⚠ 分类器判 method_theory（定理声明 3）
    "wu26bt": "empirical",          # ⚠ 同上（定理声明 3）
    "pham26b": "method_theory",     # 分布修正估计的理论侧
    "kou26a": "empirical",          # ⚠ 分类器判 method_theory（定理声明 3）
    "nguyen26r": "method_theory",   # 数据无关蒸馏的更新向量
}


def test_P8_银标可复核且分歧方向唯一() -> None:
    """把上面那份银标钉住：数量、覆盖、以及**分歧方向**。

    ⚠ 分歧方向是本次设计的依据（系统性高估理论性 ⇒ 路由要更保守），
    所以钉住「不允许出现 empirical→method_theory 的反向分歧」。
    """
    import collections
    rows = json.load(open(
        str(ROOT / ".runtime" / "icml60" / "silver20_rows.json"))) \
        if (ROOT / ".runtime" / "icml60" / "silver20_rows.json").exists() else None
    if rows is None:
        pytest.skip("银标测量产物不在 .runtime/（该目录不入 git），"
                    "本条在跑过抽样脚本的机器上生效")
    assert {r["id"] for r in rows} == set(SILVER_LABELS_20), "抽样集与银标不一致"
    for r in rows:
        r["silver"] = SILVER_LABELS_20[r["id"]]
    bad = [r for r in rows if r["silver"] != r["pred"]]
    directions = {f"{r['pred']}->{r['silver']}" for r in bad}
    assert directions <= {"method_theory->empirical"}, (
        f"出现了反向分歧 {directions} —— 银标或分类器至少有一个需要复查")
    assert 0 < len(bad) < len(rows), f"分歧数 {len(bad)} 不合理（0 或全错都不像）"


# ══════════════════════════════════════════════════════════════════════
# 两张表永不融合
# ══════════════════════════════════════════════════════════════════════

def test_两张表必须分开且带说明() -> None:
    r = _run(EMPIRICAL)
    t = r["relative_progress_vs_absolute_readiness"]
    assert set(t) == {"relative_progress", "absolute_readiness"}, set(t)
    assert "永不融合" in r["tables_never_merged"]
    # ⚠ 两表**各自**可以有同名键（absolute_readiness 本来就有 name）；
    #   真正要保证的是「不能被合并成一份」—— 顶层两个键都在、
    #   且各自的内容形状不同（进展按主张组织，成熟度按缺失产物组织）。
    assert t["relative_progress"], "阳性对照失败：进展表是空的"
    assert all("what" in x and "missing" not in x for x in t["relative_progress"])
    assert all("criterion" in x and "missing" in x for x in t["absolute_readiness"])
    assert t["relative_progress"] != t["absolute_readiness"]


# ══════════════════════════════════════════════════════════════════════
# 判据自身的自检：每条 test_ 都能被变异臂打红吗？
# ══════════════════════════════════════════════════════════════════════

def test_变异自证入口存在() -> None:
    """变异脚本 `.runtime/mut_paper_evidence_audit.py` 必须真的存在并自证过。

    ⚠⚠ 判据文件说「变异自证过」而脚本不存在 = 一句空话。
    ⚠ 这里用 **AST 数 ARMS 列表长度**，不用 `src.count("ARM")` ——
      子串计数会把 ARMS 一并算进去，是脆判据，第一版就因此恒红过。
    """
    script = ROOT / ".runtime" / "mut_paper_evidence_audit.py"
    if not script.exists():
        pytest.skip("变异脚本未提交（.runtime/ 不入 git），本条在有脚本的机器上生效")
    src = script.read_text()
    tree = ast.parse(src)
    arms = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "ARMS" for t in node.targets):
            arms = ast.literal_eval(node.value)
    assert isinstance(arms, list), "脚本里找不到 ARMS 列表字面量"
    assert len(arms) >= 4, f"变异臂只有 {len(arms)} 条"
    for a in arms:
        for key in ("id", "why", "anchor", "repl", "red"):
            assert key in a, f"{a.get('id')} 缺字段 {key}"
        assert isinstance(a["anchor"], str) and len(a["anchor"]) > 20, \
            f"{a['id']} 锚点太短，容易误匹配"
    assert "mutationbak" in src, "变异脚本必须能自愈还原"
    assert "控制臂" in src, "变异脚本必须先跑控制臂"


# ── 真实数据（可选）─────────────────────────────────────────────────────
#
# ⚠ 真实全文不在 git 里（`.runtime/` 被 ignore），所以只能条件跑。
# ⚠⚠ 这里**不做**任何区分度/阈值断言 —— 60 篇在 9% spotlight 率下只有
#   ~5 个正例，n=5 算不出可信 AUC。本轮的真实结论（AUC=0.143）来自
#   23 篇/2 正例的那次判决实验，已写进模块 docstring 与本文件开头。
#   这里只钉「真实全文上判据不许崩、span 必须可复核」。

REAL_DIR = ROOT / ".runtime" / "icml60" / "txt"


@pytest.mark.skipif(not REAL_DIR.exists(), reason="未跑抓取脚本，无真实全文")
@pytest.mark.parametrize("txt_path", sorted(REAL_DIR.glob("*.txt"))[:40])
def test_真实全文上span全部可复核(txt_path: Path) -> None:
    text = txt_path.read_text(errors="replace")
    r = P.run(path=str(txt_path))
    assert r["success"]
    assert r["evidence_basis"] == "fulltext", f"{txt_path.name} 未被认作全文"
    n = 0
    for key, e in r["evidence_ledger"].items():
        for s in e["spans"]:
            assert s["quote"] in text, f"{txt_path.name}/{key} span 不在原文里"
            n += 1
    assert n > 0, f"{txt_path.name} 一条证据都没有"


@pytest.mark.skipif(not REAL_DIR.exists(), reason="未跑抓取脚本，无真实全文")
@pytest.mark.parametrize("txt_path", sorted(REAL_DIR.glob("*.txt"))[:40])
def test_真实全文上类型判定必须在已知枚举内(txt_path: Path) -> None:
    r = P.run(path=str(txt_path))
    pt = r["paper_type"]["paper_type"]
    assert pt in ("theoretical", "method_theory", "empirical", "survey"), pt
    assert {c["verdict"] for c in r["criteria"]} <= set(P.VERDICTS)