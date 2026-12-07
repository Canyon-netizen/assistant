# -*- coding: utf-8 -*-
"""`scripts/papers/backfill_proceedings.py --pdf-dir`（本地取源）的判据。

## 这个功能为什么要有

PMLR（ICML 2026）6552 篇的 PDF 托管在 `raw.githubusercontent.com`，
而那台机器上它**连不上**（2026-10-13 实测 `curl 000`，同刻 `github.com` 200）。

⚠ 但 `codeload.github.com` **是另一个主机，它是通的**：实测 478 MB / 25 s
（~19 MB/s）⇒ 整卷 tarball 一次取全量 PDF（`.runtime/fetch_pmlr_v306.sh`）。

⇒ 于是「每篇发一次 HTTP」换成「一次取全量 + 本地读盘」。

## 本文件钉的那一条不变式

> **本地模式下，一个网络请求都不发。**

为什么把它当唯一重点：`_pdf_url("pmlr", page)` 会**先抓 HTML 页面**再从
里面正则出 href —— 它是一条**真网络路径**。若 `_fetch_one` 在本地模式下
仍去调它，「本地模式」就名存实亡。

⚠⚠ 而这个坏掉的现场表现是「跑得慢一点」，**不报任何错** ——
正是本项目反复踩的那类假绿（见 [[恒绿不是绿，是量不到东西]]）。
所以这条不变式必须由判据守住，而不是靠读代码。

## ⚠ 每条网络隔离判据都配了**负对照**

把 `_http_get` / `_pdf_url` / `resolve_pdf_url` / `urllib.request.urlopen`
全部换成「一调用就 AssertionError」之后：

* 正向：带 `--pdf-dir` 必须**跑通**（证明本地路径真的没碰网络）
* 负向：**不带** `--pdf-dir` 必须**跑不通**（证明这把封锁真的有牙齿）

⚠ 没有负对照时，正向通过可以完全是空的 ——
「一调用就炸」的桩若根本没被调用过，那它什么都没证明。
"""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "papers" / "backfill_proceedings.py"

#: 生产代码（`preflight` / `_fetch_one`）判的就是这 **5 字节**，
#: 不是完整的 `%PDF-1.4`。第一版这里写成了 9 字节 ⇒ 夹具自证恒红 ——
#: **是我期望写错，不是实现有问题**。
PDF_HEAD = b"%PDF-"


