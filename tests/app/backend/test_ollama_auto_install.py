"""「自己能装 ollama」这条链路 —— 在 2026-10-06 之前**一条判据都没有**。

## 缺口是怎么被发现的

用户问「为啥这软件没法自己装 ollama」。查下来的答案是：
`app/installer/ollama.py` 从建库（`b47666c`）到当天，**一个安装动作都没做过** ——
只有 `check_status()` 检测和 `_install_hint()` 一段文字。文件名叫 `installer`、
目录叫 `installer/`、docstring 第一行写着「自动检测 / **安装**」，
而第 16 行又写着「不自动跑 brew install，只做引导让用户自己装」——
**同一份文件里自相矛盾的两句**，代码服从后一句。

`tests/` 里对此的覆盖是零：
`test_ollama_bootstrap.py` 守的是 ready/skip/need 三态文案，
`test_ollama_app_discovery.py` 守的是「别把人指到 brew 上」——
**没有一条断言「能装」**，因为这件事压根不存在。
（本项目通则：全 PASS 的判据等于没有判据；而这里连判据的缺席都是合理的，
因为它守的是一个不存在的功能。）

## 这份判据守什么

补上 `install_ollama()`（官方 zip → 解压 → 放进 /Applications，免 sudo）
之后，最要紧的一条是**假绿灯防线**：

> 成功只能由**重新探测**得出，不能由「解压没报错 / move 没报错」得出。

同一个项目反复栽在这族上：扫描版 PDF 报「✅ 索引完成」而库里 0 块；
「＋ 新建」写着「已就绪」实际是 26 个 `Auto-generated placeholder`。
所以本文件里有**一条专门用「把验证步骤删掉」做变异**的判据：
它必须在那个变异下变红，否则说明「成功」这件事是由别的东西决定的。

## 怎么做到不往真机器上写东西

`install_ollama(apps_dir=…, work_dir=…, url=…)` 三个注入口就是给判据用的。
生产调用全部走默认值（`/Applications`）。下载用 `monkeypatch` 换掉
`urlopen` —— 判据绝不能真的下几百 MB。
"""
import io
import pathlib
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.installer import ollama as O


@pytest.fixture(autouse=True)
def isolated_machine_install(monkeypatch):
    """临时安装包判据不读取真机安装；已安装用例自行显式覆盖这个桩。

    本机装上 /Applications/Ollama.app 后，原先 14 条跳到 already_installed，
    没有执行各自要测的下载/损坏/取消路径。生产的跳过行为正确，缺口在隔离。
    """
    monkeypatch.setattr(O, "find_ollama_exe", lambda: None)


def test_fixture_can_model_absence_even_if_machine_has_ollama(monkeypatch):
    monkeypatch.setattr(O.shutil, "which", lambda *a, **kw: "/machine/ollama")
    assert O.find_ollama_exe() is None


# ── 造一个官方 zip 的替身 ──────────────────────────────────────


