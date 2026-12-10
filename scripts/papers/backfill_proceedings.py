#!/usr/bin/env python3
"""scripts/papers/backfill_proceedings.py —— 给**会议官方论文**补正文（默认 dry-run）

    python3 scripts/papers/backfill_proceedings.py --prefix acl --limit 5
    python3 scripts/papers/backfill_proceedings.py --prefix acl --limit 200 \
        --apply --backup .runtime/_mutbak/papers.db.bak-acl

## 为什么需要它（2026-10-07 真库实测）

库里 18142 篇论文里，**15207 篇（84%）是 `official_proceedings`**，
而它们的正文覆盖率是 **0.0%**（6/15207）。分前缀看：

| 前缀 | 篇数 | 全文源 | 本机实测 |
|---|---:|---|---|
| `acl`    | 4613  | aclanthology.org | ✅ **可达**（已端到端验通） |
| `pmlr`   | 6552  | raw.githubusercontent.com | ❌ 逐篇 HTTP **不通** ⇒ 改走 `--pdf-dir` |
| `cvf`    | 4042  | openaccess.thecvf.com   | ✅ 可达（CVPR 正文**早已回填完**，候选 0） |

⚠⚠⚠ **2026-10-13 更正这张表 —— 原表把 pmlr / cvf 都写成「主机不可达」，
  两处都不对，而正是它让 6552 + 4042 篇的缺口挂了数周：**

* `cvf` **从来不是主机不可达**。是 URL 生成曾有 bug（`.htm` 作用在
  `.html` 上、页面在 `/html/` 而 PDF 在 `/papers/`），`5060b1db` 已修。
* `pmlr` 的 `raw.githubusercontent.com` **确实是主机不通**（curl 000），
  ⚠ 但**这不等于这份数据拿不到** —— `codeload.github.com`（**另一个主机**）
  可通，整卷 tarball 一次取全量：
  `scripts/papers/fetch_proceedings_volume.py --volume v306 --apply` 取卷，
  再用本脚本 `--pdf-dir <目录>` 入库（**本地模式零网络请求**）。

⇒ **判据：「这台机器连不上 X 主机」≠「这份数据拿不到」。**
下「拿不到」这个结论前，先列一遍别的可达主机/协议 ——
codeload、API 网关、出版方自有 CDN 都可能是通路。

## 为什么要分清「库存」与「用得上」

薄论文（只有标题+摘要、一篇 1 个块）占 95.6%。
向量腿在它们身上**没有多文本可匹配** ⇒ 把向量回填推到 100%
对检索质量的提升**有天花板**，真正的杠杆是正文。

实测代价（ACL 3 篇抽样，110 块/篇）：
    4613 篇 × 110 块 ≈ **50.7 万块**（现有 47867 块的 10 倍）
    纯 CPU embedding @2.3 块/s ≈ **2.5 天**
    ⚠⚠ **2.3 是本机 CPU 后端的值，不是常数**（2026-10-10 实测）：
        zju-46 GPU 微批后端 ≈ **14.3 块/s**，是它的 **6 倍**
    ⚠⚠⚠ **2026-10-12 实测推翻上面那个 14.3**：zju-46 现在的
        `/api/embeddings` 收**数组**也只回**一条** `{"embedding": …}`，
        而 `_unpack` 的 ollama 分支读的是**复数** `embeddings`
        ⇒ 数量对不上 ⇒ **每批都回退逐条**。
        经 `ssh -L 11450` 转发实测：**单条 9.0 块/s；`--workers 32`
        并发时 61.1 块/s**（200 条真实块，零失败，dim=1024）。
        ⚠ 估总时长必须说清并发度 —— 用单条口径算会**高估近 7 倍**。
        ⇒ 批量加速在当前服务端**用不上**；要真吞吐得改服务端批接口。
    ⇒ 报时长必须说清是哪个后端，否则会把 6 小时的活说成 2.5 天。

⇒ 所以：**默认不 embed**。`chunks_fts` 的写入在
`db/arxiv_source._replace_chunks` 里位于 `if vecs is not None` **之外**
⇒ 不算向量也一样能被关键词搜到。embedding 是独立的、昂贵的那一步。

## 三条不能省的语义

1. **批量前先探主机。** `--preflight`（默认开）逐个前缀探一条，
   把「哪个源在这台机器上能用」先说清楚 —— 否则下到第 300 篇才发现
   全是 connection reset。
2. **dry-run 默认。** `--apply` 必须配 `--backup`，且拒绝覆盖已存在的备份。
3. **失败必须分类报**：主机不可达 / 404 不存在 / 不是 PDF / 抽不出正文。
   四种原因对应四种处方，混成一句「失败 N 篇」等于没说。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import time
from concurrent.futures import FIRST_COMPLETED, wait
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db.arxiv_source import _http_get, _replace_chunks, extract_pdf_text  # noqa: E402

UA = "ResearchAssistant/1.0 (local proceedings backfill)"

# ⚠⚠ 2026-10-11：批处理循环里每隔多少篇提交一次。
#   原来**只在全部跑完后提交一次** ⇒ 中途被 kill / alarm 到期
#   ⇒ 已处理的篇全部回滚（实测：2758 篇 / 182758 块归零）。
COMMIT_EVERY = 20

#: 前缀 → (人读名, PDF url 生成器)
#:
#: ⚠⚠ 2026-10-13：**pmlr 这一行的生成器只在网络模式下用得上。**
#:   raw.githubusercontent.com 本机不通（curl 000）⇒ 走 `--pdf-dir`。
#:   但生成器本身**保留**：它同时是「页面里的 href 长什么样」的唯一记录，
#:   而 `--pdf-dir` 的目录名 `<slug>` 与它是同一套（2026-10-13 全量实测：
#:   6552 篇的 页面 slug == PDF 目录名 == 文件名，两两全等）。
#:   ⚠ 这条相等关系是**实测得到的，不是推的** —— 别拿「一般 PMLR 应该是…」
#:   去改它。
SOURCES = {
    "acl": ("ACL Anthology", lambda u: u.rstrip("/") + ".pdf"),
    "pmlr": ("PMLR（网络模式走页面取 href；本机请用 --pdf-dir）", None),
    # ⚠⚠ 2026-10-12 修：**两个独立的错**，都是 404，但病因不同。
    #
    # ① `.replace(".htm", ".pdf")` 作用在 `.html` 上 —— `.htm` 是 `.html`
    #    的**前缀子串**，替换后留下一个孤零零的 `l` ⇒ 得到 `....pdfl`。
    #    ⇒ 必须整词替换 `.html`。（判据里专门钉了这一条，
    #    因为它长得极像「已经处理了 .html」。）
    # ② 即便修好 ①，路径段仍是错的：CVF 的页面在 `.../html/<slug>.html`，
    #    **PDF 在 `.../papers/<slug>.pdf`**（实测 ② 仍 404、③ HTTP 200
    #    且 `%PDF-` magic 正确）。
    #
    # 后果：CVPR 2026 的 3765 篇候选**全部**取不到正文 ——
    # 而 CVF Open Access 是公开的、CVPR 也有 99% 的 ACL 先例。
    "cvf": ("CVF Open Access",
            lambda u: u.replace("/html/", "/papers/").replace(".html", ".pdf")),
}


#: 等锁时长（毫秒）。与 `db.connect()`、`doctor_papers._connect()` 同一口径。
#:
#: ⚠⚠ **为什么这个「写库脚本」自己也要等锁**（2026-10-11）：
#: 持锁 ~18 秒的**源头就是它**（`COMMIT_EVERY=20` × 0.9 秒/篇）。
#: 读方今天已经全部改成会等了（`db.connect()` 等），
#: **但它自己**原来是裸 `sqlite3.connect` ⇒ 启动那一刻若有人在写
#: （夜间任务 / 另一次回填 / 阶段2 的前一轮），它会**立刻**失败退出。
#: 本轮 ACL 全量重跑能跑完，只是**恰好没有别人在写** ——
#: 「这次没撞上」不等于「撞上时能扛」。
#: ⇒ 让写者也有耐心 = 从源头消除饥饿，而不是只让受害者忍着。
#:
#: ⚠⚠ 2026-10-12 更正：这一段原来还写着
#: 「而真库 `journal_mode=delete` ⇒ 写者拿排他锁，真的挡读者」。
#: **那句说错了** —— 当天实测 `PRAGMA journal_mode` 返回 **`wal`**。
#: ⇒ 「读者被写者挡住」在 WAL 下**不成立**；
#:   但这个 `busy_timeout` 仍然要留，因为 **写 vs 写照样互斥** ——
#:   本脚本与 `backfill_embeddings` 同库同写就是这一种
#:   （实测：两条腿一起跑会撞 `SQLITE_BUSY`，而向量腿那个写连接
#:     连 busy_timeout 都没设，Python 默认只等 5 秒）。
_BUSY_TIMEOUT_MS = 60_000


def _connect_db(db_path) -> sqlite3.Connection:
    """开一个**会等锁**的连接（唯一允许出现裸 `sqlite3.connect` 的地方）。"""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA busy_timeout=%d" % _BUSY_TIMEOUT_MS)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _md5(p: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _pdf_url(prefix: str, page: str) -> str:
    """返回 PDF url。PMLR 走页面里的 href。"""
    gen = SOURCES[prefix][1]
    if gen is not None:
        return gen(page)
    import re
    import urllib.request
    raw = urllib.request.urlopen(
        urllib.request.Request(page, headers={"User-Agent": UA}),
        timeout=30).read().decode("utf-8", "replace")
    hits = re.findall(r'href="([^"]+\.pdf)"', raw)
    if not hits:
        raise LookupError("页面里没有 pdf 链接：%s" % page)
    import urllib.parse
    return urllib.parse.urljoin(page, hits[0])


# ══════════════════════════════════════════════════════════════════
# 本地 PDF 目录取源（2026-10-13 加）
# ══════════════════════════════════════════════════════════════════
#
# ## 为什么需要它
#
# PMLR 的 PDF 托管在 `raw.githubusercontent.com`，而那台机器上它**连不上**
# （curl 000）。但 `codeload.github.com` **是另一个主机，它是通的** ——
# 实测 478 MB / 25 s（~19 MB/s）⇒ 整卷 tarball 一次取全量 PDF。
# 见 `.runtime/fetch_pmlr_v306.sh`。
#
# ⇒ 于是「逐篇 HTTP 抓」换成「一次取全量 + 本地读盘」。
#
# ## ⚠⚠ 本地模式的唯一硬不变式：**一个网络请求都不发**
#
# 这不是洁癖，是可测性：`resolve_pdf_url("pmlr", page)` 会**先抓 HTML 页面**
# 再从里面正则出 href ⇒ 它是一条网络路径。`_fetch_one` 里若还去调它，
# 「本地模式」就名存实亡 —— 而症状是「跑得慢一点」，
# **没有任何报错**，正是本项目反复踩的那类假绿。
# ⇒ `preflight` 与 `_fetch_one` 两条路径都必须先看本地目录。
#    判据 `tests/scripts/test_backfill_proceedings_local.py::test_本地模式零网络请求`。


class LocalPdfIndex:
    """「论文 id / 页面 url」→ 本地 PDF 路径 的索引。

    ⚠ 为什么按 **stem + 父目录名** 两条索引起：PMLR 的 tarball 里是
      `assets/<slug>/<slug>.pdf`。2026-10-13 从真实索引页实测（6552 篇全量）：
      **目录名 == 文件名 == 页面 slug，6552/6552 全部相等** ⇒ 对本源而言
      父目录索引是冗余的。留着是因为别的源未必如此（成本是一次 `setdefault`），
      不是因为 PMLR 用得上 —— 别把它当性能优化。

    ⚠ 键一律小写归一。⚠⚠ **这是预防，不是实测结论**：同一份全量实测里
      slug / 目录名 / 文件名**含大写的一律为 0**，PMLR 现在不需要归一。
      留着是为了换源/上游改命名时不至于「整批全失败且看不出原因」。
      ⚠ 第一版这里写的是「实测存在 `Abas26a` vs `abas26a` 这类差」——
      **那句是编的，已删**。归一可以留，理由必须是真的。
    """

    def __init__(self, root) -> None:
        self.root = Path(root)
        self._by_stem: dict = {}
        self._by_parent: dict = {}
        self.pdf_count = 0
        for p in self.root.rglob("*.pdf"):
            self.pdf_count += 1
            self._by_stem.setdefault(p.stem.lower(), p)
            self._by_parent.setdefault(p.parent.name.lower(), p)

    @staticmethod
    def slug_from_url(url: str) -> str:
        """`.../v306/abas26a.html` → `abas26a`。取不到就返回空串。"""
        tail = (url or "").rstrip("/").rsplit("/", 1)[-1]
        return tail[:-5] if tail.endswith(".html") else tail

    def lookup(self, paper_id: str, url: str):
        """返回 `(路径 | None, 命中方式)`。命不中返回 `(None, "miss")`。

        候选键按可靠度排序：**先 url 的 slug**（那是权威的），
        再 id 的冒号后半段。id 兜底能救「url 指向的是重定向页」的情况。
        """
        keys = []
        s = self.slug_from_url(url)
        if s:
            keys.append(("url-slug", s))
        if ":" in (paper_id or ""):
            keys.append(("id-suffix", paper_id.split(":", 1)[1]))
        for how, key in keys:
            k = key.lower()
            if k in self._by_stem:
                return self._by_stem[k], "stem/" + how
            if k in self._by_parent:
                return self._by_parent[k], "parent/" + how
        return None, "miss"


def resolve_pdf_url(paper_id: str, page: str) -> str:
    """按**这一篇自己的前缀**取生成器，算出 PDF url。

    ⚠⚠ 2026-10-12 加。原来 `_fetch_one` 直接用 `args.prefix` 取生成器，
    而 `--prefix` 允许逗号（`prefixes = args.prefix.split(",")`）⇒
    `--prefix acl,pmlr` 会走到 `SOURCES["acl,pmlr"]` ⇒ **KeyError**。
    偏偏 `preflight` 与 `select_candidates` 两处**各自按前缀**处理
    （前者逐个探测、后者一条前缀一个 LIKE），所以现场症状是
    「预探全绿 · 候选也对 · 一开下载就崩」——
    **dry-run 永远看不到它**（`--apply` 之前就 return 了）。

    ⚠ 抽成模块级纯函数不是为了好看，是因为原闭包**不跑 `main()` 就没法测**，
    而「没法测」正是它能活到今天的原因 ——
    与 `select_candidates` docstring 记的是同一族：
    「生产逻辑与被测对象必须是同一份」。
    """
    pfx = paper_id.split(":", 1)[0]
    if pfx not in SOURCES:
        raise ValueError("未知前缀 %r（论文 id=%s）" % (pfx, paper_id))
    return _pdf_url(pfx, page)


#: 归入「主机不可达」的异常文本片段（全部小写匹配）。
#:
#: ⚠⚠ 2026-10-12 事故：`connection refused` 原来**不在这个表里**。
#:   本地代理 `localhost:7890` 在 16:49 挂掉 ⇒ 6168 篇全部报
#:   `URLError: [Errno 61] Connection refused`，而 `_classify` 一条都没匹配
#:   ⇒ 掉进通用分支 ⇒ **既没被归类成主机故障，也没触发中止**，
#:   脚本在一分钟内把剩下的候选全部「失败」掉，而它们一篇都没下过。
#: ⇒ 下面每加一个词，都是在堵同一类「长得像论文的问题、其实是网断了」。
HOST_DOWN_MARKERS = (
    "reset by peer",
    "timed out",
    "timeout",
    "unreachable",
    "name or service not known",
    "connection refused",       # ← Errno 61，本地代理/转发挂掉时的标准症状
    "connection aborted",
    "connection reset",
    "network is unreachable",
    "no route to host",
    "cannot assign requested address",
    # ⚠ DNS 解析失败的措辞**分平台**，只写 Linux 那句在 macOS 上会漏：
    #   Linux: "Name or service not known"
    #   macOS: "nodename nor servname provided, or not known"
    #   本轮就栽在这：判据里只写了 Linux 那句 ⇒ macOS 上测不出中止。
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "ssl: unexpected_eof_while_reading",
)

#: 连续多少篇「主机不可达」就**中止整轮**（2026-10-12 加）。
#:
#: 为什么必须有：主机级故障与单篇失败是**两种病、两种处方**。
#: 本脚本 docstring 就写着「四种原因对应四种处方」，
#: 但网断了之后它**没有任何反应**，只是把剩下的候选逐个记成失败
#: ⇒ 候选被一次性消耗掉（实测 6168 篇 / 约 1 分钟）。
#:
#: 8 是「够确认、够省」：单篇偶发失败不会误触发，
#: 而真断了能在一分钟内停下、把候选**留给下次**。
HOST_DOWN_STREAK = 8


def _classify(e: BaseException) -> str:
    """⚠ 失败要分类：四种原因对应四种处方。"""
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        return "HTTP %d %s" % (e.code, {404: "不存在", 403: "禁止",
                                        429: "限流"}.get(e.code, ""))
    code = getattr(e, "code", None)
    txt = ("%s: %s" % (type(e).__name__, e)).lower()
    if any(m in txt for m in HOST_DOWN_MARKERS):
        return "主机不可达（网络/防火墙，不是论文的问题）"
    return "%s: %s" % (type(e).__name__, str(e)[:90])


def is_host_down(e: BaseException) -> bool:
    """这个异常是不是「主机/网络不可达」—— 与 `_classify` **同一张表**。

    ⚠ 两者必须同源：分类说「主机不可达」而中止逻辑不认，等于没有中止。
    ⚠ 也不能在这里 `startswith("主机不可达")` 去读 `_classify` 的输出 ——
    那把「给人看的措辞」当成了机器契约，改一次文案就静默失效。
    """
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        return False
    txt = ("%s: %s" % (type(e).__name__, e)).lower()
    return any(m in txt for m in HOST_DOWN_MARKERS)


def preflight(conn, prefixes, timeout: int, local: "LocalPdfIndex | None" = None) -> dict:
    """每个前缀挑一条真去试一次 —— 批量之前就把源可用性说清楚。

    ⚠⚠ `local` 非 None 时**整条路径零网络**（见 `LocalPdfIndex` 的说明）：
      网络版预探要「抓页面 → 解析 href → 下载 → 校验 `%PDF-` magic」，
      本地版只做「索引里找得到吗 + 头 5 字节是不是 `%PDF-`」。
    ⚠ 本地版**仍然校验 magic** —— 目录里混进截断文件/HTML 错误页是很常见的，
      而「文件存在」不等于「是 PDF」。
    """
    out = {}
    for pfx in prefixes:
        # ⚠⚠ `ORDER BY id` 不能省（2026-10-13 加）：原来没有它，
        #   SQLite 对 `LIKE 'pmlr:%'` 走索引时返回哪一行**取决于索引结构**，
        #   也就是「库里刚灌进一批论文」就可能换一篇去预探
        #   ⇒ 同一条命令前后两次跑，预探的对象不同、结论可能相反。
        #   预探的意义是「拿一条**可复现的**样本说话」。
        row = conn.execute(
            "SELECT id, url FROM papers WHERE id LIKE ? AND url IS NOT NULL "
            "AND url<>'' ORDER BY id LIMIT 1", (pfx + ":%",)).fetchone()
        name = SOURCES.get(pfx, (pfx,))[0]
        if not row:
            out[pfx] = ("skip", "库里没有 %s: 前缀且带 url 的论文" % pfx)
            continue
        pid, page = row
        try:
            if local is not None:
                path, how = local.lookup(pid, page)
                if path is None:
                    out[pfx] = ("fail", "%s · %s · 本地目录里找不到这篇（url=%s）"
                                % (name, pid, page))
                    continue
                raw = path.open("rb").read(5)
                ok = raw == b"%PDF-"
                out[pfx] = ("ok" if ok else "bad",
                            "%s · %s · 本地 %s · %s %d 字节%s"
                            % (name, pid, path.name, how, path.stat().st_size,
                               "" if ok else "（不是 PDF）"))
                continue
            u = _pdf_url(pfx, page)
            raw = _http_get(u, timeout=timeout, retries=0, backoff=1.0)
            ok = raw[:5] == b"%PDF-"
            out[pfx] = ("ok" if ok else "bad",
                        "%s · %s · %s %d 字节%s"
                        % (name, pid, "HTTP OK" if ok else "非 PDF",
                           len(raw), "" if ok else "（不是 PDF）"))
        except BaseException as e:                    # noqa: BLE001
            out[pfx] = ("fail", "%s · %s · %s" % (name, pid, _classify(e)))
    return out


def _basis_filter(alias: str = "p") -> str:
    """「**只有摘要**」那一档的 SQL 片段（**唯一口径**）。

    ⚖⚠⚖ **与另外两条腿同一把尺子**（`scripts/papers/backfill_fulltext.py` 的 `_BASIS_SQL`）：
    `meta_json.chunk_basis == 'api'` ⇒ ⇒ **有摘要卡但没正文**。

    ⚖⚠ **必须用 `json_valid` 包住** —— 真库里有 `meta_json` 不是合法 JSON 的行
    ⇒ ⇒ 裸 `json_extract` 会直接报错（不是返回 NULL）。
    """
    return ("(CASE WHEN json_valid(%s.meta_json)=1 "
            " THEN json_extract(%s.meta_json,'$.chunk_basis') END)" % (alias, alias))


def select_candidates(conn, prefixes, min_chunks: int, limit: int) -> list:
    """挑出「该补正文」的论文 id。

    抽成函数是有原因的：初版把这段写在 `main()` 里，判据只好在测试里
    **复刻**一遍同样的 SQL —— 于是「把 LIKE 拼错」「limit 提前生效」
    这类变异，判据完全看不见（变异台架 B1–B4 全部打不红就是这个原因）。
    ⇒ 生产逻辑与被测对象必须是同一份。

    ⚠ 每个前缀一个 LIKE —— 拼成 `"acl,pmlr:%"` 会一条都匹配不上，
    而 dry-run 看起来一切正常（只是「候选 0 篇」）。

    ⚖⚠⚖⚖ **第四十六轮改口径（真库实测）**：原来这里只看
    「**块数 < min_chunks**」（默认 2）⇒ ⇒ 而那 **486 篇**「只有摘要」的
    proceedings **每篇都有 2 个摘要卡**（摘要卡 + tldr 卡）
    ⇒ ⇒ **「块数 < 2」把它们全筛掉了**
    ⇒ ⇒ 真库实测：脚本报「候选 **2** 篇」而**真值是 486 篇** ⇒ ⇒ **差 243 倍**
    ⇒ ⇒ 而那 2 篇**根本不是**该补的（它们只是块数少）
    ⇒ ⇒ ⇒ 所以主口径必须换成 **`chunk_basis='api'`**（**只有摘要**）
    ⇒ ⇒ ⇒ **「有几块」≠「有没有正文」** —— 与正文腿、向量腿**同款病**。

    ⚖ `min_chunks` **降级成附加过滤**（默认 **0** = 不限）：
    它原来冒充主口径 ⇒ ⇒ 现在只当「块数下限」用
    ⇒ ⇒ ⛔ **不许**再用它估工作量。
    """
    where = " OR ".join("p.id LIKE ?" for _ in prefixes)
    cand = [r[0] for r in conn.execute(
        "SELECT p.id FROM papers p WHERE (%s) AND p.url IS NOT NULL AND p.url<>'' "
        "AND %s = 'api' ORDER BY id"
        % (where, _basis_filter()), tuple(p + ":%" for p in prefixes))]
    if min_chunks:
        cand = [pid for pid in cand
                if conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                                (pid,)).fetchone()[0] >= min_chunks]
    return cand[:limit] if limit else cand


def count_candidates(conn, prefixes, min_chunks: int = 2) -> dict:
    """数清这条腿**到底有多少活** —— **几个数，不是一个**。

    ⚖⚠⚖ **为什么要分开报**（第四十六轮 · 与前两条腿同款病）：
    老的代理指标（「块数 < 2」）报的是 **2**，而真值是 **486**
    ⇒ ⇒ 差 **243 倍** ⇒ ⇒ 只报一个数 ⇒ ⇒ 人会以为「没多少活」
    ⇒ ⇒ ⇒ 而那个数**恰恰是错的那一个**。

    ⚖ **四个数**：
    · `api_only`     = **只有摘要**（`chunk_basis='api'`）⇒ ⇒ **这条腿要补的**
    · `fulltext`     = 已有正文 ⇒ ⇒ **不用补**
    · `unmarked`     = **没打标记** ⇒ ⇒ ⚠ **不是**「只有摘要」（那是 D15 那一族）
      ⇒ ⇒ **不许**混进 `api_only`
    · `legacy_proxy` = 老代理指标（「块数 < min_chunks」）选出来的数 ⇒ ⇒ **只作对照**
    """
    where = " OR ".join("p.id LIKE ?" for _ in prefixes)
    params = tuple(p + ":%" for p in prefixes)
    rows = conn.execute(
        "SELECT %s AS b, COUNT(*) FROM papers p WHERE (%s) "
        "AND p.url IS NOT NULL AND p.url<>'' GROUP BY b"
        % (_basis_filter(), where), params).fetchall()
    out = {"api_only": 0, "fulltext": 0, "unmarked": 0, "legacy_proxy": 0}
    for b, n in rows:
        if b == "api":
            out["api_only"] = n
        elif b == "fulltext":
            out["fulltext"] = n
        else:
            out["unmarked"] = n
    # ⚠ 老代理指标**独立算一遍**（它是**另一个口径**，不是 api_only 的子集）
    # ⚠⚠ **必须一条 SQL 算完** —— 逐篇查块数是 N+1（真库这一片 **1.5 万篇**）
    out["legacy_proxy"] = conn.execute(
        "SELECT COUNT(*) FROM papers p WHERE (%s) AND p.url IS NOT NULL "
        "AND p.url<>'' AND (SELECT COUNT(*) FROM chunks c WHERE c.paper_id=p.id) < ?"
        % where, params + (min_chunks,)).fetchone()[0]
    return out



def check_backup_args(args) -> Path:
    """写库闸门。返回备份路径；不合规直接抛 `SystemExit` 之外的返回码由调用方给。

    ⚠ **必须排在网络预探之前**。原来预探在前、闸门在后 ⇒ 用户漏写
    `--backup` 要先等一轮网络探测（可达的话十几秒，不可达就永远轮不到
    ���条提示）才知道。「你少了备份路径」是零成本能查的事，
    不该排在要花钱的事后面。
    """
    if not args.apply:
        return Path("")
    if not args.backup:
        print("✗ 拒绝执行：--apply 必须配 --backup <路径>。", file=sys.stderr)
        raise SystemExit(3)
    bk = Path(args.backup)
    if bk.exists():
        print("✗ 拒绝执行：备份路径已存在，不覆盖 —— %s" % bk, file=sys.stderr)
        raise SystemExit(3)
    return bk


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="")
    ap.add_argument("--prefix", default="acl",
                    help="要补的前缀，逗号分隔（默认 acl）。"
                         "⚠⚠ 2026-10-12 更正：原来这里写的是"
                         "「本机唯一可达的源」——**那是错的**，"
                         "且正因为这句注释，pmlr / cvf **从未被行使过**："
                         "ICML 6552 篇 + CVPR 4042 篇的正文缺口挂了数周。"
                         "三源实测均可达（PMLR 走页面取 href，CVF 1.6MB）。"
                         "⚠ 多前缀请用 `--prefix pmlr,cvf`：**逗号串曾经"
                         "在下载阶段被当成单个键去查 `SOURCES` ⇒ KeyError**，"
                         "已修（`resolve_pdf_url` 按每篇自己的前缀取）。")
    ap.add_argument("--limit", type=int, default=0, help="0 = 不限")
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--workers", type=int, default=1,
                    help="并发下载线程数（**只影响下载**，解析与写库仍串行）。"
                         "1 = 原来的串行行为。实测 aclanthology.org（单篇 "
                         "4.65MB）：1 并发 5.98 秒/篇 → 8 并发 1.44 秒/篇（4.1×）。"
                         "⚠ 对方限流时退回来：429 变多就调小")
    ap.add_argument("--embed", action="store_true",
                    help="同时算向量（默认**不算** —— FTS 索引不需要它，"
                         "而 4613 篇全量 embed 约 2.5 天纯 CPU）")
    ap.add_argument("--no-preflight", action="store_true")
    ap.add_argument("--skip-unreachable", action="store_true",
                    help="预探里主机不可达的源**直接跳过**，而不是中止整轮。"
                         " ⚠ 默认是**中止**（2026-10-12 修）："
                         "一个源挂不许被另一个能用的源遮住，"
                         "否则会以 34 秒/篇去跑一个挂掉的源。" )
    ap.add_argument("--apply", action="store_true", help="真的写入（默认 dry-run）")
    ap.add_argument("--backup", default="", help="写入前的整库备份")
    ap.add_argument("--min-chunks", type=int, default=0,
                    help="块数下限（默认 0 = 不限）"
                         "⚠⚠ **已不是主口径**：主口径是 `chunk_basis='api'`"
                         "（只有摘要）⇒ ⇒ 老口径「块数 < 2」会漏掉绝大多数"
                         "⇒ ⇒ ⛔ **不许**用它估工作量")
    ap.add_argument("--pdf-dir", default="",
                    help="从**本地目录**读 PDF，不走网络（2026-10-13 加）。"
                         "用途：PMLR 的 PDF 托管在 raw.githubusercontent.com，"
                         "那台机器连不上（curl 000），但 codeload.github.com "
                         "**是另一个主机且可达** ⇒ 整卷 tarball 一次取全量。\n"
                         "⚠ 本地模式下**一个网络请求都不发**（含 `preflight`），"
                         "所以它同时也是「这条源到底通不通」的唯一测法。\n"
                         "⚠ 不做网络兜底：目录里没有就是没有，报成失败 —— "
                         "悄悄回落到网络会让「本地模式」名存实亡且无从察觉。")
    args = ap.parse_args()

    local_index = None
    if args.pdf_dir:
        if not Path(args.pdf_dir).is_dir():
            print("✗ --pdf-dir 不是目录：%s" % args.pdf_dir, file=sys.stderr)
            return 2
        local_index = LocalPdfIndex(args.pdf_dir)
        if local_index.pdf_count == 0:
            print("✗ --pdf-dir 里一个 PDF 都没有：%s" % args.pdf_dir,
                  file=sys.stderr)
            return 2

    from core.paths import resource_root
    db_path = Path(args.db) if args.db else \
        resource_root() / "memory_store" / "papers.db"
    if not db_path.is_file():
        print("✗ 找不到库：%s" % db_path, file=sys.stderr)
        return 3

    prefixes = [p.strip() for p in args.prefix.split(",") if p.strip()]
    for p in prefixes:
        if p not in SOURCES:
            print("✗ 未知前缀 %r（可用：%s）" % (p, ",".join(SOURCES)),
                  file=sys.stderr)
            return 2

    conn = _connect_db(db_path)
    conn.row_factory = sqlite3.Row

    # ⚠ 闸门前置于网络预探（理由见 check_backup_args 的 docstring）
    try:
        bk = check_backup_args(args)
    except SystemExit as e:
        conn.close()
        return int(e.code)

    # ⚠⚠⚠ 2026-10-12 修：预探的结果原来**被当成了没看见**。
    #
    # 事故：18:55:44 预探明确报 `[✗] PMLR（走页面取 href）· 主机不可达`，
    # 脚本**照样跑了 75 分钟**（6154 篇候选，约 97% 失败）。
    #
    # 三个缺陷叠在一起：
    #   ① `if bad and len(bad) == len(prefixes)` —— **只有全挂才中止**
    #      ⇒ `--prefix pmlr,cvf` 时 cvf 可用就把 pmlr 的死亡**完全遮住**
    #   ② `preflight()` 被调了**两次**（打印用第一次、判定用第二次）
    #      ⇒ 白探一遍网络，且两者结果可能不一致
    #   ③ 没有任何办法说「只跑能用的那个」
    #
    # ⇒ 现在：探**一次** → 剔掉不可达的前缀 → **用剔完的集合重算候选**。
    live_prefixes = list(prefixes)
    if not args.no_preflight:
        print("\n=== 源可达性预探 ===")
        if local_index is not None:
            print("  本地模式：索引 %d 个 PDF（根=%s）· **不发网络请求**"
                  % (local_index.pdf_count, local_index.root))
        pf = preflight(conn, prefixes, args.timeout, local=local_index)  # ⚠ 只探一次
        for pfx, (state, msg) in pf.items():
            print("  [%s] %s" % ({"ok": "✓", "fail": "✗", "bad": "✗",
                                  "skip": "-"}[state], msg))
        bad = [p for p, (s, _) in pf.items() if s in ("fail", "bad")]
        if bad and len(bad) == len(prefixes):
            print("\n✗ 所有源都不可用，先别批量下载。", file=sys.stderr)
            conn.close()
            return 1
        if bad:
            # ⚠ 一个源挂**不许**被另一个能用的源遮住 —— 那是本条事故的根因。
            if not args.skip_unreachable:
                print("\n✗ 预探就是主机不可达：%s" % ", ".join(bad),
                      file=sys.stderr)
                print("   这些源的候选**一条都没被消耗**，修好网络后重跑即可。",
                      file=sys.stderr)
                print("   确实要硬跑（明知会大面积失败）请加 --skip-unreachable。",
                      file=sys.stderr)
                conn.close()
                return 5
            print("\n⚠ --skip-unreachable：跳过 %s" % ", ".join(bad))
            live_prefixes = [p for p in prefixes if p not in bad]

    # ⚠ 候选必须用**剔完之后**的前缀算，否则被剔的源照样混在候选里
    #   （`select_candidates` 是按前缀 `LIKE` 拼 where 的）。
    cand = select_candidates(conn, live_prefixes, args.min_chunks, args.limit)
    counts = count_candidates(conn, live_prefixes, min_chunks=2)
    # ⚖⚠⚖ **两个数一起报**（第四十六轮）：主口径是「只有摘要」的那个数
    #   ⇒ ⇒ 老的代理指标**只作对照** ⇒ ⇒ 两者差得远 ⇒ ⇒ 人一眼看得见
    print("[%s] 候选 %d 篇（%s，**只有摘要**的 `chunk_basis='api'`）"
          % (_stamp(), len(cand), ",".join(live_prefixes)))
    print("  这一片共 %d 篇：已有正文 **%d** · 只有摘要 **%d** · 未标档 **%d**"
          % (counts["api_only"] + counts["fulltext"] + counts["unmarked"],
             counts["fulltext"], counts["api_only"], counts["unmarked"]))
    if counts["legacy_proxy"] != counts["api_only"]:
        print("  ⚠ 老代理指标（「块数 < 2」）只认出 **%d** 篇 ⇒ ⇒ 差 **%d** 篇"
              " ⇒ ⇒ 那不是「少跑点」⇒ ⇒ 是**几乎什么都没跑**"
              % (counts["legacy_proxy"],
                 abs(counts["api_only"] - counts["legacy_proxy"])))

    if not args.apply:
        print("\n这是 dry-run（只读）。加 --apply --backup <路径> 才真的写入。")
        conn.close()
        return 0
    # ⚠ 闸门已在上面前置，这里只做备份本体。
    bk.parent.mkdir(parents=True, exist_ok=True)
    # ⚠⚠⚠ 不能用 `shutil.copy2`（2026-10-12 修的真实 bug）：真库实测
    #   `journal_mode=wal`，`papers.db-wal` 长期 100MB+ 且在增长。
    #   `copy2` **只拷主库** ⇒ 备份可能是**空壳**（实测连表都读不到）。
    #   本脚本原先**连 md5 自证都没有**，等于完全没有回滚保障。
    #   改用 SQLite 的 backup API（WAL 安全、对并发读者不阻塞）+ 逻辑自证。
    #   实现**只有一份**，在本文件里定义、从向量腿那个脚本 import ——
    #   两处判据都钉住同一个 `_snapshot_backup`，漂移会被判红。
    #   判据 `tests/scripts/test_backup_wal_completeness.py`。
    from scripts.papers.backfill_embeddings import _snapshot_backup, verify_backup_snapshot
    _snapshot_backup(db_path, bk)
    ok, why = verify_backup_snapshot(db_path, bk)
    if not ok:
        print("✗ 备份自证不过（%s），中止。" % why, file=sys.stderr)
        return 2
    print("  已备份 → %s（%s）" % (bk, why))

    t0 = time.time()
    ok = fail = 0
    chunks = 0
    reasons: dict = {}

    # ⚠⚠ 2026-10-10 加：下载**并发**，写库**串行**。
    #
    # 为什么能快（实测 aclanthology.org，单篇 4.65 MB）：
    #     单篇下载 7.16 秒（0.65 MB/s，纯网络）· 全量 10.5 秒/篇
    # ⇒ 网络占约 2/3、解析约 1/3，而原循环把它们**绑在一个栈里**
    #    ⇒ 等网络时空转 CPU、解析时网络空转。并发化让两者重叠。
    #
    # 并发收益实测（内容互不相同的 8 篇，避免服务端缓存虚高）：
    #     1 并发 0.22 MB/s（5.98 秒/篇）
    #     4 并发 0.56 MB/s（2.35 秒/篇）  2.5×
    #     8 并发 0.90 MB/s（1.44 秒/篇）  4.1×
    #
    # ⚠⚠ **SQLite 写绝不能进线程**：连接不是 `check_same_thread=False`，
    #   多线程写同一条连接还会损坏事务。
    #   ⇒ 形状是「并发下载 → 串行解析+写库」的**有界流水线**。
    workers = max(1, int(args.workers))

    def _fetch_one(pid):
        """只做**取字节**：不碰数据库、不解析、不写。

        ⚠ 抽取成独立函数正是为了能进线程池 —— 判据
        `test_C3_并发下载不碰数据库` 查的就是「worker 函数里
        没有 `conn.` / `_replace_chunks`」。

        ⚠⚠ 2026-10-12 修：原来这里用 **`args.prefix`** 取生成器，
        而 `--prefix` 允许逗号 ⇒ 多前缀运行 KeyError（详见
        `resolve_pdf_url` 的 docstring）。现在按这一篇自己的前缀取。

        ⚠⚠ 2026-10-13 加：本地模式下**先看本地目录、绝不调
        `resolve_pdf_url`** —— 它会去抓 HTML 页面，是一条网络路径。
        """
        page = _PAGE_CACHE.get(pid)
        if page is None:
            raise RuntimeError("缺少 url")
        if local_index is not None:
            path, _how = local_index.lookup(pid, page)
            if path is None:
                raise LookupError(
                    "本地目录里没有这篇（id=%s url=%s，根=%s）"
                    % (pid, page, local_index.root))
            raw = path.read_bytes()
        else:
            pdf = resolve_pdf_url(pid, page)
            raw = _http_get(pdf, timeout=args.timeout, retries=args.retries,
                            backoff=1.5)
        if raw[:5] != b"%PDF-":
            raise ValueError("下到的不是 PDF（%d 字节）" % len(raw))
        return raw

    # url 一次性取出：worker 线程**不碰数据库**。
    _PAGE_CACHE = {}
    for (pid,) in [(p,) for p in cand]:
        _PAGE_CACHE[pid] = conn.execute(
            "SELECT url FROM papers WHERE id=?", (pid,)).fetchone()[0]

    pending = {}
    done_n = 0
    #: 连续「主机不可达」的篇数（成功一篇就清零）
    host_streak = 0
    #: 网断了就不要再把候选烧掉 —— 见 HOST_DOWN_STREAK 的说明
    aborted = False

    def _account(pid, e=None, n=0):
        nonlocal ok, fail, chunks, done_n, host_streak, aborted
        done_n += 1
        if e is None:
            ok += 1
            chunks += n
            host_streak = 0
        else:
            fail += 1
            r = _classify(e)
            reasons[r] = reasons.get(r, 0) + 1
            if is_host_down(e):
                host_streak += 1
                if host_streak >= HOST_DOWN_STREAK and not aborted:
                    aborted = True
                    print("\n" + "!" * 66, flush=True)
                    print("! 主机/网络不可达已连续 %d 篇 ⇒ **中止本轮**。" % host_streak)
                    print("! 剩下的 %d 篇候选**原样留给下次**（它们一篇都没下过）。"
                          % (len(cand) - done_n))
                    print("! 最后一条：%s" % r)
                    print("! 处方：先修网络/代理/转发，再重跑同一条命令（候选自动重算）。")
                    print("!" * 66 + "\n", flush=True)
            else:
                host_streak = 0
            if fail <= 5:
                print("    ⚠ %s：%s" % (pid, r), flush=True)
        # ⚠⚠⚠ 2026-10-11 修：**周期性提交**。
        #   原来只在全部跑完后 `conn.commit()` 一次 ⇒ 中途被 kill /
        #   alarm 到期 / 断电 ⇒ **所有已处理的篇全部回滚**。
        #   实测事故：全量跑到 **2758 篇 / 182758 块**、日志一切正常，
        #   然后 4 小时的 `alarm` 到点把进程杀掉 ⇒ 真库回到启动前的
        #   53 篇 / 3453 块 ⇒ **约 3.7 小时的工作归零**。
        #   ⇒ 每 COMMIT_EVERY 篇落一次盘，代价可忽略（几十毫秒），
        #      换来「中断最多丢 COMMIT_EVERY 篇」。
        if done_n % COMMIT_EVERY == 0:
            conn.commit()
        if done_n % 20 == 0 or done_n == len(cand):
            print("    [%s] %d/%d  正文成功 %d · 失败 %d · 新增块 %d"
                  % (_stamp(), done_n, len(cand), ok, fail, chunks), flush=True)

    if workers == 1:
        # ⚠ `--workers 1` 精确退化成原来的串行路径（可对照、可回退）
        for i, pid in enumerate(cand, 1):
            if aborted:                 # 网断了 ⇒ 别再往下烧候选
                break
            try:
                raw = _fetch_one(pid)
                text = extract_pdf_text(raw)
                if len(text) < 800:
                    raise ValueError("抽出正文只有 %d 字符（扫描件？）" % len(text))
                n_new = _replace_chunks(conn, pid, text,
                                          embed=args.embed, body_grade="body")
                # ⚠ 与写块**同一个分支**：记 basis 若挪到失败分支，
                #   就会变成「只有失败时才记 fulltext」，方向正好相反。
                _mark_chunk_basis(conn, pid, "fulltext")
                _account(pid, n=n_new)
            except BaseException as e:                    # noqa: BLE001
                _account(pid, e=e)
    else:
        from concurrent.futures import ThreadPoolExecutor
        print("  并发下载 %d 线程（写库仍串行）" % workers, flush=True)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            # 只提交 workers 个，保证在途任务有界（不会把 4482 篇全下完才写）
            futures = {}
            it = iter(cand)
            for _ in range(workers):
                pid = next(it, None)
                if pid is None:
                    break
                futures[pool.submit(_fetch_one, pid)] = pid
            while futures:
                if aborted:
                    # ⚠ 不要再 `next(it)` 提交新任务 —— 那些候选必须留给下次。
                    #   `with ThreadPoolExecutor` 退出时只等**在途**的 workers 个，
                    #   所以这里不会拖时间。
                    break
                done, _ = wait(futures, return_when=FIRST_COMPLETED)
                for fut in done:
                    pid = futures.pop(fut)
                    try:
                        raw = fut.result()
                    except BaseException as e:            # noqa: BLE001
                        _account(pid, e=e)
                    else:
                        # ↓ 解析 + 写库**留在主线程**
                        try:
                            text = extract_pdf_text(raw)
                            if len(text) < 800:
                                raise ValueError(
                                    "抽出正文只有 %d 字符（扫描件？）" % len(text))
                            n_new = _replace_chunks(
                                conn, pid, text, embed=args.embed, body_grade="body")
                            _mark_chunk_basis(conn, pid, "fulltext")
                            _account(pid, n=n_new)
                        except BaseException as e:        # noqa: BLE001
                            _account(pid, e=e)
                    nxt = next(it, None)
                    if nxt is not None:
                        futures[pool.submit(_fetch_one, nxt)] = nxt

    dt = time.time() - t0
    print("\n=== 结果 ===")
    print("  正文成功 %d · 失败 %d · 新增块 %d（%.0f 块/篇）· 耗时 %.0f s"
          % (ok, fail, chunks, chunks / max(ok, 1), dt))
    if reasons:
        print("  失败分类（**每类对应不同处方**）：")
        for r, n in sorted(reasons.items(), key=lambda x: -x[1]):
            print("    %5d × %s" % (n, r))
    if ok and not args.embed:
        print("\n  ⚠ 没算向量：`chunks_fts` 已更新（关键词可搜），"
              "但向量腿对这些篇仍为空。")
        print("     要补向量：scripts/papers/backfill_embeddings.py（另开一轮）")
        print("     ⚠ 时长取决于**嵌入后端的实测吞吐**，本脚本不猜：")
        print("       本机 CPU llama-server ≈ 2.3 块/s；zju-46 经转发实测")
        print("       单条 ≈ 9.0 块/s；**--workers 32 并发 ≈ 61.1 块/s**")
        print("       （2026-10-12 实测，200 条真实块）。")
        print("       ⚠ 该端点收数组也只回一条 ⇒ 批量路径用不上，别按微批估。")
    conn.commit()
    conn.close()
    if aborted:
        # ⚠ 返回码与「一篇没下到」区分开：调用方看到 4 应当知道
        #   「是网的问题、候选没被消耗」，而不是「论文有问题」。
        print("\n  ✗ 因主机/网络不可达中止。候选**未被消耗**，修好网络后重跑同一条命令即可。")
        return 4
    return 0 if ok else 1


def _mark_chunk_basis(conn, pid: str, basis: str = "fulltext") -> bool:
    """切了真正文 ⇒ 把 `meta_json.chunk_basis` 记成 `fulltext`。返回是否写成功。

    ## ⚠⚠ 为什么这条路径必须自己写（2026-10-11 实测发现的病）

    `chunk_basis` 是在 `db/arxiv_source.py::ingest_arxiv()` 里经
    `_meta_json_for(..., basis, ...)` 落盘的（`:508` 调、`:210` 写）。
    而本脚本是**直接**调 `_replace_chunks(conn, pid, text, embed=...)`
    ⇒ **绕过 `ingest_arxiv`** ⇒ 这条路上没有任何代码会更新 `chunk_basis`。

    实测：ACL 全量重跑切了 **4480 篇 / 293717 块真正文**，
    而库里 4613 篇 ACL 的 `chunk_basis` **全是 `"api"`，`fulltext` 一篇都没有**。
    挑一篇看：78 块 PDF 正文，`chunk_basis: "api"`。

    ⇒ 后果打到打分：`scripts/papers/score_papers.py::_basis_of` 是四档回退
        ① fulltext → ② **api** → ③ 缺 chunk_basis + local_txt → ④ unknown
       ACL 论文「有 `api` 又没有 `local_txt`」⇒ 第 ② 档先命中
       ⇒ **明明读过正文的论文被打成「只有标题+摘要」**，证据档谎报。

    ⚠ 讽刺的是 `db/arxiv_source.py:480-482` 自己写着
      「meta 也不许跟着谎称降级」⇒ 本脚本做的是**方向相反**的谎：
      **升级**（api → fulltext）没记。

    ## 两条硬约束

    ① **读-改-写**：同一篇的 `meta_json` 里还住着 `venue_status` /
       `categories` / `vector_lost_*` 等，整块盖回去等于顺手删别人的字段。
    ② **不存在 / meta 损坏不抛异常**：本脚本一跑就是几千篇，
       为一条元数据把整轮带崩是本末倒置。
    """
    try:
        row = conn.execute("SELECT meta_json FROM papers WHERE id=?",
                           (pid,)).fetchone()
        if not row:
            return False
        try:
            meta = json.loads(row[0]) if row[0] else {}
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        if meta.get("chunk_basis") == basis:
            return True
        meta["chunk_basis"] = basis
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), pid))
        return True
    except sqlite3.Error:
        return False


def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    sys.exit(main())
