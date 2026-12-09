"""tests/benchmarks/test_backfill_abstracts.py

守卫：会议源补摘要脚本（`scripts/papers/backfill_abstracts.py`）。

## 为什么钉它

它**写生产库**（UPDATE `papers.abstract`）。按本项目对真库的约定，
那是**人的决定**——所以「默认不写、必须显式 `--apply`、写了先备份」
这三条必须被**机制**钉住，不能只靠自觉。

## 本文件钉五件事

① 默认**不写库**；`--apply` 是唯一开关
② `--apply` 时**先备份**再写，并打印可照抄的回滚命令
③ **只写 `abstract` 一列** —— 绝不覆写 `meta_json`（并发会话的字段）
④ 剥掉摘要块里那个 "Abstract" **标签**（ACL 实测是独立的 `<h5>` 元素；
   CVF 本机 TLS 被阻断，**未能验证**，不得当成已确认）
⑤ SQL **参数化**（第一版写成 `LIKE %%x%%` 直接语法错）
⑥ **`--delay` 在并发模式下也生效**（第一版在 `concurrency > 1` 时静默失效）
"""
from __future__ import annotations

import io
import re
import sqlite3
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.papers.backfill_abstracts as B  # noqa: E402


def _make_db(path: Path, rows, abstracts=None) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, "
                     "abstract TEXT, source TEXT, url TEXT, meta_json TEXT)")
        for i, (url,) in enumerate(rows):
            conn.execute(
                "INSERT INTO papers VALUES (?,?,?,?,?,?)",
                ("p%d" % i, "T%d" % i,
                 (abstracts or {}).get("p%d" % i, ""),
                 "official_proceedings", url,
                 '{"venue_status": {"level": "accepted"}}'))
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "papers.db"
    _make_db(p, [("https://aclanthology.org/2026.acl-long.1/",),
                 ("https://proceedings.mlr.press/v306/x.html",),
                 ("https://openaccess.thecvf.com/content/CVPR2026/html/X.html",)])
    return p


# ═════════════ ① 默认不写库 ═════════════


def test_dry_run_does_not_touch_the_library(db, monkeypatch, capsys):
    """⚠⚠⚠ **不给 `--apply` 就一个字都不许写。**

    ⚠ 这是「写生产库是人的决定」那条约定的**行为**判据。
    """
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("x" * 400, ""))
    rc = B.main(["--db", str(db), "--limit", "2", "--delay", "0"])
    assert rc == 0
    assert "dry-run" in capsys.readouterr().out
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM papers WHERE coalesce(trim(abstract),'')<>''"
        ).fetchone()[0]
    finally:
        conn.close()
    assert n == 0, "dry-run 却写进去了 %d 行" % n


def test_no_apply_flag_means_no_write_switch():
    """⚠ 正控：判据自己得先确认**存在**那条路（否则第一条判据可能测的是空壳）。"""
    src = Path(B.__file__).read_text(encoding="utf-8")
    assert '"--apply"' in src, "脚本没有 --apply 开关"
    assert 'args.apply' in src


# ═════════════ ② 先备份 + 可照抄的回滚 ═════════════


def test_apply_backs_up_before_writing(db, tmp_path, monkeypatch, capsys):
    """⚠⚠⚠ 备份必须**先于**写入，且回滚命令要能直接照抄。"""
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("A" * 400, ""))
    bdir = tmp_path / "baks"
    rc = B.main(["--db", str(db), "--limit", "1", "--delay", "0",
                 "--apply", "--backup-dir", str(bdir)])
    out = capsys.readouterr().out
    assert rc == 0, out
    baks = list(bdir.glob("papers.db.bak-*"))
    assert baks, "没有备份：\n" + out
    assert ("python3 -m db.backup --restore" in out or "cp " in out) and str(baks[0]) in out, \
        "没给可照抄的回滚命令：\n" + out
    # ⚠ 备份必须**不含**刚写进去的内容（= 真的是写之前的快照）
    conn = sqlite3.connect("file:%s?mode=ro" % baks[0], uri=True)
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM papers WHERE coalesce(trim(abstract),'')<>''"
        ).fetchone()[0]
    finally:
        conn.close()
    assert n == 0, "备份里已经含新内容 ⇒ 它不是写之前的快照"


