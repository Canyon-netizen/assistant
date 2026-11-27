#!/usr/bin/env python3
"""tests/app/test_degradation_surfaced.py

守卫：降级状态必须在 `/api/health` 里**看得见**，且**不许**把
「没测」渲染成「好」。

## 为什么有这个文件（2026-10-07）

降级链路修过两轮：`01983b7` 让 `/health` 不再发布从未被测量的字段，
`3b36c6c` 让探测线程**真的**跑起来、且不再泄漏到 lifespan 之外。

⇒ 但 `grep -rn "degradation" app/frontend/` **零命中**。
  后端诚实上报了一个字段，**没有任何界面读它**。

⇒ 后果就是用户拿不到「我现在的检索/问答是不是在用我以为的那条路径」：
  嵌入服务掉了、检索已退成 FTS5 关键词，界面上一个字的提示都没有
  ——而科研场景里「换个说法问同一件事搜不到」会被当成**文献库里没有**。

## 本文件钉四件事

1. `/api/health` 必须带上降级状态（**打真端点**，不打类）
2. **没探测过 ⇒ `unknown`，绝不许 `ok`**
   （`unknown` 在前端渲染成 `?` 且不带 `ok` class，不冒充绿勾）
3. **测不了 ⇒ 带上原因**（`not_applicable_reason`），
   只说「测不了」不给行动依据等于没说
4. 追加的检查项**必须被数进 `summary`**，否则界面顶上的结论
   与逐条显示互相矛盾
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.degradation import (  # noqa: E402
    COMPONENTS, DegradationState, Mode, degradation_checks,
)


@pytest.fixture(autouse=True)
def _隔离单例():
    """每条用例都从干净单例出发（**不是**「恢复进来时的样子」）。

    ⚠ 与 `tests/app/test_degradation_honesty.py` 同一条教训：
      保存/恢复**不是隔离** —— 保存下来的原值本身可能就是脏的。
    """
    from app.backend import degradation
    degradation.stop_background_probe(timeout=5.0)
    st = degradation.STATE_DEG
    saved = {c: getattr(st, c) for c in COMPONENTS}
    saved["probed"] = set(st.probed)
    saved["not_applicable"] = set(st.not_applicable)
    saved["_na_reasons"] = dict(st._na_reasons)
    saved["_last_ok"] = dict(st._last_ok)
    saved["_fail_counts"] = dict(st._fail_counts)
    clean = DegradationState()
    for c in COMPONENTS:
        setattr(st, c, getattr(clean, c))
    st.probed, st.not_applicable = set(), set()
    st._na_reasons, st._last_ok, st._fail_counts = {}, {}, {}
    try:
        yield
    finally:
        degradation.stop_background_probe(timeout=5.0)
        for k, v in saved.items():
            setattr(st, k, v)


def _查(checks, 名字前缀):
    for c in checks:
        if str(c.get("name", "")).startswith(名字前缀):
            return c
    return None


# ── ① 端点必须真的带上它 ──────────────────────────────────────────

def test_api_health真的带上了降级状态():
    """⚠ 作用域纪律：**打真端点**，不打类。

    名与实不符的判据比没有判据更坏 —— 仓库里已经栽过一次
    （`test_health端点不再发布未测量的字段` 调的是 `AppContext().health()`
    而非 HTTP 端点，而它自己的 docstring 就写着这一点）。
    """
    from fastapi.testclient import TestClient
    from app.backend.server import app
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    names = [str(x.get("name", "")) for x in body["checks"]]
    assert any(n.startswith("降级档位") for n in names), \
        f"/api/health 里没有降级状态：{names}"


def test_追加的检查项必须被数进summary():
    """⚠⚠ 否则界面顶上的结论与逐条显示**互相矛盾**。

    症状：某条腿是 `error`、逐条显示红字，而 summary 说
    `errors: 0 / healthy: true` ⇒ 用户点开面板看到的是「一切正常」。
    """
    from fastapi.testclient import TestClient
    from app.backend.server import app
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    checks, summary = body["checks"], body["summary"]
    逐条数 = sum(1 for x in checks if x.get("status") == "error")
    逐条警 = sum(1 for x in checks if x.get("status") in ("warning", "warn"))
    assert summary["total"] == len(checks), (summary, len(checks))
    assert summary["errors"] == 逐条数, (summary, 逐条数)
    assert summary["warnings"] == 逐条警, (summary, 逐条警)


# ── ② 没探测过 ≠ 好 ──────────────────────────────────────────────

def test_一条探测都没跑过时全部是unknown():
    """⚠⚠ 本组存在的理由：`3b36c6c` 刚在 `/health` 上治过
    「没探测过却报 true」。**同一个错不能在另一个端点再犯一次。**"""
    out = degradation_checks()
    降级 = _查(out, "降级档位")
    assert 降级["status"] == "unknown", 降级
    for c in COMPONENTS:
        条 = _查(out, _名字表[c])
        assert 条 is not None, "少了 %s 这条：%r" % (c, [x["name"] for x in out])
        assert 条["status"] == "unknown", \
            f"{c} 从没探测过却报 {条['status']} —— 这是发布从未被测量的状态"


_名字表 = {
    "llm": "LLM 可达性",
    "embedding": "语义检索",
    "network": "网络",
    "disk_ok": "磁盘余量",
    "memory_ok": "内存余量",
}


def test_认不出来的档位名一律当unknown():
    """⚠ 负向：老后端 / 拼错 / 未来新增档位 ⇒ 都不许退回 normal。"""
    out = degradation_checks({"mode": "totally_made_up"})
    assert _查(out, "降级档位")["status"] == "unknown", out


# ── ③ 测不了要给原因 ──────────────────────────────────────────────

def test_测不了必须带原因():
    """⚠ `mark_not_applicable(component, reason)` 原来把 `reason` 扔掉了
    —— 「旋钮接了不生效」那一族。调用方认真写了原因却存不下来。"""
    from app.backend import degradation
    degradation.mark_not_applicable("network", "无单一入口，只能被动测")
    条 = _查(degradation_checks(), "网络")
    assert 条["status"] == "unknown", 条
    assert "无单一入口" in 条["message"], \
        "只说「测不了」而不说为什么，等于没告诉用户任何能行动的东西：" + 条["message"]


def test_没有原因时也不能冒充测过():
    """负控：原因缺失时文案要说「还没探测过」，不能说「测不了：」后面空白。"""
    条 = _查(degradation_checks(), "网络")
    assert "？" not in 条["message"] and ":" != 条["message"][-1], 条
    assert "没" in 条["message"], 条


# ── ④ 降级 ≠ 故障（全部标红会让人对红字脱敏）──────────────────────

def test_embedding掉档只算warning不算error():
    """⚠ 「还能搜，只是搜得差」与「完全不能用」不该同样标红。"""
    snap = {"mode": "keyword_retrieval", "llm": True, "embedding": False,
            "network": None, "disk_ok": True, "memory_ok": True,
            "probed": ["llm", "embedding", "disk_ok", "memory_ok"],
            "not_applicable": ["network"], "not_applicable_reason": {}}
    out = degradation_checks(snap)
    assert _查(out, "语义检索")["status"] == "warning", out
    assert _查(out, "降级档位")["status"] == "warning", out


def test_模型掉档算error():
    """对照：模型不可用 ⇒ 问答根本不调模型 ⇒ 那是故障。"""
    snap = {"mode": "rule_only", "llm": False, "embedding": True,
            "network": None, "disk_ok": True, "memory_ok": True,
            "probed": ["llm", "embedding", "disk_ok", "memory_ok"],
            "not_applicable": ["network"], "not_applicable_reason": {}}
    out = degradation_checks(snap)
    assert _查(out, "LLM 可达性")["status"] == "error", out
    assert _查(out, "降级档位")["status"] == "error", out


def test_坏掉的那条腿要说出探测打的到底是哪个地址():
    """⚠⚠ 真机实测：`PAPER_EMBED_URL` 没设时探测打 11434，
    而真机上跑的是 11450（回填显式 `--embed-url` 指过去的）。

    ⇒ 只说「嵌入服务不可用」不够：用户会去启动 11434 上的 ollama，
      而那**根本不是**检索会用的那个服务。
    """
    snap = {"mode": "keyword_retrieval", "llm": None, "embedding": False,
            "network": None, "disk_ok": True, "memory_ok": True,
            "probed": ["embedding", "disk_ok", "memory_ok"],
            "not_applicable": ["llm", "network"], "not_applicable_reason": {}}
    条 = _查(degradation_checks(snap), "语义检索")
    assert "http" in 条["message"], \
        "没说出探测打的地址：" + 条["message"]
    assert 条["suggestion"], "报故障必须给出可执行的下一步"


# ── ⑤ 负控：读取失败不许返回空列表 ────────────────────────────────

def test_读不到状态时返回一条unknown而不是空列表(monkeypatch):
    """⚠⚠ **空列表在界面上与「一切正常」长得一模一样。**

    ⇒ 读不到必须是一条 `unknown`，让读者知道「这一段没读到」。
    """
    from app.backend import degradation
    monkeypatch.setattr(
        degradation.STATE_DEG, "snapshot",
        lambda: (_ for _ in ()).throw(RuntimeError("假装这里炸了")))
    out = degradation_checks()
    assert out, "返回了空列表 —— 那在界面上等于「一切正常」"
    assert out[0]["status"] == "unknown", out
    assert "假装这里炸了" in out[0]["message"], out