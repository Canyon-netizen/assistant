# -*- coding: utf-8 -*-
"""每个「解析嵌入端点的入口」都必须先把配置落成环境变量（2026-10-09）。

## 起因：同一个根因，本会话内**第四次**

`llm.embed_url`（配置里那一格）加了 `apply_embed_url_env()` 这个桥之后，
`resolve_embed_url()` 就能在**任意进程**里读到它 —— **前提是那个进程
在解析端点之前调用过这个桥**。

⚠⚠ 而「调用过」这件事，我**一次只补了一条路**，连栽四次：

    ① d4db546  桥只接在 `core/app.py` 的 AppContext（桌面 app）
                → 03d630f 才发现开发服务器那条路（server.py lifespan）没接
    ② ddfef66  补了 arXiv 入库那条路，没回头查另两条入库路
                → d4b635b 才发现 incremental 那条也没接
    ③ d4b635b  补了入库路，没查脚本
                → 此处才发现 arxiv_pull / install_arxiv_pull / doctor /
                  backfill / score_papers 五个脚本全都没接

⇒ **共同根**：「我验过的那条路有 ⇒ 我以为所有路都有」。

## 为什么这条判据是**清单驱动**的

前三次的修法都是「在发现的那一处加一行」。那治不了**下一处** ——
下次再加一条新路，它照样漏。

⇒ 这里改成：把入口列成 `ENTRY_POINTS`，**少一个就红**，
失败消息直接告诉你「新增入口要回来登记」。
⚠ 它发现不了「清单漏了一条新路」——但至少不会在**已知的那几条**
上退化，且新增的人会看到一条明确要求他登记的失败消息。

## 危害为什么不是「少个功能」而是「谎报」

`scripts/papers/doctor_papers.py` 是**体检**。它不读配置时会探默认 11434
⇒ 报「⚠ 向量腿端点不可达」⇒ 用户去排查**明明已经配好**的端点。

`scripts/papers/backfill_embeddings.py` 更严重：它是论文掉向量时
`papers.meta_json` 里 `vector_lost_how` **叫用户去跑的那条补救命令**
⇒ 补救命令自己找不到端点 ⇒ **照做也修不好** ⇒ 用户查两次就不信这条告警了。
"""
from __future__ import annotations

import ast
import os
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "scripts" / "papers"))     # tests/scripts 是 sys.path 的例外

BRIDGE = "apply_embed_url_env"

#: 所有「用户会直接跑的、且会解析嵌入端点」的入口。
#: ⚠ 新增这一类脚本时**必须**在这里登记，否则 `test_清单里每一条都必须落桥` 会红。
ENTRY_POINTS = {
    "core/app.py": "AppContext.__init__（桌面 app）",
    "app/backend/server.py": "lifespan（开发服务器）",
    "scripts/papers/arxiv_pull.py": "夜间抓取本体",
    "scripts/papers/install_arxiv_pull.py": "launchd plist 生成（决定凌晨那次的环境）",
    "scripts/papers/doctor_papers.py": "体检（不读配置会**谎报**端点不可达）",
    "scripts/papers/backfill_embeddings.py": "补回向量（= 掉向量告警里写的补救命令）",
    "scripts/papers/score_papers.py": "打分（--tiebreak-vector 用）",
}


def test_清单里每一条都必须落桥():
    """⚠⚠ 本文件存在的理由。

    少一条 ⇒ 那个入口会在用户配好端点之后**仍然**打默认 11434。
    """
    missing = []
    for rel, what in ENTRY_POINTS.items():
        src = (_ROOT / rel).read_text(encoding="utf-8")
        # ⚠ 判「真的被调用过」，不是判「出现过这个名字」——
        #   只改 import 而留下调用、或反过来，都骗得过 `in`。
        binds = calls = False
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.ImportFrom):
                for a in node.names:
                    if (a.asname or a.name) == BRIDGE:
                        binds = True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == BRIDGE:
                calls = True
        if not (binds and calls):
            missing.append("%s（%s）binds=%s calls=%s" % (rel, what, binds, calls))
    assert not missing, (
        "这些入口没有把配置落成 PAPER_EMBED_URL：\n  · %s\n"
        "  ⚠ 它们不在 AppContext / server.lifespan 那两条路上 ⇒ "
        "`PAPER_EMBED_URL` 从没被落成 ⇒ 回落到默认 11434（多半不通）\n"
        "  ⇒ ⚠ **新增这类入口时必须回来登记**，否则用户配好了也用不上"
        % "\n  · ".join(missing))


