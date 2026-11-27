"""HTTP 契约守卫：**真起后端 · 真 HTTP** —— 每次回归都跑。

## 这份文件从哪来（债 D61）

`app/backend/tests/test_server.py` 是**手动脚本**（docstring 第一行就写着
「跑法：python -m app.backend.tests.test_server」），自己 spawn 一个 7861 端口的
后端子进程，再用 stdlib urllib 打真实 HTTP。

但它**文件名叫 `test_*.py`** ⇒ pytest 会收它那 **8 个** `test_*` 函数
⇒ 而那些函数要一个**活着的后端**（只有它自己的 `main()` 才会拉起来）
⇒ ⇒ 跑 `app/backend/tests` **恒定 8 个 failed** ⇒ ⇒ **那 8 条检查从来没被任何
自动信号核过**。

## 第三十九轮实测：那 8 条里有 5 条钉着「从没存在过的契约」

第三十九轮真跑了那个手动脚本（服务器真的起来了）⇒ **3/10 passed · 7 failed**。
逐条查清后，失败的 7 条分三类：

| 那条检查 | 它的期望 | 现行真相（第四十轮实测） | 判决 |
|---|---|---|---|
| `health` | `/health` 里有 ≥8 个 skill | `/health` 的键**只有** `degradation` · `modules` · `status` · `uptime_s` · `version` ⇒ **从来没有 `skills`**；而 `/api/skills/list` 有 **118** 个，那 8 个名字**一个不缺** | **判据指错端点** |
| `settings_get` | settings 里有 `feishu_enabled` | 全仓搜 `feishu_enabled` ⇒ **只有那一行断言本身** ⇒ 它**从没存在过**；另两个键（`llm_base_url` / `ollama_model`）**都在** | **判据钉着已删的设置项** |
| `settings_post` | 改完设置后 `/health` 的 `llm_enabled` 为 True | 改设置**确实生效**（回读一致）✔；但 `/health` **没有 `llm_enabled`** ⇒ LLM 状态在**另一个端点** `/api/llm/status` | **前半对、后半指错端点** |
| `empty_message` | `/chat` 空消息要回 `reply` | 现行返回 `{"error": "message 不能为空", "status": …}` ⇒ **没有 `reply`** | **判据钉着旧形状** |
| `chat_*` × 3 | 让模型回答 | 本机没有 LLM（ollama 未装） | **环境**（不是缺陷） |
| `malformed_json` | 损坏 JSON 要 4xx | **422** ✔ | 好的 |

⇒ ⇒ **判决：8 条里没有一条是产品缺陷** —— 产品**早就**把 skills 发布在
`/api/skills/list`（前端 `papers.js` 正是这么读的），把 LLM 状态发布在
`/api/llm/status`（前端 `app.js` / `chat.js` 正是这么读的）。
⇒ ⇒ **恒红不是绿**：那 5 条钉着旧契约的判据，就算全绿也什么都没证明。

## 这份文件怎么钉

⚖ **按「现行契约」重写**，不放松成「什么都算过」：

* 每个断言都对应**前端或手动脚本真正在用的那个字段**
  （`/health`：`status` · `uptime_s` · `version` · `modules`；
  `/api/health`：`checks` · `summary.errors` · `summary.warnings`；
  `/api/skills/list`：`skills` · `count`）
* 「至少 8 个 skill，且含那 8 个名字」这个**原意图原样保留**
  ⇒ 只是**搬到它本该在的端点**上
* ⚠ **能钉的钉死，钉不死的说清**：空消息那条只要求「回得出一句话」
  （`reply` 或 `error` 有一个且非空）⇒ ⇒ 形状可以演进，但**不许一声不吭**

## 三条纪律

① **真起后端**，不是 TestClient —— 要验的是**真实 HTTP 那条路**
   （路由有没有真的注册 · JSON 能不能真序列化 · 4xx 是不是真 4xx）。
② **数据根继承沙箱**（根 `conftest.py` 已把 `ASSISTANT_DATA_DIR` 指到
   `.cache/pytest-sandbox`）⇒ ⇒ 改设置写的是沙箱里的配置 ⇒ ⇒ **不碰用户机器上的真配置**
   ⇒ 本文件另有一条判据**自证**这一点（不许靠信任）。
③ **依赖 LLM 的那几条显式 skip，并把原因写在脸上**
   ⇒ ⛔ 不许静默跳过（仓里那条「找不到 node 一律判红」的纪律）
   ⇒ ⚖ 根 `conftest.py` 的断网闸门**只放行回环** ⇒ ⇒ 外网 LLM 在 pytest 里
   **本来就连不上** ⇒ ⇒ 这不是缺陷，是**前提不满足**，报告里必须看得见。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

_ROOT = Path(__file__).resolve().parents[2]

#: 后端起来要多久（实测本机 **0.5 s**；给 60 s 是为了慢机器 / CI 冷启动）
STARTUP_TIMEOUT = 60.0

#: 脚本原来要求「至少 8 个 skill」⇒ ⇒ **原样保留这个数**
MIN_SKILLS = 8

#: 脚本原来点名要的那 8 个 ⇒ ⇒ **原样保留这 8 个名字**
EXPECTED_SKILLS = {
    "arxiv_search", "pdf_parser", "python_sandbox", "latex_compile",
    "semantic_scholar", "paper_summarizer", "citation_check", "hf_hub_search",
}


# ────────────────────────── 起后端 ──────────────────────────

def _free_port() -> int:
    """借操作系统一个空闲端口（**不写死** 7861 —— 那个可能被别的进程占着）。"""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _http(base: str, path: str, method: str = "GET",
           data: Optional[Dict[str, Any]] = None,
           raw: Optional[bytes] = None, timeout: int = 30) -> Tuple[int, Any]:
    """真 HTTP（stdlib urllib）⇒ ⇒ 返回 `(状态码, 解析后的体)`。

    ⚠ 用 `urllib` 而不是 `requests` ⇒ 不给判据**新增依赖**。
    """
    body = raw if raw is not None else (
        json.dumps(data).encode("utf-8") if data is not None else None)
    req = urllib.request.Request(base + path, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8")
            try:
                return resp.status, (json.loads(text) if text else {})
            except json.JSONDecodeError:
                return resp.status, {"_non_json": text[:200]}
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8")
        try:
            return e.code, json.loads(text)
        except json.JSONDecodeError:
            return e.code, {"_non_json": text[:200]}


@pytest.fixture(scope="module")
def live_backend() -> str:
    """真起一个后端，返回它的 base URL。

    ⚠⚠ **起不来 ⇒ 判红，不许 skip** —— 「服务起不来」是**真问题**，
    把它记成 skip 就等于把回归里最该看见的那类故障藏起来。
    """
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APP_PORT"] = str(port)
    env["PYTHONPATH"] = str(_ROOT)
    # ⚠ **继承** ASSISTANT_DATA_DIR / PAPERS_DB —— 根 conftest 已把它们指到沙箱
    #    ⇒ ⇒ 这个后端读写的都是沙箱，不会碰用户的真库与真配置
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.backend.server"],
        cwd=str(_ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + STARTUP_TIMEOUT
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read(4000).decode("utf-8", "replace") if proc.stdout else ""
            pytest.fail("后端子进程**自己退了**（退出码 %s）：\n%s"
                        % (proc.returncode, out[-2000:]))
        try:
            status, body = _http(base, "/health", timeout=5)
            if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
                break
        except Exception:  # noqa: BLE001 - 还没起来是常态
            pass
        time.sleep(0.25)
    else:
        proc.terminate()
        pytest.fail("后端在 %.0f s 内没就绪（/health 不给 status=ok）" % STARTUP_TIMEOUT)
    try:
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()


# ────────────────────────── 判据 ──────────────────────────

def test_health_说得出服务活着(live_backend):
    """`/health`：**前端真在用的那几个字段**。

    ⚖ 前端用法（实测）：`splash.html` / `error.js` 只看 `resp.ok`；
    `chat.js` 读 `uptime_s`；`app.js` 整个读走。
    ⇒ ⇒ 这里钉住前端**已经依赖**的那几个，不钉「不许多出别的键」
    （那是**形状会变的**那类，钉死只会逼出假红）。
    """
    status, body = _http(live_backend, "/health")
    assert status == 200, f"/health 应给 200，实际 {status}"
    assert isinstance(body, dict), f"/health 应回 JSON 对象，实际 {type(body)}"
    assert body.get("status") == "ok", f"status 应为 ok，实际 {body.get('status')!r}"
    assert isinstance(body.get("uptime_s"), int), \
        f"uptime_s 应是整数秒，实际 {body.get('uptime_s')!r}"
    assert isinstance(body.get("version"), str) and body["version"], \
        f"version 应是非空字符串，实际 {body.get('version')!r}"
    modules = body.get("modules")
    assert isinstance(modules, list), f"modules 应是列表，实际 {type(modules)}"
    # ⚖ 回归：modules 不该有重复（脚本里那条断言**至今成立**，所以原样保留）
    assert len(modules) == len(set(modules)), \
        f"modules 不应有重复，实际 {modules}"


def test_api_health_给检查项与汇总(live_backend):
    """`/api/health`：`checks` + `summary.errors` / `summary.warnings`。

    ⚖ 前端 `health.js` 就是读这三个（拿不到 summary 时才自己数 checks）⇒ ⇒
    前端**已经依赖** ⇒ ⇒ 钉住。
    """
    status, body = _http(live_backend, "/api/health")
    assert status == 200, f"/api/health 应给 200，实际 {status}"
    assert isinstance(body.get("checks"), list), \
        f"checks 应是列表，实际 {type(body.get('checks'))}"
    summary = body.get("summary")
    assert isinstance(summary, dict), f"summary 应是对象，实际 {type(summary)}"
    for key in ("errors", "warnings"):
        assert isinstance(summary.get(key), int), \
            f"summary.{key} 应是整数，实际 {summary.get(key)!r}"


def test_技能清单至少_8_个_且含那_8_个名字(live_backend):
    """⚖⚠ **脚本原来那条判据的意图，原样保留** —— 只搬到了它本该在的端点。

    ⇒ 脚本原来打 `/health` 的 `skills` 键 ⇒ 那个键**从来没存在过**
    ⇒ ⇒ 恒红 ⇒ ⇒ 恒红不是绿
    ⇒ ⇒ 而 skills 的**真发布点**是 `/api/skills/list`（前端 `papers.js` 就读它）
    ⇒ ⇒ 实测本机 **118** 个 ⇒ ⇒ 「至少 8 个」绰绰有余
    """
    status, body = _http(live_backend, "/api/skills/list")
    assert status == 200, f"/api/skills/list 应给 200，实际 {status}"
    skills = body.get("skills")
    assert isinstance(skills, list), \
        f"skills 应是列表，实际 {type(skills)}"
    names = {s.get("name") for s in skills if isinstance(s, dict)}
    assert len(skills) >= MIN_SKILLS, \
        f"应至少 {MIN_SKILLS} 个 skill，实际 {len(skills)}"
    missing = EXPECTED_SKILLS - names
    assert not missing, f"缺少 skill: {sorted(missing)}"
    # ⚖ count 字段要和实际条数一致 —— 它是前端显示的那个数
    assert body.get("count") == len(skills), \
        f"count={body.get('count')} 与实际条数 {len(skills)} 不一致"


def test_技能详情端点(live_backend):
    """`/api/skills/info/{name}`：点开一个技能要读得出它的说明。"""
    status, body = _http(live_backend, "/api/skills/info/arxiv_search")
    assert status == 200, f"应给 200，实际 {status}"
    assert isinstance(body, dict), f"应回 JSON 对象，实际 {type(body)}"
    assert body.get("description"), "技能详情应有非空的 description"


def test_读设置_给得出那几个键(live_backend):
    """`/settings`：读回来的是 `{"settings": {...}}` ⇒ 那几个键在里面。

    ⚖ **不钉 `feishu_enabled`** —— 它**从没存在过**（全仓只有那一行断言）
    ⇒ ⇒ 钉它等于把一条不存在的东西写进契约。
    """
    status, body = _http(live_backend, "/settings")
    assert status == 200, f"/settings 应给 200，实际 {status}"
    settings = body.get("settings")
    assert isinstance(settings, dict), \
        f"应回 {{\"settings\": {{…}}}}，实际顶层键 {sorted(body) if isinstance(body, dict) else body}"
    for key in ("llm_base_url", "ollama_model"):
        assert key in settings, f"settings 里应有 {key}"


def test_改设置能读回(live_backend):
    """`POST /settings` ⇒ 改完**读得回**同一个值。

    ⚖ 这是**真契约**（实测成立）⇒ ⇒ 原样保留。
    ⚠ 写的是**沙箱**里的配置（根 conftest 的 `ASSISTANT_DATA_DIR`）⇒ 不碰用户机器。
    """
    new_url = "http://127.0.0.1:11434"
    status, body = _http(live_backend, "/settings", method="POST",
                          data={"llm_base_url": new_url})
    assert status == 200, f"POST /settings 应给 200，实际 {status}"
    got = (body.get("settings") or {}).get("llm_base_url")
    assert got == new_url, f"回包里 llm_base_url 应是 {new_url}，实际 {got!r}"
    # 再 GET 一次 ⇒ 真的落盘了（不是只回声）
    _, body2 = _http(live_backend, "/settings")
    got2 = (body2.get("settings") or {}).get("llm_base_url")
    assert got2 == new_url, f"再读一次应是 {new_url}，实际 {got2!r}"


def test_空消息不崩_且说得出为什么(live_backend):
    """`/chat` 空消息：要回得出一句话。

    ⚖ 现行返回 `{"error": "message 不能为空", "status": …}`（**没有 `reply`**）
    ⇒ ⇒ 脚本原来那条「应有 reply 字段」**钉着旧形状** ⇒ ⇒ 恒红
    ⇒ ⇒ 这里只要求「回得出话」⇒ 形状可以演进，但**不许一声不吭**。
    """
    status, body = _http(live_backend, "/chat", method="POST",
                          data={"message": ""})
    assert status == 200, f"空消息不应崩（要 200），实际 {status}"
    assert isinstance(body, dict), f"应回 JSON 对象，实际 {type(body)}"
    said = body.get("reply") or body.get("error")
    assert said, f"回包里应有非空的 reply 或 error，实际 {body}"


def test_损坏JSON是_4xx(live_backend):
    """损坏的 JSON 要 4xx（不是 500）。⚖ 实测是 **422** ⇒ 原样保留。"""
    status, _ = _http(live_backend, "/chat", method="POST",
                       raw=b"not valid json")
    assert status in (400, 422), f"损坏 JSON 应回 4xx，实际 {status}"


def test_这个后端_写的是沙箱不是真配置(live_backend):
    """⚖⚠ **自证隔离**：不许靠「信任 conftest」。

    ⇒ 数据根必须指向 `.cache/pytest-sandbox` ⇒ ⇒ 上面那条改设置的判据
    ⇒ ⇒ 写的是沙箱里的配置 ⇒ ⇒ **用户机器上的真配置没被动过**。
    """
    data_dir = os.environ.get("ASSISTANT_DATA_DIR", "")
    assert data_dir, "ASSISTANT_DATA_DIR 必须在位（根 conftest 设的沙箱）"
    assert Path(data_dir).resolve() != (_ROOT / "memory_store").resolve(), \
        f"数据根不许指向真库目录，实际 {data_dir}"


# ────────────────────────── 依赖 LLM 的那几条 ──────────────────────────

def _llm_usable(base: str) -> Tuple[bool, str]:
    """产品自己说「模型能不能用」⇒ ⇒ 返回 `(能不能, 不能的理由)`。

    ⚖⚠⚠ **为什么不信「端口通不通」**（2026-10-23 实测踩出来的）：
      在**隔离工作树**里跑时，默认配置指向 `localhost:11434` ⇒ ⇒ **那个端口是通的**
      ⇒ ⇒ 于是这 3 条**真的跑了** ⇒ ⇒ 而产品回的是「**本次未生成回答。问题和检索资料
      已保存，请检查当前模型后手动重试。**」⇒ ⇒ ⇒ **端口通 ≠ 模型能用**
      ⇒ ⇒ ⇒ ⇒ **只有产品自己的探测结论算数**
      ⇒ ⇒ ⇒ 否则这就是一条**假红**（CI 上必然红 ⇒ ⇒ 而它测的不是产品，是环境）。

    ⚖ **口径**：读 `/api/llm/status` 的 `runtime`（产品的 `llm_status()` 三态）：
      · `reachable is True`  ⇒ ⇒ 模型**确认可用** ⇒ ⇒ 这 3 条**真跑**
      · `reachable is False` ⇒ ⇒ **连不上** ⇒ ⇒ skip（理由用产品自己那句）
      · `reachable is None`  ⇒ ⇒ **未探测 / 尚未验证** ⇒ ⇒ skip（同上）
    ⇒ ⇒ ⚖ 三种都**带着理由**跳过 ⇒ ⇒ 「没检查」与「检查了、没有」长得不一样。
    """
    _, body = _http(base, "/api/llm/status")
    runtime = body.get("runtime") or {}
    reachable = runtime.get("reachable")
    if reachable is True:
        return True, ""
    reason = (runtime.get("reason") or "").strip() or "产品没给出理由"
    return False, ("产品的 LLM 探测结论不是「可用」（status=%r · reachable=%r）⇒ %s"
                   % (runtime.get("status"), reachable, reason))


@pytest.fixture(scope="module")
def llm_or_skip(live_backend):
    """产品说模型可用就真跑，否则**带着理由**跳过。"""
    ok, why = _llm_usable(live_backend)
    if not ok:
        pytest.skip("本机没有可用的 LLM ⇒ %s" % why)
    return live_backend


def test_聊天能答得出搜索类问题(llm_or_skip):
    """脚本原来那条：问「搜索 transformer 论文」，回话里要有结果或 skill 信息。

    ⚖ **原意图原样保留** —— 只在**有 LLM** 时才跑 ⇒ ⇒ 没 LLM 时报告里
    显示 skipped + 理由（而不是悄悄变绿）。
    """
    status, body = _http(llm_or_skip, "/chat", method="POST",
                         data={"message": "搜索 transformer 论文"}, timeout=180)
    assert status == 200, f"应给 200，实际 {status}"
    reply = body.get("reply") or ""
    assert reply.strip(), f"应有非空的 reply，实际 {body}"
    assert ("找到" in reply or "搜索" in reply or "arxiv" in reply.lower()), \
        f"reply 应含结果或 skill 信息，实际: {reply[:200]}"


def test_聊天能跑_沙箱里的代码(llm_or_skip):
    """脚本原来那条：问「跑 print(1+2)」，回话里要有 4。

    ⚖ **原意图原样保留**（同上：只在有 LLM 时跑）。
    """
    status, body = _http(llm_or_skip, "/chat", method="POST",
                         data={"message": "跑 print(1+2)"}, timeout=180)
    assert status == 200, f"应给 200，实际 {status}"
    reply = body.get("reply") or ""
    assert "4" in reply, f"reply 应包含 4，实际: {reply[:200]}"


def test_多轮对话第二轮也要答得出来(llm_or_skip):
    """脚本原来那条：两轮都要答得出来。

    ⚖ **原意图原样保留**（同上：只在有 LLM 时跑）。
    """
    _, r1 = _http(llm_or_skip, "/chat", method="POST",
                  data={"message": "你好", "history": []}, timeout=180)
    reply1 = r1.get("reply") or ""
    assert reply1, "第一轮 reply 不应为空"
    _, r2 = _http(llm_or_skip, "/chat", method="POST",
                  data={"message": "再跑一下 print(3+5)",
                        "history": [{"role": "user", "content": "你好"},
                                    {"role": "assistant", "content": reply1}]},
                  timeout=180)
    reply2 = r2.get("reply") or ""
    assert "8" in reply2, f"第二轮 reply 应包含 8，实际: {reply2[:200]}"