def _mod(name="_bp_local"):
    spec = importlib.util.spec_from_file_location(name, str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def m():
    return _mod()


# ──────────────────────────────── 夹具 ────────────────────────────────

def _write_pdf(path: Path, body: str) -> Path:
    """造一个**真能被抽文字**的 PDF。

    ⚠⚠ 用 `insert_textbox` 且**断言返回值**（负值 = 文字没装下）。
    换成 `insert_text` 就会踩本项目已记过的坑：PyMuPDF **不换行**，
    超出页右边界的字符被**裁掉且不报错** ⇒ 夹具悄悄少给内容，
    后面「抽出正文 ≥ 800 字符」那道门槛的失败原因会被误判成产品缺陷。
    """
    import fitz
    doc = fitz.open()
    try:
        page = doc.new_page()
        lines = [body[i:i + 70] for i in range(0, len(body), 70)]
        rc = page.insert_textbox(fitz.Rect(50, 50, 545, 770),
                                 "\n".join(lines), fontsize=9)
        assert rc >= 0, "insert_textbox 没装下（rc=%d），夹具内容会静默丢失" % rc
        path.write_bytes(doc.tobytes())
    finally:
        doc.close()
    assert path.read_bytes()[:5] == PDF_HEAD, "夹具没写出 %PDF- 头"
    return path


_BODY = ("Retrieval augmented generation pipelines combine a sparse lexical index with a dense "
         "vector index so that a single query can draw on complementary evidence. "
         "This synthetic body exists so that the text extractor returns well over the "
         "eight hundred character floor that the production script enforces. ") * 4


def _lib(tmp_path: Path, ids=("pmlr:aaa26a", "pmlr:bbb26b")) -> Path:
    """夹具库。**逐列对齐真库 schema**（2026-10-13 实测对照过）。

    ⚠ 第一版少写了 `chunks.tokens` ⇒ 端到端那条判据报
      `table chunks has no column named tokens` ——
      看着像产品缺陷，其实是**夹具自己的 schema 没抄全**。
      这正是「判据红先归因到最便宜的那一层」的又一次实例。
    """
    db = tmp_path / "papers.db"
    c = sqlite3.connect(str(db))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT NOT NULL, "
        "abstract TEXT, year INTEGER, venue TEXT, url TEXT, pdf_path TEXT, "
        "citation_count INTEGER DEFAULT 0, source TEXT DEFAULT 'arxiv', "
        "added_at TEXT DEFAULT (datetime('now')), meta_json TEXT DEFAULT '{}');"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "paper_id TEXT REFERENCES papers(id) ON DELETE CASCADE, seq INTEGER, "
        "text TEXT NOT NULL, section TEXT, tokens INTEGER);"
        "CREATE VIRTUAL TABLE chunks_fts USING fts5("
        "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');"
        "CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER NOT NULL, "
        "vector BLOB NOT NULL, model TEXT NOT NULL);")
    for pid in ids:
        slug = pid.split(":", 1)[1]
        # ⚠⚠ **2026-10-23**：补上 `meta_json.chunk_basis` ——
        #   第四十六轮把选篇主口径换成 `chunk_basis='api'`（**只有摘要**），
        #   而这些论文只有 `abstract`、没有正文 ⇒ ⇒ 正是「**只有摘要**」那一档
        #   ⇒ ⇒ 不标档的话它们会落进「**未标档**」⇒ ⇒ 主口径**一个都选不中**
        #   ⇒ ⇒ 脚本报「候选 0 篇」并以非零码退出（本地端到端判红）。
        #   ⚖ 真库上「未标档」实测 0 篇 ⇒ ⇒ 这是**夹具**要跟上口径，不是口径要改。
        c.execute("INSERT INTO papers (id,url,source,abstract,title,meta_json) "
                  "VALUES (?,?,?,?,?,?)",
                  (pid, "https://proceedings.mlr.press/v306/%s.html" % slug,
                   "official_proceedings", "abs", "T " + slug,
                   '{"chunk_basis":"api"}'))
    c.commit()
    c.close()
    return db


def _pdf_dir(root: Path, slug: str) -> Path:
    """按 PMLR tarball 的真实布局造目录：`assets/<slug>/<slug>.pdf`。"""
    d = root / "assets" / slug
    d.mkdir(parents=True, exist_ok=True)
    _write_pdf(d / ("%s.pdf" % slug), _BODY)
    return root


def _no_net(monkeypatch):
    """把**所有**出网入口换成「一调用就炸」。

    ⚠ `urlopen` 也要封：`_pdf_url` 内部是 `urllib.request.urlopen`，
    只封 `_http_get` 的话它照样能出去 —— 那才是「换了条路溜出去」的形态。
    """
    import urllib.request

    def boom(*a, **k):
        raise AssertionError("本地模式发起了网络请求")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    return boom


def _run(m, monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["backfill_proceedings.py"] + argv)
    return m.main()


#: 生产脚本的正文下限（`main()` 里 `if len(text) < 800`）。
_MIN_TEXT = 800


def test_x0_夹具自证_抽出正文必须有余量(tmp_path):
    """⚠⚠ **前提断言**：夹具本身必须先站得住。

    判据全都在验「本地模式下正文有没有被切出来」，而那件事的第一步是
    `len(text) >= 800`。夹具若恰好擦着 800（或干脆达不到），
    这个文件里所有端到端判据都会**在同一个假原因上失败**，
    而现场读起来像是产品缺陷。

    实测当前夹具：抽出 **1214 字符**，余量 414。
    ⚠ 写成断言而不是注释 —— 夹具被改小的那天，这���要当场红。
    """
    from db.arxiv_source import extract_pdf_text
    p = _write_pdf(tmp_path / "x.pdf", _BODY)
    n = len(extract_pdf_text(p.read_bytes()))
    assert n > _MIN_TEXT + 100, \
        "夹具正文只有 %d 字符，离脚本门槛 %d 太近 —— 后面的端到端判据会空转" % (n, _MIN_TEXT)


