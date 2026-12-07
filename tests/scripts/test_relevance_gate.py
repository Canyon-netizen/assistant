# -*- coding: utf-8 -*-
"""`scripts/papers/relevance_gate.py` 的判据。

## 盯什么

一道**恒绿的闸**比没有闸更坏 —— 它让人以为「已经有相关性把关了」。
本文件里每一条都是在盯「闸门会不会变成摆设」。

## ⚠ 本文件盯过的两个真实失效

1. **缓存键只用 `arxiv_id`**（2026-10-07 实测抓到）
   没有 `arxiv_id` 的论文键全是 `""` ⇒ 第二次起直接命中第一条的向量，
   实测三条毫不相关的论文**分数一模一样（全是 0.593）**，
   连「中微子磁矩」都被放行。真值是 0.633 / 0.411 / 0.380。
   ⇒ `_cache_key_must_include_text` 守着这条。

2. **绝对阈值看起来能用**（2026-10-07 实测推翻）
   真库 25 篇 arXiv 论文 vs 查询 `language model reasoning`：
   `0.356 ~ 0.552`；事故那批无关论文：`0.389 ~ 0.411`。
   **两分布几乎完全重叠** ⇒ 任何绝对阈值都在误杀与漏放之间来回切。
   ⇒ `_warn_abs_threshold` 守着「用了绝对阈值就必须带这句警告」，
   **不让用户以为调到 0.45 就能准一点**。

## 判据强度

⚠ 这些用例把 `embed_one` 打桩，验的是**闸门的控制流与文案**，
**不验**「相似度数值对不对」—— 那是模型与语料的性质，
代码判据定不了。数值结论记在模块 docstring 里，是实测的。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "relevance_gate.py"


def _mod():
    spec = importlib.util.spec_from_file_location("_rg_mod", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_rg_mod"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def m():
    return _mod()


@pytest.fixture()
def fake_embed(m, monkeypatch):
    """把 `embed_one` 打桩，并记录调用次数。

    ⚠ 必须把 `m` 声明成**参数**：`m` 是 fixture，不声明的话
      `monkeypatch.setattr(m, ...)` 会去 fixture 上找属性 ⇒
      `AttributeError: <pytest_fixture> has no attribute '_probe_backend'`。
    """
    calls: list = []

    class FakeLimits:
        @staticmethod
        def detect_backend(base, timeout=8):
            class B:
                endpoint = "/v1/embeddings"
                oai = True
            return B()

        @staticmethod
        def embed_one(url, model, text, timeout=120, oai=False):
            calls.append((url, model, text))
            # ⚠⚠ 桩必须**数学上真的能区分**，否则判据红的是桩。
            #   前两版都栽在这：
            #     v1 `len % 7/5/3` → 长度相近就同分
            #     v2 `[acc, 1.0, n, 1.0]` → 常数分量占主导，余弦恒 1.000
            #   这里让每一维都随文本变化，且**不共享常数分量**，
            #   不同文本的方向必然不同。
            h = sum((i + 1) * ord(c) for i, c in enumerate(text))
            return ([float(h % 1013), float((h // 1013) % 997),
                     float((h // 1007) % 887), float((h // 907) % 811)],
                    8000, "")

    import core.embed_limits as real
    monkeypatch.setattr(real, "embed_one", FakeLimits.embed_one)
    monkeypatch.setattr(real, "detect_backend", FakeLimits.detect_backend)
    # ⚠⚠ 必须走 monkeypatch：**直接 `m._probe_backend = ...` 会永久改模块对象**，
    #   泄漏到后续测试 ⇒ 实测它把 `test_backfill_embeddings.py` 的一条判据搞红了
    #   （移走本文件就 274 全绿，放回来就红）。
    #   ⇒ 这正是本项目记着的「tests/ 一把梭的数字不可信」的成因之一。
    monkeypatch.setattr(m, "_probe_backend",
                        lambda base, timeout=8: ("/v1/embeddings", True))
    monkeypatch.setattr(m, "_default_model", lambda: "bge-m3")
    return calls


# ─────────── 启用条件 ───────────

def test_G1_两档都不给必须返回None而不是全放行(m, monkeypatch):
    """⚠ 返回「全部放行」会让用户以为门槛开着。"""
    monkeypatch.setenv("PAPER_EMBED_URL", "http://x")
    gate, info = m.build_relevance_gate(queries=["q"])
    assert gate is None, info
    assert info["enabled"] is False
    assert "没给" in info["why"], info


def test_G2_端点未设必须说清而不是静默退回(m, monkeypatch):
    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    gate, info = m.build_relevance_gate(queries=["q"], threshold=0.5)
    assert gate is None, info
    assert "PAPER_EMBED_URL" in info["why"], info


def test_G3_端点探测失败必须说清(m, monkeypatch):
    monkeypatch.setattr(m, "_probe_backend", lambda b, timeout=8: (None, None))
    gate, info = m.build_relevance_gate(
        base="http://x", queries=["q"], threshold=0.5)
    assert gate is None, info
    assert "端点不可用" in info["why"], info


# ─────────── 缓存键（2026-10-07 抓到的真实洞）───────────

def test_G4_缓存键必须含文本不能只用arxiv_id(m, fake_embed):
    """⚠⚠ 没有 arxiv_id 的论文，键不能全是 ""。

    实测后果：三条毫不相关的论文分数**一模一样（0.593）**，
    连「中微子磁矩」都被放行 ⇒ 一道恒绿的闸。
    """
    gate, info = m.build_relevance_gate(
        base="http://x", queries=["language model reasoning"],
        threshold=0.0)
    assert gate is not None, info
    # 三篇**都没有 arxiv_id**，且标题长度各不相同
    sims = set()
    for t in ("a", "a much much longer title about neural nets",
              "yet another totally different subject"):
        ok, why = gate({"title": t, "abstract": "x"})
        sims.add(why.split()[1])
    assert len(sims) == 3, ("三次算出了同一个分数 ⇒ 缓存键只用了 arxiv_id：%r"
                            % sims)


def test_G5_有arxiv_id也不得只靠它命中(m, fake_embed):
    """给了 arxiv_id 也一样：键必须同时含文本。"""
    gate, _ = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.0)
    a = gate({"arxiv_id": "2501.1", "title": "short", "abstract": "x"})
    b = gate({"arxiv_id": "2501.1", "title": "a far longer title here",
              "abstract": "x"})
    assert a[1].split()[1] != b[1].split()[1], (a, b)


# ─────────── 绝对阈值的警告（实测分辨力不足）───────────

def test_G6_用了绝对阈值必须带分辨力不足的警告(m, fake_embed):
    """⚠ 这是本文件最重要的一条：不让用户误以为调阈值就能work。"""
    _, info = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.45)
    assert info["enabled"] is True
    assert "分辨力不足" in info["why"], info
    assert "0.356" in info["why"], info        # 实测区间要出现在警告里
    assert "Attention Is All You Need" in info["why"], info
    assert info.get("discrimination_measured") is False, info


def test_G7_相对口径必须带恒绿的实测警告(m, fake_embed):
    """⚠⚠⚠ 2026-10-14 **本条语义被整个反转了**。

    它原来叫「相对口径**不许**带那条警告」，因为 2026-10-07 相信
    「相对口径能work，绝对口径不行」。⚗⚗ **本轮实测推翻了那个信念**：
    `--rel-relative 0.2` 算出的门槛 0.4424 **低于离题/同主题两个分布
    的最小值**（0.461 / 0.462）⇒ **实测拦截率 0%** ⇒ 它是恒绿的闸。

    而原来这条「不许带警告」的判据，等于**要求那盏假绿灯一直亮着**。
    """
    gate, info = m.build_relevance_gate(
        base="http://x", queries=["q"], relative=0.2,
        positive_samples=["some relevant paper text", "another one"])
    assert gate is not None, info
    assert info["derived_from_positives"]["n"] >= 1, info
    # ⚠ 核心：`why` 不许是空的。空 `why` ⇒ `arxiv_pull.py` 不打印任何下文
    #   ⇒ nightly 里只剩一句「相关性门槛：已开」，即第 7 例假绿灯。
    assert info["why"].strip(), "相对口径的 why 是空的 ⇒ 恒绿的闸不会被说出来"
    # ⚠⚠⚠ 必须钉住**结论那一句**，不能只查「恒绿」两个字
    #   （踩过：文案里别处也出现「恒绿」时，只查这个词的判据就失去牙齿 ——
    #    变异台 A7 臂当场从 HIT 变 MISS 才暴露）
    assert "**同样是恒绿的闸**" in info["why"], info
    assert "拦截率 0" in info["why"], info      # 实测数字必须在文案里


def test_G7b_相对口径必须说清正样本不是同订阅(m, fake_embed):
    """⚗ 正样本与订阅无关是**病因本身**，必须出现在文案里。"""
    _, info = m.build_relevance_gate(
        base="http://x", queries=["q"], relative=0.2,
        positive_samples=["some relevant paper text", "another one"])
    assert "同订阅" in info["why"], info
    assert info.get("positives_are_subscription_scoped") is False, info


def test_G7c_绝对口径不许把相对口径说成出路(m, fake_embed):
    """⚠ 2026-10-14 的真实来路：CLI help 里「建议用 --rel-relative」
    把人（包括我自己）引到了已证伪的那条路上。"""
    _, info = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.45)
    assert "建议用 --rel-relative" not in info["why"], info
    assert "别改用 --rel-relative" in info["why"], info


def test_G7d_两档都必须标明分辨力未被实测(m, fake_embed):
    _, ia = m.build_relevance_gate(base="http://x", queries=["q"],
                                   threshold=0.45)
    _, ir = m.build_relevance_gate(base="http://x", queries=["q"],
                                   relative=0.2,
                                   positive_samples=["a relevant text"])
    assert ia.get("discrimination_measured") is False, ia
    assert ir.get("discrimination_measured") is False, ir


def test_G8_相对口径无正样本必须说清而不是退回绝对值(m, fake_embed):
    """⚠ 悄悄退回绝对值 = 用户以为用了相对口径。"""
    gate, info = m.build_relevance_gate(base="http://x", queries=["q"],
                                        relative=0.2, positive_samples=[])
    assert gate is None, info
    # ⚠⚠ 措辞不许再说「该订阅的历史论文」—— 库里**根本没有**这个概念
    #   （papers.meta 里没有任何字段记订阅归属，已实测）
    assert "该订阅的历史论文" not in info["why"], info
    assert "无正样本" in info["why"] or "正样本" in info["why"], info


def test_G9_向量化失败必须放行并说明(m, monkeypatch):
    """坏端点不该变成「今晚一条都没抓到」。"""
    # ⚠ 必须 monkeypatch（见 fake_embed 里的说明：直接赋值会泄漏到别的测试）
    monkeypatch.setattr(m, "_probe_backend",
                        lambda b, timeout=8: ("/v1/embeddings", True))
    monkeypatch.setattr(m, "_default_model", lambda: "bge-m3")

    import core.embed_limits as real

    def bad(url, model, text, timeout=120, oai=False):
        if text == "q":
            return [1.0, 0.0, 0.0, 0.0], 8000, ""
        return None, 8000, "端点 500"

    monkeypatch.setattr(real, "embed_one", bad)
    gate, _ = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.9)
    ok, why = gate({"title": "anything", "abstract": "a"})
    assert ok is True, why
    assert "放行" in why, why


def test_G10_无标题无摘要必须放行且说清(m, fake_embed):
    gate, _ = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.9)
    ok, why = gate({"title": "", "abstract": ""})
    assert ok is True, why
    assert "无标题无摘要" in why, why


# ─────────── 判别口径：用的是标题+摘要，不是全文 ───────────

def test_G11_全文不得参与判定(m, fake_embed):
    """⚠ 用全文会让「有没有下 PDF」变成相关性的影响因素。"""
    gate, _ = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.0)
    p = {"title": "T", "abstract": "A", "text": "很长的正文" * 100}
    before = len(fake_embed)
    gate(p)
    assert len(fake_embed) == before + 1, fake_embed
    sent = fake_embed[-1][2]
    assert "很长的正文" not in sent, sent
    assert sent.strip() == "T\nA", sent

def test_G12_同一文本重复判定不得重复向量化(m, fake_embed):
    """缓存存在的**理由**是省算力，所以判据该量它。

    ⚠ 之前没有这条 ⇒ 变异「把缓存整个去掉」打不红，
      而那会让同一批论文每晚重算 N 次向量。
    ⚠ 但**只能断言「同一文本算一次」**，不能断言不同文本也复用 ——
      那正是 M1 那个 bug（键撞了），判据绝不能反过来要求它撞。
    """
    gate, _ = m.build_relevance_gate(base="http://x",
                                     queries=["language model reasoning"],
                                     threshold=0.0)
    before = len(fake_embed)
    paper = {"arxiv_id": "2501.1", "title": "T", "abstract": "A"}
    first = gate(paper)
    mid = len(fake_embed)
    second = gate(dict(paper))
    after = len(fake_embed)
    assert mid - before == 1, "第一次判定应恰好向量化一次"
    assert after - mid == 0, "同一文本第二次判定不得再向量化"
    assert first[1] == second[1], (first, second)


def test_G13_文本不同不得被缓存当成同一条(m, fake_embed):
    """M1 的正面形态：键必须区分文本。"""
    gate, _ = m.build_relevance_gate(base="http://x", queries=["q"],
                                     threshold=0.0)
    a = gate({"title": "short", "abstract": "x"})
    b = gate({"title": "a much longer and different title", "abstract": "x"})
    assert a[1].split()[1] != b[1].split()[1], (a, b)
