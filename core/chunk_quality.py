# -*- coding: utf-8 -*-
"""块**可读性**判据：这个块能不能直接读下去、能直接引用。

## 为什么要有这一份

⚖ 目标要求「检索返回的必须是**能直接读下去、能直接引用的正文段落**，
  而不是小节标题碎片、参考文献或公式区标记」。
⚖ 而库里的块有四种形态（真库 1,091,452 块，2026-10-19 实测）：

    正文段（TEXT）          能读能引
    小节标题碎片（HEADING）  有信息量，但独占一个席位时读不下去
    公式区标记（MATHMARK）   抽取器留下的 C0 控制字符区
    参考文献条目（REFERENCE）「作者+标题+年份+会议」，天然富含检索词

⚖ **参考文献这一类是最毒的**：整段都是检索词 ⇒ BM25 给它极高分。
  实测（2026-10-19，`.runtime/probe_fts_hit_quality.py`，真库 6.5 GB）：

      面板 FTS 腿「每篇的最佳命中块」   TEXT 76.4% · REFERENCE 22.1%
                                          · MATHMARK 0.7% · HEADING 0.7%

  ⇒ **每 5 篇里就有 1 篇，界面给用户看的是一条参考文献**。
  ⚖ 而向量腿 `retrieve()` 早就有这道过滤（`indexer/search.py`
  `_reference_chunk_ids`），**面板这条腿没有** —— 两个口径，两种结果。

⚠⚠ **2026-10-20 补上「内容侧」那一档**：上面那次修的是**小节名**
  （`is_reference_section`）⇒ 参考文献挂在别的小节下仍然漏。
  实测真库面板 60 条命中里 **7 条（11.7%）**正文是文献条目
  ⇒ 判据见 `CITATION_PAIR_RE`。

⚖ 本模块是**判据的唯一一份定义**：
  - 后端 `app/backend/library.py` 把它注册成 SQLite UDF，面板检索用它过滤；
  - 探针、判据、文档用同一份 ⇒ 口径不会分家。
  ⚠ 别再写第二份 SQL 版的判据：实测粗筛 `section LIKE '%eference%'`
    **多杀 312 块真文**（'Preferences' / '2. A response that uses the exact
    reference' —— 'Preference' 里含 'eference'）。

## 判据口径（与账本里那套一致）

`MATHMARK` 认的是抽取器留下的 **C0 控制字符**（`\x00-\x08` 与 `\x0b-\x1f`），
⚠ **不含** `\t\n\r`（换行是正常段落结构）。
实测这类标记**成对出现**（`\x00…\x01` / `\x02…\x03` / `\x10…\x11` …），
包住的全是公式 ⇒ 是**好内容**，只是带了抽取痕迹
（见 `CLAUDE.md`「短块在占召回席位」那节的更正）。

`SHORT` 认两件事：太短（< 40 字），或者**像编号小节标题**且短于 120 字。
⚠ 阈值是**临时值**（账本里已记：「`<40 字符` 是临时阈值」），
⚠ 但本模块的用途与那条不同：那边量的是「席位里有多少短块」，
  这边判的是「这一块能不能当**给人读的命中段落**」——
  标题碎片（'3. Method'）无论多短都不是可读段落。
"""
from __future__ import annotations

import re
from typing import Optional

from core.sections import (MARKDOWN_HEADING_RE, SECTION_RE,
                           is_plausible_section_name, is_reference_section)

#: 块类别
KIND_BODY = "body"          # 正文段 —— 能读能引
KIND_MATH = "math"          # 公式区标记（抽取痕迹）
KIND_HEADING = "heading"    # 整块就是一行小节标题（D16 拆出来的那一半）
KIND_DEBRIS = "debris"      # 太短（< 40 字）但不是一行标题（D16 拆出来的另一半）
KIND_REFERENCE = "reference"  # 参考文献条目
KIND_EMPTY = "empty"        # 空块

#: **能直接读下去、能直接引用**的类别。只有正文段算数。
READABLE_KINDS = frozenset({KIND_BODY})

#: 抽取器的数学区标记（C0 控制字符，不含 \t\n\r）
_MATH_MARK_RE = re.compile(r"[\x00-\x08\x0b-\x1f]")


