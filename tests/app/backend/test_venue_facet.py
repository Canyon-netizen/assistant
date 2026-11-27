# tests/app/backend/test_venue_facet.py
# 用途：论文库面板的「**发表 venue**」这一维要**既真又可筛**。
#
# ⚠⚠ 为什么要有这条（2026-10-21 真库实测 · 服务器 zju-53 · 副本 6.5 GB · 18,962 篇）
#
#   ① **旧 facet 读的是错的那一份**：`meta_json.categories.venue` 只有 **22 篇**（0.12%），
#      4 个取值（Nature 13 / Science 7 / ICLR 2025 1 / ACL 1）。
#      ⇒ 界面上「发表 venue」这一维几乎**是空的**，而库里 17,413 篇有录用证据。
#   ② **真相在 `meta_json.venue_status`**（`level='accepted'` 时 17,413 篇），
#      但它有 **38 个原始取值** —— 同一个会议有多种写法：
#          `ICML 2026 (PMLR v306)` 6,552 篇 / `ICML` 309 篇 / `CVPR 2026` 4,042 篇 …
#      ⇒ 不归一的话，用户点「ICML」只拿到 309 篇，而桶名就叫「ICML」
#         ⇒ **看着能用、其实骗人**。
#   ③ `db/venue_status.py` 的 docstring 早就写明「`papers.venue` **不能用**」
#      （抽样 5 篇有 1 篇矛盾）⇒ 那一列不是真相来源。
#
# ⚖ 判据的口径（**尺子住在判据自己这里**）
#   · 真相来源 = `meta_json.venue_status`，**只算 `level='accepted'`**
#     （`mentioned` 只是「挂着/投稿过」，`unknown` 是「查不到」⇒ 都不是「发表在」）
#   · 旧来源 `categories.venue` 只在**没有 `venue_status` 字段**时回退用
#     （否则那 22 篇的信号会白丢）
#   · 归一规则 = 判据自己写死的四条（去括注 → 去年份 → 压空白 → 结尾介词则不成形）
#   · track 变体（`ACL 长文` / `Findings of ACL`）**不合并**
"""「发表 venue」这一维：读真来源、归一并成桶、且桶能筛。"""
import json
import pathlib
import sqlite3

import pytest

from app.backend import library

ROOT = pathlib.Path(__file__).resolve().parents[3]

#: 判据自己写死的归一口径（⛔ 不 import 产品的常量）
#:   ① 去括注 ② 去 4 位年份 ③ 压空白去首尾标点 ④ 结尾是介词/连词则不成形
_JUNK_TAIL = ("of", "and", "or", "the", "a", "an", "in", "on", "at", "for",
              "with", "to", "from", "by")


def _canon(raw):
    """判据自己的归一实现（**不复用产品那份** ⇒ 判据能独立钉住口径）。"""
    if raw is None:
        return None
    s = str(raw)
    for op, cl in (("(", ")"), ("（", "）")):
        while op in s and cl in s:
            i, j = s.index(op), s.index(cl)
            s = s[:i] + " " + s[j + 1:]
    out = []
    for tok in s.split():
        if len(tok) == 4 and tok.isdigit() and tok[:2] in ("19", "20"):
            continue
        out.append(tok)
    s = " ".join(out).strip(" ,;:.-–—/\\|")
    if not s:
        return None
    if s.rsplit(" ", 1)[-1].lower() in _JUNK_TAIL:
        return None
    return s


def _meta(paper_id, venue_status=None, categories=None):
    m = {}
    if venue_status is not None:
        m["venue_status"] = venue_status
    if categories is not None:
        m["categories"] = categories
    return json.dumps(m, ensure_ascii=False)


def _acc(venue):
    return {"level": "accepted", "venue": venue, "evidence": "Published in %s" % venue}


