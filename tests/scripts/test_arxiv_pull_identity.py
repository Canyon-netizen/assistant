# -*- coding: utf-8 -*-
"""`scripts/papers/arxiv_pull.py` 的**运行身份**判据：状态文件必须绑定到具体那个库。

## 为什么要有这个文件（2026-10-07 实测踩死）

我拿一个**一次性副本库**跑试跑（没带 `--state`），脚本把状态写进了
**默认的** `arxiv_pull_state.json`：

    {"last_ok_at": "2026-10-07 09:56:20", "last_result": "ok",
     "last_new": 20, "last_errors": []}

⇒ 真库被标记成「20 分钟前成功过」。
⇒ `--if-due --min-hours 20` 会让**真夜间任务**整整 20 小时不拉任何东西，
   而状态文件里写的是 `ok`，**看不出任何异常**。

同时那一次还暴露了第二个洞：`--db` 打错路径不报错 ——
`db.connect()` 会 `mkdir` + `sqlite3.connect()`，于是脚本**新建**一个空库
照常拉 20 篇 + 下 20 份全文，`rc=0`，launchd 看着像一切正常。

第三个洞是它的兄弟：全文默认落在数据根，于是 `--db <副本>` 的试跑把 PDF
写进了**真**库的 papers 目录，留下一批没有 papers 行的孤儿 `.txt`
（`--fulltext-root` 的 help 里写过这个坑，但默认行为本身就是那个坑）。

## 判据强度说明

这几条**全部不联网**：`--db` 拒绝发生在联网之前，状态/路径逻辑都抽成了
纯函数。真实抓取的正确性由 `skills/tests/test_arxiv_field_prefix.py`
与本仓库的实跑记录负责，这里不假装覆盖。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "arxiv_pull.py"


def _mod():
    spec = importlib.util.spec_from_file_location("_ap_mod", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_ap_mod"] = m
    spec.loader.exec_module(m)
    return m


class _Args:
    def __init__(self, **kw):
        self.min_hours = 20.0
        self.state = ""
        self.db = ""
        self.fulltext_root = ""
        self.__dict__.update(kw)


# ─────────────── --db 打错路径必须拒绝 ───────────────

def test_S1_db打错路径必须报错且不得新建库(tmp_path):
    """退出码契约写着「1 失败：……库打不开」—— 打错路径就是库打不开。"""
    bad = tmp_path / "nope" / "xx.db"
    r = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--db", str(bad),
         "--queries", "test", "--no-fulltext", "--no-embed"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "不存在" in (r.stdout + r.stderr), r.stdout + r.stderr
    # ⚠ 最要紧的一条：`connect()` 本来会把它**悄悄建出来**
    assert not (tmp_path / "nope").exists(), "打错路径却新建了库"


# ─────────────── 状态必须绑定到具体那个库 ───────────────

def test_S2_状态写入必须带上db键(tmp_path):
    m = _mod()
    rep = {"ok": True, "ingest": {"papers": 20}, "errors": []}
    st = m._state_update({}, rep, str(tmp_path / "papers.db"))
    assert st["db"] == str(tmp_path / "papers.db"), st
    assert st["last_result"] == "ok", st


def test_S3_失败不推进last_ok但仍记db(tmp_path):
    m = _mod()
    old_ok = time.time() - 3600
    rep = {"ok": False, "ingest": {"papers": 0}, "errors": ["限流"]}
    st = m._state_update({"last_ok": old_ok, "db": "x"}, rep, str(tmp_path / "b.db"))
    assert st["last_ok"] == old_ok, "失败却推进了 last_ok ⇒ 当天不再重试"
    assert st["last_result"] == "failed", st
    assert st["db"] == str(tmp_path / "b.db"), st


def test_S4_ifdue必须忽略别的库的成功时间(tmp_path):
    """⚠ 本文件的核心那条。

    副本库 20 分钟前跑成功过，真库**一次都没跑过** ——
    `--if-due` 对真库必须判「该跑」。
    """
    m = _mod()
    state = tmp_path / "s.json"
    copy_db = tmp_path / "copy.db"
    real_db = tmp_path / "real.db"
    state.write_text(json.dumps({
        "last_ok": time.time() - 60.0,
        "last_result": "ok",
        "db": str(copy_db),
    }), encoding="utf-8")
    assert m._due(_Args(state=str(state)), str(real_db)) is True, \
        "副本库的成功时间压住了真库 ⇒ 真夜间任务会被跳过 20 小时"


def test_S5_ifdue认同一个库的成功时间(tmp_path):
    m = _mod()
    state = tmp_path / "s.json"
    real_db = tmp_path / "real.db"
    state.write_text(json.dumps({
        "last_ok": time.time() - 60.0, "last_result": "ok",
        "db": str(real_db)}), encoding="utf-8")
    assert m._due(_Args(state=str(state)), str(real_db)) is False


def test_S6_老状态没有db键时按该跑处理(tmp_path):
    """没有身份信息的旧状态**不能**当成「刚成功过」—— 那正是这次的坑。"""
    m = _mod()
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"last_ok": time.time() - 60.0,
                                 "last_result": "ok"}), encoding="utf-8")
    assert m._due(_Args(state=str(state)), str(tmp_path / "real.db")) is True


# ─────────────── 全文必须跟着目标库走 ───────────────

def test_S7_全文默认落在目标库旁边(tmp_path):
    """否则 `--db <副本>` 的试跑会把 PDF 写进**真**库的 papers 目录。"""
    m = _mod()
    got = m._fulltext_root(_Args(), str(tmp_path / "sub" / "papers.db"))
    assert got == str(tmp_path / "sub" / "papers"), got


def test_S8_显式指定fulltext_root时不覆盖(tmp_path):
    m = _mod()
    explicit = str(tmp_path / "集中存放")
    got = m._fulltext_root(_Args(fulltext_root=explicit),
                           str(tmp_path / "sub" / "papers.db"))
    assert got == explicit, got

# ─────── embed-url 贯通（2026-10-07，端到端实测抓到）───────────
#
# ⚠ 背景：「embedding 端点」曾有两个配置源——`--embed-url`（CLI，只喂门槛）
#   vs `PAPER_EMBED_URL`（环境变量，喂入库侧逐篇打分）。端到端实测：门槛用
#   :11450 算阈值，逐篇打分却连 :11434 ⇒ 静默降级、门槛从未参与判定。
#   修法：CLI 一旦给了端点就贯通进环境变量，让两个消费方共用同一来源。

def test_S9_embed_url必须贯通到环境变量(monkeypatch):
    """给了 --embed-url ⇒ PAPER_EMBED_URL 必须被设成同一个值。"""
    import importlib.util, sys as _s
    from pathlib import Path as _P
    ROOT = _P(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "_ap_" + str(abs(hash("propagate")))[:6], str(ROOT / "scripts" / "papers" / "arxiv_pull.py"))
    ap = importlib.util.module_from_spec(spec)
    _s.modules[spec.name] = ap
    spec.loader.exec_module(ap)

    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    ap._propagate_embed_url("http://127.0.0.1:11450")
    import os
    assert os.environ.get("PAPER_EMBED_URL") == "http://127.0.0.1:11450", (
        "--embed-url 没有贯通到 PAPER_EMBED_URL ⇒ 入库侧会用错端点")


def test_S10_冲突时以CLI为准(monkeypatch):
    """环境变量已设成别的端点 ⇒ CLI 覆盖它（CLI 更接近当次意图）。"""
    import importlib.util, sys as _s, os
    from pathlib import Path as _P
    ROOT = _P(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "_ap_" + str(abs(hash("conflict")))[:6], str(ROOT / "scripts" / "papers" / "arxiv_pull.py"))
    ap = importlib.util.module_from_spec(spec)
    _s.modules[spec.name] = ap
    spec.loader.exec_module(ap)

    monkeypatch.setenv("PAPER_EMBED_URL", "http://localhost:11434")
    ap._propagate_embed_url("http://127.0.0.1:11450")
    assert os.environ.get("PAPER_EMBED_URL") == "http://127.0.0.1:11450", (
        "冲突时必须以 CLI 为准")


def test_S11_没给端点时不得乱设(monkeypatch):
    """没传 --embed-url ⇒ 环境变量保持原样（不传也要能跑，别硬塞默认值）。"""
    import importlib.util, sys as _s, os
    from pathlib import Path as _P
    ROOT = _P(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "_ap_" + str(abs(hash("noop")))[:6], str(ROOT / "scripts" / "papers" / "arxiv_pull.py"))
    ap = importlib.util.module_from_spec(spec)
    _s.modules[spec.name] = ap
    spec.loader.exec_module(ap)

    monkeypatch.setenv("PAPER_EMBED_URL", "http://localhost:11434")
    ap._propagate_embed_url("")
    assert os.environ.get("PAPER_EMBED_URL") == "http://localhost:11434", (
        "没给端点却动了环境变量")
    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    ap._propagate_embed_url("")
    assert "PAPER_EMBED_URL" not in os.environ, (
        "没给端点却凭空设了环境变量")