# ═════════════ ③ 只写 abstract，绝不动 meta_json ═════════════


def test_apply_never_touches_meta_json(db, tmp_path, monkeypatch):
    """⚠⚠⚠ `meta_json` 里有并发会话写入的 `venue_status` / `doi` / `openreview`。

    覆写它 = **抹掉别人的东西**，而且不会有任何报错。
    ⇒ 判据用「整行逐字比对」而不是「检查某个键还在」
      （检查键还在的话，`{"x":1}` 改成 `{"x":2}` 照样通过）。
    """
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("N" * 400, ""))
    before = {}
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        for pid, mj in conn.execute("SELECT id, meta_json FROM papers"):
            before[pid] = mj
    finally:
        conn.close()

    B.main(["--db", str(db), "--limit", "1", "--delay", "0", "--apply",
            "--backup-dir", str(tmp_path / "b")])

    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        for pid, mj, ab in conn.execute(
                "SELECT id, meta_json, abstract FROM papers"):
            assert mj == before[pid], "%s 的 meta_json 被改了" % pid
            # ⚠ 钉**逐字相等**，不是钉长度阈值：
            #   第一版写的是 `length(abstract) > 500`，而 mock 只给 400 字符
            #   ⇒ 断言必然红，而红的原因与被测行为无关（写其实成功了）。
            #   逐字钉还顺带钉住「写库用**全文**、报告与 JSONL 才截断」——
            #   截断后写库不会报错，只会安静地存一份残摘要。
            if pid == "p0":
                assert ab == "N" * 400, \
                    "写进去的不是抓到的全文：%r" % (ab or "")[:60]
    finally:
        conn.close()


# ═════════════ ④ 剥掉开头那个 "Abstract" ═════════════


def test_leading_abstract_label_is_stripped():
    """⚠⚠ ACL 摘要块里那个 "Abstract" 是**独立的标题元素**，不是正文第一个词。

    2026-10-06 实测（`curl --resolve` 绕开本机网关后拿到真页面，
    跨 2019–2026 五个年份抽样，4/5 结构完全一致）：

        <div class="card-body acl-abstract">
          <h5 class=card-title>Abstract</h5><span>真正的摘要……</span>
        </div>

    ⚠⚠⚠ **夹具必须是真形态**。第一版夹具写的是
    「`Abstract` + 小写 `real abstract…`」——那是照着自己**想象的**页面写的，
    真页面里标签后面跟的是**大写句首**。于是判据红，而被测代码是对的。
    ⚠ 这就是「判据 FAIL 时先证构造对不对」那条：先证夹具命中了真页面形态，
      再怀疑被测代码。
    """
    body = "Although Large Language Models show strong potential for " \
           "zero-shot document ranking. " + ("content " * 60)
    html = ('<div class="card-body acl-abstract">'
            '<h5 class=card-title>Abstract</h5><span>%s</span></div>' % body)
    out = B._extract(html)
    assert not out.lower().startswith("abstract"), repr(out[:40])
    assert out.startswith("Although Large Language Models"), repr(out[:40])


