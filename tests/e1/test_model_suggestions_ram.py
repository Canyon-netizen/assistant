"""模型推荐表必须按**本机真实内存**说话，而不是印一句「48GB 可跑」。

## 原来错在哪（2026-10-06 实测）

`app/backend/installer.py` 的 `SUGGESTED_MODELS` 里有一条：

    {"tag": "qwen3:32b", "label": "Qwen3 32B（48GB 内存可跑）", "size": "~20GB"}

在 M4 Pro 48GB 上那句话是**错的**，而且错得**静默**：

    权重            ~20GB
    KV cache 8K      ~1–2GB
    KV cache 32K     ~4–6GB
    KV cache 128K   ~16–24GB
    ⇒ 20 + 24 = 44GB，再加 macOS 与浏览器 ⇒ 必然开始 swap

swap 之下 tok/s 掉到个位数，而**界面上没有任何地方会告诉用户这件事** ——
他只会得出「这机器怎么这么慢」的结论。

这属于本项目反复在治的一族：**把人指到一个会静默劣化的选项，且不给信号。**

## 另一处：整表落后了一代

原来 5 条全是 2024~2025 的模型线（`qwen3:8b/14b/32b/4b`、`deepseek-r1:14b`）。
2026 年 Qwen 已出到 3.5 / 3.6 / 3.8，3.5 起**全系原生 256K 上下文**，
35B-A3B 是 MoE（35B 总参 / 3B 激活）⇒ 速度接近小模型、质量接近 35B 稠密。
照旧表装，装到的是上一代。

## 三种情形在返回值上必须**长得不一样**

    装得下   → fits: true
    装不下   → fits: false + why（说清差多少、后果是什么）
    读不到内存 → fits: null + ram_unknown: true

⚠ 第三种最容易被写成 `fits: true`（拿不到就默认可行），
  那是本项目通则「『不知道』不能渲染成『没有』」的**反向**：
  也不能把「不知道」渲染成「可以」。

## 为什么需要夹具

本机是 48GB ⇒ 6 条推荐**全部装得下** ⇒ 只在本机测的话，
判据与「每个 `fits` 都写死 true」**逐位无法区分**。
⇒ 下面用 `_total_ram_gb` 的假返回值造 8 / 16 / 48 / 未知 四台机器，
  这四档的判定结果两两不同 ⇒ 判据有牙。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ── 1. 预留不能写死：8GB 机器必须还剩一条能跑的 ────────────────
#
# 第一版写死 `RAM_RESERVE_GB = 10.0` ⇒ 8GB 机器预算直接变 0
# ⇒ 一条模型都推荐不出来，界面成了空列表。

@pytest.mark.parametrize("total_gb,expect_least_one", [
    (8.0, True), (16.0, True), (24.0, True), (48.0, True), (128.0, True),
])
def test_各档机器都至少剩一条能跑的(total_gb, expect_least_one):
    import app.backend.installer as I

    orig = I._total_ram_gb
    try:
        I._total_ram_gb = lambda: total_gb
        budget = I._ram_budget()
        fits = [m for m in I.SUGGESTED_MODELS
                if m["ram_gb"] <= budget]
    finally:
        I._total_ram_gb = orig
    assert fits, (
        f"{total_gb}GB 机器预算 {budget}GB，一条模型都推荐不出来 —— "
        f"界面会是个空列表。预留写死 10GB 时 8GB 机器正是这样。")
    # ⚠ 第一版在这里断言「不该全都装得下」，48GB 档当场红了。
    #   查下来是**我判据写错了，不是产品错了**：48GB 预算 40GB，
    #   而表里最大的一条（35b-a3b）只要 28GB ⇒ 全装得下是**正确**的。
    #   「有差别的档位」是 8/16GB 那两档，下面 `test_三种情形…` 才管这个。
    assert budget > 0, f"{total_gb}GB 机器预算 {budget}GB ≤ 0"


# ── 2. 端点：四种情形必须可区分 ────────────────────────────────

def _suggestions(total_gb):
    """走**真路由**（TestClient），且只把内存读数换成夹具。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.backend.installer as I

    orig = I._total_ram_gb
    if total_gb is None:
        I._total_ram_gb = lambda: None
    else:
        I._total_ram_gb = lambda: total_gb
    try:
        app = FastAPI()
        I.register_installer_routes(app)
        return TestClient(app).get("/api/llm/pull/suggestions").json()
    finally:
        I._total_ram_gb = orig