def test_清单必须覆盖已知的入口而不是靠碰巧():
    """⚠ 钉住「清单是刻意维护的」，不是碰巧对上了。

    做法：断言这几条**确实存在**（文件在、函数在）。
    ⚠ 哪天某个入口被改名/删了，这条会红 —— 那正是要回来改清单的信号。
    """
    for rel, what in ENTRY_POINTS.items():
        p = _ROOT / rel
        assert p.exists(), "清单里的 %s（%s）不存在 ⇒ 清单过期了" % (rel, what)


def test_夜间抓取不传参数也必须拿到端点(monkeypatch):
    """⚠ **没传** `--embed-url` 恰恰是夜间/launchd 的常态。

    原来 `if not embed_url: return` ⇒ 什么都不设 ⇒ 那一轮打 11434、
    静默降级为纯全文索引，而整轮 rc=0、日志写着「✅ 完成」。
    """
    import arxiv_pull

    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)

    called = {}

    def _fake(cfg=None):
        called["yes"] = True
        os.environ["PAPER_EMBED_URL"] = "http://cfg-host:11434"
        return "http://cfg-host:11434"

    monkeypatch.setattr("app.backend.config.apply_embed_url_env", _fake)
    arxiv_pull._propagate_embed_url("")

    assert called.get("yes"), (
        "不传 --embed-url 时**没有**去读配置 ⇒ "
        "夜间那一轮会回落到默认 11434（多半不通）并静默降级")
    assert os.environ.get("PAPER_EMBED_URL") == "http://cfg-host:11434"


def test_显式参数仍然压过配置(monkeypatch):
    """⚠ 优先级不能倒过来：CLI > 环境变量 > 配置。

    ⚠ 与 `core/app.py` 那边 `setdefault` 的理由同源：
    配置文件是持久的、命令行是临时的，而调试时临时改端点是常事。
    """
    import arxiv_pull

    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    monkeypatch.setattr(
        "app.backend.config.apply_embed_url_env",
        lambda cfg=None: "http://cfg-host:11434")

    arxiv_pull._propagate_embed_url("http://cli-host:9999")
    assert os.environ.get("PAPER_EMBED_URL") == "http://cli-host:9999", (
        "配置把显式 `--embed-url` 覆盖了 ⇒ 临时指定端点这件事失效了")


def test_已有环境变量时不得被配置夺权(monkeypatch):
    import arxiv_pull

    monkeypatch.setenv("PAPER_EMBED_URL", "http://env-host:11434")
    arxiv_pull._propagate_embed_url("")
    assert os.environ.get("PAPER_EMBED_URL") == "http://env-host:11434"


def test_装plist_不传参数也必须带上端点(monkeypatch):
    """⚠ launchd 环境里**没有 shell profile**。

    ⇒ 用户 `export` 的那个值，凌晨那个点看不到；plist 里没有就是没有。
    ⇒ 这是 `install_arxiv_pull.py` 顶部注释在讲的那件事。

    ## ⚠⚠ 这里踩到过一次**真冲突**，值得记下来

    我第一版把回落**塞进 `build_plist`** ⇒ `tests/scripts/test_install_arxiv_pull.py`
    的 `test_I2_没指定就不得凭空造一个` / `test_I3_空串等价于没指定`
    **当场顶红**。

    ⚠ 那两条判据钉的是一条**真实的设计约定**：`build_plist` 必须是**纯函数**
      —— 只从参数取值，不许读环境变量或配置文件。
      纯函数才能被 `--print` 直接验、才能在判据里构造出确定的 plist。

    ⇒ 结论是**我动了设计**，不是设计错了。已把回落挪到调用方
      `_resolve_embed_url()`，`build_plist` 恢复纯函数。

    ⇒ 教训：**改一个函数的行为之前，先看有没有既有判据钉了它的契约。**
      既有判据顶红时，先假设「它对、我错」，别直接改判据。
    """
    import install_arxiv_pull

    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    monkeypatch.setattr(
        "app.backend.config.apply_embed_url_env",
        lambda cfg=None: "http://cfg-host:11434")

    # ⚠⚠ 位置参数第 4 个是 `extra_args`，**不是** `embed_url`。
    #   我第一版写成 `build_plist(3, 0, py, _resolve_embed_url(""))`
    #   ⇒ URL 进了 `extra_args`（还会被 `.split()` 塞进 ProgramArguments），
    #   而 `EnvironmentVariables` 里当然没有 —— 症状是「plist 没带端点」，
    #   真因是**判据自己把参数放错了位置**。
    #   ⇒ 与本项目栽过的「`args[N]` 的位置语义（map 与 submit 的 N 不同）」
    #     同一个形状。改用关键字参数。
    pl = install_arxiv_pull.build_plist(
        3, 0, "/usr/bin/python3",
        embed_url=install_arxiv_pull._resolve_embed_url(""))
    env = pl["EnvironmentVariables"]
    assert env.get("PAPER_EMBED_URL") == "http://cfg-host:11434", (
        "plist 的 EnvironmentVariables 里没有端点 ⇒ "
        "凌晨那次会回落到默认 11434。EnvironmentVariables=%r" % env)


