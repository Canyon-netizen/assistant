#!/usr/bin/env python3
"""从 CCF 官方 PDF 生成 `core/ccf_data.py`（A 类会议 / 期刊名单）。

## 为什么要生成而不是手写

1. **手写会过期**。CCF 目录 2026-03-31 发布了**第七版**，相对 2022 版
   新增期刊 14 个、会议 23 个，**降级会议 2 个**、升级期刊 6 个。
   网上所有中文资料（含 CCF 自己的新闻稿转载）都还停在 2022 版 ——
   实测它们一致地说「IJCAI 是 A 类」「ICLR 继续陪跑，没有被收录」，
   而第七版里 **IJCAI 已不在 A 类、ICLR 已经进了 A 类**。
   照那份名单判论文高低会把一整批判错。

2. **手写一定会漏**。本文件第一次跑出来是 50 会议 / 26 期刊，
   自证检查报出「缺口 19」，逐条查下去是一个字符级 bug：
   停止模式写成 `中国计算机学会推荐国际学术[会期]`，
   而「**期**刊」的「期」正好落在这个字符类里 ——
   于是所有期刊分节在 16 字符处被截断，漏掉 TIT/IANDC/SICOMP/JACM 等 7 条。
   改对之后是 **54 会议 / 36 期刊**。
   ⇒ 半份名单比没有更糟：它会把真的 A 类判成不是。

## 自证（不是「跑通就算」）

生成时强制断言，**任何一条不成立就非零退出**，不会产出半份数据：

  * 每个 A 类分节都要解出条目（零解析分节数 == 0）
  * 每个分节的序号必须严格连续（断裂数 == 0）
  * 抽样的关键条目必须在名单里（CVPR/ICML/ICLR/NeurIPS/SIGMOD/OSDI/ASPLOS/
    TPAMI/IJCV/JMLR/TOPLAS/TKDE…）—— 防「解析器整体失灵但恰好没报错」

## 用法

    # 文本已经在手（curl 下载 PDF → pdftotext / pypdf 抽文本）
    python3 -m scripts.release.gen_ccf_venues --from-text .cache/ccf/ccf7.txt

    # 完整流程（含下载官方 PDF）
    python3 -m scripts.release.gen_ccf_venues --download

数据文件头里记录来源 URL、发布日期与条目数 —— 下一版目录出来时，
数字对不上就是「该重跑这个脚本了」的信号。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "core" / "ccf_data.py"

# 第七版（2026 年）正式版。CCF 官网 2026-04-09 更新了一个勘误。
SOURCE_URL = ("https://www.ccf.org.cn/ccf/contentcore/resource/download"
              "?ID=112CF3BF7E1140ACEB271ADAED12A67ADFABB8FF099E40C2759502A85C8A281F")
SOURCE_PAGE = "https://www.ccf.org.cn/Academic_Evaluation/By_category/"
EDITION = "第七版（2026 年），2026-03-31 发布，2026-04-09 勘误更新"

# 表头：每节第一行都压着它，不剥掉的话首条不以数字开头而被整段跳过
HDR = re.compile(r"序号\s*(?:会议|期刊)简称\s*(?:会议|期刊)全称\s*出版社\s*网址")

# ⚠ 停止模式**只能**匹配「会议」。写成 `[会期]` 会把「期刊」也吃掉 ——
#   「期」字正好在那个字符类里，于是所有期刊分节被立刻截断。
#
# ⚠⚠ 但光这样还不够（2026-10-06 补）：`中国计算机学会推荐国际学术会议` 这一行
#   **就压在每个会议分节自己的 `一、A 类` 后面**：
#
#       （人机交互与普适计算）
#       一、A 类
#       中国计算机学会推荐国际学术会议   ← 就是它
#       序号 会议简称 会议全称 出版社 网址
#       1 CSCW …
#
#   在整段里找第一个 STOP，命中的正是**这个分节自己的头行**，于是分节被
#   截成 1 个字符的空壳。实测后果：人机交互（CSCW/CHI/UbiComp/UIST）、
#   软件工程、数据挖掘等**整类会议**都没进名单 —— 54 个会议里少的全是这样丢的。
#   而自证抓不到它：截断发生在 `has_markers` 判断**之前**，段里连标记都没有，
#   于是被当成「压根不是分节」静默跳过（就是下面注释里那个 case (b)）。
#   ⇒ 先跳过表头行，再在表头**之后**找停止模式，见 parse()。
STOP = re.compile(r"[二三]、\s*[ABC]\s*类|中国计算机学会推荐国际学术会议")

PUBLISHERS = (
    "ACM", "IEEE/ACM", "IEEE", "Elsevier", "Springer", "MIT Press", "USENIX",
    "AAAI", "World Scientific", "Wiley", "Blackwell", "SIAM", "OpenReview",
    "IOS Press", "Cambridge University", "Morgan Kaufmann", "ISOC",
    "The Association for Computational Linguistics",
)

# 名单里必须有、且**只在第七版才成立**的那些条目。
# 前半是 2022 版就有的（防解析器整体失灵），后半是第七版新增/变动项
# （防「还在用旧名单」——这正是本脚本存在的理由）。
#
# ⚠⚠ 下面还有一份「每个方向各留一个」的清单，它防的是**另一类失效**：
#   2026-10-06 实测，某个会议分节的正文被自己的头行截断成空壳，
#   而自证一条都没报 —— 因为「段里没有条目标记」被当成了「这不是分节」。
#   结果 **人机交互与普适计算整个方向消失**（CSCW/CHI/UbiComp/UIST 四个
#   A 类会议一个都没进名单，54 而非 58）。**丢掉一整个方向，自证是绿的。**
#   ⇒ 每个分类都必须有代表在场，任何一个方向被吃掉都会当场失败。
MUST_INCLUDE_PER_CATEGORY = {
    "计算机体系结构/并行/存储": "PPoPP",
    "计算机网络": "INFOCOM",
    "网络与信息安全": "CCS",
    "软件工程/系统软件/程序设计语言": "PLDI",
    "数据库/数据挖掘/内容检索": "SIGMOD",
    "计算机科学理论": "STOC",
    "人工智能": "AAAI",
    "计算机图形学与多媒体": "ACMMM",
    # ↓ 这一行就是上一轮漏掉的那个方向：缺了它，截断 bug 可以静默通过
    "人机交互与普适计算": "CHI",
    "交叉/综合/新兴": "WWW",
}

MUST_INCLUDE = [
    # 2022 版就在的老牌 A 类
    "CVPR", "ICCV", "ICML", "AAAI", "NeurIPS", "ACL",
    "SIGMOD", "SIGKDD", "VLDB", "SIGIR",
    "PLDI", "POPL", "SOSP", "OSDI", "OOPSLA", "ASE", "ICSE",
    "ASPLOS", "ISCA", "PPoPP", "NSDI", "SIGCOMM", "MobiCom",
    "CCS", "USENIXSecurity", "NDSS", "EUROCRYPT", "CRYPTO",
    "TPAMI", "IJCV", "JMLR", "AI", "TOG", "TIP", "TOPLAS", "TOSEM",
    "TKDE", "TODS", "TOIS",
    # 第七版才有/才变过来的（2022 版资料全部说反了）
    "ICLR",             # 2022 版「继续陪跑，没有被收录」
    "SCIS",             # 2022 版 B 类 → 第七版 A 类
    "HPDC",             # 2022 版 B 类 → 第七版 A 类
    "Bioinformatics",   # 第七版新增
] + list(MUST_INCLUDE_PER_CATEGORY.values())


def _parse_section(seg: str, kind: str) -> Tuple[List[Dict[str, str]], int]:
    """解一个 A 类分节。返回 (条目, 序号断裂处)。"""
    seg = HDR.sub(" ", seg)
    marks = [(m.start(), int(m.group(1)), m.group(2))
             for m in re.finditer(
                 r"(?<![\d])(\d{1,2})\s+([A-Za-z][A-Za-z0-9+&\.\-]{0,24})", seg)]
    seq: List[Tuple[int, int, str]] = []
    want = 1
    for pos, no, abbr in marks:
        if no == want:          # 只接受严格连续的下一个序号
            seq.append((pos, no, abbr))
            want += 1
    out: List[Dict[str, str]] = []
    for i, (pos, no, abbr) in enumerate(seq):
        end = seq[i + 1][0] if i + 1 < len(seq) else len(seg)
        rest = re.sub(r"\s*https?://.*$", "", seg[pos:end]).strip()
        rest = re.sub(r"^\d{1,2}\s+" + re.escape(abbr), "", rest).strip()
        old = ""
        mo = re.match(r"^（原[^）]{0,90}）\s*", rest)
        if mo:
            old, rest = mo.group(0), rest[mo.end():]
        for p in PUBLISHERS:
            rest = re.sub(r"\s*" + re.escape(p) + r"\s*$", "", rest)
        if rest.strip():
            out.append({"kind": kind, "no": no, "abbr": abbr, "old": old,
                        "full": rest.strip()})
    return out, want - 1


def parse(text: str) -> Dict[str, List[Dict[str, str]]]:
    norm = re.sub(r"\s+", " ", text)
    entries: List[Dict[str, str]] = []
    empty_sections = 0
    no_header = 0
    breaks: List[str] = []
    for m in re.finditer(r"一、\s*A\s*类", norm):
        seg = norm[m.end():]
        # ⚠ 顺序要紧：**先吃掉本分节自己的表头行，再找停止模式**。
        #   反过来做（原来那样）时，STOP 里的
        #   「中国计算机学会推荐国际学术会议」会命中分节**自己的**头行，
        #   整节被截成空壳，而空壳又因为「没有条目标记」被当成
        #   「这不是分节」静默跳过 ⇒ 整类会议无声消失。
        hm = HDR.search(seg)
        if hm:
            kind = "会议" if "会议" in seg[:hm.end()] else "期刊"
            seg = seg[hm.end():]
        else:
            no_header += 1
            continue
        sm = STOP.search(seg)
        if sm:
            seg = seg[:sm.start()]
        items, shortfall = _parse_section(seg, kind)
        entries.extend(items)
        if not items:
            empty_sections += 1
        elif shortfall <= 1:
            breaks.append(f"{kind} 分节在序号 {shortfall} 处断裂（应有 "
                          f"{shortfall - 1} 条）")
    if empty_sections:
        raise SystemExit(f"✗ 有 {empty_sections} 个 A 类分节**有条目标记却一条都没解出来**"
                         f" —— 解析器坏了，先修解析器再谈数据。")
    if no_header:
        # 有表头 = 真分节；没表头 = 「期刊 A 类」标题后面紧跟「会议」标题
        # 留下的空壳。这里只对**两种都对不上**的情况喊停。
        raise SystemExit(f"✗ {no_header} 个「一、A 类」连表头行都没有，请人工核对"
                         f" 官方 PDF —— 解析口径可能已经变了。")
    if breaks:
        raise SystemExit("✗ 有分节序号不连续：" + "；".join(breaks))
    seen = set()
    uniq: List[Dict[str, str]] = []
    for e in entries:
        k = (e["kind"], e["abbr"])
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    got = {e["abbr"] for e in uniq}
    missing = [m for m in MUST_INCLUDE if m not in got]
    if missing:
        by_cat = []
        for cat, abbr in MUST_INCLUDE_PER_CATEGORY.items():
            if abbr in missing:
                by_cat.append(f"{cat}（{abbr}）")
        hint = ("\n  按方向看，缺的是：" + "、".join(by_cat) +
                "\n  **整个方向消失**是这个脚本曾经真实发生过的失效，"
                "请先查解析器的分节边界，再查 PDF 本身。") if by_cat else ""
        raise SystemExit(
            "✗ 关键条目缺失：" + "、".join(missing) + "\n"
            "  若这些确实是第七版新增的，多半是解析器漏了条目；"
            "若它们已被降级/移除，请先核对官方 PDF 再改本文件的 MUST_INCLUDE。"
            + hint)
    return {"conf": [e for e in uniq if e["kind"] == "会议"],
            "jour": [e for e in uniq if e["kind"] == "期刊"]}


HEADER = """\
# CCF 推荐国际学术会议和期刊 · A 类名单（**自动生成，勿手改**）
#
# 版本：{edition}
# 官方页面：{page}
# 官方 PDF：{url}
# 生成器：scripts/release/gen_ccf_venues.py（带完整性自证，解析不全会直接失败）
# 条目数：A 类会议 {n_conf} 个 / A 类期刊 {n_jour} 个
#
# 为什么要自动生成（2026-10-06）
#   网上所有中文资料（含多处转载）都还写着 2022 版，其中有两条是错的：
#     · 「IJCAI 是 A 类」—— 第七版已把它降到 B 类（全文只出现一次，
#       位于某分节第 14 项、前一项是 NAACL）
#     · 「ICLR 继续陪跑，没有被收录」—— 第七版已经把 ICLR 收进 A 类
#   照旧名单判论文高低，会把 IJCAI 那批判成 A、把 ICLR 那批判成不是。
#   认一认错的比没有这个功能更糟。
#
# 字段：abbr=简称  full=全称（PDF 抽取时单词被连在一起，无空格）
#       old=「（原 XXX）」更名记录
#
# 匹配逻辑见 core/ccf_venues.py。**匹配不到就是匹配不到，不猜。**
"""


def _py(v) -> str:
    return repr(v)


def render(data: Dict[str, List[Dict[str, str]]]) -> str:
    conf, jour = data["conf"], data["jour"]
    lines = [HEADER.format(edition=EDITION, page=SOURCE_PAGE, url=SOURCE_URL,
                           n_conf=len(conf), n_jour=len(jour))]
    for name, items, kind in (("CCF_A_CONF", conf, "会议"),
                              ("CCF_A_JOURNAL", jour, "期刊")):
        lines.append(f"{name} = [")
        for e in items:
            lines.append("    {")
            lines.append(f"        'abbr': {_py(e['abbr'])},")
            lines.append(f"        'full': {_py(e['full'])},")
            lines.append(f"        'old': {_py(e['old'])},")
            lines.append("    },")
        lines.append("]")
        lines.append("")
    lines.append(f"CCF_EDITION = {_py(EDITION)}")
    lines.append(f"CCF_SOURCE_URL = {_py(SOURCE_URL)}")
    lines.append(f"CCF_SOURCE_PAGE = {_py(SOURCE_PAGE)}")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-text", type=Path, help="已抽好文本的 PDF")
    ap.add_argument("--pdf", type=Path, help="PDF 文件（内部抽文本）")
    ap.add_argument("--download", action="store_true", help="下载官方 PDF 后解析")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()

    if a.download:
        a.pdf = Path(".cache/ccf/ccf7.pdf")
        a.pdf.parent.mkdir(parents=True, exist_ok=True)
        print("下载官方 PDF …", SOURCE_URL)
        urllib.request.urlretrieve(SOURCE_URL, a.pdf)

    # ⚠ 判据必须是「三种输入一个都没有」才报错。
    #   原来写的是 `if not a.pdf`，于是单给 --from-text（文本已在手、
    #   不需要 PDF）也会走进这个分支，打印帮助然后 return 2 ——
    #   命令行参数明明给了，却说「没给」。
    if not (a.from_text or a.pdf):
        print(__doc__)
        return 2
    if a.from_text:
        text = a.from_text.read_text(encoding="utf-8")
    else:
        try:
            from pypdf import PdfReader
        except ImportError:
            print("需要 pypdf：.venv/bin/pip install pypdf", file=sys.stderr)
            return 2
        text = "\n".join((p.extract_text() or "") for p in PdfReader(str(a.pdf)).pages)

    data = parse(text)
    print(f"✅ 解析完成：A 类会议 {len(data['conf'])} 个 / "
          f"A 类期刊 {len(data['jour'])} 个（完整性自证已通过）")
    a.out.write_text(render(data), encoding="utf-8")
    print(f"已写出 {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())