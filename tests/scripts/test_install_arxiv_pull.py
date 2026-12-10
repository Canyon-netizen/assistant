# -*- coding: utf-8 -*-
"""`scripts/papers/install_arxiv_pull.py` 的**凌晨契约**判据。

## 为什么要有这个文件（2026-10-07 实测）

`build_plist` 的 `EnvironmentVariables` 原先只有 `PATH` 与
`PYTHONDONTWRITEBYTECODE`，而 `indexer/pipeline._embed` 认的是
**`PAPER_EMBED_URL`**：

    ⇒ 用户 `export PAPER_EMBED_URL=…` 之后装的，凌晨那个点**看不到**。
    ⇒ 落回默认 11434 —— 本机 Metal 为 NULL，那个后端是死的。
    ⇒ 每批都降级成「只入 chunks、不写向量」，而整轮 rc=0、日志写「✅ 完成」。

降级本身是对的（`db/arxiv_source.py` 自 7038c82 起会出声报），
但**装的时候把它落到纸上**是另一回事 —— 这正是本文件被测的那个脚本
自己在 `_check_python` 注释里写的事：「装的时候一切正常，
凌晨失败时没人看日志」。

## 判据强度说明

这里**不**判「embedding 端点通不通」—— 那取决于当时有没有服务在跑，
属于运行环境。这里判的是**契约有没有落到 plist 里**，
外加「探不通时不能把安装拦下来」（降级是合法策略）。
"""
from __future__ import annotations

import importlib.util
import json
import ast
import os
import plistlib
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "install_arxiv_pull.py"


