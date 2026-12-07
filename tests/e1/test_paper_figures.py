"""插图出图：把论文里现成的图显示出来。

## 起因

`app/backend/library.py` 的 `_figures_of` docstring 写着「后端没有对应的
静态挂载路由，所以这里给路径而不是 URL」—— 于是论文详情页一直显示
「插图 N 张在后端给的本地目录里…本应用没有静态挂载它们，所以这里不画图」。

真库实测（2026-10-03）：

    有图的论文   **826 / 837**
    每篇图数     中位 6，最多 106，共 7570 张
    扩展名       7568 webp + 2 png
    单张大小     中位 61 KB，**最大 36 MB**

也就是说 99% 的论文本来就有图，而论文的架构图与结果图往往就是全文重点。
**数据在、载荷（路径）对、投递缺** —— 与本项目这一串缺陷同一族。

## 为什么用合成库而不是真库

真库里的图在**仓库外**的另一个项目（daily-paper-reader）的目录下。
用真库写判据的话：那个目录不在就全红，而在的话又依赖别人项目的布局。
所以这里用 tmp_path 造一个合成库 + 合成图目录，判据自洽。
真库那条只在最后单独量一次（见 test_真库登记了图的论文目录都还在）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library as L  # noqa: E402


# ── 合成库 ────────────────────────────────────────────────────────

@pytest.fixture
def figlib(tmp_path, monkeypatch):
    """一个带 1 篇论文 + 若干图的合成库。"""
    figs = tmp_path / "figs" / "p1"
    figs.mkdir(parents=True)
    (figs / "fig-001.webp").write_bytes(b"WEBP1")
    (figs / "fig-002.png").write_bytes(b"PNGDATA")
    (figs / "notes.txt").write_bytes(b"not a figure")
    # ⚠ 白名单外的文件**必须真的存在**：不创建的话拒绝它们的不是白名单，
    # 而是「文件不存在」，那样把白名单整条摘掉测试照样绿 —— 判据就成了摆设
    # （2026-10-03 实测：F2 变异就是这么打不红的，第一嫌疑果然是判据自己）。
    (figs / "fig-001.svg").write_bytes(b"<svg onload=alert(1)>")
    (figs / "fig-001.exe").write_bytes(b"MZ\x90\x00")
    (tmp_path / "figs" / "p2").mkdir()

    # 第二条腿：`_figures_of` 的 `figures_json` 分支**不过滤**（实测真库 826/826
    # 走 dpr_figures，这条腿目前是死的，但代码里就在那儿）。只守 dpr_figures
    # 的话，`list_figures` 的过滤在这条腿上就成了无人验证的防线。
    figs2 = tmp_path / "figs" / "p4"
    figs2.mkdir(parents=True)
    (figs2 / "fig-003.webp").write_bytes(b"WEBP3")
    (figs2 / "notes.txt").write_bytes(b"not a figure")
    (figs2 / "fig-003.svg").write_bytes(b"<svg onload=alert(1)>")
    # 扩展名**合法**、但不是 fig- 前缀 —— 区分两道过滤的职责：
    # 白名单放它过去，只有 `fig-` 前缀能拦。仅靠 notes.txt 是测不出来的
    # （它的扩展名也不在白名单里，两道检查都能拦 ⇒ 变异打不红）。
    (figs2 / "cover.png").write_bytes(b"COVER")

    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT, title TEXT, abstract TEXT, "
                 "year INT, venue TEXT, url TEXT, pdf_path TEXT, "
                 "citation_count INT, source TEXT, added_at TEXT, meta_json TEXT)")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INT, text TEXT, section TEXT, tokens INT)")
    conn.execute("CREATE TABLE authors (name TEXT)")
    conn.execute("CREATE TABLE paper_authors (paper_id TEXT, name TEXT)")
    for pid, meta in (
        ("p1", {"dpr_figures": str(figs)}),
        ("p2", {"dpr_figures": str(tmp_path / "figs" / "p2")}),   # 空目录
        ("p3", {}),                                              # 没登记图
        ("p4", {"figures_json": json.dumps(                     # 第二条腿
            [str(figs2 / "fig-003.webp"), str(figs2 / "notes.txt"),
             str(figs2 / "fig-003.svg"), str(figs2 / "cover.png")])}),
    ):
        conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, "标题 " + pid, "abs", 2026, None, None, None,
                      None, "arxiv", "2026-01-01", json.dumps(meta)))
    conn.commit()
    conn.close()
    monkeypatch.setenv("PAPERS_DB", str(db))
    return {"db": db, "figs": figs, "tmp": tmp_path}


def _json(resp):
    return json.loads(resp.body) if hasattr(resp, "body") else resp


# ── 1. 列表 ───────────────────────────────────────────────────────

def test_列出这篇论文的图(figlib):
    d = _json(L.list_figures("p1"))
    assert d["status"] == "ok", d
    names = [f["name"] for f in d["figures"]]
    assert names == ["fig-001.webp", "fig-002.png"], names
    assert d["count"] == 2 and d["served"] == 2, d


def test_非图文件不出现在列表里(figlib):
    """同目录混着三类不该列出的东西 —— 前缀不对的、非图片扩展名的。

    ⚠ `fig-001.svg` 光有 `fig-` 前缀，没有白名单它就会被列出来并发出 url，
    界面变成「列表里有、点开 404」。所以这里必须连同扩展名一起验。
    """
    names = [f["name"] for f in _json(L.list_figures("p1"))["figures"]]
    for bad in ("notes.txt", "fig-001.svg", "fig-001.exe"):
        assert bad not in names, f"{bad} 被列进插图列表了：{names}"
    # 正控：确实存在的图一张都没被误伤
    assert names == ["fig-001.webp", "fig-002.png"], names


def test_每张图都带可访问的url(figlib):
    for f in _json(L.list_figures("p1"))["figures"]:
        assert f["url"], f"这张图没有 url，前端无从显示：{f}"
        assert "/figures/" in f["url"]
        assert f["missing"] is False


def test_空图目录与未登记都如实说零(figlib):
    for pid, note in (("p2", "空目录"), ("p3", "未登记")):
        d = _json(L.list_figures(pid))
        assert d["count"] == 0, f"{pid}（{note}）不该报有图：{d}"
        assert d.get("note"), f"{pid} 没有给界面一句可说的话：{d}"


def test_库里没有这篇论文(figlib):
    d = _json(L.list_figures("nope"))
    assert d["count"] == 0, d


# ── 2. 出图 ───────────────────────────────────────────────────────

def test_能出图且是图片类型(figlib):
    r = L.get_figure("p1", "fig-001.webp")
    assert getattr(r, "media_type", "") == "image/webp", r
    r2 = L.get_figure("p1", "fig-002.png")
    assert getattr(r2, "media_type", "") == "image/png", r2


def test_文件不在了要说不在了(figlib):
    r = L.get_figure("p1", "fig-999.webp")
    assert getattr(r, "status_code", 0) == 404, r


# ── 3. 路径穿越（这一段是这个端点存在的主要风险）──────────────────

@pytest.mark.parametrize("name", [
    "../fig-001.webp",
    "..%2Ffig-001.webp",
    "fig-001.webp/../../../etc/passwd",
    "/etc/passwd",
    "sub/fig-001.webp",
    "....//fig-001.webp",
    "fig-001.webp\x00.png",
    "",
])
def test_目录穿越一律被拒(figlib, name):
    r = L.get_figure("p1", name)
    assert getattr(r, "status_code", 200) in (400, 404), (
        f"{name!r} 被放行了：{r}")


@pytest.mark.parametrize("name", ["fig-001.svg", "fig-001.exe"])
def test_白名单外的扩展名被拒(figlib, name):
    """⚠ 这两个文件在夹具里**是真实存在的**，且就在 p1 自己的图目录内。

    唯一能拒绝它们的只剩扩展名白名单 —— 如果哪天文件没被创建，这条
    就会因为「文件不存在」而恒绿，白名单摘掉也测不出来。
    """
    path = figlib["figs"] / name
    assert path.is_file(), f"夹具前提失效：{name} 没建，拒绝它的就不是白名单"
    r = L.get_figure("p1", name)
    assert getattr(r, "status_code", 200) in (400, 404), f"{name!r} 被放行了：{r}"
    # 正控：同一目录下的合法图确实能出 ⇒ 不是「这个目录被整体拒了」
    assert getattr(L.get_figure("p1", "fig-001.webp"), "status_code", 200) == 200


def test_figures_json那条腿同样过滤干净(figlib):
    """`_figures_of` 的 figures_json 分支**不**自己过滤 ⇒ 下游是唯一防线。

    实测真库 826/826 走的是 dpr_figures，所以这条腿只靠 dpr_figures 的
    用例是守不到的 —— 拆掉下游过滤，dpr_papers 侧仍绿，只有这条会红。
    """
    names = [f["name"] for f in _json(L.list_figures("p4"))["figures"]]
    assert names == ["fig-003.webp"], f"figures_json 分支没过滤干净：{names}"
    assert getattr(L.get_figure("p4", "notes.txt"), "status_code", 200) in (400, 404)
    assert getattr(L.get_figure("p4", "fig-003.svg"), "status_code", 200) in (400, 404)
    # cover.png 的扩展名在白名单内 ⇒ 拒它的**只可能是 fig- 前缀**那一道
    assert getattr(L.get_figure("p4", "cover.png"), "status_code", 200) in (400, 404)
    # 正控：这条腿本身是通的，否则上面几条可能只是「整条腿坏了」而恒绿
    assert getattr(L.get_figure("p4", "fig-003.webp"), "status_code", 200) == 200


def test_名字带NUL时返回None而不是抛异常(figlib):
    """⚠ realpath 对含 NUL 的路径抛 `ValueError`，**不是 OSError 子类**。

    端点入口的名字校验挡得住它，但 `_figure_resolve` 是公开函数：
    这里只接 OSError 的话，任何未来调用方（或名字校验被绕过时）
    都会拿到一个 500 而不是 None。2026-10-03 变异 F1b 抓到的。
    """
    conn = L._connect(figlib["db"])
    try:
        assert L._figure_resolve(conn, "p1", "fig-001.webp\x00.png") is None
    finally:
        conn.close()


def test_被拒的svg不回显内容(figlib):
    """svg 能带脚本 —— 拒它还不够，body 里也不能漏出文件内容。"""
    r = L.get_figure("p1", "fig-001.svg")
    body = getattr(r, "body", b"").decode("utf-8", "replace")
    assert "onload" not in body, body


def test_跨论文取不到别篇的图(figlib):
    """p1 的请求不能拿到 p2 目录下的文件（目录来自各自 meta_json）。"""
    (figlib["tmp"] / "figs" / "p2" / "fig-777.webp").write_bytes(b"X")
    r = L.get_figure("p1", "fig-777.webp")
    assert getattr(r, "status_code", 200) == 404, f"跨论文取到了：{r}"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="平台不支持 symlink")
def test_symlink逃出目录被拒(figlib, tmp_path):
    """realpath 之后才比目录 ⇒ 目录里指向外面的软链也拿不到。"""
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"TOPSECRET")
    link = figlib["figs"] / "fig-evil.png"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("这个环境不允许建 symlink")
    r = L.get_figure("p1", "fig-evil.png")
    assert getattr(r, "status_code", 200) in (400, 404), (
        f"symlink 逃出了目录：{r}")
    assert "TOPSECRET" not in getattr(r, "body", b"").decode("utf-8", "replace")


def test_被拒时不回显路径(figlib):
    """回显等于把探测接口变成目录浏览器。"""
    r = L.get_figure("p1", "../fig-001.webp")
    body = getattr(r, "body", b"").decode("utf-8", "replace")
    assert str(figlib["tmp"]) not in body, body


# ── 4. 超大图 ─────────────────────────────────────────────────────

def test_超大图不给内联但如实标出来(figlib, monkeypatch):
    monkeypatch.setattr(L, "FIGURE_MAX_BYTES", 4)
    d = _json(L.list_figures("p1"))
    for f in d["figures"]:
        assert f["oversized"] is True, f
        assert f["url"] is None, "超大图不该给 url —— 给了就会去请求然后被 413"
    assert d["served"] == 0 and d["max_bytes"] == 4, d
    r = L.get_figure("p1", "fig-001.webp")
    assert getattr(r, "status_code", 0) == 413, r
    body = _json(r)
    assert body.get("bytes") and body.get("path"), "超限时要说多大、多在哪，让用户能自己打开"


def test_超限时说得出用户下一步能做什么(figlib, monkeypatch):
    monkeypatch.setattr(L, "FIGURE_MAX_BYTES", 4)
    body = _json(L.get_figure("p1", "fig-001.webp"))
    assert body.get("path"), "没有给路径 ⇒ 用户没有任何办法看到这张图"


# ── 5. 路由顺序（payload 对、投递位置让它说了假话）───────────────

def test_插图路由声明在贪婪的详情路由之前():
    """⚠ `:path` 会把 `/api/papers/p1/figures` 整条吞成 paper_id。

    声明在后面 ⇒ 请求落到 detail 上返回「论文不存在」，
    而界面显示「这篇论文没有插图」—— 一句话说假话，
    而载荷和端点都没问题。与 fulltext 那次是同一个坑。

    ⚠⚠ 定位必须**按行首 `@app.` 锚定**：这个文件里有一处注释
       （就在这两条路由上方）用反引号引用了 `@app.get("/api/papers/{paper_id:path}")`
       来解释为什么要这么排。第一版用 `src.index(...)` 全串搜索，
       命中的是**那行注释**，于是判据红了而产品是对的。
       这是本轮第三次栽在"判据匹配到注释"上。
    """
    import re as _re

    src = (ROOT / "app/backend/library.py").read_text(encoding="utf-8")

    def pos(pattern):
        m = _re.search(pattern, src, _re.M)
        assert m, "没找到注册：" + pattern
        return m.start()

    fig_at = pos(r'^\s*@app\.get\("/api/papers/\{paper_id:path\}/figures"\)')
    detail_at = pos(r'^\s*@app\.get\("/api/papers/\{paper_id:path\}"\)')
    assert fig_at < detail_at, (
        "插图路由声明在贪婪详情路由之后 —— 请求会被整条吞进 paper_id")


# ── 6. 真库抽查（只读，不修改）────────────────────────────────────

# ⚠⚠⚴ 2026-10-18 重写。原版断言 `with_figs >= 0.9 * total`，⛔ **不可满足**。
#
# 原版的失败消息自己就写着过期证据：「实测是 826/837」。
# ⚖ 实测今天的真库（18,870 篇）按 source 拆开：
#     official_proceedings  15,207 篇   登记图 0     0.0%   ← 占 80.6%
#     arxiv                 3,657 篇   登记图 778  21.3%
#     manual / biorxiv          6 篇   登记图 0     0.0%
#
# ⚠⚠ **为什么 `official_proceedings` 一张图都没有 —— 不是坏了，是从未做过**：
#     `grep -ciE 'figure|image|img|fig-'` 在全部 6 个相关文件上命中 **0**：
#         db/arxiv_source.py · scripts/papers/backfill_proceedings.py
#         scripts/papers/backfill_abstracts.py · scripts/papers/doctor_papers.py
#         scripts/probes/probe_abstract_sources.py · scripts/papers/relevance_gate.py
#     ⇒ 那条导入路径上**根本没有图提取代码**。
#     登记图的 778 篇全部来自 DPR 导入（`db/dpr_source.py:594` 是唯一写入点）。
#
# ⇒ 「90% 的论文有图」是 **837 篇 DPR 语料**才成立的形状，
#   ⚖ 库长到 18,870 篇之后它既不成立、也**没有代码路径能让它成立**。
#   ⛔ 继续留着 = 一颗永远不会绿的定时炸弹，
#   而它每红一次都在说「导入侧变了」—— ⚖ **那个结论是假的**。
#
# ⚠ 顺带修掉原版的一个**潜伏缺口**：它只查 `meta_json` 里**有没有那个键**，
#   ⛔ 不查**那个目录还在不在**。而 `dpr_figures` 存的是**目录路径**，
#   且图在**仓库外**（daily-paper-reader 的 `docs/assets/figures/arxiv/<id>/`）
#   ⇒ 谁清了那个目录，守卫照样全绿，而界面静默地一张图都不显示。
#   ⚖ 2026-10-18 实测：778 个目录**全部存在且全部非空**（当场没丢），
#   ⚖ 但**没有任何东西在守这件事** —— 这就是本条要守的。
#
# ⚠ 同时把连接从 `mode=ro` 改成 `?immutable=1`：
#   ⚖ 实测真库 `journal_mode = wal`（immutable 会误报成 delete，所以用可写连接量的），
#   ⛔ 而 `mode=ro` 挡不住 WAL 建 `-shm`/`-wal` —— 证据就在库目录里：
#       papers.db.bak-20261001-shm (32 KB) / -wal (0 B)
#   ⚖ 一条自称「只读」的判据不该在真库旁边留下 sidecar。
#
# 🔴⚠⚠ **`immutable=1` 有一个静默的代价，本条下面显式把它挡掉了。**
#   ⚖ 它**读不到 `-wal` 里未 checkpoint 的数据** ⇒ 给的是**过期快照**，
#   且**不报任何错**。实测（`.runtime/probe_wal_fingerprint.py` B 段）：
#
#       数据还在 -wal 里时    immutable=1 -> 4    mode=ro -> 5    裸连接 -> 5
#
#   ⛔ 对本条的后果：读到的 `registered` 会**少一截** ⇒ 断言**变松**而不是变红
#   ⇒ 守卫会**静默地少查几个目录**。
#   ⚗⇒ 下面那条 `-wal` 非空检查不是防御性冗余，它是这条判据**能不能算数**的前提。
#   ⚖ 前提本身早就写在 `CLAUDE.md:8741`（「WAL 里没有未 checkpoint 的数据」），
#   ⚖ 但本文件当时**没抄那句**，于是它只是一句注释、没有任何东西在守。
def _wal_pending_bytes(db: Path) -> int:
    """`-wal` 侧车里有多少字节；没有未 checkpoint 的数据时返回 0。

    ⚖ 这个数字就是 `immutable=1` **读不到**的那部分体积 ——
    > 0 意味着「本轮用 immutable 读到的快照，最多会少掉侧车里那些行」。

    ⚗⚠ 它在真库上**永远走不到 > 0**（真库 `-wal` 常年 0 B），
    ⛔ 而 ⛔ **绝不去写真库来制造一个** —— 那正是本判据要防的事本身。
    ⚖ 所以它的牙齿**不在真库上证明**，改由下面那条合成库判据证明。
    """
    wal = db.with_name(db.name + "-wal")
    if not wal.exists():
        return 0
    return wal.stat().st_size


def test_wal里有未落盘数据时_immutable读不到(tmp_path):
    """**反向臂**：`immutable=1` 读不到侧车里的提交 —— 那正是上面 skip 的理由。

    ⚗ 少了它，上面那个「`-wal` 非空就 skip」的分支就是一个**永远走不到**的分支，
    ⚖ 也就是本项目第 N 次「恒绿不是绿，是量不到东西」。

    ⛔ 绝不对真库做这个实验（那正是要防的事），用 `tmp_path` 造同机制的小库。
    """
    db = tmp_path / "imm.db"
    c = sqlite3.connect(str(db))
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    c.executemany("INSERT INTO t (id) VALUES (?)", [(i,) for i in range(3)])
    c.commit()
    c.close()

    assert _wal_pending_bytes(db) == 0, "前置条件：此刻没有未落盘的数据"

    w = sqlite3.connect(str(db))
    w.execute("INSERT INTO t (id) VALUES (?)", (999,))
    w.commit()

    assert _wal_pending_bytes(db) > 0, (
        "🔴 `_wal_pending_bytes` **没有牙齿**：提交还在侧车里，它却报 0 ⇒ "
        "上面那条 skip 永远不会触发，过期读会一直静默发生")

    def _count(uri: str) -> int:
        conn = sqlite3.connect(uri, uri=True)
        try:
            return conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        finally:
            conn.close()

    real = _count("file:%s?mode=ro" % db)
    stale = _count("file:%s?immutable=1" % db)
    assert stale < real, (
        "前置条件失效：immutable 读到 %d = 真实行数 %d ⇒ "
        "本台架没复现过期读，⛔ 别拿它当证据" % (stale, real))
    w.close()


@pytest.mark.real_library
def test_真库登记了图的论文目录都还在():
    """每个登记了图字段的论文，它指向的目录必须**存在且非空**。

    ⚖ 这才是图这件事唯一真实的风险面：`meta_json` 在仓库里，
    ⚖ 而**图在仓库外** —— 两者会悄悄分家，仓库这一侧什么都不会变。
    ⚖ 后端 `_figures_of` 遇到 `os.path.isdir()` 为假就静默返回空列表
    （`app/backend/library.py:2351`）⇒ 界面显示「这篇没有图」，
    ⚖ 而真相是「图被删了」。⚗ **没有任何一层会说这件事。**
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.exists():
        pytest.skip("真库不在")
    pending = _wal_pending_bytes(db)
    if pending:
        # ⛔ 不是 skip 了当没事发生 —— 必须点名「这一轮**没量到什么**」。
        # ⚖ 此时 `immutable=1` 读到的是过期快照，守卫会**静默少查几个目录**。
        # ⚗ 等真库 checkpoint 完（应用退出或 `-wal` 归零）再跑，本条就恢复算数。
        pytest.skip(
            "真库 `-wal` 非空（%d B）：`immutable=1` 读不到未 checkpoint 的数据，"
            "本轮读到的是**过期快照** ⇒ 少查了多少个图目录**无从得知**。"
            "等 checkpoint 后重跑。" % pending)
    conn = sqlite3.connect(f"file:{db}?immutable=1", uri=True)
    try:
        registered = []
        for pid, mj in conn.execute("SELECT id, meta_json FROM papers"):
            if not mj:
                continue
            try:
                m = json.loads(mj)
            except (ValueError, TypeError):
                continue
            if not isinstance(m, dict):
                continue
            ptr = m.get("dpr_figures") or m.get("figures_json")
            if ptr:
                registered.append((pid, ptr))

        # ⛔ 刻意**不写**「登记数 ≥ 某个下界」：
        #   `meta_json` 不会被重写 ⇒ 这个数只会被**手动删减**降下来，
        #   ⛔ 而手动删减必然同时删掉目录 ⇒ 下面那条已经抓得住。
        #   ⚖ 加一个只会在「有人手删数据」时才红的阈值 = 一颗恒绿装饰品。
        assert registered, (
            "真库一篇图都没登记 —— ⚠ 先确认是导入侧停摆，还是仅仅换了字段名")

        gone = [(pid, d) for pid, d in registered
                if not (os.path.isdir(d) and os.listdir(d))]
        assert not gone, (
            f"{len(gone)}/{len(registered)} 篇登记了图但目录已消失或为空，"
            f"例如 {gone[:3]} ⇒ 仓库外的图目录被清了，"
            f"⚖ 而 meta_json 还指着它 ⇒ 界面会静默显示「没有图」")
    finally:
        conn.close()
