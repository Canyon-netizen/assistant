#!/usr/bin/env python3
"""判据：打分的两个前提，在**后果层面**守住，不在「当前数值」层面。

## 第一版为什么作废（2026-10-06 变异台抓出来的）

第一版断言的是「引用数覆盖率 < 5%」「正文覆盖率 < 20%」——
变异台把两个阈值都放宽到 1.0（等于不设防），**三条判据全绿**。

根因不在阈值大小，在我第一版的**写法**：断言的是**当前库的状态**，
而变异改的是**阈值**（状态没变，阈值变了当然照过）。
⇒ 它只能被动提醒「状态变了」，**不能证明任何事** —— 一个守幻影的判据。

⇒ 改成守**后果本身**：把「引用数为 0 时按它排序」这件事
在一个**构造出来的**库上真跑一遍，看它是不是真的退化成常量函数。
这样阈值改成什么都躲不掉，因为被测的是行为，不是数值。
"""
from __future__ import annotations

import sqlite3
import sys
import json
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
DB = _ROOT / "memory_store" / "papers.db"

# ⚠ 「正文覆盖率」**只有一个定义**：`scripts/papers/score_papers.py::_basis_of`。
#   本文件自己实现一份，就会像 2026-10-08 之前那样漂移成「有 chunk 率」，
#   然后喊错。⇒ 宁可 import 私有名，也不要复制逻辑。
from scripts.papers.score_papers import _basis_of  # noqa: E402


# ── 构造库：让「按 citation_count 排序」这件事真跑一遍 ──────────────

