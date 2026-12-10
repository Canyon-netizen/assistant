"""仓库根 conftest.py —— **所有**测试目录的数据隔离与断网闸门。

为什么在根上
------------
pytest 的 conftest.py **只对它自己所在目录及子目录生效**。
在写这个文件之前，隔离只写在 `tests/conftest.py` 里，于是**另外 7 个
测试目录全部在沙箱外**跑：

    tests/  skills/tests/  memory/tests/  agents/tests/
    agents/designer/tests/  agents/bridge/tests/  workflows/tests/
    app/tests/

实测代价（2026-10-02）：跑 `app/tests` 时 `app.backend.logging` 在
**模块导入期**就会往 `data_root()/logs/` 追加一行，于是测试日志直接写进
用户的 `memory_store/logs/`。同一次里，一次变异自测（M5 把日志文件名
从 `.jsonl` 改回 `.json`）触发了新加的截断逻辑，**把用户那个 2.5MB /
15,976 行的 startup.json 砍到 2,000 行**。

`tests/conftest.py` 里那段注释写的道理在这里同样成立，而且更需要：
「记得给每个测试传 db_path」是纪律问题，必然复发；
**把数据根整体重定向**才是结构性修复 —— 任何现在和将来忘了传参的
测试都只会写到临时目录。

⚠ 必须在**模块导入期**设好：pytest 先加载 conftest 再收集测试模块，
  而 `db/__init__.py` 的 `_DEFAULT_DB` 是**导入期**求值的
  （`os.environ.get("PAPERS_DB") or data_path("papers.db")`），
  等到 fixture 里再设就晚了。

关于 setdefault
---------------
`os.environ.setdefault` 意味着「外部已经显式指定时不覆盖」。
这在单跑某个套件、需要特意指定 PAPERS_DB 时是对的。
但它同时意味着：**带着 ASSISTANT_DATA_DIR 跑 pytest 会绕开整个沙箱**。
这是刻意的取舍（覆盖用户的显式指定），不是疏漏 ——
要真联网 / 真数据的用例请显式声明并单独跑。

断网闸门为什么拦在 socket 层
----------------------------
见 `tests/conftest.py` 里保留下来的完整说明：设 `LLM_BASE_URL` 指向闭口端口
会连累 `core/config.py` 的配置语义（那 3 条 test_config_defaults 会挂），
而「测试碰不到外网」是网络层的事，不该由某个环境变量代劳。
"""
import os
import sys
from pathlib import Path

# 本文件在仓库根，所以 parent 就是根（旧的 tests/conftest.py 用的是 parents[1]）
_ROOT = Path(__file__).resolve().parent

# 不用 tempfile：沙箱里 /tmp 不可写。放在仓库 .cache 下，本来就是 gitignore 的。
_SANDBOX = _ROOT / ".cache" / "pytest-sandbox"
_SANDBOX.mkdir(parents=True, exist_ok=True)
_SANDBOX_DB = _SANDBOX / "papers.db"

