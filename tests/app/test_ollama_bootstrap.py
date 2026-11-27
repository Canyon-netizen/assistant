"""启动日志不许把「压根没检查」报成「ollama 就绪」。

## 起因（2026-10-02）

`app/app.py` 的 `_ensure_ollama_ready()` 原来只返回 `str | None`，而 `None` 有
**两种**含义：

1. provider 不是 ollama —— 按设计**压根没检查**
2. provider 是 ollama 且 `installed / running / models` 三项都真 —— 确实就绪

调用处是 `if ollama_warn: print("⚠️ …") else: print("✓ ollama 就绪")`，
分辨不了，于是**两种情况都打「✓ ollama 就绪」**。

实测（本机 `provider=openai`）：

    which ollama        → command not found
    curl :11434/api/tags → http_code=000（没有监听）
    启动日志             → ✓ ollama 就绪      ← 骗人

这不是排版问题：**读日志的人（人或 agent）会据此得出"这台机器已经装好 ollama
了"的结论**。我自己就差点这么信。

## 修法

函数改名 `_ollama_bootstrap()`，返回 `(state, note)`，state ∈
`{"ready", "skip", "need"}` —— 三种状态在返回值层面就分得开，调用处没法再塌回去。
「没检查」必须自己说出来（`skip` + note 里带"未检查"）。

## 为什么用 ast 检查那行 print

本文件的 docstring 里**必然**会出现 `✓ ollama 就绪` 这串字（要说明它骗过人），
所以"全文不许出现这个字符串"这种断言一定假红。要查的是**有没有人把它当成
print 的字面量参数**——那才是运行时输出。用 ast 走 print 调用的实参，
docstring 天然不在其中。
"""

from __future__ import annotations

import ast
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
APP_PY = ROOT / "app" / "app.py"


@pytest.fixture(scope="module")
def app_mod():
    """import app.app。它顶层 `import webview`，测试环境没装 → 塞个桩。

    桩只解决"能不能 import"，不参与被测逻辑：被测的是 provider 分支与
    check_status 的结果怎么被翻译成 state/note。

    ⚠⚠⚠ 2026-10-18 补上**收尾清理** —— 这个夹具原先只还原 `sys.path`，
    桩却永久留在 `sys.modules["webview"]` 里，污染同进程的后续测试。

    跨目录污染的实测后果（不是推断）：
        tests/app/test_ollama_bootstrap.py   ← 先跑，往 sys.modules 塞桩
        tests/e1/test_desktop_bridge.py::test_绝不使用另存为对话框  ← 后跑
    ⇒ 那条判据 `import webview` 拿到的是本夹具的桩，
      而桩的 `Window` 是 `object`（见下），`object` 没有 `create_file_dialog`
      ⇒ `AttributeError: type object 'object' has no attribute 'create_file_dialog'`。

    ⚠ **症状极具误导性**：单跑 `tests/e1` 全绿（38 passed），
      只有 `tests/app` 与 `tests/e1` 同进程才红
      ⇒ 看起来像「那条判据本身坏了」，真因是**别的目录漏了收尾**。

    ⚗⇒ `sys.path` 与 `sys.modules` 是**两种**全局状态：
      只还原前者、漏了后者，就是这种「跨目录才复现」的脏。
    """
    injected = "webview" not in sys.modules   # 只清我们自己塞的那个
    if injected:
        stub = types.ModuleType("webview")
        stub.Window = object          # noqa: B010  只为满足 import 期引用
        sys.modules["webview"] = stub
    sys.path.insert(0, str(ROOT))
    try:
        import app.app as m
    finally:
        if sys.path and sys.path[0] == str(ROOT):
            sys.path.pop(0)
    try:
        yield m
    finally:
        # ⚖ 只在**确实是我们注入**时才清 —— 否则会删掉别人导入的真 webview
        if injected:
            for k in [k for k in sys.modules
                      if k == "webview" or k.startswith("webview.")]:
                del sys.modules[k]


class _Status:
    def __init__(self, installed=True, running=True, models=None, version="ollama version 0.5.0"):
        self.installed = installed
        self.running = running
        self.models = ["qwen3:8b"] if models is None else models
        self.version = version
        self.install_hint = "brew install ollama"
        self.error = ""


def _set_provider(monkeypatch, provider):
    from app.backend import config as cfg_mod
    monkeypatch.setattr(cfg_mod.config.llm, "provider", provider, raising=False)


def _patch_status(monkeypatch, status):
    import app.installer as inst
    monkeypatch.setattr(inst, "check_status", lambda: status)


# ── 1. 「压根没检查」不许说成「就绪」——本条就是那个 bug ──────────

