"""core.papertext — PDF 抽取件的**读时**清洗。

为什么存在（2026-10-06，786 篇真库实测）
----------------------------------------
`memory_store/papers/*.txt` 是 PDF→Markdown 转换器（Jina Reader 一类）的输出，
形态是「五行元信息头 + PDF 硬换行正文」：

    Title: iARCS: Iterative Agentic RL for Controllable 3D Scene Generation
    URL Source: https://arxiv.org/pdf/2608.06161v1
    Published Time: 2026-08-06T15:30:21Z
    Number of Pages: 15
    Markdown Content:
    Synthetic 3D scene generation is increasingly used as a
    data source for computer vision and embodied AI, but ex-
    isting generators often optimize perceptual realism with-

`app/backend/library.py::get_fulltext` 原来是 `Path(p).read_text()` **逐字返回**，
于是界面上「整篇」视图第一屏就是那五行水印，正文被切成 `ex-` / `isting`。
（`Markdown Content:` 这个分界线代码里早就认得 —— 但只用在 `_txt_is_stub()`
里数字符判断残骸，**从来没被用来切正文**。）

三条设计约束
------------
1. **不猜、不删**：没有 `Markdown Content:` 标记就**原样返回**并标
   `preamble_stripped=False`；正文一个标题都认不出就不切题录。
   清洗只许让东西**更好读**，不许让它**变少**。
2. **续行靠标点判，不靠行宽**。第一版用「本行宽度 ≈ 版心宽度」判续行，
   在真文件上立刻塌了，三处实测证据：
   · 同一篇里行宽**不是常数** —— `2608.06161v1` 摘要段 55 字符、
     正文段 106 字符，一个全局宽度必然一半判错；
   · 行宽是**钟形分布**（众数 59，两侧 53-62 平滑衰减），
     「≥ 众数-3」卡在分布边缘，一行差 1 个字符就换一种结论；
   · **拿「行宽直方图有没有峰」当「这篇是不是硬换行」的闸门也不成立**：
     全库 836 篇实测，markdown 形态 520 篇的峰占比中位 **0.041**、
     非 markdown 316 篇中位 **0.046** —— 两组**不可分**，拿它当闸门
     等于随机放行（实测按 0.15 卡 ⇒ 836 篇里 **778 篇直接不清洗**）。
   ⇒ 结论：**无条件合行**，只靠书写证据（上一行无句末标点 + 下一行小写开头）
     加四个护栏。实测两个异形文件（bioRxiv markdown / 带目录的 2305.16291v1）
     在无条件合行下**零损伤**（行数 1107→1107、目录条目逐条保留）。
3. **只做一次**：合行之后行长超过版心宽度，再跑一遍会把**相邻两段**并成一段。
   调用方必须在**唯一**的一处调用（`get_fulltext` 里 `_pick_section` 之后）。

形态很杂，不能一刀切（真库三种来源实测）
----------------------------------------
| 文件 | 形态 | 清洗后（实测） |
|---|---|---|
| `2608.06161v1` | 硬换行，1243 行只有 31 空行，**段落之间没有空行** | 段落接回、断词还原 |
| `2305.16291v1` | 开头是目录（`- 1 Introduction` / `2 Method`），3823 行 1614 空行 | 目录条目逐条保留（2209→2153 行） |
| `10.1101_...`（bioRxiv） | markdown：`#` 标题 + `> ` 引用块 + 空行分段 | **零损伤**（1107→1107 行） |
| `2607.29613v1` | 抓取残骸（1 行） | 原样（`_txt_is_stub` 在上游就挡住了） |
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "PREAMBLE_MARKER",
    "detect_wrap_width",
    "clean",
    "strip_preamble",
]

#: 转换器头部与正文的分界线。`_txt_is_stub()` 也认这一行 ——
#: 同一个事实被两处承认却只用在一处，是本模块存在的直接原因。
PREAMBLE_MARKER = "Markdown Content:"

#: **arXiv 竖排页边戳**。arXiv 每页 PDF 左边那行竖着的
#: `arXiv:2607.23792v2 [cs.NI] 31 Jul 2026`，抽取器把它当正文拉了出来。
#: 全库 **810 篇各 1 处**（2026-10-06 实测）。
#:
#: 它不是「脏一点」而已——它**卡在词中间**（真库 2607.23792v2 第 58 行）：
#:     …limited Vehicle-to-Vehicle (V2V) communi-arXiv:2607.23792v2 [cs.NI]
#:     31 Jul 2026 Fig. 1. Flowchart of the proposed GNN-based MARL…
#:     cation. Simulation results demonstrate…
#: 下一段开头是 `cation.`，所以「communication」被页戳劈成三段，
#: 后面还拖着一整条图题。⇒ 界面上是一句被页戳和图题打断的残句。
#:
#: 判据可以写死是因为它**不可能是正文**：arXiv 编号 + 学科分类码 + 日期
#: 这个组合在论文正文里不会出现。⚠ 学科分类允许连字符（`cs.AI` / `math.CO`）。
#: ⚠ 日期里的月份用英文三字母缩写，大小写敏感。
_ARXIV_STAMP = re.compile(
    r"arXiv:\d{4}\.\d{4,5}v\d+\s*\[[a-z-]+(?:\.[A-Z]{2})?\]\s*\d{1,2}\s+"
    r"[A-Z][a-z]{2}\s+\d{4}"
)


def strip_arxiv_stamp(raw: str) -> Tuple[str, int]:
    """剔除 arXiv 竖排页边戳。返回 `(文本, 剔掉了几处)`。

    ## 为什么要单独一条而不是并进 `strip_preamble`

    两者是**不同层**的污染：头部是**块首**的一整段，页边戳是**行中**的一个片段
    （常常还卡在词中间）。并进 `strip_preamble` 会让那个函数同时管两件事，
    而它的「没有标记就原样返回」契约对页戳并不成立。

    ## ⚠ 只删页戳，**不**试图修复它造成的断词

    实测 810 处里 41 处是卡在词中间的（`communi-` + 戳 + `cation.`）。
    把页戳删掉之后 `communi-` 与 `cation` 之间仍然隔着一条图题 ——
    **原装的损伤已经熔进单行了，逐行修复原理上看不见**（全库 90% 是这种形态）。
    真正的解法是从 PDF 重新抽取，见 `scripts/papers/reextract_pdfs.py`。
    ⇒ 这里只保证「不把页戳显示给用户」，不假装修好了它切断的词。
    """
    text = raw if isinstance(raw, str) else ""
    if "arXiv:" not in text:
        return text, 0
    out, n = _ARXIV_STAMP.subn("", text)
    return out, n

# ── 版心宽度探测（**只作诊断报告，不参与任何判定**）────────────────────
_WRAP_MIN = 30
_WRAP_MAX = 130
_WRAP_TOL = 4
_WRAP_MIN_LINES = 60


def strip_preamble(raw: str) -> Tuple[str, bool]:
    """剥掉转换器头部。返回 `(正文, 是否真的剥了)`。

    ⚠ 没有标记时**原样返回**、`False` —— 绝不按行首猜「这几行像元信息」。
    猜错的代价是吃掉真正文的第一段，而且界面上完全看不出来。
    """
    text = raw if isinstance(raw, str) else ""
    marker = re.search(r"(?m)^Markdown Content:[ \t]*\r?$", text)
    if marker is None:
        return text, False
    # 仅认转换器头部，不把正文或代码中引用的同名标记当分界线。
    header = text[:marker.start()]
    metadata = re.compile(r"^(?:Title|URL Source|Published Time|Number of Pages):")
    if any(line.strip() and not metadata.match(line.strip())
           for line in header.splitlines()):
        return text, False
    return text[marker.end():].lstrip("\r\n"), True


def detect_wrap_width(text: str) -> Optional[int]:
    """这份文本的**版心宽度**大约多少？返回 `None` = 测不出。

    ## ⚠ 它**不参与任何判定**，只是报告用的诊断值

    第一版拿它的结果当「这篇是不是硬换行」的闸门（占比 ≥0.15 才合行），
    全库实测**直接废掉**：836 篇里 **778 篇判否 ⇒ 778 篇不清洗**。
    根因是这条判据**不可分** —— markdown 形态 520 篇的峰占比中位 0.041，
    非 markdown 316 篇中位 0.046，两组重合（见模块 docstring 的实测表）。

    留着它的理由只有一个：它是**唯一能量化「这份抽取件的版心有多窄」**的数，
    排查「为什么这篇排版这么挤」时要看它。
    """
    if not text:
        return None
    widths = [len(line) for line in text.split("\n") if line.strip()]
    if len(widths) < _WRAP_MIN_LINES:
        return None
    hist = Counter(w for w in widths if _WRAP_MIN <= w <= _WRAP_MAX)
    if not hist:
        return None
    best_w: Optional[int] = None
    best_share = 0.0
    for w in hist:
        share = sum(hist.get(x, 0) for x in range(w - _WRAP_TOL, w + 1)) / len(widths)
        if share > best_share:
            best_w, best_share = w, share
    return best_w


# ── 块级判定 ──────────────────────────────────────────────────────────

#: 段末标点。行尾出现它们 ⇒ 这一行是句子/条目的**结尾**，不是续行。
#: ⚠ 刻意**不含** `,` —— 逗号后照样可能换行（"，并\n进一步提升"）。
_TERMINAL = ".!?:;。！？；:"

_MD_HEADING = re.compile(r"^#{1,6}\s+\S")
# 编号小节。要求编号 ≤2 位（`2023 arXiv...` 不能算标题）、行不太长。
_NUM_HEADING = re.compile(r"^\d{1,2}(?:\.\d{1,2})*\.?\s+[A-Z]")
# 参考文献条目起点。不认它，一份 94 条的 References 会被并成一整段。
_REF_START = re.compile(r"^\[\d+\]\s")
# 列表 / 引用 / 表格行。真库 2305.16291v1 开头 20 多行是目录
# （`- 1 Introduction` / `2 Method`），无条件合行会把它们并成一坨。
_LIST_LINE = re.compile(r"^\s*(?:[-*+•]\s+|\d+[.)]\s+|>\s+)")
# 键值行（`title: "x"` / `score: 8.0`）。不挡的话两行会被接成一行。
# ⚠ 键名必须是**单个 token**：第一版写成 `[\w .\-]{0,30}`（允许空格和点），
#   于是参考文献里的 `Burch. Holodeck 2.0: 3d world gen-` 被判成键值行 ⇒
#   整条文献被劈成两段（实测真库第 877 行）。
_KV_LINE = re.compile(r"^[A-Za-z_][\w\-]{0,30}:\s")
# ⚠ 必须要求编号后**还有实质内容**：真库里
#   `…datasets are provided in\nTable 3.` 的 `Table 3.` 是句尾碎片，
#   按 `^Table \d+\.` 判会把上一段从中间劈开（2608.06161v1 第 566 行）。
_CAPTION = re.compile(r"^(?:Figure|Fig\.?|Table)\s+\d+\.\s+\S{12,}")
# ⚠ **裸页码行**。PDF 抽取器会在正文中间插一行孤零零的页码（`3` / `4`），
#   它的上一行往往以连字符结尾（`…emerging capabil-` / `…restrictive con-`）。
#   接上去就是 `capabil-3` —— 凭空造词。
#   ⚠ 只认**纯数字**（≤4 位）；`8B` / `7B` 这类带字母的**必须放行**
#   （真库 `Qwen3-` + `8B`），否则模型名会被接成 `Qwen38B`。
#
#   ⚠⚠ **这条其实是冗余的，正控变异台实测过**：`_is_dataish` 的
#   「字母占比 < 40%」已经把**每一个**纯页码拦下了（`3`/`4`/`12`/`1234`
#   的字母占比都是 0%）。留着它不是因为它有效，而是因为「句中页码接成假词」
#   是**实测到 38 处**的失败形态，不该让它的正确性依赖一个字母占比阈值
#   ——哪天有人把 0.4 调到 0.3（`8B` 之外更多形态会漏进来），
#   至少这条显式护栏还在。⚠ 改这段前先看
#   `.cache/mut_batch2.sh` 的 M3：它必须**连 `_is_dataish` 一起撤**才算有效变异。
_BARE_PAGE_NO = re.compile(r"^\d{1,4}$")
# 编号式参考文献条目（`11. Dingjie, S., Chen, S., …`）。⚠ 只在 `_is_heading`
# 里用来**否决**「这是章节标题」，不参与任何合并判定。见该函数处的实测数据。
_BIB_ENTRY = re.compile(r"^\d{1,3}\.?\s+[A-Z][A-Za-z\-’']+,\s*[A-Z]\.")

_HEADING_WORDS = frozenset("""
abstract introduction background related relatedwork relatedworks method methods
methodology approach model experiments experiment experimentalsetup results
result discussion analysis ablation ablations limitations conclusion conclusions
futurework references bibliography appendix appendices acknowledgments
acknowledgements funding ethics conflictofinterest reproducibility
broaderimpact
""".split())

_REFERENCES_WORDS = frozenset({"references", "bibliography"})


def _is_heading(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 120:
        return False
    # ⚠⚠ 编号式**参考文献条目**不是标题。`_NUM_HEADING`（`^\d{1,2}(\.\d{1,2})*\.?\s+[A-Z]`）
    #   会把 `11. Dingjie, S., Chen, S., …: Milebench: Bench-` 判成「第 11 节」——
    #   后果不是多一个标题，而是 `flush()` 把 `buf` 清空，于是这条文献的
    #   **续行成了孤儿**：`marking mllms in long context…` 被劈成独立一段。
    #   真库实测 331 行 / 34 篇（`.cache/measure_bib_as_heading.py`）。
    #
    #   判据**锚在行首**而不是整行：整行数逗号会被正文带偏
    #   （`4.1. Datasets and Implementation Details Datasets. We evaluate LaViD on
    #    ScanNet, Cityscapes, …` 逗号 ≥3，但它是真的 4.1 节标题），
    #   行首的「编号 + 姓 + 逗号缩写」才是作者列表独有形态。
    #   ⚠ 真标题一个都没有逗号缩写（`2.1.1 Environment and Resource Dynamics 127`），
    #   所以这条不会误伤 8,152 个真标题。
    if _NUM_HEADING.match(s) and _BIB_ENTRY.match(s):
        return False
    if _MD_HEADING.match(s) or _NUM_HEADING.match(s):
        return True
    bare = re.sub(r"^[\d.]+\s*", "", s).rstrip(":").strip()
    return bare.lower().replace(" ", "") in _HEADING_WORDS


def _is_block_start(line: str) -> bool:
    s = line.strip()
    return bool(_REF_START.match(s) or _CAPTION.match(s))


def _is_refs_heading(line: str) -> bool:
    s = line.strip()
    bare = re.sub(r"^[\d.]+\s*", "", s).rstrip(":").strip()
    return bare.lower().replace(" ", "") in _REFERENCES_WORDS


_NUM_TOKEN = re.compile(r"\d+(?:\.\d+)?%?")
#: 行内引用 `[5, 10, 19, 33, 35]` —— 必须先摘掉再判「像不像数据行」。
#: ⚠ 第一版直接数行里的数字，于是这句**普通正文**被判成表格行
#:   （实测真库 2608.06161v1 第 39-40 行）：
#:     scale and diverse training data are essential but expensive
#:     to collect and annotate in the real world [5, 10, 19, 33, 35].
#:   5 个数字 ≥ 3 ⇒ 不合并 ⇒ 界面上这句话被劈成两段。
_BRACKET = re.compile(r"\[[^\]]*\]|\([^)]*\d[^)]*\)")


def _is_dataish(line: str) -> bool:
    """这一行像表格数据吗？像的话**不许**与下一行合并。

    ⚠ 两条都必须有：摘掉引用 + 只对**短行**用「≥3 个数字」。
    表格行都很短（`42.00%` / `0.738` / `Colobj ↓Colscene ↓Rout ↓`），
    而带 5 个引用编号的正文句子可以很长 —— 只看数字个数会误杀它。
    """
    s = line.strip()
    if not s:
        return True
    bare = _BRACKET.sub(" ", s)
    if len(s) <= 80 and len(_NUM_TOKEN.findall(bare)) >= 3:
        return True
    return sum(1 for c in bare if c.isalpha()) / max(len(bare), 1) < 0.4


def _indent_of(raw: str) -> int:
    return len(raw) - len(raw.lstrip())


# ── 断词还原 ──────────────────────────────────────────────────────────

#: 合法的「连字符复合词后 half」。
#:
#: 判据是**语义**而不是长度：断词产生的后半截**不是词**
#: （`isting` / `sibility` / `tively`），复合词的后半截**是词**
#: （`multi-agent` / `fine-tuning` / `state-of-the-art`）。
#:
#: ## 这张表是**量出来的**，不是凭感觉写的（2026-10-06 真库 836 篇）
#:
#: 全库共 **9,779 处**断词位点。把「拼起来是词表里的整词」当真值，
#: 逐词量出来的错接率（把星号当整词的判据，会被两边同时错判）：
#:
#: | 词表 | 词数 | 错接成假词的位点 |
#: |---|---|---|
#: | 第一版（凭常见复合词写的） | 96 | **972（9.9%）** |
#: | 现在（加上从真库残差里逐个判过的） | 183 | **593（6.1%）** |
#:
#: 第一版在真文件上当场就撞上了：`natural-` + `language` → `naturallanguage`
#: （本篇 3 处）、`long-` + `horizon` → `longhorizon`（22 处）、
#: `high-` + `level` → `highlevel`（7 处）。它们全是**复合词**，
#: 只是当时不在表里。
#:
#: ⚠ 剩下 6.1% 是**有歧义**的那批，逐个判过：
#:   `trained`（`pre-trained` 的真身是 `pretrained`，去掉才对）、
#:   `performing`（`outperforming`）、`normalized`（`unnormalized`）、
#:   `press`（`impress`）、`defined`（`predefined`）……
#:   它们各自只占 1-5 处，判错的收益低于判对的，所以一律**不收**。
#:
#: ⚠ 手抄这张表会漏（本次就漏了 11 个：`language` / `weight` / `vertex` …
#:   `naturallanguage` 于是还在页面上）。补词表请用脚本回写，不要手打。
#:
#: ## 已按实测**剔除**的（会把整词接坏）
#: out→with-out   on→on-line    off→off-set   over→more-over
#: in→in-put       up→up-date    end→back-end  low→fol-low
#: self→it-self    stream→down-stream          rate→gene-rate
#: gate→navigate   update→up-date              one/two→some-one
#:
#: ## 已按实测**明确不收**的（去掉连字符才是对的）
#: trained→`pre-trained` 的真身是 `pretrained`；performing→`outperforming`；
#: normalized→`unnormalized`；structured→`unstructured`；defined→`predefined`。
_COMPOUND_TAIL = frozenset("""
action agent agents agnostic allocation and architecture associated attention
augmented aware based batch bound centric change channel class classes
composite condition conditioned conditions configured consistency consistent
constrained contrastive correction cross data dataset datasets dependent
designed differential dimensional discriminative distillation distribution
divergence diversity domain driven dropout efficient embodiment enabled
entropy evaluation execution exploitation exploration fidelity fold free
frequency ful function functions gated general generated generation generative
gradient grained guided horizon human hybrid image important improvement
information inspired intensive invariant iterative knowledge language large
latent layer layers learning length less level like linear local loop loss
losses making matching max memory metric metrics mix model models moment multi
negative noise norm objective objectives of only open oriented parameter
parameters partition perspective phase player policy pool preserving
probability problem problems prone propagation purpose quality ratio
reconstruction recurrent refinement regularization regularized reinforcement
related relative relevant representation residual resolution response reward
rewards scale scheduled scheduling scoring scratch section sensitive shaped
shift shot shots side signal space specific speed speedup stage stages state
step steps stochastic student supervised task tasks teacher term text through
time to token tokens tolerance tolerant tracking trade training trajectory
transfer tuning unified uniform unsupervised validation value variance varying
vector verified vertex video view views way weak weight wide wise world zero
""".split())

_FIRST_WORD = re.compile(r"^([A-Za-z]+)")

# ── 字面星号 ──────────────────────────────────────────────────────────

#: 脚注标记：星号紧跟在词/数字后、且**这一行到此为止**。
#: ⚠ 必须带行尾锚点。第一版写成「后面是空白或行尾」，于是
#:   `This is *real italic* text.` 里那个**闭合星**也被当成脚注星转义了
#:   （它的前一个字符是字母 `c`、后面是空格）——
#:   判据当场抓住：`'*real italic*' not in body`。
#:   两者唯一的区别就是闭合星后面**同一行还有内容**，而脚注星在行尾。
_FOOTNOTE_STAR = re.compile(r"(?<=[\w)\]])\*(?=[ \t]*$)", re.M)
#: 一段**连续**星号（`***` 算一段）。按段处理而不是按字符，
#:   否则 `**bold**` 的第二个星号会被单独判成字面量。
_STAR_RUN = re.compile(r"\*{1,}")


def _star_runs(block: str) -> List[Tuple[int, int]]:
    """列出块内每一段**连续星号**的 `(start, end)`。`***` 算一段，不是三段。"""
    runs = []
    for match in _STAR_RUN.finditer(block):
        start = match.start()
        cursor = start
        while cursor and block[cursor - 1] == "\\":
            cursor -= 1
        if (start - cursor) % 2 == 0:
            runs.append((start, match.end()))
    return runs


def _is_spaceish(ch: str) -> bool:
    return ch == "" or ch.isspace()


def _escape_literal_stars(block: str) -> str:
    """把「字面星号」转义成 `\\*`，让 markdown 渲染器不要把它当斜体定界符。

    ## 为什么必须做（2026-10-06，用户截图当场抓到）

    抽取件里的星号**不是**斜体标记，是 PDF 的脚注星与公式里的乘号：

        Saugat Adhikari1*        Ashok Prasad Neupane1*      *Equal contribution
        reward = … + (alignment * 2.0) …            3D-FRONT* denotes …

    而前端的 `md()` 是一条朴素替换（`chat.js`：星号 + 内容 + 星号 → `<em>`），
    **成对**替换。于是：全篇 11 个字面星号里两两配对、剩最后一个把**从它到全文末尾**
    全部吞进 `<em>` ⇒ 用户看到的是**整篇斜体**，连标题 `Abstract` / `1. Introduction`
    都是斜的。

    ⚠ 第一版没做这件事时**看不出问题**：作者两行相邻，两个星号刚好配对、提前闭合。
    清洗把作者拆成独立段落后配对错位，整篇斜体才暴露 ——
    **它是被我的改动放大的，不是被我的改动引入的**（`Markdown Content:` 之前那段
    抽取件同样有这个星，只是配对恰好落在图题上，看起来像图题本来就该斜体）。

    ## 判据：**逐段配对**，不看块内星号总数

    markdown 强调的定界符有固定形态，靠**前后字符**就能认出它是开还是闭：

    | 形态 | 前面 | 后面 | 角色 |
    |---|---|---|---|
    | `*emph*` 的开 | 行首或空白 | 非空白 | 开定界符 |
    | `*emph*` 的闭 | 非空白 | 空白或行尾 | 闭定界符 |
    | `3D-FRONT*` | 非空白 | 空白 | **闭定界符的形状，却没有对应的开** |
    | `alignment * 2.0` | 空白 | 非空白 | **开的形状，但块内再无闭** |

    ⇒ 从左到右扫每段星号：能配上对的算**真强调**（不动）；配不上的
    （闭在前却没有开、开在后却没有闭）一律 `\\*`。

    ### 为什么废掉「块内奇偶」判据（2026-10-06 实测踩到）

    奇偶判据假设「一个块里的星号要么全配对、要么全不配对」，
    这在**合行**改变块边界时立刻失效：本文的
    `3D-FRONT* denotes … 3D-FRONT* indicate` 原本被断词段落隔成两块、
    每块各 1 个（奇数）⇒ 都被转义；一旦两处并进**同一个块**就是 2 个（偶数）
    ⇒ 不转义 ⇒ 前端把它们配成一对 `<em>` 横跨整段，
    **用户报的「整篇斜体」原样回来**。
    逐段配对与块边界无关，所以这个交互从根上不存在。

    ⚠ `**bold**` / `***x***` 走**连续段**判定（≥2 个星号且首尾贴合强调形态），
      避免把 `**` 的第二个星号当字面量单独转义。
    """
    if "*" not in block:
        return block
    runs = _star_runs(block)
    if not runs:
        return block

    roles: List[str] = []           # 每段：open / close / literal
    for idx, (s, e) in enumerate(runs):
        before = block[s - 1] if s > 0 else ""
        after = block[e] if e < len(block) else ""
        width = e - s
        b_space = _is_spaceish(before)
        a_space = _is_spaceish(after)
        if width >= 2:
            # `**bold**`：开定界符「前贴空白 / 后不贴空白」，闭定界符反之。
            # ⚠⚠ 这里**不能**加 `and nxt is not None` 之类的邻接条件。
            #   第一版加了，理由是「闭定界符后面还得有东西」——
            #   于是 `| **Value** |` 这种**一对粗体的闭合 `**` 后面什么都没有**
            #   掉进 else 被判成字面量，`**Value**` 被转义成 `\*\*Value\*\*`
            #   （实测 markdown 表头行就是这样坏的）。
            #   判据只需「前贴不贴、后贴不贴」，**与邻接无关**。
            if not b_space and a_space:
                roles.append("close")
            elif b_space and not a_space:
                roles.append("open")
            else:
                roles.append("literal")
        else:
            if not b_space and a_space:
                roles.append("close")
            elif b_space and not a_space:
                roles.append("open")
            else:
                roles.append("literal")

    # 配对：close 只有在「前面确实开着」时才算强调，否则是字面量。
    # ⚠ 形态上就说不通（前后都贴空白、或前后都不贴）的段**一开始就是字面量**，
    #   必须在循环里带上 —— 漏了这一步，`alignment * 2.0` 的乘号会静默不转义
    #   （`literal` 保持初始 False，判据 `test_公式里的乘号被转义` 当场抓住）。
    literal = [r == "literal" for r in roles]
    is_open = False
    for i, role in enumerate(roles):
        if role == "open":
            if is_open:               # 连着两个开 ⇒ 前一个没有闭
                literal[i - 1] = True
            is_open = True
        elif role == "close":
            if is_open:
                is_open = False
            else:
                literal[i] = True     # 闭在前，开还没来 ⇒ 字面脚注星
    if is_open:                       # 收尾还开着 ⇒ 那个开定界符是字面量
        for i in range(len(runs) - 1, -1, -1):
            if roles[i] == "open":
                literal[i] = True
                break

    if not any(literal):
        return block
    out: List[str] = []
    cur = 0
    for (s, e), lit in zip(runs, literal):
        if not lit:
            continue
        out.append(block[cur:s])
        # ⚠ 必须 `\\*` 成对输出。第一版只 append 反斜杠（`"\\" * (e - s)`），
        #   星号被**丢掉** ⇒ 题录变成 `Saugat Adhikari1\` ——
        #   判据「题录一个字都不许丢」当场抓住。
        out.append("\\*" * (e - s))
        cur = e
    out.append(block[cur:])
    return "".join(out)


def _dehyphenate(left: str, right: str) -> Tuple[str, bool]:
    """`left` 以 `-` 结尾、`right` 是下一行。返回 `(接好的片段, 是否保留连字符)`。

    ⚠ 调用方负责前置条件：`left` 行尾是 `-`、`right` 行首是**小写字母**。
    """
    m = _FIRST_WORD.match(right)
    word = (m.group(1) if m else "").lower()
    if not word or word in _COMPOUND_TAIL:
        return left + right, True      # multi-\nagent → multi-agent
    return left[:-1] + right, False    # ex-\nisting → existing


# ── 主流程 ────────────────────────────────────────────────────────────


def _unwrap(lines: List[str], stats: Dict[str, int]) -> List[str]:
    """把硬换行接回段落。返回块列表（空串表示块间空行）。

    ## 续行判据（`_is_continuation` 那一组条件，逐条都有真文件证据）

    合并当且仅当：**上一行不以句末标点结尾** 且 **下一行以小写字母开头**。
    这两条同时挡住了真库里四类误判：

    | 误判 | 现场 | 被哪一条挡住 |
    |---|---|---|
    | 标题被并进正文 | `1. Introduction` + `Synthetic 3D…` | 下一行大写开头 |
    | 题录被并成一团 | `…Lalitpur, Nepal` + `2NAAMII, Kathmandu` | 下一行数字开头 |
    | 句尾碎片被当表题 | `…are provided in` + `Table 3.` | 下一行大写开头 |
    | 表格被并成一行 | `Physical Plausibility` + `Functional Utility` | 下一行大写开头 |

    另有四个独立护栏（每一个都有一处真文件证据，不是预防性编程）：
    · **列表 / 引用 / 表格行**（`- ` / `1. ` / `> `）—— 真库 2305.16291v1
      开头就是 20 多行目录，无条件合行会把目录并成一坨。
    · **键值行**（`title: "x"`）—— 不挡的话 `title:` + `score: 8.0` 会被接成一行。
    · **缩进** = 预格式化（代码块 / 公式）。真库里代码行带前导空格
      （`        return reward`），去掉缩进就再也认不出来。
    · **数据行**（≥3 个数字 / 字母占比 <40%）不与下一行合并。
    · **参考文献区不做断词还原** —— `Chris Callison-` + `Burch.` 是**复姓**
      （真库第 876-877 行），还原成 `CallisonBurch` 比留着连字符糟得多。
    """
    out: List[str] = []
    buf: Optional[str] = None
    last: Optional[str] = None   # 刚并进来的**那一行原文**
    last_raw = ""                # 上一行的**原始文本**（判缩进要看它）
    last_indented = False        # 上一行是预格式化（代码/公式）吗
    in_refs = False

    def flush() -> None:
        nonlocal buf, last
        if buf and buf.strip():
            out.append(buf.strip())
        buf, last = None, None

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            flush()
            out.append("")
            continue
        # 标题**必须**自成一块：放进 buf 的话，下一行会被合进标题，
        # 正文第一句就此消失。
        if _is_heading(line):
            flush()
            out.append(line.strip())
            in_refs = _is_refs_heading(line)
            last_raw, last_indented = raw, False
            continue
        # 列表 / 引用 / 键值行 = 另起一块（真库 2305.16291v1 开头 20 多行
        # 是目录，无条件合行会把它们并成一坨）。⚠ 但它们的**续行**仍可并进来
        #   ——只挡「并到它前面」，不挡「并到它后面」，否则 markdown 软换行的
        #   列表项会被拆成两段。
        # ⚠⚠ 键值守卫在「上一行以 `-` 结尾」时必须**让路**（2026-10-06
        #   用户第二次截图：…two-stage strat- / egy: universal-reward…）。
        #   真库里形如 `key: value` 的行有 **3,812 行**，绝大多数是**记号行**
        #   （`Policy: π_θ, dataset: D, SkillBank {G, {Sc`），它们必须各自成块，
        #   合并会把公式搞乱 —— 所以守卫不能删。
        #   但它同时误伤了 **116 处断词位点**：`strat-` + `egy:`、
        #   `iworld-` + `bench: A benchmark for…`。这两类行**在文本上不可区分**
        #   （试过「按值的词数分」：最多保住真 KV 39% / 修好误伤 91%，不可分）。
        #   ⇒ 唯一可靠的信号在**上一行**：上一行以 `-` 结尾 ⇒ 本行开头是上一个词
        #   的**后半截**，它不可能是一个完整的键名。
        kv_like = (not in_refs) and bool(_KV_LINE.match(line.strip()))
        if (kv_like and last is not None and last.rstrip().endswith("-")
                and line[:1].islower()):
            kv_like = False
        if (_is_block_start(line) or _LIST_LINE.match(raw) or kv_like):
            flush()
            buf, last, last_raw = line.strip(), line, raw
            last_indented = _indent_of(raw) > 0
            continue
        if buf is None:
            buf, last, last_raw = line.strip(), line, raw
            last_indented = _indent_of(raw) > 0
            continue

        prev = last if last is not None else buf
        nxt = line.strip()
        indented = _indent_of(raw) > 0

        # ⓪ 预格式化块：连续缩进行属于同一段代码/公式，用 `\n` 原样接，
        #    **不能**用空格接（会把代码压成一行），也不能各自成段
        #    （`return reward` / `if x < 0:` / `return 0` 变成三段）。
        if indented and last_indented:
            buf = buf + "\n" + nxt
            last, last_raw, last_indented = line, raw, True
            stats["joined"] = stats.get("joined", 0) + 1
            continue
        # ① 断词还原。⚠ 参考文献区**也**做，但只在这一种情形下：
        #    下一行以**小写**开头 ⇒ 是断词（`gen-` + `eration`）。
        #    下一行以大写开头（`Callison-` + `Burch.`）⇒ 是复姓，连字符留着。
        #    「参考文献一律不还原」会把 94 条里的 `gen-eration` 全留在界面上；
        #    「一律还原」会把复姓接成 `CallisonBurch` —— 真库第 876-877 行
        #    就是这个case。大小写是这里唯一可靠的信号。
        if (not indented
                and prev.rstrip().endswith("-")
                and nxt[:1].islower()):
            tail = prev.strip()
            if buf.endswith(tail):
                head = buf[:-len(tail)] if tail else buf
                joined, kept = _dehyphenate(tail, nxt)
                buf = (head + joined) if head else joined
                last, last_raw, last_indented = line, raw, False
                stats["dehyphenated"] = stats.get("dehyphenated", 0) + 1
                stats["hyphens_kept" if kept else "hyphens_joined"] = (
                    stats.get("hyphens_kept" if kept else "hyphens_joined", 0) + 1)
                continue
        # ①b 行尾**悬空连字符** + 下一行**大写/数字开头** ⇒ 合并，**保留连字符**。
        #
        #   为什么要有这条：①和③都要求「下一行小写开头」，而真库里最典型的
        #   断词位点恰恰是**大写**的——`3D-`+`FRONT`、`Qwen3-`+`8B`、
        #   `ALF-`+`World`、`Lo-`+`RAs`。双规则同时落空 ⇒ 掉进最后的兜底分支
        #   「句子结束，另起一块」⇒ **在句子中间插一个空行**。
        #   实测真库 **929 处 / 233 篇**（28% 的论文）长这样，而界面上
        #   一个半截词独占一段。这是本轮清洗器自己造的缺陷。
        #
        #   为什么**保留**连字符而不是走 `_dehyphenate` 去词表查：
        #   两边的错误代价**不对称**。全库量过（`.cache/measure_upper_hyphen.py`）：
        #   「行尾连字符 + 大写续行」共 535 处，尾部形态分四类，
        #   但**该留还是该去在文本上不可分**——
        #     保留才对的：`3D-FRONT`（去掉成 `3DFRONT`）、`Qwen3-8B`（`Qwen38B`）、
        #                日期 `2025-02-`+`07.`、复姓 `Callison-`+`Burch.`
        #     去掉才对的：`ALF-`+`World`（真名 ALFWorld）、`Chat-`+`Dev:`（ChatDev）
        #   两者长得一样 ⇒ 保留错了只是**不够规范**，去掉错了是**造出假词**。
        #   既然本条的目标是「消灭句中空行」，连字符一律留。
        #
        #   ⚠ 三个必须让路的（都在**这一行之前**就已 `continue`，这里只是显式写明）：
        #     标题 / 引用 / 列表 / 键值行 —— `_is_heading` / `_is_block_start`
        #       / `_LIST_LINE` / `kv_like` 先行拦截。实测真库
        #       `2607.24610v1` 有 `…Solving Across Re-` + `# lated Zero -Sum Games`，
        #       合上去会把一个标题吞进上一段。
        #     裸页码 —— `_BARE_PAGE_NO`（`capabil-`+`3` ⇒ `capabil-3` 是假词）。
        #     数据行 —— `_is_dataish`。
        #
        #   ⚠ 首字符判据必须**同时**放行「数字 + 字母」：`Qwen3-` + `8B`、
        #   `Qwen 2.5-VL-` + `7B` 的续行以数字开头，而 `nxt[:1].isupper()`
        #   对数字返回 False —— 第一版就是在这里把自己挡在门外，
        #   实测真库 87 处。`_BARE_PAGE_NO` 先把纯页码（`3` / `4`）摘掉，
        #   剩下的数字开头才是真续行。
        if (not indented
                and prev.rstrip().endswith("-")
                and (nxt[:1].isupper()
                     or (nxt[:1].isdigit() and not _BARE_PAGE_NO.match(nxt)))
                and not _is_dataish(nxt)):
            buf = buf + nxt
            last, last_raw, last_indented = line, raw, False
            stats["joined"] = stats.get("joined", 0) + 1
            stats["dash_upper"] = stats.get("dash_upper", 0) + 1
            continue
        # ② 参考文献区：条目续行的首字母**常是大写**（作者姓 / 标题词），
        #    所以「下一行小写开头」在这里会把 94 条文献全部拆成碎片
        #    （实测真库第 876-878 行）。这一区改用可靠得多的判据：
        #    **不以 `[N]` 开头就是上一条的续行**。
        if in_refs and not _REF_START.match(nxt):
            sep = "" if prev.rstrip().endswith("-") else " "
            buf = buf + sep + nxt
            last, last_raw, last_indented = line, raw, False
            stats["joined"] = stats.get("joined", 0) + 1
            continue
        # ③ 无标点续行：**无条件**做（宽度不参与判定，见模块 docstring）
        if (not indented
                and not _is_dataish(prev) and not _is_dataish(nxt)
                and prev[-1] not in _TERMINAL
                and nxt[:1].islower()):
            buf = buf + " " + nxt
            last, last_raw, last_indented = line, raw, False
            stats["joined"] = stats.get("joined", 0) + 1
            continue
        # ③ 句子/条目结束：另起一块
        flush()
        buf, last, last_raw = nxt, line, raw
        last_indented = indented
    flush()
    return out


#: 表格哨兵占位符。表格**不能**过 `_unwrap` —— 它是为硬换行散文设计的，
#: 看到「上一行不以句末标点结尾 + 下一行大写开头」就另起一块，
#: 于是 markdown 表格的每一行都成了一段（行间全插空行），
#: 表格散架（实测 pandoc 转出的参数表就是这样坏的）。
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_SEP_ROW = re.compile(r"^\s*\|[\s:|+-]+\|\s*$")
_TABLE_SENTINEL = "\x00TBL%d\x00"


def _mask_tables(lines: List[str]) -> Tuple[List[str], List[str]]:
    """把连续的 markdown 表格**整块**摘出来，返回 `(剩下的行, 表格块)`。

    ⚠ 判据要认「分隔行」而不是「每行都有 `|`」：真库里
    `Policy: π_θ, dataset: D, SkillBank {G, …` 这种**数据行**也满屏是竖线，
    只看 `|` 会把它们当表格，保护的对象立刻错位。
    """
    out: List[str] = []
    tables: List[str] = []
    i = 0
    while i < len(lines):
        if (_TABLE_ROW.match(lines[i]) and i + 1 < len(lines)
                and _SEP_ROW.match(lines[i + 1])
                and i + 2 < len(lines) and _TABLE_ROW.match(lines[i + 2])):
            j = i
            while j < len(lines) and _TABLE_ROW.match(lines[j]):
                j += 1
            tables.append("\n".join(lines[i:j]))
            out.append(_TABLE_SENTINEL % (len(tables) - 1))
            i = j
        else:
            out.append(lines[i])
            i += 1
    return out, tables


def _unmask_tables(blocks: List[str], tables: List[str]) -> List[str]:
    out: List[str] = []
    for b in blocks:
        m = re.fullmatch(r"\x00TBL(\d+)\x00", b.strip())
        if m:
            out.append(tables[int(m.group(1))])
        else:
            out.append(b)
    return out


def clean(raw: str) -> Dict[str, Any]:
    """清洗一份抽取件。返回

        {
          "body":         正文（段落已接回、断词已还原、水印已剥）
          "front_matter": 题录（正文第一个标题之前的那些块），**没丢**
          "preamble_stripped": bool  —— 真的剥掉水印了吗
          "wrap_width":   int | None —— 版心宽度（**仅诊断**，不参与判定）
          "stats":        {"joined": n, "dehyphenated": n,
                           "hyphens_joined": n, "hyphens_kept": n}
        }

    ## ⚠ 只许调一次

    合行之后行长超过版心宽度，再跑一遍会把**相邻两段**并成一段
    （第二遍看到的每一行都「不以句末标点结尾」，于是处处可接）。
    调用点只有一处：`app/backend/library.py::get_fulltext`，
    且必须在 `_pick_section()` **之后** —— 因为那条路会改用
    `chunks.section` 去挑块，先清洗等于白清洗。
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    elif not isinstance(raw, str):
        # ⚠ 不 `str(raw)`：传进来一个 list/dict 时那会变成 `"['a', 'b']"`
        #   这样的 Python repr，然后**当成论文正文显示在界面上**。
        #   类型不对就说类型不对，返回空串。
        raw = ""
    text, stripped = strip_preamble(raw)
    # ⚠ 页戳必须在 `_unwrap` **之前**剔除。它常常**独占一行**
    #   （769/810 处），留在行流里会让这一行前后各插一个空行；
    #   41/810 处还卡在词中间，留到后面就永远拼不回那一句了。
    from core.papertext_regions import protect_regions
    protected = protect_regions(text)
    text, stamps = strip_arxiv_stamp(protected.text)

    stats: Dict[str, int] = {}
    if stamps:
        stats["arxiv_stamp"] = stamps
    # 表格整块摘出来、清洗完再放回去（`_unwrap` 会把表格行劈开）
    _lines, _tables = _mask_tables(text.split("\n"))
    blocks = _unwrap(_lines, stats)
    blocks = _unmask_tables(blocks, _tables)
    # 连续空行**必须压成一个**。`_unwrap` 每遇一个空行就 append 一个 "",
    # 而下面用 `"\n\n".join` 拼块 ⇒ 原文两个空行会变成四个换行，
    # 段落间距被放大（实测 markdown 文档每一段后面多出两个空行）。
    squeezed: List[str] = []
    for b in blocks:
        if b == "" and (not squeezed or squeezed[-1] == ""):
            continue
        squeezed.append(b)
    blocks = squeezed

    # 题录：**单独取出来，但不从正文里拿走**。
    # 它是论文自己的首页内容（标题/作者/机构/首个图题），拿掉等于让用户
    # 以为论文缺内容；而详情头部本来就有标题与作者，再折叠一份反而多一处
    # 「内容藏起来了」。它作为独立字段暴露出来，界面要用时可自行折叠。
    front: List[str] = []
    for b in blocks:
        if b and _is_heading(b):
            break
        if b:
            front.append(b)
    front_text = "\n\n".join(front).strip()

    # ⚠ `""` 是**块间分隔标记**，不是块。留着它再 `join("\n\n")`
    #   等于每个空行占掉 4 个换行（实测每个段落后面多出两个空行）。
    body = "\n\n".join(_escape_literal_stars(b) for b in blocks if b).strip()
    return {
        "body": protected.restore(body),
        "front_matter": protected.restore(front_text),
        "preamble_stripped": stripped,
        "wrap_width": detect_wrap_width(protected.restore(text)),
        "stats": stats,
    }


