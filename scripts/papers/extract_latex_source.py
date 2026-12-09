#!/usr/bin/env python3
r"""从 arXiv 的 **LaTeX 源**（e-print）抽全文，转成 markdown（公式保持 `$…$`）。

## 为什么优先于 PDF

PDF 是数学的**渲染结果**，不是数学本身。实测同一篇论文（2607.23792v2）：

| | PDF 抽取 | LaTeX 源 |
|---|---|---|
| 奖励函数 | `rit = a · ¨vit – β · σ2(vit) – v · collision t` | `r^i_t = \alpha \cdot \bar{v}^i_t - \beta \cdot \sigma^2(v^i_t) - \gamma \cdot \text{collision}_t` |
| GNN 更新 | `h(l+1)` / `i` / `= σ` / `X` / `j∈N(i)` … 九段 | `h_i^{(l+1)} = \sigma \left( \sum_{j \in \mathcal{N}(i)} W^{(l)} h_j^{(l)} \right)` |

⚠ PDF 那一列里 `σ²`(平方) 变成了 `σ2`(sigma 二)、`γ`(伽马) 变成了 `v` ——
**抽取在安静地产出错误的数学**，比不显示更糟。

## 替换闸（与 `reextract_pdfs` 共用同一道）

写盘前过 `core.papertext.may_replace`：字符数闸 + **保真度闸**
（公式 / 标题 / 表格不许实质变少）。两个抽取脚本必须用同一道闸 ——
否则**先跑哪条决定界面上有没有公式**，而这件事不该取决于调度顺序。

⚠ 这不是理论风险。2026-10-06 实测：`reextract_pdfs` 原来的闸只比字符数，
把本脚本刚写好的 LaTeX 版本（25,784 字符 / 63 处公式）换成了 PDF 直抽版
（24,985 字符 / 0 处公式），字符只掉 3.1%、过得了闸，
**面板从此看不到任何公式**，而当时没有任何一条信息说得出发生了什么。

确实要写次品进去，显式 `--force`。

## 用法

    python3 -m scripts.papers.extract_latex_source --limit 5              # 试算，不写盘
    python3 -m scripts.papers.extract_latex_source --paper-id 2607.23792v2 --apply --backup

## 已知代价（不藏）

1. ⚠ **曾经**记着「没有 `.bbl` ⇒ `\cite{}` 变 `[?]`、参考文献表丢失」。
   **这条已过期，实测是错的**（2026-10-06 复核）：
   · 参考文献**本来就没丢** —— 21 条全在产物里；
   · `[?]` 也不该有 —— 那不是「解不出编号」，而是
     **`commonmark_x` 根本不支持 citation**，pandoc 的 LaTeX reader 遇到
     `\cite{b1}` 只吐 `` `\cite{b1}`{=latex} ``（`\citep`/`\citet` 同理）。
   ⇒ 现在由 `latex_preprocess._resolve_citations` 在进 pandoc **之前**
   按 `\bibitem` 出现次序解成 `[1]`，实测该篇 24 处引用全部解出、0 处 `[?]`。
   **仍存的代价**：若某篇的文献是外部 `\bibliography{refs}` + 独立 `.bib`
   而包**没带** `.bib`，那些 key 仍会落成 `[?]`（此时确实无解，只能取
   Semantic Scholar 之类的外部接口补）。
2. **作者/单位被剥掉**（`latex_preprocess` 刻意这么做），界面上由
   `front_matter` 字段承担。
3. **不是所有 arXiv 论文都有 LaTeX 源**（纯 PDF 投稿返回 `application/pdf`），
   那种情况本脚本直接跳过，交给 `scripts/papers/reextract_pdfs.py`。
4. **需要 pandoc**。本机没有 `brew`，走 PyPI 装：
   `pip install pypandoc_binary`（自带静态二进制，`pypandoc.get_pandoc_path()`）。
"""

from __future__ import annotations

import argparse
import io
import posixpath
import re
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.papertext import may_replace, next_backup_path  # noqa: E402
from scripts.papers.latex_preprocess import preprocess  # noqa: E402