def strip_extraction_marks(text: Optional[str]) -> str:
    """剥掉抽取器留下的 C0 标记（`\x00…\x01` 之类），**其余原样保留**。

    ## 为什么这是**分类的前置**而不是展示时的美化（2026-10-21 实测）

    ⚖⚠ **D14 的实测推翻了旧口径**（真库 1,091,555 块，服务器实测）：
      · 全库含 C0 控制字符的块：**87,049（7.97%）**
      · 账本记的「以 `\\x00` 开头」：**407** ⇒ 实测**也是 407**（逐位对上）
      · 那 407 块里，**闭标记 `\\x01` 在下一块**的只有 **6（1.5%）**
        ⇒ ⇒ **「公式区被切开」不成立**（账本当时的假设被推翻）
      · 而**剥掉标记后读起来是正常散文的有 401（98.5%）**
        （例：`\\x00{CbE (k)}b…\\x01 defined in (34)–(35). With Ci(θk) ≜ …`）
    ⚖⇒ 旧口径「见到 C0 就算公式区 ⇒ 不可读」**误杀正文**：
      那些块**剥掉标记就是可读的正文段**，判它们「不可读」等于扔掉好内容。
    ⚖⇒ 账本里早就写着「MATHMARK = 好内容，只是带了抽取痕迹」
      （「短块在占召回席位」那节的更正）—— **是产品没跟上那个更正**。

    ⚖ **标记是成对的**（`\\x00…\\x01` / `\\x02…\\x03` / `\\x10…\\x11` …），
      包住的全是公式 ⇒ **剥掉标记，内容还在** ⇒ 剥，不是剔。
    """
    return _MATH_MARK_RE.sub("", text or "")

#: 「像编号小节标题」的形状：`3. Method` / `2.1 Related Work` / `7`
_HEADING_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s+\S|\d+\s*$)")

#: 参考文献条目的**签名形状**：作者姓 + 首字母（`Zhang, Q.` / `Nachum, S.`）。
#:
#: ⚖⚠ 2026-10-20 加。**为什么不能只按小节名判**：面板的「只留正文」过滤
#:   原来只看 `chunks.section` 是不是「References」⇒ 参考文献只要挂在
#:   **别的小节**下面就整条漏过去。实测两种漏法（真库 6.5 GB）：
#:     ① References 标题没被认出来 ⇒ 整段文献列表**继承上一节的名字**
#:        （小节名 `'7 Discussion'`，正文是 NeurIPS 2018 的一条引文）
#:     ② 文献列表被切成「每条一个标题」⇒ 小节名是**被引论文的标题**
#:        （小节名 `'exploration: A study of count-based exploration for'`，
#:          正文是 `Zhang, Q., Fang, X., …`）
#:   ⇒ 真库面板 3 查询 × 20 篇 = 60 条命中里，**7 条（11.7%）**正文是文献条目。
#:
#: ⚖ **为什么阈值是「≥2 处」**：正文引一句先例（`as shown by Vaswani et al., 2017`）
#:   也会命中一个这样的形状 ⇒ 只认 1 个会误杀真文。
#:   实测（真库 60 条命中）：判据命中 **7/7** 条真引文，**0** 条误伤正文。
#:
#: ⚖⚠ **误伤面（全库量过，2026-10-20）**：全库 1,091,555 块里命中 58,055（5.3%），
#:   其中 55,923 块本来就在参考文献小节里（过滤没变），
#:   剩下 2,132 块（**0.20%**）在非参考段里 —— 抽样逐条看过，绝大多数是真引文
#:   （就是上面那两种漏法），误伤真文是个位数。
CITATION_PAIR_RE = re.compile(r"[A-Z][\w'’\-]{1,25}, [A-Z]\.")

#: SQL 侧的**预筛必要条件**（SQLite 没有正则 ⇒ 用 GLOB 的字符类做粗筛）。
#:
#: ⚖⚠ **它必须是 `CITATION_PAIR_RE` 的超集**，否则会漏判。
#:   `*, [A-Z].*` =「含一处『, 大写字母』」⇒ 是正则命中的必要条件 ✔
#:   （正则还要求逗号前面是名字、且逗号后恰好一个空格）。
#:   ⇒ 判据与预筛的这条包含关系由 `tests/core/test_chunk_quality_citation.py`
#:     里的性质测试钉住 ⇒ 两份口径不许各自漂。
CITATION_PREFILTER_GLOB = "*, [A-Z].*"

#: 短于此长度 ⇒ 不是可读段落（一个完整句子至少这么长）
SHORT_CHARS = 40
#: 像标题且短于此长度 ⇒ 标题碎片（长于此就是「以标题开头的正文段」，算正文）
HEADING_MAX_CHARS = 120

#: 一块里出现这么多个「作者-首字母对」就算引文条目
CITATION_MIN_PAIRS = 2