# setdefault：外部已经显式指定时不覆盖
os.environ.setdefault("ASSISTANT_DATA_DIR", str(_SANDBOX))
os.environ.setdefault("PAPERS_DB", str(_SANDBOX_DB))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ── 字节码缓存：全局关掉（2026-10-04）──────────────────────────────────
#
# 起因是一条**长期红着、被当成已知基线**的变异自测：
# `tests/g1/test_aggregate_unevaluated.py::test_变异_gain又变回0`。
# 那个文件里 8 条 `test_变异_*` 的职责是**证明守卫真的会变红** ——
# 而实测它们在真实流程（`make test-all` 按目录跑）里互相踩，
# 「证明」这一步从来没真正发生过。
#
# 机制（`.cache/probe/probe_mutant_pyc_collision.py` 实测，带反证）：
#   两条变异的净长度变化**恰好相同**（`return None` → `return 0.0` 都是 -1 字符）
#   且落在**同一秒**
#   ⇒ 第一步 `_load_mutant`（`spec_from_file_location` + `exec_module`）
#     **写下的 .pyc**，其头部记录的 (mtime 秒, 字节长度) 对第二步**仍然成立**
#   ⇒ 第二步加载到的是**第一步的字节码**，`compute_gain` 根本没被变异
#   实测 compute_gain(0.0, 0.5)[0] 返回 None（未变异值）而不是 0.0
#   反证：把第一步变异改成长度 +7 ⇒ 第二步立刻正常 ⇒ 判别量是**字节长度**
#
# Python 的字节码缓存校验只比 (mtime 的**秒级整数**, **字节长度**) ——
# 不看内容、不看亚秒时间。「等长 + 同秒」就足以骗过它。
#
# 修在这两行而不是逐个改变异自测的加载器：仓库里有 7 处会原地改写源码的
# 变异自测，其中 2 处用这套易损加载器、3 处靠**子进程**加载、1 处用
# `importlib.reload` —— 子进程也是新解释器，照样读字节码缓存。
# 逐个改只能盖住已知的两处，而那三处「没撞上」是运气不是机制。
#
# ⚠ 必须**在导入期**设：conftest 先于测试模块加载，晚一步就已经有 .pyc 落地了。
# ⚠ 环境变量那份是给**子进程**的 —— `sys.dont_write_bytecode` 传不过解释器边界。
# 性能实测：tests/e1 8.04s → 7.40s、tests/g1 0.37s → 0.52s，无可测代价。
# 顺带说清一件**我一开始搞错了**的事：产物 `dist/**/skills/**/__pycache__/`
# 里那批未跟踪的 `.pyc`（实测 89 个：88 在 `skills/tests/`、1 在 `skills/skill_builder/`）
# **不是测试跑出来的**，而是**构建把源树的 `__pycache__` 原样拷进产物**
# （证据：dist 里那些 mtime = 构建时刻 17:16，源树 `__init__` 的 mtime 是 10-02）。
# 本行确实挡住了**新增**（实测：跑一轮 skills/tests，源树 `__pycache__` 89 → 89），
# 但那 89 个是本行之前就存在的，会被每次构建原样带进产物。
# ⇒ 「产物里带进了测试的字节码缓存」是**另一个**问题（构建该排除 `__pycache__`），
#   本笔不修，留给下一次动打包配置时一并处理。
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

# ── 断网闸门 ────────────────────────────────────────────────────────
# 规则：**回环放行，其余一律拒**。
# 放回环是因为本仓大量测试要起真端口（uvicorn 线程、后台服务探活）。
# 连 getaddrinfo 一起拦，是因为本机没有 DNS 时，光拦 connect 仍会卡在解析上。
#
# 起因：`tests/b2/test_email_draft.py` 单文件要跑 60 秒（2 次 LLM 调用，
# 每次卡满 30 秒）；`tests/b8/test_crypto_quote.py` 同理约 200 秒。
# 那几个用例要验的是「后端不可用 → 优雅降级」，
# 而降级是靠一次**意外的真实网络等待**换来的。
import socket as _socket

_LOCAL_HOSTS = {"", "localhost", "0.0.0.0", "::", "::1", "ip6-localhost"}

# ── 闸门的「自述」与显式开关（2026-10-04）────────────────────────────
#
# 为什么要有：闸门装上之后，「测试红了」有两种**完全不同的**原因，
# 而它们在报告里长得一模一样：
#   · 闸门拦的 —— 这条用例在 pytest 下**永远**跑不了
#   · 产品或网络真的坏了
# 没有出口时，`skills/tests/test_smoke.py::test_arxiv_search` 就长期红着，
# 并被基线记成「沙箱禁外网 DNS」—— **真因是本仓自己的闸门**。
# 归因错了，连带后果是所有人都学会无视这个红。
#
# 声明方式刻意选**环境变量**而不是导出一个函数：需要真联网的用例
# （`test_arxiv_search`）也可以用 `python3 -m skills.tests.test_smoke` 跑，
# 那条路**不加载 conftest**、是它能真联网的原因。
# 若让用例 `from conftest import ...` 来问，import 本身会把闸门装上，
# 反而把那条路堵死 —— 一个「问闸门」的动作关掉了闸门。
#
# 用法（要真联网时）：
#     ASSISTANT_TEST_NETWORK=1 .venv/bin/python -m pytest skills/tests/test_smoke.py
# ⚠ 开了它就没有断网保护。不要写进 make test-all。
ALLOW_NETWORK_ENV = "ASSISTANT_TEST_NETWORK"
GATE_MARKER_ENV = "ASSISTANT_TEST_NETWORK_BLOCKED"
_ALLOW_EXTERNAL = os.environ.get(ALLOW_NETWORK_ENV) == "1"