PAPERS = ROOT / "memory_store" / "papers"
UA = "Mozilla/5.0 (Macintosh) research-assistant/1.0 (local latex extract)"
ARXIV_FILE = re.compile(r"^(\d{4}\.\d{4,5}v\d+)\.txt$")


def find_pandoc() -> Optional[str]:
    try:
        import pypandoc
        return pypandoc.get_pandoc_path()
    except Exception:
        from shutil import which
        return which("pandoc")


# ⚠⚠ 单个 e-print 包的体积上限。arXiv 上真有几十 MB 的投稿（附了大数据集
#   的 tar.gz）；不设上限时一个包能把内存吃光，而 834 篇串行跑就是 834 次机会。
_MAX_BYTES = 64 * 1024 * 1024


def fetch_eprint(aid: str, timeout: int = 40,
                 total_budget: Optional[float] = None
                 ) -> Tuple[Optional[bytes], str]:
    """下 e-print 包。返回 `(blob, reason)`，失败时 `blob is None`。

    ## 为什么 `urlopen(timeout=)` 不够（2026-10-06 实测）

    `timeout` 只约束**单次 socket 操作**。`r.read()` 在慢滴流量下会
    一直有数据到达，于是**永远不超时** ⇒ 实测 `--timeout 25` 的那次抽样，
    第一篇挂了 90 秒还没返回，全库 834 篇串行跑就会被单篇拖死。

    ⇒ 加**总时限**：分块读，每块之前看一次墙钟，超预算就抛。
    单块最多再多花一个 `timeout`（块内仍由 socket timeout 兜底），
    于是单篇上界 ≈ `total_budget + timeout`，**从无界变成有界**。

    ## 为什么必须带 reason 回来

    原来一切失败都返回 `None`，上层一律打印「e-print 下载失败」。
    于是「arXiv 上没有这篇的源」「网络断了」「包超大」三件事
    在日志上长得一模一样 —— 而它们对**全库命中率估计**的含义完全相反：
    第一个是正常命中率的 1−p，第二个是「这一轮网络不行，别据此下结论」。
    ⇒ 这里必须分开报。
    """
    url = f"https://arxiv.org/e-print/{aid}"
    total_budget = total_budget if total_budget is not None else float(max(timeout, 30))
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            # ⚠⚠ 必须用 `read1()` 而不是 `read(n)`。
            #   `HTTPResponse.read(n)` 会**阻塞到凑满 n 字节**（或 EOF），
            #   期限检查只能在它返回之后跑 ⇒ 慢滴流下 256KB 一块要等
            #   32×0.4s=12.8s 才有机会检查一次（实测判据量到 12.6s）。
            #   `read1()` 只做一次底层读、有数据就返回 ⇒ 期限粒度
            #   变成「一个 socket timeout」，那才是我们要的有界。
            rd = getattr(r, "read1", None) or r.read
            chunks: List[bytes] = []
            got = 0
            while True:
                if time.monotonic() - t0 > total_budget:
                    raise TimeoutError(
                        "下载超过总时限 %.0fs（已取 %d 字节）" % (total_budget, got))
                blk = rd(65536)
                if not blk:
                    break
                chunks.append(blk)
                got += len(blk)
                if got > _MAX_BYTES:
                    raise ValueError("e-print 包超过 %d MB 上限" % (_MAX_BYTES >> 20))
            return b"".join(chunks), ""
    except urllib.error.HTTPError as e:
        # 404/403 意味着**这篇没有 LaTeX 源**，是数据事实，不是网络故障。
        return None, "arXiv 无此 e-print（HTTP %s）" % e.code
    except TimeoutError as e:
        return None, "下载超时：%s" % e
    except ValueError as e:
        return None, str(e)
    except Exception as e:                       # noqa: BLE001
        return None, "下载失败 %s: %s" % (type(e).__name__, e)