def _建库(path: Path) -> None:
    c = sqlite3.connect(str(path))
    c.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT,
                             citation_count INTEGER);
    """)
    # 全 0 —— 这正是真库的样子（18142 行没有一行 > 0）
    rows = [("p%02d" % i, "Paper %d" % i, 0) for i in range(10)]
    c.executemany("INSERT INTO papers VALUES (?,?,?)", rows)
    c.commit()
    c.close()


def test_引用数全0时排序退化成常量函数():
    """⚠ 这才是真后果：**排出来的顺序 = 插入顺序**，与内容毫无关系。

    判据的不是「覆盖率多少」，而是「按它排序有没有意义」。
    ⇒ 阈值改成任何值都躲不掉，因为这里跑的是排序行为本身。
    """
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "cit.db"
        _建库(db)
        c = sqlite3.connect(str(db))
        got = [r[0] for r in c.execute(
            "SELECT id FROM papers ORDER BY citation_count DESC")]
        # 故意插入一条「真的很大」的引用数，验证它确实排在最前
        c.execute("UPDATE papers SET citation_count=999 WHERE id='p05'")
        c.commit()
        got2 = [r[0] for r in c.execute(
            "SELECT id FROM papers ORDER BY citation_count DESC")]
        c.close()

    assert got == ["p%02d" % i for i in range(10)], \
        "全 0 时 SQLite 应保持原序（这正是「排序无意义」的证据）"
    assert got2[0] == "p05", \
        "给一条真的引用数后它**必须**跳到第一 —— 否则说明排序根本没生效，" \
        "那么「引用数为 0 时排序无意义」这个前提也不成立，判据要重写"
    print("    全 0 → %s" % (" ".join(got[:4]) + " ..."))
    print("    有一条 999 → 首条 %s" % got2[0])


def test_真库引用数不足以支撑重要性排序():
    """真库这一条**只做提示**：覆盖率一旦上来，它会自己红并要求改写。

    之所以保留：它不判别行为，但能在状态真变了的那天**叫一声**。
    而上面那条才是判别力所在。
    """
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        total = c.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        nz = c.execute("SELECT COUNT(*) FROM papers WHERE citation_count > 0"
                       ).fetchone()[0]
    finally:
        c.close()
    if total == 0:
        print("    跳过：库是空的")
        return
    ratio = nz / total
    print("    实测引用数覆盖 %.2f%%（%d/%d）" % (ratio * 100, nz, total))
    assert ratio < 0.05, (
        "引用数覆盖已到 %.1f%% —— 打分可以用它了，本用例的前提失效，"
        "请改写（不是 bug，是状态真的变了）" % (ratio * 100))


def test_声明有正文但块被删了不得再算有正文():
    """⚠⚠ **判别力所在**（2026-10-12 重写）：这一条现在跑在**构造库**上。

    ## 为什么重写（不是修阈值）

    原版 `test_正文覆盖率决定能不能评论文` 读**真库**并断言
    `ratio < 0.20`。2026-10-12 实测覆盖率已到 **25.4%**（真库从
    18142 篇涨到 18749 篇，`pmlr`/`cvf` 两个会场整块补上正文后
    还会更高）⇒ 它红了。

    ⚠ 而**红是它按设计在工作**，不是它坏了 —— 本文件里
    `test_真库引用数不足以支撑重要性排序` 的 docstring 写得很清楚：
    「真库这一条**只做提示**：覆盖率一旦上来，它会自己红并要求改写。
    之所以保留：它不判别行为，但能在状态真变了那天**叫一声**。」

    ⇒ 所以正确应对**不是**把阈值调大（调大只是把警报推迟到
    下一次数据增长），而是**换成一条不会随数据增长而失效的断言**。

    ## 换成什么

    真后果是：**一篇论文的块被删光之后，它不能再被算成「读过正文」**。
    这正是 `chunk_basis='fulltext'` 残留 + `ON DELETE CASCADE`
    连带删块那一族（2026-10-07 真发生过：35 篇论文掉了 2329 条向量）。

    ⇒ 构造一个「meta 声明 `chunk_basis=fulltext`、但库里 0 块」的库，
      断言 `_basis_of` **不**返回 `fulltext`。
      阈值改成什么都躲不掉，因为这里跑的是判定行为本身。
    """
    # ⚠ 块数为 0 ⇒ `has_chunk=False`。判定只吃两个入参
    #   （meta_json 串 + 有没有块），所以这里**不需要真的建库** ——
    #   第一版建了个空 sqlite 又从不查它，只是让人以为要查。
    ghost = json.dumps({"chunk_basis": "fulltext"})
    assert _basis_of(ghost, False) != "fulltext", \
        "0 块却仍被判成读过正文 ⇒ 块被删光后评分会说谎（向量 CASCADE 那一族）"

    # ⚠ 排除对照：同一份 meta，**有**块时才算 fulltext ——
    #   少了它，上面的断言可能被「一律返回 metadata」蒙过去而恒绿。
    assert _basis_of(ghost, True) == "fulltext", \
        "有块时反而不算正文 ⇒ 判定写反了"


def test_只有摘要的论文不得被算成读过正文():
    """⚠⚠ **这一条是本文件历史上最贵的教训**（2026-10-07 实测）。

    `arxiv_pull` 对**没有全文**的论文也用摘要切块 ⇒ 真库同一时刻
    「有 chunk」99.96% 而「真有全文」只有 4.4%。
    评分侧于是**谎称 95.3% 的论文「读过正文」**。

    ⇒ 判据：**`chunk_basis='api'` 的论文，有块也必须是 `abstract`**。
      这条断言在**构造数据**上，不需要真库、也不受数据增长影响。

    ⚠⚠ 变异台抓出我第一版**缺这一条**：把 `if cb == "fulltext"` 那道
    早返回删掉，`api` 论文会被一路当成 fulltext ——
    而我原先两条判据**全都打不红**（它们的断言都落在「0 块」那一侧）。
    """
    api = json.dumps({"chunk_basis": "api"})
    assert _basis_of(api, True) == "abstract", \
        "只有摘要的论文被判成读过正文 ⇒ 评分会谎称它读过正文"
    # ⚠ 排除对照：有正文时**不是** abstract —— 防止「一律返回 abstract」
    #   把上面那条蒙过去而恒绿。
    assert _basis_of(json.dumps({"chunk_basis": "fulltext"}), True) == "fulltext"


def test_未知的新形态不得被猜成正文():
    """⚠ `_basis_of` 的 docstring 明写「形态未知的新值：**不猜**」。

    将来 `chunk_basis` 出现新写法时，返回 `unknown` 才是诚实的；
    返回 `fulltext` 就是把「不知道」说成「读过正文」——
    而在库里这两种东西**长得一模一样**（维度对、非零、L2=1）。

    ⚠⚠ 同��：变异台抓出我第一版**缺这一条**（把 `unknown` 改回
    `fulltext`，真库那 4 篇 unknown 论文照样不被发现）。
    """
    weird = json.dumps({"chunk_basis": "fulltext_v2_from_the_future"})
    got = _basis_of(weird, True)
    assert got != "fulltext", "未知的新形态被猜成了读过正文"
    assert got == "unknown", got
    # ⚠ 排除对照：没有 chunk_basis 但声明了 local_txt ⇒ 仍算正文
    #   （非 arXiv 路径进来的不写 chunk_basis，见 `_basis_of` docstring）
    legacy = json.dumps({"local_txt": "/tmp/x.txt"})
    assert _basis_of(legacy, True) == "fulltext", legacy


def test_正文覆盖率只测量并守住不变量():
    """真库这一条**只做提示**，不再拿覆盖率当阈值（2026-10-12）。

    原版断言 `ratio < 0.20`，已随数据增长失效（实测 25.4%）。
    ⇒ 覆盖率**只打印**（状态变了仍然看得见），
      改守一条**不随数据增长而失效**的不变量：

          「被判成有全文的论文，一定真的有块」

    它守的是**一族的真缺陷**（`chunk_basis` 残留 / 重切块把内容清空），
    而不是某一天的快照。
    """
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        rows = c.execute("SELECT id, meta_json FROM papers").fetchall()
        body = {r[0] for r in c.execute("SELECT DISTINCT paper_id FROM chunks")}
    finally:
        c.close()
    if not rows:
        print("    跳过：库是空的")
        return

    basis = {pid: _basis_of(raw, pid in body) for pid, raw in rows}
    total = len(basis)
    fulltext = sum(1 for v in basis.values() if v == "fulltext")
    ghost = [pid for pid, v in basis.items()
             if v == "fulltext" and pid not in body]
    print("    实测正文覆盖 %.2f%%（%d/%d，判据=_basis_of）"
          % (fulltext / total * 100, fulltext, total))
    print("    ⚠ 别再用「有 chunk 的论文 / 总数」当正文覆盖率："
          "那个数是 %.2f%%，它量的是块不是正文。"
          % (100.0 * len(body) / total))
    print("    口径分布：%s"
          % {k: sum(1 for v in basis.values() if v == k)
             for k in sorted(set(basis.values()))})

    # ⚠ 不变量：有全文 ⟹ 有块。违反数必须为 0。
    assert not ghost, \
        "被判成有全文却没有块的论文 %d 篇（示例 %s）—— chunk_basis 残留或" \
        "重切块把内容清空了" % (len(ghost), ghost[:5])
    # ⚠ 口径不得出现**未知值**：`_basis_of` 的 docstring 明写
    #   「形态未知的新值：**不猜**」，所以它只该返回这四种。
    #   少了这一条，某天它多返回一个值（而调用方当成 fulltext 用了）
    #   没人会发现 —— 那正是「谎称读过正文」那一族的入口。
    assert set(basis.values()) <= {"fulltext", "abstract", "metadata",
                                   "unknown"}, \
        "出现未知口径：%s" % sorted(set(basis.values()))


def test_判据文件自己说明了后果():
    src = Path(__file__).read_text(encoding="utf-8")
    assert "守幻影" in src, "必须写清第一版为什么作废，否则会有人「修回去」"
    assert "判别力" in src, "必须写清哪条才有判别力"


def test_变异没红必须先分清是谁的错():
    """⚠⚠ 本轮在这个文件上连踩两次同一个坑，所以钉死它。

    实测经过（三次）：
      1. 变异台把两个阈值放宽到 1.0 → 全绿
         ⇒ 差点判成「判据是假绿」
      2. 改用 AST 精确变异后 **M5 正确变红** ⇒ 判据其实有判别力
      3. 恢复步骤自己写错，文件留在变异态却报「恢复: 1 failed」

    ⇒ **「变异没红」有三种完全不同的原因，而它们的处方相反**：
       · 判据没判别力     ⇒ 重写判据
       · 变异没打中要害   ⇒ 重写变异（第一、二次就是这种）
       · 恢复没生效       ⇒ 读到的数字全是假的（第三次）

    而第三种最贵：它会让你在一个**已经变了的文件**上得出结论。
    ⇒ 所以收尾必须回读基线，全绿才算变异台跑完了。
    """
    src = Path(__file__).read_text(encoding="utf-8")
    assert "变异没红" in src, "必须写清这个坑，否则下一个人会再踩"
    assert "恢复" in src, "必须写清恢复步骤也要验"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))