"""DPR（daily-paper-reader）→ 本助手论文库的适配层。

2026-09-20 实地核对 /Users/zhourui/code/daily-paper-reader 的结论：

每篇论文实际落盘的东西（全库 1153 篇，59 个日目录）：
    docs/papers/YYYY/MM/DD/<arxiv_id>-<slug>.md    30KB  frontmatter + LLM 分析
    docs/papers/YYYY/MM/DD/<arxiv_id>-<slug>.txt   55KB  全文（markdown）
    docs/assets/figures/arxiv/<arxiv_id>/fig-*.webp      已抽取的图（993 篇有）

三条与既有代码冲突的事实：

1. **DPR 不存 PDF**（全库 0 个 .pdf）。frontmatter 的 `pdf:` 只是 arXiv 链接。
   本仓 `indexer/pipeline.py` 的 `index_pdf()` 与 skills 的 pdf_parser /
   OCR / 表格抽取对这批语料都用不上；实测从 arXiv 现下现解一篇要 181s，
   而 DPR 本地已有等长全文（55KB vs 解析出 53KB）——迁移不该走 PDF。

2. **`db/migrate.py` 期待的字段与 DPR 实际产出不匹配**。它读
   `data/dpr_papers.jsonl`（该文件不存在），期望 abstract / citation_count /
   pdf_path；DPR 给的是 tldr / score / pdf(url)。抽象与 TLDR 语义不同，
   引用数 DPR 根本没有。

3. **筛选已经在 DPR 侧做过了**：每篇有 LLM 相关性打分 `score`，`data/delete-candidates.txt`
   列出的 233 篇 score < 0.8 的论文**已从论文库删除**——实测现存 1152 篇的
   score 最小值正好是 0.8。所以本仓要决定的不是"怎么筛"，而是
   "是否信任 DPR 的筛选口径"（见 chunk_source 的 docstring）。
"""
from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from db.indexer.paper_schema import upsert_paper_meta_fts
from db.fts_shape import fts_insert_chunk, fts_delete_paper  # noqa: E402

# DPR 论文库根目录（与 assistant/ 平级）
DEFAULT_DPR_ROOT = Path(__file__).resolve().parents[2] / "daily-paper-reader"
PAPERS_SUBDIR = Path("docs/papers")
FIGURES_SUBDIR = Path("docs/assets/figures/arxiv")

# 源文本本地化后的落盘根（相对 core.paths.data_root()）
LOCAL_PAPERS_SUBDIR = "papers"

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def local_papers_root() -> Path:
    """应用自有的论文源存储根：``<data_root>/papers``。

    **为什么需要它（2026-10-01 实测）**：
    导入前，应用只存派生物（papers/chunks/FTS），源文本一直**留在仓库外**的
    ``../daily-paper-reader``（110MB .txt + 38MB .md）。后果是：

      - 源目录一挪/一删，索引就成了**只能读不能修的孤儿**：
        还能检索、还能带引用回答，但没法重新分块、没法拿回原文核对；
      - 打包版 .app 完全不自带语料（实测 dist 里的库是空的）；
      - 改切块器后想重跑索引，发现源已经没了。

    库本体只有 17MB，而源文本 148MB —— 相对磁盘占用可以忽略
    （实测可用 695GB），所以「复制进来」是划算的。
    """
    from core.paths import data_path  # 延迟导入：scripts 会被单独调用
    return data_path(LOCAL_PAPERS_SUBDIR)