def _tex_index(blob: bytes) -> Optional[Dict[str, str]]:
    r"""把包内所有 `.tex` 读成 `{成员名: 内容}`，顺带建一张「裸名」索引。

    为什么要索引而不是每次现找：`\input{intro}` 在 LaTeX 里是按
    **当前文件所在目录**解析的，所以同一个名字在不同子目录可能指不同文件。
    索引保留完整成员名（相对解析用）＋裸名（兜底用），
    兜底只认**唯一**匹配 —— 多个同名时宁可不猜。
    """
    try:
        tf = tarfile.open(fileobj=io.BytesIO(blob), mode="r:*")
    except Exception:
        return None
    by_path: Dict[str, str] = {}
    by_base: Dict[str, List[str]] = {}
    for m in tf.getmembers():
        if not m.isfile() or not m.name.endswith(".tex"):
            continue
        f = tf.extractfile(m)
        if not f:
            continue
        body = f.read().decode("utf-8", errors="replace")
        by_path[m.name] = body
        by_base.setdefault(m.name.rsplit("/", 1)[-1], []).append(m.name)
    return {"by_path": by_path, "by_base": by_base}


def _resolve_input(idx: Dict, name: str, cur_dir: str) -> Optional[str]:
    r"""把 `\input{sections/intro}` 解析成包内的成员名。

    依次试：`cur_dir/name`、`cur_dir/name.tex`、裸 `name`、`name.tex`。
    裸名只在**唯一**匹配时返回 —— 同名多份说明作者自己依赖相对路径，
    猜一个就是产出「看起来正常但少了一半」的论文。
    """
    name = name.strip().replace("\\", "/").lstrip("./")
    if not name:
        return None
    tries = [posixpath.normpath(posixpath.join(cur_dir, name)),
             posixpath.normpath(posixpath.join(cur_dir, name + ".tex")),
             name, name + ".tex"]
    for t in tries:
        if t in idx["by_path"]:
            return t
    base = name.rsplit("/", 1)[-1]
    for cand in (base, base + ".tex"):
        hits = idx["by_base"].get(cand, [])
        if len(hits) == 1:
            return hits[0]
    return None


#: `\input{a}` / `\input a` / `\include{a}`
_INPUT_RE = re.compile(r"\\input\s*\{([^}]*)\}|\\input\s+([^\s\\{}\n]+)"
                       r"|\\include\s*\{([^}]*)\}")

_MAX_INPUT_DEPTH = 8


def expand_inputs(tex: str, idx: Dict, cur_dir: str = "",
                  _depth: int = 0, _seen: Optional[Set[str]] = None) -> str:
    r"""展开 `\input` / `\include`，只返回文本。要计数用 `expand_inputs_counted`."""
    return expand_inputs_counted(tex, idx, cur_dir, _depth, _seen)[0]