def make_zip(with_binary: bool, app_name: str = "Ollama.app",
             bin_mode: int = 0o100755, runs: bool = True) -> bytes:
    """在内存里造一个与官方 zip 同形的包，返回其字节。

    ⚠ `bin_mode` / `runs` 是给「假绿灯防线」用的旋钮：
      · `bin_mode=0o100644` + `runs=True` ⇒ 包里有能跑的东西，但**没有可执行位**
        （`extractall()` 会原样还原 0644）⇒ 装完 `--version` 必然
        PermissionError。实现必须因此判 **error**，而不是「文件在 ⇒ 装好了」。
      · `runs=False` ⇒ 有可执行位，但内容跑不起来 ⇒ 同样必须判 error。
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{app_name}/Contents/Info.plist", "<plist/>")
        z.writestr(f"{app_name}/Contents/MacOS/Ollama", "")
        if with_binary:
            body = ("#!/bin/sh\n"
                    "echo 'ollama version 0.99.0'\n" if runs else "这不是一个程序\n")
            zi = zipfile.ZipInfo(f"{app_name}/Contents/Resources/ollama")
            zi.external_attr = bin_mode << 16
            z.writestr(zi, body)
    return buf.getvalue()


class _FakeResp:
    """最小 urllib 响应替身。`total=None` ⇒ 不给 Content-Length。"""

    def __init__(self, data: bytes, total=None):
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(total)} if total is not None else {}

    def read(self, n):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture()
def serve(monkeypatch):
    """把下载换成一个可控的 zip。返回 setter。

    ⚠ `total` 默认是字符串 `"auto"` ⇒ 按**实际字节数**给 Content-Length。
      第一版这里写死 `total=1`，于是实现里那句「下载不完整：下了 460 字节，
      服务器说 1 字节」把六条判据全带红了 ——
      **是判据自己写错了，实现是对的。**这正是那段校验该干的事。
      要测「截断」必须显式传 `total=len(...)` 之外的那个数。
    """
    state = {"data": make_zip(True), "total": "auto", "calls": []}

    def _urlopen(req, timeout=None):
        state["calls"].append(getattr(req, "full_url", str(req)))
        t = len(state["data"]) if state["total"] == "auto" else state["total"]
        return _FakeResp(state["data"], t)

    monkeypatch.setattr(O.urllib.request, "urlopen", _urlopen)

    def setter(data=None, total="auto", macos=True):
        if data is not None:
            state["data"] = data
        state["total"] = total
        monkeypatch.setattr(O, "_platform", lambda: "macos" if macos else "linux")
        return state

    return setter


@pytest.fixture()
def sandbox(tmp_path):
    """一个假的 /Applications。返回 (apps_dir, work_dir)。"""
    apps = tmp_path / "Applications"
    work = tmp_path / "work"
    return apps, work


def run_install(apps, work, **kw):
    return O.install_ollama(apps_dir=apps, work_dir=work, **kw)


# ── 1. 正路：好包 → success，且二进制真的在目标位置 ──────────────


def test_good_package_installs_and_binary_lands(serve, sandbox):
    serve()
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "success", f"好包应装成功，实际 {r.status}：{r.error}"
    assert r.ok is True
    # ⚠ 不能只看 status：这个文件必须**真的**在那儿。
    #   判「装好了」只看返回值不看落盘，是这一族里最常见的自欺。
    assert (apps / "Ollama.app" / "Contents" / "Resources" / "ollama").exists(), \
        "说装好了，可目标位置没有那个二进制"


def test_success_requires_the_binary_to_actually_run(serve, sandbox):
    """⚠⚠⚠ 假绿灯防线（核心，本文件最要紧的一条）。

    包里有 `Ollama.app`、有 `Contents/Resources/ollama`、文件也确实搬到了
    `/Applications` —— **所有「存在性」判据都通过**，而它**跑不起来**
    （`runs=False`：内容不是一个程序）。

    这时候必须判 **error**。
    实现如果只查 `target.exists()`，这一条会红 —— 而那正说明它是个假绿灯：
    本项目反复栽的就是这一族（扫描版 PDF 报「✅ 索引完成」而库里 0 块；
    「＋ 新建」写着「已就绪」实际是 26 个 `Auto-generated placeholder`）。
    """
    serve(data=make_zip(True, runs=False))
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "error", \
        f"二进制跑不起来却判 {r.status} —— 文件在 ≠ 装好了（假绿灯）"
    assert "跑不起来" in r.error, f"要说清是哪一道：{r.error}"
    # 文件确实搬进去了 ⇒ 错误文案必须承认这一点，
    # 而不是说「没找到文件」（那会把原因指错方向）。
    assert (apps / "Ollama.app" / "Contents" / "Resources" / "ollama").exists()


def test_missing_exec_bit_is_caught_not_reported_as_installed(serve, sandbox):
    """⚠ zip 存的是 0644（没有可执行位）⇒ 装完必然 PermissionError ⇒ 判 error。

    这不是假想：`ZipFile.extractall()` **不还原权限**。实测官方 zip 里
    0755 的二进制解出来就是 0644：

        解压后权限 = 0o644
        跑 --version → PermissionError: [Errno 13]

    只用「文件在不在」当判据的话，用户会看到一个**完美的假绿灯**：
    文件在、二进制在、界面说装好了，而双击得到「无法验证开发者」。
    """
    serve(data=make_zip(True, bin_mode=0o100644))
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "error", \
        f"没有可执行位却判 {r.status} —— 这是本函数差点发出去的那个假绿灯"
    assert "跑不起来" in r.error or "权限" in r.error, f"要说清原因：{r.error}"


def test_mode_restore_actually_runs(serve, sandbox):
    """⚠ 落盘权限必须带可执行位 —— 直接量，别绕。

    这条判据存在的意义是**证明自己会红**：把 `_restore_modes` 打成空操作，
    装完的二进制就是 0644，这条立刻红。
    没验过会红的判据 = 没有判据（本项目通则）。
    """
    import stat as _stat
    serve(data=make_zip(True))
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "success", r.error
    binp = apps / "Ollama.app" / "Contents" / "Resources" / "ollama"
    mode = binp.stat().st_mode
    assert mode & _stat.S_IXUSR, \
        f"装完的二进制没有可执行位（{oct(mode)}）—— 权限还原没生效"


def test_mode_restore_break_makes_it_go_red(serve, sandbox, monkeypatch):
    """⚠ 变异：`_restore_modes` 打成空操作 ⇒ 上面那条会红（这里先证因果）。

    把变异显式写出来，而不是只留一条「它有效果」的判据 ——
    后者可能是因为别的原因绿的。
    """
    serve(data=make_zip(True))
    apps, work = sandbox
    assert run_install(apps, work).status == "success"      # 未变异：绿

    monkeypatch.setattr(O, "_restore_modes", lambda *a, **k: None)   # 变异
    apps2 = sandbox[0].parent / "Applications2"
    work2 = sandbox[0].parent / "work2"
    r2 = O.install_ollama(apps_dir=apps2, work_dir=work2)
    assert r2.status == "error", \
        (f"去掉权限还原后仍判 {r2.status} —— 说明 chmod 不是必需的，"
         f"那整段注释就在自说自话")



def test_incomplete_bundle_is_error_not_success(serve, sandbox):
    """有 Ollama.app 但缺那个二进制 ⇒ 明确报「包不完整」。"""
    serve(data=make_zip(with_binary=False))
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "error", f"不完整的包不得判成功，实际 {r.status}"
    assert "Contents/Resources/ollama" in r.error, \
        f"错误要说清缺的是哪个文件：{r.error}"


def test_zip_without_app_bundle_is_error(serve, sandbox):
    """zip 里压根没有 Ollama.app（官方结构变了）⇒ error，且明说是哪一步。"""
    serve(data=make_zip(with_binary=True, app_name="SomethingElse.app"))
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "error", f"没有 app 包必须判 error，实际 {r.status}"
    assert "Ollama.app" in r.error, f"要说清找的是什么：{r.error}"


def test_corrupt_zip_says_download_not_zip_structure(monkeypatch, sandbox):
    """下载到的不是 zip（多半被中间层拦了）⇒ 处方是重试，不是「包不完整」。

    ⚠ 这两条错误在界面上必须**长得不一样**：
    「结构变了，去报告」和「下载中断，重试」是完全相反的下一步。
    """
    def _urlopen(req, timeout=None):
        _payload = b"<html>403 Forbidden</html>"
        return _FakeResp(_payload, total=len(_payload))

    monkeypatch.setattr(O.urllib.request, "urlopen", _urlopen)
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "error"
    assert "zip" in r.error and ("重试" in r.error or "中断" in r.error), \
        f"下载损坏要说「重试」，别说成包结构问题：{r.error}"


def test_truncated_download_is_error(serve, sandbox):
    """Content-Length 说 100 字节、实际只给 50 ⇒ 判 error，不当装好了。"""
    payload = make_zip(True)
    serve(data=payload[: len(payload) // 2], total=len(payload))
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "error", f"下载不完整必须判 error，实际 {r.status}"
    assert "不完整" in r.error, f"要说清是下载不完整：{r.error}"


# ── 3. 已装 / 已有残留：不许重复下载、不许覆盖 ──────────────────


def test_already_installed_skips_download_entirely(serve, sandbox, monkeypatch, tmp_path):
    """本来就有 ⇒ **一个字节都不许下**。"""
    fake_exe = tmp_path / "fake-ollama"
    fake_exe.write_text("#!/bin/sh\n")
    monkeypatch.setattr(O, "find_ollama_exe", lambda: str(fake_exe))

    served = serve()
    apps, work = sandbox
    r = run_install(apps, work)

    assert r.status == "already_installed", f"实际 {r.status}"
    assert r.ok is True
    assert served["calls"] == [], \
        f"已经有 ollama 还要下载 {served['calls']} —— 白下几百 MB"
    # ⚠ 终态必须与 success **不同**，否则界面会说「刚给你装好了」
    assert r.status != "success", "already_installed 不许被写成 success"


def test_existing_complete_app_is_not_overwritten(serve, sandbox):
    """目标已存在且完整 ⇒ 不下载、不改动。"""
    apps, work = sandbox
    binpath = apps / "Ollama.app" / "Contents" / "Resources" / "ollama"
    binpath.parent.mkdir(parents=True)
    binpath.write_text("原有内容")

    served = serve()
    r = run_install(apps, work)

    assert r.status == "already_installed"
    assert binpath.read_text() == "原有内容", "把用户已有的东西覆盖了"
    assert served["calls"] == [], "已有完整包还去下载"


def test_broken_existing_app_is_never_overwritten(serve, sandbox):
    """⚠ 目标已存在但**不完整** ⇒ 报错，**绝不静默覆盖**。

    覆盖 `/Applications/Ollama.app` 是删用户的东西。
    这一条判据守的是「不破坏」，不是「能装上」。
    """
    apps, work = sandbox
    apps.mkdir(parents=True)
    (apps / "Ollama.app").mkdir()
    (apps / "Ollama.app" / "something.txt").write_text("用户的文件")

    served = serve()
    r = run_install(apps, work)

    assert r.status == "error", f"残缺包应让人来处理，实际 {r.status}"
    assert (apps / "Ollama.app" / "something.txt").exists(), \
        "把用户的东西删了 —— 这一条绝不能过"
    assert "rm -rf" in r.error, f"要给出可照抄的处理命令：{r.error}"
    assert served["calls"] == [], "连下载都不该开始（要先让人清残留）"


# ── 4. 取消 / 平台 ─────────────────────────────────────────────


def test_cancel_before_download_is_cancelled(serve, sandbox):
    served = serve()
    apps, work = sandbox
    r = run_install(apps, work, should_cancel=lambda: True)
    assert r.status == "cancelled", f"实际 {r.status}"
    assert r.ok is False
    assert served["calls"] == [], "已取消还要发请求"


def test_cancel_midway_stops_download(serve, sandbox):
    """下载中途取消 ⇒ cancelled，且不留下「装好了」。"""
    state = {"n": 0}
    payload = make_zip(True)

    def _urlopen(req, timeout=None):
        return _FakeResp(payload * 400, total=len(payload) * 400)

    import urllib.request as _u
    orig = O.urllib.request.urlopen
    O.urllib.request.urlopen = _urlopen
    try:
        serve()
        apps, work = sandbox

        def _cancel():
            state["n"] += 1
            return state["n"] > 2      # 读两轮就取消

        r = run_install(apps, work, should_cancel=_cancel)
    finally:
        O.urllib.request.urlopen = orig

    assert r.status == "cancelled", f"中途取消应判 cancelled，实际 {r.status}"
    assert not (apps / "Ollama.app").exists(), "取消了却把 app 装上了"


def test_non_macos_says_unsupported_not_error(serve, sandbox):
    """Linux/Windows 没有免权限装法 ⇒ `unsupported`，不是假装失败了。

    ⚠ 三态要分开：`unsupported`（这台机器没这条路）/ `error`（试了但失败）
    / `cancelled`（人主动停的）。归一成一种就是「故障不能渲染成另一个原因」。
    """
    serve(total=1, macos=False)
    apps, work = sandbox
    r = run_install(apps, work)
    assert r.status == "unsupported", f"实际 {r.status}"
    assert r.ok is False
    assert r.error and "指引" in r.error, f"要说清去哪手动装：{r.error}"


# ── 5. 「不知道大小」不许编成百分比 ────────────────────────────


def test_unknown_content_length_reports_none_not_zero(serve, sandbox):
    """没有 Content-Length ⇒ `total=None`，percent 不许编。

    ⚠ 用 0 当分母会让「一个字节都没下」渲染成 100% ——
    缺失不解析成默认值，这是本项目通则。
    """
    served = serve(data=make_zip(True), total=None)
    seen = []
    apps, work = sandbox
    r = O.install_ollama(apps_dir=apps, work_dir=work,
                         on_progress=lambda p: seen.append(p))
    assert r.status == "success"
    dl = [p for p in seen if p.step == "downloading"]
    assert dl, f"没收到下载阶段进度：{[(p.step, p.percent) for p in seen]}"
    assert all(p.step != "downloading" or p.total is None for p in seen), \
        "没给 Content-Length 却报出了总大小"
    for p in dl:
        assert p.total is None, f"未知大小不许变成数字：{p.total}"
        assert p.size_known is False
        # percent 可以是 0（那是「不知道」），但绝不能是 100
        assert p.percent < 100.0, "没给总大小却报了 100%"
        assert p.completed >= 0


def test_known_content_length_gives_real_percent(serve, sandbox):
    payload = make_zip(True)
    served = serve(data=payload * 50, total=len(payload) * 50)
    seen = []
    apps, work = sandbox
    r = O.install_ollama(apps_dir=apps, work_dir=work,
                         on_progress=lambda p: seen.append(p))
    assert r.status == "success"
    # ⚠ 踢掉**开始下载时**那一次 emit —— 它报「还没打开连接」，
    #   那时确实还不知道总大小，把它算成「有 Content-Length 却报未知」
    #   是判据自己站错了位置。只看真正读过字节的那些。
    dl = [p for p in seen if p.step == "downloading" and p.completed > 0]
    assert dl and all(p.size_known for p in dl), "有 Content-Length 却报未知"
    assert max(p.percent for p in dl) > 0, "总大小已知却一个百分比都没报"


# ── 6. HTTP 端点：按钮那条链路 ────────────────────────────────


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    from app.backend.server import app
    with TestClient(app) as c:
        yield c


def test_status_endpoint_advertises_auto_install_support(client):
    """前端靠这个字段决定按钮显隐 —— 它必须真的在响应里。"""
    r = client.get("/api/llm/ollama/status")
    assert r.status_code == 200
    body = r.json()
    assert "auto_install_supported" in body, \
        f"status 端点没给 auto_install_supported，前端无法决定按钮显隐：{body.keys()}"
    assert isinstance(body["auto_install_supported"], bool), \
        f"它必须是布尔，不能是缺省的 None：{body['auto_install_supported']!r}"
    assert "install_running" in body, \
        f"status 端点没给 install_running —— 前端刷新后就不知道有没有在装：{body.keys()}"


def test_install_running_reflects_server_side_task(client, monkeypatch):
    """⚠ 服务端才是知道「有没有在装」的唯一一方。

    安装任务是**内存态**：前端一刷新，`_mmInstallTaskId` 就没了，
    而后端那个下载线程还在跑几百 MB。第一版只在前端禁按钮 ——
    于是「刷新一下页面按钮就能再点一次」，点下去必然吃到
    「已经有一个安装在跑了」。
    """
    from app.backend import installer as I
    from app.backend.installer import InstallTask
    reg = I.get_install_registry()
    reg._tasks.clear()

    assert client.get("/api/llm/ollama/status").json()["install_running"] is False

    t = InstallTask("ollama")
    reg.add(t)
    assert client.get("/api/llm/ollama/status").json()["install_running"] is True, \
        "有一个在跑的任务却报 false ⇒ 前端刷新后按钮会重新可点"

    t.status = "success"      # 结束
    assert client.get("/api/llm/ollama/status").json()["install_running"] is False, \
        "任务已结束却还报 true ⇒ 按钮会一直点不动"
    reg._tasks.clear()


def test_auto_install_support_actually_tracks_platform(client, monkeypatch):
    """⚠⚠ 变异 M5 抓的就是这一条：把 `auto_install_supported()` 换成硬编码 `True`
    之后，原来那条判据**照样全绿** —— 因为它只验「字段在不在、是布尔」，
    而这台机器本来就是 macOS，硬编码 True 与真值**长得一模一样**。

    ⇒ 那条判据构造上无法变红，是本项目记过的老毛病：
      「判据测的量与被怀疑的属性不是同一个量」。

    这一条测的是**它跟不跟平台走**：Linux / Windows 没有免权限的装法，
    那边报 True 就意味着界面上会出现一个点了必然报错的按钮 ——
    正是「不许把人指到不存在的控件上」。
    """
    monkeypatch.setattr(O, "_platform", lambda: "linux")
    body = client.get("/api/llm/ollama/status").json()
    assert body["auto_install_supported"] is False, \
        "Linux 上没有免权限的自动装法，却报支持 ⇒ 按钮会点了就报错"

    monkeypatch.setattr(O, "_platform", lambda: "windows")
    body = client.get("/api/llm/ollama/status").json()
    assert body["auto_install_supported"] is False, \
        "Windows 的 .exe 要管理员权限，不能报支持"

    monkeypatch.setattr(O, "_platform", lambda: "macos")
    body = client.get("/api/llm/ollama/status").json()
    assert body["auto_install_supported"] is True, "macOS 有 zip 那条免权限的路"


def test_install_routes_exist(client):
    """三个端点都得在（开路由名不对，前端就是 404）。"""
    from app.backend.installer import get_install_registry
    get_install_registry()._tasks.clear()          # 清干净再看
    assert client.post("/api/llm/ollama/install").status_code == 200
    assert client.get("/api/llm/ollama/install/nope").status_code == 200   # 业务错误也 200
    d = client.get("/api/llm/ollama/install/nope").json()
    assert d["status"] == "error" and "任务不存在" in d["error"]


def test_install_task_snapshot_has_step_and_size_known(client):
    """任务快照要带 `step`（安装的进度与拉模型的长得不一样）
    与 `size_known`（前端据此决定报百分比还是报字节）。"""
    from app.backend.installer import InstallTask, get_install_registry
    t = InstallTask("ollama")
    get_install_registry().add(t)
    snap = client.get(f"/api/llm/ollama/install/{t.id}").json()["task"]
    assert "step" in snap, f"缺 step：{snap.keys()}"
    assert "size_known" in snap, f"缺 size_known：{snap.keys()}"
    assert snap["size_known"] is False, "新任务还没下载，不该说大小已知"


def test_second_concurrent_install_is_refused(client, monkeypatch):
    """连点两次 ⇒ 第二个被拒，不能并发下两份几百 MB。"""
    from app.backend import installer as I
    started = []
    monkeypatch.setattr(I, "_run_install",
                        lambda task: started.append(task))     # 不真跑
    getr = I.get_install_registry
    getr()._tasks.clear()

    a = client.post("/api/llm/ollama/install").json()
    assert a["status"] == "ok", a
    b = client.post("/api/llm/ollama/install").json()
    assert b["status"] == "error", f"第二个安装不该被放行：{b}"
    assert b["error"], "拒绝时必须说清为什么"
    getr()._tasks.clear()


def test_install_task_cancel_sets_flag(client):
    """取消要真的把 `should_cancel()` 置起来（下载是本进程 urllib，没有子进程可杀）。"""
    from app.backend.installer import InstallTask
    t = InstallTask("ollama")
    t.status = "running"
    assert t.should_cancel() is False
    assert t.cancel() is True
    assert t.should_cancel() is True, "点了取消但回调还返回 False —— 等于没取消"
    assert t.cancel() is False, "已取消的任务不该再能取消一次"


def test_task_terminal_status_is_not_flattened(client, monkeypatch):
    """⚠ 终态不许被归一成「成功/失败」两态。

    `already_installed`（没下载任何东西）与 `success`（下了几百 MB）
    在界面上必须是两句不同的话。
    """
    from app.backend import installer as I
    from app.installer.ollama import InstallResult

    r = InstallResult(ok=True, status="already_installed",
                      steps=["已检测到"], installed_path="/x/ollama")
    monkeypatch.setattr("app.installer.ollama.install_ollama",
                        lambda **kw: r)

    t = I.InstallTask("ollama")
    I._install_registry.add(t)
    I._run_install(t)
    assert t.status == "already_installed", \
        f"already_installed 被翻成了 {t.status} —— 界面会说「刚给你装好了」"
    assert t.snapshot()["status"] != "success"


def test_error_terminal_keeps_backend_reason(client, monkeypatch):
    """失败时后端的原话必须留着，不许在前端翻成另一件事。"""
    from app.backend import installer as I
    from app.installer.ollama import InstallResult

    r = InstallResult(ok=False, status="error",
                      error="搬不到 /Applications：PermissionError")
    monkeypatch.setattr("app.installer.ollama.install_ollama",
                        lambda **kw: r)

    t = I.InstallTask("ollama")
    I._install_registry.add(t)
    I._run_install(t)
    assert t.status == "error"
    assert "PermissionError" in (t.error or ""), \
        f"失败原因被吞了：{t.error!r}"


# ── 7. 那条「曾经骗人」的 docstring，现在有判据钉住 ────────────


def test_module_docstring_no_longer_claims_auto_install_without_saying_how():
    """⚠ 这份文件的第一版 docstring 写着「自动检测 / **安装** ollama」，
    而第 16 行写着「不自动跑，只做引导」—— 自相矛盾，且代码服从后一句。

    矛盾在 2026-10-06 被改掉。这条判据钉住新的说法：
    docstring 必须**同时**说明「现在真能装了」与「哪两种装法仍然要人手动做」。
    否则过几个月它又会漂回「自动安装」四个字。
    """
    doc = O.__doc__ or ""
    assert "install_ollama" in doc, "docstring 没提那个真的能装的函数"
    assert "sudo" in doc, "docstring 必须说清哪两种装法仍然需要 sudo/手动"
    # 旧的空话不许回来
    assert "首次启动 app 时自动检测 / 安装" not in doc, \
        "又变回那句与代码不符的「自动安装」了"