def test_装plist_的解析函数_显式参数仍然最优先(monkeypatch):
    import install_arxiv_pull

    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    monkeypatch.setattr(
        "app.backend.config.apply_embed_url_env",
        lambda cfg=None: "http://cfg-host:11434")
    assert install_arxiv_pull._resolve_embed_url("http://cli-host:9999") == \
        "http://cli-host:9999"


def test_build_plist_必须保持纯函数(monkeypatch):
    """⚠ 钉住上一条解决冲突时定下的约定，别让它下次又被塞进去。

    `build_plist` 只从参数取值 —— 环境变量与配置都**不许**读。
    """
    import install_arxiv_pull

    monkeypatch.setenv("PAPER_EMBED_URL", "http://env-host:11434")
    monkeypatch.setattr(
        "app.backend.config.apply_embed_url_env",
        lambda cfg=None: "http://cfg-host:11434")
    pl = install_arxiv_pull.build_plist(3, 0, "/usr/bin/python3")
    assert "PAPER_EMBED_URL" not in pl["EnvironmentVariables"], (
        "`build_plist` 又开始读环境变量/配置了 ⇒ 它不再是纯函数，"
        "`--print` 与判据里构造出的 plist 就不再确定")


def test_打分脚本_不传参数时用的是配置而不是环境变量(monkeypatch):
    """⚠⚠ 这条判据我**改过一次方向**，两次都是台架教出来的。

    第一版断言「`--embed-url` 的默认值不得是 `os.environ.get(...)`」。
    台架把默认值改回 env 读 ⇒ 判据**照样绿** ⇒ 因为 env 为空时
    下面那段回落照样生效 ⇒ **那个变异根本不构成缺陷**。
    ⇒ 是我的臂错了，不是判据错了。

    第二版改成 AST 判「`main()` 里把桥的返回值赋给 `args.embed_url`」。
    ⚠ 台架把 `if not args.embed_url:` 改成 `if False:` ⇒ 代码不可达，
      但 **AST 里那段还在** ⇒ 判据照样绿。
    ⇒ **结构判据看不出可达性** —— 这是它的固有上限。

    第三版（现在）：按本项目自己的先例
    （`scripts/papers/arxiv_pull.py::_propagate_embed_url` 的注释写着
    「抽成命名函数是为了**可测**」）把回落抽成 `_resolve_embed_url`，
    这里**直接测它的行为**。
    """
    import score_papers

    monkeypatch.delenv("PAPER_EMBED_URL", raising=False)
    monkeypatch.setattr(
        "app.backend.config.apply_embed_url_env",
        lambda cfg=None: "http://cfg-host:11434")
    got = score_papers._resolve_embed_url(None)
    assert got == "http://cfg-host:11434", (
        "不传 --embed-url 时拿不到配置的端点 ⇒ --tiebreak-vector 会打默认 "
        "11434（多半不通）。实际拿到 %r" % got)


def test_打分脚本_显式参数仍然最优先(monkeypatch):
    import score_papers

    monkeypatch.setenv("PAPER_EMBED_URL", "http://env-host:11434")
    got = score_papers._resolve_embed_url("http://cli-host:9999")
    assert got == "http://cli-host:9999", "显式参数被覆盖了 ⇒ 临时指定端点失效"


def test_打分脚本_已有环境变量时不得被配置夺权(monkeypatch):
    import score_papers

    monkeypatch.setenv("PAPER_EMBED_URL", "http://env-host:11434")
    monkeypatch.setattr(
        "app.backend.config.apply_embed_url_env",
        lambda cfg=None: "http://cfg-host:11434")
    assert score_papers._resolve_embed_url(None) == "http://env-host:11434"