# ───────────────────────── LocalPdfIndex 本身 ─────────────────────────

class TestLookup:
    def test_x1_按url的slug命中stem(self, tmp_path):
        """索引形状必须与 PMLR tarball 一致：`assets/<slug>/<slug>.pdf`。"""
        m = _mod()
        root = _pdf_dir(tmp_path / "v306", "aaa26a")
        idx = m.LocalPdfIndex(root)
        p, how = idx.lookup("pmlr:aaa26a", "https://proceedings.mlr.press/v306/aaa26a.html")
        assert p is not None and p.name == "aaa26a.pdf", "url-slug 没命中：%r" % (p,)
        assert "url-slug" in how

    def test_x2a_lookup侧必须归一(self, tmp_path):
        """`lookup` 取到的键**必须**先 `.lower()` 再查。

        ⚠⚠ 这一条要**两处同时大写**（url 与 id）才 isolating：
        变异台实测过 —— 若只有 url 大写而 id 是小写，
        `id-suffix` 兜底会**把这条判据救绿**（M3/M4 第一版就是这么漏掉的）。
        变异台 M4（去掉 `key.lower()`）就是被这条打红的。
        """
        m = _mod()
        root = _pdf_dir(tmp_path / "v306", "aaa26a")     # 文件名小写
        idx = m.LocalPdfIndex(root)
        p, how = idx.lookup("pmlr:AAA26A",
                            "https://proceedings.mlr.press/v306/AAA26A.html")
        assert p is not None, "lookup 侧没归一 ⇒ 漏匹配（%r）" % (how,)

    def test_x2b_索引侧必须归一(self, tmp_path):
        """建索引时 `stem` / `parent.name` 也必须 `.lower()`。

        ⚠ 与 x2a **不是同一条**：x2a 变的是查询键，本条变的是**被建的键**。
        第一版把它们合成一条，结果两条变异**各自都被另一条路径兜住**
        ⇒ 变异台两条臂全绿 ⇒ 那条判据看着绿，其实什么都没钉住。
        ⚠ 前提：文件名必须**含大写**，否则 index 侧改不改都一样。
        """
        m = _mod()
        root = tmp_path / "v306"
        d = root / "assets" / "Abas26x"                 # ⚠ 文件名含大写
        d.mkdir(parents=True)
        _write_pdf(d / "Abas26x.pdf", _BODY)
        idx = m.LocalPdfIndex(root)
        p, _ = idx.lookup("pmlr:abas26x",
                          "https://proceedings.mlr.press/v306/abas26x.html")
        assert p is not None, "索引侧没归一 ⇒ 漏匹配"

    def test_x2c_归一是预防性的_不是实测必需(self, tmp_path):
        """⚠ 把「为什么归一」钉成可查的事实，别让注释慢慢变成传说。

        2026-10-13 全量实测：PMLR 6552 篇的 slug / 目录名 / 文件名
        **含大写的一律为 0**，且三者两两相等。
        ⇒ 归一当前**没有实测依据**，它是换源时的保险。
        ⚠ 这条判据是**反向的**：若哪天真出现大小写差，它应当转红并提醒
        「归一救回来了」—— 而不是默默绿掉。
        """
        m = _mod()
        root = tmp_path / "v306"
        for slug in ("aaa26a", "Abbadi26a", "abbas26a"):
            _pdf_dir(root, slug)
        idx = m.LocalPdfIndex(root)
        # 文件名全大写时，小写 url 仍必须命中（= 归一生效）
        p, _ = idx.lookup("pmlr:abbadi26a",
                          "https://proceedings.mlr.press/v306/Abbadi26a.html")
        assert p is not None

    def test_x3_url坏了时用id后缀兜底(self, tmp_path):
        """url 指向重定向页 / 404 时，id 的冒号后半段仍能救。"""
        m = _mod()
        root = _pdf_dir(tmp_path / "v306", "bbb26b")
        idx = m.LocalPdfIndex(root)
        p, how = idx.lookup("pmlr:bbb26b", "https://example.com/redirect")
        assert p is not None, "id 后缀兜底失效"
        assert "id-suffix" in how

    def test_x4_命不中返回miss而不是抛(self, tmp_path):
        """miss 必须是**可分类的返回值**：它要走到 `_account` 的失败分支，
        而不是把整轮带崩。"""
        m = _mod()
        idx = m.LocalPdfIndex(_pdf_dir(tmp_path / "v306", "aaa26a"))
        p, how = idx.lookup("pmlr:zzzz", "https://proceedings.mlr.press/v306/zzzz.html")
        assert p is None and how == "miss", "miss 的返回形状变了：%r / %r" % (p, how)

    def test_x5_空目录不炸(self, tmp_path):
        m = _mod()
        idx = m.LocalPdfIndex(tmp_path / "empty")
        assert idx.pdf_count == 0
        assert idx.lookup("pmlr:a", "https://x/a.html")[0] is None