def test_structural_removal_does_not_depend_on_next_letter_case():
    """⚠⚠⚠ **唯一能区分「结构移除」与「文本启发式」两条路径的判据。**

    为什么需要它：实测 13 篇 ACL，标签后面**全是**大写句首 ⇒
    两条路径在真实数据上结果**完全一致**，于是任何按真实形态写的夹具
    **都抓不到**结构移除被删掉（变异实测：关掉它，11 条仍全绿）。

    ⇒ 这条是**稳健性**判据，用的是**合成夹具**（标签后面接小写词），
      **不是**实测形态。别把它读成「实测发现有这种页面」。

    它钉的性质：按结构摘标签元素**不看后面首字母的大小写**。
    代价不对称——猜错会削掉真正文的头几个词（生产库内容损坏，
    `len >= MIN_ABSTRACT_CHARS` 抓不到），而按结构摘代价约等于零。
    """
    body = "reasoning differs from concrete reasoning. " + ("x" * 300)
    html = ('<div class="card-body acl-abstract">'
            '<h5 class=card-title>Abstract</h5><span>%s</span></div>' % body)
    out = B._extract(html)
    assert not out.lower().startswith("abstract"), repr(out[:40])
    assert out.startswith("reasoning differs"), repr(out[:40])


def test_label_element_with_real_content_is_not_removed():
    """⚠ 负控：**只摘内容恰好是 "Abstract" 的标题元素**。

    无差别摘掉任何 `<h5>` 就是在删正文 —— 而摘完长度仍可能 >200，
    下限检查抓不到。
    """
    body = ("This paper studies routing. " * 30)
    html = ('<div class="card-body acl-abstract">'
            '<h5 class=card-title>Keywords</h5><span>%s</span></div>' % body)
    out = B._extract(html)
    assert "Keywords" in out, repr(out[:60])


def test_bare_text_label_is_stripped_as_fallback():
    """⚠ 兜底路径：没有标签元素、直接以 ``Abstract`` 起头（后面是大写句首）。

    这条对应 `_is_label_word` —— **结构摘不到时**才轮到它。
    """
    body = "Abstract " + ("Real content begins here. " * 20)
    html = '<div class="card-body acl-abstract">%s</div>' % body
    out = B._extract(html)
    assert not out.lower().startswith("abstract"), repr(out[:40])
    assert out.startswith("Real content begins here"), repr(out[:40])


def test_body_starting_with_the_word_abstract_is_not_mangled():
    """⚠⚠ 负控：正文真的以 "Abstract reasoning" 开头时**不许**被削成
    "reasoning…" —— 那就是把内容改坏了，而长度检查抓不到。"""
    body = "Abstract reasoning differs from concrete reasoning. " + ("x" * 300)
    html = '<div id="abstract">%s</div>' % body
    out = B._extract(html)
    assert out.lower().startswith("abstract reasoning"), repr(out[:60])


# ═════════════ ⑥ --delay 在并发模式下也必须生效 ═════════════


def test_rate_limiter_spaces_calls_by_delay():
    """⚠⚠⚠ 节流器本体：连续 ``wait()`` 之间至少隔一个 ``delay``。

    实现是「预约下一个可用时刻」，拿锁只做算术、**不持锁 sleep** ——
    否则 N 个 worker 会排成队，把节流退化成串行。
    """
    import time as _t
    lim = B._RateLimiter(0.12)
    stamps = []
    for _ in range(4):
        lim.wait()
        stamps.append(_t.monotonic())
    gaps = [round(b - a, 3) for a, b in zip(stamps, stamps[1:])]
    assert all(g >= 0.10 for g in gaps), "间隔没被守住：%s" % gaps


def test_delay_is_honoured_under_concurrency(tmp_path, monkeypatch):
    """⚠⚠⚠ 端到端：**`--concurrency 4` 时 `--delay` 照样必须生效**。

    第一版写的是 `if args.concurrency <= 1 and args.delay: sleep(delay)`
    ⇒ 并发模式下**限速静默失效** —— 而 docstring 写着「默认每条之间
    0.6s」、`--help` 写着「间隔」。读文档的人以为还有节流，
    实际是 4 个 worker 不间断地打公开站点。

    ⚠ 这是**行为与承诺相反**，不是文档瑕疵：礼貌参数恰好在最需要的
    场景（并发抓全量）里不起作用。
    """
    p = tmp_path / "p3.db"
    _make_db(p, [("https://proceedings.mlr.press/v1/a%d.html" % i,)
                 for i in range(4)])
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("Z" * 400, ""))
    import time as _t
    t0 = _t.monotonic()
    rc = B.main(["--db", str(p), "--source", "mlr", "--apply",
                 "--backup-dir", str(tmp_path / "b3"),
                 "--concurrency", "4", "--delay", "0.25"])
    dt = _t.monotonic() - t0
    assert rc == 0
    # 4 个槽位、间隔 0.25s ⇒ 至少要跨过 3 个间隔 = 0.75s
    assert dt >= 0.70, \
        "并发模式下 --delay 没生效：4 条只用了 %.2fs（应 ≥0.75s）" % dt