@pytest.fixture
def venue_db(tmp_path, monkeypatch):
    """合成库：覆盖「真来源 / 旧来源 / 非 accepted / 不成形 / track 变体」五种形态。"""
    from db import connect
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    rows = [
        # ── 真相来源：同一家会议的三种写法（该并成一桶） ──
        ("a1", _acc("ICML 2026 (PMLR v306)")),
        ("a2", _acc("ICML")),
        ("a3", _acc("ICML 2026")),
        # ── 另一种写法形态：年份该不该进桶 ──
        ("b1", _acc("CVPR 2026")),
        ("b2", _acc("CVPR")),
        # ── track 变体：该不该跟主会并桶 ──
        ("c1", _acc("ACL 2026 长文")),
        ("c2", _acc("ACL")),
        # ── 非 accepted：不算「发表在」 ──
        ("d1", {"level": "mentioned", "venue": "ICLR 2025", "evidence": "ICLR 2025 Website"}),
        ("d2", {"level": "unknown", "venue": None, "evidence": ""}),
        # ── 不成形的取值 ──
        ("e1", _acc("Journal of")),
        # ── 旧来源：没有 venue_status 字段（信号不能白丢） ──
        ("f1", None),
        # ── 真相说「查不到」但旧标签有值 ⇒ 也回退（服务器 A/B 抓出来的那条） ──
        ("h1", {"level": "unknown", "venue": None, "evidence": ""}),
        # ── 真相说「已录用但没名字」⇒ 回退 ──
        ("h3", {"level": "accepted", "venue": None, "evidence": ""}),
        # ── 真相与旧标签矛盾 ⇒ 真相赢（h2 的旧标签 ACL 是错值） ──
        ("h2", _acc("IROS 2026")),
        # ── 两边都没有 ──
        ("g1", None),
    ]
    old_labels = {"f1": ["Nature"], "h1": ["Science"], "h3": ["Nature"],
                  "h2": ["ACL"]}
    for pid, vs in rows:
        cats = {"venue": old_labels[pid]} if pid in old_labels else None
        conn.execute(
            "INSERT INTO papers(id,title,meta_json) VALUES (?,?,?)",
            (pid, "P " + pid, _meta(pid, venue_status=vs, categories=cats)))
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path


def _plain(resp):
    if hasattr(resp, "body"):
        try:
            return json.loads(resp.body)
        except Exception:                      # noqa: BLE001
            return {}
    if isinstance(resp, (dict, list)):
        return resp
    return {}


def _ids(payload):
    return sorted(p.get("id") for p in (payload.get("papers") or []))


def _venue_facet(payload):
    facets = payload.get("facets") or {}
    cats = facets.get("cats") or {}
    return cats.get("venue") or {}


# ── ① facet：读真来源、归一并桶 ──────────────────────────────────────


def test_venue这一维读venue_status而不是旧的categories(venue_db):
    """⚠⚠ 旧 facet 读 `categories.venue` ⇒ 真库只有 22 篇（0.12%）。

    ⚖ 判据口径：`venue_status.level='accepted'` 才算「发表在」。
    """
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert bucket.get("ICML") == 3, (
        "ICML 那一桶应当是 3 篇（三种写法并一桶），实为 %r" % (bucket,))
    assert "ICML 2026 (PMLR v306)" not in bucket, (
        "原始取值不该单独成一个桶（那就是「看着能用、其实骗人」）：%r" % (bucket,))


def test_非accepted的取值不进venue这一维(venue_db):
    """⚖ `mentioned` = 只是提到/投稿过；`unknown` = 查不到 ⇒ 都不是「发表在」。"""
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert "ICLR" not in bucket and "ICLR 2025" not in bucket, (
        "mentioned 的取值不该算「发表在」：%r" % (bucket,))
    assert "ICLR 2025" not in bucket, (
        "mentioned 的原始取值也不该进桶：%r" % (bucket,))


def test_不成形的取值不进venue这一维(venue_db):
    """⚖ `Journal of` 是被截断的期刊名 ⇒ 留在桶里就是给用户一个空选项。"""
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert not any("Journal of" in k for k in bucket), (
        "不成形的取值不该进桶：%r" % (bucket,))


def test_没有录用证据的旧标签不进venue这一维(venue_db):
    """⚖⚠ **第 3 档**（只有旧标签 `categories.venue` · **没有录用证据**）**不进这一维**。

    ⚖ 覆盖三种「没有录用证据」：
      `f1` 根本没有 `venue_status` 字段 · `h1` `level='unknown'`（**真相说查不到**）·
      `h3` `level='accepted'` 但 venue 名是空的。
    ⚖⚠ **旧 facet 显示的恰好就是这一档**（Nature 13 / Science 7 …）
    ⇒ 换掉它才是这次的目的 ⇒ **这两个桶不该回来**。
    ⚖⚠ 把它们塞回来 = **过度断言**：那不是「发表在哪」的证据
    （16 篇真相**明说查不到**）⇒ 而且**把已判完的结论重新推翻一次**。
    ⚖⚠ 本轮第一版**恰恰反着做**（回退到旧标签）⇒ 实测那 20 篇里有 16 篇是
    `level='unknown'` ⇒ ⇒ 去掉（本条判据就是钉住那个决定的）。
    """
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert "Nature" not in bucket, (
        "旧标签那一档不该成桶（它没有录用证据）：%r" % (bucket,))
    assert "Science" not in bucket, (
        "旧标签那一档不该成桶（它没有录用证据）：%r" % (bucket,))
    assert bucket.get("IROS") == 1, (
        "h2 的真相是 IROS ⇒ 应当按真相算进去，实为 %r" % (bucket,))