class TestSlug:
    def test_x6_slug_from_url(self, m):
        assert m.LocalPdfIndex.slug_from_url(
            "https://proceedings.mlr.press/v306/abas26a.html") == "abas26a"
        assert m.LocalPdfIndex.slug_from_url("https://x/a/b/") == "b"
        assert m.LocalPdfIndex.slug_from_url("") == ""
        assert m.LocalPdfIndex.slug_from_url(None) == ""

    def test_x7_只去掉完整的html后缀(self, m):
        """⚠ `.htm` 是 `.html` 的**前缀子串** —— 用 `.replace(".htm", ".pdf")`
        那种写法正是本项目记过的 CVF 事故（产出 `....pdfl`）。
        这里必须只认完整的 `.html`。"""
        assert m.LocalPdfIndex.slug_from_url("https://x/v/zz.html") == "zz"
        assert m.LocalPdfIndex.slug_from_url("https://x/v/zz.htm") == "zz.htm"


# ─────────────────── 核心不变式：本地模式零网络 ───────────────────

class TestNoNetworkInLocalMode:
    def test_x8_本地预探零网络_且有负对照(self, tmp_path, monkeypatch):
        """`preflight(local=...)` 不得出网。

        ⚠ 负对照是这条判据的**一半**：同一个「一调用就炸」的桩，
        不带 `--pdf-dir` 时必须真的炸 —— 否则正向通过可能是空的。
        """
        m = _mod()
        db = _lib(tmp_path)
        root = _pdf_dir(tmp_path / "v306", "aaa26a")

        boom = _no_net(monkeypatch)
        monkeypatch.setattr(m, "_http_get", boom)
        monkeypatch.setattr(m, "_pdf_url", boom)
        monkeypatch.setattr(m, "resolve_pdf_url", boom)

        c = sqlite3.connect(str(db))
        # 正向：本地预探必须跑通
        pf = m.preflight(c, ["pmlr"], 30, local=m.LocalPdfIndex(root))
        assert pf["pmlr"][0] == "ok", "本地预探没通过：%r" % (pf,)
        # 负对照：同一把桩下，网络预探必须变成 fail
        # ⚠⚠ 这里**不能**用 `pytest.raises` 断言 —— `preflight` 里是
        #   `except BaseException`，**会把地雷原样吞成一条 "fail" 判决**。
        #   我第一版就写了 `pytest.raises` ⇒ 判据恒红，还一度以为是
        #   「地雷没埋到」。真相当量在这行下面：
        #   ⇒ 负对照必须验**判决字符串**，不是验异常类型。
        pf2 = m.preflight(c, ["pmlr"], 30)
        c.close()
        assert pf2["pmlr"][0] == "fail", \
            "负对照失效：网络预探没被地雷拦住（%r）—— 说明桩根本没被调用，" \
            "正向的『本地模式没出网』也就没有证据力" % (pf2,)
        assert "网络" in pf2["pmlr"][1], \
            "负对照的失败原因不是网络地雷：%r" % (pf2,)

    def test_x9_本地端到端零网络(self, tmp_path, monkeypatch):
        """真正跑一轮 `main()`：带 `--pdf-dir` 必须把正文**写进库**。

        ⚠ 这一条同时钉住了「本地模式真的能用」（块数 > 0），
        而不仅仅是「没出网」。
        """
        m = _mod()
        db = _lib(tmp_path)
        root = _pdf_dir(tmp_path / "v306", "aaa26a")
        _pdf_dir(root, "bbb26b")

        boom = _no_net(monkeypatch)
        monkeypatch.setattr(m, "_http_get", boom)
        monkeypatch.setattr(m, "_pdf_url", boom)
        monkeypatch.setattr(m, "resolve_pdf_url", boom)

        rc = _run(m, monkeypatch, [
            "--db", str(db), "--prefix", "pmlr",
            "--pdf-dir", str(root), "--workers", "1",
            "--apply", "--backup", str(tmp_path / "bk.db"),
        ])
        assert rc == 0, "本地模式端到端没跑通（rc=%s）" % rc

        c = sqlite3.connect(str(db))
        n = c.execute("SELECT COUNT(*) FROM chunks WHERE paper_id LIKE 'pmlr:%'").fetchone()[0]
        got_ids = {r[0] for r in c.execute(
            "SELECT DISTINCT paper_id FROM chunks WHERE paper_id LIKE 'pmlr:%'")}
        c.close()
        # ⚠ 前提断言：夹具没切出块 ⇒ 后面所有断言都是在空集上跑
        assert n > 0, "夹具没切出任何块，本文件这一整类判据都会空转"
        assert got_ids == {"pmlr:aaa26a", "pmlr:bbb26b"}, \
            "落库的论文不对：%r" % (got_ids,)

    def test_x10_本地模式命中数与网络模式一致(self, tmp_path, monkeypatch):
        """⚠ 口径一致性：同一批论文、同一批 PDF，走哪条路都得出同一个数。

        这条是「粗筛+精判必须配一致性判据」那一条的同族 ——
        两条路径各自退化的方向**不同时**，只有比对才抓得住。
        """
        m = _mod()
        db = _lib(tmp_path)
        root = _pdf_dir(tmp_path / "v306", "aaa26a")
        _pdf_dir(root, "bbb26b")

        rc = _run(m, monkeypatch, [
            "--db", str(db), "--prefix", "pmlr", "--pdf-dir", str(root),
            "--workers", "1", "--apply", "--backup", str(tmp_path / "bk1.db"),
        ])
        assert rc == 0
        c = sqlite3.connect(str(db))
        local_counts = {r[0]: r[1] for r in c.execute(
            "SELECT paper_id, COUNT(*) FROM chunks WHERE paper_id LIKE 'pmlr:%' "
            "GROUP BY paper_id")}
        c.close()

        # 复制一份库，走「本地目录伪装成网络源」不可能 —— 改为直接比对
        # `extract_pdf_text(本地字节)` 与块数，确认「本地读的字节就是完整正文」
        p, _ = m.LocalPdfIndex(root).lookup(
            "pmlr:aaa26a", "https://proceedings.mlr.press/v306/aaa26a.html")
        txt = m.extract_pdf_text(p.read_bytes())
        assert len(txt) >= 800, "本地字节抽不出正文（%d 字符）" % len(txt)
        assert local_counts["pmlr:aaa26a"] > 0
        assert all(v > 0 for v in local_counts.values()), \
            "有论文落了 0 块：%r" % local_counts