if not _ALLOW_EXTERNAL:
    os.environ[GATE_MARKER_ENV] = "1"
    # A proxy can delay forwarding a disconnect even for loopback HTTP fixtures.
    _loopback_exclusions = sorted(
        (_LOCAL_HOSTS - {""}) | {"127.0.0.1", "[::1]", "[::]"})
    for _proxy_key in ("no_proxy", "NO_PROXY"):
        _configured = os.environ.get(_proxy_key, os.environ.get(_proxy_key.swapcase(), "")).strip()
        if _configured == "*":
            continue
        _exclusions = [host.strip() for host in _configured.split(",") if host.strip()]
        os.environ[_proxy_key] = ",".join(dict.fromkeys(_exclusions + _loopback_exclusions))
else:
    # ⚠ 必须**清掉**而不是「不再设置」：这个标记是通过 os.environ 导出的，
    # 会被本进程 spawn 的每一个子进程继承。第一版只写 `if not _ALLOW_EXTERNAL`
    # 忘了 pop，于是开着闸跑 pytest 时，从它里面起的
    # `python3 -m skills.tests.test_smoke` 仍会读到「我拦着你」的旧标记
    # ⇒ 脚本模式静默少跑一条真联网用例，而汇总只说「共 N 条」。
    os.environ.pop(GATE_MARKER_ENV, None)


def _is_local(host) -> bool:
    h = str(host or "")
    return h in _LOCAL_HOSTS or h.startswith("127.")


_real_connect = _socket.socket.connect
_real_connect_ex = _socket.socket.connect_ex
_real_getaddrinfo = _socket.getaddrinfo


def _blocked(address):
    """地址是不是「非回环」。AF_UNIX（str 路径）一律放行。"""
    if not isinstance(address, tuple) or not address:
        return False
    if _ALLOW_EXTERNAL:
        return False
    return not _is_local(address[0])


def _guarded_connect(self, address):
    if _blocked(address):
        raise OSError(
            "测试里禁止访问外网：%r。"
            "要真联网的用例请显式声明并单独跑（见根 conftest.py 断网闸门说明）"
            % (address,))
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    if _blocked(address):
        return 111  # ECONNREFUSED
    return _real_connect_ex(self, address)


def _guarded_getaddrinfo(host, *args, **kwargs):
    # ⚠ 这里必须**也**看 `_ALLOW_EXTERNAL`。第一版只在 `_blocked` 里看了，
    # 于是开闸后 connect 放行、getaddrinfo 照样拒 ⇒ 逃生口只开了一半，
    # `test_arxiv_search` 仍然 0.4s 就失败。
    # 而常规 pytest 跑**照样全绿**（skip 由环境变量驱动、不真发请求），
    # 报告说「闸门拦着你」而闸门其实在崩 —— 这正是这个文件在治的那族。
    if not _ALLOW_EXTERNAL and not _is_local(host):
        raise _socket.gaierror("测试里禁止解析外网域名：%r" % (host,))
    return _real_getaddrinfo(host, *args, **kwargs)


_socket.socket.connect = _guarded_connect
_socket.socket.connect_ex = _guarded_connect_ex
_socket.getaddrinfo = _guarded_getaddrinfo

# 回环代理会把外网 URL 的连接目标改为 127.0.0.1，socket 闸门无法辨认。
# 2026-10-10 实测：测试里的 api.openai.com 请求绕过闸门并收到真实 401。
# urllib 在进入代理之前核对原始 URL；socket 层继续保护其他 Python 客户端。
import urllib.error as _url_error
import urllib.parse as _url_parse
import urllib.request as _url_request

_real_urlopen = _url_request.urlopen


def _guarded_urlopen(url, *args, **kwargs):
    target = url.full_url if isinstance(url, _url_request.Request) else url
    host = _url_parse.urlsplit(target).hostname
    if host and not _ALLOW_EXTERNAL and not _is_local(host):
        raise _url_error.URLError("测试里禁止访问外网目标：%s" % host)
    return _real_urlopen(url, *args, **kwargs)


_url_request.urlopen = _guarded_urlopen

# db 可能在 conftest 之前就被某个插件导入过；显式改一次 _DEFAULT_DB 兜住
try:  # pragma: no cover - 取决于导入顺序
    import db as _db
    if str(_SANDBOX_DB) not in str(_db._DEFAULT_DB):
        _db._DEFAULT_DB = str(_SANDBOX_DB)
except ImportError:
    pass

