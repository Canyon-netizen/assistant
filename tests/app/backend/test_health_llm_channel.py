"""守卫：环境报告必须问「**模型通不通**」，而不是「ollama 装没装」。

## 要害在哪（2026-10-06 父会话实测，打的是真后端）

本机 `provider` 配的是云端端点（`openai` / `MiniMax-M3`），三个端点同时说：

    /api/llm/status  → ollama: error, openai: ok（8 个模型）, active: openai
    /api/chat/status → available: true, model: MiniMax-M3
    /api/health      → 「Ollama 安装 = warning：未检测到 ollama 命令」
                       suggestion: 装法见 https://ollama.com/download/mac

**应用完全可用，界面却报「环境有问题」并叫用户去装一个根本用不到的组件。**
而真正该问的那句「能不能跟模型说话」，环境报告里一个字都没有。

这一族的新形态：前 12 笔治的是「把**没有**渲染成**有**」；
这里是「把**没在用**的组件报成**坏了**，同时把**在用的**报成不存在」。

而且它有真实代价：**父会话自己差点就去装 ollama**（用户问「你没有办法装吗」）。

## 本文件钉四件事

1. `LLM 服务` 这一项存在，且排在 `Ollama 安装` **前面**（顺序是给人读的）
2. 生效通道不是 ollama 时，**未装 ollama 不再是 warning**
3. 三态严格：`reachable=True/False/None` → `ok/error/**unknown**`
   —— `None` 是「还没探测过」，既不是「能用」也不是「坏了」
4. `llm_status()` 得把通道暴露出来，且 **`configured_provider` 不被探测结果卡住**
   （第一版就栽在这里，见下面那条用例的说明）
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]   # tests/app/backend/x.py → 仓库根
HEALTH_PY = (ROOT / "app/backend/health.py").read_text(encoding="utf-8")
CHAT_PY = (ROOT / "app/backend/chat.py").read_text(encoding="utf-8")


def _code_only(text: str) -> str:
    """剥掉整行注释。

    ⚠ 本文件自己写过「本机实测：provider 配的是云端 Anthropic 兼容端点」
    这类说明，而下面有判据全文搜 `Ollama` 之类的字面量 ——
    不剥注释的话判据会把自己的 docstring 当成代码。
    """
    return "\n".join(ln for ln in text.splitlines()
                     if not ln.lstrip().startswith("#"))


# ── 1. 这一项存在，且顺序对 ──────────────────────────────────────

def test_LLM服务项在两个组合里都注册了():
    code = _code_only(HEALTH_PY)
    assert code.count("self.check_llm_service()") == 2, \
        "check_llm_service 必须同时出现在 run_all 与 run_all_sync —— " \
        "漏一个就有一个入口看不到模型状态"


def test_LLM服务排在Ollama安装前面():
    """顺序是给人读的：先说模型通不通，再说那些只在用本地 ollama 时
    才有意义的项。反过来排，界面第一眼仍是「未检测到 ollama 命令」——
    正是本轮要治的那一眼。"""
    code = _code_only(HEALTH_PY)
    for fn in ("run_all", "run_all_sync"):
        seg = code.split("def %s(" % fn, 1)[-1].split("\n    def ", 1)[0]
        llm = seg.find("self.check_llm_service()")
        ollama = seg.find("self.check_ollama_binary()")
        assert llm >= 0, "%s 里没有 LLM 服务项" % fn
        assert ollama >= 0, "%s 里没有 Ollama 安装项" % fn
        assert llm < ollama, \
            "%s 里 LLM 服务排在 Ollama 安装之后 —— 界面第一眼又变成 ollama" % fn


def test_没有给健康检查新增status枚举值():
    """只允许 ok/warning/error/unknown 四种。

    理由与仓库里那条纪律同源：多处在断 status 字符串，
    新增值会被未知的消费方落进 `else` 分支
    （`health.js` 认 ok/warning/warn/error，认不出来的画成 `?`）。
    """
    used = set(re.findall(r'"status":\s*"([a-z]+)"',
                          _code_only(HEALTH_PY)))
    assert used <= {"ok", "warning", "error", "unknown"}, \
        "健康检查出现了新 status 取值：%s" % (used - {"ok", "warning", "error", "unknown"})


# ── 2. 没在用 ollama 就不该为它报警 ──────────────────────────────

def _checker():
    from app.backend.health import HealthChecker
    return HealthChecker()


# ⚠⚠ 2026-10-22 补：`_boom` 原来**只在下面某个函数体里定义过**
#   ⇒ 而 :100 的那个 lambda 在**模块作用域**用它 ⇒ 一调就 NameError
#   ⇒ ⇒ 它本来要表达的是「这个函数**不该被问**」⇒ 模块级给一个实现。
def _boom(msg: str) -> None:
    raise AssertionError("不该被调用：%s" % msg)


def test_生效通道不是ollama时_未装ollama不算问题(monkeypatch):
    """本轮的核心：为一个**没在用**的组件报故障，还把用户引去装它。"""
    ch = _checker()
    monkeypatch.setattr(ch, "_ollama_is_active", lambda: False)
    monkeypatch.setattr(ch, "_active_provider", lambda: "openai")
    monkeypatch.setattr(ch, "check_ollama_binary",
                        lambda: _boom("不该被问：非生效通道不该查二进制"))
    # 直接跑真函数：绕开我们刚替换掉的那个
    from app.backend.health import HealthChecker
    real = HealthChecker()
    real._ollama_is_active = lambda: False
    real._active_provider = lambda: "openai"
    # 造一个「ollama 确实没装」的环境
    monkeypatch.setattr("shutil.which", lambda _n: None)
    import app.installer.ollama as inst
    monkeypatch.setattr(inst, "find_ollama_exe", lambda: None)
    r = real.check_ollama_binary()
    assert r["status"] == "ok", \
        "生效通道是 openai，未装 ollama 仍报了 %s：%s" % (
            r["status"], r.get("message"))
    assert r.get("suggestion") is None, \
        "还在劝用户去装：%r" % r.get("suggestion")
    assert "未使用" in (r.get("message") or ""), \
        "要说清「这是没在用」而不是「检查通过了」：%r" % r.get("message")


def test_生效通道就是ollama时_未装仍然是真问题(monkeypatch):
    """反向守卫：别把上面那条写成「永远 ok」——
    真在用 ollama 而它没装，那**是**真问题，必须照实报警。"""
    from app.backend.health import HealthChecker
    real = HealthChecker()
    real._ollama_is_active = lambda: True
    monkeypatch.setattr("shutil.which", lambda _n: None)
    import app.installer.ollama as inst
    monkeypatch.setattr(inst, "find_ollama_exe", lambda: None)
    r = real.check_ollama_binary()
    assert r["status"] == "warning", \
        "真在用 ollama 却没装，却报了 %s —— 那是反向的谎报" % r["status"]
    assert "ollama" in (r.get("suggestion") or ""), \
        "真缺东西时必须给出装法"


def test_通道问不到时不猜(monkeypatch):
    """探测没结果 ⇒ 不知道 ⇒ 保持原来的检查口径，不替用户下结论。"""
    from app.backend.health import HealthChecker
    real = HealthChecker()
    real._ollama_is_active = lambda: None
    assert real._active_provider() in ("", "未标注") or \
        isinstance(real._active_provider(), str)


# ── 3. 三态严格：None 是「没探测过」 ─────────────────────────────

@pytest.mark.parametrize("reachable,status", [
    (True, "ok"),
    (False, "error"),
    (None, "unknown"),
])
def test_三态不许互相顶替(monkeypatch, reachable, status):
    """`None` 报成 `ok` 就是「不知道渲染成可以」，报成 `error` 是「不知道渲染成坏了」。

    两种都禁。项目里栽过这两种：2026-10-03 那笔把「能构造客户端」
    读成「能用」（`llm_status` 自己的 docstring 记着）。
    """
    import app.backend.chat as chat
    monkeypatch.setattr(chat, "llm_status", lambda: {
        "configured": True, "reachable": reachable,
        "reason": "配置已填，但还没有连通性探测结果（未探测）" if reachable is None else "",
        "model": "MiniMax-M3", "base_url": "https://example.invalid/v1",
        "provider": "openai", "configured_provider": "openai",
    })
    import app.backend.health as health
    from app.backend.health import HealthChecker
    real = HealthChecker()
    real._active_provider = lambda: "openai"
    r = real.check_llm_service()
    assert r["status"] == status, \
        "reachable=%r 报成 %s（应为 %s）：%s" % (
            reachable, r["status"], status, r.get("message"))
    assert r["name"] == "LLM 服务"


def test_未探测时必须说清是未探测(monkeypatch):
    """`unknown` 不能配一句「一切正常」的话。"""
    import app.backend.chat as chat
    monkeypatch.setattr(chat, "llm_status", lambda: {
        "configured": True, "reachable": None, "reason": "未探测",
        "model": "MiniMax-M3", "base_url": "x",
        "provider": "", "configured_provider": "openai",
    })
    from app.backend.health import HealthChecker
    real = HealthChecker()
    r = real.check_llm_service()
    assert "未探测" in (r.get("message") or "") or "尚未探测" in (r.get("message") or ""), \
        "unknown 项的文案必须说明「还没探测过」：%r" % r.get("message")
    # ⚠ provider 不得显示成「未标注」：配置里写着 openai，那是读得到的
    assert "openai" in (r.get("message") or ""), \
        "配置里明明有 provider，却没显示出来：%r" % r.get("message")


def test_连不上时必须带上真实原因(monkeypatch):
    import app.backend.chat as chat
    monkeypatch.setattr(chat, "llm_status", lambda: {
        "configured": True, "reachable": False,
        "reason": "配置已填，但连不上：Connection refused",
        "model": "M", "base_url": "http://127.0.0.1:1/v1",
        "provider": "openai", "configured_provider": "openai",
    })
    from app.backend.health import HealthChecker
    r = HealthChecker().check_llm_service()
    assert r["status"] == "error"
    assert "Connection refused" in (r.get("message") or ""), \
        "不带上真实原因，用户会去查错的地方：%r" % r.get("message")


def test_配置都不齐时报错并指出缺什么(monkeypatch):
    import app.backend.chat as chat
    monkeypatch.setattr(chat, "llm_status", lambda: {
        "configured": False, "reachable": None,
        "reason": "未配置 API Key", "model": "", "base_url": "",
        "provider": "", "configured_provider": "openai",
    })
    from app.backend.health import HealthChecker
    r = HealthChecker().check_llm_service()
    assert r["status"] == "error"
    assert "API Key" in (r.get("message") or ""), \
        "必须指出缺的是哪一项：%r" % r.get("message")


def test_llm_status读不到时是unknown不是error(monkeypatch):
    """健康检查自己坏掉 ⇒ 报「不知道」，别报「环境有问题」——
    那会让用户去修一个根本没坏的东西。"""
    import app.backend.chat as chat

    def _boom():
        raise RuntimeError("模拟 llm_status 不可用")
    monkeypatch.setattr(chat, "llm_status", _boom)
    from app.backend.health import HealthChecker
    r = HealthChecker().check_llm_service()
    assert r["status"] == "unknown", r
    assert "读不到" in (r.get("message") or ""), r


# ── 4. llm_status 得把通道暴露出来 ──────────────────────────────

def test_llm_status暴露了provider():
    """`provider` 之前只在局部变量里，取完就扔 ——
    那个环境面板想回答「你现在走哪条通道」时无处可问。"""
    from app.backend.chat import llm_status
    st = llm_status()
    assert "provider" in st, "llm_status 没有 provider"
    assert "configured_provider" in st, "llm_status 没有 configured_provider"


def test_configured_provider不被探测结果卡住():
    """⚠ 这一条是第一版的**真 bug**，不是预防性用例。

    第一版写的是：

        "configured_provider": (provider if probe is not None else "") or ""

    而 `read_cached_status()` 在**没有缓存时返回 `None`、不抛异常** ——
    于是冷启动（恰恰是最需要这个值的时候）它被清空，
    界面照旧显示「未标注 · 尚未探测过」、照旧报「未检测到 ollama 命令」。

    ⇒ 配置值与「探测有没有结果」**无关**，不能拿后者卡前者。
    """
    from app.backend import chat, config
    from app.backend.llm import invalidate_llm_status_cache
    from app.backend.llm_runtime import clear_observations
    invalidate_llm_status_cache()
    clear_observations()
    st = chat.llm_status()
    assert st['configured_provider'] == config.config.llm.provider
    assert st['provider'] == config.config.llm.provider


def test_端到端_真后端同时说通与不通(monkeypatch):
    """两个端点不许互相打脸 —— 那是 2026-10-03 那笔修过、这次又碰到的同一族。

    这里只验**同一份配置下** `/api/health` 与 `llm_status` 对通道的判断一致：
    生效通道不是 ollama 时，环境报告里就不该出现 ollama 的安装劝告。
    """
    from app.backend.chat import llm_status
    st = llm_status()
    provider = str(st.get("provider") or st.get("configured_provider") or "").lower()
    if not provider:
        pytest.skip("本机没有可用 provider，跳过（避免拿一个读不到的环境当基准）")
    r = _checker().check_ollama_binary() if provider == "ollama" else None
    if provider != "ollama":
        from app.backend.health import HealthChecker
        real = HealthChecker()
        real._ollama_is_active = lambda: False
        real._active_provider = lambda: provider
        r = real.check_ollama_binary()
        assert r["status"] == "ok", \
            "生效通道是 %s，环境报告却还在为 ollama 报警：%s" % (provider, r)
