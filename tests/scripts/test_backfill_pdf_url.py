# -*- coding: utf-8 -*-
"""`tests/scripts/test_backfill_pdf_url.py` — 三个源的 PDF url **真的对吗**

## 为什么要有这个文件（2026-10-12 实测抓到）

真库 18749 篇里，**ICML 2026 有 6552 篇、CVPR 2026 有 4042 篇，
`chunk_basis` 全是 `api`** —— 也就是只有标题+摘要，**一篇正文都没有**。
对照 ACL 2026：**99% 有正文**（4533/4613）。

⇒ 合计 **10594 篇（占全库 56.5%）**「有 chunk 但没有正文」，
而它们所在的两个会场 PDF 都是**公开可下**的。
所以这不是数据不可得，是**管线缺口**。

## 查出来的三个错（`scripts/papers/backfill_proceedings.py`）

`SOURCES` 里 `cvf` 的生成器是：

    lambda u: u.rstrip("/").replace(".htm", ".pdf")

1. ⚠ **`.htm` 是 `.html` 的前缀子串** ⇒ `"....html"` 被替换成 `"....pdfl"`，
   尾巴上留一个孤零零的 `l`。实测 HTTP **404**。
2. ⚠ 就算修好 ①，路径段也错：CVF 的页面在 `.../html/<slug>.html`，
   **PDF 在 `.../papers/<slug>.pdf`**。实测「只修 ①」仍 **404**，
   「换 `papers/`」才 **HTTP 200 + `%PDF-` magic**。
3. ⚠ `_fetch_one` 用 `args.prefix`（**逗号串**）取生成器，而
   `preflight` / `select_candidates` 都按前缀分别处理 ⇒
   `--prefix pmlr,cvf` 会 `SOURCES["pmlr,cvf"]` ⇒ **KeyError**。
   而 dry-run 在 `--apply` 之前就 return 了 ⇒ **dry-run 永远看不到它**。

## ⚠ 为什么旧判据没抓到

`tests/scripts/test_backfill_proceedings.py` 有
`test_R9_acl的pdf规则` / `test_R11_pmlr必须走页面取href` /
`test_R12_三个源都要登记` —— **唯独没有一条测 CVF 的生成器**。
R12 只查 `set(SOURCES)` 的**键**存在。

⇒ 「键存在 ≠ 机制生效」：cvf 登记在册（键在），
   而它的生成器产出的 URL 一个都取不到（机制不生效）。
本文件补的正是这条缺的口。

## 判据强度说明

⚠ **不联网**：只验 URL 字符串。真实可达性由 2026-10-12 的实测负责：
    PMLR HTTP 200（1,446,590 字节）· CVF 修复后 3/3 HTTP 200 + `%PDF-`。
⚠ CVF 的 fixture 用**真库里的真实长 slug**，不是短名字 ——
    短 slug 会让「截断/路径段」这类错误测不出来。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_proceedings.py"


@pytest.fixture()
def m():
    spec = importlib.util.spec_from_file_location("_bp_mod", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_bp_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


# ⚠ 真库里的一条真实 slug（2026-10-12 抄自 cvf: 开头那篇）。
#   保留它的**长度与结构**：CVPR 2026 的 slug 极长（>100 字符），
#   任何截断/通配都会在这里露出来。
_CVF_PAGE = ("https://openaccess.thecvf.com/content/CVPR2026/html/"
             "Xiao_Generalizable_Structure-Aware_Keypoint_Correspondence_for_"
             "Category-Unified_3D_Single_Object_Tracking_CVPR_2026_paper.html")
_CVF_PDF = ("https://openaccess.thecvf.com/content/CVPR2026/papers/"
            "Xiao_Generalizable_Structure-Aware_Keypoint_Correspondence_for_"
            "Category-Unified_3D_Single_Object_Tracking_CVPR_2026_paper.pdf")


# ── W1 CVF 生成器（三个错里有两个在这里）──────────────────────────────

def test_W1_cvf生成器产出的是papers路径下的pdf(m):
    """CVF 的 PDF 在 `/papers/`，页面在 `/html/`。两处都要对。"""
    got = m.SOURCES["cvf"][1](_CVF_PAGE)
    assert got == _CVF_PDF, got
    assert "/papers/" in got and "/html/" not in got, got


def test_W2_cvf绝不能产出pdfl因为htm是html的前缀(m):
    """⚠ 本文件的核心那条：`.htm` 是 `.html` 的**前缀子串**。

    `".html".replace(".htm", ".pdf")` ⇒ `".pdfl"` —— 替换「看起来生效了」
    （`.htm` 确实不见了），却留下一个孤零零的 `l`。
    这类错最容易骗过「断言旧串已消失」式的判据。

    ⚠ 所以这里**双向**断言：既不许出现 `.pdfl`，也要真的以 `.pdf` 结尾。
    """
    got = m.SOURCES["cvf"][1](_CVF_PAGE)
    assert ".pdfl" not in got, f"子串替换踩了 .htm/.html 前缀陷阱：{got}"
    assert got.endswith(".pdf"), got
    # ⚠ 顺带钉住扩展名**唯一**：CVF 页面上可能同时出现别的后缀，
    #   只判「含 pdf」会被 `...pdf?x=1` 之类蒙过去。
    assert got.count(".pdf") == 1, got


def test_W3_cvf生成器对同族页面都成立(m):
    """把真实 slug 换几个前缀变体，确保不是只对那一条凑巧成立。"""
    gen = m.SOURCES["cvf"][1]
    for stem in ("Yang_DirectFisheye-GS", "Jia_CompBench_Benchmarking",
                 "A", "Has.Dots.And-Dashes_v2"):
        page = ("https://openaccess.thecvf.com/content/CVPR2026/html/"
                "%s_CVPR_2026_paper.html" % stem)
        got = gen(page)
        assert got.endswith("_CVPR_2026_paper.pdf"), got
        assert "/papers/" in got and "/html/" not in got, got


# ── W4/W5 ACL 与 PMLR 不得被这次修改带坏（回归锁）──────────────────────

def test_W4_acl规则未被波及(m):
    assert m.SOURCES["acl"][1]("https://aclanthology.org/2026.acl-long.11/") \
        == "https://aclanthology.org/2026.acl-long.11.pdf"


def test_W5_pmlr仍走页面取href而非猜路径(m):
    """⚠ PMLR 的路径规律不稳：`v306/x.pdf` 与 `v306/x/x.pdf` 实测都 404。"""
    assert m.SOURCES["pmlr"][1] is None, "PMLR 不该用固定 URL 生成器"


# ── W6 多前缀：URL 必须按**这一篇自己的前缀**取 ────────────────────────

def test_W6_resolve按论文自身前缀取生成器(m):
    """⚠ `--prefix` 支持逗号，而下载阶段原来用 `args.prefix` 取生成器
    ⇒ `SOURCES["acl,pmlr"]` KeyError。dry-run 在 `--apply` 之前就 return
    ⇒ **只有真开下载才会崩**，所以判据必须直接测这个函数。"""
    assert m.resolve_pdf_url("acl:x-1",
                             "https://aclanthology.org/2026.acl-long.1/") \
        == "https://aclanthology.org/2026.acl-long.1.pdf"
    assert m.resolve_pdf_url("cvf:Xiao_a_CVPR_2026_paper", _CVF_PAGE) \
        == _CVF_PDF


def test_W7_未知前缀必须报错而不是静默拿错的生成器(m):
    """⚠ 判错方向刻意选保守：宁可报错，也**不要**拿别的源的生成器去拼 ——
    那会下到「格式对但内容是另一篇论文」的 PDF，然后按正常路径入库。"""
    with pytest.raises(ValueError):
        m.resolve_pdf_url("nope:x-1", "https://example.org/a.html")


def test_W8_每个登记的源都能解析出url_不许有登记了但拼不出来的(m):
    """⚠ 逐源都跑一遍。
    R12 只查 `set(SOURCES)` 的**键**在不在；这条查的是**每个键都能干活**。
    这正是 cvf 活下来的那个洞。"""
    samples = {
        "acl": "https://aclanthology.org/2026.acl-long.11/",
        "cvf": _CVF_PAGE,
    }
    for pfx in ("acl", "cvf"):
        assert pfx in m.SOURCES, pfx
        url = m.SOURCES[pfx][1](samples[pfx])
        assert url.startswith("https://"), (pfx, url)
        assert url.endswith(".pdf"), (pfx, url)
    # pmlr 走网络（页面取 href），此处只验它确实没被配成固定生成器
    assert m.SOURCES["pmlr"][1] is None


# ── W9 接线：`_fetch_one` 必须**调** `resolve_pdf_url` ─────────────────

def test_W9_下载路径必须调resolve而不能用args_prefix(m):
    """⚠ 本文件最容易漏的一条。

    `_fetch_one` 是 `main()` 里的**闭包**，不跑 `main()` 就调不到它 ——
    于是判据全测 `resolve_pdf_url` 的话，把 `_fetch_one` **改回**
    `SOURCES[args.prefix]` 它照样全绿（函数本身没坏，只是没人调它）。

    ⇒ 这就是「函数存在 ≠ 有人调用」的老坑，只能靠**源码接线**钉住。
    这里读源码而不是真跑 `main()`：真跑要联网 + 写库。
    """
    import inspect
    src = inspect.getsource(m.main)
    assert "resolve_pdf_url(pid, page)" in src, \
        "_fetch_one 没走 resolve_pdf_url —— 它自己拼生成器就会退回 args.prefix"
    assert "SOURCES[args.prefix]" not in src, \
        "下载路径仍在用 args.prefix 取生成器 ⇒ 多前缀运行必 KeyError"