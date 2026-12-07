r"""LaTeX(e-print) → markdown 的**预处理**。

## 为什么需要它

arXiv 的 .tex 里到处是作者自定义宏（这篇的是 `\linebreakand`），
pandoc 的 latex reader 遇到不认识的命令会**直接报错退出**：

    Error at "conference_101719.tex" (line 40, column 1):
    unexpected \end
    \linebreakand

而 pandoc 没有 `--ignore-errors`。⇒ 只能先把这类宏摘掉。

## 处理范围（刻意保守）

只做三件**能验证**的事，不做「通用 LaTeX 解析」：

1. **剥掉 `\\author{...}` 整块**（平衡括号）。作者/单位信息由界面的
   `front_matter` 字段承担，正文不需要它。
2. **剥掉 `\\makeatletter` / `\\makeatother`**。
3. **把仍残留的自定义宏定义删掉**，并把它们的**调用**替换成空串 ——
   留着的后果是 pandoc 报错，替换成空串的后果最坏是少几个词。

⚠ **明确不做**：解析 `\\newcommand` 的参数与展开。真正需要展开的宏
（自定义数学记号）会让公式失真 —— 那种情况宁可让 pandoc 报错，
也不要静默产出错的 LaTeX。见 `extract_latex_source.py` 的说明。
"""

from __future__ import annotations

import re
from typing import Tuple