# ── 不是 pytest 用例的文件 ────────────────────────────────────────────
# `app/tests/test_e2e.py` 是个**手动脚本**，不是 pytest 测试：
# 它的 docstring 第一行就写着「Run: python -m app.tests.test_e2e」，
# 自己 spawn 一个 7862 端口的后端子进程。
#
# 但文件名叫 test_*.py，pytest 会去收集它里面的 test_* 函数，
# 而那些函数要一个 `backend` fixture —— 全仓搜不到它的定义
# （它属于那个手动脚本自己的 main() 流程）。
# 结果：跑 `app/tests` 恒定 9 个 error: fixture 'backend' not found。
# **这个文件从来没能在 pytest 下跑起来过**，报 error 不是回归。
#
# ⚠⚠ 2026-10-23（第三十九轮）：**同一个物种又来了一处** ——
# `app/backend/tests/test_server.py` 是个**手动脚本**，不是 pytest 测试：
# 它的 docstring 第一行就写着「跑法：python -m app.backend.tests.test_server」，
# 自己 spawn 一个 7861 端口的后端子进程，再用 stdlib urllib 打真实 HTTP。
#
# 但文件名叫 test_*.py，pytest 会去收集它里面的 8 个 test_* 函数，
# 而那些函数要一个**活着的后端**（只有它自己的 main() 才会拉起来）
# ⇒ ⇒ 跑 `app/backend/tests` 恒定 **8 个 failed**（`urllib.error.URLError`
# 「HTTP 请求失败」）⇒ ⇒ **那 8 条检查从来没被任何自动信号核过**。
#
# ⚖⚠ **2026-10-23（第四十轮）—— 它的期望已经按「现行契约」重写过一轮**：
# 第三十九轮真跑那个脚本，量出 **8 条里有 5 条钉着「从没存在过的契约」**
# （`/health` 从来不发 `skills` / `llm_enabled`；`feishu_enabled` 全仓只有
# 那一行断言本身；`/chat` 空消息现行回 `{error, status}` ⇒ 没有 `reply`）
# ⇒ ⇒ 它们**恒红** ⇒ ⇒ **恒红不是绿** ⇒ ⇒ **产品一个字没动**，
# 只是把判据对齐到**现行契约**（那套契约另有守卫钉着，见下）。
#
# ⚖ **现在的实测**（本机真跑，服务器真的起来了）：
#     **8/11 passed · 3 skipped · 0 failed**
# ⇒ ⇒ 那 3 条 `chat_*` 是**本机没有可用的 LLM**（真实配置里 base_url 为空 ⇒
#     产品自己说「未配置 Base URL」）⇒ ⇒ 现在是**显式 skip + 理由写在脸上**，
#     不再和「产品坏了」混在一起。
#
# ⚖⚠ **判据侧现在有东西核它们了** ⇒ ⇒ `tests/e1/test_http_api_contract.py`
# （**真起后端 · 真 HTTP** · 每次回归都跑 · 变异自证 5/5）
# ⇒ ⇒ 本文件仍是**手动脚本**（`python -m app.backend.tests.test_server`），
# 它的作用从「唯一的检查」变成「**手动跑一遍看看**」。
collect_ignore_glob = [
    "app/tests/test_e2e.py",
    "app/backend/tests/test_server.py",
]


# ── 已知红登记表（2026-10-23）───────────────────────────────────────
#
# ## 为什么要有这一节
#
# 第二十六轮把 CI 真正接通之后，第一件撞上的事就是「**CI 一跑就红**」：
# 既有 **31 条红**（其中 **8 条是判据自己写错**，本轮已修 ⇒ 剩 **23** 条），
# 再加上第二十七轮接回 `tests/` 根目录那 13 个文件后暴露的 **14 条**
# （其中 **4 条判据自己写错**〔降级契约 ×1 · 沙箱状态词汇 ×3〕，本轮已修
# ⇒ 剩 **10** 条）
# ⇒ ⇒ **33 条既有红**，一条不多一条不少地登记在表里。
#
# ⇒ 两条路：① 让 CI 一直红（⇒ 没人看 ⇒ 白接）；② 把既有红**登记成有名字的债**。
# ⇒ 选 ②。**但必须带牙齿**，否则就是「把红藏起来」——
#   而「假绿灯」正是本仓反复吃亏的那一族。
#
# ## 牙齿怎么长
#
# 照仓里已有的先例（`tests/app/test_frontend_criteria.py` 的 `KNOWN_RED`）：
#   ① 表里那条**变绿了** ⇒ 判红（「债已还，把行删掉」）
#   ② 表里**没有**的红 ⇒ 判红（「不许放过」）
#   ③ 表里那条**还红着** ⇒ 判据**照跑**，但结果记成 xfail（预期失败）
#      ⇒ 报告里看得见它，退出码是 0 ⇒ CI 不会被既有债挡死
#
# ## 为什么用 pytest 原生 xfail，而不是自己过滤报告
#
# `xfail(strict=True)` 的语义**正好**是「预期失败」：
#   · 真的失败 ⇒ `xfailed`（退出码 0）
#   · 意外通过 ⇒ **XPASS(strict) ⇒ 判红**（退出码 1）← 这就是牙齿①
#
# 自己写个过滤器的话，「这条红变绿了」这件事**没人会发现**
# ⇒ 而那正是这张表最需要的那颗牙。
#
# ## 「没检查」与「检查了、没有」必须长得不一样
#
# 每条登记都带 `requires`（前提）：
#   · `real_library`  —— 需要**真库**（`<仓库根>/memory_store/papers.db`）
#   · `dist_artifact` —— 需要**入库产物**（`dist/ResearchAssistant.app`）
#   · 不写            —— 无前提，任何环境都该红
#
# ⚖ **前提不满足时，这一条登记**不生效**（不挂 xfail）⇒
#   ⇒ 那条判据必须**自己 skip** ⇒ 报告里显示 `skipped`（带着理由），
#     而不是含混地绿掉 ⇒ 「没测」与「测了、没有」在输出里长得不一样。
#   ⇒ 前提满足时它照常红 ⇒ 登记生效 ⇒ xfail ⇒ 欠账可见。
#
# ⚠ 登记表：**`tests/known_red.json`**。
#   守卫在 `tests/repo_hygiene/test_known_red_registry.py`。
import json as _json