# ═════════════════════ 替换闸门：保真度感知 ═════════════════════
#
# 起因（2026-10-06 实测）：`scripts/papers/reextract_pdfs.py` 的替换闸只比**字符数**，
# 于是把一篇论文的 LaTeX 源版本换成了 PDF 直抽版本：
#
#   候选 A（LaTeX 源转换）  25,784 字符 / 63 处公式 / 14 个标题 / 16 行表格
#   候选 B（PDF 直抽）      24,985 字符 /  0 处公式 /  0 个标题 /  0 行表格
#
# 字符只掉 **3.1%**，远低于 15% 的门槛 ⇒ 闸门放行 ⇒ **公式全丢**，
# 而这个改动当时是靠另一条并发管线悄悄落盘的，界面上只看到「文本变短了」。
#
# ⇒ **字符数是保真度的代理，而这两个候选在代理上几乎不可区分，
# 在真实保真度上差了一个数量级。** 闸门的声称（「别拿更差的换掉现有的」）
# 强于它的判据（只比字符数）—— 这是判据本身的缺陷，不是阈值没调好。

_RE_DISPLAY_MATH = "$$"
_RE_INLINE_MATH = r"(?<!\$)\$[^$\n]+\$(?!\$)"
_RE_ATX_HEADING = r"(?m)^#{1,3} "
_RE_MD_TABLE_ROW = r"(?m)^\|.+\|$"

