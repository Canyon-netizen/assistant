"""桌面端外链桥接：URL 白名单 + 不许把「交给系统」说成「已打开」。

## 为什么需要它

`pywebview 6.2.1` **没有**任何外链 API（实测 `dir(webview)` 里没有
`open_in_browser`，`webview.util` 里也没有，`Window` 上只有
`load_url` —— 那会把**当前窗口**换成那个网页）。
而前端外链是 `<a target="_blank">`，在 macOS 的 WKWebView 里
默认不新建窗口也不导航 ⇒「打开原文 ↗」点了没反应。

后果不是多一个不方便的按钮，而是**一条死路**：
`library.py` 的 `MAX_FULLTEXT_CHARS = 200_000` 截断超长全文，
真库实测 **15 篇**超限（最大 590268 字符，66% 被丢），
而截断提示里写的「要读完整全文请打开上面的原文链接」
是那 15 篇**唯一**的读全出口。

## 安全

论文 URL 是**外部数据**（来自库里的 `papers.url`），而
`webbrowser.open()` 能拉起任意协议。所以只放行 http/https，
其余显式拒绝并说清拒的是哪个 scheme。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.desktop_bridge import DesktopBridge  # noqa: E402


@pytest.fixture
def bridge(monkeypatch):
    """把 webbrowser.open 换成记录器：不真的拉起任何东西。"""
    calls = []
    monkeypatch.setattr("app.desktop_bridge.webbrowser.open",
                        lambda url, *a, **k: calls.append(url) or True)
    b = DesktopBridge()
    b._calls = calls
    return b


# ── 白名单 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "https://arxiv.org/pdf/2607.29613v1",
    "http://example.com/paper",
    "https://doi.org/10.1101/2025.11.14.688412v3",   # 带斜杠的 DOI
])
def test_http_https_放行(bridge, url):
    r = bridge.open_external(url)
    assert r["ok"] is True, r
    assert bridge._calls == [url], "应当原样交给系统，且只调一次"


@pytest.mark.parametrize("url,scheme", [
    ("file:///etc/passwd", "file"),
    ("javascript:alert(1)", "javascript"),
    ("smb://evil/share", "smb"),
    ("ftp://example.com/x", "ftp"),
    ("data:text/html,<h1>x", "data"),
])
def test_非http一律拒且说清拒了哪个scheme(bridge, url, scheme):
    """论文 URL 来自外部数据，而 webbrowser.open 能拉起任意协议。"""
    r = bridge.open_external(url)
    assert r["ok"] is False, f"{url} 不该被放行"
    assert scheme in r["reason"], f"没说清拒的是哪个协议：{r['reason']}"
    assert not bridge._calls, "拒掉的链接不该真的交给系统"


@pytest.mark.parametrize("url", ["", "   ", "https://", "not a url"])
def test_空与无主机名的拒(bridge, url):
    r = bridge.open_external(url)
    assert r["ok"] is False, f"{url!r} 不该被放行：{r}"


# ── 措辞：不能把「交给系统」说成「已打开」 ────────────────────────

def test_成功时不说已打开(bridge):
    """★ `webbrowser.open()` 返回 True 只表示**系统接受了请求**。

    2026-10-02 实测踩到：在这个沙箱里压根没有浏览器，osascript 打了
    「Connection invalid」，而 `webbrowser.open` 仍返回 True ——
    那一刻我的返回文案是「已在系统浏览器打开」，**那是编的**。
    真实结果只有用户看得见，所以他必须自己判断。
    """
    r = bridge.open_external("https://arxiv.org/abs/1")
    assert r["ok"] is True
    assert "已打开" not in r["reason"], (
        f"不能宣称已打开：{r['reason']}")
    assert "请看" in r["reason"], (
        f"要把判断权交回用户：{r['reason']}")


def test_系统拒绝时不编成功(bridge, monkeypatch):
    monkeypatch.setattr("app.desktop_bridge.webbrowser.open",
                        lambda *a, **k: False)
    r = DesktopBridge().open_external("https://arxiv.org/abs/1")
    assert r["ok"] is False
    assert r["reason"]


def test_open抛异常时不冒泡(bridge, monkeypatch):
    """pywebview 会把 Python 异常转成 JS 侧的拒绝态，前端拿到的信息更少。
    这里宁可返回结构化的失败，也不要抛。"""
    def _boom(*a, **k):
        raise RuntimeError("no display")
    monkeypatch.setattr("app.desktop_bridge.webbrowser.open", _boom)
    r = DesktopBridge().open_external("https://arxiv.org/abs/1")
    assert r["ok"] is False
    assert "no display" in r["reason"]


# ── pywebview 的可达性：js_api 不能因为一个坏属性就整体不可用 ─────

def test_未知属性安静返回不抛(bridge):
    """pywebview 6.x 会先探测每个公开属性来决定暴露哪些方法，
    属性读取抛异常可能让整个对象被���成不可用。"""
    assert bridge.whatever_you_want is None


# ── 接线 ──────────────────────────────────────────────────────────

def test_app_py_把桥接注进窗口():
    src = (ROOT / "app" / "app.py").read_text(encoding="utf-8")
    assert "js_api=_DesktopBridge()" in src, (
        "create_window 必须传 js_api，否则页面里的 window.pywebview.api 不存在")
    assert "from app.desktop_bridge import DesktopBridge" in src


def test_前端只接带data_ext的链接且没有API时放行():
    """浏览器 / 开发模式下没有 pywebview.api ⇒ 原样放行，行为不变。"""
    src = (ROOT / "app/frontend/js/papers.js").read_text(encoding="utf-8")
    body = src[src.index("function mountExternalLinkBridge"):
               src.index("function toast")]
    assert "a[data-ext]" in body, "只该接管标记了 data-ext 的链接"
    # 没有 api 时直接 return（不 preventDefault）⇒ 浏览器行为不变
    assert "typeof api.open_external !== 'function') return;" in body, (
        "没有桥接时必须原样放行，否则开发模式的外链会失效")
    assert "ev.preventDefault()" in body, "有桥接时要阻止默认跳转"
    assert "mountExternalLinkBridge" in src, "必须真的被挂上（mountShell）"


# ── 文本落盘：导出会话要真能把文件交到用户手里 ────────────────────
#
# 为什么不用系统「另存为」对话框（2026-10-02 实测 pywebview 6.2.1）：
#     Window.create_file_dialog(...) → self.gui.create_file_dialog(
#         dialog_type, directory, allow_multiple, save_filename, file_types,
#         self.uid)          ← 第 6 个位置参数
#     cocoa.create_file_dialog(..., file_filter, main_thread=False)
#                                            ↑ 这里接的是 main_thread
#   `self.uid` 是**非空字符串**（真值）⇒ 走 `if main_thread:` 分支，
#   `NSSavePanel.runModal()` 在**当前线程**直接跑；而 js_api 方法跑在
#   pywebview 的**非主线程**上。沙箱无 GUI，无法验证，故不赌。
#
# 这些用例把「写在数据目录里、文件名洗过、失败要说失败」钉住。

@pytest.fixture
def data_sandbox(monkeypatch, tmp_path):
    """把 data_root() 指到沙箱。

    ⚠ 必须用 `pytest.MonkeyPatch` 还原，**不能**手写 `os.environ.pop`：
      根 conftest 正是靠 ASSISTANT_DATA_DIR 把 data_root() 指向沙箱，
      用来保护真实数据文件不被测试写坏。pop 掉之后，之后同进程跑的
      用例会回落到真实路径，表现为**别的目录里已有的守卫当场变红**。
    """
    mp = pytest.MonkeyPatch()
    mp.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    try:
        yield tmp_path
    finally:
        mp.undo()


def test_落盘写到数据目录并回绝对路径(bridge, data_sandbox):
    r = bridge.save_text_file("注意力机制.md", "# 内容\n出处 [1]")
    assert r["ok"] is True, r
    p = Path(r["path"])
    assert p.is_absolute(), f"必须回绝对路径，界面直接显示它：{r['path']}"
    assert p.is_file(), "报成功但文件不在"
    assert p.read_text(encoding="utf-8") == "# 内容\n出处 [1]"
    assert str(data_sandbox) in str(p), f"必须落在数据目录内：{p}"


def test_默认子目录是exports(bridge, data_sandbox):
    r = bridge.save_text_file("a.md", "x")
    assert Path(r["path"]).parent.name == "exports", r["path"]


@pytest.mark.parametrize("name", [
    "../../etc/passwd",
    "..\\..\\windows\\system32\\x.md",
    "/绝对路径/x.md",
    "子目录/内层.md",
])
def test_文件名里的路径成分被砍掉_写不出数据目录(bridge, data_sandbox, name):
    """标题是外部数据。`../` 逃出目录就是任意写。"""
    r = bridge.save_text_file(name, "payload")
    assert r["ok"] is True, r
    p = Path(r["path"]).resolve()
    root = data_sandbox.resolve()
    assert root in p.parents, f"逃出数据目录了：{name} → {p}"
    assert p.read_text(encoding="utf-8") == "payload"


@pytest.mark.parametrize("name", [
    "带\x00空字节.md",        # NUL
    "带\x1b控制符.md",        # ESC
    "冒号:星号*问号?.md",      # 跨平台非法字符
    "换行\n回车.md",          # 换行会撑坏文件列表
])
def test_控制字符与非法字符被剔除(bridge, data_sandbox, name):
    """这些字符留在文件名里，Finder / 别的工具会读不出来。"""
    r = bridge.save_text_file(name, "x")
    assert r["ok"] is True, r
    got = Path(r["path"]).name
    for bad in "\x00\x1b\n\r:*?":
        assert bad not in got, f"{bad!r} 留在文件名里了：{got!r}"


@pytest.mark.parametrize("filename,expected", [
    ("长" * 500 + ".md", "长" * 84 + ".md"),
    ("📄" * 500 + ".json", "📄" * 62 + ".json"),
    ("a" * 500 + ".csv", "a" * 116 + ".csv"),
    ("长" * 500, "长" * 85),
    ("文." + "a" * 500, "文." + "a" * 118),
], ids=["cjk", "emoji", "ascii", "no-suffix", "long-suffix"])
def test_文件名超长被截断但不报错(bridge, data_sandbox, filename, expected):
    r = bridge.save_text_file(filename, "正文")
    assert r["ok"] is True, r
    target = Path(r["path"])
    assert r["filename"] == target.name == expected
    assert len(target.name) <= 120
    assert len(target.name.encode("utf-8")) <= 255
    assert target.read_text(encoding="utf-8") == "正文"


@pytest.mark.parametrize("name", ["", "   ", "...", "/", "///"])
def test_清洗后为空的文件名被拒且说清(bridge, data_sandbox, name):
    r = bridge.save_text_file(name, "x")
    assert r["ok"] is False, f"{name!r} 不该报成功"
    assert r["reason"], "失败必须给原因"


def test_内容含换行与中文原样写入(bridge, data_sandbox):
    body = "第一行\n第二行\t制表\n中文 <b>与</b> \"引号\""
    r = bridge.save_text_file("x.md", body)
    assert Path(r["path"]).read_text(encoding="utf-8") == body


def test_写失败要报失败不能假装成功(bridge, monkeypatch, data_sandbox):
    """把 mkdir 弄成抛异常，验证返回的是失败而不是「没抛异常所以成功」。"""
    import core.paths as paths

    def boom(*a, **k):
        raise OSError("磁盘只读")

    monkeypatch.setattr(paths.Path, "mkdir", boom)
    r = bridge.save_text_file("x.md", "y")
    assert r["ok"] is False, r
    assert "只读" in r["reason"] or "OSError" in r["reason"], r["reason"]


def test_写完文件却不在_要说失败(bridge, monkeypatch, data_sandbox):
    """`write_text` 没抛异常 ≠ 文件真的在（配额、只读挂载、拦截式文件系统）。

    变异验证抓到过这条：把 `if not target.is_file()` 整段删掉，
    上面那个「抛异常」用例照样绿 —— 它测的是异常，不是**存在性**。
    """
    import core.paths as paths

    monkeypatch.setattr(paths.Path, "write_text", lambda *a, **k: None)
    r = bridge.save_text_file("x.md", "y")
    assert r["ok"] is False, f"文件根本没写出来，却报了成功：{r}"
    assert r["reason"], "失败必须给原因"
    assert not Path(r.get("path", "/nonexistent")).is_file()


def test_绝不使用另存为对话框():
    """两件事：(1) pywebview 的这个 API 在 macOS 上不可用（前提）；
    (2) 我们的实现里**真的没有**调它（结论）。

    ⚠ (2) 必须走 AST，只看**可执行代码**：直接 grep 字符串会被 docstring
      里那段说明命中 —— 判据落在注释上就成了摆设（2026-10-02 实测踩到）。
    """
    import ast
    import inspect

    import webview

    src = inspect.getsource(webview.Window.create_file_dialog)
    assert "self.uid" in src, (
        "pywebview 6.2.1 把 uid 传进 cocoa 后端的 main_thread 形参；"
        "若将来升级换了实现，这里会红，届时可以重新评估对话框方案")

    tree = ast.parse((ROOT / "app/desktop_bridge.py").read_text(encoding="utf-8"))
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute):
                called.add(f.attr)
            elif isinstance(f, ast.Name):
                called.add(f.id)
    assert "create_file_dialog" not in called, f"实现里调了另存为对话框：{sorted(called)}"
    assert "getattr" not in called, "不许用 getattr 绕开这条守卫"
