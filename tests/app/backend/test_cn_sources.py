"""中文期刊/会议检索源（OpenAlex / Crossref）+ 相关性闸门。

## 用户诉求（2026-10-06）

「把国内认可度高的会议、期刊网站都可以允许检索啊」。

## 做了什么、没做什么

做了：加两个**免 Key、官方公开、本机实测可达**的源。
  · OpenAlex  —— 实测收录：自动化学报 3889 篇 / 软件学报 2168 篇 /
                 计算机学报 224 篇 / 电子通信与计算机科学 2975 篇
  · Crossref  —— 按 DOI 收录，含大量中文期刊记录

没做、也**做不到**：CNKI / 万方 / 维普。那三家没有公开检索 API，
内容在付费墙后，要接必须各自购买授权 + 申请 Key。任何声称「加了 CNKI」
的实现，要么在爬网页（违反 ToS、必然被封），要么接了个来路不明的
第三方镜像。⇒ 判据里有一条**专门钉住这句话不许被吹大**。

## 闸门为什么是这轮的重点

不加闸门时实测：
  「软件学报 面向对象」→ OpenAlex 返回《西藏科技》的双语教学研究报告
  「软件学报」        → Crossref 返回《安全科学与工程学报》的冷矫直机工艺软件

那比「搜不到」**更糟**：搜不到时界面说「没找到」，用户知道要改检索式；
捞回一堆无关论文会被当参考资料**注入提示词**，模型照着编，界面上还挂着
「来自 OpenAlex」的标签，像是有依据。

判据：tests/app/backend/test_cn_sources.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.network import web_search as ws  # noqa: E402
from app.backend import chat as chat_mod  # noqa: E402

SETTINGS = (ROOT / "app" / "frontend" / "components" / "settings.html").read_text(
    encoding="utf-8")


# ── 注册与顺序 ───────────────────────────────────────────────────────

def test_两个源已注册():
    assert "openalex" in ws.PROVIDERS
    assert "crossref" in ws.PROVIDERS


def test_它们排在_arxiv_之后():
    """arXiv 命中就不该打扰它们 —— 它们是兜底，不是并行。"""
    assert ws.DEFAULT_ORDER[0] == "arxiv"
    assert ws.DEFAULT_ORDER.index("openalex") < ws.DEFAULT_ORDER.index("duckduckgo"), (
        "免 Key 且实测可达的源，必须排在实测 40 秒超时的 duckduckgo 前面，"
        "否则每次兜底都先在一个死源上烧 8 秒")


def test_都免_Key_所以不该被列进还差():
    """「还差：OpenAlex…填 Key」是在派用户做他已经不需要做的事。"""
    monkey = chat_mod._web_search_config
    try:
        chat_mod._web_search_config = lambda: {}
        hint = chat_mod._web_search_actionable_hint("arxiv")
        assert "OpenAlex" not in hint, hint
        assert "Crossref" not in hint, hint
    finally:
        chat_mod._web_search_config = monkey


def test_免_Key_清单与实际注册表不漂移():
    """加源时忘了加进免 Key 清单 ⇒ 指引开始说「还差」一个能用的源。

    这是**加源必踩**的一步：注册表和免 Key 清单是两处分别写的，
    没有哪条判据会提醒你。这条就是那个提醒。
    """
    keyless_in_table = chat_mod._WS_KEYLESS_SOURCES
    for p in keyless_in_table:
        assert p in ws.PROVIDERS, f"{p} 在免 Key 清单里却没注册"
    # 反向：免 Key 的源应当都在清单里
    declared_keyless = {"arxiv", "openalex", "crossref", "minimax_web", "academic_fusion", "duckduckgo"}
    assert keyless_in_table == declared_keyless, (
        f"免 Key 清单漂移了：{keyless_in_table} —— "
        f"新增免 Key 源时要同时改这里，否则指引会说「还差」一个能用的源")


# ── 相关性闸门（这轮的重点） ─────────────────────────────────────────

def _item(title, snippet="", source=""):
    return {"title": title, "snippet": snippet, "source": source,
            "url": "http://x/1"}


def test_真命中放行():
    ok, why = ws._gate_relevant(
        "知识图谱", [_item("电厂设备知识图谱"), _item("知识图谱与检索")])
    assert ok, why


def test_泛匹配被拒_且给出理由():
    """实测会发生的那个：查「软件学报 面向对象」，返回的是西藏科技的教学论文。"""
    ok, why = ws._gate_relevant("软件学报 面向对象", [
        _item("“基于汉藏双语的《高级软件工程》教学研究”的研究报告",
              "2012 · 西藏科技"),
        _item("中国对外传播的一个里程碑", "2010 · 新闻记者"),
    ])
    assert not ok
    assert "软件学报" in why, f"理由要指名查询词：{why}"


def test_只有一条沾边也拒():
    ok, why = ws._gate_relevant("软件学报 面向对象 编译器", [
        _item("面向对象程序设计教学", "软件学报"),
        _item("完全无关的西藏科技教学研究"),
        _item("另一篇完全无关的新闻传播研究"),
    ])
    assert not ok, why


def test_多词查询部分命中时按覆盖率判():
    ok, _ = ws._gate_relevant("知识图谱 大模型", [
        _item("融合知识图谱与大语言模型的地学知识抽取"),
        _item("大模型与知识图谱融合的教学改革"),
    ])
    assert ok


def test_提不出实义词时放行():
    """query 全是「的/了/在」这种虚词时，没有可判的基准，不该硬拒。

    ⚠ 分词是**按空白与标点**切的，不逐字切 —— 「的了在」连在一起就是
       一个词元，逐字切会让中文查询退化成一堆单字、覆盖率永远不达标。
       所以本条必须写成**带空格的虚词**才能真正命中「提不出实义词」这条路。
    """
    assert ws._query_terms("的 了 在") == []
    ok, _ = ws._gate_relevant("的 了 在", [_item("随便一篇")])
    assert ok


def test_英文查询照常工作():
    ok, why = ws._gate_relevant("retrieval augmented generation", [
        _item("Active Retrieval Augmented Generation"),
        _item("Corrective Retrieval Augmented Generation"),
    ])
    assert ok, why


# ── 空标题不得充数 ───────────────────────────────────────────────────

def test_空标题被跳过(monkeypatch):
    """Crossref 上中文期刊常见「有 DOI 无标题」（实测确实有）。

    拿空标题充数 = 界面上出现一条没有标题的搜索结果，
    那比少一条更糟（用户以为搜到了又看不出是什么）。

    ⚠ 走真 `_crossref` 并把 `_http_get` 打桩 —— 只验「过滤逻辑存在」
    那句话没意义，要验它真的把空标题那条**滤掉**。
    """
    payload = {
        "message": {"items": [
            {"title": [""], "container-title": ["某刊"], "URL": "http://a"},
            {"container-title": ["某刊"], "URL": "http://b"},        # 压根没 title
            {"title": ["有标题的那篇"], "container-title": ["电子学报"],
             "issued": {"date-parts": [[2024, 5]]}, "URL": "http://c"},
        ]}
    }
    monkeypatch.setattr(ws, "_http_get",
                        lambda url, timeout=20: json.dumps(payload).encode())
    out = ws._crossref("电子学报", 5)
    assert [x["title"] for x in out] == ["有标题的那篇"], out
    assert all(x["title"].strip() for x in out)


def test_crossref_从_doi_拼_url(monkeypatch):
    payload = {"message": {"items": [
        {"title": ["知识图谱综述"], "DOI": "10.1234/abc",
         "container-title": ["电子学报"]}]}}
    monkeypatch.setattr(ws, "_http_get",
                        lambda url, timeout=20: json.dumps(payload).encode())
    # query 必须真的出现在结果里，否则相关性闸门会正常拒收（那是设计如此）
    out = ws._crossref("知识图谱", 5)
    assert out[0]["url"] == "https://doi.org/10.1234/abc"


def test_openalex_摘要只拼响应里已有的字段(monkeypatch):
    """OpenAlex 的倒排索引摘要要**另发一次请求**。为了显示数字去发它
    是延迟炸弹 —— 判据钉住：只拼同一次响应里的字段。"""
    payload = {"results": [{
        "title": "电厂设备知识图谱", "id": "https://openalex.org/W1",
        "publication_year": 2025, "cited_by_count": 3,
        "primary_location": {"landing_page_url": "http://x",
                             "source": {"display_name": "ScienceDB"}},
    }]}
    monkeypatch.setattr(ws, "_http_get",
                        lambda url, timeout=20: json.dumps(payload).encode())
    out = ws._openalex("知识图谱", 5)
    assert out[0]["title"] == "电厂设备知识图谱"
    assert "ScienceDB" in out[0]["snippet"]
    assert "2025" in out[0]["snippet"]


# ── ⚠ 闸门的**接线**判据（下面这几条是补上一个真缺口） ──────────────
#
# 上面所有闸门判据都直接调 `_gate_relevant()` 这个纯函数。
# 结果：我把 `_crossref` 里那句 `if not ok: raise` 删掉换成恒放行，
# **18 条全绿** —— 判据压根没碰到接线那一步。
#
# 纯函数对了而接线断了，症状与「闸门不存在」完全一样：
# 无关论文被当参考资料注入提示词，界面上还挂着「来自 OpenAlex」。
#
# ⇒ 这几条必须**穿过 provider 函数本身**，只打桩网络、不打桩闸门。

def test_crossref_真的把泛匹配拒掉(monkeypatch):
    """实测会发生的：查「软件学报」，Crossref 返回冷矫直机工艺软件。"""
    payload = {"message": {"items": [
        {"title": ["关于4300mm冷矫直机工艺软件的研发"],
         "container-title": ["安全科学与工程学报"], "URL": "http://a"},
        {"title": ["冷轧机组张力控制装置"], "container-title": ["某刊"],
         "URL": "http://b"},
    ]}}
    monkeypatch.setattr(ws, "_http_get",
                        lambda url, timeout=20: json.dumps(payload).encode())
    with pytest.raises(RuntimeError) as ei:
        ws._crossref("软件学报", 5)
    assert "闸门" in str(ei.value), str(ei.value)


def test_openalex_真的把泛匹配拒掉(monkeypatch):
    payload = {"results": [
        {"title": "“基于汉藏双语的《高级软件工程》教学研究”的研究报告",
         "id": "http://a", "publication_year": 2012,
         "primary_location": {"landing_page_url": "http://a",
                              "source": {"display_name": "西藏科技"}}},
        {"title": "中国对外传播的一个里程碑", "id": "http://b",
         "publication_year": 2010,
         "primary_location": {"landing_page_url": "http://b",
                              "source": {"display_name": "新闻记者"}}},
    ]}
    monkeypatch.setattr(ws, "_http_get",
                        lambda url, timeout=20: json.dumps(payload).encode())
    with pytest.raises(RuntimeError) as ei:
        ws._openalex("软件学报 面向对象", 5)
    assert "闸门" in str(ei.value), str(ei.value)


def test_真命中时两个源都正常返回(monkeypatch):
    """反向对照：闸门不能挡掉真结果（否则就是「永远搜不到」）。"""
    monkeypatch.setattr(ws, "_http_get", lambda url, timeout=20: json.dumps(
        {"results": [{"title": "电厂设备知识图谱", "id": "http://a",
                      "publication_year": 2025,
                      "primary_location": {"landing_page_url": "http://a",
                                           "source": {"display_name": "ScienceDB"}}}]}
    ).encode())
    assert ws._openalex("知识图谱", 5)[0]["title"] == "电厂设备知识图谱"

    monkeypatch.setattr(ws, "_http_get", lambda url, timeout=20: json.dumps(
        {"message": {"items": [{"title": ["知识图谱综述"],
                                "container-title": ["电子学报"],
                                "URL": "http://c"}]}}
    ).encode())
    assert ws._crossref("知识图谱", 5)[0]["title"] == "知识图谱综述"


# ── 诚实性：界面上不许把能力吹大 ─────────────────────────────────────

def test_设置面板列出两个新源():
    assert 'value="openalex"' in SETTINGS
    assert 'value="crossref"' in SETTINGS


def test_设置面板明说覆盖是部分的():
    assert "覆盖是部分" in SETTINGS or "不是全部" in SETTINGS, (
        "OpenAlex 对中文期刊只是部分收录。不说清楚就是让用户以为「全都能搜到」")


def test_设置面板明说_cnki_搜不到():
    """这一条是**反向**判据：防止以后有人写「已支持 CNKI」。

    CNKI/万方/维普没有公开检索 API，声称支持就意味着在爬网页。
    """
    assert "CNKI" in SETTINGS
    assert re.search(r"CNKI[^\n]{0,80}(搜不到|没有公开|无法)", SETTINGS), (
        "设置面板必须明说 CNKI/万方/维普 搜不到及其原因（没有公开检索 API）")


def test_设置面板不得声称全量覆盖():
    assert not re.search(r"(支持|已接入)\s*(CNKI|万方|维普)", SETTINGS), (
        "不得声称支持 CNKI/万方/维普 —— 它们没有公开检索 API")


def test_闸门的存在要写在设置面板上():
    """闸门会让某些检索式「明明有结果却显示没找到」，
    不说清楚的话用户会以为坏了。"""
    assert "相关性闸门" in SETTINGS or "太泛" in SETTINGS
