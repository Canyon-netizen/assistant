"""venue_status 的判定判据（2026-10-06）。

样本全部取自**本机真实数据**，不是编的：
arXiv 元数据是实测 `export.arxiv.org/api/query` 拉下来的原文，
`papers.venue` 是实测 `memory_store/papers.db` 里的值。

## 判据为什么这样设计

本项目反复治的病是「把没测到的东西渲染成有结论」。这个模块最危险的
失败模式有两个，正好各有判据：

1. **把 L2（提到会议名）升级成 L1（声明接收）** → `test_L2_not_upgraded`
2. **把 L3（没查到）说成「没接收」** → `test_L3_is_unknown_not_rejected`

## 正控 / 负控

每个用例的 docstring 里写明「什么样的坏数据能让它变红」。
变异验证见交付记录：删掉 `_ACCEPT_RE` 的 accepted 模式 → L1 组变红；
把 L2 合并进 L1 → `test_L2_not_upgraded` 变红。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.venue_status import (  # noqa: E402
    classify, fetch_meta, parse_entries, _ACCEPT_RE, _PENDING_RE,
)


# ── 全量实测暴露的两处漏报/误报（2026-10-06，784 篇跑完才发现）──────
# 这两条不是编的样本，是全量跑出来的真实 comment 原文。
def test_L1_accepted_as_conference_paper():
    """⚠ ICML 官方模板用语 `Accepted as a conference paper at …`。
    原正则只认 `accepted (at|to|by|for)`，漏了 `as` ⇒ 误判成 mentioned。
    """
    r = classify("Accepted as a conference paper at ICML 2026")
    assert r["level"] == "accepted", f"ICML 模板用语被漏掉了：{r}"


def test_L1_published_in_bare_venue_name():
    """⚠ `Published in AAAI 2026`（无 the、无会议全名）。
    原正则要求 `published in the …`，漏判。
    """
    for s in ("Published in AAAI 2026", "Published in ECML-PKDD 2026"):
        r = classify(s)
        assert r["level"] == "accepted", f"{s!r} 被漏成 {r}"


def test_L1_oral_presentation_is_accepted():
    """口头报告 = 已被接收（比 poster 更强的信号）。"""
    r = classify("15 pages, 15 figures; oral presentation at ICML 2026")
    assert r["level"] == "accepted", r


def test_L3_url_is_not_a_venue():
    """⚠ 真实样本 2608.04317：comment = `code: https://anonymous.4open.science/r/…`
    里面的 `.science` 曾被判成期刊 Science —— 一段**代码托管网址**不是期刊。
    """
    r = classify("code: https://anonymous.4open.science/r/Trident-A934")
    assert r["level"] == "unknown", f"托管网址被判成会议/期刊了：{r}"
    assert r["venue"] is None, f"从 URL 里抽出了 venue={r['venue']!r}"


def test_L2_project_page_url_not_venue():
    """项目主页 URL 同理：`github.io` / `4open.science` 都不算 venue。"""
    for s in ("Project page: https://deepayan137.github.io/papers/",
              "See https://github.com/foo/bar and https://x.science/y"):
        r = classify(s)
        assert r["level"] == "unknown", f"{s!r} → {r}"


# ── L1：明确声明接收 ───────────────────────────────────────────────────────
# ⚠ `submitted to` / `under review` 出现时**必须仍判 unknown**，
#    否则「投了」会被报成「中了」——这正是本模块要治的病。
def test_L1_accepted_explicit():
    r = classify("This paper got accepted for Ninth International Workshop "
                 "on Artificial Intelligence Safety Engineering (WAISE 2026)")
    assert r["level"] == "accepted", r


def test_L1_published_in():
    r = classify("8 pages, 4 figures, Published in the IEEE/RSJ International "
                 "Conference on Intelligent Robots and Systems (IROS), 2026")
    assert r["level"] == "accepted", r
    assert r["venue"] and "IROS" in r["venue"], r


def test_L1_camera_ready():
    r = classify("Camera-ready version, 10 pages")
    assert r["level"] == "accepted", r


def test_L1_to_appear():
    assert classify("To appear at ICML 2026")["level"] == "accepted"


def test_L1_journal_ref_also_counts():
    """journal_ref 实测几乎全空，但一旦有值就是强证据，不该被忽略。"""
    r = classify(None, journal_ref="Nature 2026")
    assert r["level"] == "accepted", r


# ── L2：提到会议 ≠ 被接收 ──────────────────────────────────────────────────
# 本组是**最关键**的判据：下面三条都出现了会议名，任何一条被升级成
# accepted 就是错的。
def test_L2_not_upgraded():
    r = classify("ICLR 2025 Website: https://latentactionpretraining.github.io")
    assert r["level"] == "mentioned", f"提到会议名就被当成接收了：{r}"
    assert r["level"] != "accepted"


def test_L2_submitted_to_is_not_accepted():
    """投稿 ≠ 接收。这条是最容易被写错的一条。"""
    r = classify("Submitted to NeurIPS 2026, under review")
    assert r["level"] == "unknown", f"投稿被报成接收了：{r}"
    assert r["pending"] is True, r


def test_L2_under_review_only():
    r = classify("Currently under review at ICLR")
    assert r["level"] == "unknown", r
    assert r["pending"] is True


# ── L3：没查到 ≠ 没接收 ────────────────────────────────────────────────────
def test_L3_page_only_is_unknown():
    r = classify("8 pages, 2 figures")
    assert r["level"] == "unknown", f"页数被当成了接收证据：{r}"
    assert r["venue"] is None, r


def test_L3_project_page_is_unknown():
    r = classify("Project website and open-source codebase: "
                 "https://voyager.minedojo.org/")
    assert r["level"] == "unknown", r


def test_L3_empty_is_unknown():
    for val in (None, "", "   "):
        r = classify(val)
        assert r["level"] == "unknown", f"{val!r} → {r}"
        assert r["venue"] is None and r["evidence"] == ""


def test_L3_must_not_say_rejected():
    """「没查到」不许被渲染成「没接收」——界面上这两句话要用户
    做的动作完全不同（再查一次 vs 放弃）。"""
    r = classify("8 pages, 2 figures")
    blob = str(r)
    for bad in ("reject", "not accepted", "未录用", "被拒", "落选"):
        assert bad not in blob.lower(), f"没查到被说成了{bad}：{r}"


# ── 证据必须留痕 ────────────────────────────────────────────────────────────
def test_evidence_is_kept():
    """结论要可人工复核：正则会漏，存了原文才查得回去。"""
    r = classify("8 pages, Published in the IEEE/RSJ IROS, 2026")
    assert "IROS" in r["evidence"], r
    assert r["evidence"].strip(), "证据为空 ⇒ 结论不可复核"


def test_accepted_never_has_pending():
    """accepted 与 pending 不该同时成立（自相矛盾的结论）。"""
    r = classify("Accepted at ICML 2026; submitted track was under review")
    assert not (r["level"] == "accepted" and r["pending"]), r


# ── 真实回归样本：库里 venue 与 arXiv 元数据的冲突 ──────────────────────────
# 这 5 条是本模块存在的理由。坏数据形态 = 有人拿 papers.venue 当结论。
@pytest.mark.parametrize("arxiv_id,db_venue,comment,journal_ref,expect", [
    ("2410.11758", "ICLR 2025",
     "ICLR 2025 Website: https://latentactionpretraining.github.io", None, "mentioned"),
    ("2607.23515", "ACL",
     "8 pages, 4 figures, Published in the IEEE/RSJ International Conference "
     "on Intelligent Robots and Systems (IROS), 2026", None, "accepted"),
    ("2607.25877", "Nature",
     "This paper got accepted for Ninth International Workshop on Artificial "
     "Intelligence Safety Engineering (WAISE 2026)", None, "accepted"),
    ("2607.01763", "Science", None, None, "unknown"),
    ("2607.25446", "Science", "8 pages, 2 figures", None, "unknown"),
])
def test_real_samples(arxiv_id, db_venue, comment, journal_ref, expect):
    """库里 venue 与 arXiv 元数据**不一致**时，判据以 arXiv 元数据为准。

    ⚠ 5 个样本里只有 2410.11758 的库值（`ICLR 2025`）与元数据一致，
    另外 4 个都矛盾 —— 这正是不能拿 `papers.venue` 当结论的原因。
    这里断言的是**分级**正确；库值本身不参与判定（它不可信）。
    """
    r = classify(comment, journal_ref)
    assert r["level"] == expect, f"{arxiv_id}（库里 venue={db_venue!r}）判成 {r}"
    if expect == "unknown":
        assert r["venue"] is None, (
            f"{arxiv_id}：无接收证据却给出了 venue={r['venue']!r}")


# ── 解析层 ─────────────────────────────────────────────────────────────────
# 变异点：把 journal_ref 漏掉 → 下面第一条变红
ATOM_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2607.25877v1</id>
    <published>2026-07-28T00:00:00Z</published>
    <updated>2026-07-28T00:00:00Z</updated>
    <title>Runtime Uncertainty Monitoring</title>
    <arxiv:comment>This paper got accepted for WAISE 2026</arxiv:comment>
    <arxiv:journal_ref>None Placeholder</arxiv:journal_ref>
  </entry>
</feed>"""


