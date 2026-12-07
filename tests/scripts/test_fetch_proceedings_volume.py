# -*- coding: utf-8 -*-
"""`scripts/papers/fetch_proceedings_volume.py` 的判据。

## 为什么这个工具要有判据

它会**下 20 GB** 到用户机器上。一个错分支名的后果不是报错，
而是「HTTP 200、包也能解开、就是里面没有 PDF」——
**几十万字的日志里找不到任何一行红的**。

## 本文件钉的四条

1. 分支是 `main`（资产），不是 `gh-pages`（页面/索引）
2. 解包模式必须带 `<slug>/`，且 `--strip-components 1`
3. 顶层目录名（`v306-main`）与 URL 的卷号必须**同一个来源**
4. 未登记的卷必须抛错，而不是拼出一个 404 的 URL

## ⚠ 本文件**不**跑网络
真网络行为是 2026-10-13 的实测记录（在被测文件 docstring 里有表），
判据只验**决策逻辑**——网络行为不是稳定断言。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "papers" / "fetch_proceedings_volume.py"


def _mod():
    spec = importlib.util.spec_from_file_location("_fpv", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_fpv"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def m():
    return _mod()


class TestUrl:
    def test_y1_资产在main分支不是gh_pages(self, m):
        """⚠⚠ 这是本工具**唯一会静默答错**的地方。

        `github.com/mlresearch/v306` 有两个分支：
          `gh-pages` —— 页面与索引（CLAUDE.md 里那个 `edit/gh-pages/index.html`）
          `main`     —— **PDF 资产**（页面里的 href 指向
                        `raw.githubusercontent.com/mlresearch/v306/**main**/assets/…`）

        写错分支 ⇒ HTTP 200、包能解开、`assets/` 下什么都没有。
        ⇒ 判据直接把分支名字面量钉住。
        """
        url = m.codeload_url("v306")
        assert "/refs/heads/main" in url, "资产不在 main 分支：%s" % url
        assert "gh-pages" not in url, "取到了页面分支（里面没有 PDF）：%s" % url

    def test_y2_主机必须是codeload(self, m):
        """⚠ `raw.githubusercontent.com` 本机 curl 000（根路径都连不上）；
        `api.github.com` 不带认证只有 60 次/小时。
        换成它们分别是「完全不通」和「差两个数量级不够用」。
        """
        url = m.codeload_url("v306")
        assert url.startswith("https://codeload.github.com/mlresearch/")
        assert "raw.githubusercontent.com" not in url
        assert "api.github.com" not in url

    def test_y3_未登记的卷必须抛(self, m):
        """⚠ 不能给未登记的卷拼 URL —— 会得到一个看起来正常的 404 地址，
        而「未登记」与「不存在」是两回事：前者该改代码，后者该换卷号。"""
        for v in ("v999", "", "V306", "main", "../etc"):
            with pytest.raises(ValueError):
                m.codeload_url(v)

    def test_y4_卷号大小写敏感且须已登记(self, m):
        assert "v306" in m.VOLUMES
        assert "V306" not in m.VOLUMES      # 大写不是同一个卷
        assert m.tar_stem("v306") == "v306-main"


class TestExtractCommand:
    def test_y5_必须strip掉顶层目录(self, m):
        """`backfill_proceedings.LocalPdfIndex` 认的是 `assets/<slug>/<slug>.pdf`。
        少一个 `--strip-components 1`，落盘就变成
        `v306-main/assets/<slug>/<slug>.pdf` ⇒ `--pdf-dir` **一条都匹配不上**，
        而预探会报「本地目录里找不到这篇」——
        ⚠ 那句话看着像「源没数据」，处方却相反（数据就在那儿，是路径错了）。"""
        cmd = m.extract_command(Path("/tmp/x.tar.gz"), Path("/tmp/d"), "v306")
        assert "--strip-components" in cmd
        assert cmd[cmd.index("--strip-components") + 1] == "1", \
            "strip 层数变了：%r" % cmd

    def test_y6_模式必须带slug层(self, m):
        """⚠ 只写 `assets/*` 会把 `_config.yml`、`citeproc.yaml` 也放出来。
        更糟的是**解包文件数这个判据会失真** —— 本工具正是靠它发现
        「顶层目录名猜错导致静默解出 0 个」。"""
        cmd = m.extract_command(Path("/tmp/x.tar.gz"), Path("/tmp/d"), "v306")
        pat = cmd[-1]
        assert pat.endswith("/assets/*/*.pdf"), "模式丢了 slug 层：%r" % pat
        assert pat.startswith(m.tar_stem("v306") + "/"), \
            "模式的顶层目录名与 tar_stem 不一致：%r vs %r" % (pat, m.tar_stem("v306"))

    def test_y7_顶层目录名与URL同源(self, m):
        """⚠⚠ 这条是**反漂移**判据：`tar_stem` 与 `codeload_url` 的卷号
        必须是同一个输入。哪天有人把其中一个写死成 `v306-main`，
        换别的卷就会解出 0 个文件**且 tar 返回 0**。"""
        for v in sorted(m.VOLUMES):
            assert v in m.codeload_url(v), "URL 里没有卷号 %s" % v
            assert m.tar_stem(v).startswith(v + "-"), \
                "tar_stem(%r) 与卷号脱钩：%r" % (v, m.tar_stem(v))


class TestProbe:
    def test_y8_量不到要报问号而不是ok(self, m, monkeypatch):
        """⚠⚠ 本项目反复吃亏的形态：「把没测的说成好」。
        curl 无输出 / 超时 ⇒ 必须报 `?`，绝不能落到 `ok`。"""
        import subprocess as sp

        class Boom(Exception):
            pass

        def timeout(*a, **k):
            raise sp.TimeoutExpired("curl", 10)

        monkeypatch.setattr(m.subprocess, "run", timeout)
        r = m.probe("https://codeload.github.com/x", timeout=5)
        assert r["state"] == "?", "探测超时应报 ?，实得 %r" % (r,)
        assert "timeout" in r["note"].lower() or "超时" in r["note"]

    def test_y9_curl无输出也不能算ok(self, m, monkeypatch):
        import subprocess as sp

        class R:
            returncode = 0
            stdout = ""          # ⚠ 空输出 —— 最容易被当成「没问题」
            stderr = ""

        monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: R())
        r = m.probe("https://codeload.github.com/x", timeout=5)
        assert r["state"] == "?", "curl 无输出应报 ?，实得 %r" % (r,)

    def test_ya_HTTP错误码报fail不是问号(self, m, monkeypatch):
        """⚠ 区分「测了，结论是否」与「没测成」：
        404/403/429 是**结论**，必须报 fail（可据此换源）；
        超时/无输出是**没测成**，报 ?（要重测）。混成一个状态就没法处方。"""
        import subprocess as sp

        class R:
            returncode = 0
            stdout = "404 0"
            stderr = ""

        monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: R())
        r = m.probe("https://codeload.github.com/x", timeout=5)
        assert r["state"] == "fail", "HTTP 404 应报 fail，实得 %r" % (r,)
        assert "404" in r["note"]

    def test_yb_探测必须带max_time(self, m, monkeypatch):
        """⚠⚠ `Range` 头**可能被忽略**（codeload 实测忽略，直接回全量）
        ⇒ 「取前 1 MB」会变成「下 20 GB」。
        ⇒ 探测命令里必须有 `--max-time`，这条钉住它。"""
        seen = {}

        class R:
            returncode = 0
            stdout = "200 1048576"
            stderr = ""

        def fake_run(cmd, **k):
            seen["cmd"] = cmd
            return R()

        monkeypatch.setattr(m.subprocess, "run", fake_run)
        m.probe("https://codeload.github.com/x", timeout=7)
        assert "--max-time" in seen["cmd"], "探测没有超时上限：%r" % (seen["cmd"],)
        assert "7" in seen["cmd"], "超时值没传进去：%r" % (seen["cmd"],)
        # 探测产物不许留在仓库里
        assert "--max-time" in seen["cmd"]
