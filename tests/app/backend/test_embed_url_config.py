# -*- coding: utf-8 -*-
"""向量腿端点的持久化配置（2026-10-09）。

## 起因：第 5 例「假绿灯」，但这次是**配置侧**的

`resolve_embed_url()` 的回退探测**只探 loopback**（`degradation.py:376`
写死了理由：环境变量可能指向远程机器，挨个去探等于替用户刷别人的服务），
而默认值 `11434` 在本机根本没人听 ⇒ 实测：

    resolve_embed_url() → http://localhost:11434 · ConnectionRefused

⇒ 库里躺着 7.3 万条向量，检索侧**一条都用不上**，`retrieve()` 静默
退化成纯 FTS、界面上一个字的降级提示都没有。而指向远程的 zju-46
只能靠显式配置，打包成 `.app` 之后只剩 `llm.embed_url` 那一格。

## 这份判据的牙齿在哪

⚠ 最要紧的一条是 `test_环境变量必须压过配置`：**优先级不能被倒过来**。
  配置文件是持久的、终端里的导出是临时的，而调试时改端点是常事 ——
  用 `os.environ[...] = ` 而不是 `setdefault` 会让「改了配置却没生效」，
  而 `resolve_embed_url` 开头写死的「显式参数 > 环境变量 > 探测 > 默认」
  就被悄悄推翻了。

⚠ `test_空值不得擦掉已有环境变量`：把已有的 `PAPER_EMBED_URL` 擦成空串
  比什么都不做**更坏** —— 那样会静默退回默认 11434。

⚠ `test_两份_LLMSettings_必须都有该字段`：`config.py` 里 pydantic 与
  dataclass 两份模型二选一，该文件自己写着「只改一份就等于让没装
  pydantic 的降级环境悄悄退回硬编码默认」——那是注释里的警告，
  注释不会让判据变红。
"""
from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys

import pytest

from app.backend import config as cfg_mod


@pytest.fixture(autouse=True)
def _clean_env():
    """每个用例都从「环境变量不存在」开始，并保证跑完还原。

    ⚠ 判据绝不许污染进程环境：这里动的是**真名** `PAPER_EMBED_URL`，
      漏还原会连累同目录后续用例（症状是「某条判据单跑绿、
      整目录跑红」，完全指不到真因）。
    """
    saved = os.environ.pop("PAPER_EMBED_URL", None)
    try:
        yield
    finally:
        os.environ.pop("PAPER_EMBED_URL", None)
        if saved is not None:
            os.environ["PAPER_EMBED_URL"] = saved


def _cfg(url):
    """造一个只关心 `llm.embed_url` 的配置替身。"""
    class _L:
        embed_url = url

    class _C:
        llm = _L()

    return _C()


# ══════════════════════ ① 桥本身 ══════════════════════

def test_配置里配了就落成环境变量():
    cfg_mod.apply_embed_url_env(_cfg("http://10.130.138.46:11434"))
    assert os.environ["PAPER_EMBED_URL"] == "http://10.130.138.46:11434", (
        "配置里的端点没有落成 `PAPER_EMBED_URL` ⇒ "
        "`resolve_embed_url()` 仍然只会看到默认 11434")


def test_返回值必须是实际生效的那个():
    r = cfg_mod.apply_embed_url_env(_cfg("http://10.130.138.46:11434"))
    assert r == "http://10.130.138.46:11434"


def test_环境变量必须压过配置_本文件最要紧的一条():
    """⚠⚠ 本文件最要紧的一条。优先级是**写死在 `resolve_embed_url` 里**的契约：

        显式参数 > 环境变量 > 本机探测 > 默认 11434

    配置文件是持久的、终端里的导出是临时的，而调试时临时改端点是常事。
    ⇒ 配置文件只能**补位**，不能**夺权**。
    变异：把 `setdefault` 换成赋值 ⇒ 红。
    """
    os.environ["PAPER_EMBED_URL"] = "http://127.0.0.1:11450"
    r = cfg_mod.apply_embed_url_env(_cfg("http://10.130.138.46:11434"))
    assert r == "http://127.0.0.1:11450", (
        "配置文件把用户终端里显式导出的端点覆盖了 —— "
        "「改了环境变量却没生效」，且那条优先级被推翻了")
    assert os.environ["PAPER_EMBED_URL"] == "http://127.0.0.1:11450"


