# -*- coding: utf-8 -*-
"""`scripts/ops/install_embed_server.py` 的判据。

## 盯什么

这个脚本的产物是**凌晨两点才真正执行的那条命令**，所以判据分两类：

1. **安全性质**（不可协商）
   · `--host` 只能是回环 —— 这是个**无鉴权**的 embedding 服务，
     绑到 0.0.0.0 等于把它挂到网上。
   · `--device none -ngl 0` 必须带 —— 本机 `--list-devices` 里没有 Metal 设备，
     但 llama-server **默认仍会试 Metal**，不显式关掉就是启动失败。
   · 环境变量里**不得出现任何 `DYLD_*`** —— launchd 会剥离它们（SIP），
     靠它们才能找 dylib 的二进制**根本起不来**。
2. **可观测性**（这个服务存在的意义就是「凌晨它在」）
   · `KeepAlive` 必须为真 —— 崩一次之后向量腿就永久断了，而没人看日志。

## 判据强度说明

**不**判「服务起来之后向量算得准不准」—— 那是端到端的事，
本文件碰不到也不假装覆盖。这里判的是**命令拼装与安全性质**，
外加「自证用的是最简环境」（launchd 的真实环境）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "ops" / "install_embed_server.py"


def _mod():
    spec = importlib.util.spec_from_file_location("_ies_mod", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_ies_mod"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def m(tmp_path):
    # 2026-10-12：解析命令的判据使用独立 manifest，不依赖开发机下载缓存。
    mod = _mod()
    models = tmp_path / 'models'
    blobs = models / 'blobs';blobs.mkdir(parents=True)
    (blobs / ('sha256-' + 'a' * 64)).write_bytes(b'fixture model')
    (blobs / ('sha256-' + 'b' * 64)).write_bytes(b'larger unrelated model' * 100)
    manifest = models / 'manifests/registry.ollama.ai/library/bge-m3/latest'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'layers': [{'mediaType': 'application/vnd.ollama.image.model',
        'digest': 'sha256:' + 'a' * 64}]}))
    mod.MODELS = models
    return mod


def _flags(plist):
    """把 ProgramArguments 还原成 {flag: value}。

    ⚠ 不能按「隔一个取一个」做 —— `--embedding` 这种**无值**开关
    会把配对整个错位（第一版就是这么写的，E1/E4/E5 全 KeyError）。
    值 = 下一个**不以 `-` 开头**的 token。
    """
    a = plist["ProgramArguments"]
    out, i = {}, 1
    while i < len(a):
        if a[i].startswith("-"):
            nxt = a[i + 1] if i + 1 < len(a) else None
            if nxt is not None and not nxt.startswith("-"):
                out[a[i]] = nxt
                i += 2
                continue
            out[a[i]] = True
        i += 1
    return out


# ─────────── 安全性质 ───────────

def test_E1_host只能是回环(m):
    """⚠ 无鉴权的 embedding 服务绑到 0.0.0.0 = 挂到网上。"""
    p = m.build_plist("/x/blob")
    assert _flags(p)["--host"] == "127.0.0.1", _flags(p)


def test_E2_必须显式关掉Metal(m):
    """本机没有 Metal 设备，但 llama-server 默认会去试。"""
    f = _flags(m.build_plist("/x/blob"))
    assert f["--device"] == "none", f
    assert f["-ngl"] == "0", f
    assert "--embedding" in m.build_plist("/x/blob")["ProgramArguments"]


def test_E3_环境变量里不得有DYLD(m):
    """launchd 会剥离 DYLD_*（SIP）—— 带了反而是给后人埋的误导。"""
    env = m.build_plist("/x/blob")["EnvironmentVariables"]
    for k in env:
        assert not k.startswith("DYLD"), env


def test_E4_端口与权重按参数走(m):
    p = m.build_plist("/x/blob", port=12345, parallel=3)
    f = _flags(p)
    assert f["--port"] == "12345", f
    assert f["--parallel"] == "3", f
    assert p["ProgramArguments"][1] == "-m", p["ProgramArguments"]
    assert p["ProgramArguments"][2] == "/x/blob", p["ProgramArguments"]


def test_E5_parallel默认1(m):
    """llama-server 内部已开 10 线程；超订实测慢 8–14 倍。

    ⚠ 必须验**argparse 的那个默认值**，不能只验 `build_plist` 的形参默认 ——
    初版只验了后者，于是变异台架 U7「parallel 默认拉高」**打不红**：
    改的是 argparse 的 `default=8`，而判据压根没经过它。
    这里真跑一次 CLI 的 `print`，从产出的 plist 里读。
    """
    import subprocess
    import plistlib
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), "print", "--model-path", m.resolve_model()],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    got = _flags(plistlib.loads(r.stdout.encode()))
    assert got["--parallel"] == "1", got
    # 而函数形参的默认也一致（两条路径都得是 1）
    assert _flags(m.build_plist("/x/blob"))["--parallel"] == "1"


# ─────────── 可观测性 ───────────

def test_E6_KeepAlive必须为真(m):
    """凌晨两点它必须在；崩一次之后没人看日志。"""
    assert m.build_plist("/x/blob")["KeepAlive"] is True
    assert m.build_plist("/x/blob")["RunAtLoad"] is True


def test_E7_日志路径必须落在data_root(m):
    p = m.build_plist("/x/blob")
    assert p["StandardOutPath"].endswith("embed_server.out.log"), p
    assert p["StandardErrorPath"].endswith("embed_server.err.log"), p


def test_E8_工作目录必须是仓库根(m):
    p = m.build_plist("/x/blob")
    assert p["WorkingDirectory"] == str(ROOT), p


def test_E9_extra参数追加在末尾(m):
    a = m.build_plist("/x/blob", extra_args="--no-webui")["ProgramArguments"]
    assert a[-1] == "--no-webui", a


# ─────────── 模型解析：宁可拒绝猜 ───────────

def test_E10_从manifest解析权重(m):
    got = m.resolve_model("bge-m3")
    assert Path(got).is_file(), got
    assert got == str(m.MODELS / "blobs" / ("sha256-" + "a" * 64)), got


def test_E11_解析不出时必须拒绝而不是随便挑一个(m):
    """⚠ 「取最大的那个 blob」在只有一个模型时能蒙对，
    目录里一旦有第二个模型就会**静默挑错** ⇒ 宁可报错。"""
    blobs = m.MODELS / "blobs"
    assert len(list(blobs.glob("sha256-*"))) >= 1
    with pytest.raises(FileNotFoundError):
        m.resolve_model("这个模型肯定不存在-xyz")


def test_E12_权重太小必须报出来(tmp_path):
    """自证不是摆设。

    ⚠ 必须造一个**真存在但很小**的文件 —— 初版只传了个不存在的路径，
      `_check_model` 在「文件不存在」那一行就 return 了，
      根本没走到大小检查 ⇒ 变异台架 U14 打不红。
    """
    small = tmp_path / "blob"
    small.write_bytes(b"x" * 1024)
    mod = _mod()
    out = mod._check_model(str(small))
    assert out and out[0].startswith("✗"), out
    assert "不像模型文件" in out[0], out


def test_E13_权重不存在也要报出来():
    mod = _mod()
    out = mod._check_model("/definitely/not/here.db")
    assert out and out[0].startswith("✗"), out
    assert "找不到" in out[0], out

# ─────────── `-ub` 物理批（2026-10-07 加）───────────
#
# ⚠ 这一组盯的是一个**真 bug**：plist 曾经从不传 `-ub`，
#   llama-server 于是用默认物理批 512，把 >512 token 的块整条拒掉
#   （实测 bge-m3 8000 字符 ≈ 1537 token）。
#   调用方 `core.embed_limits` 看到「太长」就降到 800 字符
#   ⇒ **真库 47.5% 的字符进不了向量，而回填日志显示「成功」**。
#   同一份文本：`batch 512` FAIL，`batch 2048` OK 8.1s。

def test_F1_plist必须显式带物理批(m):
    """没有 `-ub` = 交给 llama-server 默认值 = 内容被静默丢弃。"""
    f = _flags(m.build_plist("/x/blob"))
    assert "-ub" in f, ("plist 里没有 -ub ⇒ 用的是 llama-server 默认 512，"
                        "超过 512 token 的块会被整条拒掉：%r" % f)


def test_F2_默认物理批不得是llama_server的默认值512(m):
    """512 是 llama-server 的**默认值**，不是能用的值。

    ⚠ 这条判据点名的是**别的程序的默认值** —— 所以它必须同时
      断言「不是 512」和「是个正数」，否则把 `-ub 0` 也能过。
    """
    v = m.DEFAULT_UBATCH
    assert v != 512, "512 是 llama-server 默认物理批，正是坑的来源"
    assert isinstance(v, int) and v > 0, v


def test_F3_物理批够吃下阶梯第一档且覆盖99_9分位(m):
    """`-ub` 的验收口径：**让阶梯第一档（8000 字符）整条通过**。

    ⚠ 为什么不是「吃下最长的块」：真库最长块 23804 字符 ≈ 4760 token，
      要全覆盖就得 `-ub 4800`，而物理批越大 CPU 峰值内存越高。
      实测（`-ub 2048` + 8000 字符 = 1600 token）**整条通过**，
      剩下那 0.1% 的超长块由阶梯降级到 8000 字符兜底 —— 仍然远好于
      现在的「所有 p90 以上的块都掉到 800 字符」。

    ⚠ token 数**不能靠估算**，靠实测反推。
      初版用 `chars // 5`（0.2 token/字符，纯英文口径），结果**判红**；
      但同一轮实测（真块打真端点）显示 8000 字符真块只产
      `n_tokens = 1183`（≈ 0.148 token/字符）⇒ `-ub 2048` 绰绰有余。
      ⇒ **判据红了是真问题还是换算错了，必须先分清** ——
      这里显然是后者。真库是中英混排（中文 16%），
      而 bge-m3（XLM-R tokenizer）对中英的密度不同，猜不准。
    """
    import sqlite3
    from core.embed_limits import TRUNCATION_LADDER
    db = Path(os.environ['ASSISTANT_TEST_REAL_PAPERS_DB']) if os.environ.get('ASSISTANT_TEST_REAL_PAPERS_DB') else ROOT / 'memory_store/papers.db'
    if not db.is_file():
        pytest.skip("真库不在，跳过（这是内容判据，不是代码判据）")

    # ⚠ 2026-10-07 实测（真块 × 真端点，llama-server 日志 n_tokens）：
    #   8000 字符 → 1183 token；6000 字符真块在 -ub 2048 下整条通过。
    #   取 0.20 token/字符（比实测 0.148 留 35% 余量，比纯英文的 0.2 保守口径一致）。
    #   ⚠ 留余量的理由：全文回填后块会变长，而 token 系数随语种浮动。
    ratio = 0.20

    def tokens(chars):
        return int(chars * ratio) + 1

    # 阶梯第一档必须能过 —— 这是整个修复的成败线
    first = max(TRUNCATION_LADDER)          # 8000
    assert m.DEFAULT_UBATCH >= tokens(first), (
        "阶梯第一档 %d 字符 ≈ %d token，超出 -ub %d ⇒ 它永远过不去，"
        "阶梯只会一路降到 800"
        % (first, tokens(first), m.DEFAULT_UBATCH))

    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        rows = [r[0] for r in conn.execute(
            "SELECT LENGTH(text) FROM chunks WHERE text IS NOT NULL "
            "AND LENGTH(text)>0")]
    finally:
        conn.close()
    if not rows:
        pytest.skip("真库没有非空块，内容覆盖率未验证；不能据空样本报通过")
    lengths = sorted(r for r in rows if r)
    n = len(lengths)
    p999 = lengths[min(n - 1, int(n * 0.999))]
    assert m.DEFAULT_UBATCH >= tokens(p999), (
        "-ub %d 盖不住 p99.9 块（%d 字符 ≈ %d token）"
        % (m.DEFAULT_UBATCH, p999, tokens(p999)))


def test_F4_物理批可被显式覆盖(m):
    p = m.build_plist("/x/blob", ubatch=4096)
    assert _flags(p)["-ub"] == "4096", _flags(p)


def test_F5_长块探针在端点拒收时必须报出来(m, monkeypatch):
    """⚠ 探针的正控：端点说「too large」时，必须**点名后果**。

    「报告里出现一个警告」太弱 —— 必须说清**丢的是什么**
    （47.5% 字符）、**为什么回填还说成功**，以及**怎么修**。
    """
    class Boom(Exception):
        def read(self):
            return (b'{"error":{"message":"input (1537 tokens) is too large '
                    b'to process. increase the physical batch size '
                    b'(current batch size: 512)"}}')

    import urllib.request
    real = urllib.request.urlopen

    def fake_urlopen(req, timeout=None):
        # /health 放过，/v1/embeddings 抛
        if "/health" in req.full_url:
            return real(req, timeout=timeout)
        raise Boom("HTTP 500")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = m._probe_long_chunk("http://127.0.0.1:1")
    text = "\n".join(out)
    assert "被拒" in text, out
    assert "物理批" in text, out
    assert "800 字符" in text, out
    assert "-ub" in text, out
    assert "47.5%" in text, out


# ── 2026-10-13 加：CLI 必须能自查 ─────────────────────────────────
#
# ⚠⚠ 为什么这一条值得单独立判据
#
# 那天用户正要照着这个脚本敲命令，我去查它的用法，`--help` **直接崩**：
#
#   ValueError: unsupported format character '?' (0x5b57) at index 95
#
# 病因：argparse 会对 help 串**再做一次** `% params` 格式化。
# 那条 help 里写的是 `47.5%% 字符进不了向量`（`%%` 是为了给自己的
# `% DEFAULT_UBATCH` 插值转义用的）⇒ 插值后变成**裸 `%`** ⇒
# 再被 argparse 格式化一次就炸。
#
# ⇒ 判别式：**help 串里要出现字面百分号，必须为「传给 argparse 的那个
#    字符串」转义两次**（或干脆不用 `%`-插值，改拼接）。
#
# ⚠ 危害不是「帮助不好看」，而是 **CLI 连自查都做不到** ——
#   用户没法自己确认参数，只能来问。

class TestCliCanDescribeItself:
    def test__help不崩(self):
        """真的跑一遍 `--help`，不许只看源码。"""
        import subprocess
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, \
            "--help 退出码 %d：%s" % (r.returncode, (r.stderr or "")[-300:])
        assert "--ubatch" in r.stdout, "帮助里没有 --ubatch"

    def test_百分号在帮助里原样出现(self):
        """⚠ 判「字面百分号**真的印出来了**」，而不只是「没崩」。

        逃逸过度（把 `%%` 写成 `%%%%`）同样能通过「不崩」那条，
        而用户会在帮助里看到 `47.5%%`。
        """
        import subprocess
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            capture_output=True, text=True, timeout=120)
        assert "47.5%" in r.stdout, \
            "帮助里的百分号没原样印出：%r" % r.stdout[-400:]
        assert "47.5%%" not in r.stdout, "百分号转义过度，帮助里出现 `47.5%%`"

    def test_所有带argparse的脚本都能打印help(self):
        """⚠⚠ 泛化到 `scripts/` 全体 —— 这一条的收益与它一样便宜。

        逐个真跑 `--help`；退出码非 0 的列进失败信息，
        而不是笼统说「有一个坏了」。
        """
        import subprocess
        scripts_dir = ROOT / "scripts"
        bad = {}
        for f in sorted(scripts_dir.glob("*.py")):
            src = f.read_text(encoding="utf-8", errors="replace")
            if "argparse" not in src or 'if __name__' not in src:
                continue
            r = subprocess.run([sys.executable, str(f), "--help"],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                bad[f.name] = (r.stderr or "").strip().splitlines()[-1:] or [""]
        assert not bad, "这些脚本的 --help 崩了（命令自查不了）：\n%s" % bad