#: ⚠⚠ 2026-10-20 加：**纯引文块**的判据（区分「整块都是文献列表」与
#: 「正文 + 引文尾巴的混块」）。
#:
#: ## 为什么要再加一档
#: `looks_like_citation`（pairs ≥ 2）把两种东西判成同一类：
#:   ① **纯引文块** —— 整块都是文献列表
#:   ② **混块** —— 前面有真正文，后面接着引文列表
#: 而「剔除」不等于「清洗」：整块剔掉 ② 会**丢掉里面的正文**
#: （真库实测：全库 842 个混块，剔掉会连带丢 **70.8 万字**正文）。
#:
#: ## 实测依据（真库 6.5 GB，2026-10-20）
#: 判据 = **首个「作者-首字母对」在块里的字符位置**：
#:   · 纯引文块（57,581 个）：首对位置**中位 41**、p90 175
#:   · 混块（864 个）：       首对位置**中位 125**、p90 752
#:
#: ⚠⚠⚠ **但这个「首对位置」只认一种作者格式**（`Zhang, Q.` ——
#:   逗号**前**有名字），而纯引文块里大量是**另一种**
#:   （`Y. Hu and Y. Lu,` — 名字在前）⇒ 那种块的首个匹配被推到块中间
#:   ⇒ **全库 21.1% 的纯引文块「首对位置 ≥150」**，尽管它们整块都是文献列表。
#: ⚖ 这就是阈值从 150 提到 600 的原因（见下面的取舍表）。
#:
#: ⚖⚠ **为什么不用「散文特征」区分**（试过，**不可分**）：
#:   判「块里有没有成句的散文」⇒ 纯引文块 97.4% 命中、混块 99.2% 命中
#:   ⇒ 引文条目本身也有「句子」（`In Proceedings of X, 2020.`）⇒ 完全重叠。
#: ⚖⚠ **为什么不用「REFERENCES 标记」区分**（试过，**不可靠**）：
#:   污染块**自己身上没有标记**（标记在相邻块里），
#:   而实测论文 `2610.01936v2` 的 55 个污染块到最近标记块的
#:   **中位距离是 27**（只有 5.5% 在 2 以内）⇒ 标记被抽取器打散在正文各处。
#: ⚖⚠ **为什么不用「块首出版线索 / 块首作者缩写数」区分**（试过，**更差**）：
#:   全库区分度：块首出版线索 召回 34.4% / 误伤 32.2%；
#:   块首作者缩写 召回 93.8% / 误伤 78.8%
#:   ⇒ **混块与纯引文块在结构上不可分**（三次独立尝试都得到这个结论）
#:   ⇒ 只能靠「代价可控」的口径取舍，而不是追求完美区分。
#:
#: ⚖ **边界是量出来的，不是拍的**：
#:   N=150 → 盖住全库纯引文块的 **78.9%**、展示面残留 **2** 条（单篇作用域 6 组）
#:   N=400 → 盖住 **97.3%**、展示面残留 **1** 条
#:   N=600 → 盖住 **98.1%**、展示面残留 **0** 条、**连带丢正文 0 字**
#:   N=∞   → 展示面残留 0 条，但**连带丢正文 2,556 字**
#: ⇒ 取 **600**（2026-10-20 用户拍板）：它把纯引文块几乎全盖住，
#:   而实测**没有**多丢一个字正文。
#: ⚖ 换 8 篇论文 × 3 查询（24 段展示面）复验：N=150/400/600/∞ **全是 0 脏**
#:   ⇒ 那 2 条残留是论文 `2610.01936v2` 特有，不是普遍现象。
CITATION_PURE_MAX_HEAD = 600


def citation_head_pos(text: Optional[str]) -> int:
    """首个「作者-首字母对」在块里的字符位置；没有 ⇒ `-1`。

    ⚖ 只找**第一处**就返回 ⇒ 不必扫完整个块。
    """
    raw = text or ""
    if ", " not in raw:
        return -1
    m = CITATION_PAIR_RE.search(raw)
    return m.start() if m else -1


def looks_like_pure_citation(text: Optional[str]) -> bool:
    """这个块是不是**纯引文块**（整块都是文献列表，没有正文在前面）。

    ⚖ 判据：`looks_like_citation` 成立（pairs ≥ 2）**且**
      首个作者对的位置 < `CITATION_PURE_MAX_HEAD`。
    ⚖ **不依赖小节名、不依赖 REFERENCES 标记** ⇒
      抽取器把小节名写坏时（真库实测：一篇 163 块的论文，
      REFERENCES 段 55 块里只有 1 块的小节名叫 `'REFERENCES'`，
      其余被写成 `'Methods'`(49) / `'evaluation'`(5)）也照样认得出来。
    """
    if not looks_like_citation(text):
        return False
    pos = citation_head_pos(text)
    return 0 <= pos < CITATION_PURE_MAX_HEAD


