#!/usr/bin/env python3
r"""`STANDARD_WORDS` 收放宏的判据（2026-10-06 新增）。

## 守的是哪个失败

这张表的用途是「数学区里遇到未知命令就抛错，不静默删」。它因此有**两个方向**的风险：

· **太窄** ⇒ 正常的 AMS 符号（`\checkmark`）把整篇论文挡在门外 ——
  实测 `2607.27946v1` 就是这么被跳过的。
· **太宽** ⇒ 一个**结构性**宏（`\begin{...}` 之外的、删掉会毁掉结构的）
  混进来，公式看着「过了」，实际内容已经错了。

第二条更要命：第一条只会少一篇论文，第二条会**产出一份看起来正常的错公式**。

## 筛选标准（与 `latex_preprocess` 里的注释同源）

**删掉它会不会让公式的数学含义变质。** 会 ⇒ 收进表；不会 ⇒ 留在外面被删。
所以本文件正面列「必须收」的那些，反面列「必须不许收」的那些。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.papers.latex_preprocess import STANDARD_WORDS, preprocess  # noqa: E402

TABLE = set(STANDARD_WORDS.split())


def _kept(macro: str) -> bool:
    return macro in TABLE


# ---------------------------------------------------------------- 必须收


#: 承载数学含义、删掉就错的 AMS 符号/环境。
#: 每一项都配一句「删掉之后公式会变成什么意思」—— 没有这句就说明
#: 没想清楚它凭什么进表，那它就不该进表。
MUST_KEEP = {
    "checkmark": "表示「这条约束成立」；删掉凭空多一句话",
    "qed": "证毕标记；删掉看不出证明结束",
    "blacksquare": "证毕标记",
    "square": "证毕标记",
    "therefore": "逻辑连接符，删掉两个式子变成并列",
    "because": "逻辑连接符",
    "land": "合取，删掉两个条件变成二选一",
    "lor": "析取，删掉两个条件变成全都要",
    "Join": "连接符，删掉两个元素的关系消失",
    "lesssim": "关系符，删掉变成不等号",
    "gtrsim": "关系符",
    "nleq": "关系符，删掉后「不是 ≤」变成「≤」",
    "ngeq": "关系符",
    "nless": "关系符",
    "ngtr": "关系符",
    "approxeq": "关系符，删掉后「≈」变成「=」",
    "triangleq": "定义符，删掉后定义关系消失",
    "complement": "补集，删掉后集合的补消失",
    "circledast": "二元运算",
    "boxtimes": "二元运算",
    "bigstar": "二元运算",
    "argmax": "极值函数，删掉后「求最大值」变成「最大值」",
    "argmin": "极值函数",
    "nonumber": "去掉公式编号；删掉后该式会被编号，编号会与正文对不上",
    "notag": "同上",
    "substack": "上下标里的多行条件；删掉后求和/取遍的条件消失",
    "gathered": "多行公式环境",
    "split": "对齐公式环境",
    "dcases": "分段函数环境，删掉后分段条件消失",
    "alignat": "对齐公式环境",
    "flalign": "对齐公式环境",
    "xrightarrow": "带参箭头，箭头上的条件消失",
    "xleftarrow": "带参箭头",
    "stackrel": "上方加内容",
    "ensuremath": "保证数学模式",
    "dotsc": "上下文相关的省略号",
    "coloneqq": "定义符",
    "eqcolon": "定义符",
    # 第二批：`2607.02460v1` 展开 \input 之后立刻撞上的那批
    "setminus": "集合差；删掉之后 `A \\setminus B` 变成 `AB`，"
                "读起来仍像集合表达式，审校时极难发现",
    "underbrace": "公式下方的说明；删掉说明文字消失",
    "overbrace": "公式上方的说明",
    "hbar": "约化普朗克常数，删掉变成 h",
    "ell": "变长的 l（与 1/O/ℓ 区分），删掉会混同",
    "Re": "实部，删掉实虚不分",
    "Im": "虚部，删掉实虚不分",
    "wp": "Weierstrass p 函数",
    "sqsubset": "平方子集关系",
    "sqcap": "平方交",
    "sqcup": "平方并",
}


def test_承载数学含义的AMS符号都在表里():
    缺 = sorted(m for m in MUST_KEEP if not _kept(m))
    assert not 缺, (
        "这些宏删掉就会让公式变质，却不在 STANDARD_WORDS 里 ⇒ "
        "整篇论文会被「数学区未识别宏」挡下。缺：%s" % (缺,))


def test_表里没有搬内容的结构性宏():
    r"""`\input` / `\include` 这类**把别的文件搬进来**的宏不许进表。

    为什么危险：它们被删掉之后，`preprocess` 会安静地产出一份
    **少了整章正文**的「转换结果」，而后续所有闸门看到的都是一份
    看起来正常的短文档 —— 那种错最难被发现。

    ⚠ 刻意**不含** `documentclass` / `usepackage`：它们本来就在表里，
    因为它们只声明格式、**不携带正文**，剥掉无害。把它们算成危险
    是第一版判据写错的地方（实测当场判红）。
    """
    危险 = {"input", "include", "includeonly", "graphicspath"}
    混进来 = sorted(危险 & TABLE)
    assert not 混进来, (
        "搬内容的结构性宏混进了表里，删掉后会安静地产出缺章的短文档：%s" % (混进来,))


def test_新增宏不得让已验证论文少公式():
    r"""守「往白名单里加一个词」这件事本身。

    ## 实测踩到的（2026-10-06）

    给表补 AMS 符号那批，顺手加了 `\resizebox`。已验证过的
    `2607.23792v2` 立刻从 **63 处公式掉到 59**，
    逐词排查（`.cache/probe_macro_regress.py`）定位到它就是肇事词。

    ## 为什么这是个真问题，而不是「少一个宏而已」

    `preprocess` 对两类宏的处理**完全不同**：

    · **未知**宏 ⇒ 在进 pandoc **之前**把宏名剥掉
    · **已知**宏 ⇒ 原样传给 pandoc，由 pandoc 自己解释

    ⇒ 所以「加进白名单」会**改变 pandoc 的产出**，不只是「少抛一个错」。
    `\resizebox{w}{h}{$\displaystyle \sum x_i$}` 这种「盒子包数学」，
    pandoc 处理不好；剥掉宏名反而让公式完整。

    ## 为什么用合成夹具而不是真论文

    ## 夹具的形状必须和真论文一样（第一版写错过）

    真论文里 `\resizebox` **不在数学区内**，它自己包着一个数学区：

        \resizebox{0.9\linewidth}{!}{$\displaystyle \sum x_i$}

    第一版把它包进了 `\begin{equation}…\end{equation}`，
    于是 `resizebox` 本身落在数学区 → `preprocess` 直接抛错
    （这其实是**对的**行为：数学区的未知宏就该抛），
    判据红的原因却是我把夹具写错了形状，不是被测行为变了。
    ⇒ 「判红」和「夹具写错」在结果上同形，先核对夹具再改判据。
    """
    tex = (r"\resizebox{0.9\linewidth}{!}{$\displaystyle "
           r"\sum_{i=1}^{n} \alpha_i x_i$}" "\n"
           r"普通正文一句。")
    assert "resizebox" not in TABLE, (
        "`resizebox` 一旦回到表里，pandoc 就会接手「盒子包数学」，"
        "实测已验证论文的公式数会从 63 掉到 59 ⇒ 它必须留在表外")
    out, _n = preprocess(tex)
    assert r"\sum_{i=1}^{n} \alpha_i x_i" in out, (
        "盒子壳剥掉之后公式本体应当完整保留，实际：%r" % out)
    assert "普通正文一句。" in out, (
        "不该把盒子外面的正文一起吃掉：%r" % out)


def test_resizebox在数学区内时仍然抛错():
    """反向锚点：上一条说的是「不在数学区」，这里钉住「在数学区」。

    缺了它，「`resizebox` 不在表里」也可能是因为**根本没被识别到**，
    而上一条照样绿 —— 那就证明不了「壳被剥掉、公式保住」这条语义。
    """
    tex = r"$\resizebox{2em}{!}{x} + y$"
    try:
        preprocess(tex)
    except ValueError as e:
        assert "resizebox" in str(e), "报错要说清是哪个宏：%s" % e
    else:
        raise AssertionError(
            "数学区里遇到未知宏必须抛错（宁可跳过也不产出错的公式）；"
            "它没抛，说明「数学区严格」这条语义已经不成立")


def test_documentclass和usepackage在表里是合理的():
    """给上一条一个反向锚点。

    没有这一条，「`documentclass` 不在表里」也会让上一条绿 ——
    而那恰恰不是本条要禁止的东西。判据要能区分「该禁的」与「不禁的」。
    """
    assert "documentclass" in TABLE and "usepackage" in TABLE, (
        "声明类宏若不在表里，`\\documentclass{article}` 会被当成未知宏走删除分支"
        "（正文区静默删、数学区抛错），那会让每篇论文都在第一个宏上就出问题")


def test_新收的宏在数学区里不再抛错():
    r"""端到端：`\checkmark` 出现在数学区，`preprocess` 应当**放行且原样保留**。

    守的是「表加了名字，但 `preprocess` 的判定路径没走到」这种
    「改了 A 以为 B 也变了」。

    ⚠ 断言写的是「**不抛错 + 宏名还在**」，不是「宏名不在」——
    第一版我写成后者、当场判红：`preprocess` 的语义是
    **已知宏保留、未知宏剥离**，已知宏被剥掉才说明它被误判成未知了。
    """
    tex = r"$\mathcal{S}_t \models \checkmark \; X_i^\top w \geq 0$"
    out, _n = preprocess(tex)               # 不抛错本身就是被测行为
    assert r"\checkmark" in out, (
        "已知宏被剥掉了，说明它被判成未知宏：%r" % out)


def test_真正未知的宏仍然抛错_不能因为表变大就放水():
    tex = r"$\alpha \notarealmacro{x} + \beta$"
    try:
        preprocess(tex)
    except ValueError as e:
        assert "notarealmacro" in str(e), "报错要说清是哪个宏：%s" % e
    else:
        raise AssertionError("一个真·未知的宏被放过了 ⇒ 表已经放水")


def test_正文区的未知宏仍然被静默删掉_严格性不外溢():
    out, _n = preprocess(r"正文里有个 \notarealmacro{x}，不在数学区。")
    assert "notarealmacro" not in out
    assert "正文里有个" in out, "只该删宏本身，不该把整句吃掉：%r" % out