def _safe_local_name(pid: str) -> str:
    """把 paper_id 变成可安全用作文件名的形式。

    ⚠ 2026-10-01 实测踩到的坑：paper_id **可以含斜杠** ——
    bioRxiv 走 DOI 形式，id 就是 `10.1101/2025.11.14.688412v3`。
    直接 `root / (pid + ".txt")` 会把它当成 `10.1101/` 子目录，
    父目录不存在 → copy 抛错 → **静默记成 local_missing**，
    看起来像「源不存在」，实际是文件名非法。
    5 篇试跑里 2 篇栽在这上面（都是 bioRxiv）。

    做法：非法字符全换成 `_`；**只要发生了替换就追加原始 id 的短哈希** ——
    否则 `a/b` 与 `a_b` 两种 id 会映射到同一个文件名而互相覆盖。
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", pid)
    if cleaned != pid:
        import hashlib
        digest = hashlib.sha1(pid.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        cleaned = "%s.%s" % (cleaned[:80], digest)
    return cleaned


def localize_source(pid: str, md_path: Path,
                    files: Optional[Dict[str, Optional[Path]]] = None,
                    dest_root: Optional[Path] = None) -> Dict[str, Any]:
    """把一篇论文的源文本复制进应用自有存储。

    返回（键会原样进 meta_json）::

        {"local_txt": "...|None", "local_md": "...|None",
         "local_missing": ["txt"], "local_bytes": 78123}

    三条硬要求：

    1. **幂等**。`ingest_dpr` 是可重复执行的，第二次跑不该把 110MB 重写一遍。
       目标已存在且**尺寸一致**就跳过 —— 尺寸是最便宜的内容指纹，
       这里不需要算哈希。
    2. **原子写**。先写 ``.tmp`` 再 ``replace``：中途被 kill 时
       目标位置要么是完整的旧文件、要么根本不存在，**不会留下半截**。
       直接 ``shutil.copy`` 到目标的话，崩溃会在库里留下一个
       「本地源已就位」但内容被截断的文件，比没有更糟。
    3. **源缺失时不失败**，而是把缺的那个如实记进 ``local_missing``。
       DPR 根目录可能已经没了 —— 那时 ingest 仍应完成（派生数据还能用），
       并由 doctor 报告「多少篇的本地源缺失」，而不是在这里抛异常。
    """
    root = Path(dest_root) if dest_root is not None else local_papers_root()
    out: Dict[str, Any] = {"local_txt": None, "local_md": None,
                           "local_missing": [], "local_bytes": 0}
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        # 存储不可写（只读介质 / 权限）时不能让整次导入挂掉
        out["local_missing"] = ["txt", "md"]
        out["local_error"] = "%s: %s" % (type(e).__name__, e)
        return out

    if files is None:
        files = paper_files(md_path)

    stem = _safe_local_name(pid)
    for key, src in (("txt", files.get("txt")), ("md", files.get("md"))):
        dest = root / ("%s.txt" % stem if key == "txt" else "%s.md" % stem)
        out["local_%s" % key] = dest.as_posix()
        if src is None or not Path(src).is_file():
            out["local_missing"].append(key)
            continue
        try:
            size = Path(src).stat().st_size
            if not (dest.is_file() and dest.stat().st_size == size):
                tmp = dest.with_suffix(dest.suffix + ".tmp")
                shutil.copyfile(str(src), str(tmp))
                tmp.replace(dest)          # 原子替换
            out["local_bytes"] += size
        except OSError as e:
            out["local_missing"].append(key)
            out.setdefault("local_error", "%s: %s" % (type(e).__name__, e))
    return out



def _scalar(raw: str) -> Any:
    """最小标量解析：`"quoted"` / `'quoted'` 去引号、`[a, b]` 拆成列表，其余原样。

    单引号必须一起剥：实测 20 篇的 `date: '2026-07-13'` 带单引号，不剥的话
    `re.match(r"(\\d{4})", date)` 匹配不上 → papers.year 直接 NULL（实测 19 篇）。
    """
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    if raw.startswith("[") and raw.endswith("]"):
        return [x.strip().strip('"') for x in raw[1:-1].split(",") if x.strip()]
    return raw


def parse_frontmatter(md_path: Path) -> Dict[str, Any]:
    """读取 DPR 论文 .md 的 YAML frontmatter。

    只用最小解析（不引入 PyYAML 依赖）：顶层的 `key: value` 与
    `key: "quoted value"` / `key: 'quoted value'`、`key: [a, b]`。值里的多行
    JSON 字符串原样保留。

    **支持一层嵌套**（实测去重后 834 篇全部有 `categories` 块且至少一个子键
    非空）——DPR 把分类信息放在 `categories:` 下面，而它的子键值本身又可能是
    列表：

        categories:
          venue: []
          task:
            - vision
            - agent
          method: []
          type:
            - benchmark

    旧实现「跳过所有缩进行」是因为只关心顶层键；结果 `categories` 恒为空串、
    task/method/type 根本没被解析出来（论文库要按任务/方法分类浏览就废了）。
    现在空值顶层键会开启一个嵌套块，两种子形态都吃：`key: value`（含
    `key: [a, b]`）进 dict，缩进更深的 `- item` 进 list；没有子项时退回空串。

    **向后兼容的三条边界**（都有既有测试守着，见 tests/test_dpr_source.py）：
      1. 顶层键**已有值**时，后续缩进行仍被忽略 → YAML 折行的 `title`/`tldr`
         依旧只拿到首行（`test_multiline_yaml_title_is_joined` 明确断言
         `"Information Seeking" not in meta["title"]`），`full_title` 的续行拼接
         逻辑不受影响；
      2. 顶层键**无值**且无缩进子项时，仍是空串（如 `wiki_compiled:` 后接空行）；
      3. 缩进块内的续行（非 `- `、非 `key: value`）一律忽略。
    """
    text = md_path.read_text(encoding="utf-8", errors="replace")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}
    meta: Dict[str, Any] = {}
    block_key = ""        # 正在收集子项的顶层键（空 = 没有开着的嵌套块）
    block: Any = None     # dict 或 list
    sub_key = ""          # dict 块里"空值 → 下挂列表"的子键
    for line in m.group(1).splitlines():
        if not line.strip():
            continue
        if line[0].isspace():
            if not block_key:
                continue  # 没有嵌套块在等着 = YAML 折行续行，按旧行为忽略
            item = line.strip()
            if item.startswith("- "):
                val = _scalar(item[2:].strip())
                if isinstance(block, list):
                    block.append(val)
                elif sub_key:
                    if not isinstance(block.get(sub_key), list):
                        block[sub_key] = []
                    block[sub_key].append(val)
                elif not block:
                    block = [val]      # 整个块只有列表项（related_papers 那种）
            elif isinstance(block, dict) and ":" in item:
                k, _, raw = item.partition(":")
                k, raw = k.strip(), raw.strip()
                sub_key = "" if raw else k
                block[k] = _scalar(raw)
            continue
        # 顶层行：先给上一个嵌套块收尾
        if block_key:
            if block:
                meta[block_key] = block
            block_key, block, sub_key = "", None, ""
        if ":" not in line:
            continue
        key, _, raw = line.partition(":")
        key, raw = key.strip(), raw.strip()
        if not raw:
            meta[key] = ""    # 占位；收尾时若有子项会被真值替换
            block_key, block, sub_key = key, {}, ""
        else:
            meta[key] = _scalar(raw)
    if block_key and block:
        meta[block_key] = block
    return meta


def _as_list(val: Any) -> list:
    """把 frontmatter 的值归一成字符串列表（标量 / 列表 / 空都吃）。"""
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val or "").strip()
    return [s] if s else []


def _score_num(raw: Any) -> Optional[float]:
    """把 DPR frontmatter 里的 `score` 归一成 ``float`` 或 ``None``。

    ## 为什么必须在这里归一（2026-10-08 实测真库 18698 篇）

    实测 `typeof(json_extract(meta_json,'$.score'))`：

        {'null': 17912, 'text': 786}      ← **786 篇全是 text，没有一个 REAL**

    即 DPR 那边 frontmatter 写的是 `score: '0.8'`（**带引号**），
    `_scalar` 原样透传 ⇒ 落库变成 JSON 字符串 `"0.8"`。

    ## 后果不是"显示难看"，是排序直接错

    `app/backend/library.py::_order_by` 的 `sort=score` 写的是

        ORDER BY json_extract(meta_json, '$.score') DESC

    SQLite 对 **TEXT 排字典序**，于是库里两个分制混排成（实测真库）：

        字典序 DESC: 9.0, 8.0, 7.0, 6.0, **10.0**, 1.0, 0.95, …
        数值   DESC: **10.0**, 9.0, 8.0, 7.0, 6.0, 1.0, 0.95, …

    ⇒ 用户点「评分」排序，**满分的排在 6 分后面**，而界面上显示的是
    转成 float 之后的 `10.0` —— **看到的数与排序依据不是同一个量**。

    ⚠ 与它同族的既有处理：`library.py:1097` 已经认定 `score` 量纲不统一
    （0-1 分制 356 篇 / 1-10 分制 430 篇），但那治的是**列的含义**，
    治不了**列的类型** —— 那一处只加 `score_scale` 标记。

    ## 为什么是 float 而不是保留原字符串

    - 数值在 SQLite 里可比、可 CAST、可聚合，字符串三者全不能；
    - 量纲混排（0-1 与 1-10）是**上游 DPR 改过评分制**造成的，
      本仓无法也不该替它归一 —— 那是 `score_scale` 的活。
      本函数只保证**类型**统一，不碰取值。

    ⚠ 转换失败一律给 `None`（而不是 0.0）：0.0 会被当成"真的 0 分"
    参与排序并显示在界面上，而"读不出分数"是另一件事。

    ⚠⚠ **还要挡 `nan` / `inf`**（判据实测抓到的，原实现漏了）：
    `float("nan")` 与 `float("inf")` **不抛异常**，所以 `except ValueError`
    根本拦不住它们。而 NaN 落库后：
      · SQLite 存成 NULL（`typeof` 报 null），排序时被当"没有分数"；
      · Python 侧 `nan == nan` 为 False，会一路毒化下游比较；
      · 界面上显示成 `nan`。
    ⇒ 一律 `math.isfinite` 不过关就给 `None`。
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw) if not isinstance(raw, str) else float(raw.strip())
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def categories_of(meta: Dict[str, Any]) -> Dict[str, list]:
    """取 `categories:` 下的 task/method/type/venue，统一成 {键: [值]}。

    旧版解析器拿不到嵌套内容，这里对「没有 categories」的 frontmatter 一律
    返回 {}，调用方不必再判空两次。
    """
    cat = meta.get("categories")
    if not isinstance(cat, dict):
        return {}
    return {str(k): _as_list(v) for k, v in cat.items()}


