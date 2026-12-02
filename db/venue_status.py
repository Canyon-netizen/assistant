"""判定一篇论文**是否被会议/期刊接收**——从 arXiv 元数据取，不猜。

## 为什么需要这个模块

2026-10-06 实测发现：库里 `papers.venue` 字段**不能用**。抽样 5 篇有值的：

| arXiv id | 库里 venue | arXiv 元数据实际 | 结论 |
|---|---|---|---|
| 2410.11758 | `ICLR 2025` | comment: `ICLR 2025 Website: …` | 巧合一致 |
| 2607.23515 | `ACL` | comment: `Published in … IROS, 2026` | **矛盾** |
| 2607.25877 | `Nature` | comment: `accepted for … WAISE 2026` | **矛盾** |
| 2607.01763 | `Science` | comment: 空 | **无任何证据** |
| 2607.25446 | `Science` | comment: `8 pages, 2 figures` | **无任何证据** |

5 篇里 4 篇对不上，其中 2 篇标着 Science 的在原文里连一点接收痕迹都没有。
⇒ 那个字段是**占位值**，直接当「已接收」报出去会误导研究决策。

## 关键事实：信号在 `comment`，不在 `journal_ref`

实测 6 篇的 `journal_ref` **全是 None** —— 这个字段 arXiv 上几乎没人填。
接收信息写在 `comment` 里，作者手写，格式五花八门（见上面 5 条样本）。

## 三级判定（不允许压成「接收 / 未接收」二分）

- **L1 `accepted`**：出现 `accepted (at|to|by)` / `to appear (at|in)` /
  `Published in` / `camera-ready` / `camera ready` 等**接收动词**。
  ⇒ 记 `venue` + 命中的原文片段。
- **L2 `mentioned`**：提到了会议名但**没有接收动词**（`ICLR 2025 Website: …`）。
  ⇒ 不标 accepted。这是「挂着/投稿过」，不是「中了」。
  ⚠ 与 L1 必须分开：把 L2 当 L1 是**升级未证实的信号**，比漏报更危险。
- **L3 `unknown`**：comment 只有页数/项目主页/为空。
  ⇒ 明确是「**没查到**」，**不是「没接收」**。arXiv 上大量论文根本没投
  会议（纯预印本），把「没投」说成「被拒」是同一类错误。

## 三条不能省的约束

1. **查不到 ≠ 没有。** L3 如实是 L3。`unknown` 是结论，不是失败。
2. **保留原文证据。** 每条都存 `evidence`（命中的 comment 片段），
   让结论可复核 —— 分类靠正则，正则会漏，存了证据才能人工抽查。
3. **不覆盖原字段。** 结果写 `meta_json["venue_status"]`，
   原 `papers.venue` **原样不动**：它是错的，但错值本身是证据，
   覆盖之后就查不出「当初错成什么了」。
"""
from __future__ import annotations

import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

ATOM = "http://www.w3.org/2005/Atom"
ARXIV_NS = "http://arxiv.org/schemas/atom"
API_URL = "http://export.arxiv.org/api/query"

#: ``2305.16291v2`` → 基 id ``2305.16291``
_VERSIONED_RE = re.compile(r"^(\d{4}\.\d{4,5})v(\d+)$")

#: 一次请求最多带多少个 id。arXiv 侧批量 id_list 上限约 100，
#: 留余量取 50 —— 单次失败只需重试一小批。
BATCH = 50

#: 每批之间的间隔。arXiv 官方要求 ≥3 秒；这里默认更保守。
DEFAULT_SLEEP = 3.0