def looks_like_citation(text: Optional[str]) -> bool:
    """这个块的**正文本身**是不是一条参考文献条目。

    ⚖ 判据：`CITATION_PAIR_RE`（`Zhang, Q.` 这种形状）出现 ≥ `CITATION_MIN_PAIRS` 次。
    ⚖ **不看小节名** ⇒ 参考文献挂在任何小节下都认得出来。
    ⚖ 只数**前两处**就返回 ⇒ 长文献列表不必扫完。

    ⚠ 为什么不直接用小节名判（那样更便宜）：见 `CITATION_PAIR_RE` 上面的两种漏法。
    """
    raw = text or ""
    if ", " not in raw:
        return False
    n = 0
    for _m in CITATION_PAIR_RE.finditer(raw):
        n += 1
        if n >= CITATION_MIN_PAIRS:
            return True
    return False


def classify_chunk(text: Optional[str], section: Optional[str] = None) -> str:
    """这个块属于哪一类（`KIND_*`）。

    判据顺序是**按「排除得更确定」排的**：
    公式区标记 → 参考文献（**小节名**）→ 参考文献（**正文内容**）→ 像标题 →
    太短 → 正文。
    ⚠ 顺序不能换：参考文献段里也有短条目（'References' 标题本身 9 字），
    若先判「太短」会被算成 debris，界面就会说「命中是残片」
    而真相是「命中在参考文献里」—— 两句话指向不同的处置。

    ⚠⚠ **2026-10-21：第一档「见到 C0 就判公式区」**保持原样**（改过一次，改回来了）。

      ⚖ 试过改成「先剥标记再判」（D14 实测：那批块里 401/407 剥完是**正常散文**），
        ⛔ **但那是错的** —— 「**分类**」与「**能不能被引用**」是**两件事**：
        · `classify_chunk` 回答「这个块**是什么**」⇒ 块里**含公式区**就标
          `math`（面板腿据此说「命中在公式区」并**另给一段可读正文**
          —— `tests/app/backend/test_papers_hit_blocks.py` 钉着这一条）
        · `is_unquotable` 回答「它**能不能被引用**」⇒ **按剥完的内容判**
      ⚠⚠ **`classify_chunk` 的输出不许拿去当「能不能引用」的判据**：
        实测把「剥完是散文」的块判成 `math` ⇒ 面板腿
        （`app/backend/library.py::_hit_contexts` 的 `!= KIND_BODY` 闸）
        就把它当不可读而丢掉 ⇒ **好正文被扔了 8%**
        ⇒ ✅ **2026-10-21 第十三轮：面板腿的判决已改用 `is_unquotable`**
        （载荷新增 `quotable`）⇒ 「8% 被扔掉」这件事**不再发生**。
        ⚠⚠ **但 `_hit_contexts` 的闸门刻意没改**：实测（真库 8 例）
        换成「剥标记后分类」改了 4 例、**≥2 例选到了更差的块**
        （base64 残渣取代了可读正文）⇒ **净亏** ⇒ 保留原闸门
        ⇒ 判据 `tests/app/backend/test_papers_hit_quotable.py` 钉住它。
      ⚖ D14 的实测结论仍然成立 ⇒ **展示层必须剥标记**
        （面板腿用 `strip_extraction_marks`（2026-10-21 起统一到这一份，
        原来那里还有一份私抄的 `_strip_ctrl`）；聊天腿在 `app/backend/chat.py`
        造来源载荷时剥 —— ⚠ **不许**在 `indexer/search.py::_hydrate` 剥，
        那里剥会毁掉公式/参数证据的**原文偏移**）。
    """
    raw = text or ""
    if not raw.strip():
        return KIND_EMPTY
    # ⚠⚠ 2026-10-21 **改回**：这一档**保持原样**（「见到 C0 就判公式区」）。
    #   ⚖ 曾试过改成「先剥标记再判」，⛔ **那是错的** ——
    #   「**分类**」与「**能不能被引用**」是**两件事**：
    #     · `classify_chunk` 回答「这个块**是什么**」⇒ 块里**含公式区**就标
    #       `math`（面板腿据此说「命中在公式区」并另给一段可读正文
    #       —— `tests/app/backend/test_papers_hit_blocks.py` 钉着这一条）
    #     · `is_unquotable` 回答「它**能不能被引用**」⇒ **按剥完的内容判**
    #   ⚠⚠ `classify_chunk` 的输出**不许**拿去当「能不能引用」的判据
    #     （实测：把「剥完是散文」的块判成 `math` ⇒ 面板腿
    #      `app/backend/library.py::_hit_contexts` 的 `!= KIND_BODY` 闸
    #      就把它当不可读而丢掉 ⇒ **好正文被扔了 8%**
    #      ⇒ ✅ 第十三轮：面板腿的**判决**已改用 `is_unquotable`；
    #      ⚠ **就近正文的闸门刻意没改**（实测换过去是净亏））
    if _MATH_MARK_RE.search(raw):
        return KIND_MATH
    if is_reference_section(section):
        return KIND_REFERENCE
    if looks_like_citation(raw):
        return KIND_REFERENCE
    stripped = raw.strip()
    # ⚠⚠ 2026-10-22 第三十二轮（**D16**）：**「像标题」提到「太短」之前**
    #
    #   ⚖ **旧顺序（太短 → 像标题）把两件事挤在同一档里**：
    #     「整块就是一行标题」与「太短（< 40 字）」⇒ 前端一律译成「标题碎片」
    #     ⇒ ⇒ 表格残片 / 公式残骸 / 模板占位**全被说成标题碎片** ⇒ 分类是假的
    #     （真库实测：那 14,018 块里 **99.5% 是多行**的残片，只有 68 块是单行）
    #
    #   ⚖ **新顺序（像标题 → 太短）把那一档拆成两档**，**只动展示**：
    #     · 整块就是一行标题 ⇒ `heading`（前端「标题碎片」）—— 与老标签**同**
    #     · 太短但不是一行标题 ⇒ `debris`（前端「残片」）—— 老标签**是错的**
    #
    #   ⚖⚠ **正文集合一个字都没变**：判「是不是正文」的条件是
    #     「不是公式区 ∧ 不是引文 ∧ 不是一行标题 ∧ 长度 ≥ 40」
    #     ⇒ ⇒ 两条判据**换顺序不换内容** ⇒ `is_readable` **逐条相同**
    #     ⇒ ⇒ 面板那条「非正文命中 ⇒ 给就近正文」的闸门（`!= KIND_BODY`）行为不变。
    #
    #   ⚖⚠ **判决侧一个字都没动**：`is_unquotable` 与分类**共用**
    #     `looks_like_heading_fragment` ⇒ 动它就会**连判决一起动** ⇒ ⇒ 原样复用。
    #     ⇒ ⚖ 为什么不为了抓住那 68 条真标题（`I. INTRODUCTION` 之类）而**放宽**它：
    #     放宽 ⇒ 分类侧与判决侧对同一块给出相反结论 ⇒ 那正是 D16 里记着的**第二例病**
    #     （`math` 档说「不是正文段」、`is_unquotable` 说「可引用」）⇒ ⇒ **不做**。
    #   ⚖ 判据与 `looks_like_heading_fragment` **同一份** ⇒ 两处不许分家。
    if looks_like_heading_fragment(stripped):
        return KIND_HEADING
    if len(stripped) < SHORT_CHARS:
        return KIND_DEBRIS
    return KIND_BODY


