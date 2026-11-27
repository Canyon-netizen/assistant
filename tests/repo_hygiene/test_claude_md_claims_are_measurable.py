"""tests/repo_hygiene/test_claude_md_claims_are_measurable.py

守卫：CLAUDE.md 里几条**具体声称**必须有对应的真实机制，否则它会变成误导。

为什么钉这几条
--------------
CLAUDE.md 是这个仓库的宪法，新会话先读它。历史上它出现过两类漂移，
都属于「读的人会当真」的那种：

  1. ✅ 标记模块写完了，但生产代码零调用方（`c36d891` 已加守卫）
  2. 「已验证端点」列出来的路由其实**没有任何界面在调** ——
     curl 通 ≠ 有人在看

第 2 类刚刚又发生一次：`/onboarding/status` 被写成「进度可见」，
实测前端零调用方。本文件把「这类声称必须能指到消费者」这条规则钉住。

⚠ 断言的范围必须**正好等于**它声称检查的范围。
  搜全文会让被禁字符串出现在文档里时自己把自己判红
  （本文件第一版就踩过：注释里写「进度可见」四个字直接命中）。
  所以下面用行区间切片，范围与 docstring 声称的完全一致。
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = ROOT / "CLAUDE.md"
TEXT = CLAUDE.read_text(encoding="utf-8")


def _section(header: str, until: str) -> str:
    """切出从 header 到 until 之间的那一段，供精确断言。"""
    i = TEXT.index(header)
    j = TEXT.index(until, i)
    return TEXT[i:j]


# ──────────────────────────────────────────────────────────────────
# 1. 「已验证端点」那一段里，不该再出现「进度可见」这种**没有消费者**的措辞
# ──────────────────────────────────────────────────────────────────
def test_已验证端点段不再声称_onboarding_status_进度可见():
    seg = _section("- **已验证端点**", "- **「导入 PDF → 提问」")
    # 允许它出现在「⚠️ ……不成立」的说明里，但不允许作为正面声称
    positive = [
        ln for ln in seg.splitlines()
        if "onboarding/status" in ln
        and "进度可见" in ln
        and not ln.lstrip().startswith(("-", "⚠"))
    ]
    assert not positive, (
        "CLAUDE.md 仍在把 /onboarding/status 说成「进度可见」，"
        f"但它前端零调用方：{positive}"
    )


def test_已验证端点段里_onboarding_status_被标了警示():
    seg = _section("- **已验证端点**", "- **「导入 PDF → 提问」")
    lines = [ln for ln in seg.splitlines() if "onboarding/status" in ln]
    assert lines, "这一段里连 onboarding/status 都没提了 —— 守卫的前提变了，请重新核对"
    assert any(("不成立" in ln or "零调用方" in ln) for ln in lines), (
        f"/onboarding/status 那行应当标明它前端零调用方，实际：{lines}"
    )


# ──────────────────────────────────────────────────────────────────
# 2. 「导入 PDF 走不通」这条事实必须留在文档里
#    （bd42a3b 修了入口，但当时的成因分析是排查这类问题最省时间的部分）
# ──────────────────────────────────────────────────────────────────
def test_导入pdf走不通的成因分析还在文档里():
    assert "内容未上传到后端" in TEXT, (
        "CLAUDE.md 丢了「📎 只记录文件名、不上传到后端」这条实测证据"
    )
    assert "RA_MOUNT_ONLY" in TEXT, (
        "CLAUDE.md 丢了 RA_MOUNT_ONLY 白名单这条成因"
    )


def test_中文召回差距带着实测数字():
    """数字会过期，但「量过」这件事不能丢。

    锚定的是**量过**这个动作，不是具体数值 —— 库一变数值就该重测，
    而重测的前提是有人记得这件事曾经被量过。

    ⚠️ 2026-10-03 这一节的标题改成了「~~…~~ —— 已修，实测已持平」
    （中→英桥接在 4c16f9f/fc9846c/c495707 接上了），所以锚点跟着换。
    换锚点时**不能只把字符串改掉就算完**：原来那条正则
    `| 注意力机制 | **\\d+** |` 只会命中**桥接前**那张旧表，
    也就是说「桥接后的新数据被整段删掉」它照样绿。
    所以下面把两张表分别盯住 —— 旧表是历史对照，新表才是当下的事实。
    """
    seg = _section("- **~~中文提问在本地库", "- **下一步**")

    # 量法本身：必须是调生产函数量的，防止下一个人抄一份量错
    assert "_fts_query" in seg, "应写明是调生产函数量的（防止下一个人抄一份量错）"

    # 桥接前的记录保留作对照（含加粗的命中数那一列）
    assert re.search(r"\|\s*注意力机制\s*\|\s*\*\*\d+\*\*", seg), (
        "桥接前那张对照表应当保留「中文命中数」这一列"
    )

    # 桥接后的实测：新表三列都是数字
    assert "桥接后实测" in seg, (
        "桥接已接上，文档里应当保留桥接后的实测小节"
    )
    assert re.search(r"\|\s*注意力机制\s*\|\s*\d+\s*\|\s*\d+\s*\|", seg), (
        "桥接后那张表应保留「中文 / 英文」两列实测数字"
    )

    # 关键：不能只留旧表让人以为「中文召回还是差 138 倍」
    assert "138" in seg and ("已修" in seg or "持平" in seg), (
        "文档同时出现了旧的差距数字，就必须明确标注它已被修掉，"
        "否则读的人会以为这个缺陷还在"
    )

    # 口径警告：两张表的单位不同，不能相减 —— 这条最容易让下一个人算错
    assert re.search(r"块级命中", seg) and re.search(r"论文数", seg), (
        "两张表一个是块级命中、一个是论文数，必须写明不能直接相减"
    )


def test_中文召回这节点明了桥接挂在哪条路上():
    """桥接做在 `indexer/search.py` 上，而聊天主路径本来就走它 ——
    这一点写下来，是为了防止后来人以为「桥接只在没人调的 /search 上」。"""
    seg = _section("- **~~中文提问在本地库", "- **下一步**")
    assert "PaperRetriever" in seg, (
        "应当写明聊天主路径经 retrieve_sources_detailed → PaperRetriever，"
        "所以桥接对提问这条主路径直接生效"
    )
    assert re.search(r"embedded", seg), (
        "检索仍是纯 BM25（embedded 实测 0），这个残留缺口应当留在文档里"
    )


# ──────────────────────────────────────────────────────────────────
# 3. 反向：这些章节不能整个消失
# ──────────────────────────────────────────────────────────────────
#
# ⚠⚠ 2026-10-04 更正：「17 个模块」这个标记是**过期**的。
#
#   它的来历：2026-10-02 首次实测 `agents/` 下有 17 个零调用方模块。
#   2026-10-03 用 AST 重测（只收 Name/Attribute/import 引用，不收定义与注释）
#   得出的是 **20 个 / 5427 行** —— 17→20 的差额来自测量方法变了：
#   原来 `pat.search(原始文本)` 把「注释里提到符号名」和「别的模块定义了同名类」
#   都算成了已接线，于是 `scorer` / `c4_extra` / `consistency_checker` /
#   `online_learner` 这 4 个一直悄悄溜了出去。
#   CLAUDE.md 那张表已经按 20 个更正过了，**这条守卫的标记没跟着改**。
#
#   ⇒ 这条红**不是缺陷**，它正确地抓到了「文档更新没回填守卫」。
#   ⇒ 处理法是**改守卫的标记**（让它盯当前真值），
#     **不是**把 CLAUDE.md 改回「17 个」—— 那会把一个已查清的错数字写回去。
#
#   顺带：数字本身由 `test_agents_unwired_claims.py` 守着（它断言
#   「实测集合 == 文档列出的集合」），所以这里只需要一个**稳定标记**。
@pytest.mark.parametrize("marker", [
    "- **已验证端点**",
    "- **已知缺口**",
    # 「零调用方」这一节的存在性标记（刻意不用模块个数 ——
    #  个数会随接线变化，而 test_agents_unwired_claims.py 才是它的权威）
    "零引用",
])
def test_关键章节仍在(marker):
    assert marker in TEXT, f"CLAUDE.md 少了关键标记：{marker}"
