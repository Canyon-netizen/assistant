"""判断一条检索结果来自哪个会议/期刊，以及它是不是 CCF A 类。

## 三个来源分别从哪里拿 venue

| 源 | 字段 | 可信度 |
|---|---|---|
| Crossref | `container-title` → 我们的 `source` | **记录在案**（出版方登记） |
| OpenAlex | `primary_location.source.display_name` → 我们的 `source` | **记录在案** |
| arXiv | `journal_ref` | **记录在案**（见刊后才有，约 1/8 有值） |
| arXiv | `comment` | **作者自述**（约 90% 有值，常写「Accepted to CVPR 2022」） |

实测语料见 `.cache/ccf/venue_samples.json`（2026-10-06 从三个源各抓
数百条真实 venue 字符串）。本文件的判据 `tests/app/backend/test_ccf_rank.py`
直接用那些**逐字抄下来的**样本当语料。

## 五条不能破的规矩

1. **匹配不到就是匹配不到**。返回 `None`，绝不「按最像的猜一个」。
   猜错的代价是给一篇 B 类论文挂上 A 类标签 —— 那比没有标签糟得多。

2. **Workshop 不算**。CCF 目录明写「Workshop、Short Paper … 不计入
   目录考虑的范围」。实测 arXiv 上真实存在
   「Accepted by the **KDD 2021 Workshop** on Model Mining」这种 comment：
   KDD 是 A 类，但**那是个 workshop**。判据 `test_workshop_不得判成_a_类`
   钉的就是这一条。

3. **自由散文里的缩写不算 venue**。实测 arXiv comment 里出现过
   「**TIT** is the first pure Transformer-based backbone for deep
   online and offline RL」—— TIT 是 CCF A 类期刊，但这里它是句子里
   一个普通缩写。⇒ 缩写只在**紧挨着年份**（`NeurIPS 2024`）或
   **被括号包住**（`IEEE/CVF … (CVPR)`）或**整段就它一个词**时才算命中。
   全称走另一条路（够长的全名才允许做子串匹配）。

4. **arXiv 预印本要标清它只是预印本**。`from_field` 标明结论是从哪个
   字段来的，界面据此说「作者自述已录用」而不是「发表于 CVPR」。

5. **标题不进 haystack**。标题里出现会议名，多半是在**提及**它
   （「我们复现了 CVPR 2023 的方法」），不是发表在它。
   只有真正承载 venue 语义的字段参与判定。

数据来源见 `core/ccf_data.py`（由 `scripts/release/gen_ccf_venues.py` 从 CCF
官方 PDF 生成，带完整性自证）。**不要在这里手写名单。**

判据：tests/app/backend/test_ccf_rank.py
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from core.ccf_data import CCF_A_CONF, CCF_A_JOURNAL, CCF_EDITION

# ── 别名表：检索结果里实际会出现的写法 ──────────────────────────────
#
# 为什么需要：`full` 是 PDF 抽出来的**单词被连在一起**的形式
# （"IEEEConferenceonComputerVisionandPatternRecognition"），
# 而 Crossref/OpenAlex 给的是带空格带缩写的形式，arXiv 的 comment 是
# 「CVPR 2024」这种简称。多种形态都得能对上。
#
# ⚠ **只收确凿的别名，不做模糊相似度**。相似度匹配会把
#   「Proceedings of the ACM on …」这类误判进来。
#
# ⚠ **泛用词必须删掉**（2026-10-06 实测被它们咬过两次）：
#   · "Multimedia"      → 撞上「IEEE International Conference on
#                          Multimedia and Expo (ICME)」（B 类）
#   · "Information Retrieval" → 撞上「Advances in Information Retrieval,
#                          ECIR 2026」（C 类）
#   · "Security"        → 撞上一切带 security 的场合
#   只留够具体、能整串对上的写法。

_ACRONYM_ALIASES: Dict[str, List[str]] = {
    # 只收「简称的另一种写法」；简称本身来自 ccf_data 的 abbr，不用再列一遍。
    "NeurIPS": ["NIPS"],
    "SIGKDD": ["KDD"],
    "IEEEVIS": ["VIS"],
    "ACMMM": ["ACM MM"],
}

# 全称别名：跨词形态（PDF 抽出的 full 是单词连写的，真实来源是带空格的）。
# ⚠ 这张表**每个 key 只能出现一次**（写重了 Python 字典只留最后一个，
#   前面那份会静默消失 —— 而代码照常运行，没有任何报错）。
#   缩写与全称分表，也让「简称路径」和「全称路径」的判据各自独立可读。
_FULLNAME_ALIASES: Dict[str, List[str]] = {
    # ── 会议 ────────────────────────────────────────────────────────
    "NeurIPS": ["Neural Information Processing Systems"],
    "CVPR": ["CVF Conference on Computer Vision and Pattern Recognition",
             "Conference on Computer Vision and Pattern Recognition"],
    "FOCS": ["Foundations of Computer Science",
             "Symposium on Foundations of Computer Science"],
    "ICML": ["International Conference on Machine Learning"],
    "ICLR": ["International Conference on Learning Representations"],
    "ICCV": ["International Conference on Computer Vision"],
    "AAAI": ["AAAI Conference on Artificial Intelligence"],
    "ACL": ["Association for Computational Linguistics"],
    "SIGMOD": ["Conference on Management of Data"],
    "SIGKDD": ["Knowledge Discovery and Data Mining"],
    "SIGIR": ["International Conference on Information Retrieval"],
    "PLDI": ["Programming Language Design and Implementation"],
    "POPL": ["Principles of Programming Languages"],
    "SOSP": ["Operating Systems Principles"],
    "OSDI": ["Operating Systems Design and Implementation"],
    "SIGCOMM": ["Computer Communication", "Computer Communications"],
    "MobiCom": ["Mobile Computing and Networking"],
    "NSDI": ["Network System Design and Implementation"],
    "USENIXSecurity": ["USENIX Security Symposium", "Security Symposium"],
    "S&P": ["Symposium on Security and Privacy"],
    "NDSS": ["Network and Distributed System Security"],
    "EUROCRYPT": ["Advances in Cryptography"],
    "CRYPTO": ["Advances in Cryptology"],
    "ASPLOS": ["Architectural Support for Programming Languages"],
    "ISCA": ["Computer Architecture"],
    "PPoPP": ["Principles and Practice of Parallel Programming"],
    "HPCA": ["High Performance Computer Architecture"],
    "MICRO": ["Microarchitecture"],
    "STOC": ["Symposium on the Theory of Computing"],
    "SODA": ["Discrete Algorithms"],
    # ── 期刊 ────────────────────────────────────────────────────────
    "TPAMI": ["Transactions on Pattern Analysis and Machine Intelligence"],
    "IJCV": ["International Journal of Computer Vision"],
    "JMLR": ["Journal of Machine Learning Research"],
    "AI": ["Artificial Intelligence"],
    "TOG": ["Transactions on Graphics"],
    "TIP": ["Transactions on Image Processing"],
    "TVCG": ["Visualization and Computer Graphics"],
    "TMM": ["Transactions on Multimedia"],
    "TOPLAS": ["Transactions on Programming Languages and Systems"],
    "TOSEM": ["Transactions on Software Engineering and Methodology"],
    "TKDE": ["Transactions on Knowledge and Data Engineering"],
    "TODS": ["Transactions on Database Systems"],
    "TOIS": ["Transactions on Information Systems"],
    "TSE": ["Transactions on Software Engineering"],
    "TOCS": ["Transactions on Computer Systems"],
    "JACM": ["Journal of the ACM"],
    "TIT": ["Transactions on Information Theory"],
    "SICOMP": ["SIAM Journal on Computing"],
    "IANDC": ["Information and Computation"],
    "SCIS": ["Science China Information Sciences"],
}

# 「更名」条目在 CCF 里的现名 → 旧名也算同一场会
_OLD_ALIAS: Dict[str, List[str]] = {
    "ACMSIGOPSATC": ["USENIXATC", "USENIXAnnualTechnicalConference"],
    "TON": ["IEEE/ACMTransactionsonNetworking"],
    "VR": ["IEEEVirtualReality"],
    "WWW": ["InternationalWorldWideWebConference", "TheWebConference"],
}

# Workshop / Short Paper / Demo —— CCF 目录明写不计入
_NOT_COUNTED = re.compile(
    r"\bworkshops?\b|\bshort\s+paper|\bdemo\s+paper|\bstudent\s+"
    r"research\s+workshop|\bextended\s+abstract", re.I)

# 名字里带这些词，会议本身就不是 CCF A 类。
#
# ⚠ 为什么需要一张「负向」名单：CCF A 里 **ACL** 的别名是
#   「Association for Computational Linguistics」，而 NAACL / Findings of ACL
#   的字符串里也**完整包含**这串字；期刊 **AI** 的别名是
#   「Artificial Intelligence」，而 IJCAI 的全称
#   「International Joint Conference on Artificial Intelligence」也完整包含它 ——
#   而 IJCAI 在**第七版已被降到 B 类**（网上中文资料还都写着它是 A 类）。
#   不显式排掉，就是给 B 类论文挂 A 类标签。
#
# ⚠ **缩写和全称都得列**：实测「International Joint Conference on
#   Artificial Intelligence」这条里根本没有 "IJCAI" 三个字母 ——
#   只排缩写的话，这条照样挂上期刊 AI 的标签。
#
# 一条条都有理由，不是「看着眼熟就加」：
#   Findings   → 短文集，目录明写 Short Paper 不计入
#   NAACL/EACL/COLING/LREC/EMNLP → B 类
#   IJCAI      → 第七版降到 B 类
#   WSDM/ECCV  → B 类


def _words(*parts: str) -> str:
    """多词短语 → 可跨任意空白/换行的正则（原始文本未必压过空格）。"""
    return r"\s+".join(parts)


_NOT_A = re.compile(
    r"\bfindings\b"                      # Findings of ACL/EMNLP：短文集
    r"|\bNAACL\b|\bEACL\b"               # B 类
    r"|\bCOLING\b|\bLREC\b"              # B 类
    r"|\bEMNLP\b"                        # B 类（ACL 是 A，EMNLP 不是，别连坐）
    r"|\bIJCAI\b"                        # 第七版已降到 B 类（简称）
    r"|" + _words("International", "Joint", "Conference", "on",
                  "Artificial", "Intelligence") +   # ↑ 同一场的全称
    r"|\bWSDM\b|\bECCV\b"                # B 类
    , re.I)

# 缩写必须**紧挨着年份**才算 venue（规矩 3）
_YEAR = re.compile(r"^\s*[，,、.\-–—:：]?\s*(19|20)\d{2}\b")
# 缩写被括号/方括号/引号包住
_BRACKETED = re.compile(r"[\(\[\{“\"'‘]\s*([^\(\)\[\]{}“”\"'']{2,40}?)\s*[\)\]\}”\"'’]")


def _norm(s: str) -> str:
    """归一：去标点与空格、全大写。

    █ 关键一：**不往里塞空格**。PDF 抽出来的全称是单词连写的
      （`TransactionsonComputerSystems`），真实来源给的是带空格的
      （`ACM Transactions on Computer Systems`）。两种都试。

    █ 关键二：`&` 先展开成 ` and ` 再去标点。实测真实来源里
      「ACM SIGKDD International Conference on Knowledge Discovery
      **&** Data Mining」用 `&`，而 CCF 全称里写的是 `and` ——
      不做这步展开，这个真实存在的 A 类会议名对不上。
    """
    s = (s or "").replace("&", " and ")
    s = re.sub(r"[^0-9A-Za-z一-鿿]", "", s)
    return s.upper()


# 子串匹配的长度门槛：**只有够长的键才允许在整段文本里滑窗找**。
#
# 12 以下的键（"AI" / "SC" / "FM" / "VR" / "MICRO" / "Security" / "Multimedia"…）
# 会在正常句子里到处撞：实测 "Science" 里就藏着 "SC"、
# "Microsoft" 里藏着 "MICRO"。所以短键只走**整段/整词**两条路。
_SUBSTR_MIN = 16


def _candidates(name: str) -> List[str]:
    """同一文本的两种形态：原样（带空格）与压紧（无空格）。"""
    return [name or "", re.sub(r"[\s\-]+", "", name or "")]


def _build_index() -> Tuple[Dict[str, Tuple[str, str]], Dict[str, Tuple[str, str]]]:
    exact: Dict[str, Tuple[str, str]] = {}
    substr: Dict[str, Tuple[str, str]] = {}
    jour = {e["abbr"] for e in CCF_A_JOURNAL}

    def put(key: str, abbr: str, kind: str) -> None:
        # 会议至少 2 个字符、期刊至少 3 个：
        # "SC"（Science China）作为期刊键会在 "ComputerScience" 里撞车。
        if len(key) < (2 if kind == "会议" else 3):
            return
        exact.setdefault(key, (abbr, kind))
        if len(key) >= _SUBSTR_MIN:
            substr.setdefault(key, (abbr, kind))

    for e in CCF_A_CONF:
        # ⚠ **不要对 full 做 .split()**（2026-10-06 实测踩出来的）。
        #   PDF 抽出来的全称常在中间带空格：FOCS 的是
        #   `IEEEAnnualSymposiumonFoundationsofComputer Science`，
        #   切开会掉出 `Science` 这种无意义 token 到处撞 ——
        #   实测把「Journal of Computer Science and Technology」判成了 FOCS。
        #   整串注册（一律归一压紧），跨词形态交给上面的手写别名表。
        for a in ([e["abbr"]] + _ACRONYM_ALIASES.get(e["abbr"], [])
                 + _FULLNAME_ALIASES.get(e["abbr"], []) + [e["full"]]):
            put(_norm(a), e["abbr"], "会议")
    for e in CCF_A_JOURNAL:
        for a in ([e["abbr"]] + _ACRONYM_ALIASES.get(e["abbr"], [])
                 + _FULLNAME_ALIASES.get(e["abbr"], []) + [e["full"]]):
            put(_norm(a), e["abbr"], "期刊")
        mo = re.search(r"（原([^）]{2,90})）", e.get("old") or "")
        if mo:
            put(_norm(mo.group(1)), e["abbr"], "期刊")
    for _new, _olds in _OLD_ALIAS.items():
        for o in _olds:
            put(_norm(o), _new.strip(), "期刊" if _new in jour else "会议")
    return exact, substr


_INDEX, _SUBSTR_INDEX = _build_index()

# 短键（缩写）集合：只能靠「挨着年份 / 被括号包住 / 整段就它」命中
_ACRONYM: Dict[str, Tuple[str, str]] = {
    k: v for k, v in _INDEX.items() if len(k) <= 8
}


def _acronym_hits(raw: str, cand: str, best_len: int,
                   best: Optional[Dict[str, Any]]) -> Tuple[int, Optional[Dict[str, Any]]]:
    """缩写路径：只认「挨着年份」「被括号包住」「整段就它」三种上下文。"""
    # (a) 整段就是这个缩写
    whole = _norm(cand)
    hit = _ACRONYM.get(whole)
    if hit and len(whole) > best_len:
        best_len, best = len(whole), {"venue": hit[0], "kind": hit[1],
                                      "matched_on": cand}
    # (b) 紧挨着年份：NeurIPS 2024 / CVPR 2022 / ICLR 2025
    for m in re.finditer(
            r"\b([A-Za-z][A-Za-z0-9]{1,7}(?:[&\-][A-Za-z0-9]{1,7})?)"
            r"([\s\S]{0,4}?)(19|20)\d{2}\b", cand):
        tk = _norm(m.group(1))
        hit = _ACRONYM.get(tk)
        if hit and len(tk) > best_len:
            best_len, best = len(tk), {"venue": hit[0], "kind": hit[1],
                                       "matched_on": m.group(1)}
    # (c) 被括号包住：IEEE/CVF … (CVPR) / ACM MM
    for m in _BRACKETED.finditer(raw):
        tk = _norm(m.group(1))
        hit = _ACRONYM.get(tk)
        if hit and len(tk) > best_len:
            best_len, best = len(tk), {"venue": hit[0], "kind": hit[1],
                                       "matched_on": m.group(1)}
    return best_len, best


def match_ccf_a(text: str) -> Optional[Dict[str, Any]]:
    """这段文字里有没有 CCF A 类的会议/期刊？返回 None 表示**没有识别出**。

    返回 `{"venue","kind","matched_on"}`；`matched_on` 是命中的那个写法，
    供排查「为什么这条被判成 A」用。

    ⚠ 返回 None 的意思是「**不知道 / 不是**」，不是「一定不是」。
      界面上必须区分这两者 —— 见 chat.py 里的徽章文案。
    """
    raw = (text or "").strip()
    if not raw:
        return None

    # 规矩 2 + 负向名单：先排除，再匹配。
    # 顺序要紧：先排除能让上面那些真·B 类（NAACL/IJCAI/ECCV…）
    # 连「全称子串」这条路都走不到。
    if _NOT_COUNTED.search(raw) or _NOT_A.search(raw):
        return None

    best: Optional[Dict[str, Any]] = None
    best_len = 0
    for cand in _candidates(raw):
        key = _norm(cand)
        if len(key) < 2:
            continue
        # ① 整段精确命中（最可信）
        hit = _INDEX.get(key)
        if hit and len(key) > best_len:
            best_len = len(key)
            best = {"venue": hit[0], "kind": hit[1], "matched_on": cand}
        # ② 够长的全称在整段里滑窗（真实来源常带包装前缀/后缀：
        #    「Proceedings of the 41st …」「IEEE/CVF Conference on …」）
        if len(key) >= _SUBSTR_MIN:
            for sub, hit in _SUBSTR_INDEX.items():
                if len(sub) > best_len and sub in key:
                    best_len = len(sub)
                    best = {"venue": hit[0], "kind": hit[1], "matched_on": sub}
        # ③ 缩写：必须挨着年份 / 被括号包住 / 整段就它
        best_len, best = _acronym_hits(raw, cand, best_len, best)
    return best


# 参与判定的字段，按**可信度**从高到低。title 不在其中（规矩 5）。
_FIELDS = ("journal_ref", "venue", "source", "comment")
_RECORDED = {"journal_ref", "venue", "source"}   # 出版方/索引方登记的


def annotate(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """给检索结果逐条盖上 `ccf` 字段（识别不出就是 None，不猜）。

    按可信度顺序试各字段，第一个识别的胜出 —— `journal_ref` 是见刊记录，
    `comment` 是作者自述。同一条结果两个字段都命中时取更可信的那个。
    """
    out = []
    for r in results or []:
        r = dict(r or {})
        hit = None
        field = ""
        for f in _FIELDS:
            v = str(r.get(f) or "").strip()
            if not v:
                continue
            m = match_ccf_a(v)
            if m:
                m = dict(m)
                m["from_field"] = f
                # 记录在案 vs 作者自述 —— 界面据此措辞，不能一律说「发表于」
                m["confidence"] = ("记录在案" if f in _RECORDED else "作者自述")
                hit = m
                break
        r["ccf"] = hit
        out.append(r)
    return out


def ccf_a_only(results: List[Dict[str, Any]]
               ) -> Tuple[List[Dict[str, Any]], int]:
    """只留识别出 CCF A 的。返回 (保留的, 因未被识别而丢掉的条数)。

    丢掉的数量一定要返回并显示 —— 「10 条里只剩 2 条」如果不说，
    用户会以为搜索只找到了 2 篇。

    ⚠ 被丢的**不等于不是 A**：arXiv 的 comment 约 90% 有值，
      但那 10% 空的、以及 comment 里只写了「to appear」而不写会议名的，
      在这里与 B 类论文无法区分。界面上必须说「未识别出」而不是「不是 A」。
    """
    kept = [r for r in (results or []) if r.get("ccf")]
    return kept, len(results or []) - len(kept)


def describe() -> str:
    return ("CCF A 类名单：会议 %d 个 / 期刊 %d 个（%s）"
            % (len(CCF_A_CONF), len(CCF_A_JOURNAL), CCF_EDITION))