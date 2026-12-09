"""tests/benchmarks/test_probe_abstract_sources.py

守卫：会议源摘要探测脚本（`scripts/probes/probe_abstract_sources.py`）。

## 为什么需要它

2026-10-06 真库有 **15207 篇会议录用清单**（`official_proceedings`），
实测：**有标题 15206 · 有摘要 0 · 有 pdf_path 0 · tldr 全空**。
`app/backend/library.py::_unsearchable_papers` 统计这个数，
面板会说「重建后依然搜不到」—— 但那只回答「有多少篇搜不到」，
**不回答「能不能让它们可搜」**。

本脚本回答后者，只读探测。写它时踩过的坑，逐条钉住。

## 本文件钉六件事

① **只读** —— 不得成为写生产库的路径（这是探测脚本，不是补数据脚本）
② **区分「抓不到」与「本机环境被拦」** —— TLS 阻断不是「源里没有摘要」
③ **匹配到元数据不算抓到摘要** —— 抓到 0~80 字必须判为失败
④ **三源用各自的解析器** —— 结构不同，照抄别人的必错
⑤ 失败**必须带证据**（错误类型 / 抓到多少字），不给无依据的结论
⑥ 退出码可当门禁用（有源抓不到 ⇒ 非 0）
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.probes.probe_abstract_sources as P  # noqa: E402


def _make_db(path: Path, rows) -> None:
    """rows = [(url,)]"""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, "
                     "abstract TEXT, source TEXT, url TEXT)")
        conn.executemany(
            "INSERT INTO papers (id, title, abstract, source, url) "
            "VALUES (?,?,?,?,?)",
            [("p%d" % i, "T%d" % i, "", "official_proceedings", u)
             for i, (u,) in enumerate(rows)])
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "papers.db"
    _make_db(p, [("https://aclanthology.org/2026.acl-long.1/",),
                 ("https://proceedings.mlr.press/v306/abas26a.html",),
                 ("https://openaccess.thecvf.com/content/CVPR2026/html/X.html",)])
    return p


# ═════════════ ① 只读 ═════════════


def test_probe_never_writes_to_the_database(db):
    """⚠⚠⚠ 探测脚本**绝不能**变成写生产库的路径。

    ⚠ 补摘要 = UPDATE 15207 行的 `abstract`，那是**人的决定**
      （本项目对真库的约定）。而「探测」与「补数据」如果同处一个脚本，
      迟早有人顺手加个 `--apply` 就把库改了。
    """
    before = db.read_bytes()
    P.main(["--db", str(db), "--per-source", "1", "--delay", "0"])
    assert db.read_bytes() == before, "探测脚本动了数据库"


def test_probe_has_no_apply_flag():
    """⚠ 正控：**没有**任何开关能让它写库。

    ⚠ 这是「只读」这条声称的**机制**判据，不是行为判据 ——
      「跑完库没变」在「本来就只读」和「偷偷写了但没影响到我读的行」
      两种情况下都成立。
    """
    src = Path(P.__file__).read_text(encoding="utf-8")
    for banned in ("--apply", "UPDATE papers", "INSERT INTO papers",
                   "DELETE FROM papers", "conn.commit()"):
        assert banned not in src, f"脚本里出现了 {banned!r} —— 它可能能写库"


# ═════════════ ② 区分「抓不到」与「环境被拦」 ═════════════


def test_tls_failure_is_not_reported_as_missing_abstract(monkeypatch):
    """⚠⚠⚠ **本机 TLS 被拦 ≠ 那个源没有摘要**。

    ⚠⚠ 2026-10-06 实测：`openaccess.thecvf.com` 在本机
      `CERTIFICATE_VERIFY_FAILED`（Hostname mismatch），
      `urllib` 与 `curl` **独立复现同一错误**（curl 报 SSL 60）。
      把这个记成「CVPR 源抓不到摘要」⇒ 会让用户去换源、
      甚至以为那些论文没摘要 ⇒ **方向整个反了**。

    ⇒ 失败必须带 `failure_kind='tls_blocked'` 与一句明说。
    """
    import urllib.error
    err = urllib.error.URLError(
        ssl_error := Exception(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
            "Hostname mismatch, certificate is not valid for 'x'"))

    def _boom(url, timeout=25.0):
        raise err

    monkeypatch.setattr(P, "_fetch", _boom)
    r = P.probe_one("https://openaccess.thecvf.com/x.html")
    assert r["ok"] is False
    assert r["failure_kind"] == "tls_blocked", r
    assert "不能据此说" in r.get("note", ""), \
        f"没有明说「这不能证明源里没摘要」：{r}"


def test_unreachable_is_distinguished_from_tls_blocked(monkeypatch):
    """⚠ 两种失败的**处置完全不同**：TLS 阻断换台机器就好，
    「源不可达」要去查那个网站是不是下线了。混起来会误导排查。"""
    import urllib.error
    err = urllib.error.URLError(Exception("Connection refused"))

    def _boom(url, timeout=25.0):
        raise err

    monkeypatch.setattr(P, "_fetch", _boom)
    r = P.probe_one("https://example.invalid/x")
    assert r["failure_kind"] == "unreachable", r


# ═════════════ ③ 匹配到元数据不算抓到 ═════════════


def test_short_match_is_not_counted_as_abstract(monkeypatch):
    """⚠⚠ PMLR 页面上有 `<meta name="citation_abstract_html_url">` ——
    第一版正则误去匹配它，**抓到 0 字**，
    而那与「源里没有摘要」**症状完全一样**。

    ⇒ 必须有字数下限，且抓到太短时要说清「抓到的是元数据不是摘要」。
    """
    html = ('<html><head><meta name="citation_abstract_html_url" '
            'content="https://x/abs.html"></head><body></body></html>')
    monkeypatch.setattr(P, "_fetch", lambda url, timeout=25.0: html)
    r = P.probe_one("https://proceedings.mlr.press/v306/abas26a.html")
    assert r["ok"] is False, r
    assert r["failure_kind"] == "no_abstract_block", r
    assert "元数据" in r.get("note", ""), \
        f"没说清「抓到的是元数据」：{r}"


def test_real_looking_abstract_is_accepted(monkeypatch):
    """⚠ 正控：够长的摘要必须被判成抓到（别把下限设过头）。"""
    body = "Abstract " + ("real content " * 60)
    html = '<div id="abstract">%s</div>' % body
    monkeypatch.setattr(P, "_fetch", lambda url, timeout=25.0: html)
    r = P.probe_one("https://proceedings.mlr.press/v306/x.html")
    assert r["ok"] is True, r
    assert r["pattern"] == "mlr", r
    assert r["abstract_chars"] >= P.MIN_ABSTRACT_CHARS


def test_min_threshold_is_actually_used():
    """⚠ 钉住那个下限的量级（改它会让上面两条判据的意图变味）。"""
    assert 100 <= P.MIN_ABSTRACT_CHARS <= 400, \
        f"下限 {P.MIN_ABSTRACT_CHARS} 偏离本项目实测的量级（页眉/元数据 <100）"


# ═════════════ ④ 三源各自的解析器 ═════════════


def test_three_sources_have_distinct_patterns():
    """⚠⚠ 三个源的摘要块结构**各不相同**。

    ⚠ 这是本脚本最容易照抄出错的地方：三个源共用一个正则，
      症状是「两个源抓到 0 字」而看起来像「那两个源没有摘要」。
    """
    names = [name for _, name in P._PATTERNS]
    assert set(names) == {"aclanthology", "mlr", "cvf"}, names
    assert len(set(p for p, _ in P._PATTERNS)) == len(P._PATTERNS), \
        "两个源用了同一个正则"


@pytest.mark.parametrize("name,html,marker", [
    ("aclanthology",
     '<div class="card-body acl-abstract">%s</div>', "ACL"),
    ("mlr", '<div id="abstract">%s</div>', "PMLR"),
    ("cvf", '<div id="abstract">%s</div>', "CVPR"),
])
def test_each_source_parses_its_own_layout(monkeypatch, name, html, marker):
    """⚠ 正控：每个源的**自己的**布局都能抽出来。"""
    body = "Abstract " + ("content for %s " % marker) * 60
    monkeypatch.setattr(P, "_fetch",
                        lambda url, timeout=25.0: html % body)
    r = P.probe_one("https://%s.example/x.html" % name)
    assert r["ok"] is True, "%s 抓不到：%r" % (marker, r)


# ═════════════ ⑤⑥ 分组与退出码 ═════════════


def test_sources_are_grouped_by_real_domain(db):
    """⚠⚠ `_sources()` 返回的是 ``(域名标识, url 前缀)``，
    而真库里的前缀**带路径**（`https://aclanthology.org/202`）——
    因为 ACL 的编号是 `2026.acl-long.1`，前 28 字符会把 `2026` 也吃进来。

    ⇒ 判据不能假设键就是域名，要按**标识**分。
    （第一版写 `dict(_sources(conn))` 的键 ⇒ 只拿到 `cvf`/`mlr`，
      当场判红。红的对：是我把返回契约记错了。）
    """
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        pairs = P._sources(conn)
    finally:
        conn.close()
    by_name = {name: prefix for name, prefix in pairs}
    assert set(by_name) == {"aclanthology", "mlr", "cvf"}, by_name
    # ⚠ 每个前缀都必须是真库 url 的开头（否则探测时会一条都取不到）
    assert all(v.startswith("https://") for v in by_name.values()), by_name
    # ⚠⚠ 域名前缀**不许被截断**（这条判据第一版就抓到了真缺陷）：
    #   `substr(url,1,28)` 把 `openaccess.thecvf.com` 截成
    #   `openaccess.thecvf.co`（少末尾 m）⇒ `in "cvf.com"` 判不出来
    #   ⇒ 整源落进 `unknown`，而那个分支没有摘要解析器
    #   ⇒ 4042 篇 CVPR 论文一条都抓不到、**且不报任何错**。
    assert "unknown" not in by_name, \
        f"有源被归进 unknown（= 没有解析器 = 一条都抓不到）：{by_name}"
    # ⚠ 真正要钉的是「**域名**没被截断」——
    #   前缀带路径（ACL 会截到 `2026.acl-long.1`）是正常的，
    #   截断的症状只出现在域名末尾（`thecvf.co` 少了个 m）。
    for name, prefix in by_name.items():
        host = prefix.split("//", 1)[-1].split("/", 1)[0]
        # ⚠ 真库三个域的**完整**域名（第一版我写成 `mlr.press`，
        #   实际是 `proceedings.mlr.press` ⇒ 判据自己写错了当场判红）。
        #   重点是它们**不以截断形态**出现：`openaccess.thecvf.co`（少 m）。
        assert host in ("aclanthology.org", "proceedings.mlr.press",
                        "openaccess.thecvf.com"), \
            f"{name} 的域名被截断了：{host}（前缀 {prefix}）"
        assert not host.endswith(".co") or host.endswith(".com"), \
            f"{name} 的域名疑似被截断（.co 不是合法结尾）：{host}"


def test_exit_code_is_nonzero_when_a_source_fails(monkeypatch, db, tmp_path):
    """⚠ 退出码可当门禁用 ⇒ 失败必须是 0以外的数。

    ⚠ 「跑完没抛异常」不等于「成功」—— 探测全部失败时若仍返回 0，
      这个脚本在流程里就只是个摆设。
    """
    monkeypatch.setattr(P, "_fetch",
                        lambda url, timeout=25.0: "<html>no abstract here</html>")
    rc = P.main(["--db", str(db), "--per-source", "1", "--delay", "0",
                 "--out", str(tmp_path / "r.json")])
    assert rc != 0, "全源失败却返回 0 —— 这个退出码不能当门禁用"