def test_zero_delay_does_not_add_latency(tmp_path, monkeypatch):
    """⚠ 正控：``--delay 0`` 必须**真的不加等待**。

    否则「永远限速」也是一种错——那会让全量补摘要慢到没人愿意跑。
    """
    p = tmp_path / "p4.db"
    _make_db(p, [("https://proceedings.mlr.press/v1/b%d.html" % i,)
                 for i in range(4)])
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("Y" * 400, ""))
    import time as _t
    t0 = _t.monotonic()
    rc = B.main(["--db", str(p), "--source", "mlr", "--apply",
                 "--backup-dir", str(tmp_path / "b4"),
                 "--concurrency", "4", "--delay", "0"])
    dt = _t.monotonic() - t0
    assert rc == 0
    assert dt < 2.0, "--delay 0 却等了 %.2fs" % dt


# ═════════════ ⑦ 中途失败时已提交批次仍在库里 ═════════════


def test_interrupted_write_keeps_earlier_batches(tmp_path, monkeypatch):
    """⚠⚠⚠ 分批提交不是「性能优化」，是**中断后能不能续跑**。

    第一版把 6552 条全攒在内存里等**最后一次** `commit`，而 docstring
    写着「每条更新**逐条 commit**」——那句话当时是**假的**。

    ⚠⚠⚠ 这个缺陷是真被撞上的：第一次全量跑批被运行时回收，
      库里 **0/6552**，日志只有表头一行，**没有任何报错**。
      「跑完了」与「写进去了」在那套写法下**不是一回事**。

    ⚠ 用**真实 TRIGGER** 让第 3 行写入失败（不是 mock），
      这样「失败点之后的行没写」与「失败点之前的行还在」都能观测。
    """
    p = tmp_path / "p5.db"
    _make_db(p, [("https://proceedings.mlr.press/v1/c%d.html" % i,)
                 for i in range(5)])
    conn = sqlite3.connect(p)
    try:
        conn.execute("CREATE TRIGGER boom BEFORE UPDATE ON papers "
                     "WHEN old.id = 'p2' "
                     "BEGIN SELECT RAISE(ABORT, 'boom'); END;")
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("W" * 400, ""))
    monkeypatch.setattr(B, "WRITE_BATCH", 1)
    with pytest.raises(sqlite3.IntegrityError):
        B.main(["--db", str(p), "--source", "mlr", "--apply",
                "--backup-dir", str(tmp_path / "b5"), "--delay", "0"])

    conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    try:
        got = {pid: ab for pid, ab in
               conn.execute("SELECT id, abstract FROM papers")}
    finally:
        conn.close()
    assert got["p0"] == "W" * 400, "第 1 批没留在库里"
    assert got["p1"] == "W" * 400, "第 2 批没留在库里"
    assert not got["p2"], "失败的那行不该被写进去"
    assert not got["p3"] and not got["p4"], "失败点之后的行不该被写"


# ═════════════ ⑧ 本机 IPv6 路由不通时的自适应切换 ═════════════


@pytest.fixture()
def reset_ipv4_pref():
    """⚠ 必须复位：``_PREFER_IPV4`` 与 ``socket.getaddrinfo`` 都是**模块全局**，
    一次污染就会让后面的判据测到的不是它声称要测的东西。"""
    saved_flag = B._PREFER_IPV4
    saved_fn = B.socket.getaddrinfo
    B._PREFER_IPV4 = False
    B.socket.getaddrinfo = B._orig_getaddrinfo
    yield
    B._PREFER_IPV4 = saved_flag
    B.socket.getaddrinfo = saved_fn