def is_readable(text: Optional[str], section: Optional[str] = None) -> bool:
    """这个块能不能**直接读下去、直接引用**（只有正文段算数）。"""
    return classify_chunk(text, section) in READABLE_KINDS


# ─────────────────────────────────────────────────────────────────────
# 2026-10-22 加：**图内标签流**（D48）—— 从文本里剥掉，不是从库里剔块
# ─────────────────────────────────────────────────────────────────────
#
# ## 它长什么样
#
# ⚖ 实测（真库 1,091,555 块，2026-10-22）：PDF 抽取时**图里的文字**
#   也会进正文层，在 markdown 里是 **blockquote**（`>` 开头）⇒
#   一段图的文字层长这样：
#
#       > 0.0
#       > 0.2
#       > 0.4
#       > 0.6
#       > Eval Success Rate
#       > Training Steps
#
#   这些是**坐标轴刻度**和**图例**，**不是可读正文** ——
#   用户拿到的是「`0.0 0.2 0.4 0.6`」这种**读不下去、更不能引**的东西。
#
# ⚖⚠ **它会排到第一名**（实测 chunk 60087，两条内容查询都排第 1）：
#   那块里一半是图里的元素标签（`h1`/`x1`/`x2`/`h2`…），
#   另一半是**真图注**（"Figure 2: Here we show how the steering vector …"）。
#
# ## 为什么是「剥」而不是「剔」
#
# ⚖⚠ **实测逼出来的**（2026-10-22）：
#   全库含 `>` 的块 **96,354** 块里，标签流（≥3 行连续）命中 **1,990** 块；
#   而把「不要求连续」也算进来是 **8,234** 块 ⇒ ⇒ 其中
#   **正文占多数的占 87%（7,174 块）** ⇒ ⇒ **整块剔掉会扔掉大量好内容**。
# ⚖⇒ 跟 D14 的教训一模一样（C0 公式区标记）：**剥，不是剔**。
# ⚖⚠ 而且「剥」还救回了**真图注**：图注是**可读可引**的散文，不该跟着标签一起没。
#
# ## 判据（**先量分布、再定阈值** —— 账本 §6.17.6 的规矩）
#
# ⚖ ① 取「**连续**的 `>` 开头行」构成的极大游程；
# ⚖ ② 一个游程算「**图内标签块**」的条件：
#      · 游程 **≥3 行**，且
#      · 游程里「**不含长度 ≥3 英文词**」的行 **占 ≥ 一半**；
# ⚖ ③ **只删那些「标签行」**，游程里带长词的行（图注、侧车抬头）**留着**。
#
# ⚖ 阈值敏感度（实测，全库）：
#     ≥3 行 且 ≥一半 ⇒ 改动 **2,022** 块（0.19%）/ 剥空 44 块 / 483 篇
#     ≥3 行 且 全是 ⇒ 改动 5,207 块
#     ≥2 行 且 ≥一半 ⇒ 改动 3,091 块
#     ≥5 行 且 ≥一半 ⇒ 改动 1,610 块
# ⇒ ⇒ 量级差在**千块**级别 ⇒ ⇒ 这个阈值**不能拍脑袋**，
#   所以判据钉的是**机制**（见 `tests/core/`），不是「2,022」这个数。
#
# ⚖⚠ **已知局限（如实记）**：剥的是**片段**（`snippet`），
#   而片段可能被裁在标签流的**中间** ⇒ ⇒ 那种尾巴上残留的一两行**不会被剥掉**。