def test_parse_keeps_comment_journal_ref_dates_version():
    items = parse_entries(ATOM_SAMPLE)
    assert len(items) == 1, items
    it = items[0]
    assert it["arxiv_id"] == "2607.25877v1", it
    assert it["version"] == 1, it
    assert it["published"] == "2026-07-28", it
    assert it["updated"] == "2026-07-28", it
    assert "accepted for WAISE 2026" in (it["comment"] or ""), it
    assert it["journal_ref"] == "None Placeholder", it


def test_parse_missing_fields_are_none_not_empty():
    """缺字段必须是 None（区分「没有」与「空串」），别拿空串当值。"""
    src = (ATOM_SAMPLE
           .replace(b"<arxiv:comment>This paper got accepted for WAISE 2026"
                    b"</arxiv:comment>", b"")
           .replace(b"<arxiv:journal_ref>None Placeholder</arxiv:journal_ref>", b""))
    it = parse_entries(src)[0]
    assert it["comment"] is None, it
    assert it["journal_ref"] is None, it


# ── 失败必须被返回，不能静默吞掉 ────────────────────────────────────────────
def test_fetch_reports_failures(monkeypatch):
    """全部请求失败时，(空字典, 全部 id) —— 不能返回「都查过了，没结果」。"""
    import db.venue_status as vs

    def boom(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr(vs.urllib.request, "urlopen", boom)
    got, failed = vs.fetch_meta(["1234.5678v1"], retries=1, sleep=0)
    assert got == {}, got
    assert failed == ["1234.5678v1"], f"失败被吞了：{failed}"


def test_fetch_partial_failure_separates(monkeypatch):
    """一部分失败时，成功的要有结果、失败的要在 failed 里。"""
    import db.venue_status as vs
    calls = {"n": 0}

    def fake(url, timeout=None):
        calls["n"] += 1
        if "bad" in url:
            raise OSError("nope")
        class R:
            def read(self_inner): return ATOM_SAMPLE
            def __enter__(self_inner): return self_inner
            def __exit__(self_inner, *a): return False
        return R()

    monkeypatch.setattr(vs.urllib.request, "urlopen", fake)
    monkeypatch.setattr(vs, "BATCH", 1)
    got, failed = vs.fetch_meta(["2607.25877v1", "bad.id"], retries=1, sleep=0)
    assert "2607.25877v1" in got, got
    assert failed == ["bad.id"], failed


# ── 键对齐：版本号去不得 ────────────────────────────────────────────────────
# ⚠ 2026-10-06 实测踩到的真 bug：拿**去版本号的基 id**（`2607.25877`）去
#   匹配 API 返回的键（`2607.25877v1`）⇒ **784 条全部落空**，而现象是
#   「API 明明返回了 784 条、failed 也是 0」——看着像网络问题。
#   库里 779/784 个 id 本身是带版本号的，去掉反而对不上。
def test_key_of_keeps_version():
    from db.venue_status import key_of, base_arxiv_id
    assert key_of("2607.25877v1") == "2607.25877v1", "键必须保留版本号"
    assert base_arxiv_id("2607.25877v1") == "2607.25877", "基 id 仍需去版本"


def test_fetch_meta_keys_match_requested_ids(monkeypatch):
    """⚠ 端到端：请求带版本号的 id，返回的键必须**原样**能查得到。

    这条守住「按 key_of 匹配」而不是「按 base_arxiv_id 匹配」——
    后者会让全量查询静默归零。
    """
    import db.venue_status as vs

    def fake(url, timeout=None):
        class R:
            def read(self_inner): return ATOM_SAMPLE
            def __enter__(self_inner): return self_inner
            def __exit__(self_inner, *a): return False
        return R()

    monkeypatch.setattr(vs.urllib.request, "urlopen", fake)
    got, failed = vs.fetch_meta(["2607.25877v1"], retries=1, sleep=0)
    assert failed == [], failed
    assert list(got) == ["2607.25877v1"], (
        f"返回键与请求 id 对不上：{list(got)}（去版本号匹配会让全量查询静默归零）")
    assert got["2607.25877v1"]["version"] == 1, got


def test_fetch_meta_matches_with_and_without_version(monkeypatch):
    """⚠ 库里 779 个 id 带版本号、5 个不带，两种形态都必须能匹配上。

    API 返回的键永远带版本号。若只归一一边（只去掉、或只保留），
    其中一种形态会静默落空 —— 而现象仍是「failed=0，看起来全查到了」。
    """
    import db.venue_status as vs

    def fake(url, timeout=None):
        class R:
            def read(self_inner): return ATOM_SAMPLE
            def __enter__(self_inner): return self_inner
            def __exit__(self_inner, *a): return False
        return R()

    monkeypatch.setattr(vs.urllib.request, "urlopen", fake)
    got, failed = vs.fetch_meta(["2607.25877"], retries=1, sleep=0)
    assert failed == [], failed
    assert got, f"不带版本号的 id 匹配不上（库里 5 篇是这个形态）：{got}"
    # 匹配上的那条必须仍带着版本号信息
    item = list(got.values())[0]
    assert item["arxiv_id"] == "2607.25877v1", item
    assert item["version"] == 1, item


# ── 正则本身的回归：防止后续重构把规则改弱 ─────────────────────────────────
def test_accept_regex_covers_required_phrasings():
    for s in ("accepted at ICML", "accepted to appear", "has been accepted",
              "Published in the Proceedings", "camera-ready", "to appear at",
              "录用", "已被接收"):
        assert _ACCEPT_RE.search(s), f"漏了接收表述：{s!r}"


def test_accept_regex_excludes_submission_phrasings():
    """⚠ 守死：投稿类表述**绝不能**命中接收正则。"""
    for s in ("submitted to NeurIPS", "under review", "in review",
              "to submit soon", "preprint"):
        assert not _ACCEPT_RE.search(s), f"投稿被当成接收了：{s!r}"
        assert _PENDING_RE.search(s), f"投稿未被识别为 pending：{s!r}"


# ── 正则分组陷阱（2026-10-06 判据实测抓到的**严重**缺陷）────────────────
# 写 `published\s+in\s+(?:the\s+)?NeurIPS|NIPS|ICLR|…` 时，`|` 优先级让
# 每个会议名成了顶层分支 ⇒ **任何含 "ICLR" 的文本都命中**，
# 与有没有 published in 无关。症状是 L2 全被升级成 accepted。
# 这组判据逐条钉死「只有真的 published in + 会议名 才算」。
def test_accept_regex_requires_published_in_before_venue():
    """⚠ 没有 `published in` 就**不能**因为出现会议名而命中。"""
    for s in ("ICLR 2025 Website: https://x.github.io",
              "Currently under review at ICLR",
              "Under review at ICML 2026",
              "ICML 2026",
              "AAAI 2026 Main",
              "NeurIPS 2026 spotlight"):
        assert not _ACCEPT_RE.search(s), (
            f"没有 published in 却被判成接收（正则分组丢了）：{s!r}")


def test_published_in_bare_venue_still_accepted():
    """对照组：真的有 `published in` 时仍须命中。"""
    for s in ("Published in AAAI 2026", "Published in ECML-PKDD 2026",
              "Published in ICML 2026"):
        assert _ACCEPT_RE.search(s), f"真的 published in 却漏了：{s!r}"


def test_l2_venue_only_never_accepted():
    """L2 整组守死：出现会议名但无接收动词，一律不得是 accepted。"""
    for s in ("ICLR 2025 Website: https://latentactionpretraining.github.io",
              "ICML 2026", "AAAI 2026 Main", "COLM 2026",
              "8 pages, 5 figures, IROS 2026", "TPAMI 2026"):
        r = classify(s)
        assert r["level"] != "accepted", f"L2 被升级成 L1：{s!r} → {r}"


def test_pending_transactions_workshop_journal_never_accepted():
    for text in (
        "Submitted to IEEE Transactions on Automation Science and Engineering",
        "Submitted to IEEE Transactions on Robotics, 2026",
        "Under review at ICML Workshop on Agentic Systems",
        "Preprint submitted to Journal of Machine Learning Research",
        "Under review for Symposium on Foundations of Computer Science",
        "Submitted to Proceedings of NeurIPS 2026",
    ):
        assert _ACCEPT_RE.search(text) is None, text
        result = classify(text)
        assert result["level"] == "unknown", (text, result)
        assert result["pending"] is True, (text, result)
        assert result["venue"] is None, (text, result)

    for text in ("8 pages, workshop submission", "Proceedings template draft"):
        assert _ACCEPT_RE.search(text) is None, text
        assert classify(text)["level"] != "accepted", text


def test_published_in_transactions_workshop_journal_still_accepted():
    for text in (
        "Published in IEEE Transactions on Automation Science and Engineering, 2026",
        "Published in ICML Workshop on Foundation Models, 2026",
        "Published in Journal of Machine Learning Research, 2025",
        "Published in the Proceedings of NeurIPS 2026",
    ):
        assert _ACCEPT_RE.search(text), text
        assert classify(text)["level"] == "accepted", text


def test_full_journal_and_transactions_venue_not_truncated():
    result = classify("Published in IEEE Transactions on Automation Science")
    assert result["level"] == "accepted"
    assert result["venue"] == "IEEE Transactions on Automation Science"

    for text, venue in (
        (
            "Accepted to IEEE Transactions on Automation Science and Engineering (T-ASE), 2026",
            "IEEE Transactions on Automation Science and Engineering",
        ),
        (
            "Published in Journal of Machine Learning Research, 2025",
            "Journal of Machine Learning Research",
        ),
    ):
        result = classify(text)
        assert result["level"] == "accepted", (text, result)
        assert venue in (result["venue"] or ""), (text, result)

    result = classify("Published in Journal of")
    assert result["level"] == "accepted"
    assert result["venue"] is None

    for text in (
        "IEEE Transactions on Automation Science, 2026",
        "Journal of Machine Learning Research 2025",
    ):
        result = classify(text)
        assert result["level"] == "mentioned", (text, result)
        assert result["venue"] == text

    result = classify(None, journal_ref="IEEE Transactions on Robotics, 2026")
    assert result["level"] == "accepted"
    assert "IEEE Transactions on Robotics" in (result["venue"] or "")

    result = classify(None, journal_ref="Submitted to Nature")
    assert result["level"] == "unknown"
    assert result["pending"] is True