# ── L1：接收动词 ────────────────────────────────────────────────────────────
# ⚠ 只认「明确说接收了」的表述。`submitted` / `under review` / `to submit`
#    一律**不算** —— 投稿和接收是两件事，把投稿报成接收是本模块要治的病。
_ACCEPT_PATTERNS = [
    # ⚠ 2026-10-06 全量实测（784 篇）发现两处漏报：
    #   `Accepted as a conference paper at ICML 2026` ← ICML 官方模板用语
    #   `Published in AAAI 2026`              ← 「published in + 会议简称」
    #   原来都判成 mentioned。`as` / 无 the 的 in 都没被覆盖。
    r"accepted\s+(?:as|at|to|by|for|into)",
    r"has\s+been\s+accepted",
    r"was\s+accepted",
    r"to\s+appear\s+(?:at|in|on)",
    # `Published in the IEEE/RSJ International Conference …` 原来要求后面
    # 紧跟 proceedings/journal/transactions，而真实原文在中间插了**会议
    # 全名**（IEEE/RSJ International Conference）。只列三个词太窄。
    # ⚠ 必须用 (?:...) 分组，否则 `proceedings|journal|transactions|workshop|symposium`
    #   会成为顶层分支，把 "Submitted to IEEE Transactions..." /
    #   "Under review at ICML Workshop" 误判为 L1 accepted。
    r"published\s+in\s+(?:the\s+)?[^.]{0,80}?"
    r"(?:conference|proceedings|journal|transactions|workshop|symposium)\b",
    # ⚠ `Published in AAAI 2026` / `Published in ECML-PKDD 2026`：
    #   后面跟的是**会议简称**，既不是 conference 也不是 proceedings，
    #   上面那条接不住。但「published in + 会议简称」本身就是强表述。
    # ⚠⚠ 会议名**必须用 (?:…) 包成一个整体**（2026-10-06 判据实测抓到的
    #   严重缺陷）：写成 `published\s+in\s+(?:the\s+)?NeurIPS|NIPS|ICLR|…`
    #   时，`|` 的优先级让每个会议名都成了**顶层分支**，于是
    #   `ICLR 2025 Website: …`、`Currently under review at ICLR`
    #   这些**根本没 published in** 的文本也会命中 —— 判据当场抓出
    #   L2 全部变 accepted（把「提到会议」升级成「被接收」，
    #   正是本模块最不该犯的错）。
    r"published\s+in\s+(?:the\s+)?(?:"
    r"NeurIPS|NIPS|ICLR|ICML|IJCAI|AAAI|ACL|EMNLP|NAACL|CVPR|ICCV|ECCV|"
    r"KDD|AAAS|IROS|ICRA|CoRL|RSS|ColM|WACV|ECML(?:-PKDD)?|PAKDD|SIGIR|"
    r"TPAMI|TACL|TMLR|Journal\s+of|Nature|Science"
    r")\b",
    r"published\s+as\s+(?:a\s+)?(?:conference|journal)\s+paper",
    r"oral\s+presentation\s+at|spotlight\s+at|poster\s+at",
    r"camera[-\s]?ready",
    r"appeared\s+in",
    r"正式发表于",
    r"已被\s*接收",
    r"录用",
]
_ACCEPT_RE = re.compile("|".join(_ACCEPT_PATTERNS), re.I)

# ⚠ 期刊名不能从 **URL** 里取：`https://anonymous.4open.science/r/...`
#   里的 `.science` 会被当��� Nature/Science 那个 Science 命中，把一段
#   代码托管网址报成期刊 —— 实测 2608.04317 就是这样被判成 venue=science。
#   ⇒ 判 venue 之前先把 URL 段落挖掉。
_URL_RE = re.compile(r"https?://\S+|\bwww\.\S+", re.I)

