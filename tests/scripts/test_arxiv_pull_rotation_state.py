# -*- coding: utf-8 -*-
"""`tests/scripts/test_arxiv_pull_rotation_state.py` — 轮转游标的**接线**

## 为什么单独立一个文件（2026-10-12）

`tests/db/test_arxiv_sub_rotation.py` 验的是 `queries_from_library`
**给定** `recently_served` 时排得对不对。它**不**回答两个更要紧的问题：

1. 游标到底有没有被**写进状态文件**？
2. 下一轮到底有没有把它**读回来喂进派生**？

⚠ 这正是「键存在 ≠ 机制生效」那条：游标写进去了、派生函数也支持轮转，
但 `main()` 若是在派生**之后**才读状态（或压根没读），
那么每轮排序完全一样，饿死照旧 —— 而上面那份判据**照样全绿**。

⇒ 本文件走**真 CLI**（`--dry-run`，不联网不写库），
  只改状态文件里的 `served_labels`，看 `skipped` 的理由有没有从
  「按篇数排在后面」变成「让位」。这只能由**接线**解释。

## 判据强度说明

⚠ 全部 `--dry-run`：不联网、不写库、不碰真库与真状态。
⚠ 每条断言都配**排除对照**（同样命令、只是状态文件里没有游标），
  且对照的期望是「**恰好 0 条**」而不是「0 条也没关系」——
  期望为 0 的对照若场景里没有真判红，它就是恒绿的。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "arxiv_pull.py"

# ⚠ 标签直接从真 `FIELD_RULES` 取，不手打 ——
#   手打词表的判据测的是一个**不存在的库**（见 test_arxiv_pull.py 的教训）。
sys.path.insert(0, str(ROOT))
from db.arxiv_pull import FIELD_RULES, queries_from_library  # noqa: E402

_COUNTS = {r["label"]: 500 - 30 * i for i, r in enumerate(FIELD_RULES)}


def _lib(tmp_path):
    """造库并返回**路径**（`--db` 收的是路径，不是连接对象）。"""
    from db import connect
    path = str(tmp_path / "p.db")
    c = connect(path)
    n = 0
    for rule in FIELD_RULES:
        ax = rule.get("axis", "task")
        for _ in range(_COUNTS[rule["label"]]):
            n += 1
            c.execute(
                "INSERT INTO papers (id, title, source, meta_json) "
                "VALUES (?,?,'arxiv',?)",
                ("2600.%05dv1" % n, "T %d" % n,
                 json.dumps({"categories": {ax: [rule["label"]]}})))
    c.commit()
    c.close()
    return path


def _mod(tag="_ap_rot"):
    import importlib.util
    spec = importlib.util.spec_from_file_location(tag, str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules[tag] = m
    spec.loader.exec_module(m)
    return m


def _run(db, state):
    r = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--db", str(db),
         "--state", str(state), "--dry-run", "--json"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    # ⚠ `_log` 与 `--json` 打印**共用 stdout**，直接 `json.loads(整段)` 会炸
    #   （"Expecting ',' delimiter: line 1 column 6"）。从第一个「整行就是 `{`」
    #   的位置切出来，别去正则匹配 JSON 内容。
    lines = r.stdout.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == "{")
    return json.loads("\n".join(lines[start:]))


def _served_labels(db_path):
    from db import connect
    conn = connect(str(db_path))
    try:
        return [d["label"] for d in queries_from_library(conn)["derived"]]
    finally:
        conn.close()


# ── T1 游标必须写进状态文件 ─────────────────────────────────────────────

def test_T1_成功时游标写进状态且最新的在前(tmp_path):
    m = _mod()
    old = {"served_labels": ["A", "B"]}
    rep = {"ok": True, "ingest": {"papers": 3}, "errors": []}
    out = m._state_update(old, rep, str(tmp_path / "p.db"), served=["X", "Y"])
    assert out["served_labels"][:2] == ["X", "Y"], out["served_labels"]
    assert out["served_labels"][2:] == ["A", "B"], \
        "旧游标被覆盖了 ⇒ 一次之后历史就断了，轮转会退化"


def test_T2_失败不推进游标(tmp_path):
    """⚠ 失败（限流/网络）时那几条**并没有拿到新论文**，
    让它们留在队首下轮重试才对。若失败也推进游标，
    一次限流就会让这批方向**白等一整个轮转周期**。"""
    m = _mod("_ap_rot2")
    rep = {"ok": False, "ingest": {"papers": 0}, "errors": ["限流"]}
    out = m._state_update({"served_labels": ["A", "B"]}, rep,
                          str(tmp_path / "p.db"), served=["X", "Y"])
    assert out["served_labels"] == ["A", "B"], out["served_labels"]


def test_T3_不给served时状态文件形状不变(tmp_path):
    """旧调用方（`served` 默认 None）不能凭空多出 `served_labels`。"""
    m = _mod("_ap_rot3")
    rep = {"ok": True, "ingest": {"papers": 1}, "errors": []}
    out = m._state_update({}, rep, str(tmp_path / "p.db"))
    assert "served_labels" not in out, out


# ── T4/T5 接线：状态文件里的游标必须真的影响派生（+ 排除对照）────────────

def test_T4_状态里的游标必须被读回来喂进派生(tmp_path):
    """核心接线判据：游标在状态文件里 ⇒ 本轮**必须**让位。

    ⚠ 与 T5 配对读：同一个命令、同一座库，只差状态文件里有没有游标。
    「让位」条数从 0 变成 >0 ⇒ 这个差异**只能**由接线解释。
    """
    db = _lib(tmp_path)
    first = _served_labels(db)
    state = tmp_path / "st.json"
    state.write_text(json.dumps({"served_labels": first}), encoding="utf-8")

    out = _run(db, state)
    reasons = [s["reason"] for s in out["skipped"]]
    n_yield = sum("让位" in r for r in reasons)
    assert n_yield > 0, \
        f"状态里有游标，却一条都没让位 ⇒ 状态没被读回/没喂进派生：{out}"
    assert out["rotation"]["history"] == first, out["rotation"]


def test_T5_排除对照_状态无游标时让位条数恰好为零(tmp_path):
    """⚠ 期望写成「**恰好 0**」而不是「没有也行」——
    期望为 0 的对照，若场景里没有一条真判红，它就是**恒绿**的，
    判据整个崩溃时它同样给 0，永远不失败。"""
    db = _lib(tmp_path)
    state = tmp_path / "st.json"
    state.write_text(json.dumps({"last_result": "ok"}), encoding="utf-8")

    out = _run(db, state)
    reasons = [s["reason"] for s in out["skipped"]]
    n_yield = sum("让位" in r for r in reasons)
    assert n_yield == 0, \
        f"没有游标却出现了 {n_yield} 条「让位」：{reasons}"
    # ⚠ 配套断言第二口径：确保它**真的**跳过了东西，
    #   否则「压根没扫到」与「扫到了但判绿」分不开。
    assert out["skipped"], "一条都没跳过 ⇒ 上限没起作用，本对照无信息量"

# ─── `last_ok_at`：漏跑检测不能被失败运行掩盖（2026-10-14）────────────
#
# ⚠⚠⚠ **同一条纪律**：轮转游标只在成功时推进，`last_ok_at` 也该如此。
#   原来它无条件写当前时间 ⇒ 一次完全失败的运行（限流 → 0 篇）
#   会把「上次成功」说成「刚刚」。
#
# 危害不是抽象的：`scripts/papers/doctor_papers.py::_pull_state_health`
# 读 `last_ok_at` 算 `hours_since` 并判 `stale = hours > 20`
# ⇒ **失败运行把漏跑检测的时钟拨回零**，而漏跑检测正是那个函数
# 被加进来要抓的东西（它自己 :360 就写了「实测这一项本该报警」）。
# 真库活证据：两个字段差 **18 小时**。
#
# ⚠ 最后一条判据**端到端**打 doctor，而不是只打 `_state_update` ——
# ⚗ 只钉机制的话，将来有人把 `stale` 判据改松，机制还在、危害已经复活。

def _mod4(tag):
    """按 tag 单独加载 `scripts.arxiv_pull`，避免模块缓存串味。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "ap_" + tag, str(ROOT / "scripts" / "papers" / "arxiv_pull.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_T4_失败不刷新_last_ok_at(tmp_path):
    """⚠⚠ 本条是这次修复的核心：失败**不得**把「上次成功」说成「刚刚」。"""
    m = _mod4("t4")
    old_ts = "2026-10-13 17:16:58"
    old = {"last_ok_at": old_ts, "last_ok": 1791883018.9, "last_result": "ok"}
    rep = {"ok": False, "ingest": {"papers": 0}, "errors": ["限流"]}
    out = m._state_update(old, rep, str(tmp_path / "p.db"))
    assert out["last_ok_at"] == old_ts, (
        "失败运行把 last_ok_at 刷成了 %r ⇒ 漏跑检测的时钟被拨回零"
        % out["last_ok_at"])
    assert out["last_result"] == "failed"
    assert out["last_ok"] == 1791883018.9, "last_ok 也不该被失败覆盖"


def test_T5_成功才刷新_last_ok_at(tmp_path):
    """⚠ 负对照：成功时**必须**更新，否则这条判据就成了「永远不变」的恒绿。"""
    m = _mod4("t5")
    old = {"last_ok_at": "2026-10-13 17:16:58", "last_ok": 1791883018.9}
    rep = {"ok": True, "ingest": {"papers": 5}, "errors": []}
    out = m._state_update(old, rep, str(tmp_path / "p.db"))
    assert out["last_ok_at"] != "2026-10-13 17:16:58", "成功时没刷新 ⇒ 判据没牙齿"
    assert out["last_result"] == "ok"


def test_T6_首跑就失败时_last_ok_at_保持缺失(tmp_path):
    """⚠ 首跑失败 ⇒ 字段不存在。`doctor_papers.py:392-394` 正好据此报
    「没有 `last_ok_at` ⇒ **从来没成功过**」—— 那正是事实。
    ⚠ 若这里写个假时间戳，doctor 就会说「刚跑过」。"""
    m = _mod4("t6")
    rep = {"ok": False, "ingest": {"papers": 0}, "errors": ["限流"]}
    out = m._state_update({}, rep, str(tmp_path / "p.db"))
    assert not out.get("last_ok_at"), \
        "首跑失败不该凭空长出一个「上次成功」时间：%r" % out.get("last_ok_at")


def test_T7_端到端_失败运行不能把漏跑检测变绿(tmp_path):
    """⚠⚠ **端到端打 doctor**，不只打 `_state_update`。
    场景：真成功发生在 48 小时前，之后连着 3 次运行全被限流打掉。
    期望：doctor 仍判 stale。修复前会判「3 小时前刚跑过」⇒ 绿。"""
    import datetime as dt
    import scripts.papers.doctor_papers as dp

    state = tmp_path / "arxiv_pull_state.json"
    good = dt.datetime.now() - dt.timedelta(hours=48)
    m = _mod4("t7")
    st = m._state_update({}, {"ok": True, "ingest": {"papers": 7}, "errors": []},
                     str(tmp_path / "p.db"))
    st["last_ok_at"] = good.strftime("%Y-%m-%d %H:%M:%S")
    st["last_ok"] = good.timestamp()
    for _ in range(3):                      # 连着 3 次限流失败
        st = m._state_update(st, {"ok": False, "ingest": {"papers": 0},
                                  "errors": ["限流"]}, str(tmp_path / "p.db"))
    state.write_text(json.dumps(st), encoding="utf-8")

    info = dp._pull_state(state_path=str(state))
    assert info["present"], info
    assert info["stale"] is True, (
        "48 小时前成功过、之后 3 次全被限流，doctor 却判不 stale："
        "hours_since=%r last_ok_at=%r ⇒ 失败运行把时钟拨回来了"
        % (info.get("hours_since"), info.get("last_ok_at")))
    assert info["hours_since"] > 40


# ─── `last_fulltext`：全文腿的成败必须落盘，且「没测」≠「测到 0」（2026-10-14）──
#
# ⚠⚠ **为什么这条是「能不能抬 max_results」的唯一判据**：
#   `db/arxiv_pull.py:330` 的 `fulltext_limit=None`（无上限）⇒ 每篇都下 PDF，
#   429 时每篇 4 请求 + 35 秒退避 ⇒ 召回 ×2.5 = PDF 下载 ×2.5。
#   ⚗ 这个数看不见的时候抬上限 = 盲改。
#
# ⚠⚠⚴ **判据的真正难点不是「有没有落盘」，而是「没测」与「测到 0」能不能分辨**：
#   `report["fulltext"]` 不存在的三种原因（`--no-fulltext` / 这轮没抓到论文 /
#   `download_fulltext=False`）都必须落成 **`None`**；
#   而**四个数全是 0**（跑了但一篇都没成）是**真实观测**，必须落成 **dict**。
#   ⚗ 这两件事在字面上完全一样 —— 与「漏跑检测被失败运行掩盖」同一族病：
#     把「不知道」写成「零」。
#   ⇒ 下面 T9 与 T10 必须**分别**存在，少一条这个区分就没被钉住。
def _rep(**kw):
    r = {"ok": True, "ingest": {"papers": 0}, "errors": []}
    r.update(kw)
    return r


def _prod_rep(**kw):
    """**按生产形状**造的 report。

    ⚠⚠⚠ 为什么不能一直用 `_rep()`：它的默认**没有 `fulltext` 键**，
    而生产端 `db/arxiv_pull.py:421` 初始化 report 时就带 `"fulltext": {}`
    ⇒ **这个键永远存在**（`--no-fulltext`、一条新论文都没拉到早退，
    全都停在 `{}` 这个形状上）。

    ⚗ 于是 T1–T12 测的全是「键不存在」这条**生产里根本不发生**的路径，
    而真正的生产形状（空 dict）**一条判据都没有** ——
    2026-10-15 那个缺陷（空 dict 被原样落盘 ⇒ `status` 打出
    「⚠ 观测字段缺失或非数值」）就是这么漏过去的。

    ⚠ 教训与「量生产行为必须量代码真正发出的那个」同族：
    **夹具的形状必须贴生产，否则判据量的是一个不存在的世界。**
    """
    r = {
        "subscription": None,
        "queries": [], "fetched": 0, "new_count": 0,
        "fulltext": {}, "ingest": {}, "ok": False, "errors": [],
        "rejected": [],
    }
    r.update(kw)
    return r


def test_T13_空汇总必须归一成None_否则status会打出观测字段缺失(tmp_path):
    """⚠⚠⚠ 生产里「这条腿压根没跑」长这样：`report["fulltext"] == {}`。

    若把它原样落盘，`cmd_status` 走的是「字段缺失」分支，打出
    `全文腿：⚠ 观测字段缺失或非数值（…）⇒ 不折算，原始值 {}`
    ⇒ 把**完全正常的结局**报成异常。

    ⚠ 为什么这条特别要紧：当前状态文件是 `last_result=failed / last_new=0`，
    ⇒ **最可能拿到数据的下一轮恰好会踩这个坑**，而那一轮本该告诉我们
    「arXiv 限流 → 全文腿压根没轮到」—— 报成异常就把这个结论盖掉了。
    """
    m = _mod4("t13")
    out = m._state_update(
        {}, _prod_rep(fetched=0, errors=["一条新论文都没拉到"]),
        str(tmp_path / "p.db"))
    assert "last_fulltext" in out, "连键都没写进去"
    assert out["last_fulltext"] is None, (
        "空的 fulltext 汇总被原样落盘 ⇒ status 会打「观测字段缺失」这种"
        "把正常结局说成异常的假警报：%r" % (out["last_fulltext"],))


def test_T14_四个键全零是观测_绝不能归一成None(tmp_path):
    """反向的坑：`{attempted:0, downloaded:0, cached:0, failed:0}` 是
    **观测**（跑了、被 429 打死），不是「没跑」。

    ⛔ 折成 `None` 就把「压测出问题了」说成「这轮没事」——
    问题不会消失，只会从报告里消失。而这正是这一整轮观测窗口
    **要回答的那个问题**。
    """
    m = _mod4("t14")
    zero = {"attempted": 0, "downloaded": 0, "cached": 0, "failed": 0}
    out = m._state_update({}, _prod_rep(fulltext=zero, fetched=12),
                          str(tmp_path / "p.db"))
    assert out["last_fulltext"] == zero, (
        "全零被当成「没跑」了 ⇒ 被 429 打死这一轮会显示成「本轮没跑」，"
        "压测出的问题会凭空消失：%r" % (out["last_fulltext"],))


def test_T15_非空但缺键的畸形汇总不许被当成没跑(tmp_path):
    """上游写出了**非空**但字段不全的 dict ⇒ 必须原样保留。

    ⚗ 判成「没跑」就是把「上游畸形」说成「本轮没跑」，
    于是没人会去查上游出了什么问题。
    ⇒ 交给 `cmd_status` 的「字段缺失」分支去报异常，那才是它该去的地方。
    """
    m = _mod4("t15")
    odd = {"attempted": 5}
    out = m._state_update({}, _prod_rep(fulltext=odd, fetched=5),
                          str(tmp_path / "p.db"))
    assert out["last_fulltext"] == odd, (
        "畸形汇总被归一成 None ⇒ 上游的问题被藏起来：%r"
        % (out["last_fulltext"],))


def test_T8_全文汇总原样落盘(tmp_path):
    m = _mod4("t8")
    ft = {"attempted": 37, "downloaded": 20, "cached": 14, "failed": 3}
    out = m._state_update({}, _rep(fulltext=ft), str(tmp_path / "p.db"))
    assert out["last_fulltext"] == ft, (
        "全文腿的成败没落盘或被改写 ⇒ 事后查不到「试了几篇/成了几篇」，"
        "而这正是判断能不能抬 max_results 的唯一依据：%r" % (out.get("last_fulltext"),))


def test_T9_本轮没跑全文腿时必须落None而不是零(tmp_path):
    """⚠⚠ `--no-fulltext` / 没抓到论文 / `download_fulltext=False`
    ⇒ 本轮**压根没测这条腿**。落成 `{"attempted": 0}` 会被读成
    「测了，一篇都没成」⇒ 而那是两件完全不同的事。"""
    m = _mod4("t9")
    for kw, why in (({}, "report 里没有 fulltext 键"),
                    ({"fulltext": None}, "fulltext 显式为 None")):
        out = m._state_update({}, _rep(**kw), str(tmp_path / "p.db"))
        assert out["last_fulltext"] is None, (
            "「%s」被写成了 %r ⇒ 把「本轮没测」说成了「测到 0」"
            % (why, out["last_fulltext"]))


def test_T10_测到了但全是零必须仍然是dict(tmp_path):
    """⚠⚠ **本条是 T9 的对偶**，少它就分不出「没测」与「测到 0」。

    真实场景：夜间任务真跑了全文腿，但 429 命中第 0 篇就全灭
    ⇒ `attempted=0, downloaded=0, cached=0, failed=0`。
    ⚗ 那个 `attempted=0` 是**观测**（真跑了、被限流打死），不是「没测」。
    落成 `None` 会把「压测出问题了」变成「这轮没跑」，问题就消失了。"""
    m = _mod4("t10")
    ft = {"attempted": 0, "downloaded": 0, "cached": 0, "failed": 0}
    out = m._state_update({}, _rep(fulltext=ft), str(tmp_path / "p.db"))
    assert isinstance(out["last_fulltext"], dict), (
        "全零是**观测结果**，被当成「没测」抹成 %r ⇒ "
        "『被限流打死』与『压根没跑』在状态里长得一样，问题会消失"
        % (out["last_fulltext"],))
    assert out["last_fulltext"] == ft, out["last_fulltext"]


def test_T11_端到端_落到JSON里两种形状仍可分辨(tmp_path):
    """⚠ 写盘再读回：JSON 的 `null` 与 `{}` 是两回事，
    必须在**真实文件**上还能分辨 —— 只钉内存里的 dict 等于没钉序列化。"""
    m = _mod4("t11")
    path = tmp_path / "state.json"
    ft = {"attempted": 0, "downloaded": 0, "cached": 0, "failed": 0}

    m._write_state(path, m._state_update({}, _rep(fulltext=ft), "p.db"))
    assert json.loads(path.read_text(encoding="utf-8"))["last_fulltext"] == ft

    m._write_state(path, m._state_update({}, _rep(), "p.db"))
    assert json.loads(path.read_text(encoding="utf-8"))["last_fulltext"] is None
    # ⚠ 文本层面也要对得上：`null` 与 `{}` 在文件里是不同的字面量
    assert '"last_fulltext": null' in path.read_text(encoding="utf-8")


def test_T12_端到端走main真的把全文汇总写进状态文件(tmp_path, monkeypatch):
    """⚠⚠⚠ **补一个一直缺着的接线判据**：到本轮为止，
    没有任何判据验证过「`main()` 到底会不会写状态文件」——
    T1–T11 全都直接调 `_state_update`。
    ⚗ 于是「`_state_update` 里写对了，但 `main()` 压根没调用它」
    这个失效模式**判据一个都抓不住**，而那正是「落盘」这个需求的全部。

    ⚠ `run_pull` 换成假的：真实那条会联网，判据不能依赖外网。
    ⚠ `--queries` 分支不读旧状态、也不动轮转游标，隔离得最干净。
    """
    m = _mod4("t12")
    db = _lib(tmp_path)
    state = tmp_path / "st.json"
    ft = {"attempted": 12, "downloaded": 9, "cached": 1, "failed": 2}
    fake = {"ok": True, "fetched": 12, "notes": [], "errors": [], "fulltext": ft,
            "ingest": {"papers": 4, "updated": 0, "chunks": 40, "skipped": 0}}
    monkeypatch.setattr(m, "run_pull", lambda *a, **k: fake)
    monkeypatch.setattr(sys, "argv",
                        ["arxiv_pull.py", "--db", str(db), "--state", str(state),
                         "--queries", "chain of thought"])
    assert m.main() == 0, "main() 没返回 0"

    got = json.loads(state.read_text(encoding="utf-8"))
    assert got["last_result"] == "ok", got
    assert got["last_fulltext"] == ft, (
        "main() 跑完了，状态文件里却没有全文腿的成败 ⇒ "
        "「落盘」只落在 `_state_update` 里、没接到 main 的那条路上：%r"
        % (got.get("last_fulltext"),))


def test_scheduled_run_saves_its_own_import_split(tmp_path):
    from core import pull_state

    m = _mod4("indexed-receipt")
    previous = {"last_new": 2, "last_source": "gui",
                "last_body_split": {"with_fulltext": 2, "abstract_only": 0}}
    report = {
        "ok": True, "errors": [],
        "ingest": {"papers": 2, "added_ids": ["new-abstract", "new-brief"],
                   "indexed_content": {"new-abstract": "abstract_only",
                                       "new-brief": "metadata_only", "old-update": "fulltext"}},
        "fulltext": {"attempted": 1, "downloaded": 1, "cached": 0, "failed": 0},
    }
    path = tmp_path / "arxiv_pull_state.json"
    m._write_state(path, m._state_update(previous, report, "papers.db"))
    current = m._read_state(path)
    assert current["last_source"] == "cli"
    assert current["last_body_split"] == {"with_fulltext": 0, "abstract_only": 1, "metadata_only": 1}
    assert pull_state.body_split(current) == (0, 1)
    assert current["last_fulltext"] == report["fulltext"]
