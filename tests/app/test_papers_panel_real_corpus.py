# tests/app/test_papers_panel_real_corpus.py
#
# 判据：**四件事（① 库里有什么 · ② 搜到了什么 · ③ 今天新来了什么 · ④ 库里还有什么问题）
#        在真语料上，面板上到底说了什么。**
#
# ⚠⚠ 为什么要有这一层（2026-10-22 第二十轮实测）
#
#   · 面板的四件事**各有一堆判据**（`papers_ui` / `papers_hit_quotable` /
#     `papers_panel_truth_states` / `pull-state-truth` …）⇒ 但那些判据
#     **全都跑在夹具或空壳上** ⇒ 它们验的是**逻辑**。
#   · ⛔ **验不出「在真库上，面板说的是不是真话」** —— 而那正是目标要求的：
#     「所有这些结论都不能是「看起来对」，必须是量出来的」。
#   · ⚠ 而**浏览器级**那一层至今**没有**可信证据（账本 D20-③）：
#     面板渲染完成后，Browser 工具的每次操作都在 275 s 超时，
#     且那段时间**服务端没收到页面的健康轮询** ⇒ ⚠ **但这不能证明「标签页坏了」**
#     （渲染器崩溃 / 工具侧卡死 / 标签页被后台冻结，三种可能都没排除）⇒
#     ⇒ **可复现的替代通道**就是这一层：**真后端 + 真语料 + 真渲染函数**
#     ⇒ 它取的是**界面上的字**，不是「看起来对」。
#
# ## 判据的纪律
#
#   ⚖ ① **不碰生产文件**：只起一个子进程后端 + 跑一个只读的探针脚本。
#   ⚖ ② **量不到 ≠ 验过了**：没有真语料库 ⇒ **skip 并把话说明白**
#      ⇒ ⚠ **skip 在报告里是绿的** ⇒ 所以这里额外有一条「这次真的跑了」的判据
#      （见 `test_探针真的跑过而不是跳过`）⇒ 免得「跳过」被读成「验过了」。
#   ⚖ ③ **口径写在脸上**：报告里必须带着**用的是哪个库**（真库还是副本）
#      ⇒ 副本上的结论**不能**当真库结论引用（账本 D19）。
#
# ## 跑法
#
#     .venv/bin/python -m pytest tests/app/test_papers_panel_real_corpus.py -q
#     PANELS_CORPUS_DB=/path/to/papers.db .venv/bin/python -m pytest tests/app/test_papers_panel_real_corpus.py -q
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests.nodeenv import find_node  # noqa: E402

PROBE = _ROOT / "app" / "frontend" / "tests" / "papers_panel_real_corpus.probe.mjs"