def _mod():
    spec = importlib.util.spec_from_file_location("_iap_mod", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_iap_mod"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def up():
    srv = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = "http://127.0.0.1:%d" % srv.server_address[1]
    yield srv
    srv.shutdown()
    srv.server_close()


# ─────────── 端点必须落到 plist 里 ───────────

def test_I1_指定端点必须进plist():
    m = _mod()
    p = m.build_plist(2, 30, "/usr/bin/python3", "", "http://127.0.0.1:11450")
    assert p["EnvironmentVariables"]["PAPER_EMBED_URL"] == \
        "http://127.0.0.1:11450", p["EnvironmentVariables"]


def test_I2_没指定就不得凭空造一个():
    m = _mod()
    p = m.build_plist(2, 30, "/usr/bin/python3")
    assert "PAPER_EMBED_URL" not in p["EnvironmentVariables"], p["EnvironmentVariables"]


def test_I3_空串等价于没指定():
    m = _mod()
    p = m.build_plist(2, 30, "/usr/bin/python3", "", "")
    assert "PAPER_EMBED_URL" not in p["EnvironmentVariables"]


def test_I4_加了新键不能把PATH弄丢():
    """PATH 是这个 plist 唯一的救命稻草 —— 开机时 launchd 给的极短。"""
    m = _mod()
    p = m.build_plist(2, 30, "/usr/bin/python3", "", "http://x:1")
    assert p["EnvironmentVariables"].get("PATH"), p["EnvironmentVariables"]
    assert p["EnvironmentVariables"].get("PYTHONDONTWRITEBYTECODE") == "1"


def test_I5_不能动原有的凌晨参数():
    """这几条是本任务能跑起来的前提，改坏了没人看日志。"""
    m = _mod()
    p = m.build_plist(2, 30, "/usr/bin/python3", "--max-subs 14",
                      "http://x:1")
    assert "--if-due" in p["ProgramArguments"], p["ProgramArguments"]
    assert "--max-subs" in p["ProgramArguments"], p["ProgramArguments"]
    assert p["StartCalendarInterval"] == {"Hour": 2, "Minute": 30}
    assert p["RunAtLoad"] is True
    assert p["WorkingDirectory"] == str(m._REPO)


# ─────────── 探端点：只报告，不拦安装 ───────────

def test_I6_没配端点要说出后果(up):
    m = _mod()
    out = "\n".join(m._probe_embed(""))
    assert "没配" in out, out
    assert "不写向量" in out, "必须说清后果，而不是只说『没配』"


def test_I7_端点可达时报可达(up):
    m = _mod()
    out = "\n".join(m._probe_embed(up.url))
    assert "可达" in out and "✗" not in out, out


def test_I8_端点不可达时不抛且说清():
    """关着的端口 —— 探不通是常态，**不能**把安装拦下来。"""
    m = _mod()
    out = "\n".join(m._probe_embed("http://127.0.0.1:1"))
    assert "不可达" in out, out
    assert "不写向量" in out, out


def test_I9_安装时的自证报告里必须含embedding那一行(tmp_path, monkeypatch, capsys):
    """⚠ 这条必须**真调 `cmd_install`**，不能自己拼一遍那两个函数去断言。

    初版就是这么写的（`_check_python(...) + _probe_embed(...)`），
    结果变异台架 Q10「自证报告里不再带 embedding 那一行」**打不红** ——
    判据压根没走 `cmd_install`，那个变异对它完全不可见。
    ⇒ 「判据声称强于它实际验的」的又一例，已改。

    落盘路径重定向到 tmp，绝不碰真的 `~/Library/LaunchAgents`。
    """
    m = _mod()
    monkeypatch.setattr(m, "PLIST_PATH", tmp_path / "x.plist")
    monkeypatch.setattr(m, "_find_launchctl", lambda: "launchctl")
    calls = []

    def run(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(m, "subprocess", SimpleNamespace(run=run))

    class _A:
        hour, minute = 2, 30
        extra = ""
        embed_url = "http://127.0.0.1:1"
        allow_missing = True

    assert m.cmd_install(_A()) == 0
    assert calls == [
        ["launchctl", "unload", str(m.PLIST_PATH)],
        ["launchctl", "load", str(m.PLIST_PATH)],
    ]
    out = capsys.readouterr().out
    assert "embedding" in out, out
    # 探不通也要说清后果，不能只说个「不可达」就完事
    assert "不写向量" in out, out


@pytest.mark.parametrize("action", ["install", "uninstall"])
def test_没有_launchctl_时管理命令保留本地配置(action, tmp_path, monkeypatch, capsys):
    m = _mod()
    plist = tmp_path / "LaunchAgents" / "x.plist"
    if action == "uninstall":
        plist.parent.mkdir()
        plist.write_bytes(plistlib.dumps({"Label": "test.arxiv-pull"}))
    original = plist.read_bytes() if plist.exists() else None
    monkeypatch.setattr(m, "PLIST_PATH", plist)
    monkeypatch.setattr(m, "shutil", SimpleNamespace(which=lambda _command: None))
    monkeypatch.setattr(sys, "argv", ["install_arxiv_pull.py", action])

    assert m.main() == 1
    if original is None:
        assert not plist.parent.exists()
    else:
        assert plist.read_bytes() == original
    assert "找不到 launchctl" in capsys.readouterr().err


@pytest.mark.parametrize("has_plist", [False, True])
def test_没有_launchctl_时仍可查看拉取历史和手动判定(has_plist, tmp_path, monkeypatch, capsys):
    m = _mod()
    plist = tmp_path / "x.plist"
    if has_plist:
        plist.write_bytes(plistlib.dumps({
            "EnvironmentVariables": {"PAPER_EMBED_URL": "http://127.0.0.1:9"},
        }))
    monkeypatch.setattr(m, "PLIST_PATH", plist)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    state = {
        "last_ok_at": "离线样例",
        "last_ok": time.time() - 24 * 3600,
        "last_result": "ok",
        "last_new": 7,
        "db": str(tmp_path / "papers.db"),
        "last_fulltext": None,
    }
    (tmp_path / "arxiv_pull_state.json").write_text(json.dumps(state), encoding="utf-8")

    def run(command, **_kwargs):
        assert command == ["launchctl", "list", m.LABEL]
        raise FileNotFoundError("launchctl")

    monkeypatch.setattr(m, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(sys, "argv", ["install_arxiv_pull.py", "status"])
    assert m.main() == 0

    out = capsys.readouterr().out
    assert "无法运行 launchctl" in out
    assert "新增 7 篇" in out
    assert "全文腿：本轮没跑" in out
    assert "现在**该跑**" in out
    if has_plist:
        assert "自动任务状态无法确认" in out
        assert "没有任何自动任务" not in out
    else:
        assert "没有任何自动任务" in out


# ─────────── status 必须回答「现在该不该跑」（D 组）───────────
#
# ⚠⚠ 这组判据钉的是**性质**，不是某个函数名：
#     「`cmd_status` 的答案 == `--if-due` 的答案」。
#
#   为什么不能只断言 status 的文案：status 若自己重算一份「过期了没」，
#   它与 `--if-due` 就会**静默漂移** —— 而 status 恰恰是**装 launchd 前
#   的唯一入口**。漂了以后用户看到的是「上次 ok，新增 51 篇，一切正常」，
#   而自动触发其实早已该跑了（2026-10-10 实测：距上次成功 21.3 小时
#   > 20 小时阈值，`--if-due` 会拉，而 status 一个字都不提）。
#   这与「端点自己拼字符串而不调 `resolve_embed_url()`」是同一族的病。
#
#   ⇒ 所以每条都用**同一份 fixture 状态**分别问 status 与 `_due`，
#     答案不同即判红 —— 漂移当场被抓，不靠人读文案。
#
# 2026-10-10 实测背景：真库 `last_ok_at = 2026-10-09 11:34:59`，
# 而当时已 2026-10-10 08:50 ⇒ **21.3 小时**，`_due` 判「该跑」，
# 而 status 只打印了「上次：…（ok，新增 51 篇）」。

MIN_HOURS = 20.0
SAME_DB = object()          # 哨兵：状态里的 db 就是要比较的那个库


def _ap_mod():
    """加载 `scripts/papers/arxiv_pull.py`（`_due` 的家）。"""
    spec = importlib.util.spec_from_file_location(
        "_ap_mod_d", str(ROOT / "scripts" / "papers" / "arxiv_pull.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_ap_mod_d"] = m
    spec.loader.exec_module(m)
    return m


def _scrub(txt):
    """把**绝对路径整段**抹成 `<PATH>`，再交给任何 `in` 断言。

    ⚠⚠⚠ 不抹会**恒绿**，而这次是真的踩到了（不是假想）：

    pytest 的 `tmp_path` 目录名**就是测试函数名**，而 `cmd_status` 印的是
    state 文件的**绝对路径** ⇒ 路径会把函数名里的字样带进输出。实测：

        txt='… 上次：**还没跑过**（…/pytest-111/test_D8_还没跑过_status必须说该跑0/…）'

    断言「该跑」在不在，被**路径**满足了，而 status 一个字都没说 ⇒ D8 恒绿；
    同一批里 D1–D7 之所以能红，**纯粹是它们的函数名里碰巧没有那两个字**
    —— 那种红没有分辨力，改个名字就会一起变绿。

    ⇒ 与「`not in` 侧的静默判据变恒绿」「真库那段替 fixture 满足断言」
      是同一族：**判据的断言对象被非被测内容满足了**。
    """
    return re.sub(r"/[^\s）)、，。]+", "<PATH>", txt)


def _verdict(txt):
    """从 status 输出里取出它的结论：`True`=该跑 `False`=还早 `None`=没说。

    ⚠ 用包含而非相等，容忍「该跑」→「现在该跑」这类措辞；
      但**「必须能分辨出结论」本身是契约**，分辨不出就是 `None` 判红。
    """
    txt = _scrub(txt)
    if "还早" in txt:
        return False
    if "该跑" in txt:
        return True
    return None


def _line_with(txt, needle):
    """取出含 `needle` 的**那一行**（已 scrub）。

    ⚠ D9 的教训在这里要再走一步：D9 只查「该跑」那一支，于是「还早」支
      的量词**没人守**（变异台架 M2 打不动 D 组，实测）。
      而整行里 `reason` 本身就含「小时」（`距上次成功 5.0 小时`），
      所以只按行切**还不够** —— 必须再切到冒号前面。
      ⇒ 用 `_head_of_due_line`。
    """
    for ln in _scrub(txt).splitlines():
        if needle in ln:
            return ln
    return ""


def _head_of_due_line(txt, needle):
    """判定那一行的**冒号前缀** —— 也就是「量词/数字」实际待的地方。

    ⚠⚠ 为什么必须切到冒号：`_print_due_verdict` 印的是
        `**还早 %.1f 小时**：距上次成功 %.1f 小时（阈值 %.0f 小时）`
      ⇒ 整行里「小时」出现 **3 次**，其中 2 次在 `reason` 里。
      删掉前缀的量词后 `reason` 照样供上一个「小时」⇒
      「整行里有小时」这条断言**恒绿**，打不动 M2。
    """
    ln = _line_with(txt, needle)
    return ln.split("：")[0] if ln else ""


def _both(monkeypatch, capsys, tmp_path, age_h=None, state_db=SAME_DB,
          omit_db=False, min_hours=MIN_HOURS, with_attr=True,
          plist_min_hours=None):
    """跑一遍 `cmd_status` 与 `_due`，两者**共享同一份 fixture 状态**。

    返回 `(status 输出, _due 的返回值)`。
    """
    import core.paths as cpaths
    monkeypatch.setattr(cpaths, "data_path",
                        lambda *parts: tmp_path.joinpath(*parts), raising=True)

    db = tmp_path / "papers.db"
    if age_h is not None or not omit_db:
        st = {"last_result": "ok"}
        if age_h is not None:
            st["last_ok"] = time.time() - age_h * 3600.0
        if not omit_db:
            st["db"] = str(db) if state_db is SAME_DB else state_db
        (tmp_path / "arxiv_pull_state.json").write_text(
            json.dumps(st), encoding="utf-8")

    m = _mod()

    if plist_min_hours is not None:
        # ⚠ 造一个**真的装着 --min-hours 的 plist**，让 status 侧走
        #   `_scheduled_min_hours` 的第二条分支（读 plist）。
        #   D10 一直只走第一条分支（args.min_hours）⇒ 变异台架 M4 打不动。
        pp = tmp_path / "x.plist"
        pp.write_bytes(plistlib.dumps({"ProgramArguments": [
            "/usr/bin/python3", "arxiv_pull.py", "--if-due",
            "--min-hours", str(plist_min_hours)]}))
        monkeypatch.setattr(m, "PLIST_PATH", pp, raising=True)

    class _A:
        pass
    a = _A()
    # with_attr=False 模拟**真实 CLI**：install_arxiv_pull.py 的 argparse
    # 没有 --min-hours。2026-10-10 实测：判据一直喂了这个属性，
    # 真跑时 getattr(args,'min_hours',None) 返回 None -> age_h>=None 抛
    # TypeError -> 被 except 降级成「判定不了」，而 19 条判据全绿。
    if with_attr:
        a.min_hours = min_hours
    m.cmd_status(a)
    txt = capsys.readouterr().out

    ap = _ap_mod()

    class _B:
        pass
    b = _B()
    # ⚠ 走 plist 那条时，`_due` 侧必须喂**同一个**阈值（8），否则本条
    #   测的是「20 vs 20」而不是「plist 里的 8 有没有被采纳」——
    #   那样即使 plist 被完全忽略，`_due` 也会跟着用 20 而「一致」。
    b.min_hours = plist_min_hours if plist_min_hours is not None else min_hours
    b.state = ""
    due = ap._due(b, str(db))
    capsys.readouterr()          # `_due` 会 `_log`，别混进 status 的输出
    return txt, due


def _assert_agrees(txt, due, why):
    """判红的三条子句：D 组全部判据共用的那一条「同答案」契约。"""
    v = _verdict(txt)
    assert v is not None, \
        "status 必须让人一眼看出该不该跑（%s），实际输出里既无「该跑」也无「还早」：\n%s" % (why, txt)
    assert v is due, \
        "status 与 --if-due 给了**不同**答案（status=%s，--if-due=%s；%s）" % (v, due, why)


def test_D1_过期21小时_status必须说该跑(monkeypatch, capsys, tmp_path):
    """2026-10-10 真库的实况：21.3 小时 > 20 小时 ⇒ 该跑。"""
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=21.3)
    assert due is True, "fixture 自检：21.3 小时就该跑"
    _assert_agrees(txt, due, "距上次成功 21.3 小时")


def test_D2_过期25小时_status必须说该跑(monkeypatch, capsys, tmp_path):
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=25.0)
    assert due is True
    _assert_agrees(txt, due, "距上次成功 25 小时")


def test_D3_才过5小时_status必须说还早(monkeypatch, capsys, tmp_path):
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=5.0)
    assert due is False, "fixture 自检：5 小时不该跑"
    _assert_agrees(txt, due, "距上次成功 5 小时")


def test_D4_阈值内侧_19_5小时不跑(monkeypatch, capsys, tmp_path):
    """边界内侧 —— 差 0.5 小时就不该跑，不能四舍五入成「该跑」。"""
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=19.5)
    assert due is False
    _assert_agrees(txt, due, "距上次成功 19.5 小时")


