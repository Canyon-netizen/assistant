# -*- coding: utf-8 -*-
"""判据：**视觉层**那条通道在**真浏览器 · 真后端 · 真语料**上跑出来的东西是真的。

## 这道判据钉的是什么

⚖ `tests/e1/test_ui_visual_channel.py` 钉的是「**通道存在**」
（配方在仓里 · 自检绿 · 不许撒谎 · 不许退化成数据层）。
⇒ ⇒ **这一道**钉的是「**通道跑出来的东西是真的**」。

⚖⚠ **为什么数据层那一族不够**（账本 §2.4 最后一行标着 ⛔「至今没人验过」）：
本仓已经有**真后端 + 真语料**的**数据层**探针
（`app/frontend/tests/papers_panel_real_corpus.probe.mjs` ⇒ 逐字取**载荷**）
⇒ ⇒ 但它**量不到**「**用户在屏幕上看得见吗**」
⇒ ⇒ jsdom 那一层**更量不到**（它没有排版 ⇒ `getBoundingClientRect()` 恒为 0）
⇒ ⇒ 「**元素在 DOM 里**」与「**用户看得见**」在那两层**长得一模一样**
⇒ ⇒ 而「**藏起来但还在**」（`display:none` · 零尺寸）正是界面那一族最常见的病。

## 四条纪律

⚖ ① **量不到 ≠ 验过了**：没有浏览器 / 没有真库 ⇒ **skip 并把话说明白**
   ⇒ ⚠ **skip 在报告里是绿的** ⇒ ⇒ 所以另有一条「这次真的跑了」的判据。
⚖ ② **每条判据都要有一条对应变异**：这里那条变异是**视觉的** ——
   把第四件事 `display:none` ⇒ ⇒ 它**还在 DOM 里**，但**用户看不见**
   ⇒ ⇒ 探针必须报「不可见」⇒ ⇒ 而这正是 jsdom 那一层**天然看不见**的东西。
⚖ ③ **口径写在脸上**：报告里必须带着**用的是哪个库**（真库还是副本）。
⚖ ④ **不许拿「有字」当「有内容」**：加载占位符（例：「库统计：读取中…」）
   **不算数** ⇒ ⇒ 每一件事都有**就绪判据**。

⚠ **本文件要真浏览器 + 真库** ⇒ ⇒ CI 上多半是 **skip**
⇒ ⇒ 所以「没跑」这件事必须**写在脸上**（见 ①）。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_PROBE = _ROOT / "scripts" / "probes" / "probe_ui_visual.py"

sys.path.insert(0, str(_ROOT))

from scripts.probes.browser_env import find_chromium  # noqa: E402


def _corpus_db() -> Optional[Path]:
    """要拿来验的语料库：**真库**（与仓里其它「真库守卫」同一份规则）。"""
    try:
        from core.paths import resource_root
    except Exception:  # noqa: BLE001
        return None
    db = Path(resource_root()) / "memory_store" / "papers.db"
    return db if db.is_file() else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(base: str, proc: subprocess.Popen, timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def _run_probe(base: str, out_dir: Path, mutate: str = "") -> Tuple[int, str, Dict[str, Any]]:
    env = dict(os.environ)
    env["PANELS_CORPUS_KIND"] = "**真库**"
    args = [sys.executable, "-B", str(_PROBE), "--base-url", base,
            "--out-dir", str(out_dir), "--json-out", str(out_dir / "receipt.json"),
            "--wait-seconds", "45"]
    if mutate:
        args += ["--mutate", mutate]
    proc = subprocess.run(args, cwd=str(_ROOT), capture_output=True, text=True,
                          env=env, timeout=600)
    receipt: Dict[str, Any] = {}
    receipt_path = out_dir / "receipt.json"
    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            receipt = {}
    return proc.returncode, proc.stdout + proc.stderr, receipt


@pytest.fixture(scope="module")
def visual_runs(tmp_path_factory) -> Dict[str, Any]:
    """起一个**真后端**（真库）⇒ 跑**两遍**探针（正常 + 视觉变异）。"""
    db = _corpus_db()
    if db is None:
        pytest.skip("找不到真库（%s/memory_store/papers.db）⇒ ⇒ **这次没验**"
                    "（真库在别的机器上 ⇒ 照账本 D19，真库结论不能在这儿引用）"
                    % _ROOT)
    if find_chromium() is None:
        pytest.skip("找不到浏览器（Chromium / Chrome）⇒ ⇒ **这次没验**\n"
                    "  ⇒ 视觉层必须在真浏览器里验（账本 D20-③ 的那一格）\n"
                    "  ⇒ 装一个 Chromium，或用 CHROMIUM_BIN 指一个")

    port = _free_port()
    env = dict(os.environ)
    env["APP_PORT"] = str(port)
    env["PYTHONPATH"] = str(_ROOT)
    proc = subprocess.Popen([sys.executable, "-B", "-m", "app.backend.server"],
                            cwd=str(_ROOT), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = "http://127.0.0.1:%d" % port
    try:
        if not _wait_ready(base, proc):
            pytest.skip("后端 90 s 内没起来 ⇒ ⇒ **这次没验**")
        out_plain = tmp_path_factory.mktemp("ui_plain")
        out_mut = tmp_path_factory.mktemp("ui_mutated")
        code_plain, stdout_plain, receipt_plain = _run_probe(base, out_plain)
        code_mut, stdout_mut, receipt_mut = _run_probe(
            base, out_mut, mutate="hide:#papers-debts")
        return {
            "plain": {"code": code_plain, "stdout": stdout_plain, "receipt": receipt_plain,
                      "out_dir": out_plain},
            "mutated": {"code": code_mut, "stdout": stdout_mut, "receipt": receipt_mut,
                        "out_dir": out_mut},
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()


def test_探针真的跑过而不是跳过(visual_runs) -> None:
    """⚖⚠ **skip 在报告里是绿的** ⇒ ⇒ 必须另有一条「这次真的跑了」。

    ⚖ 判别式：输出里那一句「视觉层真跑完成」**只能**由真的浏览器会话打出来
    ⇒ ⇒ 它在 ⇒ 这次真跑过；它不在 ⇒ 这次没跑（**不许读成「验过了」**）。
    """
    stdout = visual_runs["plain"]["stdout"]
    assert "视觉层真跑完成" in stdout, (
        "探针没有打出「视觉层真跑完成」⇒ ⇒ **这次没跑**（⛔ 不许读成「界面验过了」）：\n%s"
        % stdout[-3000:])


def test_四件事在真浏览器里都看得见(visual_runs) -> None:
    """⚖⚠ **四件事都要「用户看得见」** —— 可见（真排版）+ 就绪（不是占位符）+ 有真内容。

    ⚖⚠ **「有字」不等于「有内容」**：统计还没加载完时那一格渲染的是
    「库统计：读取中…」⇒ ⇒ 第一版探针把它当成了真结果报绿（**假绿**）
    ⇒ ⇒ 所以这里查的是「**就绪**」而不是「有没有字」。
    """
    receipt = visual_runs["plain"]["receipt"]
    things = receipt.get("things") or {}
    assert things, "收据里没有四件事 ⇒ ⇒ 这次没量到（探针没跑？）"
    for label, info in things.items():
        assert info.get("visible"), "%s **用户看不见**：%s" % (label, info.get("why"))
        assert info.get("ready"), "%s **还没就绪**（量到的可能是加载占位符）：%r" % (
            label, (info.get("text") or "")[:80])
        assert (info.get("text") or "").strip(), "%s 没有字" % label
        rect = info.get("rect") or {}
        assert float(rect.get("w") or 0) > 0 and float(rect.get("h") or 0) > 0, (
            "%s 的矩形是零尺寸 ⇒ ⇒ jsdom 那一层分不出它 ⇒ ⇒ 这里分得出来" % label)


def test_截屏是真的截屏(visual_runs) -> None:
    """⚖ **留得下像素的证据** —— 截图不是空白页（字节数太少 ⇒ 多半是白屏）。"""
    shots = visual_runs["plain"]["receipt"].get("screenshots") or []
    assert shots, "收据里没有截图 ⇒ ⇒ 视觉层那一半没验"
    shot = shots[0]
    path = Path(shot["path"])
    assert path.is_file(), "截图不在：%s" % path
    size = path.stat().st_size
    assert size > 10000, "截图只有 %d 字节 ⇒ ⇒ 多半是白屏（不是面板）" % size
    assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", "截图不是 PNG"


def test_变异_把第四件藏起来必须报不可见(visual_runs) -> None:
    """⛔ **视觉层的变异自证**：把④ `display:none` ⇒ ⇒ 探针必须报「不可见」。

    ⚖⚠⚖ **这一条是这一族里唯一能证明「可见性判据不是摆设」的**：
    元素**还在 DOM 里**（`innerText` 照样读得到）⇒ ⇒
    **只读文字的探针会照样报绿** ⇒ ⇒ 而 jsdom 那一层**根本没有布局**
    ⇒ ⇒ 所以必须**真浏览器 + 真排版**才分得出来。
    """
    mutated = visual_runs["mutated"]
    receipt = mutated["receipt"]
    things = receipt.get("things") or {}
    debts = things.get("④ 库里还有什么问题") or {}
    assert debts, "变异那遍没有量到④ ⇒ ⇒ 这次没验到"
    assert not debts.get("visible"), (
        "把④藏起来之后探针**居然说它可见** ⇒ ⇒ 可见性判据没有牙齿：%s"
        % debts.get("why"))
    assert mutated["code"] != 0, (
        "把④藏起来之后探针**居然判绿** ⇒ ⇒ 它的判决没看可见性")


def test_口径写在脸上(visual_runs) -> None:
    """⚖ **用的是哪个库必须写在报告里**（副本上的结论不能当真库结论引用 · D19）。"""
    receipt = visual_runs["plain"]["receipt"]
    kind = receipt.get("corpus_kind") or ""
    assert "真库" in kind, "收据里没写用的是哪个库：%r" % kind
    corpus = receipt.get("corpus") or {}
    assert corpus.get("db_path"), "收据里没有库的路径 ⇒ ⇒ 口径没写全"
    assert corpus.get("papers"), "收据里没有篇数 ⇒ ⇒ 口径没写全"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