_ABSTRACT_HTML = ('<div id="abstract">' + ("Real abstract body. " * 40)
                  + '</div>')


def test_tls_failure_switches_to_ipv4_and_retries(monkeypatch, reset_ipv4_pref):
    """⚠⚠⚠ 本机实测（2026-10-06）：**IPv6 路由是坏的**，三个源
    ``v6 → 000`` / ``v4 → 200``；而 ``getaddrinfo`` 把 **IPv6 排在前面**。

    ⚠ urllib **不会**自动回退：``create_connection`` 只在**建连**失败时
    试下一个地址，而实际是 **TCP 连上了、TLS 握手炸**
    （``UNEXPECTED_EOF_WHILE_READING``）——失败发生在它**返回之后**。
    ⇒ 不修的话，同一台机上 PMLR/ACL 能抓而 **CVF 一条都抓不到**，
    而那**不是站点差异，是排序运气**。
    """
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError(ssl.SSLError(
                1, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
        return io.BytesIO(_ABSTRACT_HTML.encode())

    monkeypatch.setattr(B.urllib.request, "urlopen", fake_urlopen)
    assert B.ipv4_preference_on() is False, "前置条件：开关必须是关的"
    txt, kind = B.fetch_abstract("https://example.org/x.html", 5, 0)
    assert kind == "" and txt, "自适应重试后应当拿到摘要"
    assert B.ipv4_preference_on() is True, "没切到 IPv4"
    assert len(calls) == 2, "应当是「失败一次 + 重试一次」，实际 %d 次" % len(calls)
    # ⚠ 关键：**不吃 retries**。retries=0 也能重试成功 ——
    #   因为这不是「对方暂时不可用」，是本机走了条不通的路。
    assert B.socket.getaddrinfo is not B._orig_getaddrinfo, "过滤器没装上"


def test_ipv4_filter_actually_drops_ipv6(monkeypatch, reset_ipv4_pref):
    """⚠⚠⚠ 过滤函数本身：装了之后必须**只剩 IPv4**。

    ⚠ 这条单独存在的原因：第一版只钉了「开关会翻」，
      而一个**没真过滤**的 `_getaddrinfo`（比如只设了开关没装函数）
      也能让上面那条变绿。

    ⚠⚠ **判据里不许有真实 DNS 查询**：仓库有守卫直接拒
      （`socket.gaierror: 测试里禁止解析外网域名`）——
      第一版就是写真域名，被守卫当场拦下。⇒ 打桩 `B._orig_getaddrinfo`。
    """
    import socket as _s

    def fake(host, port, family=0, type=0, proto=0, flags=0):
        return [(_s.AF_INET6, type, proto, "", ("::1", port, 0, 0)),
                (_s.AF_INET, type, proto, "", ("1.2.3.4", port, 0, 0))]

    monkeypatch.setattr(B, "_orig_getaddrinfo", fake)
    B.install_ipv4_preference()
    res = B._getaddrinfo("example.invalid", 443, type=_s.SOCK_STREAM)
    kinds = {r[0] for r in res}
    assert kinds == {_s.AF_INET}, "IPv6 没被滤掉：%s" % kinds


def test_prefer_ipv4_flag_installs_upfront(tmp_path, monkeypatch,
                                           reset_ipv4_pref):
    """⚠ 正控：``--prefer-ipv4`` 必须**一开始就装上**（不靠先失败一次）。"""
    p = tmp_path / "p6.db"
    _make_db(p, [("https://openaccess.thecvf.com/content/X/p.html",)])
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("V" * 400, ""))
    rc = B.main(["--db", str(p), "--source", "cvf", "--prefer-ipv4",
                 "--backup-dir", str(tmp_path / "b6"), "--delay", "0"])
    assert rc == 0
    assert B.ipv4_preference_on() is True, "--prefer-ipv4 没在启动时装上"


def test_ipv4_is_the_default_not_learned_by_failing(tmp_path, monkeypatch,
                                                   reset_ipv4_pref):
    """⚠⚠⚠ **默认就该是 IPv4**，而不是靠第一次失败去发现。

    IPv6 坏是**已实测确认**的事实（三源 ``v6`` 全 000 / ``v4`` 全 200），
    让程序每次靠失败去发现一个已知事实，等于**每轮白跑一条请求**。
    ⇒ 判据钉「不给任何参数，跑第一条之前 IPv4 已经装上」。
    """
    p = tmp_path / "p7.db"
    _make_db(p, [("https://openaccess.thecvf.com/content/X/q.html",)])
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("U" * 400, ""))
    assert B.ipv4_preference_on() is False, "前置条件：开关起点必须是关的"
    rc = B.main(["--db", str(p), "--source", "cvf",
                 "--backup-dir", str(tmp_path / "b7"), "--delay", "0"])
    assert rc == 0
    assert B.ipv4_preference_on() is True, \
        "默认没走 IPv4 ⇒ 第一条请求会白跑一轮才发现 IPv6 不通"


