# -*- coding: utf-8 -*-
"""venue 取值的**归一**判据：把同一家 venue 的不同写法并成**一个桶**。

## 为什么需要这一份

⚖ 界面四件事第 ① 件（浏览维度）里有一条「**发表 venue**」。
⚖ 真库实测（2026-10-21，服务器 zju-53 · 副本 6.5 GB · 18,962 篇）：

    来源                                  篇数      不同取值
    ─────────────────────────────────────────  ─────────  ─────────
    `meta_json.categories.venue`（旧来源）      22        4
    `papers.venue`（DB 列，docstring 说不能用）  15,229     10
    `meta_json.venue_status.venue`（真相）     17,413     38   ← level='accepted'

⚖⚠ **38 个取值不是 38 个 venue** —— 同一个会议有多种写法：

    `ICML 2026 (PMLR v306)` 6,552 篇   `ICML` 309 篇   `ICML 2026` …
    `CVPR 2026` 4,042 篇               `CVPR` 338 篇
    `ACL 2026 长文` 2,222 篇           `ACL` 240 篇
    `Findings of ACL 2026` 2,163 篇

⇒ **不归一就是「看着能用、其实骗人」**：用户点 ICML 只拿到 309 篇，
而界面那个桶叫「ICML」⇒ 用户以为库里 ICML 就这么点。
⇒ 归一后是 **25~26 个桶，覆盖 17,411 篇**。

⚖⚠ **为什么归一只在「不同取值」上做**：全库 18,962 篇的 `venue_status.venue`
只有 38 个不同取值 ⇒ 归一的工作量是 38 次纯函数调用，**不是** 18,962 次。
⇒ 所以「常态零额外查询」是能做到的（见 `app/backend/library.py`）。

## 口径（四条规则，顺序要紧）

1. **去括注**：`ICML 2026 (PMLR v306)` → `ICML 2026`
   （括注里是卷号/出版社，不是 venue 名的一部分）
2. **去所有 4 位年份**：`ICML 2026` → `ICML`、`CVPR 2026` → `CVPR`
   ⚖ **年份不是 venue 的一部分** —— 年份是**另一个维度**（`year`）。
   混进去会让「按 venue 筛」把不同年份的论文混成一桶。
3. **压空白、去首尾标点**。
4. **结尾是介词/连词 ⇒ 不成形（None）**：`Journal of` ⇒ None
   ⚖ 这种取值**不是**一个 venue（它是期刊名的开头，被截断了）⇒
   留在桶里就是给用户一个点进去空空如也的选项。

## 明确**不做**的事

⚖ **不合并 track 变体**：`ACL 长文` / `ACL 短文` / `ACL 产业赛道` /
`Findings of ACL` **各成一桶**。
⚖ 理由：它们是**不同的 track**（不同的投稿轨道），不是同一个会议的两种写法；
⚖ 且与 `core/ccf_venues.py::_NOT_A` 一致 —— 那里明确
**「Findings of ACL 不算 ACL」**（CCF 目录里 Findings 是短文集，不连坐 ACL）。

⚖ **不判断 venue「真不真」**：本模块只做**写法归一**，不碰真假判定
（那是 `db/venue_status.py` 的活：L1 accepted / L2 mentioned / L3 unknown）。
⚖ 两件事混在一起就会出现「归一顺手把证据等级也改了」⇒ 口径分家。

## 用法

    from core.venue_canon import canonical_venue
    canonical_venue("ICML 2026 (PMLR v306)")  # → 'ICML'
    canonical_venue("ACL 2026 长文")          # → 'ACL 长文'
    canonical_venue("Journal of")             # → None
    canonical_venue("")                       # → None
"""
from __future__ import annotations

import re
from typing import Optional

__all__ = ["canonical_venue", "CANONICAL_VENUE_RULES"]

#: 规则说明（写在这里是为了让「口径」有个能被人读到的落点，
#: 而不只是散在代码的注释里）。判据见上面的 docstring。
CANONICAL_VENUE_RULES = (
    "去括注 → 去所有 4 位年份 → 压空白去首尾标点 → 结尾是介词/连词则不成形",
)

# 括注：`(PMLR v306)` / `(Oral)` / `（Poster）`（中英文括号都算）
_PAREN_RE = re.compile(r"[（(][^（()）]*[)）]")

# 4 位年份：`(19|20)\d{2}`
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")

# 连续空白
_WS_RE = re.compile(r"\s+")

# 首尾标点（去掉后不该再留分隔符）
_EDGE_PUNCT = " \t\r\n,;:.-–—·_/\\|"

# ⚖ 结尾落在这些词上 ⇒ 取值**不成形**（是介词/连词，不是 venue 名）。
# ⚖ 实测踩到的：`Journal of`（期刊名被截断）—— 留在桶里就是空选项。
_TAIL_JUNK = frozenset({
    "of", "and", "or", "the", "a", "an", "in", "on", "at", "for", "with",
    "to", "from", "by", "de", "la", "le", "el", "und", "et", "&",
})


def canonical_venue(raw: object) -> Optional[str]:
    """把一个 venue 的**原始写法**归一成桶名；不成形时返回 ``None``。

    ⚖ 这是**纯函数**：不查库、不读配置、不看时间 ⇒ 判据、探针、
    后端三处调用得到的结果逐位一致。

    Args:
        raw: 原始取值（``str`` / ``None`` / 任何能 ``str()`` 的东西）。

    Returns:
        归一后的桶名；取值不成形（空、只有年份、结尾是介词）时返回 ``None``。
    """
    if raw is None:
        return None
    try:
        s = str(raw).strip()
    except Exception:                    # noqa: BLE001 —— 防御性：任何坏输入都不许炸
        return None
    if not s:
        return None

    # ① 去括注
    s = _PAREN_RE.sub(" ", s)
    # ② 去所有 4 位年份
    s = _YEAR_RE.sub(" ", s)
    # ③ 压空白、去首尾标点
    s = _WS_RE.sub(" ", s).strip(_EDGE_PUNCT).strip()
    if not s:
        return None

    # ④ 结尾是介词/连词 ⇒ 不成形
    last = s.rsplit(" ", 1)[-1].lower()
    if last in _TAIL_JUNK:
        return None

    return s