def test_真相与旧标签矛盾时以真相为准(venue_db):
    """⚖ `h2`：真相说「已录用 at IROS」，旧标签说「ACL」⇒ **真相赢**。

    ⚖ 旧标签是**没有录用证据**的来源（那一档整体不进 facet）⇒
    两者冲突时更不能用旧的。
    """
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert bucket.get("IROS") == 1, (
        "h2 应当按真相算进 IROS，实为 %r" % (bucket,))
    assert bucket.get("ACL") == 1, (
        "h2 的旧标签是错值 ⇒ 不该混进 ACL 桶（该桶只有 c2），实为 %r" % (bucket,))
    sub = _plain(library.list_papers(venue="ACL", limit=50))
    assert _ids(sub) == ["c2"], (
        "按 ACL 筛选也不该命中 h2，实为 %s" % _ids(sub))


def test_年份不进venue桶(venue_db):
    """⚖ 年份是**另一个维度**（year）⇒ 混进 venue 会让筛选把不同年份混一起。"""
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert bucket.get("CVPR") == 2, (
        "CVPR 两种写法应当并成一桶（2 篇），实为 %r" % (bucket,))
    assert "CVPR 2026" not in bucket, "年份不该单独成一个桶：%r" % (bucket,)


def test_track变体不与主会并桶(venue_db):
    """⚖ `ACL 长文` 与 `ACL` 是**不同 track** ⇒ 不并桶。

    ⚖ 与 `core/ccf_venues.py::_NOT_A` 一致：Findings of ACL 不算 ACL。
    """
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert bucket.get("ACL") == 1, "ACL 应当只有主会那 1 篇，实为 %r" % (bucket,)
    assert bucket.get("ACL 长文") == 1, (
        "ACL 长文应当自己一桶，实为 %r" % (bucket,))


# ── ② 筛选：桶能筛，且与 facet 同口径 ────────────────────────────────


def test_按venue筛选命中该桶的全部论文(venue_db):
    """⚖ `?venue=ICML` ⇒ 命中三种写法的全部 3 篇。"""
    res = _plain(library.list_papers(venue="ICML", limit=50))
    assert _ids(res) == ["a1", "a2", "a3"], (
        "按 ICML 筛选应当命中 3 篇，实为 %s" % _ids(res))


def test_筛选与facet同口径(venue_db):
    """⚠⚠ 每一个桶，点进去的篇数必须**等于**facet 上写的那个数。

    ⚖ 这是「桶名骗人」的最后一道闸：facet 说 3 篇、点进去 309 篇 ⇒ 界面在骗人。
    """
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert bucket, "facet 的 venue 维是空的 ⇒ 界面上没有可点的维度"
    for name, n in sorted(bucket.items()):
        # ⚖ limit 用 100（`MAX_LIMIT`）—— 超过上限会拿到 400 而不是空列表，
        #   那会让本判据测到「上限」而不是「口径」。
        sub = _plain(library.list_papers(venue=name, limit=100))
        got = len(sub.get("papers") or [])
        assert got == n, (
            "桶 %r 的 facet 写 %d 篇，点进去有 %d 篇 ⇒ 口径不一致" % (name, n, got))


def test_用户传原始写法也能命中同一个桶(venue_db):
    """⚖ 用户输入与库里写法不同时（手敲 `ICML 2026`）⇒ **同一把尺子**归一后仍命中。"""
    a = _plain(library.list_papers(venue="ICML", limit=50))
    b = _plain(library.list_papers(venue="ICML 2026", limit=50))
    assert _ids(a) == _ids(b) == ["a1", "a2", "a3"], (
        "原始写法与归一后的桶名应当等价：%s vs %s" % (_ids(a), _ids(b)))


def test_按venue筛选只命中主会不命中track变体(venue_db):
    """⚖ 桶之间不许互相串（否则「点 ACL 却拿到 Findings」= 骗人）。"""
    res = _plain(library.list_papers(venue="ACL", limit=50))
    assert _ids(res) == ["c2"], (
        "ACL 应当只命中主会那 1 篇（ACL 长文是另一个 track），实为 %s" % _ids(res))


def test_筛不存在的venue返回空而不是全库(venue_db):
    """⚠⚠ 静默忽略非法值 = 用户点了却拿到**全库**，而界面还显示「已筛选」。"""
    res = _plain(library.list_papers(venue="ICML 2026 (PMLR v306) 不存在", limit=50))
    assert _ids(res) == [], (
        "不存在的 venue 应当返回空，实为 %s（若返回全库，界面在骗人）" % _ids(res))


# ── ③ 降级路径：不许崩 ──────────────────────────────────────────────


