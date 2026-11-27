# -*- coding: utf-8 -*-
"""`relevance_by_embedding`：用**向量相似度**当相关性门槛。

## 为什么是向量而不是关键词匹配

事故那批「中微子磁矩 / 引力波噪声」与 `language model reasoning`
**没有共同的显著词** —— 所以关键词匹配对它们无效，而向量能抓到
「语义相关但不共享词汇」这一类。⚠ 但向量也会**误杀**
（同一个向量空间里所有论文都有一定基线相似度），所以阈值必须可调、
且默认**只报告不拦截**。

## ⚠⚠ 阈值不要拍脑袋定死

绝对相似度**因模型/语料而异**：换一个 embedding 模型，
0.62 可能完全不是这个含义。所以这里给两种口径：

1. `--rel-threshold`（绝对余弦）：简单，但**换模型就得重定**
2. `--rel-relative`（相对库内分布）：拿库里的 arXiv 论文
   作为正样本，取它们相似度的低分位数当门槛
   ⇒ 换模型时门槛自动跟着变

⚠⚠⚠ `--rel-relative 0.2` 读作「比正样本里最低的那 20% 还差就拒」。
⚠⚠⚠ **但它有个前提是错的**（2026-10-14 实测，见下）：正样本
**不是「同订阅」的论文**。`arxiv_pull.py:438-444` 取的是
`WHERE source='arxiv'` 按 `id` 倒序的**全部 40 篇** ——
即「上一次入库的 40 篇 arXiv 论文」，**与本次订阅的关键词无关**。
⚗ 真库实测这 40 篇的 meta 里**没有任何字段能回答「它属于哪个订阅」**
（40/40 的 `list_source` 都是同一个扫描任务名 `ccf_a_thu_a_2026_arxiv_scan`；
`categories` 40 条里 38 条是 tagger 的封闭词表 task/method/type）。
⇒ 要真按订阅取正样本，得先把订阅身份**落库**（`arxiv_daily` 的
`sub["name"]` 调用点上是有的，只是从没写进 meta）。

## ⚠⚠⚠ 2026-10-07 实测：**绝对阈值这条路走不通**

⚠⚠⚠⚠⚠ **下面这批分数是「只喂标题」量出来的**（2026-10-14 复核发现，
⚗ `_text_of` 实际拿的是**标题+摘要**，两者量级不同 —— 拿它当
「标题+摘要下的真实分数」会低估约 0.03–0.09）。保留原值是因为
它记录的是**当时的测量口径**，不是当前口径的真值。

真库 25 篇 arXiv 论文 vs 查询 `language model reasoning`（**仅标题**）：

```
最大 0.552 · 中位 0.464 · 最小 0.356
```

而事故那批「无关论文」（**仅标题**）：

```
中微子磁矩        0.411
引力波噪声        0.389
增强扩散语言模型   0.591   ← 该放行的
Attention Is All You Need   0.362   ← 明显该放行，却比中微子还低
```

⇒ **两个分布几乎完全重叠**（0.36–0.59 vs 0.38–0.41）。
⇒ **不是阈值定得不好，是「标题+摘要 的 bge-m3 余弦」这个信号分辨力不足。**

## ⚠⚠⚠⚠⚠ 2026-10-14 实测：**相对口径同样是恒绿的闸**（本轮推翻上一轮的结论）

上一节结尾写过「真正能work 的要么是相对口径」。
⚗⚗ **本轮实测推翻了它** —— 相对口径**不比绝对口径强，它只是换了个数**。

真实设置跑法（`--rel-relative`，正样本照 `arxiv_pull.py:438-444` 原样取，
bge-m3 @ `10.130.138.46:11434`，查询 `language model reasoning`）：

| 档 | 算出的门槛 | 离题论文拦截率 | 同主题论文误杀率 |
|---|---:|---:|---:|
| `--rel-relative 0.10` | 0.4369 | **0%**（6/6 全放行） | 0% |
| `--rel-relative 0.20` | **0.4424** | **0%**（6/6 全放行） | 0% |
| `--rel-relative 0.35` | 0.4725 | 33% | 6% |

两个分布（**全部标题+摘要**，与 `_text_of` 同形）：

```
离题（蛋白质折叠分子动力学，6 篇）  0.461 – 0.592   中位 0.498
同主题（RAG/CoT/指令微调，18 篇）   0.462 – 0.601   中位 0.526
```

⇒ ⚠⚠⚠ **门槛 0.4424 低于两个分布的最小值**（0.461 / 0.462）
⇒ 它连分布里**最差的那一篇**都拦不住 ⇒ **拦截率必然是 0**
⇒ **信号（两分布中位差 0.028）比噪声还小**：
   同批论文「只给标题 vs 标题+摘要」的分差在 **−0.077 ~ +0.094** 之间
   （无系统偏置，但**方差是信号的 3 倍**）
⇒ **两档常用值（0.1 / 0.2）下这道闸完全恒绿** ——
   比没有闸更坏，因为它让人以为「已经有相关性把关了」。

⚠⇒ **所以两条口径都不该被当成把关手段**。夜里要真拦得换信号。
⚠⚠⚠ **2026-10-14 已把三个候选都量了一遍，别再照着「听起来合理」去实现**：

| 候选信号 | 实测 AUC（551 正 / 95 负，同为 arXiv 且都带 cs.*） | 结论 |
|---|---:|---|
| 嵌入余弦 | ≈0.50 | 与随机无异（见上） |
| **关键词交集**（仅标题 / 标题+摘要） | **0.502 / 0.590** | ⚠⚠ **实测无效**；k=1 时漏放 75/95、误杀 84/551 ⇒ 通用词不划算 |
| 分类过滤（cs.CL/LG/AI 白名单） | **量不到** | ⚠⚠ **不是它不行，是没有负样本可拦**：唯一带原始分类的那条路（`pulled_via='arxiv_api'`，651 篇）本文件原写「离题论文 0 篇」—— 🔴🔴🔴 **2026-10-14 晚间抽样证伪了它**（见下） |

🔴🔴🔴 **更正：「651 篇里离题论文 0 篇」是错的**（原写于本文件上方表格）

2026-10-14 15:40 对那 651 篇做**等距抽样 93 篇**（按标题排序每 7 篇取 1，可复现），
逐条看标题+摘要并**反查它命中了哪条检索式**：

    93 篇里 ≥2 篇**确凿离题**，且命中的都是**短语形式**：

      Spectral classification of OB-type stars …        (astro-ph.SR 天文学)
        摘要原文：「…model interpretability offers a robust approach…」
      Evaluating ML Models for Post-Wildfire Debris-Flow …  (cs.CV/cs.LG)
        摘要原文：「…the need for model interpretability…」

⚠⚠⚴ **这两篇是短语形式漏进来的** ⇒「它们是按检索式抓进来的所以离题 0 篇」
**这个前提本身不成立**：任意一篇应用型 ML 论文都会在摘要里顺口写
「we need model interpretability」，而它**字面命中**检索式。

⚠⚠⚠ **所以「唯一把关在上游的 `search_query`」这个结论要收回一半**：
上游确实挡住了大部分（93 篇里只有 2 篇确凿离题），但**它不是密**。

⇒ ⚠⚠⚠⚠⚠ **而 AND 形式在 arXiv 自己的 top-20 上更糟（2026-10-14 15:31 实测，
200 条标题逐条判读）**：

    LLM alignment            0%   ⚠ 全是 pixel / graph / temporal alignment（同音异义）
    model interpretability  10%   ⚠ 天文学 / 光谱学 / 精神病学
    instruction tuning      15%   ⚠ instruction 与 tuning 互不相干
    （对照：reinforcement learning algorithm 75%、RLHF fine-tuning LLM 75%）

⇒ **两个候选的失效机理不同，不能互相替代**：

    AND 形式漏  ⇒ 同音异义 / 单词过于通用
    短语形式漏  ⇒ 应用型论文的「套话式提及」

⚠⚠⚠⚠⚠ **而这直接决定了别做什么**：⚠ **不要为了「省配额」把
`db/arxiv_pull.py::FIELD_RULES` 改成 AND 形式** ——
`_is_bare_phrase` 会变 False、只发 1 次请求（实测 16 → 13 次，省 3 次），
⚗ 但那是个**代理指标**：它保证配额，不保证相关性。
⇒ 逐条判决见 `CLAUDE.md`「第三项量出来了」一节；判据
`tests/db/test_field_rules_match_vocabulary.py` 钉住检索式形态。

⚠⚠⚠ **若要用分类过滤当负样本来源，现在有了**：
那 651 篇里**确实有负样本** —— 上面 **2 篇确凿的**
（1 篇 `astro-ph.SR` + 1 篇 `cs.CV/cs.LG`），
⚠ 另有 **2 篇归因不出来的**（`cs.AI` 达喀尔租房、`cs.LG` 巴黎 15 分钟城市）：
它们标题+摘要里**不含任何一条 FIELD_RULES 检索式**。
⚠⚠⚴ 而 `pulled_via` 是**两条腿共用**的入库函数写的（`db/arxiv_source.py:209`）
⇒ **来源不可归因**这件事本身就是一处可观测性缺口：
事后答不出「这篇是哪条检索式抓的」，也就量化不了单条检索式的泄漏率。
⚗⚠ **量 AUC 之前必须先答「正样本是谁」**——
⚠ [[AUC = 1.000 要先怀疑「我在量自己的分组依据」]]，那个坑本文件下方就记着。

### ⚠⚠⚠ 量这类信号时踩过的三个坑（比结论更值得记）

1. ⚠⚠⚗ **AUC = 1.000 要先怀疑「我在量自己的分组依据」**：
   一开始就是**按「分类是否命中白名单」**划分正负两组，
   再去量「分类是否命中白名单」的 AUC ⇒ **必然 1.000**。
2. ⚠⚠⚗ **正负两组只在「另一个属性」上不同 ⇒ 量到的是那个属性**：
   离题组 100% `official_proceedings`、同主题组 100% `arxiv`
   ⇒ 「离题那组靠压根没分类得 0 分」⇒ 0.708 证明不了任何东西。
3. ⚠⚠⚗ **量不到的仪器缺陷长得和「信号不存在」一模一样**：
   第一版用 `re.match(r"^[a-z-]+\\.[A-Za-z-]+$", c)` 判原始分类
   ——raw string 里的 `\\.` 是**两个字符** ⇒ 报「0% 有 cs.*」
   ⇒ ⚗ 那其实是仪器 bug（真库有 621 行带 cs.*）。
   ⚠ **先证环境，再下结论。**

## 端点不可用时

`embed_one` 失败 ⇒ 返回 `(True, ...)` 放行并说明。
理由与 `run_pull` 里那条一致：**坏端点不该变成「今晚一条都没抓到」**。
"""
from __future__ import annotations