def _strip_braced(text: str, macro: str) -> str:
    """删掉 `\\macro{...}`（花括号平衡，忽略嵌套注释）。"""
    out = text
    while True:
        m = re.search(r"\\" + macro + r"\s*\{", out)
        if not m:
            return out
        i = out.index("{", m.end() - 1)
        depth = 0
        j = i
        while j < len(out):
            if out[j] == "{":
                depth += 1
            elif out[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out = out[:m.start()] + out[j + 1:]


#: 认得的 LaTeX 命令。⚠ 这张表**故意保守**：宁可让一个非数学宏落到
#: 「未知」分支被删掉，也不要把它加进来放行数学区 ——
#: 数学区里遇到未知命令会直接抛错（见 `preprocess`）。
# ⚠ 必须是 **raw string**（2026-10-06 实测栽过）：
#   表上面那段说明里写了 `\xrightarrow` / `\checkmark`，普通 `"""` 会把
#   `\x` 当 unicode escape 开头 → SyntaxError，整个模块 import 不了。
#   顺带一提，`\t`(tfrac) `\b`(boxed) `\f`(frac) `\v` 都是合法 escape，
#   写错也**不报错**、只是悄悄变成控制字符 ⇒ 表里一旦有反斜杠就必须用 r"""。
STANDARD_WORDS = r"""
    section subsection subsubsection paragraph subparagraph chapter part
    item label ref cite citep citet footnote thanks
    textbf textit emph texttt textsf textsc textnormal textsuperscript
    textsubscript underline underlinebox mbox hbox raisebox fbox framebox
    usepackage documentclass newcommand renewcommand providecommand
    begin end equation equationStar align alignStar gather gatherStar
    multline multlineStar displaymath math array line hline
    makeatletter makeatother maketitle tableofcontents bibliography
    bibliographystyle thebibliography bibitem printbibliography
    includegraphics url href caption centering small footnotesize
    IEEEauthorblockN IEEEauthorblockA IEEEauthorhalign linebreakand and
    frac dfrac tfrac cfrac binom dbinom tbinom sum prod coprod int iint iiint
    oint bigcap bigcup bigvee bigwedge bigoplus bigotimes bigodot biguplus
    lim limsup liminf max min sup inf arg det deg dim ker hom gcd Pr
    sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh coth exp log ln lg
    sigma alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta
    iota kappa lambda mu nu xi pi rho varrho sigma tau upsilon phi varphi chi
    psi omega varepsilon
    Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
    le leq ge geq neq ne approx eqsim sim simeq cong equiv propto asymp
    times div cdot ast star pm mp circ bullet oplus ominus otimes oslash odot
    leqslant geqslant lessgtr gtrless
    ll gg subset subseteq supset supseteq sqsubset sqsupset
    cup cap emptyset varnothing in ni notin owns parallel perp mid
    to longrightarrow rightarrow longrightarrow Leftarrow leftarrow
    leftrightarrow Leftrightarrow Rightarrow Leftarrow Uparrow uparrow
    Downarrow downarrow updownarrow Uparrow downarrow iff implies
    mapsto hookrightarrow nearrow searrow swarrow nwarrow
    infty partial nabla forall exists nexists emptyset top bot vdash dashv
    models prec succ preceq succeq sim subset
    langle rangle lfloor rfloor lceil rceil lbrace rbrace vert Vert
    backslash prime tprime oplus ominus circ bullet
    mathrm mathbf mathit mathsf mathtt mathcal mathscr mathfrak mathbb boldmath
    boldsymbol pmb unboxed
    text textrm operatorname overset underset stackrel binom
    ldots dots cdots vdots ddots cdotsb dotsb ddotsb
    left right big Big bigg Bigg bigl Bigl bigr Bigr bigm Bigm
    quad qquad thinspace medspace thickspace negthinspace enspace
    displaystyle textstyle scriptstyle limits nolimits
    frac dfrac sqrt root of cases matrix pmatrix bmatrix Bmatrix vmatrix Vmatrix
    smallmatrix array line hline cline multicolumn multirow
    overline widehat widetilde hat tilde bar vec dot ddot dddot breve check
    acute grave mathring
    not nolinebreak linebreak nobreak allowbreak phantom hphantom vphantom
    vspace hspace smallskip medskip bigskip quad
    % characters escaped
    % --- 2026-10-06 补：AMS 标准符号/环境 ---
    % 筛选标准只有一个：**删掉它会不会让公式的数学含义变质**。
    % 下面每个都属于「删了就错」那一类（实测 `2607.27946v1` 就是被
    % `\checkmark` 挡下的：它表示「这条约束成立」，删掉等于凭空多一句话）。
    %   · 证明符：\checkmark \qed \qedhere \square \blacksquare \Box
    %   · 关系符：\lesssim \gtrsim \lessapprox \gtrapprox \approxeq
    %            \triangleq \backsim \backsimeq \nleq \ngeq \nless \ngtr
    %   · 二元运算：\Join \intercal \pitchfork \complement \circledast
    %              \boxtimes \bigstar
    %   · 逻辑：\therefore \because \land \lor \lnot
    %   · 极值：\argmax \argmin
    %   · 环境：\nonumber \notag \flalign \alignat \gathered \split
    %          \dcases \substack
    %   · 带参箭头/杂项：\xrightarrow \xleftarrow \stackrel \ensuremath
    %          \smash \dotsc \dotso \coloneqq \eqcolon \eqnarray
    checkmark qed qedhere square blacksquare
    lesssim gtrsim lessapprox gtrapprox approxeq triangleq backsim backsimeq
    nleq ngeq nless ngtr nprec nsucc nsim
    Join intercal pitchfork complement circledast boxtimes bigstar
    therefore because land lor lnot
    argmax argmin
    nonumber notag flalign alignat gathered split dcases substack
    xrightarrow xleftarrow stackrel eqnarray
    smash ensuremath dotsc dotso coloneqq eqcolon
    % --- 第二批（2026-10-06，`2607.02460v1` 展开 \input 后立刻撞上的）---
    % 同样的筛选标准。其中 \setminus 最典型：删掉之后 `A \setminus B`
    % 变成 `AB`，**读起来还是像集合表达式**，审校时极难发现。
    setminus sqcup sqcap hbar ell aleph Re Im wp
    underbrace overbrace mod bmod pmod
    circledR circledS rightarrowtail leftarrowtail multimap
    smallsetminus triangleright triangleleft sqsubsetneq
    % --- 第三批：纯**呈现**宏（颜色 / 盒子 / 字号 / 页面设置）---
    % 这一批与前两批性质不同：它们**不承载数学内容**，但也不能删 ——
    % `\textcolor{red}{x}` 删掉 `\textcolor` 会留下 `{red}{x}` 这种垃圾，
    % 而整段丢掉又会把 x 一起丢掉。pandoc 原生认识它们，所以留在表里
    % 是最省事也最安全的处置（实测 `2607.02460v1` 用的 algorithm2e 模板）。
    % ⚠⚠ **`\resizebox` 刻意不在表里**（2026-10-06 实测踩到）：
    %   它把公式整个包起来写成 `\resizebox{w}{h}{$\displaystyle \sum ...$}`。
    %   表里有它 ⇒ 原样交给 pandoc ⇒ pandoc 对「盒子包数学」处理不好，
    %   实测 `2607.23792v2` 的公式数从 **63 掉到 59**。
    %   不在表里 ⇒ 在进 pandoc 之前被剥掉宏名，公式反而完整（63）。
    %   ⇒ **往这张表里加一个词不是零风险操作**：
    %     未知宏在进 pandoc 前被剥、已知宏原样传进去由 pandoc 自己解释，
    %     所以「加白名单」会**改变产出**，不只是「少抛一个错」。
    %     任何新增都必须重跑已验证论文对公式数（判据见
    %     `tests/app/test_standard_words_table.py::test_新增宏不得让已验证论文少公式`）。
    textcolor colorbox fcolorbox makebox scalebox
    definecolor providecolor color normalcolor
    tiny scriptsize footnotesize small normalsize large Large huge LARGE huge
    bfseries itshape rmfamily sffamily ttfamily mdseries upshape slshape scshape
    setlength addtolength renewpagestyle pagestyle thispagestyle
    vspace hspace par noindent indent newif
    textwidth textheight linewidth columnwidth topmargin oddsidemargin
    arraycolsep tabcolsep arraystretch baselinestretch
    mathrm mathbf mathit mathsf mathtt mathcal mathbfit
    boxing optional braces
    % --- 第四批：表格线（booktabs）与图形包装（colortbl / graphicx）---
    % 同属呈现类。`\bottomrule` 实测挡住 `2607.02460v1`：
    %   它出现在 `equation` 之外的表格环境里，但 preprocess 的
    %   「数学区」判定比人以为的宽（数组/对齐环境也算），于是照样抛错。
    toprule midrule bottomrule cmidrule addlinespace morecmidrules
    cellcolor rowcolor columncolor arrayrulecolor makecell
    rotatebox reflectbox scalebox turnbox
    % --- 第五批：脚注 / 交叉引用 / mathtools / AMS 原子类 ---
    % `2607.02460v1` 逐轮撞出来的：`\footnotemark`（脚注标记）——
    %   它被删掉之后，正文里那个标记数字就没有对应的脚注了，
    %   而产物**看不出少了什么**。
    footnotemark footnotetext notefootnote symbolfootnote
    autoref cref Cref eqref nameref urlstyle
    mathop mathbin mathrel mathopen mathclose mathpunct
    lvert rvert lVert rVert lparen rparen colon Coloneqq
    bigtriangleup bigtriangledown blacktriangle blacktriangledown
    sphericalangle measuredangle nparallel
    operatorname* dfrac*
    % --- 第六批：张量/张成记号（`2607.02460v1` 撞出 `\tcp`）---
    % 这一族删掉之后公式仍「看起来是公式」，但运算含义整个变了：
    % `\tcp` 是张量积、`\sym` 是对称化、`\bc`/`\fc` 是前/后收缩。
    tcp tsdp otp otime fc bc sym wedge vee Doteq doteq Doteqdot mathring
    % ⚠⚠ 伪代码关键字（For / ForEach / While / State / Return …）**刻意不在表里**。
    %   实测 `2607.02460v1` 的 `\ForEach` 曾被判成「数学区未知宏」，
    %   我据此把它们收进表 —— 结果**把已验证论文的公式数从 63 打到 50**
    %   （二分定位到 `\For` 一个词，`.cache/probe_batch7.py`）。
    %   根因是 `in_math` 的偏移错位（见 `preprocess` 里的注释），
    %   修好偏移之后这些宏**本来就不在数学区**、会被正常剥掉。
    %   ⇒ 它们不进表，是因为 pandoc 也不认（留着名字反而把内容弄乱），
    %     不是因为「伪代码不该进表」这个判断本身错了。
"""


def _newcommand_bodies(text: str) -> list[str]:
    return re.findall(r"\\(?:newcommand|renewcommand)\*?\s*\{", text)


def _math_spans(tex: str) -> list[tuple[int, int]]:
    r"""列出所有**数学区**的 `(start, end)`。

    ⚠ 为什么要先划出来：未知宏的剥离会**静默损坏数学**。实测
    `\langle … \rangle` 被当成「非标准命令」删掉，于是
    `\mathcal{M} = \langle S, A, … \rangle` 变成 `\mathcal{M} = S, A, …`
    —— **公式还在，含义丢了**，比报错糟得多。
    ⇒ 数学区内一律不碰；区内出现未知宏就**抛错**，让调用方拿 PDF 兜底。
    """
    spans: list[tuple[int, int]] = []
    env = (r"(?:equation\*?|align\*?|gather\*?|eqnarray\*?|multline\*?|"
           r"displaymath|math)")
    for m in re.finditer(r"\\begin\{" + env + r"\}(.*?)\\end\{" + env + r"\}",
                         tex, flags=re.S):
        spans.append((m.start(), m.end()))
    for m in re.finditer(r"\\\[(.*?)\\\]", tex, flags=re.S):
        spans.append((m.start(), m.end()))
    for m in re.finditer(r"(?<![\\$])\$(?!\$)([^$\n]+?)(?<![\\$])\$", tex):
        spans.append((m.start(), m.end()))
    spans.sort()
    merged: list[tuple[int, int]] = []
    for a, b in spans:
        if merged and a < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


_CITE_RE = re.compile(
    r"\\cite(?:t|p|author|year|alp|full)?\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]*)\}")
_BIBITEM_RE = re.compile(r"\\bibitem\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]+)\}")


def _resolve_citations(tex: str) -> Tuple[str, int, int]:
    r"""把 `\cite{b1,b2}` 就地换成 `[1, 2]`。返回 `(tex, 解出数, 解不出数)`。

    ## 为什么必须自己解（实测 2026-10-06）

    `commonmark_x` **不支持 citation**。pandoc 的 LaTeX reader 遇到 `\cite{b1}`
    不会变成 `[@b1]`，而是原样吐一个 raw LaTeX inline：

        'see \cite{b1} for details.'
          → 'see `\cite{b1}`{=latex} for details.'

    （`\citep` / `\citet` 同理，都落成 `{=latex}`。）
    ⇒ **「换个能支持 citation 的输出格式」这条路在本项目不成立**，
    只能自己按 `\bibitem` 的出现顺序解成编号。

    编号取 `\bibitem` 出现次序（IEEEtran 里 `\bibitem{b1}` 就是 `[1]`），
    与 PDF 里那栏参考文献的实际编号一致。

    ## 三条不能省的语义

    1. **解不出来的 key 落成 `[?]`，不许静默丢引用** ——
       界面里出现 `[?]` 是「我们知道这里有个引用但没解出来」，
       直接删掉就成了「原文没引用过」。
    2. `\cite[see][p.~5]{b1}` 这类带可选参数的也要认。
    3. 多 key（`\cite{b16,b17}`）按顺序编号，别合成一个。
    """
    order = [k.strip() for k in _BIBITEM_RE.findall(tex)]
    if not order:
        return tex, 0, 0
    num = {}
    for i, key in enumerate(order, 1):
        num.setdefault(key, i)          # 重复 key 取第一次（IEEEtran 的行为）
    ok = miss = 0

    def repl(m: "re.Match[str]") -> str:
        nonlocal ok, miss
        keys = [k.strip() for k in m.group(1).split(",") if k.strip()]
        if not keys:
            return ""
        got = []
        for k in keys:
            if k in num:
                ok += 1
                got.append(str(num[k]))
            else:
                miss += 1
                got.append("?")
        return "[" + ", ".join(got) + "]"

    return _CITE_RE.sub(repl, tex), ok, miss


def _bib_num_map(tex: str) -> "dict[str, int]":
    r"""`\bibitem{key}` → 出现次序（IEEEtran 里 `\bibitem{b1}` 就是 `[1]`）。"""
    num: dict[str, int] = {}
    for i, key in enumerate(_BIBITEM_RE.findall(tex), 1):
        key = key.strip()
        num.setdefault(key, i)          # 重复 key 取第一次（IEEEtran 的行为）
    return num


_BIB_ENV = re.compile(
    r"\\begin\{thebibliography\}\s*\{[^}]*\}\s*(.*?)\\end\{thebibliography\}", re.S)
_BIB_MARK = re.compile(r"@@BIB(\d+)@@\s*")


def _rewrite_bibliography(tex: str) -> Tuple[str, int]:
    r"""把整个 `thebibliography` 环境换成**自己编号**的条目，pandoc 不再碰它。

    ## 为什么必须自己来（实测 2026-10-06）

    交给 pandoc 渲染文献表时，条目之间的分隔**不稳定**：

    - 真实那篇（条目很长）→ 空行分隔，能按段落切开；
    - 短条目夹具 → pandoc 把三条压成**同一行**
      `00 Lighthill 1955. Lee 2006. Xiao 2010.`

    ⇒ 「按空行分段」这种做法赌的是 pandoc 的排版，而它会变。
    既然 `\bibitem` 本来就在我们手里（`_bib_num_map` 已经解析了），
    就在预处理阶段把每条前面打一个 `@@BIBn@@` 标记 ——
    标记让「一条 = 一段」变成**由我们自己保证**的事实。

    返回 `(新 tex, 条目数)`；没找到就原样返回。
    """
    m = _BIB_ENV.search(tex)
    if not m:
        return tex, 0
    body = m.group(1)
    marks = [(b.start(), b.end())
             for b in re.finditer(r"\\bibitem\s*(?:\[[^\]]*\]\s*){0,2}\{[^}]*\}", body)]
    if not marks:
        return tex, 0
    items = []
    for i, (a, b) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(body)
        text = re.sub(r"[ \t]+", " ", body[b:end]).strip()
        if text:
            items.append("@@BIB%d@@ %s" % (i + 1, text))
    if not items:
        return tex, 0
    repl = "\n\nBIBSTART\n\n" + "\n\n".join(items) + "\n\nBIBEND\n\n"
    return tex[:m.start()] + repl + tex[m.end():], len(items)


def preprocess(tex: str) -> Tuple[str, int]:
    """返回 `(预处理后的 tex, 摘掉的宏调用数)`。

    遇到**数学区内的未知宏**直接抛 `ValueError` —— 宁可让调用方
    退回 PDF 抽取，也不要安静地产出错的公式。
    """
    s = tex
    # ⚠⚠⚠ `math_spans` **必须在这之后、宏循环之前重新算一次**（2026-10-06 实测）。
    #
    #   第一版在函数开头算一次就一路用到宏循环。中间 `s` 被改写了**五次**：
    #     `\makeatletter` 删除 / `_resolve_citations` / `_rewrite_bibliography`
    #     / `_strip_braced`(author 等) / IEEEauthorhalign 的 `re.sub`
    #   每一步都改变长度 ⇒ `in_math(pos)` 拿**旧串的偏移**去问**新串**，
    #   所有数学区判定全部错位。
    #
    #   症状极有欺骗性：报错说「数学区内出现未识别宏 \bottomrule / \ForEach」，
    #   实测这四个宏**根本不在任何数学区里**（`\bottomrule` 在 `tabular` 的
    #   `\\` 之后，`\ForEach` 在 algorithm2e 的 `\ForEach{...}{...}` 里）。
    #   于是表现成**打地鼠**：每修一批宏就撞出下一个「数学区未知宏」，
    #   而真相是判定用的坐标全错了。
    #
    #   ⇒ 只要中间改过 `s`，就必须重算（重算点见下）。
    def in_math(pos: int) -> bool:
        return any(a <= pos < b for a, b in math_spans)

    s = s.replace(r"\makeatletter", "").replace(r"\makeatother", "")

    # 先解引用：`\cite{b1}` → `[1]`。
    # ⚠ 必须排在未知宏剥离**之前**，否则 `\citep`/`\citet` 这类变体
    #   若哪天没进 STANDARD_WORDS，会被当成「非标准宏」删掉，
    #   引用就变成了「原文这里什么都没写」。
    s, _cit_ok, _cit_miss = _resolve_citations(s)
    # 文献表自己编号（`\cite` 的编号口径与这里同源，都是 `\bibitem` 次序）
    s, _n_bib = _rewrite_bibliography(s)

    for macro in ("author", "IEEEauthorblockN", "IEEEauthorblockA",
                  "IEEEauthorhalign", "thanks"):
        s = _strip_braced(s, macro)
    s = re.sub(r"\\begin\{@?IEEEauthorhalign\}.*?\\end\{@?IEEEauthorhalign\}",
               "", s, flags=re.S)

    # ⚠⚠ 就在这里、**紧挨着**下面的宏循环算（2026-10-06 实测，见上面注释）。
    #   挪到别处、或挪回函数开头，偏移又会和 `s` 脱节。
    math_spans = _math_spans(s)

    defined = set(re.findall(r"\\(?:newcommand|renewcommand)\*?\s*\*?\s*"
                             r"\{\\([A-Za-z@]+)\}", s))
    standard = set(STANDARD_WORDS.split())

    # ⚠⚠ 必须**先收集、再重建**。在 `re.finditer` 的循环里直接 `s = s[:a] + s[b:]`
    #   会让后续 match 的偏移全部错位 —— 实测把 `\IEEEoverridecite{...}` 切成了
    #   `\IEEEoverridecite}`，pandoc 报 `expecting end of input`。
    drop: list[tuple[int, int]] = []
    #: 数学区里的未知宏**一次性收集**，最后一起抛。
    #: 第一版是边扫边抛（遇到第一个就 raise），实测那是**打地鼠**：
    #: `2607.02460v1` 一路撞出 \checkmark → \setminus → \textcolor →
    #: \bottomrule → \footnotemark → \tcp → \ForEach ……
    #: 每次只报一个 ⇒ 人工分诊一篇论文要跑七八轮、每轮几分钟下载，
    #: 而每一轮其实只需要「把这些名字都加进表里」这一个动作。
    #: ⇒ 一次报全部，把 N 轮变 1 轮。**抛错这个语义没变**，
    #: 变的只是「一次报几个」。
    unknown_math: list[str] = []
    for m in re.finditer(r"\\([A-Za-z@]+)", s):
        name = m.group(1)
        if name in standard or name in defined:
            continue
        if in_math(m.start()):
            if name not in unknown_math:
                unknown_math.append(name)
            continue
        drop.append((m.start(), m.end()))
    if unknown_math:
        raise ValueError(
            "数学区内出现 %d 个未识别宏：%s —— 静默删掉会让公式含义出错。"
            "请把它们加进 latex_preprocess.STANDARD_WORDS，或退回 PDF 抽取。"
            % (len(unknown_math), "、".join("\\" + n for n in unknown_math)))
    if drop:
        for a, b in reversed(drop):
            s = s[:a] + s[b:]
    return s, len(drop)



def main() -> int:  # pragma: no cover - 手工调试用
    import sys
    from pathlib import Path
    p = Path(sys.argv[1])
    out, n = preprocess(p.read_text(encoding="utf-8", errors="replace"))
    Path(sys.argv[2]).write_text(out, encoding="utf-8")
    print(f"预处理完成，摘掉 {n} 处非标准宏调用 → {sys.argv[2]}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())