#: 「长度 ≥3 的英文词」——用它区分「图里的元素标签」和「散文」。
_LABEL_WORD_RE = re.compile(r"[A-Za-z]{3,}")

#: 标签流的游程最少行数（实测敏感度：3 行是「不误伤散文」与「抓得住」之间那档）
LABEL_RUN_MIN_LINES = 3


def is_label_line(line: Optional[str]) -> bool:
    """这一行是不是**图里的元素标签**（`x1` / `h2` / `0.0` / `···` 这种）。

    ⚖ 判据三件：① `>` 开头（侧车/图的文字层在 markdown 里是 blockquote）
      ② **不含长度 ≥3 的英文词** ⇒ ⇒ 纯符号/数字/单字母标签。
      ③ ⚠⚠ **不含 C0 抽取标记**（2026-10-22 加）。
    ⚖⚠ ② 是关键：`> 1Note that steering vectors need not …` 那种
      **有散文**的行**不算**标签行 ⇒ ⇒ 不会被误删。
    ⚖⚠ **③ 是为了跟另一条规矩不打架**：
      `tests/app/backend/test_chat_snippet_keeps_marks.py` 钉着
      「**来源片段必须保留 C0 标记**」——那是「公式被切开 / 原式残缺」的
      **诊断信号** ⇒ ⇒ 剥掉它 = 把诊断信号一起剥掉。
      ⇒ ⇒ 一行若**带 C0 标记**，就**永远不算**标签行 ⇒ ⇒ 构造上不冲突。
    """
    s = (line or "").lstrip()
    if not s.startswith(">"):
        return False
    if _MATH_MARK_RE.search(s):
        return False
    return not _LABEL_WORD_RE.search(s)