def expand_inputs_counted(tex: str, idx: Dict, cur_dir: str = "",
                          _depth: int = 0, _seen: Optional[Set[str]] = None,
                          _cnt: Optional[List[int]] = None
                          ) -> Tuple[str, int]:
    r"""递归展开 `\input` / `\include`，返回 `(文本, 展开成功的文件数)`。

    ## 为什么必须做（2026-10-06 实测）

    `2607.02460v1` 的 LaTeX 版转换出来只有 **97 字符**，而 PDF 版有 58,833。
    原因不是选错了主文件 —— `paper.tex` **选对了**，但它是个纯壳：

        \documentclass{article} …一堆 preamble…
        \begin{document}
        \input{0_abstract}
        \input{0_introduction}
        …共 8 个…

    我们把**单个文件的内容**当纯字符串交给 `pypandoc.convert_text`，
    pandoc 没有任何文件系统上下文去展开 `\input`；
    而 `\input` 不在 `STANDARD_WORDS` 里 ⇒ 被当作未知宏**静默删掉**。

    ⇒ 结果是一份「转换成功、只有 97 字符」的产物。
    保真度闸把它拦下了（**闸门是对的**），但闸门只说「不许写」，
    不说「为什么」—— 分文件投稿在 arXiv 上很常见，不修就是永久跳过一大片。

    ## 三条不能省的语义

    1. **循环引用**必须断（`a` 输入 `b`、`b` 又输入 `a`）——
       否则递归爆栈，而爆栈发生在 `for` 循环中间，整轮白跑。
    2. **找不到的文件不许静默消失**：留一行 `% [extract] 缺 xxx.tex`，
       让人一眼看出少了哪一章，而不是看到一份「少了一半」的正常文档。
    3. **深度上限**：有些包互相 include 得深，没有上限就是无界递归。

    ## 计数要跨层累加

    第一版在 `extract_main_source` 里用「主文件里的 `\input` 数 − 展开后残留数」
    算，那只数到**第一层**：`a.tex` 又 `\input{b.tex}` 时会返回 1 而不是 2。
    这个数字直接打在运行日志里（「展开 \input N 个」），
    数错了人就会以为「展开过了」而不再细看正文。
    """
    if _depth >= _MAX_INPUT_DEPTH:
        return (tex + "\n%% [extract] \\input 嵌套超过 %d 层，剩余部分未展开\n"
                % _MAX_INPUT_DEPTH, 0)
    seen = _seen if _seen is not None else set()
    # ⚠ 计数器**必须由最外层创建一次并穿下去**。第一版在每层 `cnt = [0]`，
    #   于是 `a.tex` 里再 `\input{b.tex}` 只数到第一层（返回 1 而不是 2）。
    #   这个数字会直接打进运行日志（「展开 \input N 个」）——
    #   数错了人就会以为「展开过了」而不再细看正文。
    cnt = _cnt if _cnt is not None else [0]

    def repl(m: "re.Match") -> str:
        target = (m.group(1) or m.group(3) or m.group(2) or "").strip()
        if not target:
            return ""
        path = _resolve_input(idx, target, cur_dir)
        if path is None:
            return "%% [extract] 缺 %s.tex（包内找不到）\n" % target
        if path in seen:
            return "%% [extract] %s 已展开过，跳过以断环\n" % path
        body = idx["by_path"][path]
        ndir = posixpath.dirname(path)
        cnt[0] += 1
        sub, _n = expand_inputs_counted(body, idx, ndir, _depth + 1,
                                        seen | {path}, cnt)
        return sub

    return _INPUT_RE.sub(repl, tex), cnt[0]


def extract_main_source(blob: bytes) -> Optional[Tuple[str, str, int]]:
    r"""挑主 .tex 并**展开 `\input`**。返回 `(展开后的 LaTeX, 主文件名, 展开的文件数)`。

    与 `extract_main_tex` 的区别就是这一层展开；保留后者是因为
    「选哪个文件当主文件」这件事本身值得单独被测。
    """
    idx = _tex_index(blob)
    if not idx or not idx["by_path"]:
        return None
    main_name = _pick_main_name(idx)
    main = idx["by_path"][main_name]
    expanded, n = expand_inputs_counted(
        main, idx, posixpath.dirname(main_name),
        _depth=0, _seen={main_name})
    return expanded, main_name, n


def _pick_main_name(idx: Dict) -> str:
    """选主 .tex 的**文件名**（`extract_main_tex` 与 `extract_main_source` 共用）。

    单独抽出来是因为两份实现一旦各写一遍排序，早晚会分家 ——
    而「选主文件」错在哪一步，正是 `2607.02460v1` 排查时最花时间的地方。
    """
    names = sorted(idx["by_path"])
    named = [n for n in names if re.search(r"(main|paper|ms|article)\.tex$", n, re.I)]
    pool = named or names
    return sorted(pool, key=lambda n: (-len(idx["by_path"][n]), n))[0]