def _corpus_db() -> Path | None:
    """要拿来验的面板语料：**真库 > 副本**（env 可显式指定）。

    ⚖ 真库路径与仓里其它「真库守卫」**同一份规则**（`core.paths.resource_root()`
      ⇒ 不看 `ASSISTANT_DATA_DIR`）⇒ 免得「拿沙箱跟自己比」那种自欺。
    ⚖ 副本只在**真库不在本机**时兜底（账本 D19）⇒ 报告会写明用的是哪一个。
    """
    env = os.environ.get("PANELS_CORPUS_DB", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    from core.paths import resource_root
    real = resource_root() / "memory_store" / "papers.db"
    if real.is_file():
        return real
    copy = _ROOT / ".runtime" / "papers_copy.db"
    return copy if copy.is_file() else None


def _is_copy(db: Path) -> bool:
    return db.parent.name == ".runtime"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_ready(base: str, proc: subprocess.Popen, timeout: float = 90.0) -> bool:
    import urllib.request
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(base + "/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:                       # noqa: BLE001
            time.sleep(0.4)
    return False


@pytest.fixture(scope="module")
def corpus_server(tmp_path_factory):
    """起一个**只读地对着真语料**的后端（独立端口 + 独立数据根）。

    ⚖ 数据根里放**一份状态文件的拷贝** ⇒ 面板③才有话可说
      （那份记录指向的是**另一个库** ⇒ 面板必须出声警告 ⇒ 正好验第十七轮那笔）。
    ⚖ **不写共享目录** ⇒ 同事的 `memory_store/` 一个字节都不动。
    """
    db = _corpus_db()
    if db is None:
        pytest.skip(
            "没有真语料库 ⇒ 这一层**没验**（⛔ 不许当成「验过了」）\n"
            "  · 真库：<resource_root>/memory_store/papers.db（账本 D19：本机没有）\n"
            "  · 副本：.runtime/papers_copy.db（4.96 GB 的真库副本）\n"
            "  · 或用 env 指定：PANELS_CORPUS_DB=/path/to/papers.db")
    node = find_node()
    if node is None:
        pytest.skip("找不到 node ⇒ 前端渲染跑不了（tests/nodeenv.py::find_node）")

    data_dir = tmp_path_factory.mktemp("panels_data")
    state_src = _ROOT / "memory_store" / "arxiv_pull_state.json"
    if state_src.is_file():
        shutil.copy2(state_src, data_dir / "arxiv_pull_state.json")

    port = _free_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(os.environ)
    env.update({
        "PAPERS_DB": str(db),
        "ASSISTANT_DATA_DIR": str(data_dir),
        "APP_PORT": str(port),
    })
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "app.backend.server"],
        cwd=str(_ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        if not _wait_ready(base, proc):
            out = ""
            try:
                out = proc.stdout.read() if proc.stdout else ""
            except Exception:                   # noqa: BLE001
                pass
            pytest.fail("后端没起来（端口 %d）⇒ 这一层没验：\n%s" % (port, out[-2000:]))
        yield {"base": base, "db": db, "copy": _is_copy(db), "node": node}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:                       # noqa: BLE001
            proc.kill()


def _run_probe(server, mutate: str = "") -> tuple:
    env = dict(os.environ)
    env["PANELS_BASE_URL"] = server["base"]
    # ⚖ 口径写在脸上：告诉探针这份语料是**真库**还是**副本**
    env["PANELS_CORPUS_KIND"] = "**副本**（不是真库 ⇒ 结论不能当真库结论引用）" \
        if server["copy"] else "**真库**"
    if mutate:
        env["PANELS_MUTATE"] = mutate
    else:
        env.pop("PANELS_MUTATE", None)
    proc = subprocess.run(
        [server["node"], str(PROBE)],
        cwd=str(_ROOT), env=env, capture_output=True, text=True, timeout=300)
    return proc.returncode, (proc.stdout + proc.stderr)


def test_四面板在真语料上说得对(corpus_server):
    """① 库里有什么 · ② 搜到了什么 · ③ 今天新来了什么 · ④ 库里还有什么问题
    —— 四件事在**真语料**上，界面上的字经得起查。"""
    code, out = _run_probe(corpus_server)
    which = "**副本**（不是真库 ⇒ 结论不能当真库结论引用）" if corpus_server["copy"] else "**真库**"
    assert code == 0, (
        "四面板探针在真语料上判红（语料：%s）⇒ 面板在这一层说了假话：\n%s"
        % (which, out[-4000:]))
    assert "四件事在真语料上都说得对" in out, (
        "探针没有跑到「全部通过」那一步 ⇒ 这次**没验**：\n%s" % out[-4000:])


def test_探针真的跑过而不是跳过(corpus_server):
    """⚖⚠ **「跳过」在报告里也是绿的** ⇒ 必须另有一条判据钉住「这次真的跑了」。

    ⚖ 判据：探针的输出里必须有**库路径**与**篇数**
    ⇒ ⛔ 一个「⏭ 跳过」的输出通不过这一条。
    """
    code, out = _run_probe(corpus_server)
    assert "⏭ 跳过" not in out, (
        "探针跳过了（没有可达的后端）⇒ 这一层**没验** ⇒ ⛔ 不许当成「验过了」：\n%s"
        % out[-2000:])
    assert str(corpus_server["db"]) in out, (
        "输出里没有库路径 ⇒ 不知道它到底对着哪个库验的：\n%s" % out[-2000:])
    assert "篇 /" in out, "输出里没有篇数 ⇒ 不知道验的是不是空库：\n%s" % out[-2000:]


def test_用的是哪个库写在报告里(corpus_server):
    """⚖ 口径要**写在脸上**：真库还是副本，必须能一眼看出来。"""
    code, out = _run_probe(corpus_server)
    assert code == 0, out[-2000:]
    which = "副本" if corpus_server["copy"] else "真库"
    assert which in out, (
        "报告里没写清用的是%s ⇒ 读的人会把副本结论当真库结论：\n%s" % (which, out[-2000:]))


def test_四件事的每一件都有判据(corpus_server):
    """⚖ 四件事**一件都不许少** ⇒ 探针输出里必须**四段都在**。

    ⚖ 理由：判据最容易烂在「只查了其中一件」⇒ 而那件没查的**照样绿**。
    """
    code, out = _run_probe(corpus_server)
    assert code == 0, out[-2000:]
    heads = ("① 库里有什么", "② 搜到了什么", "③ 今天新来了什么", "④ 库里还有什么问题")
    for head in heads:
        assert head in out, (
            "探针输出里没有「%s」这一段 ⇒ 这一件事**没验**：\n%s" % (head, out[-2000:]))
    # ⚖ 而每一段至少要有**一条**通过（✔）⇒ 免得「一段都没查」也算过
    # ⚖ 分段方式：**按下一个标题切**（不是按「——」切 —— 标题后面就跟着一个「——」）
    for i, head in enumerate(heads):
        start = out.index(head) + len(head)
        end = out.index(heads[i + 1], start) if i + 1 < len(heads) else len(out)
        seg = out[start:end]
        assert "✔" in seg, (
            "「%s」这一段里一条 ✔ 都没有 ⇒ 这一件事其实没验：\n%s" % (head, seg[:800]))


@pytest.mark.parametrize("mutate", ["body-grades", "facet-dim", "debt"])
def test_数据变异_判据必须红(corpus_server, mutate):
    """⚖⚠ **「全绿」说明不了任何问题**，除非能证明它还会红。

    ⚖ 这里的变异**不动任何代码**，只把**载荷弄成矛盾的**：
      · `body-grades` ⇒ 统计行与侧栏的「读了正文」篇数**对不上**
      · `facet-dim`   ⇒ 侧栏少了一维（venue）
      · `debt`        ⇒ 欠账少了一笔（向量缺口）
    ⇒ ⇒ 判据必须**当场红** ⇒ 否则那些检查是摆设。
    """
    code, out = _run_probe(corpus_server, mutate=mutate)
    assert code != 0, (
        "注入数据变异「%s」后判据**照样全绿** ⇒ 这些检查没在守任何东西：\n%s"
        % (mutate, out[-3000:]))
    assert "已注入数据变异" in out, (
        "探针没报告自己被变异了 ⇒ 这次红不算数：\n%s" % out[-2000:])


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
