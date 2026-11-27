"""Backend HTTP API 单元测试。

跑法：python -m app.backend.tests.test_server

设计：
- spawn 后端子进程（端口 7861）→ 等 health ok → 跑 HTTP 测试 → kill
- 用 stdlib urllib 调真实 HTTP，不依赖 requests / pytest
- fastapi 是可选依赖：装了跑 FastAPI 路径；没装 skip（不 fail CI）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, Optional

# 让"从项目根 import"成立
APP_ROOT = Path(__file__).resolve().parents[3]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# 测试配置
TEST_PORT = 7861
BASE_URL = f"http://127.0.0.1:{TEST_PORT}"
SERVER_MODULE = "app.backend.server"
STARTUP_TIMEOUT = 30  # 秒
HEALTH_POLL_INTERVAL = 0.5  # 秒

# 结果统计
RESULTS = {"passed": 0, "failed": 0, "skipped": 0, "details": []}
SERVER_PROCESS: Optional[subprocess.Popen] = None


def _record(name: str, status: str, detail: str = "") -> None:
    """status: pass / fail / skip"""
    if status == "pass":
        RESULTS["passed"] += 1
    elif status == "fail":
        RESULTS["failed"] += 1
    elif status == "skip":
        RESULTS["skipped"] += 1
    icon = {"pass": "✓", "fail": "✗", "skip": "⊘"}.get(status, "?")
    print(f"  {icon} [{name}] {detail}")
    RESULTS["details"].append({"name": name, "status": status, "detail": detail})


def _http_request(path: str, method: str = "GET", data: Optional[Dict] = None,
                  timeout: int = 30) -> Dict[str, Any]:
    """用 stdlib urllib 发送 HTTP 请求。"""
    url = BASE_URL + path
    headers = {"Content-Type": "application/json"}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return {"status": resp.status, "body": json.loads(raw) if raw else {}}
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8")
            return {"status": e.code, "body": json.loads(body) if body else {}}
        except Exception:
            return {"status": e.code, "body": {}}
    except urllib.error.URLError as e:
        raise RuntimeError(f"HTTP 请求失败: {e}")


def _wait_health() -> bool:
    """等待 server health 端点就绪。"""
    deadline = time.time() + STARTUP_TIMEOUT
    while time.time() < deadline:
        try:
            r = _http_request("/health", timeout=5)
            if r.get("status") == 200 and r.get("body", {}).get("status") == "ok":
                return True
        except Exception:
            pass
        time.sleep(HEALTH_POLL_INTERVAL)
    return False


def _start_server() -> bool:
    """启动后端 server 子进程。"""
    global SERVER_PROCESS
    env = os.environ.copy()
    env["APP_PORT"] = str(TEST_PORT)
    env["PYTHONPATH"] = str(APP_ROOT)

    # 先检查 fastapi 是否可用
    try:
        import fastapi  # noqa: F401
    except ImportError:
        _record("server_start", "skip", "fastapi 未装，跳过测试")
        return False

    # 启动 server
    cmd = [sys.executable, "-m", SERVER_MODULE]
    try:
        SERVER_PROCESS = subprocess.Popen(
            cmd,
            cwd=str(APP_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except Exception as e:
        _record("server_start", "fail", f"启动失败: {e}")
        return False

    # 等待 health ok
    if not _wait_health():
        _record("server_start", "fail", "健康检查超时")
        if SERVER_PROCESS:
            SERVER_PROCESS.terminate()
        return False

    _record("server_start", "pass", f"进程 {SERVER_PROCESS.pid} 监听 {TEST_PORT}")
    return True


def _stop_server():
    """停止 server 子进程。"""
    global SERVER_PROCESS
    if SERVER_PROCESS:
        try:
            SERVER_PROCESS.terminate()
            SERVER_PROCESS.wait(timeout=5)
        except Exception:
            try:
                SERVER_PROCESS.kill()
            except Exception:
                pass
        SERVER_PROCESS = None


def _run(name: str, fn):
    """统一调度器。"""
    print(f"\n[{name}]")
    try:
        t0 = time.time()
        result = fn()
        if result is None or result is True:
            _record(name, "pass", f"({(time.time()-t0)*1000:.0f}ms)")
        elif isinstance(result, str):
            # skip 带原因
            _record(name, "skip", result)
    except AssertionError as e:
        _record(name, "fail", f"AssertionError: {e}")
    except Exception as e:
        _record(name, "fail", f"{type(e).__name__}: {e}")


# ─── Tests ───


def _llm_reachable() -> tuple:
    """产品自己说「模型能不能用」⇒ ⇒ 返回 `(能不能, 不能的理由)`。

    ⚖ **2026-10-23（第四十一轮）加**：那 3 条 `chat_*` 检查要真的调模型
    ⇒ ⇒ 本机没装 ollama / 没配 LLM 时它们**必然红** ⇒ ⇒ 而「环境不具备」
    与「产品坏了」在报告里长得一模一样 ⇒ ⇒ **分出来**：
    不能用 ⇒ **skip 并把理由写出来**（`_run` 收到字符串就记 skip）。

    ⚖⚠⚠ **口径：不信「端口通不通」，只信产品自己的探测结论**
    （2026-10-23 实测踩出来的）：默认配置指向 `localhost:11434` ⇒ ⇒ **那个端口是通的**
    ⇒ ⇒ 于是这 3 条**真的跑了** ⇒ ⇒ 而产品回的是「**本次未生成回答。…请检查当前模型**」
    ⇒ ⇒ ⇒ **端口通 ≠ 模型能用** ⇒ ⇒ ⇒ 否则这就是一条**假红**。

    ⚖ 口径：读 `/api/llm/status` 的 `runtime`（产品的 `llm_status()` 三态）：
      · `reachable is True`  ⇒ ⇒ 模型**确认可用** ⇒ ⇒ 真跑
      · `reachable is False` ⇒ ⇒ 连不上 ⇒ ⇒ skip
      · `reachable is None`  ⇒ ⇒ **未探测 / 尚未验证** ⇒ ⇒ skip
    ⇒ ⇒ ⚖ 理由**直接引用产品自己那句**，不自己编一套说法。
    """
    try:
        st = _http_request("/api/llm/status")
        runtime = st["body"].get("runtime") or {}
    except Exception as e:  # noqa: BLE001 - 读不到就按「不能用」说
        return False, f"读不到 /api/llm/status（{type(e).__name__}: {e}）"
    if runtime.get("reachable") is True:
        return True, ""
    reason = (runtime.get("reason") or "").strip() or "产品没给出理由"
    return False, ("产品的 LLM 探测结论不是「可用」（status=%r · reachable=%r）⇒ %s"
                   % (runtime.get("status"), runtime.get("reachable"), reason))


def test_health():
    """测试 /health 返回 ok + 那几个**前端真在用**的字段。

    ⚖⚠ **2026-10-23（第四十轮）更正**：原来这条断言要求 `/health` 里有
    `skills` 列表 ⇒ ⇒ **那个键从来没存在过**（`/health` 的键一直是
    `degradation` · `modules` · `status` · `uptime_s` · `version`）
    ⇒ ⇒ 它**恒红** ⇒ ⇒ **恒红不是绿**。
    ⇒ ⇒ skills 的**真发布点**是 `/api/skills/list`（前端 `papers.js` 就读它）
    ⇒ ⇒ 「至少 8 个 skill」这个**原意图原样保留**，只是搬到它本该在的端点
    ⇒ ⇒ 见 `tests/e1/test_http_api_contract.py`（同一套契约的 pytest 形态）。
    """
    r = _http_request("/health")
    assert r["status"] == 200, f"status={r['status']}"
    body = r["body"]
    assert body.get("status") == "ok", f"status={body.get('status')}"
    assert isinstance(body.get("uptime_s"), int), \
        f"uptime_s 应是整数秒，实际 {body.get('uptime_s')!r}"
    assert body.get("version"), "version 应是非空字符串"

    # 回归：modules 列表不应有重复（docs/archive/health-endpoint-bug.md）
    modules = body.get("modules", [])
    assert len(modules) == len(set(modules)), (
        f"modules 列表不应有重复，实际 {modules}"
    )


def test_skills_list():
    """测试 /api/skills/list：**至少 8 个 skill**，且含那 8 个名字。

    ⚖ 这是原来 `test_health` 里那段断言的**原意图**（`应至少 8 个 skill`），
    ⚖ 只是它原来打错了端点 ⇒ ⇒ 搬到 skills 的真发布点上。
    """
    r = _http_request("/api/skills/list")
    assert r["status"] == 200, f"status={r['status']}"
    body = r["body"]
    skills = body.get("skills", [])
    assert len(skills) >= 8, f"应至少 8 个 skill，实际 {len(skills)}"
    expected = {
        "arxiv_search", "pdf_parser", "python_sandbox", "latex_compile",
        "semantic_scholar", "paper_summarizer", "citation_check", "hf_hub_search",
    }
    actual = {s.get("name") for s in skills if isinstance(s, dict)}
    assert expected <= actual, f"缺少 skill: {expected - actual}"
    assert body.get("count") == len(skills), \
        f"count={body.get('count')} 与实际条数 {len(skills)} 不一致"
    print(f"  → {len(skills)} skills")


def test_chat_search_transformer():
    """测试 /chat 单轮 query：发 "搜索 transformer 论文"，检查 reply 含 "找到" 或 skill 错误信息。"""
    ok, why = _llm_reachable()
    if not ok:
        return why          # ⇒ 记成 skip（环境不具备），不是 fail
    r = _http_request("/chat", method="POST", data={
        "message": "搜索 transformer 论文"
    })
    assert r["status"] == 200, f"status={r['status']}"
    body = r["body"]
    reply = body.get("reply", "")
    # 应该包含 "找到" 或错误信息（不是 crash）
    assert "找到" in reply or "搜索" in reply or "arxiv" in reply.lower(), \
        f"reply 应包含结果或 skill 信息，实际: {reply[:200]}"
    print(f"  → reply: {reply[:100]}...")


def test_chat_python_sandbox():
    """测试 /chat 单轮 query：发 "跑 print(1+2)"，检查 reply 含 "4"。"""
    ok, why = _llm_reachable()
    if not ok:
        return why          # ⇒ 记成 skip（环境不具备），不是 fail
    r = _http_request("/chat", method="POST", data={
        "message": "跑 print(1+2)"
    })
    assert r["status"] == 200, f"status={r['status']}"
    body = r["body"]
    reply = body.get("reply", "")
    assert "4" in reply, f"reply 应包含 4，实际: {reply[:200]}"
    print(f"  → reply: {reply[:100]}...")


def test_chat_multi_turn():
    """测试 /chat 多轮：发 2 条消息，第 2 条也要成功。"""
    ok, why = _llm_reachable()
    if not ok:
        return why          # ⇒ 记成 skip（环境不具备），不是 fail
    # 第一轮
    r1 = _http_request("/chat", method="POST", data={
        "message": "你好",
        "history": []
    })
    assert r1["status"] == 200, f"第一轮 status={r1['status']}"
    reply1 = r1["body"].get("reply", "")
    assert reply1, "第一轮 reply 不应为空"

    # 第二轮（带 history）
    r2 = _http_request("/chat", method="POST", data={
        "message": "再跑一下 print(3+5)",
        "history": [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": reply1}
        ]
    })
    assert r2["status"] == 200, f"第二轮 status={r2['status']}"
    reply2 = r2["body"].get("reply", "")
    assert "8" in reply2, f"第二轮 reply 应包含 8，实际: {reply2[:200]}"
    print(f"  → 第1轮: {reply1[:50]}... | 第2轮: {reply2[:50]}...")


def test_settings_get():
    """测试 /settings GET 返回默认 settings。

    ⚖⚠ **2026-10-23（第四十轮）更正**：原来这里断言 `feishu_enabled` 在 settings 里
    ⇒ ⇒ 全仓搜 `feishu_enabled` ⇒ **只有这一行断言本身**
    ⇒ ⇒ 它**从没存在过** ⇒ ⇒ 钉它等于把不存在的东西写进契约 ⇒ ⇒ 删掉那一行
    （另两个键实测都在）。
    """
    r = _http_request("/settings")
    assert r["status"] == 200, f"status={r['status']}"
    body = r["body"]
    settings = body.get("settings", {})
    assert isinstance(settings, dict) and settings, \
        f"应回 {{\"settings\": {{…}}}}，实际顶层键 {sorted(body) if isinstance(body, dict) else body}"
    # 检查默认字段存在
    assert "llm_base_url" in settings
    assert "ollama_model" in settings
    print(f"  → settings keys: {list(settings.keys())}")


def test_settings_post():
    """测试 /settings POST 更新 llm_base_url。

    ⚖⚠ **2026-10-23（第四十轮）两处更正**：
    ① 原来最后一步断言「`/health` 的 `llm_enabled` 应为 True」
       ⇒ ⇒ `/health` **从来没有** `llm_enabled` 这个键
       ⇒ ⇒ LLM 状态在**另一个端点** `/api/llm/status`（前端 `app.js` / `chat.js`
       就是这么读的）⇒ ⇒ 改成断言那个端点**回得出形状**，且**说得出为什么不可用**
       （不拿一个假的「可用」冒充）。
    ② 原来「恢复默认」写的是 `llm_base_url: ""`
       ⇒ ⇒ **那会把用户本来配好的地址抹成空** ⇒ ⇒ 改成**先记住原值、测完原样写回**。
    """
    # 先获取当前设置（⚠ 记下来，测完要**原样**写回）
    r1 = _http_request("/settings")
    assert r1["status"] == 200
    old_url = (r1["body"].get("settings") or {}).get("llm_base_url") or ""

    # 更新设置（设置一个假的 llm_base_url，观察返回的 routing_source 变化）
    new_url = "http://localhost:11434"
    r2 = _http_request("/settings", method="POST", data={
        "llm_base_url": new_url
    })
    assert r2["status"] == 200, f"status={r2['status']}"
    body = r2["body"]
    settings = body.get("settings", {})
    assert settings.get("llm_base_url") == new_url, "llm_base_url 应更新"

    # 读回一次 ⇒ 真的落盘了（不是只回声）
    r2b = _http_request("/settings")
    assert (r2b["body"].get("settings") or {}).get("llm_base_url") == new_url, \
        "再读一次应是刚写进去的值"

    # LLM 状态在**另一个端点**：它得回得出形状，且**说得出为什么不可用**
    r3 = _http_request("/api/llm/status")
    assert r3["status"] == 200, f"/api/llm/status status={r3['status']}"
    st = r3["body"]
    for key in ("active", "configured_provider", "runtime"):
        assert key in st, f"/api/llm/status 应有 {key}"
    runtime = st.get("runtime") or {}
    assert isinstance(runtime, dict) and runtime, "runtime 应是非空对象"

    # 恢复**原值**（⚠ 不是恢复成空 —— 那会抹掉用户自己的配置）
    _http_request("/settings", method="POST", data={
        "llm_base_url": old_url
    })
    r4 = _http_request("/settings")
    assert (r4["body"].get("settings") or {}).get("llm_base_url") == old_url, \
        "应把 llm_base_url 恢复成原来的值"

    print(f"  → llm_base_url 更新成功并已恢复成原值（{old_url!r}）")


def test_empty_message():
    """测试空消息处理（不能崩）。"""
    r = _http_request("/chat", method="POST", data={
        "message": ""
    })
    # 应该返回 200 而不是 500
    assert r["status"] == 200, f"空消息不应崩溃，status={r['status']}"
    body = r["body"]
    # ⚖⚠ **2026-10-23（第四十轮）更正**：原来这里断言「应有 reply 字段」
    # ⇒ ⇒ 现行返回是 `{"error": "message 不能为空", "status": "error"}`
    # ⇒ ⇒ **没有 reply** ⇒ ⇒ 那条断言**恒红** ⇒ ⇒ 改成「回得出话」：
    #    `reply` 或 `error` 有一个且非空 ⇒ ⇒ 形状可以演进，但不许一声不吭。
    said = body.get("reply") or body.get("error")
    assert said, f"应有非空的 reply 或 error，实际 {body}"
    print(f"  → 空消息处理正常: {str(said)[:50]}...")


def test_malformed_json():
    """测试损坏 JSON 输入（不能崩）。"""
    # 直接发 malformed JSON
    url = BASE_URL + "/chat"
    data = b"not valid json"
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
    # 应该返回 422 或 400，而不是 500
    assert status in (400, 422), f"malformed JSON 应返回 4xx，实际 {status}"
    print(f"  → malformed JSON 返回 {status}")


# ─── Main ───


def main():
    print("=" * 60)
    print("Backend HTTP API 单元测试")
    print("=" * 60)

    # 检查 fastapi 是否安装
    try:
        import fastapi
        print(f"✓ fastapi 已安装，将启动真实 server")
    except ImportError:
        print("⊘ fastapi 未安装，测试将跳过")
        print("  如需运行完整测试：pip install fastapi uvicorn pydantic")
        _record("fastapi_check", "skip", "fastapi 未装")
        # 输出空结果
        print("\n" + "=" * 60)
        print("Results: 0/0 passed | 0 skipped | 0 failed (fastapi required)")
        print("=" * 60)
        return

    # 启动 server
    if not _start_server():
        print("✗ Server 启动失败，测试中止")
        _stop_server()
        print("\n" + "=" * 60)
        print(f"Results: 0/{len(RESULTS['details'])} passed | "
              f"{RESULTS['skipped']} skipped | {RESULTS['failed']} failed")
        print("=" * 60)
        return

    # 运行测试
    tests = [
        ("health", test_health),
        ("skills_list", test_skills_list),
        ("chat_search_transformer", test_chat_search_transformer),
        ("chat_python_sandbox", test_chat_python_sandbox),
        ("chat_multi_turn", test_chat_multi_turn),
        ("settings_get", test_settings_get),
        ("settings_post", test_settings_post),
        ("empty_message", test_empty_message),
        ("malformed_json", test_malformed_json),
    ]

    for name, fn in tests:
        _run(name, fn)

    # 停止 server
    _stop_server()
    _record("server_stop", "pass", "子进程已终止")

    # 输出结果
    total = RESULTS["passed"] + RESULTS["failed"] + RESULTS["skipped"]
    print("\n" + "=" * 60)
    print(f"Results: {RESULTS['passed']}/{total} passed | "
          f"{RESULTS['skipped']} skipped | {RESULTS['failed']} failed")
    print("=" * 60)

    if RESULTS["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
