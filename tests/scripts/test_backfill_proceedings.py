# -*- coding: utf-8 -*-
"""`scripts/papers/backfill_proceedings.py` 的判据。

## 为什么这个工具要判据

它会**批量下载 PDF 并改写库**（每篇 60–170 块）。三件���必须钉死：

1. **只补该补的** —— 已有正文的绝不能被重新切块（那等于白下载一遍）。
2. **写库必须先备份**，且拒绝覆盖已存在的备份。
3. **失败必须分类** —— 「主机不可达」与「这篇没有 PDF」对应完全不同的处方，
   混成一句「失败 N 篇」等于没报。

## 判据不覆盖的

**不**联网。`_pdf_url` / `preflight` 的真网络行为靠 2026-10-07 的实测记录
（本文件 docstring 里有表），判据只验**决策逻辑**与**边界**。
网络行为不是稳定断言，硬写进判据只会得到一条经常红的假保障。
"""
from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "papers" / "backfill_proceedings.py"


def _mod():
    spec = importlib.util.spec_from_file_location("_bp", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_bp"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def m():
    return _mod()


@pytest.fixture()
def lib(tmp_path):
    db = tmp_path / "papers.db"
    c = sqlite3.connect(str(db))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, url TEXT, source TEXT, "
        "meta_json TEXT DEFAULT '{}');"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT);"
        "CREATE TABLE chunks_fts (text TEXT, chunk_id INTEGER, paper_id TEXT);"
        "CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER, "
        "vector BLOB, model TEXT);")
    # 三篇待补（0 块）、两篇已有正文（5 块）、一篇没 url
    #
    # ⚠⚠ **2026-10-23**：`papers` 表**补上 `meta_json` 列** ——
    #   `db/schema.sql:16` 有这一列（`meta_json TEXT DEFAULT '{}'`），
    #   而**第四十六轮**把选篇主口径换成了 `chunk_basis='api'`（**只有摘要**）
    #   ⇒ ⇒ SQL 里出现了 `p.meta_json` ⇒ ⇒ 本夹具**停在旧 schema**
    #   ⇒ ⇒ 报 `no such column: p.meta_json` ⇒ ⇒ 判据集体判红。
    #   ⚖ **那不是判据错，是夹具没跟上 schema** ⇒ ⇒ 这里补齐，不动判据的断言。
    #
    #   并且每篇**按新口径**标上证据档（`meta_json.chunk_basis`）：
    #   · 待补的三篇 = **只有摘要** ⇒ `'api'` ⇒ 主口径**要选中**它们
    #   · 已有正文的两篇 = `'fulltext'` ⇒ 主口径**不许**选中它们
    #   ⇒ ⇒ R1–R4 钉的那四个机制**在新口径下继续成立**
    #   （且比老口径更强：老口径靠「块数 < 2」这个代理指标筛，
    #     新口径直接按**证据档**筛 ⇒ 「有 2 个摘要卡但只有摘要」的那种不再被漏）。
    def _ins(pid, url, basis):
        c.execute("INSERT INTO papers (id,url,source,meta_json) VALUES (?,?,?,?)",
                  (pid, url, "official_proceedings",
                   '{"chunk_basis":"%s"}' % basis))

    for pid in ("acl:a", "acl:b", "acl:c"):
        _ins(pid, "https://aclanthology.org/x/", "api")
    for pid in ("acl:done1", "acl:done2"):
        _ins(pid, "https://aclanthology.org/y/", "fulltext")
        for i in range(5):
            c.execute("INSERT INTO chunks (paper_id,text) VALUES (?,?)",
                      (pid, "t%d" % i))
    _ins("acl:nourl", None, "api")
    c.commit()
    c.close()
    return str(db)


class _A:
    """最小 argparse 替身。"""

    def __init__(self, apply=False, backup=""):
        self.apply = apply
        self.backup = backup


def _cands(m, lib, prefixes, min_chunks=0, limit=0):
    """⚠ 直接调**生产的** `select_candidates`。

    初版这个 helper 在测试里**复刻**了一遍同样的 SQL —— 于是
    「LIKE 拼错」「limit 提前生效」「不跳过已有正文」「不滤空 url」
    这四个变异，判据完全看不见（变异台架 B1–B4 全部打不红）。
    ⇒ 生产逻辑与被测对象必须是同一份。

    ⚠⚠ **2026-10-23**：`min_chunks` 默认从 2 改成 **0**。

    ⚖ 为什么：**第四十六轮**把主口径换成了 `chunk_basis='api'`，
    `min_chunks` 随之**降级成附加过滤**，而它的**语义也反了过来**：
    · 老口径：`min_chunks=2` ⇒ 「**块数 < 2** 的才算候选」（块数少 = 该补）
    · 新代码：`if min_chunks:` ⇒ 「**块数 >= 2** 的才留」（块数多 = 才留）
    ⇒ ⇒ 老默认值 2 在新语义下**方向相反** ⇒ ⇒ 待补的 0 块论文会被**滤掉**
    ⇒ ⇒ 于是 `min_chunks=0`（= 不限）才是新口径下的等价调用。

    ⛔ 但**语义反转本身是个没拍板的问题**（同一个 CLI 参数在升级前后
    意思相反 ⇒ ⇒ 沿用旧命令行的用户行为会静默翻转）⇒ ⇒ 那是债，
    本文件**只把默认值对齐到新口径**，不许在这里替它定案。
    """
    conn = sqlite3.connect(lib)
    try:
        return m.select_candidates(conn, prefixes, min_chunks, limit)
    finally:
        conn.close()