def paper_id_of(md_path: Path, meta: Dict[str, Any]) -> str:
    """论文标识。优先从 frontmatter 的 `pdf` URL 解析（权威），回退到文件名首段。

    arXiv:   https://arxiv.org/pdf/2608.14945v1                        → 2608.14945v1
    bioRxiv: https://www.biorxiv.org/content/10.64898/2026.07.13.738284v1.full.pdf
                                                                      → 10.64898/2026.07.13.738284v1

    为什么不能只切文件名：非 arXiv 来源的命名形如
    `biorxiv-10-64898-2026-07-13-738284-v1-<slug>.md`，id 与 slug 都用 `-` 分隔，
    切不出边界（实测 1152 篇里有 2 篇 bioRxiv，直接切会得到 "biorxiv"）。
    """
    url = str(meta.get("pdf") or "")
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([^/?#]+?)(?:\.pdf)?$", url)
    if m:
        return m.group(1)
    m = re.search(r"biorxiv\.org/content/(.+?)(?:\.full)?(?:\.pdf)?$", url)
    if m:
        return m.group(1)
    return md_path.stem.split("-", 1)[0]


def iter_papers(dpr_root: Path = DEFAULT_DPR_ROOT) -> Iterator[Tuple[Path, Dict[str, Any]]]:
    """遍历 DPR 论文库，产出 (论文 .md 路径, frontmatter)。"""
    for md_path in sorted((dpr_root / PAPERS_SUBDIR).glob("*/*/*/*.md")):
        meta = parse_frontmatter(md_path)
        if meta:
            yield md_path, meta


def paper_files(md_path: Path, meta: Optional[Dict[str, Any]] = None,
                dpr_root: Path = DEFAULT_DPR_ROOT) -> Dict[str, Optional[Path]]:
    """给一篇 DPR 论文，定位它的三种产物（正文 .md / 全文 .txt / 图目录）。"""
    # 图目录与论文 ID 同名（含版本号，实测 docs/assets/figures/arxiv/2608.14945v1/）；
    # bioRxiv 论文没有图目录。
    aid = paper_id_of(md_path, meta or {})
    fig_dir = dpr_root / FIGURES_SUBDIR / aid
    return {
        "md": md_path,
        "txt": md_path.with_suffix(".txt"),
        "figures": fig_dir if fig_dir.is_dir() else None,
    }


# ─────────────────────────────────────────────────────────────────────────
# 入库策略：一篇论文 ⇒ 一张「知识卡」⇒ 恰好 1 个 chunk
#
# 2026-09-20 实测（全量 1152 篇，用 indexer 的真实读路径 PaperRetriever 回测）：
#
#   文本源             chunk 数    distinct@5   central@5   MRR     recall
#   ---------------------------------------------------------------- 20 条真实查询
#   .txt 全文           8575        43           14         0.592   0.059
#   .md 正文（原样）      1095        62           25         0.631   0.106
#   .md 正文 + 卡片       1225        62           25         0.669   0.106
#   卡片（本文所选）       834        65           25         0.686   0.106
#   标题 + 卡片           834        65           28         0.701   0.119   ← 最优
#
# central/MRR 用「标题里含该词」当 ground truth（与入库文本无交集，故无循环论证）。
#
# 三条结论：
#  1. **不能只入 .txt**：中文主题词只存在于 .md（实测"信用分配" 156 篇命中 .md、
#     0 篇命中 .txt；"奖励塑形" 50/0；"世界模型" 63/0）。纯英文语料下中文查询
#     的 FTS 命中数恰好为 0——而本 App 是中文优先（中文系统提示、中文 UI）。
#  2. **卡片 > 正文**：卡片是「中文结构化字段 + 原文英文摘要」的双语混合体，
#     两种语言的查询都能命中；正文虽双语，但 6.6KB 的长度被 BM25 长度归一化惩罚。
#  3. **卡片天然 1 篇 1 块**：median 1935 字符、max 4930 < chunker 的 8192，
#     所以 top-k 不会出现同一篇占两个槽位（.txt 方案实测 top-4 会被同一篇吃掉
#     2-3 个槽）。RAG_TOP_K=4 是 chunk 数而非论文数（chat.py:51），这一点直接
#     决定用户看到 4 篇还是 1 篇。
#
# 引用核查（B1）不靠索引：卡片的 meta_json 里存了 .txt 的绝对路径，核查时按需
# 打开原文比对，不必把 91MB 全文灌进索引。索引负责「找得到」，磁盘负责「核得实」。
#
# 关于筛选：**不再收窄**。DPR 已按 score >= 0.8 删过一轮；实测再按 score>=1.0
# 砍掉 460 篇（占 40%）会让 recall 从 0.143 掉到 0.130、MRR 从 0.852 掉到 0.767
# ——因为 score 与主题相关性不同序（StarBench 这种正对口的基准论文 score 只有
# 0.85，而一篇冷门 sim-to-real 是 0.80）。按 section=="deep" 收窄也不可行：
# `section` 只存在于单日汇总 papers.meta.json（实测只有 25 篇），对另外 1127 篇
# 根本无法判定。
# ─────────────────────────────────────────────────────────────────────────

CARD_MIN_CHARS = 200  # 低于此值视为无效产物（实测全库最小 505，故实际不跳过任何一篇）

_CARD_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("tldr", "TLDR"),
    ("motivation", "研究动机"),
    ("method", "方法"),
    ("result", "结果"),
    ("conclusion", "结论"),
)

# 正文里的英文摘要小节（DPR 的 .md 正文带原文 Abstract，1149/1152 有）
_ABSTRACT_HEAD_RE = re.compile(r"^#{1,3}[ \t]*Abstract[ \t]*$", re.M)
_NEXT_HEADING_RE = re.compile(r"^#{1,3}[ \t]+\S", re.M)
# figures_json / formulas_json 里混了 C0 控制符，落到 SQLite TEXT 前先清掉
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def full_title(md_path: Path, meta: Dict[str, Any]) -> str:
    """取完整标题。

    `parse_frontmatter` 对**标量**顶层键仍是逐行解析、遇到缩进行就跳过，所以
    被 YAML 折行的标题只拿到第一行——实测 1152 篇里有 174 篇标题被截断（如
    `'StarBench: ... Decision-Making`，丢了 "and Information Seeking"），
    而标题经 chat.js 的出处徽章与 chat.py 的提示词直接给用户看。
    这里只针对 title 这一个键做续行拼接，其余键不动。
    """
    text = md_path.read_text(encoding="utf-8", errors="replace")
    m = _FRONTMATTER_RE.match(text)
    if m:
        lines = m.group(1).splitlines()
        for i, line in enumerate(lines):
            if not line.startswith("title:"):
                continue
            raw = line[len("title:"):].strip()
            if raw[:1] in ("'", '"'):
                quote = raw[0]
                # 引号在本行内闭合 → 直接用；否则把后续缩进行并进来
                if not (len(raw) > 1 and raw.endswith(quote)):
                    buf = [raw]
                    for nxt in lines[i + 1:]:
                        if not nxt or not nxt[0].isspace():
                            break  # 缩进结束（注意：frontmatter 里的嵌套列表项在列 0，不能误并）
                        buf.append(nxt.strip())
                        if nxt.rstrip().endswith(quote):
                            break
                    raw = " ".join(buf)
                raw = raw.strip(quote).strip()
            raw = re.sub(r"\s+", " ", raw).strip()
            if raw:
                return raw
    # 回退：parse_frontmatter 已支持嵌套，理论上 title 也可能是 dict —— 只收标量
    for key in ("title", "title_zh"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def abstract_en(md_path: Path) -> str:
    """从 .md 正文抓原文英文摘要（`## Abstract` 小节，到下一个标题为止）。

    这是卡片里唯一的英文原文，也是英文查询能命中中文语料的桥。
    """
    text = md_path.read_text(encoding="utf-8", errors="replace")
    m = _FRONTMATTER_RE.match(text)
    body = text[m.end():] if m else text
    h = _ABSTRACT_HEAD_RE.search(body)
    if not h:
        return ""
    rest = body[h.end():]
    nxt = _NEXT_HEADING_RE.search(rest)
    return (rest[:nxt.start()] if nxt else rest[:8000]).strip()


def chunk_source(md_path: Path, meta: Dict[str, Any]) -> Optional[str]:
    """入库文本 = 「标题 + 中文结构化字段 + 原文英文摘要」，或 None 表示跳过。

    返回的字符串会被 `indexer.chunker.chunk_text` 按 8192 字符切块。实测这张
    卡片 median 1935 / max 4930 字符 ⇒ **每篇恰好 1 个 chunk**，这正是我们要的
    检索粒度：RAG_TOP_K=4 是 chunk 数，1 篇 1 块才能让 4 个槽位给出 4 篇不同
    论文。切块器不可控（chunk_text 只按 8192 合并段落、不管语义边界），所以
    「粒度」这件事只能在返回什么文本上做文章——这也是为什么不返回正文：正文
    median 6608 字符，414/1152 篇超 8192 会裂成 2 块，一篇就会占掉两个槽位。

    为什么不入 .txt：中文命中率为 0（见文件顶部实测表），且 91MB 全文会把
    chunk 数从 834 拉到 8575，top-k 被同一篇论文的多个 chunk 占满。原文比对
    改由 meta_json 里存的 .txt 路径按需打开（见 ingest_dpr）。
    """
    parts = [full_title(md_path, meta)]
    for key, label in _CARD_FIELDS:
        val = str(meta.get(key) or "").strip()
        if val:
            parts.append("%s\n%s" % (label, val))
    ab = abstract_en(md_path)
    if ab:
        parts.append(ab)
    card = _CONTROL_RE.sub(" ", "\n\n".join(p for p in parts if p))
    card = re.sub(r"\n{3,}", "\n\n", card).strip()
    if len(card) < CARD_MIN_CHARS:
        return None  # 产物残缺（正文缺失/frontmatter 解析失败），宁缺勿滥
    return card


def iter_unique_papers(
    dpr_root: Path = DEFAULT_DPR_ROOT,
) -> Iterator[Tuple[Path, Dict[str, Any]]]:
    """遍历去重后的论文，产出 (md 路径, frontmatter)。**入库必须走这个函数。**

    `iter_papers` 会产出 1152 个文件，但只有 834 个不同论文 id：DPR 把一篇论文
    的 .md 复制进后续每个日目录，158 个 id 各有 2-8 份拷贝（如 2607.17560v1 横跨
    2026/07/21-28）。papers.id 是主键且 migrate 用 ON CONFLICT(id) DO UPDATE，
    不去重就会静默折叠、而且先入的会被后入的覆盖。实测这 158 个 id 的卡片两两
    都不同，所以"留哪一份"是个真选择：

    1. 优先 .txt 同期产物是完整全文的拷贝（实测 2607.17560v1 有 7 份 600KB 的
       .txt，唯独最晚的 07/28 那份是 208 字节的抓取失败残骸——"取最新"会正好
       挑中它，让引用核查指向一个空文件）；
    2. 同条件再取最新日目录（DPR 自己「向前拷贝」的语义 = 最新即当前版本）。
    """
    groups: Dict[str, Tuple[str, Path, Dict[str, Any]]] = {}
    for md_path, meta in iter_papers(dpr_root):
        pid = paper_id_of(md_path, meta)
        txt = md_path.with_suffix(".txt")
        intact = txt.exists() and txt.stat().st_size >= 1000
        key = ("%d|%s" % (1 if intact else 0, md_path.as_posix()))
        prev = groups.get(pid)
        if prev is None or key > prev[0]:
            groups[pid] = (key, md_path, meta)
    for pid in sorted(groups):
        _, md_path, meta = groups[pid]
        yield md_path, meta


def ingest_dpr(conn, dpr_root: Path = DEFAULT_DPR_ROOT, embed: bool = True,
               limit: Optional[int] = None, progress=None,
               localize: bool = True,
               local_root: Optional[Path] = None) -> Dict[str, int]:
    """把 DPR 语料写进本仓论文库（papers + chunks + chunks_fts [+ embeddings]）。

    `chunk_source` 只负责「喂什么文本」；写入顺序受 schema 外键约束，必须
    papers → chunks → chunks_fts，且 chunks_fts 要过 cjk_segment（search.py 的
    查询侧同样按字切分，两侧必须一致，否则中文短语匹配失效）。这里照抄
    `indexer/pipeline.py:index_pdf` 的既成约定（含「先删后插」保证幂等）。

    `localize=True`（默认）会顺手把源文本复制进 `data_root()/papers/`，
    让论文库不再依赖仓库外的 DPR 语料目录 —— 见 `localize_source` 的
    docstring。关掉它就退回旧行为（只存派生物）。

    papers 表的列映射（字段语义见 `to_record` 的 docstring）：

        title    ← full_title()（含折行拼接，比 meta["title"] 完整）
        abstract ← tldr（**LLM 生成的二手中文总结，不是作者原文摘要**），
                    同时在 meta_json 里打 `abstract_is_tldr: true`；作者原文
                    英文摘要在 chunk 文本里（chunk_source 会拼进去），全文
                    路径见 meta_json["dpr_txt"]，所以不往 meta_json 里再抄一份
        year     ← frontmatter date 的前 4 位
        venue    ← categories.venue（实测几乎全空）
        url      ← frontmatter pdf（DPR 不存本地 PDF，pdf_path 留空）
        source   ← frontmatter source（arxiv / biorxiv / …），**不写死 'dpr'**：
                    旧实现一律写 'dpr'，把「这篇来自 arXiv 还是 bioRxiv」这条
                    信息丢掉了，而 paper_id_of 正是因为 bioRxiv 才需要特殊解析
        title_zh / categories / authors → papers 表没有对应列，进 meta_json

    `progress` 是可选回调 progress(papers, chunks, skipped)，给 CLI 打进度用；
    不传时沿用「每 200 篇打印一行 + commit」。
    """
    from indexer.chunker import chunk_text

    papers = chunks = skipped = 0
    localized = missing_local = 0
    embed_warned = False
    for md_path, meta in iter_unique_papers(dpr_root):
        if limit is not None and papers + skipped >= limit:
            break
        text = chunk_source(md_path, meta)
        if not text:
            skipped += 1
            continue
        pid = paper_id_of(md_path, meta)
        files = paper_files(md_path, meta, dpr_root)
        rec = to_record(md_path, meta)
        title = full_title(md_path, meta) or rec["title"]
        # 源文本本地化：复制进应用自有存储，让索引不再是「只能读不能修的孤儿」
        loc = (localize_source(pid, md_path, files, dest_root=local_root)
               if localize else {})
        if loc.get("local_bytes"):
            localized += 1
        if loc.get("local_missing"):
            missing_local += 1
        # 引用核查用的原始产物在这里留个门牌：不进索引，但要能找到
        meta_json = json.dumps({
            "dpr_md": md_path.as_posix(),
            "dpr_txt": files["txt"].as_posix() if files["txt"] else None,
            "dpr_figures": files["figures"].as_posix() if files["figures"] else None,
            "score": _score_num(meta.get("score")),
            "dpr_source": meta.get("source"),
            "date": meta.get("date"),
            "card_chars": len(text),
            # ↓ 旧版 INSERT 只写 5 列，abstract/year/venue/title_zh 全是 NULL：
            #   论文库 UI 既没法按年份筛选，也显示不出 tldr
            "abstract_is_tldr": True,
            "tldr": rec["abstract"],
            "title_zh": rec["title_zh"],
            "categories": rec["categories"],
            "authors": rec["authors"],
            # 结构化中文字段**单独存一份**。
            # 为什么不能靠反解 chunk 文本：chunk 文本是「标题 + 五段中文字段 +
            # 英文摘要」拼的，"结论" 段抓到下一个标题为止，会把 Abstract 一起
            # 吞进去（实测 2026-09-30：`conclusion` 变成
            # 「长程决策仍是瓶颈。\n\nAbstract\nThis is the English abstract...」）。
            # 前端的论文详情要按字段分开展示，存一份结构化的最省事也最准。
            "motivation": meta.get("motivation") or "",
            "method": meta.get("method") or "",
            "result": meta.get("result") or "",
            "conclusion": meta.get("conclusion") or "",
        }, ensure_ascii=False)
        if loc:
            # 合并而不是重写：上面那个字典是「引用核查要用的门牌」，
            # 这里追加的是「源文本在不在本地」。两个用途不同，别互相覆盖。
            merged = json.loads(meta_json)
            merged.update({k: v for k, v in loc.items() if v is not None})
            meta_json = json.dumps(merged, ensure_ascii=False)
        conn.execute(
            "INSERT OR IGNORE INTO papers "
            "(id, title, abstract, year, venue, url, source, meta_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (pid, title, rec["abstract"] or None, rec["year"],
             rec["venue"] or None, rec["url"], rec["source"], meta_json))
        # citation_count / added_at 故意不碰：DPR 没有引用数，别把人工修过的值抹掉
        conn.execute(
            "UPDATE papers SET title=?, abstract=?, year=?, venue=?, url=?, "
            "source=?, meta_json=? WHERE id=?",
            (title, rec["abstract"] or None, rec["year"], rec["venue"] or None,
             rec["url"], rec["source"], meta_json, pid))
        # 标题/摘要进检索的第三条腿（`papers_fts`）。这张表原来只有全量重建
        # 一个写入口 ⇒ DPR 导进来的论文标题/摘要永远进不了索引。
        upsert_paper_meta_fts(conn, pid, title, rec["abstract"] or "")
        # ⚠⚠ 2026-10-20：**先删索引、再删内容**。
        # external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
        # 先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
        # ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
        fts_delete_paper(conn, pid)
        conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))

        pieces = chunk_text(text)
        vecs = None
        if embed and pieces:
            try:
                from indexer.pipeline import _embed
                vecs = _embed([c[2] for c in pieces])
            except Exception as e:  # ollama 没起 / 没拉 bge-m3 → 退化纯 FTS
                # 只提醒一次：全量 834 篇时逐篇刷屏会把进度条冲掉
                if not embed_warned:
                    embed_warned = True
                    print("  ⚠️ embedding 不可用（%s: %s），本次降级为纯全文索引"
                          % (type(e).__name__, str(e)[:80]))
                vecs = None
        for i, (seq, section, ctext) in enumerate(pieces):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,?,?,?,?)",
                (pid, seq, ctext, section, len(ctext) // 4))
            cid = cur.lastrowid
            if vecs is not None:
                from indexer.pipeline import EMBED_MODEL, _vec_blob
                conn.execute(
                    "INSERT INTO embeddings (chunk_id, dim, vector, model) "
                    "VALUES (?,?,?,?)",
                    (cid, len(vecs[i]), _vec_blob(vecs[i]), EMBED_MODEL))
            # ⚖⚠ 2026-10-20：写入走 `db.fts_shape.fts_insert_chunk` ——
            #   它按 `chunks_fts` 的**形状**选语句（普通 / external content），
            #   并**显式给 rowid = chunk_id**（FTS 自分配的 rowid 与 chunk_id
            #   不相等 ⇒ `WHERE rowid IN (...)` 会取回**别的块**
            #   ⇒ 「精确命中」标签挂错；对齐后省 0.37 s/次）。
            #   ⚠ 中文按字分段后才能被 FTS 命中 —— 分段在助手内部做。
            fts_insert_chunk(conn, cid, ctext, pid)
            chunks += 1
        papers += 1
        if progress is not None:
            progress(papers, chunks, skipped)
        if papers % 200 == 0:
            conn.commit()
            if progress is None:
                print("  %d 篇..." % papers)
    conn.commit()
    return {"papers": papers, "chunks": chunks, "skipped": skipped,
            "localized": localized, "missing_local": missing_local}


def to_record(md_path: Path, meta: Dict[str, Any]) -> Dict[str, Any]:
    """映射成 db/migrate.py 期望的记录格式（ingest_dpr 也直接用它的字段）。

    注意字段语义差异：DPR 没有 abstract，只有 tldr（中文摘要，是 LLM 生成
    的二手总结而非作者原文摘要）——把它填进 `abstract` 会在后续引用核查里
    被当成原文摘要引用。**本层选择填**，并在 meta_json 里用
    `abstract_is_tldr: true` 显式标记，让任何消费方都能先判语义再决定怎么用；
    真要核原文时按 meta_json["dpr_txt"] 打开 .txt（作者的原文摘要已经拼在
    chunk 文本里，不必再存一份）。不填的代价更大：abstract 全 NULL 时，
    论文库列表对 834 篇里的每一篇都显示不出任何摘要，而 tldr 恰恰是这批
    语料相对普通 arXiv 元数据最有价值的部分。
    """
    year = None
    if date := str(meta.get("date") or ""):
        m = re.match(r"(\d{4})", date)
        year = int(m.group(1)) if m else None
    cats = categories_of(meta)
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        title = meta.get("title_zh") or ""   # parse_frontmatter 现在支持嵌套，title 理论上也可能是 dict
    return {
        "id": paper_id_of(md_path, meta),
        "title": title,
        "title_zh": str(meta.get("title_zh") or "").strip(),
        "abstract": str(meta.get("tldr") or "").strip(),
        "year": year,
        "venue": "; ".join(cats.get("venue") or []),  # 实测几乎全空
        "categories": cats,
        "authors": [a.strip() for a in str(meta.get("authors") or "").split(",")
                    if a.strip()],
        "url": meta.get("pdf") or "",
        "pdf_path": None,  # DPR 不存 PDF
        "citation_count": 0,  # DPR 无引用数
        "score": _score_num(meta.get("score")),
        "source": meta.get("source") or "dpr",  # arxiv / biorxiv / …，别写死
    }