def test_空值不得擦掉已有环境变量():
    """⚠ 擦成空串比什么都不做**更坏**：那样会静默退回默认 11434。"""
    os.environ["PAPER_EMBED_URL"] = "http://127.0.0.1:11450"
    r = cfg_mod.apply_embed_url_env(_cfg(""))
    assert os.environ.get("PAPER_EMBED_URL") == "http://127.0.0.1:11450", (
        "空配置把已有的端点擦了 ⇒ 静默退回默认 11434")
    assert r == "http://127.0.0.1:11450"


def test_空白值等同于没配():
    r = cfg_mod.apply_embed_url_env(_cfg("   "))
    assert r == ""
    assert "PAPER_EMBED_URL" not in os.environ


def test_没配时不凭空造变量():
    r = cfg_mod.apply_embed_url_env(_cfg(""))
    assert r == ""
    assert "PAPER_EMBED_URL" not in os.environ


def test_重复调用幂等():
    cfg_mod.apply_embed_url_env(_cfg("http://10.130.138.46:11434"))
    first = os.environ["PAPER_EMBED_URL"]
    cfg_mod.apply_embed_url_env(_cfg("http://10.130.138.46:11434"))
    assert os.environ["PAPER_EMBED_URL"] == first


def test_取不到llm段时不得崩():
    """⚠ 降级而不是抛：配置读不出来不该拖垮 app 启动。"""

    class _Broken:
        pass

    try:
        cfg_mod.apply_embed_url_env(_Broken())
    except Exception as e:  # noqa: BLE001
        raise AssertionError("配置对象不完整时抛了 %r —— "
                             "AppContext 的降级分支会吃掉它，"
                             "于是「端点没配」与「配置坏了」不可分辨" % (e,))


# ══════════════════════ ② 两份模型必须对齐 ══════════════════════