def test_no_prefer_ipv4_keeps_auto_discovery(tmp_path, monkeypatch,
                                             reset_ipv4_pref):
    """⚠ 正控：``--no-prefer-ipv4`` 必须真的**不预装**，
    留给「撞上失败再自适应」那条路。"""
    p = tmp_path / "p8.db"
    _make_db(p, [("https://openaccess.thecvf.com/content/X/r.html",)])
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("T" * 400, ""))
    rc = B.main(["--db", str(p), "--source", "cvf", "--no-prefer-ipv4",
                 "--backup-dir", str(tmp_path / "b8"), "--delay", "0"])
    assert rc == 0
    assert B.ipv4_preference_on() is False, "--no-prefer-ipv4 却预装了"


# ═════════════ ⑤ SQL 参数化 ═════════════


def test_source_filter_is_parameterized(db):
    """⚠ 第一版写成 `"url LIKE %%" + frag + "%%"` ⇒ SQLite 直接
    `near "%": syntax error`（实测脚本第一次跑就崩在这）。

    ⇒ 这里钉「换每个源都选得到行」，不是钉源码里有没有 `%s`。
    """
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        acl = B._pick_rows(conn, "aclanthology", False, None)
        mlr = B._pick_rows(conn, "mlr", False, None)
        cvf = B._pick_rows(conn, "cvf", False, None)
    finally:
        conn.close()
    assert [u for _, u in acl] == ["https://aclanthology.org/2026.acl-long.1/"]
    assert [u for _, u in mlr] == ["https://proceedings.mlr.press/v306/x.html"]
    assert [u for _, u in cvf] == [
        "https://openaccess.thecvf.com/content/CVPR2026/html/X.html"]


def test_limit_and_skip_filled_compose(tmp_path):
    """⚠ `--limit` 与 `--skip-filled` 同时用时必须是**两个条件都生效**。

    ⚠ 补完一轮后要 `--skip-filled` 续跑；只加 `--limit` 会重复抓已补过的
    （浪费对方带宽 + 覆盖已有摘要）。
    """
    p = tmp_path / "p2.db"
    urls = [("https://aclanthology.org/2026.x%d/" % i,) for i in range(5)]
    _make_db(p, urls, abstracts={"p0": "already", "p1": "also here"})
    conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    try:
        rows = B._pick_rows(conn, "aclanthology", True, 2)
    finally:
        conn.close()
    assert [pid for pid, _ in rows] == ["p2", "p3"], rows