# ── L2：有会议名但无接收动词 ────────────────────────────────────────────────
# 会议名 + 年份。用于区分「提到了会议」与「声明被会议接收」。
# ⚠ 年份用 `[12]\d{3}`（四位）而不是 `[\s,]*'?\d{2,4}?`（可只吃 2 位）——
#   后者会让 `Nature 2026` 抽出 `Nature 20`（判据实测抓到的）。
# ⚠ 完整期刊/汇刊短语（`IEEE Transactions on ...` / `Journal of ...`）必须优先于
#   单词刊名（如 `Science`）匹配，且不再允许裸 `Journal of` 截断成残缺片段。
_FULL_VENUE_TITLE_PAT = (
    r"\b(?:"
    r"(?:(?:IEEE|ACM|IEEE/ACM|IEEE/ASME|IEEE/RSJ)\s+)?Transactions\s+on|"
    r"(?:(?:International|IEEE|ACM|SIAM)\s+)?Journal\s+of"
    r")\s+"
    r"(?:(?:the\s+)?(?-i:(?:[A-Z]|\d+[A-Z])[A-Za-z0-9\-&/]*)"
    r"(?:\s+(?:(?:and|of|the|in|for|on|to|with|&)\s+)?"
    r"(?-i:(?:[A-Z]|\d+[A-Z])[A-Za-z0-9\-&/]*)){0,10})"
    r"(?:\s*\([A-Za-z0-9\-/]+\))?"
    r"(?:[\s,]*'?[12]\d{3})?"
)
_FULL_VENUE_LOWER_PAT = (
    r"\b(?:"
    r"(?:(?:ieee|acm|ieee/acm|ieee/asme|ieee/rsj)\s+)?transactions\s+on|"
    r"(?:(?:international|ieee|acm|siam)\s+)?journal\s+of"
    r")\s+"
    r"(?:(?:the\s+)?"
    r"(?!(?:[12]\d{3}|and|of|the|in|for|on|at|to|by|with|as|a|an|vol|no|pp|pages?|figures?)\b)"
    r"(?-i:[a-z][a-z0-9\-&/]*)"
    r"(?:\s+(?:(?:and|of|the|in|for|on|to|&)\s+)?"
    r"(?!(?:[12]\d{3}|and|of|the|in|for|on|at|to|by|with|as|a|an|vol|no|pp|pages?|figures?|"
    r"accepted|submitted|under|preprint|code|project|website|see|available|special|issue|version)\b)"
    r"(?-i:[a-z][a-z0-9\-&/]*)){0,10})"
    r"(?:\s*\([A-Za-z0-9\-/]+\))?"
    r"(?:[\s,]*'?[12]\d{3})?"
)
_FULL_VENUE_RE = re.compile(
    _FULL_VENUE_TITLE_PAT + "|" + _FULL_VENUE_LOWER_PAT,
    re.I,
)
_SHORT_VENUE_PAT = (
    r"\b("
    r"NeurIPS|NIPS|ICLR|ICML|IJCAI|AAAI|ACL|EMNLP|NAACL|CVPR|ICCV|ECCV|"
    r"KDD|WWW|AAAS|IROS|ICRA|CoRL|RSS|ColM|WACV|ECML(?:-PKDD)?|PAKDD|SIGIR|WAKE|"
    r"WAISE|TPAMI|TACL|TMLR|Nature|Science"
    r")\b(?:[\s,]*'?[12]\d{3})?"
)
_VENUE_HINT_RE = re.compile(
    _FULL_VENUE_TITLE_PAT + "|" + _FULL_VENUE_LOWER_PAT + "|" + _SHORT_VENUE_PAT,
    re.I,
)

#: 明确表示「还没定 / 在审」的表述。命中就压到 L3，
#: 因为「投了 X」不能证明「中了 X」，而它常被写得像已接收。
_PENDING_RE = re.compile(
    r"\b(submitted\s+to|under\s+review|in\s+review|to\s+submit|"
    r"preprint|under\s+consideration|camera\s*ready\s+pending)\b",
    re.I,
)

#: 纯计数型 comment（`8 pages, 2 figures`）—— 有内容但**零信号**。
_PAGE_ONLY_RE = re.compile(
    r"^[\s\d,\.]*(pages?|pages|figures?|figs?|tables?|appendix|"
    r"pages|words|characters|含|页|图|表)[\s,\.\d\w]*$", re.I)