def extract_main_tex(blob: bytes) -> Optional[str]:
    """从 e-print 包里挑出主 .tex（优先名字含 'main'/'paper'，否则最大的）。

    ⚠ 这个函数**只负责选文件**，不展开 `\\input`。分文件投稿会拿到一个
    空壳 ⇒ 调用方请用 `extract_main_source`。实测 `2607.02460v1`：
    这里返回 2102 字符的 `paper.tex`，展开后才有真正的正文。
    """
    idx = _tex_index(blob)
    if not idx or not idx["by_path"]:
        return None
    return idx["by_path"][_pick_main_name(idx)]
    # ⚠⚠ 下面这四行**是死代码**（上面已经 return 了），而且它们是
    # `_pick_main_name` 的**第二份拷贝** —— 正是那个 docstring 里
    # 警告的「两份实现各写一遍排序，早晚会分家」。
    # ⚠ 它还引用了一个**本函数里根本不存在**的名字 `names` ⇒
    #   静态检查（F821）报「未定义名」，真跑却不会炸（因为到不了）。
    #   ⇒ 「检查报红、运行不炸」正是「恒绿不是绿」的反面：
    #     一段没人跑、也没人读的死代码，静静地躲过了所有运行时判据。
    # 已删除：主文件的选择只有 `_pick_main_name` 一份实现。


_BIB_FENCE = re.compile(
    r"^:::\s*\{?\.thebibliography\}?[^\n]*\n"
    r"[^\n]*\n"                     # 那个宽度参数（实测是 `00`），对读者是垃圾
    r"(.*?)^:::[ \t]*$",
    re.S | re.M)


def _format_bibliography(md: str) -> str:
    r"""把 `::: {.thebibliography}` 围栏换成「标题 + 编号条目」。

    ## 为什么不能直接剥 `:::`

    实测 2026-10-06：pandoc 吐的是

        ::: {.thebibliography}
        00

        Lighthill, Michael James, and …
        （21 条，每条一段）

        :::

    原来 `re.sub(r"^\s*:::.*$", "", md)` 会**连围栏带内容一起剥掉吗？不会**，
    但会留下那个孤零零的 `00`，而且参考文献**没有标题、没有编号** ——
    读者看到的是 21 段没有编号的散文，而正文里引用写的是 `[1]`，
    两边对不上，等于参考文献表不可用。

    ⇒ 这里显式加 `## References` 并按顺序编号，编号口径与
    `latex_preprocess._resolve_citations` 用的 `\bibitem` 次序一致。
    """
    def repl(m: "re.Match[str]") -> str:
        entries = [p.strip() for p in m.group(1).split("\n\n") if p.strip()]
        if not entries:
            return ""
        lines = ["## References", ""]
        for i, e in enumerate(entries, 1):
            lines.append("[%d] %s" % (i, e))
            lines.append("")
        return "\n".join(lines)

    return _BIB_FENCE.sub(repl, md)