def _llmsettings_bodies():
    """AST 找 `LLMSettings` 的**每一份**定义（pydantic / dataclass 各一份）。"""
    src = pathlib.Path(cfg_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "LLMSettings":
            out.append(node)
    return out


def test_两份_LLMSettings_必须都有该字段():
    """⚠ `config.py` 自己写着这个警告：

        「两份 `LLMSettings` 靠 `HAS_PYDANTIC` 二选一，只改一份
        就等于让『没装 pydantic 的降级环境』悄悄退回硬编码默认。」

    ⚠ **注释里的警告不会让任何判据变红** —— 所以这条必须真的验。
    ⚠ 只验「字段存在」不够：得验**两份**都在，否则只改一份照样绿。
    """
    bodies = _llmsettings_bodies()
    assert len(bodies) >= 2, (
        "只找到 %d 份 `LLMSettings`，应有 2 份（pydantic / dataclass）" % len(bodies))
    missing = []
    for cls in bodies:
        names = {t.id for st in cls.body
                 if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
                 for t in [st.target]}
        if "embed_url" not in names:
            missing.append(cls.lineno)
    assert not missing, (
        "`embed_url` 只加进了其中一份 `LLMSettings`（缺的那份在第 %s 行）—— "
        "没装 pydantic 的环境会悄悄退回硬编码默认" % missing)


def test_两份_LLMSettings_的默认值必须一致():
    """⚠ 只改一份的第二个后果：两个环境的出厂行为不一样。"""
    defaults = set()
    for cls in _llmsettings_bodies():
        for st in cls.body:
            if (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
                    and st.target.id == "embed_url" and st.value is not None):
                defaults.add(ast.dump(st.value))
    assert len(defaults) == 1, (
        "两份 `LLMSettings` 的 `embed_url` 出厂值不一致：%d 种" % len(defaults))


def test_出厂值必须为空():
    """⚠ 出厂非空 = 每个人的 app 一启动就去打那一台机器。

    这正是 `resolve_embed_url` 只探 loopback 要防的那类事 ——
    配置默认值不该制造对外部服务的默认依赖。
    """
    src = pathlib.Path(cfg_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == "embed_url"):
            assert isinstance(node.value, ast.Constant) and node.value.value == "", (
                "`embed_url` 的出厂值不是空串（行 %d）—— "
                "未配置的用户也会被指向那一台机器" % node.lineno)


# ══════════════════════ ③ 桥接到了组装点 ══════════════════════

def _patch_config(monkeypatch, url):
    """把模块级 `config.llm.embed_url` 换成 `url`。

    ## ⚠⚠ 为什么必须注入，不能读真机那份

    根 `conftest.py` 把数据根**重定向到临时目录**（`test_zh_question_paths.py`
    的 `live_copy` docstring 里记着这个事故），于是 `CONFIG_PATH` 指向隔离目录，
    那里没有 `embed_url` ⇒ `AppContext().embed_url == ''`。

    我第一版直接读真机配置，症状是「这条判据在**我的机器上**绿、
    在别处红」，而它绿的原因与被测行为无关 ——
    判据依赖了它不该依赖的外部状态。
    ⇒ 一律注入。
    """
    monkeypatch.setattr(cfg_mod.config.llm, "embed_url", url, raising=False)
    return cfg_mod.config


def test_AppContext_启动时就必须落好(monkeypatch):
    """⚠ 为什么不能等到建检索器那一刻才落。

    `_init_papers()` 只在「库文件存在」时走到，而降级探测、`/health`、
    面板的向量腿诊断都要在**建检索器之前**就知道端点 ——
    否则那几个地方又变成「测着一个端点、用着另一个」
    （与 `_embed_leg_probe` 那次同一个形状）。

    ⇒ 钉在 `__init__`，且是**构造完就能看到**，不靠 `ensure_initialized()`。
    """
    from core.app import AppContext
    _patch_config(monkeypatch, "http://10.130.138.46:11434")
    ctx = AppContext()
    assert getattr(ctx, "embed_url", None), (
        "`AppContext.__init__` 没落好端点 ⇒ `AppContext().embed_url` 是空的。"
        "降级探测与面板诊断会拿不到端点")


def test_AppContext_拿到的就是生效的那个(monkeypatch):
    """⚠ `embed_url` 必须是**生效值**而不是配置值。

    两者不同时（终端里导出了别的端点）才是要看的 ——
    报配置值会让「我明明改了环境变量却没生效」这类问题无从查起。
    """
    from core.app import AppContext
    _patch_config(monkeypatch, "http://10.130.138.46:11434")
    os.environ["PAPER_EMBED_URL"] = "http://127.0.0.1:11450"
    ctx = AppContext()
    assert ctx.embed_url == "http://127.0.0.1:11450", (
        "`AppContext.embed_url` 报的是**配置值**而不是生效值 —— "
        "「我改了环境变量却没生效」这类问题会因此无从查起")


def test_AppContext_没配时不得凭空造端点(monkeypatch):
    """⚠ 反向：没配就不许造。这条挡住「出厂就默认指向某台机器」。"""
    from core.app import AppContext
    _patch_config(monkeypatch, "")
    ctx = AppContext()
    assert ctx.embed_url == ""
    assert "PAPER_EMBED_URL" not in os.environ


# ══════════════════════ ④ 开发服务器那条路（2026-10-09 补）══════════════════════
#
# ⚠⚠ 这一节是**本文件自己漏掉的那一半**。
#
# 我第一版把桥只接在 `AppContext.__init__`，判据也只测了 `AppContext()` ——
# 而那是**桌面 app** 那条路。开发服务器（`python -m app.backend.server`）
# 的 AppContext 是**懒加载**的，`/api/papers` 直接调 `library.list_papers()`
# ⇒ 那次落成**根本没发生**。
#
# 真 HTTP 打出来的症状（不是读代码得来的）：
#     GET /api/papers?q=…&sort=interest
#       → degraded=True degraded_kind=interest_no_backend
#         degraded_reason=「…embedding 后端 http://localhost:11434 不可用」
# ⚠ 降级报告是**诚实的**（这正是它该做的），错的是端点没落成 ——
#   于是「配好了」与「用上了」对不上。
#
# ⇒ 与 `app/backend/server.py:629-636` 记过的那个坑同一个形状：
#   **名字叫端点，测的是类；配置在一条入口落过，不等于每条入口都落过。**

_SERVER_PY = pathlib.Path(__file__).resolve().parents[3] / "app" / "backend" / "server.py"


def _lifespan_source():
    """取 `lifespan` 的源码。

    ⚠ 不跑整个 lifespan：它会起调度器、开线程、跑后台任务 ——
      判据不该为了验一行调用把整个后台拉起来。
    ⇒ 静态取源码，与本文件既有的 `inspect.getsource` 守卫同款。
    """
    src = _SERVER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan":
            return ast.get_source_segment(src, node) or ""
    raise AssertionError("app/backend/server.py 里找不到 lifespan")


def _calls_and_binds(tree_src, tree, want="apply_embed_url_env"):
    """（有没有 `from … import <want>`、有没有 `<want>(…)` 调用）两个独立事实。

    ⚠⚠ 为什么不能只查字符串 —— 这是本条判据自己的第一版形状，
    变异台架当场打脸（臂⑧ 绿了）：

        变异只把 `from app.backend.config import apply_embed_url_env`
        换成 `pass`，**下一行的 `apply_embed_url_env()` 调用还在** ⇒
        源码里仍然含这个字符串 ⇒ 「`in` 判据」照样绿。

    ⇒ 这与「**注释能造绿也能造红**」同源：**名字出现 ≠ 名字被用上**。
    ⇒ 两个事实必须**分开判**，且判节点而不是判字符串。
    """
    binds = False
    calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.asname == want or a.name == want:
                    binds = True
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == want:
                calls += 1
    return binds, calls


def test_开发服务器启动时也必须落好():
    """⚠ 少了这一步，`python -m app.backend.server` 这条路整个配不生效。

    ⚠⚠ 判**两件独立的事**（导入绑定 + 真的被调用），不是判字符串出现：
    变异台架第一版只摘掉 import 而留下调用，字符串判据照样绿。
    """
    src = _lifespan_source()
    binds, calls = _calls_and_binds(src, ast.parse(src))
    assert binds, (
        "`server.py` 的 `lifespan` 里没有 `from app.backend.config import "
        "apply_embed_url_env` ⇒ 那个名字未定义 ⇒ 调用处抛 NameError "
        "被 except 吞掉 ⇒ 开发服务器这条路的向量端点永远不落成")
    assert calls >= 1, (
        "lifespan 里**导入了却没调用** `apply_embed_url_env` ⇒ 同样不生效。"
        "症状是 `sort=interest` 报「embedding 后端 localhost:11434 不可用」"
        "而配置里明明配的是别的地址")


def test_两条入口路径都必须有():
    """⚠ 覆盖性守卫，不是保证。

    已知两条会直接服务请求的启动路径，**每加一条新的就要补进来**：

        ① 桌面 app     → `core/app.py` 的 `AppContext.__init__`
        ② 开发服务器   → `app/backend/server.py` 的 `lifespan`

    ⚠⚠ 这条判据**发现不了「漏了第三条入口」** —— 清单是手写的，
    漏写时它照样绿。⚠ 它的作用只是「已知的这两条不许被拆掉」。
    ⇒ 新增入口路径时，**必须**回来把这条清单加上，
      并在那个新入口旁边写一行注释指回本文件。
    """
    app_src = (pathlib.Path(cfg_mod.__file__).resolve().parents[2] / "core" / "app.py")
    app_src = app_src.read_text(encoding="utf-8")
    tree = ast.parse(app_src)
    ctx = [n for n in ast.walk(tree)
           if isinstance(n, ast.ClassDef) and n.name == "AppContext"
           for f in n.body
           if isinstance(f, ast.FunctionDef) and f.name == "__init__"]
    assert ctx, "core/app.py 里找不到 AppContext.__init__"
    seg = ast.get_source_segment(app_src, ctx[0]) or ""
    binds, calls = _calls_and_binds(seg, ast.parse(seg))
    assert binds and calls >= 1, (
        "AppContext.__init__ 里没有**导入并调用** `apply_embed_url_env` "
        "(binds=%s calls=%d) ⇒ 桌面 app 那条路不生效" % (binds, calls))


def test_落成失败不许阻断启动(tmp_path):
    """配置向量端点失败时，真实启动流程仍应提供论文库。"""
    root = pathlib.Path(cfg_mod.__file__).resolve().parents[2]
    env = {
        **os.environ,
        "ASSISTANT_DATA_DIR": str(tmp_path),
        "PAPERS_DB": str(tmp_path / "papers.db"),
        "C8_SCHEDULER_ENABLED": "0",
        "PAPER_EMBED_URL": "http://127.0.0.1:9",
        "PYTHONPATH": str(root),
    }
    code = '''
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.backend.server import create_app

with patch("app.backend.config.apply_embed_url_env",
           side_effect=RuntimeError("fixture embed configuration failed")) as apply:
    with TestClient(create_app()) as client:
        health = client.get("/health")
        assert health.status_code == 200, health.text
        assert "library" in health.json()["modules"]
        listing = client.get("/api/papers")
        assert listing.status_code == 200, listing.text
        assert listing.json()["status"] == "ok"
    apply.assert_called_once_with()
'''
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fixture embed configuration failed" in result.stdout