def test_D5_阈值外侧_20_5小时要跑(monkeypatch, capsys, tmp_path):
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=20.5)
    assert due is True
    _assert_agrees(txt, due, "距上次成功 20.5 小时")


def test_D6_老状态没有db键按该跑(monkeypatch, capsys, tmp_path):
    """`_due` 的既有契约：不知道那次成功是哪个库的 ⇒ 宁可多跑。"""
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=1.0, omit_db=True)
    assert due is True, "fixture 自检：没 db 键就该跑"
    _assert_agrees(txt, due, "老状态没有 db 键")


def test_D7_状态记的是另一个库按该跑(monkeypatch, capsys, tmp_path):
    """副本库的成功时间压住真库 —— 2026-10-07 踩死过的那一条。"""
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=0.02,
                     state_db="/tmp/某个一次性副本.db")
    assert due is True, "fixture 自检：库对不上就该跑"
    _assert_agrees(txt, due, "状态记的是另一个库")


def test_D8_还没跑过_status必须说该跑(monkeypatch, capsys, tmp_path):
    """连 state 文件都没有（`age_h=None` 且无 db 键 ⇒ 不写文件）。"""
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=None, omit_db=True)
    assert not (tmp_path / "arxiv_pull_state.json").exists()
    assert due is True, "fixture 自检：没跑过就该跑"
    _assert_agrees(txt, due, "还没跑过")


def test_D9_必须报出距上次成功的小时数(monkeypatch, capsys, tmp_path):
    """⚠ 只说「该跑」不够 —— 用户得知道**超了多久**才知道要不要现在手动跑。"""
    txt, _due = _both(monkeypatch, capsys, tmp_path, age_h=21.3)
    clean = _scrub(txt)
    # ⚠ 断言前必须先抹路径：`pytest-111` 里就有 `1`，而 tmp_path 目录名
    #   是函数名 —— 不抹的话「小时数对不对」会被路径喂成恒绿。
    assert "小时" in clean, "必须报出「距上次成功 X 小时」：\n%s" % txt
    assert "21" in clean, "小时数应与 fixture 同量级（21.3）：\n%s" % txt


def test_D10_阈值必须跟着调度参数走(monkeypatch, capsys, tmp_path):
    """`--min-hours` 不是常量：改成 2 小时后，3 小时前就该跑。"""
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=3.0, min_hours=2.0)
    assert due is True, "fixture 自检：阈值 2 小时、3 小时前 ⇒ 该跑"
    _assert_agrees(txt, due, "阈值 2 小时、距上次成功 3 小时")


def test_D11_真实CLI没有min_hours属性也必须给结论(monkeypatch, capsys, tmp_path):
    """⚠⚠ 这条是 2026-10-10 实测漏掉的那一刀。

    判据一直给 args 喂 `min_hours`，而 `install_arxiv_pull.py` 的 argparse
    **没有**这个参数 ⇒ 真跑时 `getattr(args,'min_hours',None)` 是 None
    ⇒ `_due_verdict` 里 `age_h >= None` 抛 TypeError ⇒ except 降级成
    「判定不了」⇒ **19 条判据全绿而真机报错**。

    与「判据只测了被 fixture 喂的那条路」同族。
    """
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=21.3,
                     with_attr=False)
    clean = _scrub(txt)
    assert "判定不了" not in clean, "真实 CLI 路径下判定必须成立：\n%s" % txt
    assert due is True
    _assert_agrees(txt, due, "真实 CLI（无 min_hours 属性）")


def test_D12_还没跑过时真实CLI也给结论(monkeypatch, capsys, tmp_path):
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=None,
                     omit_db=True, with_attr=False)
    clean = _scrub(txt)
    assert "判定不了" not in clean, "真实 CLI 路径下判定必须成立：\n%s" % txt
    assert due is True
    _assert_agrees(txt, due, "真实 CLI + 还没跑过")


# ─────────── E 组：台架逼出来的四条（2026-10-10）───────────
#
# ## 这四条是怎么来的
#
# D1–D12 全绿之后我造了变异台架
# （`tests/scripts/test_install_arxiv_pull_mutation_guard.py`），
# 5 个臂里**只有 1 个打红**（M1「status 永远说还早」）。其余 4 个照样全绿，
# 台架自己红了。这四条就是照着那 4 个臂补的。
#
# ⚠⚠ 四次缺口**形状各不相同**，而「判据缺覆盖」这个结论只对其中一半成立：
#
#   M3「阈值偷偷减一小时」 —— **D 组在结构上打不动它**。
#     D 组钉的是「status 与 `_due` 给同一个答案」，而两者**共用**
#     `_due_verdict` 这一份实现 ⇒ 把阈值改坏，**两边一起坏**，
#     一致性照样成立。⇒ D 组压根不该负责这件事，E2 改为直接问
#     `_due_verdict` 的**绝对**返回值（19.5 小时必须回 False）。
#     这不是给同源判据打补丁，是**换一条不同源的判据**。
#
#   M2 / M4 / M5 —— 是真的缺覆盖，各自的原因是：
#     M2「还早」支的量词：D9 用的是 `age_h=21.3` ⇒ 走「该跑」支 ⇒ 「还早」支没人看。
#     M4 plist 里的 --min-hours：D10 走 `args.min_hours`（第一条分支）⇒ plist 那条没人看。
#     M5 判定失败必须出声：D11/D12 里 except **从没被触发过**（阈值取得到值），
#       所以那条 print 删掉也没人发现。
#     ⇒ 三次都是「判据只测了被 fixture 喂的那条路」，与 D11 同一个家族。


def test_E1_还早支也必须报出还差多少小时(monkeypatch, capsys, tmp_path):
    """⚠ 必须切到**冒号前缀**才能抓住，见 `_head_of_due_line` 的 docstring。

    整行里「小时」出现 3 次（2 次在 reason 里）⇒ 只按行切**恒绿**。
    """
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=5.0)
    assert due is False, "fixture 自检：5 小时不该跑"
    head = _head_of_due_line(txt, "还早")
    assert head, "输出里根本没有「还早」那一行：\n%s" % txt
    assert "小时" in head, \
        "「还早」那一行的量词必须在**它自己**的前缀上，不能靠 reason 兜：\n%s" % txt
    assert "5" in head or "15" in head, \
        "要报出具体数字（还差多久 / 距上次多久）：\n%s" % txt