def label_flow_lines(text: Optional[str]) -> set:
    """这个文本里**要去掉的标签行**的行号集合（0 起）。

    ⚖ 判据见本节开头的①②③。
    """
    行们 = (text or "").split("\n")
    游程 = []
    起 = None
    for i, ln in enumerate(行们):
        if (ln or "").lstrip().startswith(">"):
            if 起 is None:
                起 = i
        else:
            if 起 is not None:
                游程.append((起, i - 1))
                起 = None
    if 起 is not None:
        游程.append((起, len(行们) - 1))

    行集 = set()
    for 起, 止 in 游程:
        if 止 - 起 + 1 < LABEL_RUN_MIN_LINES:
            continue
        标签数 = sum(1 for i in range(起, 止 + 1) if is_label_line(行们[i]))
        if 标签数 * 2 < (止 - 起 + 1):      # 不到一半 ⇒ 这不是标签块
            continue
        行集.update(i for i in range(起, 止 + 1) if is_label_line(行们[i]))
    return 行集


def has_label_flow(text: Optional[str]) -> bool:
    """这个文本里**还有没有**图内标签流（判据与探针用同一份定义）。"""
    return bool(label_flow_lines(text))


def strip_label_flow_lines(text: Optional[str]) -> str:
    """把**图内标签流**从文本里剥掉，**其余原样保留**。

    ⚖ 与 `strip_extraction_marks` 同一个思路：**剥痕迹，留内容**。
    ⚖⚠ **只删标签行** ⇒ 图注、侧车抬头、正常散文**一个字不动**。
    """
    if not text:
        return text or ""
    行们 = text.split("\n")
    行集 = label_flow_lines(text)
    if not 行集:
        return text
    return "\n".join(ln for i, ln in enumerate(行们) if i not in 行集)


# ─────────────────────────────────────────────────────────────────────
# 2026-10-21 加：**小节标题碎片**的精确判据 + 聊天腿的「不可引用」闸门
# ─────────────────────────────────────────────────────────────────────
#
# ## 为什么 `KIND_HEADING` / `KIND_DEBRIS` 要分成两档
#
# ⚖ 老的 `KIND_SHORT` 把两件事合在一起：①「太短（< 40 字）」②「像编号小节标题」。
#   而目标里点名要剔的是**小节标题碎片**，**不是**「所有短块」——
#   一句 30 字的真句子（「实验在 ImageNet 上达到 76.1%。」）**是能引用的**。
# ⚖⇒ 聊天腿若照搬「太短」这一档，就会把那种真句子一起剔掉 ⇒ **误伤正文**。
#
# ⚖ **第三十二轮（D16）把这一档拆开**（**只动展示，不动判决**）：
#   · `KIND_HEADING` = **整块就是一行小节标题** ⇒ 前端「标题碎片」（与老标签同）
#   · `KIND_DEBRIS` = **太短但不是一行标题** ⇒ 前端「残片」（老标签在这儿是**错的**：
#     真库实测那 14,018 块里 99.5% 是表格/公式/模板残片）
#   ⇒ ⇒ 判决侧**继续用下面那个精确的标题判据**（`looks_like_heading_fragment`）
#     ⇒ ⇒ **两个尺子不许分家**：分类与判决**共用同一份** `looks_like_heading_fragment`。
#
# ## 判据：整块**就是一行小节标题**
#
# ⚖ 三道闸，缺一道就误伤：
#   ① **只有一行**（正文里带标题的块不算 —— 那种块有正文可引）
#   ② **不长**（≤ `HEADING_MAX_CHARS`）
#   ③ **那一行真的像个标题** —— 用 `core.sections` 的**同一把尺子**
#     （`SECTION_RE` + `MARKDOWN_HEADING_RE`），并过脏名闸
#     `is_plausible_section_name`（挡掉 '0,' / '∑' / '100%' 这类图形残留）。
# ⚖ ③ 复用 `core.sections` 是刻意的：**「什么算小节标题」全仓只有那一份定义**
#   （切块器、小节抽取、论文摘要都在用）⇒ 这里再写一份就会分家。
#
# ⚖ **为什么不给它单开一个 `KIND_*`**：`classify_chunk` 的分类会**显示给用户**
#   （`app/frontend/js/papers.js::hitKindLabel` 把 `short` 译成「标题碎片」）
#   ⇒ 新增一个 kind 就要动前端标签 + 面板腿的文案 ⇒ 牵连面远大于收益。
#   ⇒ 这里**只加判据，不动分类**：面板腿继续用 `classify_chunk`，
#     聊天腿用下面那个**策略**闸门。