# ─────────── 候选筛选 ───────────

def test_R1_多个前缀必须逐个LIKE(m, lib):
    """⚠ 拼成 `"acl,pmlr:%"` 会一条都匹配不上（初版真犯过，
    输出「候选 0 篇」且 dry-run 看起来一切正常）。"""
    got = _cands(m, lib, ["acl", "pmlr"])
    assert "acl:a" in got, got


def test_R2_已有正文的必须跳过(m, lib):
    """重新切块 = 白下载一遍，而且会丢原来的 seq。"""
    got = _cands(m, lib, ["acl"])
    assert "acl:done1" not in got and "acl:done2" not in got, got
    assert sorted(got) == ["acl:a", "acl:b", "acl:c"], got


def test_R3_没有url的必须跳过(m, lib):
    got = _cands(m, lib, ["acl"])
    assert "acl:nourl" not in got, got


def test_R4_limit在筛完之后生效(m, lib):
    assert _cands(m, lib, ["acl"], limit=2) == ["acl:a", "acl:b"]


# ─────────── 写库闸门 ───────────

def test_R5_apply不带backup必须拒绝(lib):
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), "--db", lib,
                        "--prefix", "acl", "--apply"],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 3, r.stdout + r.stderr
    assert "backup" in (r.stdout + r.stderr), r.stdout + r.stderr


def test_R6_备份已存在必须拒绝(m, tmp_path):
    """⚠ 真调生产的 `check_backup_args` —— 走 subprocess 会先撞上
    「库不存在」而测不到这一道。"""
    bk = tmp_path / "b.db"
    bk.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        m.check_backup_args(_A(apply=True, backup=str(bk)))
    assert int(e.value.code) == 3, e.value.code
    assert bk.read_text(encoding="utf-8") == "x", "覆盖了已有备份"


def test_R6b_dry_run不要求备份(m):
    """dry-run 不该被备份闸门拦下（⚠ `Path("")` 的 str 是 `"."`，别断言空串）。"""
    from pathlib import Path as _P
    assert isinstance(m.check_backup_args(_A(apply=False, backup="")), _P)


def test_R7_默认dry_run不改库(lib):
    before = Path(lib).stat().st_mtime_ns
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), "--db", lib,
                        "--prefix", "acl", "--no-preflight"],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "dry-run" in r.stdout, r.stdout
    assert Path(lib).stat().st_mtime_ns == before, "dry-run 竟然写了库"


def test_R8_未知前缀必须报错(lib):
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), "--db", lib,
                        "--prefix", "nope"],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 2, r.stdout + r.stderr


# ─────────── PDF url 与失败分类 ───────────

def test_R9_acl的pdf规则(m):
    assert m._pdf_url("acl", "https://aclanthology.org/2026.acl-long.1/") \
        == "https://aclanthology.org/2026.acl-long.1.pdf"


def test_R10_失败必须分类而不是一句话(m):
    """⚠ 四种原因对应四种处方，混起来就等于没报。"""
    c = m._classify
    assert "不可达" in c(ConnectionResetError(54, "Connection reset by peer"))
    assert "不可达" in c(urllib.error.URLError("timed out"))
    assert "不存在" in c(urllib.error.HTTPError("u", 404, "Not Found", {}, None))
    assert "限流" in c(urllib.error.HTTPError("u", 429, "Too Many", {}, None))
    assert "ValueError" in c(ValueError("下到的不是 PDF（123 字节）"))


def test_R11_pmlr必须走页面取href而不是猜路径(m):
    """⚠ PMLR 的路径规律不稳：`v306/x.pdf` 与 `v306/x/x.pdf` 实测都 404。"""
    assert m.SOURCES["pmlr"][1] is None, "PMLR 不该用固定 URL 生成器"


def test_R12_三个源都要登记(m):
    assert set(m.SOURCES) == {"acl", "pmlr", "cvf"}, m.SOURCES