def test_E2_阈值内侧外侧必须是绝对性质(monkeypatch, tmp_path):
    """⚠⚠ 与 D 组**不同源**：直接问 `_due_verdict` 的返回值，不问「两者是否一致」。

    D 组防的是 status 与 `--if-due` **漂移**；它防不了「两边用同一个
    错阈值」，因为改坏阈值后两边**一起**错，一致性照样成立（变异台架 M3 实测）。
    ⇒ 这一条问的是绝对值：**19.5 小时 ⇒ False，20.5 小时 ⇒ True**。
    """
    ap = _ap_mod()
    db = str(tmp_path / "papers.db")
    now = time.time()
    inside = {"db": db, "last_ok": now - 19.5 * 3600.0}
    outside = {"db": db, "last_ok": now - 20.5 * 3600.0}
    assert ap._due_verdict(inside, db, MIN_HOURS)[0] is False, \
        "19.5 小时（阈值 20 内侧）不得判该跑"
    assert ap._due_verdict(outside, db, MIN_HOURS)[0] is True, \
        "20.5 小时（阈值 20 外侧）必须判该跑"
    # 阈值本身也钉一下：DEFAULT_MIN_HOURS 是 plist/--if-due 共同的默认，
    # 悄悄改成别的值会让所有文档里的「20 小时」一起失效。
    assert ap.DEFAULT_MIN_HOURS == MIN_HOURS, \
        "DEFAULT_MIN_HOURS 变成了 %r（文档与判据都按 %r 写）" \
        % (ap.DEFAULT_MIN_HOURS, MIN_HOURS)


def test_E3_plist里的min_hours必须被status采纳(monkeypatch, capsys, tmp_path):
    """⚠ 走 `_scheduled_min_hours` 的**第二条分支**（读 plist）。

    用户可能用 `--extra '--min-hours 8'` 把调度改成 8 小时，而 status 报 20 ⇒
    用户看到「还早 11 小时」，实际 3 小时前就该跑了。
    ⇒ 本条让 status 侧从 plist 拿 8、`_due` 侧拿 8、age=9 小时：
    阈值 8 ⇒ 该跑；若 plist 被忽略（退回 20）⇒ status 说还早而 `--if-due` 说
    该跑 ⇒ **一致性子句当场红**。
    """
    txt, due = _both(monkeypatch, capsys, tmp_path, age_h=9.0,
                     with_attr=False, plist_min_hours=8)
    assert due is True, "fixture 自检：阈值 8 小时、9 小时前 ⇒ 该跑"
    _assert_agrees(txt, due, "plist 里 --min-hours 8、距上次成功 9 小时")


def test_E4_plist没写min_hours时退回默认阈值(monkeypatch, capsys, tmp_path):
    """装了 plist 但没改阈值 ⇒ 报出来的必须是 `DEFAULT_MIN_HOURS`，不是 0。"""
    m = _mod()
    pp = tmp_path / "x.plist"
    pp.write_bytes(plistlib.dumps({"ProgramArguments": [
        "/usr/bin/python3", "arxiv_pull.py", "--if-due", "--max-subs", "14"]}))
    monkeypatch.setattr(m, "PLIST_PATH", pp, raising=True)

    class _A:
        pass
    got = m._scheduled_min_hours(_A())
    assert got == float(m._arxiv_pull().DEFAULT_MIN_HOURS), \
        "plist 里没有 --min-hours ⇒ 应退回默认阈值，实测 %r" % got


def test_E5_判定失败必须出声不许静默(monkeypatch, capsys, tmp_path):
    """⚠⚠ 直接构造**必定抛异常**的输入 —— D11/D12 里 except 从没被触发过。

    2026-10-10 真机那句 `判定不了（TypeError: '>=' not supported between
    instances of 'float' and 'NoneType')` 就是这条路径。当时 `min_hours`
    传成 `None`。⇒ 判据必须能**真的走到** except 分支，
    否则「那行 print 被删掉」这件事没有任何判据会发现（台架 M5 实测）。
    """
    import core.paths as cpaths
    monkeypatch.setattr(cpaths, "data_path",
                        lambda *parts: tmp_path.joinpath(*parts),
                        raising=True)
    m = _mod()
    db = str(tmp_path / "papers.db")
    # db 对得上、last_ok 有值 ⇒ 一定落到 `age_h >= min_hours` 那一支 ⇒
    # min_hours=None 必抛 TypeError。
    st = {"db": db, "last_ok": time.time() - 3600.0, "last_result": "ok"}
    m._print_due_verdict(st, None)
    clean = _scrub(capsys.readouterr().out)
    assert "判定不了" in clean, \
        "判定抛异常时必须**出声说判定不了**，不许静默略过：\n%s" % clean
    assert "还早" not in clean, \
        "判定失败时不得顺手给一个结论（用户会当真的）：\n%s" % clean



# ─────────── E 组续：status 的建议不许指向死地址（2026-10-14）────────────

def test_E6_status的建议必须用真地址不许硬编码11450(monkeypatch, tmp_path):
    """⚠⚠⚠ **会误导人的提示文案**（2026-10-14 实跑撞出来的）。

    实网跑 `arxiv_pull.py` 打印：
        embedding 端点：http://10.130.138.46:11434（来自配置 llm.embed_url）
    ⇒ 用户配置里**已经是远端地址**。

    ⚠⚠⚠ 而 `cmd_status` 原来在**两处**无条件写死建议
    `--embed-url http://127.0.0.1:11450` ⇒ **用户照它执行，就会把现在能用的
    远端覆盖成本会话已消失的本地转发**（11450 实测已无监听 —— `lsof` 查不到，
    不是 `kill -0` 那种权限假象）。

    ## ⚠⚠⚠ 这条判据**换了五种形态才立住**，每次失败都在仪器侧：

    v1 跑 `cmd_status` + `capsys` ⇒ 变异台注入后仍绿。真因：`_mod()` 把模块塞进
       `sys.modules["_iap_mod"]`，pytest 第二次 `_mod()` 拿到**旧对象**
       ⇒ 跑的是**未变异的代码**。⚠ 症状与「判据没牙齿」一模一样。
    v2 扫源码行找 `11450` ⇒ 命中**我自己的注释**（记录历史那行不以 `#` 开头）
       ⇒ **门把正确的注释判红**。
    v3 扫 AST 字符串字面量 ⇒ 又命中 `_current_embed_url` 的 **docstring**。
       ⚠ 三次都指向同一件事：**「在文本里找一个字符串」不是可靠的判据形态**。
    v4 读**机器真实配置**当对照面 ⇒ ⚗ 在 pytest 里 `apply_embed_url_env()`
       返回空（手工跑却有值）⇒ fixture 自检当场红。
       ⚠ **判据依赖机器状态就是不可靠** —— 别人的机器上没有那个配置。

    ⇒ v5：判据**自足** —— 用 `monkeypatch` 把配置读法替换成一个**已知假值**，
      只验「建议行里带的是不是那个已知值」。
      ⚠ 这样它与本机配置、与 embed 后端死活**都无关**。
    """
    m = _mod()
    # ⚠⚠⚠ 判据自足：注入一个**已知的**假取值，不读本机配置。
    #   ⚗ 否则这条判据在「没配 embed_url 的机器」上直接失效（v4 就这样）。
    FAKE = "http://example.invalid:19999"
    monkeypatch.setattr(m, "_current_embed_url", lambda: FAKE, raising=False)
    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)

    pp = tmp_path / "x.plist"
    # ⚠ plist 存在但**没带** PAPER_EMBED_URL ⇒ 走印建议的那一支
    pp.write_bytes(plistlib.dumps({
        "ProgramArguments": ["/x/python", "s.py", "--if-due"],
        "WorkingDirectory": str(tmp_path),
    }))
    monkeypatch.setattr(m, "PLIST_PATH", pp, raising=False)

    import argparse as _ap
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        m.cmd_status(_ap.Namespace())
    out = buf.getvalue()

    # ⚠⚠⚴ 2026-10-16 补：过滤器必须卡住 `install_arxiv_pull.py install`。
    #   只卡 `--embed-url` 的话，「重新 install 即可带上：--embed-url …」
    #   **那句告警**会替示例命令把断言满足掉 ⇒ 变异台 M13（把示例里的
    #   `--embed-url` 整段删掉）实测打不动本条 ⇒ 它当时是恒绿的。
    sug = [l.strip() for l in out.splitlines()
           if "--embed-url" in l and "install_arxiv_pull.py install" in l]
    assert sug, "status 没给出任何 --embed-url 建议行（fixture 问题）：\n%s" % out
    # ⚠ 唯一断言：每条建议都带**那个已知假值**。
    #   ⚗ 不查「有没有 11450」⇒ 注释/docstring/历史里出现它都与本条无关。
    bad = [l for l in sug if FAKE not in l]
    assert not bad, (
        "status 的建议行里没有当前取值 %r ⇒ 它编了别的地址；"
        "照抄会把能用的端点覆盖成别的（11450 本会话已无监听）：%r" % (FAKE, bad))


