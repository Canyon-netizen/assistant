# -*- coding: utf-8 -*-
"""健康检查的异常分支不得把 `str(e)` 直接交给界面。

## 缺陷（2026-10-03，子 agent 报、实测补齐）
`app/backend/monitor.py` 的 `health()` 三个 except 分支都是
`str(e)[:100]`，而**同一个函数里成功分支是人话**
（`剩余 463.5 GB`、`未安装`）。
前端 `monitor-panel.js:83` 把 `detail` 原样渲进健康条。

### 实测（原样输出，不是推测）
    OSError(28, 'No space left on device')    → [Errno 28] No space left on device
    OSError(13, 'Permission denied')          → [Errno 13] Permission denied: /Users/zhourui/code/assistant
    OSError(2,  'No such file or directory')  → [Errno 2] No such file or directory: /Users/zhourui/code/assistant

⇒ 后两条**都带用户家目录**。子 agent 当初把这点标成「存疑（未实测）」，
   本轮实测把它关掉了。

## 本文件守三条
  ① **任何** check 的任何异常都不得把 `str(e)` 交出去（含未知 check）
  ② 必须说清**下一步是什么**（清磁盘 / 改权限 / 重探测）
  ③ 「磁盘满了」与「无权读取」**不许混为一谈** ——
     实测 errno 28 与 13 在磁盘这项上含义完全不同
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MONITOR = ROOT / "app" / "backend" / "monitor.py"
SRC = MONITOR.read_text(encoding="utf-8")

# 实测会用到的路径片段（用假路径也要能抓住「交出了 str(e)」这件事）
USER_PATH = "/Users/someone/Library/Application Support/ResearchAssistant"


def _f(check, exc):
    from app.backend.monitor import _friendly_check_error
    return _friendly_check_error(check, exc)


# ── ① 不得交出 str(e) ─────────────────────────────────────────

def test_磁盘三种真实异常都不得带出路径():
    for exc in (OSError(28, "No space left on device"),
                OSError(13, "Permission denied: " + USER_PATH),
                OSError(2, "No such file or directory: " + USER_PATH),
                PermissionError(13, "Permission denied: " + USER_PATH)):
        out = _f("disk", exc)
        assert USER_PATH not in out, \
            "把触发路径交给了界面：" + out
        assert "/Users/" not in out, out
        assert "Errno" not in out, "仍在漏 errno 原文：" + out


def test_未知check也绝不能交出str_e():
    """最容易漏的一条：兜底分支常写成 `return str(e)`。

    兜底**更**不能交出 str(e) —— 未知 check 意味着我们连它是什么都不知道，
    而 OSError 的 str 必带路径。
    """
    for check in ("", "memory", "数据库", "某个新加的 check"):
        out = _f(check, OSError(2, "No such file or directory: " + USER_PATH))
        assert USER_PATH not in out, \
            "未知 check 泄漏了路径（%r）：%s" % (check, out)
        assert "[Errno" not in out, \
            "交出了 errno 原文（%r）：%s" % (check, out)


def test_源码里三处except都不得再写str_e():
    """扫可执行语句（剥 docstring / 块注释 / `#` 行注释）。"""
    body = re.sub(r'"""[\s\S]*?"""', "", SRC)
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    body = re.sub(r"#[^\n]*", "", body)
    hits = re.findall(r'detail["\']?\s*:\s*str\(e\)', body)
    assert not hits, "还有 detail 直接取 str(e)：" + str(hits)


# ── ② 必须说清下一步 ─────────────────────────────────────────

def test_磁盘满要说清怎么修():
    out = _f("disk", OSError(28, "No space left on device"))
    assert "满" in out, out
    assert "重新探测" in out or "清理" in out or "空间" in out, \
        "没说下一步：" + out


def test_每种check都要给出动作():
    for check in ("disk", "ollama", "llm", "memory"):
        out = _f(check, RuntimeError("x"))
        assert out.strip(), check
        assert len(out) >= 10, (check, out)


# ── ③ 磁盘满 vs 无权限，不许混 ────────────────────────────────

def test_磁盘满与无权读取必须说成两件事():
    full = _f("disk", OSError(28, "No space left on device"))
    denied = _f("disk", OSError(13, "Permission denied: " + USER_PATH))
    assert full != denied, "两种完全不同的情况说了同一句话"
    assert "满" in full and "满" not in denied, \
        "无权读取被说成「磁盘满了」：" + denied
    assert "权限" in denied, denied


def test_errno错配时不得跟着错():
    """errno 13 在磁盘这项上**不是**「满了」。

    判据是「按 check 分别说」而不是「按异常类型说」——
    同一个 errno 在别的 check 上含义完全不同。
    """
    out = _f("disk", OSError(13, "Permission denied"))
    assert "满" not in out, "errno 13 被当成「磁盘满了」：" + out


# ── ④ 端到端：health() 的 detail 不得含路径 ──────────────────

def test_端到端_health在磁盘异常时不得泄漏路径(tmp_path):
    import shutil
    import app.backend.monitor as M
    cls = [v for v in vars(M).values()
           if isinstance(v, type) and hasattr(v, "health")
           and v.__module__ == "app.backend.monitor"]
    assert cls, "找不到带 health() 的类"
    inst = cls[0]()
    orig = shutil.disk_usage
    shutil.disk_usage = (lambda p: (_ for _ in ()).throw(
        OSError(13, "Permission denied: " + USER_PATH)))
    try:
        detail = inst.health()["checks"]["disk"]["detail"]
    finally:
        shutil.disk_usage = orig
    assert USER_PATH not in detail and "/Users/" not in detail, \
        "端到端仍泄漏路径：" + detail


def test_端到端_健康检查正常时不受影响():
    """改动的只是 except 分支 —— 正常路径必须逐字不变。"""
    import app.backend.monitor as M
    cls = [v for v in vars(M).values()
           if isinstance(v, type) and hasattr(v, "health")
           and v.__module__ == "app.backend.monitor"][0]
    checks = cls().health()["checks"]
    assert set(checks) >= {"llm", "ollama", "disk"}, sorted(checks)
    for name, c in checks.items():
        assert c.get("detail"), "%s 没有 detail" % name