def postprocess_md(md: str) -> str:
    """pandoc 产出后的收尾。

    ## 为什么用 `commonmark_x` 而不是别的 writer

    | writer | 管道表 | `:::` 围栏 | 独立 `$$` |
    |---|---|---|---|
    | `markdown` | ❌ | 12 | ✅ |
    | `gfm` | ✅ | 0 | ❌ 公式变成 `` $`\\alpha`$ ``（KaTeX 吃反引号） |
    | **`commonmark_x`** | ✅ | 12（剥掉即可） | ✅ |

    ## 五件事

    ① 剥 `$$…\\begin{equation}…\\end{equation}…$$` 的包装。
       KaTeX 在数学模式里不认 `\\begin{equation}`（前端 `md()` 也会剥一层，
       这里先剥是为了让**检索**索引到的文本就是干净的 LaTeX）。
    ② 剥 `:::` 围栏 div（LaTeX `table` 环境转出来的，会当字面量显示）；
       **文献表先**由 `_format_bibliography` 转成「标题 + 编号条目」。
    ③ 剥标题尾部的 `{#label}`（`\\label{}` 转义来的，对读者毫无意义）。
    ④ `` `\\cite{a}`{=latex} `` —— `commonmark_x` 对**不认识的**命令
       保留成 raw span 并带 `{=latex}` 属性。这不是公式也不是正文，
       两边都不该出现。⇒ 剥掉 `{=latex}` 属性，并把纯命令的 raw span 展开。
       ⚠ 引用编号**已不再走这条路**：`commonmark_x` 不支持 citation，
       pandoc 根本不会产出 `[@b1]`，编号由
       `latex_preprocess._resolve_citations` 在进 pandoc **之前**按
       `\\bibitem` 次序解好了。下面这条 `[?]` 兜底只对「预处理没跑到」
       或「key 在文献表里找不到」的情况生效。
    ⑤ 剥行尾孤立的反斜杠（`\\title{X\\}` 的 LaTeX 换行）。
    ⑥ 拆死锚点 `[2](#Literature Review)` —— `{#...}` 已在 ③ 剥掉，
       链接必然点不动；论文正文的章节交叉引用不需要可点。
    """
    md = re.sub(r"\$\$\s*\\begin\{(?:equation\*?|align\*?|gather\*?)\}\s*",
                "$$", md)
    md = re.sub(r"\s*\\end\{(?:equation\*?|align\*?|gather\*?)\}\s*\$\$",
                "$$", md)
    # ② 文献表**先**转成带编号的正文，再剥剩下的 `:::`（table 环境那些）。
    #    主路径是 `latex_preprocess._rewrite_bibliography` 打好的
    #    `@@BIBn@@` 标记（一条一段由我们自己保证）；
    #    `_format_bibliography` 是兜底 —— 万一文献表没被重写（没有
    #    `\bibitem`），至少还给个带标题的参考文献段，别让读者看到
    #    一堆没有编号、也没有标题的裸段落。
    md = re.sub(r"(?m)^BIBSTART[ \t]*$", "## References\n", md)
    md = re.sub(r"(?m)^@@BIB(\d+)@@[ \t]*", r"[\1] ", md)
    md = re.sub(r"(?m)^BIBEND\s*$", "", md)
    md = _format_bibliography(md)
    md = re.sub(r"^\s*:::.*$", "", md, flags=re.M)
    md = re.sub(r"^(#{1,6}\s+.*?)\s*\{#[^}]*\}\s*$", r"\1", md, flags=re.M)
    # ⚠⑥ **死锚点**：`\ref{}` 被 pandoc 转成 `[2](#Literature Review)`，
    #   而 `{#Literature Review}`（`\label{}`）在上面一步已经剥掉 ⇒
    #   这个链接点了没反应。论文正文里的章节交叉引用不需要可点，
    #   留个链接外观反而让人以为是坏的。⇒ 拆成纯文字。
    #   实测 11 处，且**只**动 `#` 开头的（真外链必须留着）。
    #   ⚠⚠ 开括号必须**未被转义**：`(?<!\\)\[`。
    #   pandoc 会把字面方括号转义成 `\[2\]`，而 markdown 的标签语法**允许**跨
    #   （`[a [b] c](x)` 是合法标签）⇒ 一旦不管转义，这条规则会从正文里的
    #   `\[2\]` 一直吃到几百字符外的 `](#sec)`，把中间整段文字换掉。
    #   实测：'Body ... \[2\] ... Section [1](#sec)' → 被吃成 'Body ... \2\] ... Section [1'
    md = re.sub(r"(?<!\\)\[((?:[^\]\\\n]|\\.)+)\]\(#[^)\n]*\)", r"\1", md)
    # ⚠ 链接拆掉后**属性袋还挂着**：pandoc 吐的是
    #   `[2](#Literature Review){reference-type="ref" reference="Literature Review"}`
    #   ⇒ 只拆链接会留下 `{reference-type=…}` 显示在正文里。
    md = re.sub(r'\{reference-type="[^"]*"(?:\s+reference="[^"]*")*\}', "", md)
    # ④ 先剥属性，再把「只剩命令」的 raw span 展开
    md = re.sub(r"`\{=latex\}", "`", md)
    md = re.sub(r"`(\\[A-Za-z]+(?:\s*\{[^`]*?\})?)`", r"\1", md)
    # ⚠ `\cite{...}`：**解不出编号**（本机没有 .bbl/arXiv 包里也不带）。
    #   ⇒ 不能静默删掉 —— 删了句子读起来「本来就没引用」，那是**误导**。
    #   用 LaTeX 自己的惯例 `[?]` 标记「这里有个引用但丢了」，
    #   用户一眼能看出缺了东西，而不是以为原文就没引。
    md = re.sub(r"\\cite[a-zA-Z]*\s*(?:\[[^\]]*\])*\s*\{[^{}]*\}", "[?]", md)
    md = re.sub(r"\[\?\](?:\s*\[?\]?)+", "[?]", md)
    md = re.sub(r"\[@([A-Za-z0-9_:+-]+)(?:;\s*@?[A-Za-z0-9_:+-]+)*\]", r"", md)
    # ⑤ 行尾**孤立的**反斜杠。`\title{X\\}` 里的 `\\` 是 LaTeX 换行，
    #    pandoc 折成 markdown 后变成行尾一个 `\` —— 界面上标题末尾挂着个
    #    反斜杠（实测 `…Ad-hoc Networks\`）。⚠ 只动「前面不是 `\` 也不是 `$`」
    #    的那一个，避免碰掉 `\\` 与 `$$`。
    md = re.sub(r"(?<![\\$])\\$", "", md, flags=re.M)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip() + "\n"