def test_48GB机器全装得下():
    r = _suggestions(48.0)
    assert r["ram_budget_gb"] and r["ram_budget_gb"] > 0
    assert all(m["fits"] is True for m in r["models"]), (
        f"48GB 机器上有模型被判成装不下："
        f"{[(m['tag'], m.get('why')) for m in r['models'] if m['fits'] is not True]}")


def test_16GB机器只推装得下的那些():
    r = _suggestions(16.0)
    fits = [m["tag"] for m in r["models"] if m["fits"] is True]
    no = [m for m in r["models"] if m["fits"] is False]
    assert fits, "16GB 机器一条都推不出来"
    assert no, "16GB 机器上没有任何一条被判装不下 ⇒ 判据没在算预算"
    for m in no:
        assert m.get("why"), (
            f"「{m['tag']}」判成装不下却没说为什么 —— "
            f"用户看到一条灰掉的选项但不知道差多少")
        assert "swap" in m["why"], (
            f"「{m['tag']}」的理由里没说后果：{m['why']!r}"
            f"—— 只说「装不下」而不说「会 swap 且界面不会告诉你」，"
            f"用户仍会当成一个可选项。")


def test_8GB机器不推荐大模型但留一条路():
    import app.backend.installer as I

    r = _suggestions(8.0)
    budget = r["ram_budget_gb"]
    by_tag = {m["tag"]: m for m in r["models"]}
    fits = [t for t, m in by_tag.items() if m["fits"] is True]
    assert fits, "8GB 机器一条都推不出来（写死预留 10GB 时正是这样）"
    # ⚠ 第一版写的是 `I_ram(m)` 而 `m` 取自 `fits` —— 那是 tag 字符串，
    #   `m["ram_gb"]` 于是抛 `TypeError: string indices must be integers`。
    #   函数名与用处在同一版里就写岔了。⇒ 现在按 tag 查回整条。
    for t in fits:
        assert by_tag[t]["ram_gb"] <= budget, (
            f"8GB 机器（预算 {budget}GB）推了装不下的「{t}」"
            f"（需要 {by_tag[t]['ram_gb']}GB）")


# ── 3. 「读不到内存」不许渲染成「可以」 ─────────────────────────

def test_读不到内存时标unknown而不是fits():
    r = _suggestions(None)
    assert r["ram_unknown"] is True, "读不到内存却没说"
    assert r["ram_budget_gb"] is None
    for m in r["models"]:
        assert m.get("ram_unknown") is True, f"「{m['tag']}」没标 ram_unknown"
        assert m["fits"] is None, (
            f"「{m['tag']}」在读不到内存时 fits={m['fits']!r} —— "
            f"必须是 None。写成 True 就是「把『不知道』渲染成『可以』」，"
            f"那正是本项目通则的反向形态。")
        assert m.get("why"), "读不到内存却没说明为什么给不出判断"


def test_三种情形在返回值上互不相同():
    """`true` / `false` / `null` 必须真的不一样。"""
    a = [m["fits"] for m in _suggestions(48.0)["models"]]
    b = [m["fits"] for m in _suggestions(8.0)["models"]]
    c = [m["fits"] for m in _suggestions(None)["models"]]
    assert set(a) == {True}, f"48GB 上出现了非 True：{set(a)}"
    assert set(b) == {True, False}, f"8GB 上没同时出现 True/False：{set(b)}"
    assert set(c) == {None}, f"读不到内存时出现了非 None：{set(c)}"