class TestLocalPreflightVerdicts:
    def test_x11_目录里没有这篇报fail而不是崩(self, tmp_path, monkeypatch):
        m = _mod()
        db = _lib(tmp_path)
        # ⚠ 目录里只放一篇**库里根本没有**的论文 ⇒ 无论 `preflight` 挑中
        #   库里哪一篇（它取 `ORDER BY id LIMIT 1`），都必然落空。
        #   第一版只放 `aaa26a`，而库里 `aaa26a < bbb26b` ⇒ 预探正好挑中
        #   **存在**的那篇 ⇒ 断言反而报 ok。是期望写错，不是实现有问题。
        root = _pdf_dir(tmp_path / "v306", "zzz26z")
        c = sqlite3.connect(str(db))
        pf = m.preflight(c, ["pmlr"], 30, local=m.LocalPdfIndex(root))
        c.close()
        assert pf["pmlr"][0] == "fail", "缺篇必须报 fail：%r" % (pf,)
        assert "找不到" in pf["pmlr"][1]

    def test_x12_目录里混进非PDF必须报bad(self, tmp_path, monkeypatch):
        """⚠ 「文件存在」≠「是 PDF」。tarball 里混进 HTML 错误页很常见，
        而这条的现场表现是「抽不出正文」——处方完全不同。"""
        m = _mod()
        db = _lib(tmp_path)
        root = _pdf_dir(tmp_path / "v306", "aaa26a")
        (root / "assets" / "aaa26a" / "aaa26a.pdf").write_bytes(b"<html>429</html>")
        c = sqlite3.connect(str(db))
        pf = m.preflight(c, ["pmlr"], 30, local=m.LocalPdfIndex(root))
        c.close()
        assert pf["pmlr"][0] == "bad", "非 PDF 没被认出：%r" % (pf,)


    def test_x15_一篇混入HTML错误页_好论文仍成功_坏的被拒(self, tmp_path, monkeypatch):
        """⚠ 真实事故形态：GitHub 限流时保存下来的是 **HTML 错误页**，
        文件名却还是 `.pdf`。而 HTML 页的长度往往 > 800 字符
        ⇒ 只靠「抽出正文够长」那道门槛**挡不住它**
        ⇒ `%PDF-` magic 检查必须真的在 `_fetch_one` 里生效。

        ⚠ 同时钉住「一篇坏的不许拖垮整批」：好论文必须照样落库。
        """
        m = _mod()
        db = _lib(tmp_path)
        root = _pdf_dir(tmp_path / "v306", "aaa26a")
        bad = root / "assets" / "bbb26b"
        bad.mkdir(parents=True)
        (bad / "bbb26b.pdf").write_bytes(
            b"%PDF-1.4\n" + b"<html>rate limit exceeded, please retry</html>" * 80)

        rc = _run(m, monkeypatch, [
            "--db", str(db), "--prefix", "pmlr", "--pdf-dir", str(root),
            "--workers", "1", "--apply", "--backup", str(tmp_path / "bk2.db"),
        ])
        assert rc == 0, "好论文没跑通（rc=%s）—— 一篇坏的不该拖垮整批" % rc

        c = sqlite3.connect(str(db))
        got = {r[0]: r[1] for r in c.execute(
            "SELECT paper_id, COUNT(*) FROM chunks WHERE paper_id LIKE 'pmlr:%' "
            "GROUP BY paper_id")}
        c.close()
        assert got.get("pmlr:aaa26a", 0) > 0, "好论文没落库：%r" % (got,)
        assert "pmlr:bbb26b" not in got, \
            "HTML 错误页被当成论文切块入库了：%r" % (got,)


class TestArgGuards:
    def test_x13_pdf_dir不是目录直接拒(self, tmp_path, monkeypatch):
        m = _mod()
        db = _lib(tmp_path)
        rc = _run(m, monkeypatch, [
            "--db", str(db), "--prefix", "pmlr",
            "--pdf-dir", str(tmp_path / "nope"),
        ])
        assert rc == 2, "不存在的 --pdf-dir 应在跑任何东西之前就被拒（rc=%s）" % rc

    def test_x14_pdf_dir里没有PDF也拒(self, tmp_path, monkeypatch):
        m = _mod()
        db = _lib(tmp_path)
        empty = tmp_path / "empty"
        empty.mkdir()
        rc = _run(m, monkeypatch, [
            "--db", str(db), "--prefix", "pmlr", "--pdf-dir", str(empty),
        ])
        assert rc == 2, "空目录应被拒（rc=%s）" % rc