def run(args: argparse.Namespace) -> int:
    pandoc = find_pandoc()
    if not pandoc:
        print("✗ 没找到 pandoc。装法：pip install pypandoc_binary", file=sys.stderr)
        return 2

    files = sorted(PAPERS.glob("*.txt"))
    if args.paper_id:
        白 = set(args.paper_id)
        files = [f for f in files if f.stem in 白]
    if args.limit:
        files = files[: args.limit]
    if not files:
        print("没有匹配的抽取件", file=sys.stderr)
        return 1

    ok = skipped = failed = 0
    for i, f in enumerate(files, 1):
        m = ARXIV_FILE.match(f.name)
        if not m:
            skipped += 1
            print("[%d/%d] 跳过 %s（认不出 arXiv 编号）" % (i, len(files), f.name))
            continue
        aid = m.group(1)
        blob, why = fetch_eprint(aid, args.timeout, args.total_budget)
        if not blob:
            skipped += 1
            print("[%d/%d] 跳过 %s：%s" % (i, len(files), aid, why))
            continue
        if blob[:2] not in (b"\x1f\x8b", b"PK") and blob[:4] != b"%PDF":
            skipped += 1
            print("[%d/%d] 跳过 %s：不认识的格式（前 4 字节 %r）"
                  % (i, len(files), aid, blob[:4]))
            continue
        if blob[:4] == b"%PDF":
            skipped += 1
            print("[%d/%d] 跳过 %s：是纯 PDF 投稿（无 LaTeX 源）"
                  % (i, len(files), aid))
            continue
        got = extract_main_source(blob)
        if not got:
            skipped += 1
            print("[%d/%d] 跳过 %s：包里没有 .tex" % (i, len(files), aid))
            continue
        tex, main_name, n_in = got
        try:
            pre, _n = preprocess(tex)
        except ValueError as e:
            # 数学区里有不认识的宏 ⇒ 宁可失败也不产出错的公式
            skipped += 1
            print("[%d/%d] 跳过 %s：%s" % (i, len(files), aid, e))
            continue

        import pypandoc
        # ⚠⚠ 位置参数顺序是 `convert_text(source, to, format, ...)`：
        #   写成 `convert_text(pre, "latex", "markdown")` 是 **to=latex / format=markdown**
        #   ⇒ 实际在做 markdown→latex，产出的是**原样的 .tex**。
        #   而且它**不报错**、还会报一个看着很正常的字符数 ——
        #   实测把整篇写成了 `\documentclass ... \section{...}`，
        #   而脚本打印「✓ 24861 → 28355」。⇒ 一律用关键字参数。
        try:
            md = pypandoc.convert_text(
                pre, to="commonmark_x", format="latex", extra_args=[
                    "--wrap=none", "--markdown-headings=atx"])
        except Exception as e:                       # noqa: BLE001
            failed += 1
            print("[%d/%d] ✗ %s：pandoc 失败 %s" % (i, len(files), aid, e))
            continue
        md = postprocess_md(md)

        # 自证：产出必须**不是** LaTeX。位置参数写反时它安静地通过，
        # 所以在这里挡一道 —— 判据要能抓到「产物形状反了」这种失败。
        if "\\documentclass" in md or "\\begin{document}" in md:
            failed += 1
            print("[%d/%d] ✗ %s：产出仍是 LaTeX（转换方向反了？）"
                  % (i, len(files), aid))
            continue

        old_raw = f.read_text(encoding="utf-8", errors="replace")
        ok_replace, why = may_replace(old_raw, md, args.max_shrink)
        if args.force:
            ok_replace, why = True, "--force：跳过全部闸门"
        if not ok_replace:
            # 与 `reextract_pdfs` 共用同一道闸：**两条路线都只允许保真度单调上升**，
            # 否则先跑哪条决定界面上有没有公式，而这件事不该取决于调度顺序。
            skipped += 1
            print("[%d/%d] 跳过 %s：%s（要覆盖请显式 --force）" % (i, len(files), aid, why))
            continue

        old = len(old_raw)
        n_math = md.count("$$") // 2 + len(re.findall(r"(?<!\$)\$[^$\n]+\$(?!\$)", md))
        print("[%d/%d] ✓ %s  %d → %d 字符，约 %d 处公式（主文件 %s，展开 \\input %d 个；%s）"
              % (i, len(files), aid, old, len(md), n_math, main_name, n_in, why))
        if args.apply:
            if args.backup:
                # ⚠ 同 `reextract_pdfs`：原来「`.bak2` 存在就不备份」⇒ 重跑时
                #   备份静默消失，「我留了备份」与磁盘事实相反。改成顺延编号。
                next_backup_path(f, ".bak2").write_bytes(f.read_bytes())
            f.write_text(md, encoding="utf-8")
        ok += 1
        time.sleep(args.delay)

    print("\n成功 %d / 跳过 %d / 失败 %d" % (ok, skipped, failed))
    print("已写盘" if args.apply else "未写盘（没给 --apply）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """单独抽出来，是为了让**默认值可被测**。

    2026-10-06 实测：`fetch_eprint` 的 5 条判据全都**显式传** `total_budget`，
    于是「把 CLI 默认值改成 3600s」这个变异一条都没打红 ——
    而全库 834 篇跑的就是**默认值**。
    ⇒ 默认值不在参数构造里就没法被断言，只能靠人记得它是 60。
    """
    ap = argparse.ArgumentParser(description="从 arXiv LaTeX 源抽全文（默认不写盘）")
    ap.add_argument("--paper-id", action="append", help="只处理指定论文（可重复）")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 篇")
    ap.add_argument("--apply", action="store_true", help="真的写入")
    ap.add_argument("--backup", action="store_true", help="覆盖前另存 .txt.bak2")
    ap.add_argument("--timeout", type=int, default=40,
                    help="单次 socket 操作超时（秒）")
    ap.add_argument("--total-budget", type=float, default=60.0,
                    help="单篇下载的总时限（秒）。`--timeout` 只管单次 socket 操作，"
                         "慢滴流量下 `read()` 永不超时 ⇒ 全库串行跑会被单篇拖死，"
                         "这个上限把它变成有界（默认 60s）")
    ap.add_argument("--max-shrink", type=float, default=0.15,
                    help="字符数掉超过这个比例就拒绝写入（默认 15%%）")
    ap.add_argument("--force", action="store_true",
                    help="跳过字符数闸与保真度闸，明知会变差也写（默认不写）")
    ap.add_argument("--delay", type=float, default=1.0)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    if a.apply and not a.backup:
        print("⚠ 没有 --backup：--apply 会直接覆盖且不留备份")
    return run(a)


if __name__ == "__main__":
    raise SystemExit(main())