def test_min_abstract_threshold_is_reused_from_probe():
    """⚠ 抓取脚本与探测脚本的**下限必须一致** ——
    否则同一个页面在两边一个判「抓到」一个判「没抓到」，
    两份报告的篇数对不上，且谁都说不清差在哪。"""
    from scripts.probes.probe_abstract_sources import MIN_ABSTRACT_CHARS as P_MIN
    assert B.MIN_ABSTRACT_CHARS == P_MIN, \
        f"两个脚本的下限不一致：backfill={B.MIN_ABSTRACT_CHARS} probe={P_MIN}"

# ═════════════ ⑨ 进度行必须**分开报**成功与失败 ═════════════


def test_progress_line_reports_success_and_failure_separately(tmp_path,
                                                             monkeypatch,
                                                             capsys):
    """⚠⚠⚠ 进度**数的是完成数**（成功+失败都算）。

    第一版打 `抓取 n/total`，于是网络断掉时它照样稳定爬到 4608/4608，
    **看起来像在正常推进**。2026-10-06 实测被这一行骗过：
    ACL 那轮 4608 条里只成功 4270，而「0.4 条/秒」被读成了「慢但在成功」。

    ⚠ 属于「没做」与「做了是 0」在输出上同形那一族：
      失败必须长得和成功不一样。
    """
    p = tmp_path / "p9.db"
    _make_db(p, [("https://proceedings.mlr.press/v1/z%d.html" % i,)
                 for i in range(120)])

    ok_urls = {"https://proceedings.mlr.press/v1/z0.html",
               "https://proceedings.mlr.press/v1/z1.html"}

    def flaky(url, timeout, retries):
        return ("K" * 400, "") if url in ok_urls else ("", "tls_blocked")

    monkeypatch.setattr(B, "fetch_abstract", flaky)
    # ⚠ 不给 --apply ⇒ dry-run，不写库（写库要用 fixture 里的临时库，
    #   但这里只验输出形状，dry-run 更安全）
    rc = B.main(["--db", str(p), "--source", "mlr", "--delay", "0"])
    assert rc == 0

    out = capsys.readouterr().out
    m = re.search(r"抓取 120/120 .*成功 (\d+) .*失败 (\d+)", out)
    assert m, "进度行里找不到「抓取 n/n … 成功 N … 失败 N」：\n" + out
    assert int(m.group(1)) == 2, "成功数算错：%s（应 2）" % m.group(1)
    assert int(m.group(2)) == 118, "失败数算错：%s（应 118）" % m.group(2)


def test_progress_line_would_hide_a_dead_source(tmp_path, monkeypatch, capsys):
    """⚠ 负控：把「成功/失败」两列去掉，这一条必须红。

    没有这条，上面那条可能是因为**恰好打对了字**而绿，
    而真实需求是「网络断了要一眼看出来」。
    """
    p = tmp_path / "p10.db"
    _make_db(p, [("https://proceedings.mlr.press/v1/y%d.html" % i,)
                 for i in range(120)])
    monkeypatch.setattr(B, "fetch_abstract",
                        lambda url, timeout, retries: ("", "tls_blocked"))
    rc = B.main(["--db", str(p), "--source", "mlr", "--delay", "0"])
    assert rc == 0
    out = capsys.readouterr().out
    # ⚠ 源全断时，**最后一行**必须明写失败 120。
    #   ⚠ 第一版用 `re.search` 匹配到的是**第一行**的「失败 100」
    #     （120 条会在 100 和 120 各打一次）—— 判据自己数错了，
    #     而产品行为其实是对的。⇒ 锚定最后一行。
    lines = [ln for ln in out.splitlines() if ln.strip().startswith("抓取 ")]
    assert lines, "一条进度行都没打：\n" + out
    last = lines[-1]
    m = re.search(r"抓取 120/120 .*成功 (\d+) .*失败 (\d+)", last)
    assert m, "最后一行没有「成功 N … 失败 N」：%s" % last
    assert int(m.group(1)) == 0, "源全断却报成功 %s" % m.group(1)
    assert int(m.group(2)) == 120, \
        "源全断却没有报「失败 120」——进度行又把失败藏起来了：%s" % last