# ── 3b. 上面那三条**全部用夹具**（夹具直接替换 `_total_ram_gb`）
#
#     ⇒ 它们绕过了「本机到底能不能读到内存」这件事。
#     变异台 M11（把 `_total_ram_gb` 改成恒返回 None）当时报 ★绿，
#     查实是**真缺口**：没有任何判据要求本机读得到内存，
#     于是整套功能可以静默降级成「全部 unknown」——
#     而那个态**语义上是对的**（读不到就该说不知道），
#     所以 13 条判据一条都没红。
#
#     ⚠ 这就是「13 条全绿」与「1 个都没有」的中间态：
#       判据在**夹具的世界里**都成立，而夹具绕开了唯一那个
#       「真实环境必须成立」的性质。
#
# ⇒ 这条守的就是那个性质，且**不用夹具**。

def test_本机真的读得到内存():
    """这条不许用夹具 —— 它守的就是「真机能读到」。

    ⚠ 没有它，`_total_ram_gb` 可以恒返回 None 而全部判据仍绿：
      端点会诚实地返回「全部未知」，而那是**语义上正确**的降级，
      没有任何判据会说它错。⇒ 功能静默退化成「一条都推不出来」。
    """
    import app.backend.installer as I

    total = I._total_ram_gb()
    assert total is not None, (
        "本机读不到物理内存 ⇒ 推荐表恒为未知态，"
        "界面上六条全是「装不下/未知」，等于没有这个功能。"
        "主路 os.sysconf 与备路 psutil 都失败了吗？")
    assert total > 0, f"读到的内存是 {total}GB"
    # 人肉下限：任何能跑这个桌面应用的机器都不至于低于 4GB
    assert total >= 4.0, (
        f"读到 {total}GB —— 低于 4GB 的机器跑不动本应用，"
        f"这个读数本身就可疑（可能读到了 cgroup 限额或容器上限）")
    budget = I._ram_budget()
    assert budget is not None and budget > 0, (
        f"本机 {total}GB 但预算算出 {budget}GB ⇒ 预留吃光了")


# ── 4. 表本身：不能是上一代，且每条都要有可判的 ram_gb ─────────

def test_表里不再有上一代模型():
    """旧表 5 条全是 2024~2025 的模型线。"""
    import app.backend.installer as I

    tags = {m["tag"] for m in I.SUGGESTED_MODELS}
    stale = {t for t in tags
             if t.startswith("qwen3:") and ":" in t and
             not t.split(":", 1)[1].startswith(("8b", "14b", "32b", "4b"))}
    for t in ("qwen3:32b", "deepseek-r1:14b"):
        assert t not in tags, (
            f"「{t}」还在推荐表里 —— 那是 2024~2025 的模型线。"
            f"2026 年 Qwen 已出到 3.5/3.6/3.8，用户照着装装到的是上一代。")
    assert any(t.startswith("qwen3.5:") for t in tags), (
        f"表里没有 Qwen3.5 一代：{sorted(tags)}")


def test_每条都有可判的ram_gb():
    import app.backend.installer as I

    for m in I.SUGGESTED_MODELS:
        assert isinstance(m.get("ram_gb"), (int, float)), (
            f"「{m['tag']}」没有 ram_gb ⇒ 端点算不出装不装得下")
        assert m["ram_gb"] > 0
        # size 字符串与 ram_gb 应当量级一致（同一模型不该差 3 倍）
        try:
            size_gb = float(m["size"].strip("~GB"))
        except ValueError:
            pytest.fail(f"「{m['tag']}」的 size 不是可解析的：{m['size']!r}")
        assert m["ram_gb"] >= size_gb, (
            f"「{m['tag']}」ram_gb={m['ram_gb']} 小于 size={size_gb} —— "
            f"ram_gb 是「权重 + 32K 上下文」，不可能小于纯权重")


def test_不把嵌入模型混进对话模型的表里():
    """`bge-m3` 是 encoder-only，`qwen3.5` 是 decoder —— 混在一张下拉里，
    用户十有八九挑错，然后只看到一个「模型不支持该操作」。"""
    import app.backend.installer as I

    tags = {m["tag"] for m in I.SUGGESTED_MODELS}
    for t in tags:
        assert "embed" not in t.lower() and "bge" not in t.lower(), (
            f"「{t}」是嵌入模型，不该出现在对话模型推荐表里：{sorted(tags)}")