import json
import math
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _probe_backend(base: str, timeout: int = 8):
    """返回 (endpoint, oai) 或 (None, None)。

    ⚠ `detect_backend` **不返回模型名**（它的 `models` 字段在
    llama-server 上还是**文件路径**而不是模型名）⇒ 模型名必须另取，
    这里走项目同一来源 `core.config`（默认 `bge-m3`），
    **不硬编码、也不从 models 列表里猜**（猜错 = 向量维度对不上）。
    """
    from core.embed_limits import detect_backend
    try:
        be = detect_backend(base, timeout=timeout)
        return be.endpoint, getattr(be, "oai", False)
    except Exception:                                       # noqa: BLE001
        return None, None


def _default_model() -> str:
    from core.config import DEFAULTS
    return str(DEFAULTS.get("embed_model") or "bge-m3")


def _text_of(paper: Dict) -> str:
    """拿什么去比。

    ⚠ 刻意**不用全文**：标题+摘要是 arXiv 上唯一稳定存在的字段，
    全文有的下了有的没下 ⇒ 用全文会让「有没有 PDF」变成相关性的影响因素。
    """
    parts = [paper.get("title") or "", paper.get("abstract") or ""]
    return "\n".join(p for p in parts if p).strip()


def build_relevance_gate(
    base: str = "",
    queries: List[str] = (),
    *,
    threshold: Optional[float] = None,
    relative: Optional[float] = None,
    positive_samples: Optional[List[str]] = None,
    timeout: int = 120,
) -> Tuple[Optional[Callable], Dict]:
    """造一个 `relevance(paper) -> (ok, reason)`。

    Returns:
        `(gate, info)`；`gate` 为 `None` 表示**建不起来**，
        `info["why"]` 说清原因 —— 调用方必须把它报出来，不许静默退回。

    ⚠ 至少要给 `threshold` 或 `relative` 之一；两个都不给时
      **返回 None 而不是「全部放行」** —— 后者会让用户以为门槛开着。

    ⚠ `base` 不给时从 `PAPER_EMBED_URL` 读，与 `indexer/search.py`
      用的是**同一个环境变量** ⇒ 检索侧与把关侧不会连到不同后端。
    """
    info: Dict = {"enabled": False, "threshold": None, "why": ""}

    if threshold is None and relative is None:
        info["why"] = "既没给绝对阈值也没给相对口径 ⇒ 门槛不启用"
        return None, info

    if not base:
        import os
        base = os.environ.get("PAPER_EMBED_URL", "").rstrip("/")
    if not base:
        info["why"] = ("没给端点，且 PAPER_EMBED_URL 未设 ⇒ 门槛不启用"
                       "（夜间跑批时它常常没起，这是正常情况）")
        return None, info

    queries = [q for q in (queries or []) if q and q.strip()]

    endpoint, oai = _probe_backend(base)
    if not endpoint:
        info["why"] = "embedding 端点不可用（%s）⇒ 门槛不启用" % base
        return None, info
    model = _default_model()

    from core.embed_limits import embed_one

    qvecs: List[List[float]] = []
    for q in queries:
        v, _n, err = embed_one(base + endpoint, model, q, timeout=timeout,
                               oai=oai)
        if not v:
            info["why"] = "查询词 %r 向量化失败：%s ⇒ 门槛不启用" % (q, err)
            return None, info
        qvecs.append(v)
    if not qvecs:
        info["why"] = "没有可用的查询词 ⇒ 门槛不启用"
        return None, info

    thr = threshold
    if thr is None:
        # 相对口径：拿正样本算分位数
        samples = [s for s in (positive_samples or []) if s and s.strip()]
        if not samples:
            info["why"] = ("库里没有可用的 arXiv 正样本可比 ⇒ 相对口径不可用，"
                           "请改用 --rel-threshold 绝对值"
                           "（⚠ 2026-10-14 实测：绝对口径同样是恒绿的闸，"
                           "别以为换过去就安全了）")
            return None, info
        sims: List[float] = []
        for s in samples[:40]:                # 封顶：正样本也要钱
            v, _n, err = embed_one(base + endpoint, model, s,
                                   timeout=timeout, oai=oai)
            if not v:
                continue
            for qv in qvecs:
                sims.append(_cosine(qv, v))
        if not sims:
            info["why"] = "正样本向量化全部失败 ⇒ 门槛不启用"
            return None, info
        sims.sort()
        idx = min(len(sims) - 1, int(len(sims) * float(relative)))
        thr = sims[idx]
        info["derived_from_positives"] = {"n": len(sims),
                                          "q": relative,
                                          "p": thr,
                                          "min": sims[0],
                                          "max": sims[-1]}

    info.update({"enabled": True, "threshold": thr,
                 "endpoint": base + endpoint, "model": model,
                 "queries": len(queries)})

    if relative is None:
        info["why"] = (
            "用的是**绝对阈值 %.4f**，但实测这个信号的分辨力不足 ——"
            " 真库 arXiv 论文与查询的相似度落在 0.356–0.552，"
            " 而事故那批无关论文是 0.389–0.411，**两分布几乎重叠**；"
            " 连「Attention Is All You Need」也只有 0.362（明显该放行）。"
            " ⇒ 别把阈值调到 0.45 之类求「准一点」，那只是在换一种误杀；"
            " **也别改用 --rel-relative —— 2026-10-14 实测那条路同样是恒绿的闸**"
            "（0.2 档门槛 0.4424，低于离题/同主题两个分布的最小值 0.461/0.462，"
            " 实测拦截率 0%%）。" % thr)
    else:
        # ⚠⚠⚠ 2026-10-14 新增：**这条分支原来 `why` 是空的**。
        #   而 `arxiv_pull.py` 只在 `why` 非空时才打印它 ⇒ nightly 里
        #   永远只看到「相关性门槛：已开 · 阈值 0.442」，看不到任何下文
        #   ⇒ **一道恒绿的闸，被渲染成一句「把关已开」**。
        #   这是本项目第 7 例假绿灯。
        info["why"] = (
            "用的是**相对口径 %s（门槛 %.4f）**，但 2026-10-14 实测它"
            "**同样是恒绿的闸**：它的正样本**不是同订阅的论文**"
            "（`arxiv_pull.py` 取的是库里 id 倒序的全部 arXiv 论文，"
            "与本次订阅的关键词无关），等于**给噪声定标**；"
            " 实测离题论文（蛋白质折叠等，6 篇）与同主题论文（RAG/CoT/指令微调，"
            "18 篇）的相似度是 0.461–0.592 与 0.462–0.601，"
            " **门槛低于两个分布的最小值 ⇒ 拦截率 0%%**（0.1 / 0.2 两档实测全放行，"
            " 0.35 档拦截 33%% 同时误杀 6%%）。"
            " ⇒ 相对口径**不比绝对口径强，只是换了个数**；"
            " ⚠⚠ 2026-10-14 已把候选信号逐个量过：**关键词交集实测无效**"
            "（AUC 0.502/0.590，k=1 时漏放 75/95 且误杀 84/551），"
            " **分类过滤量不了**（带分类那条路上离题论文 0 篇，没有负样本可拦）"
            " ⇒ 要真拦请把**上游检索式写窄**（含 arXiv 自带的 `cat:` 前缀），"
            " 别在入库后加一道恒绿的闸。"
            % (relative, thr))
        info["positives_are_subscription_scoped"] = False
    info["discrimination_measured"] = False

    cache: Dict[str, Optional[List[float]]] = {}

    def gate(paper: Dict) -> Tuple[bool, str]:
        text = _text_of(paper)
        if not text:
            return True, "无标题无摘要，无从判相关性 ⇒ 放行"
        # ⚠⚠ 缓存键**必须含文本**：曾只用 arxiv_id 做键，而
        #   没有 arxiv_id 的论文键全是 "" ⇒ 第二次起直接命中第一条的向量，
        #   实测三条毫不相关的论文**分数一模一样（全是 0.593）**，
        #   连「中微子磁矩」都被放行 —— 一道恒绿的闸。
        #   真值是 0.633 / 0.411 / 0.380，区分得开。
        key = "%s\x00%s" % (paper.get("arxiv_id") or "", text)
        if key in cache:
            v = cache[key]
        else:
            v, _n, err = embed_one(base + endpoint, model, text,
                                   timeout=timeout, oai=oai)
            cache[key] = v
            if not v:
                return True, "向量化失败（%s）⇒ 放行，不静默丢弃" % err
        best = max((_cosine(qv, v) for qv in qvecs), default=0.0)
        if best >= thr:
            return True, "相似度 %.3f ≥ 门槛 %.3f" % (best, thr)
        return False, "相似度 %.3f < 门槛 %.3f" % (best, thr)

    return gate, info