def classify(comment: Optional[str], journal_ref: Optional[str] = None,
             ) -> Dict[str, Any]:
    """把 arXiv 元数据判成 L1/L2/L3，附证据。

    ``journal_ref`` 与 ``comment`` **都**参与判断：任一有接收动词即 L1。
    实测 journal_ref 几乎全空，但它一旦有值就是强证据，不该被忽略。

    Returns:
        ``{"level": "accepted"|"mentioned"|"unknown", "venue": str|None,
          "evidence": str, "pending": bool}``
        ``evidence`` 是命中的原文片段（≤200 字），供人工复核。
    """
    parts: List[Tuple[str, str]] = []
    for field, val in (("comment", comment), ("journal_ref", journal_ref)):
        if val and str(val).strip():
            parts.append((field, str(val).strip()))
    if not parts:
        return {"level": "unknown", "venue": None, "evidence": "",
                "pending": False}

    joined = " || ".join("%s=%s" % (f, v) for f, v in parts)
    jref = str(journal_ref).strip() if journal_ref and str(journal_ref).strip() else ""

    m = _ACCEPT_RE.search(joined)
    if m:
        s, e = max(0, m.start() - 60), min(len(joined), m.end() + 60)
        return {"level": "accepted", "venue": _venue_name(joined),
                "evidence": joined[s:e], "pending": False}

    # arXiv 的 `journal_ref` 字段本身就是正式出版文献引用（除非误填了 pending 或纯页数）。
    if jref and not _PENDING_RE.search(jref) and not _PAGE_ONLY_RE.match(jref):
        pos = joined.find("journal_ref=")
        if pos >= 0:
            s = max(0, pos - 20)
            e = min(len(joined), pos + len("journal_ref=") + len(jref) + 20)
            ev = joined[s:e]
        else:
            ev = "journal_ref=" + jref
        return {"level": "accepted", "venue": _venue_name(jref) or _venue_name(joined),
                "evidence": ev[:200], "pending": False}

    # 没有接收动词：即使有会议名，最多只能到 L2。
    # ⚠ 2026-10-06 判据实测：`Submitted to NeurIPS 2026, under review` 原来
    #   判成 L2（mentioned）。错在把「投了」与「中了」并列成同一档 ——
    #   L2 至少还带个"提到了会议"的弱信号，而 pending 文案连这个都不算。
    #   ⇒ 有 pending 表述就压到 L3，pending=True 保留事实。
    if _PENDING_RE.search(joined):
        h = _VENUE_HINT_RE.search(joined)
        ev = ""
        if h:
            s, e = max(0, h.start() - 40), min(len(joined), h.end() + 60)
            ev = joined[s:e]
        else:
            p = _PENDING_RE.search(joined)
            s, e = max(0, p.start() - 40), min(len(joined), p.end() + 60)
            ev = joined[s:e]
        return {"level": "unknown", "venue": None, "evidence": ev,
                "pending": True}

    # ⚠ L2 分支的 venue 命中也要看**剥离 URL 后**的文本（见 _venue_name
    #   的实测：`4open.science` 那种托管网址不该算「提到了期刊」）。
    clean = _URL_RE.sub(" ", joined)
    h2 = _VENUE_HINT_RE.search(clean)
    if h2:
        s, e = max(0, h2.start() - 40), min(len(joined), h2.end() + 60)
        return {"level": "mentioned", "venue": _venue_name(joined),
                "evidence": joined[s:e], "pending": False}

    return {"level": "unknown", "venue": None, "evidence": "",
            "pending": bool(_PENDING_RE.search(joined))}


def _venue_name(text: str) -> Optional[str]:
    """从原文里抽出会议/期刊名（连年份），抽不到就 None。

    ⚠ 先把 URL 挖掉再抽（2026-10-06 全量实测）：
    `code: https://anonymous.4open.science/r/Trident-A934` 里的
    `.science` 会命中期刊名 Science，把一段**代码托管网址**报成期刊。
    URL 挖掉后该条正确落到 L3 unknown。

    ⚠ 优先匹配完整期刊/汇刊短语（`IEEE Transactions on ...` / `Journal of ...`），
    避免把 `"IEEE Transactions on Automation Science"` 截断成 `"Science"`，
    或把 `"Journal of ..."` 截断成残缺的 `"Journal of"`。
    """
    clean = _URL_RE.sub(" ", text or "")
    m = _FULL_VENUE_RE.search(clean) or _VENUE_HINT_RE.search(clean)
    if not m:
        return None
    frag = m.group(0).strip().strip(",'").strip()
    return re.sub(r"\s+", " ", frag) or None


def parse_entries(raw: bytes) -> List[Dict[str, Any]]:
    """把 arXiv API 的 Atom 响应解成每篇一条元数据。

    只取**最新版**（API 默认行为）：``journal_ref`` / ``comment`` 只会在
    新版本里补上，查 v1 必然漏。版本号一并返回，用来记录「查的是哪一版」。
    """
    ns = {"a": ATOM, "arxiv": ARXIV_NS}
    root = ET.fromstring(raw)
    out: List[Dict[str, Any]] = []
    for e in root.findall("a:entry", ns):
        id_url = (e.findtext("a:id", "", ns) or "")
        aid = id_url.rsplit("/abs/", 1)[-1]
        if not aid:
            continue
        pub = (e.findtext("a:published", "", ns) or "")[:10] or None
        upd = (e.findtext("a:updated", "", ns) or "")[:10] or None
        out.append({
            "arxiv_id": aid,
            "version": _ver_of(aid),
            "published": pub,
            "updated": upd,
            "title": " ".join((e.findtext("a:title", "", ns) or "").split()),
            "comment": (e.findtext("arxiv:comment", None, ns) or "").strip() or None,
            "journal_ref": (e.findtext("arxiv:journal_ref", None, ns) or "").strip() or None,
            "primary_category": (
                (e.find("arxiv:primary_category", ns).get("term")
                 if e.find("arxiv:primary_category", ns) is not None else None)),
        })
    return out