def _current_embed_url_from_env() -> str:
    """当前实际取值（E6 的对照面）。

    ⚠ 判据必须问「建议里那个值**等于当前取值**吗」，
    ⚗ 而不是「全文有没有出现某个字符串」—— 后者会被**正确的提示**
    自己弄红（例如「⚠ 别用旧文档里的 11450」）。
    """
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import os`（第 30 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    if os.environ.get("PAPER_EMBED_URL"):
        return os.environ["PAPER_EMBED_URL"]
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.backend.config import apply_embed_url_env
        return apply_embed_url_env() or ""
    except Exception:                          # noqa: BLE001
        return ""


# ─────────── status 必须把全文腿的观测摊开（2026-10-14）───────────
#
# ⚠⚠⚴ **「落盘」只做了一半**：`_state_update` 把 `last_fulltext` 写进了状态文件，
#   而 `status` —— **用户装完 launchd 后唯一会看的命令** —— 压根不印它。
#   ⇒ 数落了盘却没人看得见，观测就等于没建。
#
# ⚠ 下面六条覆盖**六种不同的故事**，它们必须印出**六句不同的话**：
# ⚗ 把其中两三种印成同一句，就是把「没跑」「被限流打死」「观测坏了」
#    三件完全不同的事说成一件。
def _ft(**kw):
    return {"last_fulltext": kw}


def test_J1_正常一轮要把四个计数与成功率都印出来(capsys):
    m = _mod()
    m._print_fulltext_line(_ft(attempted=260, downloaded=180,
                               cached=60, failed=20))
    out = capsys.readouterr().out
    for want in ("260", "240", "180", "60", "20", "92%"):
        assert want in out, "缺 %r：%s" % (want, out)


def test_J2_老状态文件与本轮没跑必须印成两句话(capsys):
    """⚠⚠ 三态里最容易混的两个：键**不存在** vs 值是 `None`。"""
    m = _mod()
    m._print_fulltext_line({})
    a = capsys.readouterr().out
    m._print_fulltext_line({"last_fulltext": None})
    b = capsys.readouterr().out
    assert "还没有观测" in a, a
    assert "本轮没跑" in b, b
    assert a != b, "两种状态印成同一句 ⇒ 老状态文件会被读成「这轮没跑」"


def test_J3_跑过但全零必须印成实测且不折成零百分比(capsys):
    """⚠⚠ **本条是「不知道 ≠ 零」那个病的正面考题**。

    场景：夜间任务真跑了全文腿，第 0 篇就被 429 打死 ⇒
    `attempted=0, downloaded=0, cached=0, failed=0`。
    ⚗ 那个 0 是**观测结果**；印成「本轮没跑」就把「压测出问题了」
    变成「这轮没事」，问题直接消失。
    ⚠⚠ 而且 `0/0` 算出来是 0 ⇒ **绝不能印「成功率 0%」**。
    """
    m = _mod()
    m._print_fulltext_line(_ft(attempted=0, downloaded=0, cached=0, failed=0))
    out = capsys.readouterr().out
    assert "本轮没跑" not in out, out
    assert "0%" not in out, "0/0 被印成 0%%：%s" % out
    assert "0" in out and "试了 0 篇" in out, out


def test_J4_字段缺失或非数值不得折成零(capsys):
    """⚠⚠ `int(ft.get("failed") or 0)` 会把「没这个字段」印成「失败 0 篇」
    ⇒ 与 `last_ok_at` 那次同一族病（把「不知道」写成「零」）。

    ⚗ 生产端恒是四个键全在，所以「缺键」本身就是异常
    ⇒ 报异常并把原值打出来让人能查，而不是替它编一个数。
    """
    m = _mod()
    m._print_fulltext_line(_ft(attempted=5))          # 缺三个
    a = capsys.readouterr().out
    m._print_fulltext_line(_ft(attempted="?", downloaded=0, cached=0, failed=0))
    b = capsys.readouterr().out
    for out in (a, b):
        assert "失败 0" not in out, out
        assert "不折算" in out, out
        assert "attempted" in out, out                # 原值要能被看见


def test_J5_全失败要如实印出零成功率(capsys):
    """⚠ J3 的**反向**约束：`tried>0` 而 `got=0` 时，「0%」是**真的 0%**，
    ⛔ 不能因为 J3 就顺手把零百分比也一起藏掉 —— 那会把真实的全失败洗成未知。"""
    m = _mod()
    m._print_fulltext_line(_ft(attempted=12, downloaded=0, cached=0, failed=12))
    out = capsys.readouterr().out
    assert "0%" in out, out
    assert "失败 12" in out, out
    assert "本轮试了 0 篇" not in out, out


def test_J6_端到端_status必须真的印出这一行(tmp_path, monkeypatch, capsys):
    """⚠⚠ **接线判据**：J1–J5 全都直接调 `_print_fulltext_line`，
    ⚗ 抓不住「`_status` 里压根没调它」——
    而那正是这个改动**最初要修的病**（数落了盘没人看见）。

    ⚠ 用真状态文件 + 假状态走一遍 `status`，不联网、不碰 launchd。
    """
    m = _mod()
    import argparse
    import core.paths as cp
    state = tmp_path / "arxiv_pull_state.json"
    state.write_text(json.dumps({
        "last_ok_at": "2026-10-14 03:00:00", "last_result": "ok",
        "last_new": 7, "last_ok": time.time(),
        "last_errors": [],
        "last_fulltext": {"attempted": 260, "downloaded": 180,
                          "cached": 60, "failed": 20},
    }), encoding="utf-8")
    # ⚠ 先把原函数存出来再替换：写成 `lambda: cp.data_path(...)` 会在替换后
    #   指向自己 ⇒ 无限递归。
    _orig_data_path = cp.data_path
    monkeypatch.setattr(
        cp, "data_path",
        lambda name: state if name == "arxiv_pull_state.json"
        else _orig_data_path(name))
    args = argparse.Namespace(min_hours=0)
    monkeypatch.setattr(m, "_scheduled_min_hours", lambda a: 8.0)
    # ⚠ `launchctl list` 不用打桩：它查不到就自己走「未加载」分支，不影响断言。
    assert m.cmd_status(args) == 0
    out = capsys.readouterr().out
    assert "全文腿" in out, "status 里没有全文腿这一行 ⇒ 落盘了但没人看见：\n%s" % out
    assert "92%" in out, out


def test_J7_旧版本留下的空汇总不许被报成观测字段缺失(capsys):
    """⚠⚠⚠ 状态文件是**跨版本留在磁盘上**的字段。

    2026-10-15 之前的构建会把空 dict 原样落盘（腿没跑时的生产形状就是 `{}`），
    而 `last_fulltext` 一旦写进去就会一直在 ——
    那个构建跑过一次的文件，直到下一次运行覆盖它为止都是 `{}`。

    ⇒ `status` 必须把它读成「本轮没跑」，
    ⚗ 若走「字段缺失」分支就会打出「⚠ 观测字段缺失或非数值」这种
    ⚗ 把**正常结局**报成异常的话。
    """
    m = _mod()
    m._print_fulltext_line({"last_fulltext": {}})
    out = capsys.readouterr().out
    assert "观测字段缺失" not in out, (
        "空汇总被打成「观测字段缺失」—— 腿压根没跑是正常结局，不是异常：\n%s" % out)
    assert "没跑" in out, out


def test_J8_缺键的畸形汇总仍要报异常_别把兜底写成一刀切(capsys):
    """J7 的配套负控：兜底只接**空 dict**，字段缺失仍要报出来。

    ⛔ 一刀切（凡是不是四键齐全就都印「没跑」）会把上游畸形也藏起来 ——
    「上游出了 bug」与「这条腿没跑」是**两回事**，必须能分开。
    """
    m = _mod()
    m._print_fulltext_line({"last_fulltext": {"attempted": 5}})
    out = capsys.readouterr().out
    assert "观测字段缺失" in out, (
        "非空但缺键的畸形汇总被吞成「没跑」⇒ 上游的问题被藏起来：\n%s" % out)
    assert "没跑" not in out, out


# ── 接缝判据：上游落盘的形状，正好是 status 读的那个形状 ─────────────────

def _arxiv_pull_mod(tag="_ap_j9"):
    spec = importlib.util.spec_from_file_location(
        tag, str(ROOT / "scripts" / "papers" / "arxiv_pull.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[tag] = mod
    spec.loader.exec_module(mod)
    return mod


#: ⚠ **按生产形状**造的 report —— `db/arxiv_pull.py:421` 初始化时就带
#: `"fulltext": {}`，那个键**永远存在**。腿没跑时它就停在 `{}` 上。
def _prod_shaped_report(**kw):
    r = {
        "subscription": None, "queries": [], "fetched": 0, "new_count": 0,
        "fulltext": {}, "ingest": {}, "ok": False, "errors": [],
        "rejected": [],
    }
    r.update(kw)
    return r


def test_J9_接缝_腿没跑那一轮必须印出本轮没跑而不是异常(tmp_path,
                                                       monkeypatch,
                                                       capsys):
    """⚠⚠⚠ **这道接缝就是 2026-10-15 那个缺陷藏身的地方。**

    T13 只验 `_state_update` 落了什么，J7 只验 `_print_fulltext_line`
    读什么 —— **两边各自都对，接起来仍然可能说假话**。
    ⚗ 而「用户跑一晚 → 看 status」这条路上真正发生的就是这个接缝。

    这里真的走一遍：生产形状的 report → 上游 `_state_update` → 落盘 →
    下游 `cmd_status` 读同一个文件 → 断言打印出来的话。
    """
    import argparse
    ap = _arxiv_pull_mod()
    m = _mod()

    # 一条新论文都没拉到 ⇒ 生产会走 `db/arxiv_pull.py:435` 早退，
    # 此时 `report["fulltext"]` 就是空 dict。
    state = ap._state_update(
        {}, _prod_shaped_report(fetched=0, errors=["一条新论文都没拉到"]),
        str(tmp_path / "p.db"))
    on_disk = tmp_path / "arxiv_pull_state.json"
    ap._write_state(on_disk, state)

    # 落盘的东西必须已经是 None（而不是 {}），否则下游无从分辨
    assert state["last_fulltext"] is None, state
    assert '"last_fulltext": null' in on_disk.read_text(encoding="utf-8")

    import core.paths as cp
    _orig = cp.data_path
    monkeypatch.setattr(
        cp, "data_path",
        lambda name: on_disk if name == "arxiv_pull_state.json" else _orig(name))
    monkeypatch.setattr(m, "_scheduled_min_hours", lambda a: 8.0)
    assert m.cmd_status(argparse.Namespace(min_hours=0)) == 0
    out = capsys.readouterr().out

    assert "全文腿" in out, "status 里没有全文腿这一行：\n%s" % out
    assert "本轮没跑" in out, (
        "接缝断了：上游落 None、下游却没印「本轮没跑」：\n%s" % out)
    assert "观测字段缺失" not in out, (
        "正常结局被报成异常了：\n%s" % out)


def test_J10_接缝_全零那一轮必须印出观测而不是说没跑(tmp_path,
                                                        monkeypatch,
                                                        capsys):
    """J9 的**反向**接缝：`{attempted:0,…}` 是「跑了、被 429 打死」。

    ⚠ 这里是整个观察窗口**要回答的那个问题** ——
    ⚗ 若它显示成「本轮没跑」，就等于把「压测出问题了」说成「这轮没事」。
    """
    import argparse
    ap = _arxiv_pull_mod()
    m = _mod()

    zero = {"attempted": 0, "downloaded": 0, "cached": 0, "failed": 0}
    state = ap._state_update(
        {}, _prod_shaped_report(fulltext=zero, fetched=12), str(tmp_path / "p.db"))
    on_disk = tmp_path / "arxiv_pull_state.json"
    ap._write_state(on_disk, state)
    assert state["last_fulltext"] == zero, state

    import core.paths as cp
    _orig = cp.data_path
    monkeypatch.setattr(
        cp, "data_path",
        lambda name: on_disk if name == "arxiv_pull_state.json" else _orig(name))
    monkeypatch.setattr(m, "_scheduled_min_hours", lambda a: 8.0)
    assert m.cmd_status(argparse.Namespace(min_hours=0)) == 0
    out = capsys.readouterr().out

    assert "全文腿" in out, out
    assert "本轮没跑" not in out, (
        "全零被说成「没跑」⇒ 被 429 打死的问题凭空消失：\n%s" % out)
    assert "本轮试了 0 篇" in out, (
        "全零那一轮应该印「本轮试了 0 篇」而不是百分比：\n%s" % out)


# ─────────────────────────────────────────────────────────────────────────────
# K 组：status 必须回答「**有没有东西会来跑它**」
#
# ## 为什么这是独立的一个问题（2026-10-16 实测本机）
#
#   plist：**不存在**  /  launchd：**未加载**
#   而旧输出照样打：  「**还早 1.5 小时**：距上次成功 18.4 小时」
#
# ⚠⚠⚴ 那是**为一个永远不会发生的自动跑做倒计时**。
#   读到的效果恰是 2026-10-10 那次要治的病 —— 「看到一句正常结论
#   ⇒ 以为一切正常」，而实际**没有任何东西会去跑它**。
#   旁证：`memory_store/logs/arxiv_pull.{out,err}.log` **根本不存在**，
#   `papers.db` 的 mtime 停在 10-15 15:51 ⇒ 那天那次成功是**手动**跑的。
#
# ⚠ 所以本组测的是**两个**问题的**第二个**：
#   「该不该跑」（D 组，已测） ≠ 「有没有东西会跑它」（本组）。
#
# ## 四种组合为什么**必须全测**
#
# `scheduled = PLIST_PATH.is_file() and loaded` 两个条件：
#   · 只查 plist   ⇒ 「plist 在但 launchd 没加载」被读成「有人会跑」= **假绿灯**
#   · 只查 launchd ⇒ 「plist 不在」被读成「有人会跑」= **假绿灯**
# ⚗ 这两种错法在真机上**都发生过**（plist 与 launchctl 是两份独立状态，
#   卸载残留、手改、sudo 与非 sudo 安装都会让它们不一致）。
#   ⇒ 只测「两个都不在」那一格 ⇒ 上面两种错法都照样全绿。
#
_NO_AUTO = "没有任何自动任务会来跑它"
_FAKE_EMBED = "http://example.invalid:19999"


class _FakeLaunchctl:
    """桩掉 `launchctl list` —— `cmd_status` 里 `subprocess` 只用在这一处。

    ⚠⚠ 判据**自足**：plist 存不存在、launchd 加载没加载，都不许读本机真实状态。
      ⚗ 否则这条判据在「已装 launchd」的机器上恒绿，在没装的机器上恒红
      —— 那正是 v4（E6 试过的形态）失败的原因。
    ⚠ 真值取 113：`launchctl list <不存在的 label>` 就是这个非零码。

    ⚠⚠⚴ **属性名必须照抄生产那一行**，不能自己起名：
      `cmd_status:425-426` 写的是 `r = subprocess.run(...)` / `loaded = r.returncode == 0`
      ⇒ 假件就得叫 `returncode`。本文件第一版写成 `_rc`
      ⇒ `AttributeError: '_FakeLaunchctl' object has no attribute 'returncode'`。
      ⚗ 幸而它是**当场炸**而不是悄悄给个假值 ——
      若生产读的是 `getattr(r, 'returncode', 0)`，这一版假件就会**恒绿**。
    """

    def __init__(self, loaded):
        self.returncode = 0 if loaded else 113
        self.stdout = "-\t1234\t0\tcom.example.assistant.arxivpull" if loaded else ""
        self.stderr = "" if loaded else "Could not find service"

    def run(self, *a, **kw):          # noqa: ARG002 —— 只看 returncode
        return self


def _sched_status(monkeypatch, capsys, tmp_path, plist, loaded,
                  argv=(), age_h=None, embed_env=False):
    """造出「plist 有无 × launchd 加载与否」的某一格，返回 status 的输出。

    ⚠ `args` 刻意**不带** `min_hours`（真实 CLI 的形状，见 D11）。
      阈值走 `_scheduled_min_hours` 的真逻辑：plist 里没写 ⇒ 退回
      `arxiv_pull.DEFAULT_MIN_HOURS`，于是 `age_h` 小于它就是「还早」。
    """
    import core.paths as cpaths
    monkeypatch.setattr(cpaths, "data_path",
                        lambda *parts: tmp_path.joinpath(*parts), raising=True)
    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)

    if age_h is not None:
        st = {"last_result": "ok",
              "last_ok": time.time() - age_h * 3600.0,
              "db": str(tmp_path / "papers.db")}
        (tmp_path / "arxiv_pull_state.json").write_text(
            json.dumps(st), encoding="utf-8")

    pp = tmp_path / "x.plist"
    if plist:
        pp.write_bytes(plistlib.dumps({
            "ProgramArguments": ["/x/python", "s.py", "--if-due"] + list(argv),
            "EnvironmentVariables":
                {"PAPER_EMBED_URL": _FAKE_EMBED} if embed_env else {},
            "WorkingDirectory": str(tmp_path),
        }))
    m = _mod()
    # ⚠ `plist=False` 时 PLIST_PATH 指向一个**从未被写**的文件 ⇒ `is_file()` 假
    monkeypatch.setattr(m, "PLIST_PATH", pp, raising=True)
    monkeypatch.setattr(m, "subprocess", _FakeLaunchctl(loaded), raising=True)
    monkeypatch.setattr(m, "_current_embed_url", lambda: _FAKE_EMBED,
                        raising=False)

    class _A:
        pass
    assert m.cmd_status(_A()) == 0
    return capsys.readouterr().out


def test_K1_两样都没装_不许为不会发生的自动跑做倒计时(monkeypatch, capsys,
                                                      tmp_path):
    """本机实测形状（plist 缺 + launchd 未加载 + 还没到阈值）。"""
    txt = _sched_status(monkeypatch, capsys, tmp_path,
                        plist=False, loaded=False, age_h=5.0)
    clean = _scrub(txt)
    assert _verdict(txt) is False, (
        "fixture 自检：距上次成功 5 小时 < 20 小时阈值 ⇒ 应说「还早」：\n%s" % txt)
    assert _NO_AUTO in clean, (
        "plist 与 launchd **都**没有，status 却只说「还早 X 小时」⇒ "
        "为一个永远不会发生的自动跑做倒计时（2026-10-16 实测本机就是这个形状）：\n"
        + txt)
    # ⚠⚠ 顺序也是契约的一部分：告警必须**跟在**它所反驳的那句倒计时**后面**。
    #   打在前面 ⇒ 用户先读到「还早」，就已经得出「一切正常」的结论了。
    assert clean.index(_NO_AUTO) > clean.index("还早"), (
        "「没有自动任务」这句出现在「还早」之前 ⇒ 它没起到反驳作用：\n%s" % txt)


def test_K2_plist在但launchd没加载_仍然必须说没有自动任务(monkeypatch, capsys,
                                                          tmp_path):
    """⚠ 专打 `scheduled = PLIST_PATH.is_file()`（**只查 plist**）那种写法。

    真机上这个错法会发生的场景：plist 是别的用户/sudo 装的、
    `launchctl load` 失败过、或机器重启后 launchd 没把它捞回来。
    ⚗ 此时 `is_file()` 为真而**没有任何东西会来跑** ⇒ 一句「有人会跑」= 假绿灯。
    """
    txt = _sched_status(monkeypatch, capsys, tmp_path,
                        plist=True, loaded=False, age_h=5.0)
    clean = _scrub(txt)
    assert "launchd：未加载" in clean, "fixture 自检：launchd 那一臂没造对：\n%s" % txt
    assert _NO_AUTO in clean, (
        "plist 在但 launchd 未加载 ⇒ **没有任何东西会来跑它**，"
        "status 却当它已安排 ⇒ 这是假绿灯（和「两样都没装」同样严重）：\n%s" % txt)


def test_K3_plist不在但launchd已加载_仍然必须说没有自动任务(monkeypatch, capsys,
                                                           tmp_path):
    """⚠ 专打 `scheduled = loaded`（**只查 launchctl**）那种写法。

    `launchctl list` 认的是 **label**，不是那个 plist 文件；
    ⚗ 只要有**任何**一份同 label 的记录在册就算「已加载」，
    而文件已经没了 ⇒ 任务会一直失败（`cmd_status` 另一处就会打
    「⚠ 仓库路径已不存在」）。这一格也是**假绿灯**。
    """
    txt = _sched_status(monkeypatch, capsys, tmp_path,
                        plist=False, loaded=True, age_h=5.0)
    clean = _scrub(txt)
    assert "launchd：已加载" in clean, "fixture 自检：launchd 那一臂没造对：\n%s" % txt
    assert _NO_AUTO in clean, (
        "launchd 认 label、不认那个 plist 文件；plist 不在 ⇒ 夜里跑不起来，"
        "status 却当它已安排：\n%s" % txt)


def test_K4_装了且已加载_不许再喊没有自动任务(monkeypatch, capsys, tmp_path):
    """🔴 **反向**一格：防「恒定告警」。

    ⚠⚠ 一条只会说「没有自动任务」的 status 是**另一种假** ——
      用户真装好之后它还这么喊 ⇒ 用户学会无视它 ⇒ 下次真的没装时又被无视。
      ⚗ 与「恒绿不是绿，是量不到东西」同族：**告警的可信度来自它的分辨力**。
    """
    txt = _sched_status(monkeypatch, capsys, tmp_path,
                        plist=True, loaded=True, age_h=5.0)
    clean = _scrub(txt)
    # ⚠ fixture 自检先行：这一格真的造出了「已装且已加载」吗？
    #   ⚗ 不查的话，「plist 那行没印出来」会让这臂**什么都没测**而照样绿。
    assert "plist：存在" in clean, "fixture 自检：plist 那一臂没造对：\n%s" % txt
    assert "launchd：已加载" in clean, "fixture 自检：launchd 那一臂没造对：\n%s" % txt
    assert _NO_AUTO not in clean, (
        "plist 存在且 launchd 已加载 ⇒ 确实有自动任务，"
        "status 还在喊「没有自动任务」⇒ 恒定告警，会被用户学会无视：\n%s" % txt)


def test_K5_两样都没装且还没跑过_也必须说没有自动任务(monkeypatch, capsys,
                                                       tmp_path):
    """⚠ 覆盖 `cmd_status` 的**另一条分支**（状态文件不存在 ⇒ 走「还没跑过」）。

    ⚠⚠ `_print_due_verdict` 有两个调用点（state 在 / 不在），
      而 K1–K4 全走「在」那一个 ⇒ 漏掉另一条分支时全绿。
    """
    txt = _sched_status(monkeypatch, capsys, tmp_path,
                        plist=False, loaded=False, age_h=None)
    clean = _scrub(txt)
    assert "还没跑过" in clean, "fixture 自检：这臂该走「还没跑过」分支：\n%s" % txt
    assert _NO_AUTO in clean, (
        "「还没跑过」那条分支漏了「没有自动任务」⇒ 首次安装场景下用户看到的"
        "只有一句「现在该跑」，而实际没有任何东西会去跑：\n%s" % txt)


# ─────────────────────────────────────────────────────────────────────────────
# L 组：`--rel-*` 门槛的**披露**与**建议**
#
# ## 病根：一份「照做没用」的示例，被当成「照做就修好」的建议
#
#   `arxiv_pull.py` 自己的 `--help` 记着这两个参数**实测拦不住**：
#     `--rel-threshold`  2026-10-07：真库 0.356–0.552 vs 无关 0.389–0.411
#                         两分布**重叠** ⇒ 分不开
#     `--rel-relative`  2026-10-14：0.2 档门槛 0.4424 **低于**离题/同主题
#                         最小值（0.461/0.462）⇒ **实测拦截率 0%**
#
# ⚠ 而旧 `cmd_status` 在「门槛未开」那一支**建议**加 `--rel-relative 0.2`
#   ⇒ 用户照做 ⇒ status 下一句就打「✅ 已开」⇒ 一个**开着但恒绿**的闸，
#   而且**没有任何提示**说它拦不住。
# ⚠ 反向也是病：只打「✅ 已开」同样是假安心 —— 它看起来像一把锁。
# ⚗⇒ 两头都要披露，且**不许**再建议那个实测无效的参数。
# ⚠⚠ 而披露要**收回**建议、**保留** `--embed-url`：那半句确实有用
#   （它决定夜里写不写向量），和门槛是两件不同的事 ⇒ 不许连坐删掉。


def test_L1_门槛已开必须同时披露它实测拦不住(monkeypatch, capsys, tmp_path):
    """⚠⚠ 反向病：只打「✅ 已开」= 假安心（看起来像一把锁，其实是恒绿的）。"""
    txt = _sched_status(monkeypatch, capsys, tmp_path, plist=True, loaded=True,
                        argv=["--rel-relative", "0.2"])
    clean = _scrub(txt)
    assert "已开" in clean, "fixture 自检：这臂该走「门槛已开」分支：\n%s" % txt
    assert "拦截率 0%" in clean, (
        "status 打了「✅ 已开」却不说它**实测拦不住** ⇒ 用户以为有把关，"
        "实际检索式退化时照样原样入库不相关论文（`--rel-*` 实测拦截率 0%，"
        "见 arxiv_pull.py --help）：\n" + txt)


def test_L2_门槛未开不许再建议那个实测无效的参数(monkeypatch, capsys, tmp_path):
    """🔴 本条改过一次形态：**`not in` 全文搜参数名是错的判据**。

    ⚠⚠⚴ 第一版写的是 `assert "--rel-relative" not in clean` ⇒ **当场判红**，
      而 status 那一支并没有在建议它 —— 它出现在
      「⚠ 目前**没有可用的把关手段**：`--rel-threshold` 与 `--rel-relative`
      均实测拦截率 0%」**这句披露**里。
      ⚗ **点名它是为了说它没用**，而判据把「提及」当成了「建议」。
      ⚠ 这是 `not in` 那一族的**反面**：不是恒绿，而是**恒红** ——
        两种失败长得不一样，但同源于「没问这把尺子量的是哪个对象」。

    ## 收窄后的两条判据各带一个对照臂，缺一不可

    ⚠ 对照臂一（**尺子看得见**）：门槛**已开**那格里 `--rel-relative`
      必须出现在输出里（印进「✅ 已开（--rel-relative 0.2）」）
      ⇒ 证明 `_scrub` 没把它吃掉 ⇒ 下面的 `not in` 是**真结论**，
      而不是「字符串恰好不在」。
    ⚠ 对照臂二（**尺子量的是建议**）：`--extra` 行必须**存在**
      ⇒ 否则「建议行里没有它」是因为**根本没找到建议行**，
      那这条判据什么都没测。
    """
    txt = _sched_status(monkeypatch, capsys, tmp_path, plist=True, loaded=True)
    clean = _scrub(txt)
    assert "未开" in clean, "fixture 自检：这臂该走「门槛未开」分支：\n" + txt

    # ⚠⚠ 对照臂一先行（顺序不能换）：先证明这把尺子量得到，再拿它下结论。
    on = _sched_status(monkeypatch, capsys, tmp_path, plist=True, loaded=True,
                       argv=["--rel-relative", "0.2"])
    assert "--rel-relative" in _scrub(on), (
        "对照臂失效：`--rel-relative` 在门槛已开那格里也没被看到 ⇒ "
        "下面的 `not in` 恒绿、什么都测不到：\n" + on)

    # ⚠ 对照臂二：建议行必须**存在**，否则下面那条判红的是尺子不是被测对象。
    sug = [l for l in clean.splitlines() if "--extra" in l]
    assert sug, (
        "没抓到任何 `--extra` 建议行 ⇒ 本条判据无对象、恒绿：\n" + txt)
    bad = [l for l in sug if "--rel-relative" in l]
    assert not bad, (
        "status 还在建议 `--rel-relative`，而它**实测拦截率 0%** ⇒ "
        "用户照做只会得到一个「显示 ✅ 已开、实际恒绿」的假闸。\n"
        "注意这**不是**披露那句（披露要点名它才能说它没用），"
        "是印在 `--extra` 里的**照抄示例**：\n" + "\n".join(bad))


def test_L3_收回门槛建议不许连坐删掉embed_url建议(monkeypatch, capsys,
                                                    tmp_path):
    """⚠ 防**矫枉过正**：收回一条无效建议时，别把**确实有用**的那半句一起删了。

    `--embed-url` 决定夜里拉到的块**写不写向量**（不写 ⇒ 检索退纯 FTS）。
      它与门槛**不是一件事**，实测：11450 本会话已无监听，
      而 `memory_store/config.json` 里的 `llm.embed_url` 已是可用远端
      ⇒ 建议里出现与当前取值不同的地址，等于把能用的覆盖成死地址（E6 治的是它）。
    """
    txt = _sched_status(monkeypatch, capsys, tmp_path, plist=True, loaded=True)
    clean = _scrub(txt)
    # ⚠⚠⚴ 这条过滤器**必须**卡住 `install_arxiv_pull.py install`（示例命令本身），
    #   只卡 `--embed-url` 是不够的 —— 变异台 M13 实测打不动本条的第一版：
    #   删掉示例里的 `--embed-url` 之后，「重新 install 即可带上：--embed-url …」
    #   **那句告警**照样命中 `--embed-url`，于是判据绿了。
    #   ⚗ 告警与建议是**两句话**：「plist 里没有 ⇒ 你该重装」 vs
    #     「重装时这样写」。要守的是后者。
    sug = [l for l in clean.splitlines()
           if "--embed-url" in l and "install_arxiv_pull.py install" in l]
    assert sug, (
        "示例建议行不见了（只剩「重新 install」那句**告警**）⇒ "
        "收回 `--rel-relative` 建议时把 `--embed-url` 那半句也删掉了 ⇒ "
        "夜里会退化成只入 chunks、不写向量（检索退纯 FTS），"
        "而这是**确实有用**的一条建议：\n" + txt)
    # ⚠ 与 E6 同源的第二问：留着的话，带的地址对不对？
    #   （E6 守的是取值来源不许硬编码，这里守的是这一行必须**真的存在**。）
    assert any("http" in l for l in sug), \
        "示例建议行里没有地址 ⇒ 用户无从照抄：\n" + "\n".join(sug)