def looks_like_heading_fragment(text: Optional[str]) -> bool:
    """这个块**整体就是一行小节标题**（而不是「以标题开头的正文段」）。

    ⚖ 判据 = ① 只有一行 ② 不长 ③ 那一行像个真标题
      （`core/sections` 的 `SECTION_RE` / `MARKDOWN_HEADING_RE` + 脏名闸）。

    ⚖ **反例（必须放过）**：
      · 「3. Method」后面跟着正文 ⇒ 那是**正文块**，不是碎片
      · 「We evaluate on ImageNet and reach 76.1%.」⇒ 短，但**是句子**
      · 「## 2 Preliminary」⇒ 是 markdown 标题 ⇒ **是**碎片

    ⚖⚠ **为什么要先 rstrip 掉句尾标点**（实测踩到）：
      `SECTION_RE` 的标题尾巴字符类 `[A-Za-z \\t\\-:'/]{2,60}` **不含 `.`**
      ⇒ 「B.3 Inverse Context Reconstruction.」**匹配不上**
      ⇒ 而真库里这种带句点的真标题**确实存在**（实测抽样里就有）。
      ⇒ 匹配前把句尾的 ` . : ; , 、` 去掉再判。
      ⚖ `is_plausible_section_name` 那边**刻意没有**这条规则
        （它自己的 docstring 记着：把「结尾是逗号/冒号」当脏特征会误杀
        `Conclusion:` / `1. Thickness:` 这类**真标题**）
        ⇒ 所以这里**不能**靠那个闸，只能在匹配前把标点剥掉。
    """
    t = (text or "").strip()
    if not t or "\n" in t:
        return False                      # ① 带换行 ⇒ 里面有正文
    if len(t) > HEADING_MAX_CHARS:
        return False                      # ② 太长 ⇒ 不是标题
    bare = t.rstrip(" .:;,")
    if not bare:
        return False
    if MARKDOWN_HEADING_RE.match(bare):
        return True                       # markdown 标题
    if SECTION_RE.match(bare) and is_plausible_section_name(bare):
        return True                       # ③ 编号式 / 具名小节
    return False


#: 「这个块里**没有能引用的正文**」的类别 —— 聊天腿剔的就是这些。
#:
#: ⚖ **刻意不包含 `KIND_REFERENCE`**：参考文献由**另外两档**管
#:   （`dropped_refs` 按小节名 · `dropped_cites` 按正文内容），
#:   而且「正文 + 引文尾巴」的**混块**里有真正文（真库实测 842 块 / 70.8 万字）
#:   ⇒ 混块**必须留着** ⇒ 这里绝不能顺手把它剔掉。
#: ⚖ **刻意不包含 `KIND_HEADING` / `KIND_DEBRIS`**：
#:   「整块就是一行标题」用下面那个**精确**的标题判据剔（碎片里没有正文可引），
#:   而「太短」那一档里混着**能引用的真句子** ⇒ 只剔前者。
#:   ⚖ 第三十二轮（D16）**只把展示标签拆开**（`heading` / `debris`），
#:   **这一行一个字都没动** ⇒ ⇒ 判决结果**逐条不变**。
UNQUOTABLE_KINDS = frozenset({KIND_EMPTY, KIND_MATH})


def is_unquotable(text: Optional[str], section: Optional[str] = None) -> bool:
    """这个块**里没有能直接引用的正文**（聊天腿该剔的那一类）。

    ⚖ = 空块 ∨ **剥掉抽取标记后什么都不剩** ∨ **整块就是一行小节标题**。

    ⚖⚠ **带 C0 标记但剥完是可读正文的块，一律**不算**不可引用**
      （D14 实测：407 块里 **401 块（98.5%）**剥完是正常散文）
      ⇒ ⇒ 聊天腿**不许**因为「块里有 `\\x00`」就把它剔掉 ——
      那会扔掉 7.97% 的块里的大部分**好内容**。
      ⇒ 正确处置是**剥掉标记再显示**（`strip_extraction_marks`），
        而不是剔块。

    ⚖⚠ **与 `is_readable` 的区别，别混用**：
    · `is_readable` = 「这一块的**分类**是正文」⇒ 面板腿用（它宁可少给 context）
    · `is_unquotable` = 「这一块**没有可引的正文**」⇒ 聊天腿用
    ⚖ 两者对**混块**（正文 + 引文尾巴）给出**相反**的答案：
    · `is_readable(混块)` = **False**（分类是 reference）
    · `is_unquotable(混块)` = **False**（它有正文）⇒ 聊天腿**留着**它
    ⇒ 混块里的 **70.8 万字正文**因此不会被聊天腿剔掉。
    """
    raw = text or ""
    if not raw.strip():
        return True                        # 空块
    clean = strip_extraction_marks(raw)
    if not clean.strip():
        return True                        # 整块只有抽取标记
    return looks_like_heading_fragment(clean)