def base_arxiv_id(arxiv_id: Any) -> str:
    """去版本号：``2305.16291v2`` → ``2305.16291``。

    ⚠ 查重、判「是不是新论文」一律用这个，**不要**用带版本号的原 id
    （与 `db/arxiv_source.base_arxiv_id` 同义，理由见那里的 docstring：
    arXiv 会把同一篇的不同版本当不同 id，当主键会稳定产生重复行）。
    """
    m = _VERSIONED_RE.match(str(arxiv_id or "").strip())
    return m.group(1) if m else str(arxiv_id or "").strip()


def key_of(arxiv_id: Any) -> str:
    """对齐 arXiv API 的返回键：**保留版本号**。

    ⚠ 与 `base_arxiv_id` 相反，别混用（2026-10-06 实测踩过）：
    API 的 ``<id>`` 原样带着版本号（``2607.25877v1``），而库里 779/784 个
    id 也带版本号。查元数据时若拿**去版本号的基 id**去匹配返回值，
    **784 条会全部落空**（``query_failed``），而现象是「API 明明返回了
    数据」——看起来像网络问题，实际是键对不上。
    """
    return str(arxiv_id or "").strip()


def _ver_of(aid: str) -> Optional[int]:
    m = re.search(r"v(\d+)$", aid or "")
    return int(m.group(1)) if m else None


def fetch_meta(arxiv_ids: List[str], *, sleep: float = DEFAULT_SLEEP,
               timeout: int = 30, retries: int = 3,
               on_progress=None) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """批量查 arXiv 元数据。

    Returns:
        ``({基id: 元数据}, [失败的 id 列表])``。
        **失败必须被返回而不是静默吞掉** —— 调用方要能回答
        「为什么这批论文没有接收状态」。全部失败和全部成功长得不一样，
        降级成空字典会让两者无法区分。
    """
    result: Dict[str, Dict[str, Any]] = {}
    failed: List[str] = []
    ids = [i for i in arxiv_ids if i]
    for k in range(0, len(ids), BATCH):
        chunk = ids[k:k + BATCH]
        url = "%s?id_list=%s&max_results=%d" % (API_URL, ",".join(chunk), len(chunk))
        got = None
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(url, timeout=timeout) as r:
                    got = r.read()
                break
            except Exception:                      # noqa: BLE001
                if attempt == retries - 1:
                    break
                time.sleep(2.0 * (attempt + 1))
        if got is None:
            failed.extend(chunk)
        else:
            try:
                items = parse_entries(got)
            except ET.ParseError:
                failed.extend(chunk)
                items = []
            # ⚠ 双向归一：调用方可能传带版本号或不带版本号的 id（库里两种
            #   都有：779 带 / 5 不带），API 返回的键**永远带**版本号。
            #   两边都过 `key_of` 才谈得上匹配 —— 只归一一边会让一种形态
            #   静默落空。判据 test_fetch_meta_matches_with_and_without_version。
            for item in items:
                item["key"] = key_of(item["arxiv_id"])
                result[key_of(item["arxiv_id"])] = item
            for cid in chunk:
                # ⚠ 比对要用**基 id**：请求 `2607.25877` 时 API 回来的键是
                #   `2607.25877v1`（带版本号），直接比会误判成「没返回」。
                #   与上面归一用的是同一族函数，但此处比的是 base ——
                #   因为这一步要回答的是「这篇论文查到了吗」，
                #   而不是「键字面相同吗」。
                if not any(base_arxiv_id(k) == base_arxiv_id(cid)
                           for k in result):
                    failed.append(cid)      # 请求了但没返回（如 id 不存在）
        if on_progress:
            on_progress(min(k + BATCH, len(ids)), len(ids))
        if k + BATCH < len(ids):
            time.sleep(sleep)
    return result, failed