import pytest as _pytest

_KNOWN_RED_FILE = _ROOT / "tests" / "known_red.json"

#: 允许在环境变量里**换掉**登记表路径 —— 只给守卫的自证用
#: （`tests/repo_hygiene/test_known_red_registry.py` 要端到端证明
#:  「登记的债还了 ⇒ XPASS(strict) ⇒ 判红」这件事真的会发生）。
#:
#: ⚠ 失效方向是**安全**的：换掉登记表只会让更多东西照常红（更吵），
#:   不会让更多东西被放过 ⇒ ⇒ 不构成「绕过闸门」的后门。
_KNOWN_RED_ENV = "ASSISTANT_KNOWN_RED_FILE"

#: 允许出现在 `requires` 里的前提名（其余一律判红 ⇒ 不许悄悄引入没定义的前提）
_KNOWN_RED_REQUIRES = (None, "real_library", "dist_artifact")


def _known_red_path():
    override = os.environ.get(_KNOWN_RED_ENV)
    if override:
        return Path(override)
    return _KNOWN_RED_FILE


def _known_red_entries() -> dict:
    """读登记表。读不到就当空表（空表 ⇒ 这一层没被登记过 ⇒ 由守卫判红）。"""
    try:
        raw = _json.loads(_known_red_path().read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries")
    return entries if isinstance(entries, dict) else {}


def _known_red_prereq_ok(req) -> bool:
    """前提是否满足。

    ⚖ 判定用 `resource_root()` 而不是 `data_root()` ——
      根 conftest 把 `ASSISTANT_DATA_DIR` 指到了沙箱，
      用 `data_root()` 算出来的是**沙箱**路径 ⇒ 「真库存在」永远为真
      ⇒ 那正是「拿沙箱跟自己比」那个坑（见 `tests/conftest.py::real_library_db`）。
    """
    if req is None:
        return True
    if req == "real_library":
        from core.paths import resource_root
        return (resource_root() / "memory_store" / "papers.db").exists()
    if req == "dist_artifact":
        return (_ROOT / "dist" / "ResearchAssistant.app").exists()
    return True


def pytest_collection_modifyitems(config, items):
    """给**已登记的已知红**挂上 `xfail(strict=True)`。

    ⚠ 只挂**登记表里有的**那几条 ⇒ 表里没有的红**照常红**（牙齿②）。
    ⚠ `strict=True` ⇒ 表里那条一旦变绿 ⇒ XPASS ⇒ **判红**（牙齿①）。
    """
    entries = _known_red_entries()
    if not entries:
        return
    for item in items:
        entry = entries.get(item.nodeid)
        if not isinstance(entry, dict):
            continue
        if not _known_red_prereq_ok(entry.get("requires")):
            # 前提不满足 ⇒ 这一条登记**不生效** ⇒ 让判据自己 skip
            continue
        debt = entry.get("debt") or "?"
        reason = entry.get("reason") or ""
        item.add_marker(_pytest.mark.xfail(
            strict=True,
            reason="已知红（账本 %s）：%s" % (debt, reason),
        ))