def test_non_ollama_provider_reports_skip_not_ready(app_mod, monkeypatch):
    _set_provider(monkeypatch, "openai")
    state, note = app_mod._ollama_bootstrap()
    assert state == "skip", f"provider=openai 时 state 必须是 skip，实际 {state!r} / {note!r}"


def test_skip_note_says_it_was_not_checked(app_mod, monkeypatch):
    """state=skip 还不够：note 必须明说「未检查」。

    只改 state 不改文案的话，界面/日志上还是读成"检查过了没问题"。
    """
    _set_provider(monkeypatch, "anthropic")
    state, note = app_mod._ollama_bootstrap()
    assert state == "skip"
    assert "未检查" in note, f"skip 的说明必须写明未检查，实际: {note!r}"
    assert "就绪" not in note, f"skip 的说明里不许出现「就绪」: {note!r}"


@pytest.mark.parametrize("provider", ["openai", "anthropic", "minimax", "OpenAI"])
def test_every_non_ollama_provider_is_skip(app_mod, monkeypatch, provider):
    _set_provider(monkeypatch, provider)
    state, _ = app_mod._ollama_bootstrap()
    assert state == "skip", f"provider={provider!r} 应当 skip"


# ── 2. 真的就绪时，必须给得出证据 ────────────────────────────

def test_ollama_ready_reports_state_with_evidence(app_mod, monkeypatch):
    _set_provider(monkeypatch, "ollama")
    _patch_status(monkeypatch, _Status(installed=True, running=True, models=["qwen3:8b", "qwen3:14b"]))
    state, note = app_mod._ollama_bootstrap()
    assert state == "ready", f"三项都真时应当 ready，实际 {state!r} / {note!r}"
    assert "2 个模型" in note, f"ready 的说明要给出模型数: {note!r}"
    assert "0.5.0" in note, f"ready 的说明要给出版本: {note!r}"


# ── 3. 真缺东西时必须说 need ─────────────────────────────────

@pytest.mark.parametrize("status,why", [
    (_Status(installed=False), "没装"),
    (_Status(installed=True, running=False), "daemon 没起"),
    (_Status(installed=True, running=True, models=[]), "没模型"),
])
def test_missing_pieces_report_need(app_mod, monkeypatch, status, why):
    _set_provider(monkeypatch, "ollama")
    _patch_status(monkeypatch, status)
    state, note = app_mod._ollama_bootstrap()
    assert state == "need", f"{why} 时应当 need，实际 {state!r} / {note!r}"
    assert "未检查" not in note, f"need 是检查过了发现缺东西，不能说未检查: {note!r}"


# ── 4. 结构守卫：调用处不许再把两态塌成一句 ─────────────────────

def _count_print_star_note(tree) -> int:
    """数一数 `print("… " + _ollama_note)` 这形态的调用有几处。"""
    n = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "print"):
            continue
        blob = ast.dump(node)
        if "_ollama_note" in blob:
            n += 1
    return n


def test_caller_does_not_print_bare_ollama_ready_literal():
    """不许出现 `print("✓ ollama 就绪")` 这种硬编码字面量。

    旧代码的 bug 就在这一行：`else: print("✓ ollama 就绪")` 覆盖了
    「没检查」和「确实就绪」两种情况。现在它必须按 state 分支打印。
    用 ast 而不是全文搜索：docstring 里必然要提这串字（说明历史），
    全文搜索一定假红；真正要禁的是"把它当 print 的实参"。
    """
    tree = ast.parse(APP_PY.read_text(encoding="utf-8"))
    offenders = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "print"):
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                if arg.value.strip().lstrip("·✓⚠️ ").strip() == "ollama 就绪":
                    offenders.append((node.lineno, arg.value))
    assert not offenders, (
        "发现把「ollama 就绪」当字面量直接 print 的调用 —— "
        f"{offenders}。没检查过不能这么说；请按 state 分支打印 note。"
    )


def test_caller_branches_on_all_three_states():
    """调用处必须真的区分 ready / skip / need 三支。

    结构是 `if == "need" … elif == "skip" … else: print(note)` ——
    **ready 落在 else**，所以这里只要求显式的 need / skip 两支存在
    （少任何一支，剩下两种就会塌回去，正是旧 bug 的形状），
    再要求 else 分支确实打印了 note。
    """
    tree = ast.parse(APP_PY.read_text(encoding="utf-8"))
    src = APP_PY.read_text(encoding="utf-8")
    for state in ("need", "skip"):
        assert f'_ollama_state == "{state}"' in src, (
            f"调用处没有 `{state}` 分支 —— 少一支，剩下两种就会塌回去（旧 bug 的形状）"
        )
    assert "else:" in src, "调用处缺 else（ready）分支"
    assert 'print("✓ " + _ollama_note)' in src, "ready 分支必须打印 note，而不是再写一句固定文案"
    assert _count_print_star_note(tree) >= 1, "没有 print(*note) 形态的输出"
