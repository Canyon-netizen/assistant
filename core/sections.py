r"""core.sections — 论文小节标题识别（**单一来源**）。

## 为什么要有这个模块

仓库里曾有**三份互不相干**的「小节标题长什么样」判定，各自演化、各自漂移：

| 位置 | 覆盖范围 | 后果 |
|---|---|---|
| `indexer/chunker.py` 的 `_SECTION_RE` | 只有 11 个英文词 | 中文论文 section 恒空；`?section=` 过滤对 PDF 全程失效 |
| `skills/research/paper_summarizer.py` 的 `SECTION_PATTERNS` | 英文 + 中文 | （2026-10-02 才补上中文） |
| `app/backend/library.py` 的 `_SEC_HEAD_RE` | 只认 markdown `##` | 对 PDF 抽出的正文一节都命中不了 |

三份都写着「章节标题判定」，于是修一份不会传导到另一份 ——
`chunker` 的那份在 2026-10-01 之前**从来没支持过中文**，
而 `paper_summarizer` 的那份当天就补了。现在统一从这里取。

## 刻意不做的事

- **不合并 markdown 层级**。`app/backend/library.py::_section_slice` 需要
  「到同级或更高级标题为止」这种**层级**语义，本模块是**平铺**的
  （小节之间平级，没有父子）。把 `_SEC_HEAD_RE` 换成本模块的
  `MARKDOWN_HEADING_RE` 是安全的（正则逐字相同），但**用它重写
  `_section_slice` 会丢掉层级判断**，别试。
- **不合并 `split_sections` 与 `heading_spans` 的语义**。
  前者返回的 `start` 在标题行**之后**（只含正文，摘要抽取依赖这个位置），
  后者把标题行**包含在内**（切块要标题自解释）。看起来像重复，其实是两种
  用途，硬合并会破坏其中一边。

## 模式里的 `\s`

`SECTION_PATTERNS` 里**一个裸 `\s` 都不能有**。配 `re.MULTILINE` 时 `\s`
含换行，于是 `'2026\nIntroduction'` 会被当成**一个**标题
（`\\d+` 吃 `'2026'`、`\s+` 吃 `'\n'`、`[A-Za-z ]` 吃 `'Introduction'`），
start/end 全错位。小节标题按定义只能占一行 → 一律写 `[ \t]`。
实测这个 bug 真的发生过。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "SECTION_PATTERNS",
    "SECTION_RE",
    "SECTION_NAME_MAX_CHARS",
    "is_plausible_section_name",
    "MARKDOWN_HEADING_RE",
    "PREAMBLE_NAME",
    "REFERENCE_SECTION_RE",
    "is_reference_section",
    "is_date_line",
    "split_sections",
    "looks_like_heading",
    "heading_spans",
    "iter_by_heading",
]

# 前言（标题/作者/单位/日期/摘要）这一段的小节名。
# 用空串会被 `chunks.section` 的消费端当成「没有小节」，
# 所以给个显式名字，前端下拉框也才有第一项可显示。
PREAMBLE_NAME = "（前言）"


# ── 参考文献小节判据 ──────────────────────────────────────────────────
#
# 为什么单独一个函数：参考文献块**答不了任何问题**，却因为整段都是
# 「作者 + 标题 + 年份 + 会议」，天然包含大量检索词，命中率极高。
# 实测（2026-10-02，全文回填语料 51121 块，10 查询 × top5）：
#
#     References 类占全部块          9.10%（4650 块）
#     每次 top5 里的 References 命中  9/50 = 18%
#
# 18% 的位置被答不了问题的行占掉了。
#
# ⚠⚠ **必须整名匹配，不能用前缀匹配**（实测踩过）
#   朴素写法 `^.*references?\b` 在真实语料上会误杀 27 块真正文小节：
#     '2 Reference-Governed Safe Output Agreement'      4 块
#     '4 Reference Architecture'                        2 块
#     'Reference-Free Post-Training of Open LLMs'       1 块
#     'Reference sequence that solves the environment'  1 块
#   那是**论文标题和正文章节名**，丢掉等于静默删内容。
#   所以要求「剥掉编号和分隔符之后，剩下的正好是参考文献这几个词」。
#
# 实测语料里干净的变体只有 6 个（合计 4650 块）：
#   'References' 4044 / 'REFERENCES' 564 / '23 References' 33
#   / '9. References' 5 / '7. References' 3 / '8 References' 1
#
# ⚠ 2026-10-02 补：末尾允许一个 2-4 位数字（页码/栏号残留）。
#   起因是我第一版**故意**排除了 'References 635'（17 块），理由写的是
#   「分不清是参考文献还是后面跟了页码」。这个理由随后被实测**证伪**：
#   全语料有 46 种小节名带这种尾巴、合计 153 块，而且**不只 References** ——
#     '4 Discussion 506'（10 块） / '3.4 Robustness of Emergent Strategies 463'
#     '1 Introduction 34'（7 块） / '2.2 Agent Behavioral Model 155'
#   同一个后缀出现在各种小节上，说明它是 PDF 抽取的**页码残留**，
#   而不是某个小节特有的编号。所以 'References 635' 就是 References 小节。
#   （顺带说明：初版那条注释是**推测**，写成实测语气了 —— 推测被证伪却没人查，
#    是比写错更隐蔽的一种错。）
REFERENCE_SECTION_RE = re.compile(
    r"^\s*(?:\d+|[IVXLC]+)?\s*[\.\)]?\s*"
    r"(?:references?|bibliography|参考文献)"
    r"(?:\s+\d{2,4})?\s*$",
    re.IGNORECASE,
)


#: 「参考文献小节」的**粗筛**段名模式（SQL `LIKE` 用）。
#:
#: ⚠⚠ **这份表以前抄过三遍**（`indexer/search.py::_reference_chunk_ids`
#:   · `scripts/papers/backfill_embeddings.py::_COARSE_SECTION_LIKE` · 面板那一侧），
#:   而「两处各写一套段名判据必然漂 —— 实测正是这么漂的」
#:   （`scripts/papers/backfill_embeddings.py` 的注释原话）。
#: ⇒ 现在**只有这一份** ⇒ 粗筛模式不许再抄。
#:
#: ⚖ **粗筛只是「少读」的那一层，不是判据** ⇒ 真判据是上面的
#:   `is_reference_section`（整名正则，真库实测认 17 种形态）⇒
#:   ⚠⚠ 抄这份模式时**不许**改字面（第一版就把 `%ibliograph%` 抄成了
#:   `%ibliiograph%` ⇒ 粗筛一条都匹配不上 ⇒ count 少报 ⇒ 静默漏判）。
REFERENCE_SECTION_LIKE: Tuple[str, ...] = (
    "%eference%", "%ibliograph%", "%参考文献%",
)


def reference_section_like_sql(alias: str = "c", op: str = "LIKE") -> str:
    """粗筛「像参考文献小节」的 SQL 片段（**不带** WHERE/AND）。

    ⚖ 用 `LOWER(COALESCE(alias.section,''))` ⇒ 段名为 NULL 时落成空串
    ⇒ 空串不匹配任何模式 ⇒ **空段名的块一律保留**
    （⚠⚠ 这是硬要求：真库 10,189 篇「只有 1 块」的论文，那一块是唯一的真摘要）。

    ⚖⚠ **粗筛不是判据** ⇒ 捞出来的行**必须**再过一遍 `is_reference_section`
    （否则会把 'Reference Architecture' 这类真正文小节误杀）。
    """
    parts = []
    for pat in REFERENCE_SECTION_LIKE:
        parts.append("LOWER(COALESCE(%s.section,'')) %s ?" % (alias, op))
    return "(" + " OR ".join(parts) + ")"


def is_reference_section(name: Optional[str]) -> bool:
    """这个**小节名**是不是参考文献小节。

    入参是 `chunks.section` 的值（可能为 None / 空串 / 带编号）。
    判据在 `REFERENCE_SECTION_RE`，理由见上面的注释。

    ⚠ 2026-10-02 记的负控：初版写的是 `name.lower().startswith("reference")`，
      在真实语料上把 'Reference Architecture' 这类正文章节判成参考文献 ——
      前缀匹配的问题不是「松了一点」，是**方向反了**：
      参考文献在语料里是以 'References' **整名**出现的，
      真正会撞上的恰恰是那些**以 Reference 开头但不是参考文献**的小节。
    """
    if not name:
        return False
    return bool(REFERENCE_SECTION_RE.match(name))


# ── 章节标题常见模式（PDF 解析后用来粗切） ──
#
# ⚠ 2026-10-02 补中文小节名。原来这一整块**只有英文**，
#   于是中文论文切出 0 个 section，摘要抽取直接掉进 body_para 兜底，
#   而兜底在无空行 PDF 上会把**整篇文档**当摘要。
#   实测真中文 PDF：abstract 字段里塞的是「标题+作者+单位+日期+摘要+引言+方法」。
#
# ⚠ 2026-10-02 补的英文编号式来自 `indexer/chunker.py` 原来的 `_SECTION_RE`：
#   它能认 '1 Introduction'，但 `indexer/chunker` 那份的关键词表比这里短
#   （少 Methodology / Background / Acknowledgements / Appendix）。
#   合并时取**并集**，不是取某一份。
SECTION_PATTERNS = [
    # ⚠ 这几条里**一个裸 \s 都不能有**。配 re.MULTILINE 时 \s 含换行：
    #   '2026\nIntroduction' 会被当成**一个**标题（\d+ 吃 '2026'、
    #   \s+ 吃 '\n'、[A-Za-z ] 吃 'Introduction'），
    #   于是 start/end 全错位。小节标题按定义只能占一行。
    r"^[ \t]*(\d+(?:\.\d+)*\.?[ \t]+[A-Z][A-Za-z \t\-:'/]{2,60})$",  # 1. Introduction / 2.1 Related Work
    # ⚠ 2026-10-18 加第二条编号式：**字母前缀**的附录小节（A.1 / E.4.3 / D.2）。
    #
    # 病：原来只认 `\d+` 开头的编号，于是 `E.4.3 Target Function Examples`
    # 不切界 —— 而 `iter_by_heading` 的每一片一直延伸到**下一个标题或全文末尾**
    # （见下面 iter_by_heading 第 476 行附近），所以参考文献之后的**整篇附录**
    # 全部继承 `References` 这个名字。
    #
    # 代价不是「占地方」，是**整块对检索不可见**，两处同时发生：
    #   - `indexer/search.py::_reference_chunk_ids` 把这些块从融合排名里删掉；
    #   - `scripts/papers/backfill_embeddings.py::NON_SEMANTIC_SECTIONS` 让它们没有向量。
    # 实测（真库，158 篇对照臂通过的样本）：References 块 4770 个里 **143 个
    # （3.0%）** 其实是正文，受影响论文 9/158（5.7%）。
    #
    # 两个刻意的取舍，都是被自己的失败换来的：
    #
    # 1. **必须写 `(?-i:[A-Z])` 而不是 `[A-Z]`。** `SECTION_RE` 整体是
    #    `re.IGNORECASE`（本文件末尾），局部的 `[A-Z]` 一样大小写通吃 ——
    #    实测不写局部标志时 `a mathematical theory` / `a team of five instructors`
    #    全被当成小节标题，量出来的「省下 69.6% 参考文献」完全是坏仪器的读数。
    #    `(?-i:...)` 只在这一段关掉大小写敏感，不动其余部分。
    # 2. **只认带点号数字的字母前缀**（`A.1` / `E.4.3`），**不认**裸字母
    #    （`A Related Work`）。因为裸字母与文献条目的作者首字母在形状上不可分：
    #    `V Team, Wenyi Hong, ...` / `M Saiful Bari, ...` 会大量误判。
    #    宁可漏掉一部分真附录标题，也不要把文献条目切碎 —— 后者会把真参考文献
    #    从「可整段召回」变成「碎片」，得不偿失。这条取舍由判据钉住。
    r"^[ \t]*((?:\d+(?:\.\d+)*|(?-i:[A-Z])(?:\.\d+)+)\.?[ \t]+[A-Z][A-Za-z \t\-:'/]{2,60})$",
    r"^[ \t]*(Abstract|Introduction|Related Work|Background|Methodology|"
    r"Methods?|Approach|Experiments?|Evaluation|Experiment|Results?|Discussion|"
    r"Conclusion|Conclusions|References|Acknowledgements?|Appendix)[ \t]*$",
    # 中文：编号小节（1 引言 / 二、相关工作 / 3.1 数据集）
    #
    # ⚠ 2026-10-02 修一个**既有**误判：分隔符本来写成 `[、.． \t]?`（可选），
    #   正则引擎于是回溯 —— `\d+` 单独吃掉 '41'、可选分隔符不吃、
    #   `[^\n]{2,24}` 接着吃 '.2'，整行就被当成编号小节。
    #   实测真 PDF（paper.pdf）：切出 '41.2' / '50.8' / '53.6' / '341' /
    #   '48.1' / '137' 六个**纯数字**「小节」，5~53 字一个，
    #   而它们把真的 Method/Results 小节切碎了，摘要抽取也跟着错位。
    #   修法不是「要求必须有分隔符」—— 那会误伤 '1引言' 这种常见写法；
    #   而是要求**编号后面得有真正的标题文字**：至少一个非数字、
    #   非空白、非分隔符的字符。
    #     '1 引言' / '1引言' / '二、相关工作' / '3.1 数据集' → 后面有字，放行
    #     '41.2' / '137' / '1 0.82 0.71'                    → 后面只有数字与分隔符，挡掉
    r"^[ \t]*((?:[一二三四五六七八九十]+[、.．]|\d+(?:\.\d+)*[、.． \t]?)[ \t]*"
    r"[^\n\d\s.．、:：]{1,24})$",
    # 中文：具名小节
    r"^[ \t]*(摘要|引言|绪论|前言|相关工作|背景|方法|模型|实验|实验设置|"
    r"结果与分析|结果|讨论|结论|总结|致谢|参考文献|附录)[ \t：:]*[ \t]*$",
]

SECTION_RE = re.compile("|".join(SECTION_PATTERNS), re.MULTILINE | re.IGNORECASE)

# markdown 标题（DPR 导入的 .txt 走这条）。
# 与 `app/backend/library.py` 原来的 `_SEC_HEAD_RE` **逐字相同**，
# 换过来零行为变化，但「markdown 标题长什么样」从此只有一处定义。
MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}[ \t]*([^\n]*[^\n \t]|[ \t])[ \t]*$", re.M)

# 日期行要单独排掉 —— 编号式模式会吃进 '2026年' 这类行，
# 而年份/日期永远不是小节标题，放进去会让摘要抽取把小节边界定错。
#
# ⚠ 这里的**主防线其实已经不在正则上了**。编号式模式改成
#   「编号后面必须有非数字文字」之后，'2026年10月' / '2026' / 'Oct 2026'
#   压根不匹配模式了（见 SECTION_PATTERNS 第 3 条的注释）。
#   实测暴力扫了 2567 条日期写法，唯一还活着要靠本正则挡的是**裸年份**
#   `'1990年'`（'年' 是非数字，模式照样匹配）。
#   所以本正则不是冗余，但也只剩这一种形式需要它 —— 改之前先量一遍。
#
# 历史注释（已不成立）：原文写「靠『编号后必须有分隔符』来排除」，
# 那条路试过，会误伤 '1引言' 这种常见写法，已废弃。
_DATE_LINE_RE = re.compile(
    r"^\s*(?:"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"|\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
    r"|\d{4}\s*年|\d{1,2}\s*月|\d{4}\s*[-/]\s*\d{1,2}"
    # 裸年份：'2026' 会被中文编号式模式当成编号小节（实测切出过一个
    # 叫 '2026' 的小节），而年份永远不是小节标题。
    r"|\d{4}"
    r")"
    r"[\s\w年月日号第版.\-/:]*$", re.IGNORECASE)


def is_date_line(line: str) -> bool:
    """这一行是日期吗（而不是小节标题）。"""
    return bool(_DATE_LINE_RE.match((line or "").strip()))


#: 小节名的长度上限。200 不是拍的，是从真实库量出来的断崖：
#: 有词的名字按长度分档后，121~160 档里还站着真东西（'Appendix-Progressive 2: …'
#: 129 字符 54 块、'Supplementary Material for "…"' 133 字符 19 块），
#: 而 201~400 档（35 个名字 260 块）**全是正文句子**——
#: 'WHEN large-scale disasters strike, terrestrial communication
#:  infrastructure is often among the first…'（358 字符）；
#: 401+ 档（69 个名字 828 块）全是提示词与测试用例，最长 4326 字符
#: （'System Prompt: BDI-II Transcript Scorer…'）。
#: 断崖在 160~201 之间，取 200：留下 121~160 的真标题，砍掉全部正文/提示词。
SECTION_NAME_MAX_CHARS = 200

#: 作者行的形状：`Surname Initial` 后紧跟数字上标（`Lichao Ma 1,2, ∗`）。
#: 重复 ≥ 3 次 ⇒ 是署名行不是小节名。阈值 3 是**实测**出来的：
#: 2 会开始碰到真标题（`Xing Ma 5, Xiaoliang Fu 6, Zeyu Chen 2‡` 那种
#: 三人短名单是脏的，但两人名单与真标题无法区分），
#: 4 则漏掉大量六人以上的长名单。逐条名单见 `is_plausible_section_name` 的 docstring。
_AUTHOR_RE = re.compile(r"\b[A-Z][a-z]+ [A-Z][a-z]*\s*\d")

#: 上面那个形状重复几次算作者行。实测 3：见 docstring 里的「否决了三条」那张表。
AUTHOR_LIST_MAX_HITS = 3

#: 超参数表行：`(Fixed)` / `(default)` / `(True)` / `(False)`。
#: 2026-10-04 拿**带标注的真值集**（`tests/indexer/data/section_names_labeled.json`，
#: 107 条：真 32 / 脏 73 / 分不清 2）实测出来的：
#: 标注集零误杀，全库只挡 10 个 / 15 块，块数最高的是 `64 (default)`(4)。
#:
#: ⚠ **这是唯一通过双关的规则**（标注集零误杀 + 全库爆炸半径 ≤1500 块）。
#:   其余候选全被否 —— 不是因为会误杀（它们在标注集上也零误杀），
#:   而是因为全库爆炸半径太大：
#:     「数字开头且 ≤15 字」  → 1004 个 / **8560 块**
#:        挡掉的是 `1 Introduction`(1496) `2 Related Work`(433) `6 Conclusion`(347) …
#:     「数字开头且 ≤2 词」   → 924 个 / 7567 块，同样
#:   ⇒ **抽样只能界定样本内的精确率，界定不了总体。** 加规则前必须量全库。
#:   ⇒ 剩下的「整句残片」需要的是**另一种机制**（切块时要求匹配标题形状、
#:     或给一个置信度），不是继续在名字形状上加规则。
_HPARAM_ROW_RE = re.compile(r"\((Fixed|default|True|False)\)")

#: 整串就是一个时间量（`73.91 ms` / `12 min` / `0.8 sec` / `2S`）。
#: 2026-10-05 加。上面两条判据拦不住它们 ——
#: `ms` / `min` / `sec` / `s` **都是字母**（长度也远小于 200），
#: 于是「表格里的一行耗时」会直接变成小节名，界面上是一个写着
#: `73.91 ms` 的可点导航按钮。
#:
#: ⚠ 必须是 **fullmatch**、不能是 search：
#:   `Runtime 30 s` / `12 min of training` 含时间量但**不是**纯时间量，
#:   用 search 会把这类正文/表格片段一并误杀。
#:
#: 爆炸半径**全量**量过（真库 11115 个 distinct section，非抽样）：
#:   命中 77 种 / 327 块，其中**当前守卫放行**的 19 种 / 106 块
#:   （占全库块数 0.204%）。这 77 个名字逐条列出来人工看过，
#:   **零真标题**；带标注真值集（107 条）也零误杀。
_TIME_ONLY_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:ms|msec|milliseconds?|s|sec|secs|seconds?|"
    r"min|mins|minutes?|h|hr|hrs|hours?)\.?", re.IGNORECASE)

#: 小节名里出现**控制字符**（`\x00-\x1f`，不含 `\t\n\r`）就是抽取损坏。
#: 2026-10-05 加。真库实测 15 种小节名含控制字符，抽样看到的成片是
#: `\x00` `\x03` `\x06` `\x1c`-`\x1e` 这类 —— 它们不是正文，是 Jina 抽取
#: 时从 PDF 字形里读出来的私有区/控制区码位。
#:
#: ⚠ 前四条判据拦不住其中 3 种（`2\x03+Et` 有 2 个字母、
#:   `⌦\x00min Figure 3: …` 有 69 个字母），它们照样变成导航按钮。
#: ⚠ **零误杀**：没有真小节名会含控制字符。注意别把 `Σ`(U+2211)
#:   `≥`(U+2265) `ε`(U+03B5) 这类**排版符号**一起拦掉 ——
#:   它们在 `\u2000-\u2bff` / `\u0370-\u03ff`，不在 `[\x00-\x1f]` 里。
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def is_plausible_section_name(name: Optional[str]) -> bool:
    """这个 `chunks.section` 值**像个真的小节名**吗？

    ⚠ 2026-10-02 加。真实库 837 篇 / 51115 个小节名里的实测脏数据：

        '...'   182 块      '0,'    104 块     '2,'   77 块
        '100%'   37 块      '+'      29 块     '2 ='  13 块
        '∑'     202 块      '| {z }' 40 块     '1 −'  45 块

    成因在 `SECTION_PATTERNS[0]`：它的尾巴是
    `[A-Za-z \\t\\-:'/]{2,60}`，在 `re.IGNORECASE` 下 **`a`** 就满足
    「两个以上字符」，所以任何 `数字 + 空格 + 一个字母` 开头的行都算标题；
    第 3 条（中文编号式）的尾巴 `[^\\n\\d\\s.．、:：]{1,24}` 更宽 ——
    它排除数字/空白/少量标点，但 `%` `,` `=` `+` 全都算「标题文字」。

    两条判据，都按**可观察的形状**定，不做「像不像」的主观判断：
      ① 长度不超过 `SECTION_NAME_MAX_CHARS`（200，见上面的实测）
      ② 至少含**两个字母**（`str.isalpha()`：拉丁 / 希腊 / 汉字都算字母，
         数字、标点、百分号、运算符都不算）

      「两个」不是「一个」：只含单字母的仍然是图形残留，而真实库里就有
      '1.0x' 42 块 / '0.5M' 96 块 / '2ϵ' 35 块 / '1/√T' 24 块 /
      '1 −γ' 29 块 / '| {z }' 40 块 —— 全是坐标轴刻度与公式碎片。
      真小节名最短的也有两个字母（'引言' / '摘要' / '致谢' 都是 2 字）。
      判成「一个字母」的话这六类一条都拦不住（实测第一版就是这么漏的）。

    误杀实测：按块数排的 12 个最高频真标题（References 4044 块 /
    1 Introduction 1496 / （前言）916 / Abstract 806 …）
    **零误杀**；1597 个脏名（14.4% 的 distinct、5240 块 = 10.7%）被拦下。

    ## ③ 作者列表（2026-10-04 加）

    剩下过闸的 10063 个（90.5% distinct）里，**作者行**是形状最干净的一类脏：

        Lichao Ma 1,2, ∗, Yang Sun 3, ∗, Shuaitao Zhao 2,4, ∗, …
        Hangrui Xu 1,⋆ , Jiarui Wang 1,⋆ , Yang Yang 1,⋆, †, Chuanbo Zhu 1, …

    它们在「全文小节」导航里会**直接变成一个可点按钮**（0e23595 把小节变成
    导航项），按钮上写着七八个作者名 —— 用户完全无从理解那是什么。

    形状：`Surname Initial` 后紧跟数字上标，这个组合**重复 3 次以上**。
    真标题里几乎不会出现这种密集重复。

    **实测：10063 个过闸名字里挡下 80 个 / 88 块，逐条看过全名单，零真标题。**
    （是全名单不是抽样 —— 探针 `.cache/probe/mvs_probe_section_killlists.py`）

    ### ⚠ 同时实测并**否决**了三条更「有效」的规则，别再试

    它们能挡下更多，但**会杀真标题**，所以一条都没加：

    | 规则 | 挡下 | **误杀的真标题** |
    |---|---|---|
    | 结尾是逗号/冒号/连字符 | 105 个 | `1. Thickness:` / `2. Capability Boundaries:` / `3. Length Limit:` / `Conclusion:` / `Explanation:` / `Fluid Structure, Rigid Record:` |
    | 数字密度 ≥ 0.18 | 37 个 | `18.16 Research frontiers toward 2026` / `25.14 A 2026–2035 research agenda` / `6 Experiments 1 2 3 4 5 6 7 8 9 10` |
    | 词数上限 | （未采用） | `UC-PSRO: … Communication-Dropout Curriculum for Game-Play` 真标题就有 13 个词 |

    ⇒ 「结尾带冒号」和「数字多」**都不是**脏特征：真标题里非常常见。
    ⚠ 本轮差点被一个假结论骗过去：先只对着「我手挑的 20 条真标题」测，
      报出来是「零误杀」；**同一次运行的击杀名单里就躺着 `Conclusion:`** ——
      **「零误杀」是抽样结论，不是总体结论。**
    ⚠ 剩下的「整句残片」（`DISTRIBUTED multi-agent systems are increasingly
      de-ployed in…` 48 块，是过闸里最脏的一条）**本轮没动**：
      要判它得有一份带标注的真/假标题集，而真库里没有 ——
      在没有 ground truth 的情况下调阈值就是拍脑袋。
    """
    s = str(name or "").strip()
    if not s or len(s) > SECTION_NAME_MAX_CHARS:
        return False
    if sum(1 for ch in s if ch.isalpha()) < 2:
        return False
    if len(_AUTHOR_RE.findall(s)) >= AUTHOR_LIST_MAX_HITS:
        return False
    if _TIME_ONLY_RE.fullmatch(s):
        return False
    if _CONTROL_CHAR_RE.search(s):
        return False
    return not _HPARAM_ROW_RE.search(s)


def split_sections(text: str) -> List[Dict[str, Any]]:
    """粗切章节：返回 [{title, start, end, char_count}]。

    ⚠ `start` 在标题行**之后** —— 只含正文。
    `skills/paper_summarizer._extract_abstract` 依赖这个位置，
    所以要「含标题」的区间请用 `heading_spans()`，别改这里。
    """
    matches = list(SECTION_RE.finditer(text))
    sections = []
    for i, m in enumerate(matches):
        title = m.group(0).strip()
        # 裸年份行（'2026年'）会被编号式模式吃进来。放进去会让摘要抽取
        # 把日期当成小节边界，start/end 全错位。
        if is_date_line(title):
            continue
        start = m.end()
        # end 必须按**下一个有效小节**算，不能用 matches[i+1] ——
        # 被跳过的日期 match 仍占着索引。
        end = len(text)
        for nxt in matches[i + 1:]:
            if not is_date_line(nxt.group(0).strip()):
                end = nxt.start()
                break
        sections.append({
            "title": title,
            "start": start,
            "end": end,
            "char_count": end - start,
        })
    return sections


def looks_like_heading(line: str) -> bool:
    """这一行像不像一个章节标题。

    复用 SECTION_RE —— 不另造一套标题判定规则，
    免得「切分用的规则」和「这里用的规则」各走各的。
    """
    t = (line or "").strip()
    if not t or len(t) > 80:
        return False
    if is_date_line(t):
        return False
    return bool(SECTION_RE.match(t))


def _eol(text: str, pos: int) -> int:
    """`pos` 所在行的行尾偏移（不含换行符本身）。"""
    nl = text.find("\n", pos)
    return len(text) if nl < 0 else nl


def heading_spans(text: str) -> List[Tuple[int, int, str]]:
    """返回 [(start, end, title)]，**含标题行本身**，按 start 升序。

    两种来源都收：普通文本的小节标题（`SECTION_RE`）与 markdown 标题
    （`MARKDOWN_HEADING_RE`）。两个来源按构造就**互斥** —— 前者要求行首是
    `[ \\t]*` 后接数字/字母，后者要求行首是 `#`，同一行不可能同时满足，
    所以不需要去重。（早先这里写了个 `setdefault` 去重，看着像在防重叠，
    实测**永远不会触发**，只会让人误以为存在一种重叠情况。）

    与 `split_sections` 的区别只有两点，但都关键：
      1. `start` 在标题行**之前**（`##` 也含在内）
      2. `end` 是整行的行尾，不是标题文本的结尾
    """
    out: List[Tuple[int, int, str]] = []
    for m in SECTION_RE.finditer(text):
        title = m.group(0).strip()
        if is_date_line(title):
            continue
        out.append((m.start(), _eol(text, m.end()), title))
    for m in MARKDOWN_HEADING_RE.finditer(text):
        title = m.group(1).strip()
        if title and not is_date_line(title):
            out.append((m.start(), _eol(text, m.end()), title))
    out.sort()
    return out


def iter_by_heading(text: str) -> List[Tuple[str, int, int]]:
    """按小节切整篇，返回 [(section_name, start, end)]，**覆盖全文不漏不重**。

    两点要留意：

    1. 标题之前的前言（论文标题/作者/单位/日期/摘要）作为第一个元素，
       section_name 是 `PREAMBLE_NAME`。**丢掉它等于把标题和摘要从检索里
       删掉** —— 而摘要恰恰是科研用户最常被检索到的那一段。
    2. 返回的 start/end 首尾相接、不留缝也不重叠，调用方不用再补空隙
       （少一块就是静默丢内容，多一块就是重复计入）。

    ## ⚠⚠ 2026-10-05：这道闸必须挂在**这里**（主路径），不是只挂 `_guess_section`

    `is_plausible_section_name` 从 2026-10-02 起就在，但它只被
    `indexer/chunker.py:104` 的 `_guess_section` 调用，而 `_guess_section`
    是 `chunk_text`（**兜底路**）用的。本函数这条
    `chunk_by_section → iter_by_heading → heading_spans` 是**生产主路径**，
    此前**从不调它** ⇒ 表格残留（`27.78%`）、坐标刻度（`∑` / `| {z }`）、
    耗时数字（`73.91 ms`）、抽取损坏（含 `\\x00-\\x1f`）全都直接变成了小节名。

    实测代价（真库，`scripts/papers/rebuild_sections.py` 的 dry-run 就能复现）：

        正文块 51121 → 51121 · 小节名 11115 → 11115 · 闸判脏 1161 → 1161

    **逐个数字相同 ⇒ 重建是空操作**，脏名是当前代码自己产出的。

    挂上之后（120 篇样本模拟）：清掉 270 种脏标题（377 次出现），
    **零真标题被误杀**，块数 −4.30%。

    ⚠ 丢的是**切界**，不是内容：脏标题下面那段正文会并入**上一个**小节。
      这条是安全红线（`test_脏标题那段正文并入上一个真小节` +
      `test_丢标题后仍然覆盖全文不漏不重` 守着）——
      静默丢内容的话，检索不会报错，只是答不出来。
    """
    spans = heading_spans(text)
    # 先定出每片的起点：前言 + 各标题行
    marks: List[Tuple[str, int]] = []
    if spans and spans[0][0] > 0:
        marks.append((PREAMBLE_NAME, 0))
    prev_end = 0
    for s, e, title in spans:
        if e <= prev_end:      # 与前一个标题重叠/倒退 —— 同一行两个标题之类，跳过
            continue
        if not is_plausible_section_name(title):
            continue            # 脏标题不切界 ⇒ 这一段并入上一个 mark
        marks.append((title, s))
        prev_end = e
    if not marks:
        return [(PREAMBLE_NAME, 0, len(text))] if text.strip() else []
    out: List[Tuple[str, int, int]] = []
    for i, (name, s) in enumerate(marks):
        nxt = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        if nxt > s:            # 空片（两个标题挨在一起）没有内容价值，丢掉
            out.append((name, s, nxt))
    return out
