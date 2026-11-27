"""守卫：首启引导页必须走 **http**，走 file:// 会把新用户锁死在死路上。

## 要害在哪（2026-10-03 实测复现）

`app/app.py` 原来把窗口导航到 `file://.../welcome.html`。而
`file://` 页面里**根相对路径解析到 `file:///`**，不是后端。
welcome.html 恰好三条全踩：

    welcome.html:361 / :366  window.location.href = '/'
        → 点「开始使用」「跳过直接使用」跳到 file:/// ⇒ **进不去主界面，无退路**
    welcome.html:348         fetch('/setup/profile', …)
        → 必然失败（且被 try/catch 吞掉，选中的人设永不落盘）
    welcome.html:372         fetch('/app/quit').finally(() => window.close())
        → fetch 失败也照样关窗口 ⇒ **后端进程留下继续占端口**
        这条就是开发期「kill 不掉的 uvicorn」的来源之一

用户自己的机器上没暴露（配置早就存在，`is_first_run` 恒为 False），
但安装包已经对外分发 —— 这是**每个新用户 100% 撞上**的那条。

## 这组用例钉四件事

1. `first_run_target_url` 算出来是 http、且**不含 file://**
2. 非首启 / welcome 文件缺失 → 老实回主界面
3. **跨端点**：app.py 指的那个 URL，后端**真的服务它**
   （只钉协议是自指的 —— 改成 `/welcom` 一样是 http，一样 404）
4. welcome.html 自身是按「同源可访问」写的（无 file:// 硬编码）
"""
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402

from app.app import first_run_target_url  # noqa: E402

WELCOME_HTML = (_ROOT / "app" / "frontend" / "welcome.html").read_text(
    encoding="utf-8")
APP_PY = (_ROOT / "app" / "app.py").read_text(encoding="utf-8")


# ── 1/2. 纯函数本身 ────────────────────────────────────────────

def test_首启URL必须是http而不是file协议():
    """钉住协议本身。这是最小的一格，但它是其余三条的前提。"""
    url = first_run_target_url(7860, is_first_run=True, welcome_exists=True)
    assert url.startswith("http://"), "首启 URL 必须是 http，实际: %r" % url
    assert "file://" not in url, "首启 URL 里出现 file:// 就是死路: %r" % url


def test_首启URL与端口一致():
    """端口传错的话，页面在另一个端口上，fetch 全部落空。"""
    assert first_run_target_url(7861, True, True) == \
        "http://127.0.0.1:7861/welcome"


def test_非首启回主界面():
    assert first_run_target_url(7860, False, True) == \
        "http://127.0.0.1:7860/"


def test_welcome文件缺失时回主界面而不是404():
    """宁可少一步引导，也不要把用户停在一个 404 上。"""
    assert first_run_target_url(7860, True, False) == \
        "http://127.0.0.1:7860/"


def test_首启与非首启的URL不同():
    """守卫「首启走引导页」这个行为本身没被顺手删掉。"""
    assert first_run_target_url(7860, True, True) != \
        first_run_target_url(7860, False, True)


# ── 3. 跨端点：app.py 指的 URL，后端真的服务它 ──────────────────
#
# 这一条不能省。上面 4 条全是**自指**的：它们只看这个函数自己，
# 把返回值改成 `http://127.0.0.1:7860/欢迎我` 一样全绿，
# 而用户点「开始使用」得到的是 404。判据必须跨到消费端。

def test_首启URL的路径后端真的在服务():
    from fastapi.testclient import TestClient
    from app.backend.server import create_app

    url = first_run_target_url(7860, is_first_run=True, welcome_exists=True)
    path = "/" + url.split("://", 1)[1].split("/", 1)[1]

    resp = TestClient(create_app()).get(path)
    assert resp.status_code == 200, (
        "app.py 指向 %s，但后端返回 %d —— 新用户会看到 404 白屏"
        % (path, resp.status_code))
    assert "welcome" in resp.text.lower() or "开始使用" in resp.text, (
        "端点返回的不是 welcome.html 内容")


def test_首启路径是后端注册过的真实路由():
    """防的是「把 URL 改成一个后端没注册的路径」这一类。"""
    from app.backend import server as srv
    src = (_ROOT / "app" / "backend" / "server.py").read_text(encoding="utf-8")
    path = first_run_target_url(7860, True, True)
    path = "/" + path.split("://", 1)[1].split("/", 1)[1]
    assert re.search(r'@app\.get\(\s*"%s"\s*\)' % re.escape(path), src), (
        "server.py 里找不到 @app.get(\"%s\")" % path)
    assert srv is not None


# ── 4. welcome.html 自身按同源写 ────────────────────────────────

def test_welcome页没有file协议硬编码():
    """它是按「被 http 服务」写的；哪天有人写死 file://，这里会红。"""
    hits = re.findall(r"file://[^\"'\s)]*", WELCOME_HTML)
    assert not hits, "welcome.html 里出现 file:// 硬编码: %s" % hits


def test_welcome页的跳转与退出都是根相对路径():
    """这三条正是 file:// 下会静默失效的那些，钉住它们的写法。

    不是在测「现在没坏」，而是把「它们依赖同源」这个**前提**钉住 ——
    哪天有人把 `location.href='/'` 改成绝对路径，性质就变了。
    """
    assert "window.location.href = '/'" in WELCOME_HTML, (
        "welcome.html 的主界面跳转写法变了，请重新评估同源假设")
    assert "fetch('/app/quit'" in WELCOME_HTML, (
        "welcome.html 的退出写法变了，请重新评估同源假设")


# ── 5. 防回退：splash 可以留在 file://，但要写明为什么 ──────────

def test_splash仍是file协议但注释写明了原因():
    """splash 建窗时后端还没起来，走 http 会白屏 —— 这是有意的。

    钉的是「有意的」：哪天有人顺手把 splash 也改成 http，
    首屏会在后端起来之前显示连接错误。这条注释就是那个决定的记录。
    """
    assert 'url=f"file://{splash_path}"' in APP_PY
    assert "splash 那一步**仍然是 file://**" in APP_PY