def test_没有json1时venue这一维不崩(venue_db, monkeypatch):
    """⚖ 没有 JSON1 的 sqlite ⇒ 走 Python 侧统计 ⇒ 必须仍然给得出桶。"""
    monkeypatch.setattr(library, "_has_json1", lambda: False)
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert isinstance(bucket, dict), "降级路径应当仍给得出这一维：%r" % (bucket,)
    # ⚖ 整桶逐项比（⛔ 不只比一个数：降级路径的**口径漂移**正是这么漏出去的）
    assert bucket == {"ICML": 3, "CVPR": 2, "ACL": 1, "ACL 长文": 1,
                      "IROS": 1}, (
        "降级路径的归一口径应当与正常路径完全一致，实为 %r" % (bucket,))


def test_导出与列表用同一套venue筛选(venue_db):
    """⚖ 列表筛了、导出没筛 ⇒ 屏幕上 3 篇、文件里 18,962 篇 ⇒ 自己破了承诺。

    ⚖ 这一维的筛选要过**反查表**（桶名 → 原始写法）⇒ 导出这条腿也得挂上，
      否则它会静默地导出 0 篇（用户以为导了 3 篇）。
    """
    res = library.export_papers_bibtex(venue="ICML", cap=100)
    assert res.get("status") == "ok", res
    assert res.get("count") == 3, (
        "导出应当与列表同一口径（ICML 3 篇），实为 %r" % (res.get("count"),))
    assert res.get("content", "").count("@") == 3, (
        "导出内容里的条目数应当也是 3：%r" % (res.get("content"),))


def test_被提到但没录用的会议筛不出论文(venue_db):
    """⚖ `mentioned`（只是提到/投稿过）不是「发表在」⇒ 它不该有可筛的桶。"""
    res = _plain(library.list_papers(venue="ICLR 2025", limit=50))
    assert _ids(res) == [], (
        "只被提到的会议不该筛出论文（那是「挂着/投稿过」），实为 %s" % _ids(res))


def test_旧标签那一档既不进facet也筛不出论文(venue_db):
    """⚖⚠ **第 3 档**（只有旧标签 · 无录用证据）**两头都不许出现**。

    ⚖ 进 facet = 过度断言（那不是「发表在哪」的证据）；
    ⚖ 筛得出 = 用户能筛到一个**界面上根本没有的桶**（点不到、只能手敲 URL）。
    ⚖ 旧 facet 恰好显示的就是这一档 ⇒ 换掉它才是这次的目的。
    """
    res = _plain(library.list_papers(limit=50))
    bucket = _venue_facet(res)
    assert "Nature" not in bucket and "Science" not in bucket, (
        "旧标签那一档不该成桶：%r" % (bucket,))
    for name in ("Nature", "Science"):
        sub = _plain(library.list_papers(venue=name, limit=50))
        assert _ids(sub) == [], (
            "旧标签那一档不该筛得出论文（%s）：%s" % (name, _ids(sub)))


def test_老库没有venue_status字段时不崩(tmp_path, monkeypatch):
    """⚖ 老库（2026-10-06 之前的库）没有 `venue_status` ⇒ 不许 500。"""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT, "
                 "meta_json TEXT DEFAULT '{}')")
    conn.execute("INSERT INTO papers(id,title) VALUES ('p1','P one')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    res = _plain(library.list_papers(limit=10))
    assert res.get("status") != "error", "老库不该报错：%r" % (res,)
    assert isinstance(_venue_facet(res), dict), "老库的 venue 维应当是空 dict"


# ── ④ 归一判据本身（纯函数） ────────────────────────────────────────


def test_归一判据的四条规则():
    """⚖ 归一口径住在判据自己这里 ⇒ 不依赖产品那份是否写对。"""
    try:
        from core.venue_canon import canonical_venue
    except ImportError as exc:                    # pragma: no cover
        pytest.fail("core/venue_canon.py 还不存在：%s" % exc)
    cases = [
        ("ICML 2026 (PMLR v306)", "ICML"),        # ① 去括注 ② 去年份
        ("ICML 2026", "ICML"),                     # ② 去年份
        ("CVPR", "CVPR"),                          # 原样
        ("ACL 2026 长文", "ACL 长文"),              # ② 去年份，但不并 track
        ("Findings of ACL 2026", "Findings of ACL"),
        ("Journal of", None),                      # ④ 结尾介词 ⇒ 不成形
        ("", None),                                # 空
        (None, None),                              # 没有
    ]
    for raw, expect in cases:
        assert canonical_venue(raw) == expect, (
            "归一 %r 应当是 %r，实为 %r" % (raw, expect, canonical_venue(raw)))