#: 保真度闸**只收这三轴**，理由是它们各自对应界面上一件具体能不能渲染出来的事：
#:   math     → KaTeX 能不能画出公式
#:   headings → 「看全文」左侧小节导航
#:   tables   → 表格会不会渲染成 `<table>`
#:
#: ⚠ **不要加「断词数」「最长行」这类轴**（2026-10-06 实测加过，又删掉）：
#:   · 断词数在**原始文本**上量是假的 —— 网页阅读器那种「熔行」产物一行 5,928
#:     字符、**根本没有换行**，量出来恒为 0，看起来比 PDF 版还干净；
#:   · 而 `clean()` 本来就把断词清干净了（实测三版清洗后全是 0），
#:     所以这个轴**不携带任何闸门用得上的信息**。
#:   ⇒ 既冗余又跨形态不可比，量它只会制造假信号。
#:   最长行同理：`--wrap=none` 的 markdown **一个段落就是一行**，
#:   长行是格式的正确结果，不是缺陷。

_FIDELITY_AXES = ("math", "headings", "tables")


def fidelity_signals(raw: str) -> Dict[str, int]:
    """量一份抽取件的**结构保真度**（这三轴越高，越像「排好版的正文」）。

    只量**内容派生**的信号，不引入任何落盘标记 ——
    标记会漂移（谁写的、还在不在、格式变没变），内容不会。
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    elif not isinstance(raw, str):
        raw = str(raw)
    return {
        "math": raw.count(_RE_DISPLAY_MATH) // 2
                + len(re.findall(_RE_INLINE_MATH, raw)),
        "headings": len(re.findall(_RE_ATX_HEADING, raw)),
        "tables": len(re.findall(_RE_MD_TABLE_ROW, raw)),
    }


#: 判定「变差」的两个条件都要满足才算数，缺一个就放过：
#:   _LOSS_RATIO  掉了超过一半（比例）
#:   _ABS_FLOOR   且绝对掉了这么多（**下限**，用来挡噪声）
#:
#: ⚠ 只有比例没有下限，等于把噪声当信号：实测 `headings 1→0` 只掉一个标题
#:   就拦下了「网页阅读器版 → PDF 直抽版」这个**真改善**（熔行 5,928 → 109），
#:   闸门反而挡住了它该放行的那一次。
_LOSS_RATIO = 0.5
_ABS_FLOOR = 3


def fidelity_deltas(old_raw: str, new_raw: str) -> List[Tuple[str, int, int]]:
    """`(轴, 旧值, 新值)` 列表，**只列变差的方向**（变好/持平的不列）。"""
    so = fidelity_signals(old_raw)
    sn = fidelity_signals(new_raw)
    return [(a, so[a], sn[a]) for a in _FIDELITY_AXES if sn[a] < so[a]]


def fidelity_regressed(old_raw: str, new_raw: str) -> List[str]:
    """`new_raw` 相对 `old_raw` **实质变差**的保真度维度（空列表 = 没变差）。

    只在变差时拦，从不拦「变好」—— 所以 LaTeX 源路线覆盖 PDF 版永远放行，
    反过来则被挡住。这正是我们要的方向：**只允许保真度单调上升**。

    「实质」= 绝对掉够 `_ABS_FLOOR` **且** 掉过 `_LOSS_RATIO` 这条比例线。
    刻意留噪声空间：63→47（掉四分之一）放行，63→0 拦下。
    判据是**闸门该拦哪一次**，不是「完美排序两个候选」——
    两份抽取件本来就不可能全维度可比，硬要比出胜负只会造出假信号。
    """
    out: List[str] = []
    for axis, o, n in fidelity_deltas(old_raw, new_raw):
        if (o - n) >= _ABS_FLOOR and n < o * _LOSS_RATIO:
            out.append("%s %d→%d" % (axis, o, n))
    return out


def may_replace(old_raw: str, new_raw: str, max_shrink: float = 0.15) -> Tuple[bool, str]:
    """能不能拿 `new_raw` 换掉 `old_raw`。返回 `(放行?, 理由)`。

    两道闸，**都要过**：
      1. 字符数闸（原有）：抽取明显截断就拒。判「长度」。
      2. 保真度闸（新增）：结构/公式明显变差就拒。判「质量」。

    理由串要说清**是哪一道、哪一维**不过 —— 只报「字符数掉多少」
    会把「你抽出来的是次品」说成「你的文件有点短」，故障被渲染成另一个原因。
    """
    o = clean(old_raw)["body"]
    n = clean(new_raw)["body"]
    if len(n) < len(o) * (1.0 - max_shrink):
        return False, ("字符数掉 %.0f%%（%d → %d，超过 %.0f%% 门槛）"
                       % ((len(o) - len(n)) / max(len(o), 1), len(o), len(n),
                          max_shrink * 100))
    bad = fidelity_regressed(old_raw, new_raw)
    if bad:
        return False, "保真度实质变差：" + "、".join(bad)
    # ⚠ 放行时**不许**笼统说「都没变差」：没到门槛的降级照样存在
    #   （实测 63 个公式掉到 47 个是放行的）。那句话会把「有降级但可接受」
    #   说成「一点没变」，正是本文件开头记的那个错：声称强于判据。
    dropped = fidelity_deltas(old_raw, new_raw)
    if dropped:
        return True, ("可换，但有未达门槛的降级：" + "、".join(
            "%s %d→%d" % a for a in dropped))
    return True, "字符数与保真度都没变差"


def next_backup_path(path: Path, suffix: str = ".bak") -> Path:
    """给「覆盖前留个备份」挑一个**不会覆盖已有备份**的路径（顺延编号）。

    ⚠⚠ 原来的写法是 `if not Path(str(f) + suffix).exists(): 备份`
    —— 也就是**重跑时不备份**。于是「我留了备份」与磁盘上的事实相反，
    而这正是 2026-10-06 那次覆盖**无法回退**的直接原因：
    `.bak` 早已存在 ⇒ 本次跳过备份 ⇒ 25,774 字节的 LaTeX 版本
    被 25,054 字节的 PDF 版本顶掉，旧字节再无副本。

    ⇒ 备份路径必须**每次都不重复**（`.bak` → `.bak.2` → `.bak.3` …），
    「没有留下备份」这件事才不可能悄悄发生。
    """
    p = Path(str(path) + suffix)
    if not p.exists():
        return p
    n = 2
    while Path(str(path) + "%s.%d" % (suffix, n)).exists():
        n += 1
    return Path(str(path) + "%s.%d" % (suffix, n))
