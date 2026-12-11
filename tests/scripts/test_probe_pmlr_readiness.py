# -*- coding: utf-8 -*-
"""`scripts/probes/probe_pmlr_readiness.py` 的判据（2026-10-13）

## 这个脚本要防的，是**开跑前判断错**的那种错误

它给出「能不能开跑 / 要几小时」这种结论，于是它自己就成了
一个**需要被验证的仪器**。本文件钉的是它的几条反假绿性质。

## 六条性质与它们各自防的病

| 判据 | 防的病 |
|---|---|
| `x1` HTTP 200 但 0 字节判失败 | 限流常回 200 ⇒ 只看状态码是**假绿灯** |
| `x2` 没探 ⇒ None；探了失败 ⇒ False | 「把连不上」说成「不知道」，处方会治错 |
| `x3` 估算缺输入 ⇒ None | **编一个看似完整的数字** |
| `x4` 估算必须乘折算系数 | 裸探针 ≠ 脚本实跑，不折算会**低估三分之一** |
| `x5` 闸门顺序：blocked > unknown > go | 「没测」被读成「测过了，没问题」 |
| `x6` prefix 不带 `%` ⇒ 抛 | `LIKE 'pmlr:'` 退化成**等值**、恒 0 行 ⇒ 谎报「库里没有」 |

⚠⚠ **本文件里 x6 与 x1 都是第一版真踩过的**：
  · 第一版默认 `prefix="pmlr:"` ⇒ 脚本报「库里一篇 pmlr: 都没有」
    —— 而真库有 6552 篇。**一句关于数据库的假话**，还会把人引去查
    一个不存在的问题（我花了一轮去查「为什么库里没有 pmlr」）。
  · `_detect_shape` 第一版读 `r["ok"]` 而 `_http` 根本不返回这个键
    ⇒ 真跑第一步就 `KeyError` 崩掉。
⇒ 判据必须能抓住**这类**「看起来在跑、其实在说假话」的缺陷。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.probes.probe_pmlr_readiness import (          # noqa: E402
    SCRIPT_EFFICIENCY, check_candidates, estimate_hours, http_probe_ok,
    network_verdict, verdict,
)


# ── x1：200 但 0 字节 ────────────────────────────────────────────

@pytest.mark.parametrize("status,nbytes,want", [
    (200, 1024, True),
    (200, 1, True),
    (200, 0, False),      # ⚠ 限流/空响应常回 200
    (200, None, False),   # 量不到 ⇒ 不许当成通过
    (None, 1024, False),
    (204, 0, False),
    (404, 512, False),
    (500, 512, False),
    (302, 4096, False),   # ⚠ 未跟随的重定向不算通过
])
def test_x1_http200但0字节判失败(status, nbytes, want):
    assert http_probe_ok(status, nbytes) is want, \
        "status=%r bytes=%r ⇒ %s，期望 %s" % (status, nbytes,
                                            not want, want)


# ── x2：没探 vs 探了失败 ─────────────────────────────────────────

def test_x2_没探是None而不是False():
    assert network_verdict([]) is None, \
        "一条都没探必须报「未知」，不能报「失败」（否则处方会治错）"


def test_x2_探了失败是False而不是None():
    r = network_verdict([{"status": 200, "n_bytes": 4096},
                         {"status": None, "n_bytes": None}])
    assert r is False, "连接被拒是「探到了、失败」，不是「不知道」"


def test_x2_全通过是True():
    assert network_verdict([{"status": 200, "n_bytes": 10},
                            {"status": 200, "n_bytes": 10}]) is True


# ── x3：缺输入不许编数字 ─────────────────────────────────────────

@pytest.mark.parametrize("n_cand,thr", [
    (None, 100.0), (0, 100.0), (6063, None), (6063, 0), (6063, -1),
    (None, None),
])
def test_x3_缺输入返回None不编数字(n_cand, thr):
    assert estimate_hours(n_cand, thr) is None, \
        "输入 (%r, %r) 缺失却给出了数字 —— 那是不存在的信息" % (n_cand, thr)


def test_x3_两个输入都在才给估算():
    est = estimate_hours(6063, 100.0)
    assert est and est["total_h"] > 0
    assert est["blocks"] == pytest.approx(6063 * 84.5)


# ── x4：折算系数必须生效 ─────────────────────────────────────────

def test_x4_折算系数必须生效():
    """裸探针吞吐直接拿来算 ⇒ 会**高估**（脚本实跑更慢）。

    ⚠ 方向容易记反：裸探针快、脚本慢 ⇒ 不折算是**高估**总时长；
    而实测里脚本 46.5 vs 裸探针 61.1，估「61.1 块/s 能跑多久」
    会比真实**更快** ⇒ 报出来的时长偏小 ⇒ 提前喊「能跑完了」。
    """
    n, raw = 6063, 100.0
    est = estimate_hours(n, raw)
    naive = (n * 84.5) / raw / 3600.0        # 不折算
    assert est["throughput_eff"] == pytest.approx(raw * SCRIPT_EFFICIENCY)
    assert est["vector_h"] > naive, \
        "折算后向量腿耗时应**更长**（脚本比裸探针慢）"
    assert 0 < SCRIPT_EFFICIENCY <= 1.0, "折算系数必须落在 (0, 1]"


def test_x4_两腿相加而不是取max():
    """⚠ 两腿必须**串行**（同库写-写撞 SQLITE_BUSY），所以是相加。"""
    est = estimate_hours(6063, 100.0)
    assert est["total_h"] == pytest.approx(est["body_h"] + est["vector_h"])


# ── x5：闸门顺序 ─────────────────────────────────────────────────

def test_x5_被卡优先于量不到():
    v, blocked, unknown = verdict([("网络", False), ("后端", None)])
    assert v == "blocked" and blocked == ["网络"]


def test_x5_量不到不许判go():
    v, _b, unknown = verdict([("网络", True), ("后端", None)])
    assert v == "unknown" and unknown == ["后端"], \
        "「没测」被读成「测过了没问题」—— 结论里不能出现 go"


def test_x5_全过才是go():
    assert verdict([("a", True), ("b", True)])[0] == "go"


def test_x5_空清单不许判go():
    """一条都没跑 ⇒ 不是「全过」。"""
    v, _b, unknown = verdict([])
    assert v == "unknown", "空清单被判成 go ⇒ 脚本崩在采集前也会说「可以开跑」"


# ── x6：LIKE 必须带通配符 ────────────────────────────────────────

def test_x6_prefix不带通配符必须抛(tmp_path):
    """`LIKE 'pmlr:'` 没有 `%` 就是**等值**，恒匹配 0 行。

    ⚠ 第一版默认就是这么写的 ⇒ 脚本报「库里一篇 pmlr: 都没有」，
    而真库有 6552 篇 —— **谎报数据库状态**，会把人引去查不存在的问题。
    """
    with pytest.raises(ValueError, match="通配符|等值"):
        check_candidates(db_path=tmp_path / "x.db", prefix="pmlr:")


def test_x6_默认prefix只匹配pmlr并按块数筛选候选(tmp_path):
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, meta_json TEXT);"
        "CREATE TABLE chunks (paper_id TEXT);"
        "INSERT INTO papers VALUES ('pmlr:short', '{}'), ('pmlr:indexed', '{}'),"
        " ('arxiv:short', '{}');"
        "INSERT INTO chunks VALUES ('pmlr:short'), ('pmlr:indexed'), ('pmlr:indexed');"
    )
    conn.close()

    result = check_candidates(db_path=db)
    assert result["ok"] is True, result
    assert result["total"] == 2, result
    assert result["candidates"] == 1, result

# ── x7：本地取源闸（2026-10-13 加）────────────────────────────────
#
# ⚠⚠ 加这一组的原因不是「补覆盖率」，而是**修一处闸门会报出与事实
#   相反的结论**的缺陷：PMLR 的 raw 主机本机 curl 000，而 codeload 通
#   ⇒ 本地取源时「网络」根本不是取源路径。
#   拿它当闸门 ⇒ 报「先别开跑」⇒ 下个会话据此继续干等 GitHub 解限。
#
#   ⇒ 闸门必须**整条换成 check_local**，不是跳过、不是记个警告。

from scripts.probes.probe_pmlr_readiness import check_local as _check_local  # noqa: E402


def _lib_local(tmp_path, pid="pmlr:aaa26a",
               url="https://proceedings.mlr.press/v306/aaa26a.html"):
    db = tmp_path / "papers.db"
    c = sqlite3.connect(str(db))
    c.executescript("CREATE TABLE papers (id TEXT PRIMARY KEY, url TEXT, "
                    "title TEXT, abstract TEXT, source TEXT, meta_json TEXT DEFAULT '{}');")
    c.execute("INSERT INTO papers (id,url) VALUES (?,?)", (pid, url))
    c.commit()
    c.close()
    return db


def _pdf_dir_with(tmp_path, slug, content=b"%PDF-1.4\nfake"):
    d = tmp_path / "v306" / "assets" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / ("%s.pdf" % slug)).write_bytes(content)
    return tmp_path / "v306"


def test_x7_目录不存在判坏(tmp_path):
    r = _check_local(tmp_path / "nope", db_path=_lib_local(tmp_path))
    assert r["ok"] is False and "不是目录" in r["detail"]


def test_x7_目录里没PDF判坏且点名顶层目录名(tmp_path):
    """⚠ 解包模式落空时 `tar` **返回码仍是 0** ⇒ 「文件数 0」是唯一的信号。
    ⇒ 这条必须报 False，且要把「顶层目录名猜错」这个真因说出来，
    否则下一个人会去查网络。"""
    empty = tmp_path / "v306"
    empty.mkdir()
    r = _check_local(empty, db_path=_lib_local(tmp_path))
    assert r["ok"] is False, "空目录应判坏"
    assert "v306-main" in r["detail"], "没点名真因：%s" % r["detail"]


def test_x7_有PDF但对不上库里的论文判坏(tmp_path):
    """⚠⚠ 这两种「坏」的症状完全一样（这批全失败），
    但处方相反：一个重下包，一个改映射规则。必须分开报。"""
    d = _pdf_dir_with(tmp_path, "zzz26z")
    r = _check_local(d, db_path=_lib_local(tmp_path))
    assert r["ok"] is False, "对不上必须判坏（不能因为「目录里有 PDF」就算过）"
    assert "对不上" in r["detail"]


def test_x7_混进HTML错误页判坏(tmp_path):
    d = _pdf_dir_with(tmp_path, "aaa26a",
                      b"%PDF-1.4\n<html>rate limit</html>" * 5)
    d = tmp_path / "v306"
    (d / "assets" / "aaa26a" / "aaa26a.pdf").write_bytes(
        b"<html>rate limit exceeded</html>")
    r = _check_local(d, db_path=_lib_local(tmp_path))
    assert r["ok"] is False, "非 PDF 没被判坏：%r" % (r,)


def test_x7_一切正常判好且带上样本命中方式(tmp_path):
    d = _pdf_dir_with(tmp_path, "aaa26a")
    r = _check_local(d, db_path=_lib_local(tmp_path))
    assert r["ok"] is True, "正常本地源应判好：%r" % (r,)
    assert "aaa26a" in r["detail"], "没报出样本是哪篇：%s" % r["detail"]


def test_x7_读库失败报问号而不是好也不是坏(tmp_path):
    """⚠⚠ 量不到 ⇒ 必须报 `?`。报「好」会让它给出「可以开跑」；
    报「坏」会让它给出「先别开跑」—— 而真相是**不知道**。"""
    d = _pdf_dir_with(tmp_path, "aaa26a")
    r = _check_local(d, db_path=tmp_path / "does_not_exist.db")
    assert r["ok"] is None, "读库失败应报 ?（None），实得 %r" % (r.get("ok"),)


def test_x7_库里没有该前缀报问号(tmp_path):
    d = _pdf_dir_with(tmp_path, "aaa26a")
    r = _check_local(d, db_path=_lib_local(tmp_path, pid="acl:z", url="http://x/z"))
    assert r["ok"] is None, "无从验证映射时应报 ?，实得 %r" % (r.get("ok"),)


def test_x8_给了pdf_dir就不许再探网络(monkeypatch):
    """⚠⚠ **本组的正身**：本地模式下**不许**调 `check_network`。

    它探的是 raw.githubusercontent.com —— 那个主机的状态与
    「能不能拿到 PMLR 正文」**无关**（codeload 通就是反例）。
    探它等于把一个无关信号混进闸门。
    """
    import scripts.probes.probe_pmlr_readiness as P

    def boom(*a, **k):
        raise AssertionError("本地模式不该探网络闸")

    monkeypatch.setattr(P, "check_network", boom)
    monkeypatch.setattr(P, "check_candidates",
                        lambda *a, **k: {"ok": True, "candidates": 0, "total": 0,
                                         "detail": "stub"})
    monkeypatch.setattr(P, "check_backend",
                        lambda *a, **k: {"ok": True, "throughput_raw": 1.0,
                                         "detail": "stub"})
    monkeypatch.setattr(P, "check_disk", lambda *a, **k: {"ok": True, "detail": "stub"})
    monkeypatch.setattr(P, "check_writers", lambda *a, **k: {"ok": True, "detail": "stub"})

    import tempfile
    empty = Path(tempfile.mkdtemp()) / "v306"
    empty.mkdir()
    # 本地目录为空 ⇒ 这一闸判坏 ⇒ main 返回 1，但**关键是不该碰网络**
    rc = P.main(["--pdf-dir", str(empty), "--skip-throughput"])
    assert rc == 1, "本地源判坏时应返回 1，实得 %s" % rc
