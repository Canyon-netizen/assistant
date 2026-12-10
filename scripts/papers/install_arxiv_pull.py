"""scripts/papers/install_arxiv_pull.py —— 安装/卸载 macOS 夜间拉取的 launchd 任务。

    python3 scripts/papers/install_arxiv_pull.py install   # 装（默认 02:30）
    python3 scripts/papers/install_arxiv_pull.py status    # 看当前状态
    python3 scripts/papers/install_arxiv_pull.py uninstall
    python3 scripts/papers/install_arxiv_pull.py print     # 只打印 plist，不落盘

    ⚠ 想改传给 arxiv_pull.py 的参数用 `--extra`（原样进 ProgramArguments）：
        python3 scripts/papers/install_arxiv_pull.py install --extra "--min-hours 12"

    ⚠ `print` 是**位置参数，不能带横线**。写成 `--print` 会被 argparse 当成
      未知选项，然后报「the following arguments are required: action」——
      而那条消息里**没有**「unrecognized」，照着读只会以为是自己漏了位置参数。
      （2026-10-10 实测更正；上一版文档写的是 `--print`。）

## ⚠ 刚装上时第一次触发会跳过，这不是坏了

`RunAtLoad` = 登录/开机立刻跑一次，`StartCalendarInterval` = 每天 02:30 一次。
而 `--if-due` 只认「距**上次成功** ≥ `--min-hours`（默认 20）」。
⇒ **这两个节奏不在同一条时间线上**，所以刚装上常常第一两次不拉。

2026-10-10 实测：上次成功 10-09 11:34 ⇒ 10-10 02:30 那次距成功仅 **14.9 小时**
< 20 ⇒ 打印「未到时间，本次不跑」并 `return 0`；launchd 因此把这次记成
**成功**，而实际什么都没拉 ⇒ **只看 `launchctl list` 分辨不出来**。

⇒ 首跑落在 **10-11 02:30**（距成功 38.9 小时）。
⚠ **skip 不会传染**：失败/跳过都**不推进** `last_ok`（`_due` 只认成功），
  所以下一次触发仍会照常拉，不会出现「每隔一天才拉」。

⚠ 想立刻拉一次就用手动那条（本机跑，二十到三十分钟量级）：
  `python3 scripts/papers/arxiv_pull.py --if-due --min-hours 0`
⚠⚠ **代价**：手动跑成功会把 `last_ok` 推到「刚刚」⇒ 接下来 **20 小时内
  所有自动触发全部落空**。所以「先手动跑一次试试」这个动作，会把当晚的
  自动补跑一起推迟；要跑就当它算今天这一次，别指望夜里再自动补。

## 为什么是 launchd 而不是 cron

1. **睡眠错过能补跑。** cron 在机器关着的那个点不触发，第二天也不会补。
   本任务靠 `RunAtLoad`（每次开机/登录都跑一次）+ 脚本自己的 `--if-due`
   判断「距上次成功够不够久」来补 —— 缺的这一步在 cron 里没法做。
2. **日志和退出码白拿。** launchd 把 stdout/stderr 落到文件，
   失败时非 0 退出码能在 `launchctl list` 里直接看到，不用自己搞轮转。

## 落盘位置

    ~/Library/LaunchAgents/com.assistant.arxiv-pull.plist

⚠ 这条路径在受限环境里可能不可写（沙箱）。`--print` 不需要写权限，
    用来先确认 plist 长什么样。
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO))

LABEL = "com.assistant.arxiv-pull"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def _log_dir() -> Path:
    from core.paths import data_path
    d = data_path("logs")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _current_embed_url() -> str:
    """读**当前实际**的嵌入端点，供 status 的建议复用（2026-10-14）。

    ⚠⚠⚠ 为什么必须复用而不是编一个：
      status 原来在「plist 没带 PAPER_EMBED_URL」那支里**无条件建议**
      `--embed-url http://127.0.0.1:11450`。⚗ 而实测
      （2026-10-14 00:24 真跑）用户配置里的 `llm.embed_url` 已经是
      `http://10.130.138.46:11434`，且 11450 本会话已无监听
      ⇒ **照那条建议执行，会把能用的地址覆盖成死地址。**
    ⚠ 与本项目治过的那族同源：**建议文案里的示例值也是「事实主张」**，
      它错了用户会照做 —— 而「照做就能修好」是最强的暗示。

    ⚠ 回落顺序**必须**与 `arxiv_pull.py::_propagate_embed_url` 一致
    （环境变量 > 配置里的 `llm.embed_url`），⚗ 不许在这里另写一份 ——
    两份回落顺序早晚会漂移，而漂移的方向是「status 建议 ≠ 实际取值」。
    """
    import os as _os
    if _os.environ.get("PAPER_EMBED_URL"):
        return _os.environ["PAPER_EMBED_URL"]
    try:
        from app.backend.config import apply_embed_url_env
        return apply_embed_url_env() or ""
    except Exception:                      # noqa: BLE001 —— 读不到就说读不到
        return ""


def build_plist(hour: int, minute: int, python: str,
                extra_args: str = "", embed_url: str = "") -> dict:
    logs = _log_dir()
    args = [python, str(_REPO / "scripts" / "papers" / "arxiv_pull.py"), "--if-due"]
    if extra_args:
        args.extend(extra_args.split())
    env = {
        "PATH": os.environ.get(
            "PATH", "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    # ⚠⚠ 2026-10-07 补：`EnvironmentVariables` 原先只有 PATH，
    #   而 `indexer/pipeline._embed` 认的是 `PAPER_EMBED_URL`。
    #   ⇒ 用户 `export PAPER_EMBED_URL=…` 之后装的，凌晨那个点**看不到**：
    #   落回默认 11434（本机 Metal 为 NULL，那个后端是死的），
    #   于是每一批都降级成「只入 chunks、不写向量」，
    #   而整轮 rc=0、日志里是「✅ 完成」。
    #
    #   降级本身是对的（脚本会出声报，7038c82 起），
    #   但**装的时候把它落到纸上**是另一回事 ——
    #   这正是本文件 `_check_python` 那段注释在讲的事。
    #
    # ⚠⚠⚠ `build_plist` **保持纯函数**：只从参数取值，**不许**读环境变量或配置文件。
    #
    #   `tests/scripts/test_install_arxiv_pull.py::test_I2/I3` 钉的就是这一条
    #   ——「没指定就不得凭空造一个」。⚠ 那不是随手写的：
    #   纯函数才能被 `--print` 直接验、才能在测试里构造出确定的 plist。
    #
    #   ⚠ 我第一版为了「装的时候自动带上配置的端点」把回落塞进这里，
    #     **把那两条判据顶红了** ⇒ 说明我动了设计，而不是设计错了。
    #   ⇒ 回落挪到调用方（`_resolve_embed_url`），见下面两个 `cmd_*`。
    if embed_url:
        env["PAPER_EMBED_URL"] = embed_url
    return {
        "Label": LABEL,
        "ProgramArguments": args,
        # WorkDir 必须是仓库根：`scripts/papers/arxiv_pull.py` 虽然把 _REPO 塞进
        # sys.path，但 backend 的默认库路径走 core.paths，cwd 变了行为也会变。
        "WorkingDirectory": str(_REPO),
        "RunAtLoad": True,          # 开机/登录跑一次 → --if-due 负责判断该不该补
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(logs / "arxiv_pull.out.log"),
        "StandardErrorPath": str(logs / "arxiv_pull.err.log"),
        # 开机时 launchd 给的 PATH 很短，python3 常常不在里面
        "EnvironmentVariables": env,
    }


def _probe_embed(url: str) -> list:
    """装之前探一次 embedding 端点（**只报告，不拦安装**）。

    为什么必须查：本文件顶部那段注释的逻辑在这里同样成立 ——
    解释器/PyMuPDF 都能装的时候一切正常，凌晨那一批块**没写向量**没人看日志。
    而它不算「硬失败」：降级是合法策略（纯 FTS 照样能检索），
    所以这里给的是事实，不是一道闸。
    """
    out = []
    if not url:
        out.append("  · embedding 端点：**没配**（PAPER_EMBED_URL 未设置）")
        out.append("     ⇒ 夜里拉的块只入 chunks、不写向量（检索退纯 FTS，仍可用）")
        return out
    try:
        import urllib.request
        req = urllib.request.Request(url.rstrip("/") + "/api/tags",
                                     headers={"User-Agent": "install-check"})
        with urllib.request.urlopen(req, timeout=8) as r:
            r.read(256)
        out.append("  · embedding 端点：%s 可达 ✓" % url)
    except Exception as e:                          # noqa: BLE001
        out.append("  · embedding 端点：%s **不可达**（%s: %s）"
                   % (url, type(e).__name__, e))
        out.append("     ⇒ 夜里拉的块只入 chunks、不写向量（仍可用，只是没向量腿）")
    return out


def _check_python(python: str) -> list:
    """装之前先验解释器能不能真的跑通整条链路。

    为什么必须查：`ProgramArguments[0]` 一旦写进 plist，launchd 就**只在
    凌晨那个点**才用它跑。装的时候一切正常，凌晨失败时没人看日志 ——
    全文下载会天天挂在「缺 PyMuPDF」上，而白天手动跑（用的是另一个
    解释器）一切正常，最难查的就是这种。

    依赖随功能而变：关掉全文下载就不需要 PyMuPDF，所以不把它算成必需。
    """
    import subprocess as sp
    # ⚠⚠⚠ 输出必须**带标记**，不能靠行号（2026-10-12 实测抓到）。
    #
    # PyMuPDF 的弃用提示走的是 **stdout**（不是 stderr）：
    #     warning: The `fitz` API is deprecated and will be removed in future.
    #     Use `import pymupdf` instead.
    # 而 `import fitz` 就在这段脚本里 ⇒ `print(sys.version...)` 之前，
    # stdout 上多出来一行 ⇒ `lines[0]` 变成**那行警告**、`lines[1]` 变成版本号，
    # 真正的 `mods` 行落到 `lines[2]` —— 而代码**只读到 `lines[1]`**。
    #
    # ⇒ 后果：**PyMuPDF 装好的时候，反而报不出它**；打印出来的是
    #     解释器 ...（Python warning: The `fitz` API is deprecated...）
    #     · 3.11.15          ← 这行「依赖」其实是版本号
    # 读起来像出了故障，其实一切正常。而 `install` 的第一眼输出就是这个。
    #
    # ⇒ 修法：**前缀标记**。被测程序往 stdout 打什么都不影响解析 ——
    #   只认 `@@VER@@` / `@@MODS@@` 开头的那两行。
    code = (
        "import sys\n"
        "mods = ['sqlite3']\n"
        "try:\n"
        "    import fitz; mods.append('fitz(PyMuPDF)')\n"
        "except ImportError:\n"
        "    mods.append('!!缺 fitz -> 全文下载会失败')\n"
        "print('@@VER@@' + sys.version.split()[0])\n"
        "print('@@MODS@@' + '|'.join(mods))\n"
    )
    try:
        r = sp.run([python, "-c", code], capture_output=True, text=True,
                   timeout=60, check=False)
    except (OSError, sp.SubprocessError) as e:
        return ["解释器跑不起来：%s: %s" % (type(e).__name__, e)]
    if r.returncode != 0:
        return ["解释器不可用：%s" % (r.stderr or r.stdout).strip()[:200]]
    ver, mods = "", ""
    for ln in r.stdout.splitlines():
        ln = ln.strip()
        if ln.startswith("@@VER@@"):
            ver = ln[len("@@VER@@"):].strip()
        elif ln.startswith("@@MODS@@"):
            mods = ln[len("@@MODS@@"):].strip()
    if not ver or not mods:
        # ⚠ 解析不出标记就是**真出问题了**，不能拿空串凑成一行「正常」输出。
        return ["解释器输出无法解析（缺 @@VER@@/@@MODS@@ 标记）：%s"
                % (r.stdout or "").strip()[:200]]
    out = ["解释器 %s（Python %s）" % (python, ver)]
    out.extend("  · %s" % m for m in mods.split("|") if m)
    return out


def _resolve_embed_url(explicit: str = "") -> str:
    """装 launchd 时用哪个 embedding 端点：显式参数 > 环境变量 > 配置 > 空。

    ## 为什么要单独抽一个函数（而不是内联进 `cmd_install`）

    `build_plist` 必须**保持纯函数**（见它里面那段注释与
    `test_I2/I3`）⇒ 解析逻辑只能待在**调用方**。
    而两个调用方（`cmd_print` / `cmd_install`）都需要同一套回落 ——
    内联两份就是下一次漂移的起点。

    ## 为什么必须有「配置」这一级（2026-10-09）

    装的时候一般没人会顺手加 `--embed-url`（它是可选参数），
    而环境变量在**装的那次 shell 里**多半也没有 ⇒
    plist 里没有 `PAPER_EMBED_URL` ⇒ 凌晨那个点回落到 11434。

    ⚠ 而端点现在进了**配置**（`llm.embed_url`），
      app 那两条路（`AppContext.__init__` / `server.lifespan`）都读它、
      **脚本这条路原本不读** ⇒ 「用户在 app 里配好了，夜间任务却在打 11434」。

    ⚠ 本项目**连续第四次**栽在同一个根因
      （「我验过的那条路有 ⇒ 我以为所有路都有」）：
      ① 配置桥只接一条入口 → ② 补 arXiv 没回头查 incremental
      → ③ 补 incremental 没查脚本 → ④ 脚本里漏了安装/抓取/体检/回填/打分。

    ⚠ 抽成命名函数也是为了**可测**：`cmd_install` 要落盘、
      `cmd_print` 要走 plistlib，判据惯例是直接测这个辅助函数
      （与 `scripts/papers/arxiv_pull.py::_propagate_embed_url` 同一理由）。
    """
    if explicit:
        return explicit
    env_url = os.environ.get("PAPER_EMBED_URL", "") or ""
    if env_url:
        return env_url
    try:
        from app.backend.config import apply_embed_url_env
        return apply_embed_url_env() or ""
    except Exception:
        # ⚠ 读配置失败**不许**挡住安装 —— 装不上比少个端点更糟，
        #   而少了端点最坏也只是夜间那轮降级为纯全文索引（有脚本报）。
        return ""


def cmd_print(args) -> int:
    plist = build_plist(args.hour, args.minute, sys.executable, args.extra,
                        _resolve_embed_url(args.embed_url))
    print(plistlib.dumps(plist).decode("utf-8"))
    return 0


def _find_launchctl() -> str | None:
    launchctl = shutil.which("launchctl")
    if launchctl is None:
        print("✗ 找不到 launchctl。安装和卸载需要 macOS 的 launchd。", file=sys.stderr)
    return launchctl


def cmd_install(args) -> int:
    launchctl = _find_launchctl()
    if launchctl is None:
        return 1
    embed_url = _resolve_embed_url(args.embed_url)
    report = _check_python(sys.executable) + _probe_embed(embed_url)
    print("\n".join(report))
    if any("缺 fitz" in line for line in report) and not args.allow_missing:
        print("\n✗ 当前解释器缺 PyMuPDF，夜间任务会下不到全文。"
              "\n  先 `pip3 install pymupdf`，或用带依赖的解释器重跑本命令。",
              file=sys.stderr)
        print("  确认要用没有 PyMuPDF 的解释器：加 --allow-missing"
              "（全文会被跳过，只入库元数据+摘要）", file=sys.stderr)
        return 1

    plist = build_plist(args.hour, args.minute, sys.executable, args.extra,
                        embed_url)
    try:
        PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(PLIST_PATH, "wb") as f:
            plistlib.dump(plist, f)
    except OSError as e:
        print("✗ 写 %s 失败：%s" % (PLIST_PATH, e), file=sys.stderr)
        return 1

    # 先卸载旧的：改了 plist 不 reload 是不会生效的
    subprocess.run([launchctl, "unload", str(PLIST_PATH)],
                   capture_output=True, check=False)
    r = subprocess.run([launchctl, "load", str(PLIST_PATH)],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        print("✗ launchctl load 失败（退出码 %d）：%s"
              % (r.returncode, (r.stderr or r.stdout).strip()[:300]),
              file=sys.stderr)
        print("  plist 已写入 %s，可在「系统设置 → 通用 → 登录项」里勾选。" % PLIST_PATH)
        return 1
    print("✅ 已安装并加载：%s" % PLIST_PATH)
    print("   每天 %02d:%02d 跑；开机/登录时也会检查一次该补没补"
          % (args.hour, args.minute))
    print("   日志：%s" % (_log_dir() / "arxiv_pull.out.log"))
    return 0


def cmd_uninstall(args) -> int:
    launchctl = _find_launchctl()
    if launchctl is None:
        return 1
    subprocess.run([launchctl, "unload", str(PLIST_PATH)],
                   capture_output=True, check=False)
    if PLIST_PATH.is_file():
        try:
            PLIST_PATH.unlink()
        except OSError as e:
            print("✗ 删 %s 失败：%s" % (PLIST_PATH, e), file=sys.stderr)
            return 1
    print("✅ 已卸载（%s）" % PLIST_PATH)
    return 0


def cmd_status(args) -> int:
    print("plist：%s" % ("存在" if PLIST_PATH.is_file() else "**不存在**"))
    if PLIST_PATH.is_file():
        try:
            with open(PLIST_PATH, "rb") as f:
                p = plistlib.load(f)
            print("  程序：%s" % " ".join(p.get("ProgramArguments", [])))
            print("  时刻：%s" % p.get("StartCalendarInterval"))
            # ⚠ 2026-10-07 加：**夜间任务带不带相关性门槛**也得看得见。
            #   门槛默认**关**（不传 `--rel-*` 就是全量入库），
            #   而「检索式退化时命中不相关论文」正是当初加门槛要治的。
            #   之前 status 只查 PAPER_EMBED_URL，门槛开没开**一个字都不提**。
            argv = p.get("ProgramArguments", [])
            # ⚠⚠ `eu` 必须在下面门槛那段**之前**取好（2026-10-10 实测撞出
            #   的 UnboundLocalError）：「未开门槛」那一支要拿它举「重装时
            #   带什么端点」的例子，而它原先在**函数后半段**才赋值 ⇒ 门槛默认
            #   **关**，于是这是**常态分支** ⇒ 用户装完 launchd 之后再跑一次
            #   status 必崩。而 status 是装完之后唯一的确认入口。
            #   ⇒ 判据是 `test_E3`（它造了一个真 plist 才走到这条）。
            env = p.get("EnvironmentVariables") or {}
            eu = env.get("PAPER_EMBED_URL")
            has_gate = any(a.startswith("--rel-") for a in argv)
            if has_gate:
                gate_arg = " ".join(a for a in argv if a.startswith("--rel-"))
                print("  相关性门槛：✅ 已开（%s）" % gate_arg)
                # ⚠⚠⚴ 2026-10-16 修：光说「✅ 已开」是**假安心**。
                #   `arxiv_pull.py` 自己的帮助文字记着这两个参数**都实测拦不住**：
                #     `--rel-threshold`  2026-10-07：真库 0.356–0.552 vs 无关
                #                              0.389–0.411，两分布**重叠**
                #     `--rel-relative`  2026-10-14：0.2 档门槛 0.4424 低于
                #                              离题/同主题最小值（0.461/0.462），
                #                              **实测拦截率 0%**
                # ⚗ 旧代码在下面的 `else` 里**建议**用户加 `--rel-relative 0.2`，
                #   照做之后 status 就会打这一行「✅ 已开」
                #   ⇒ 用户拿到一个**开着但恒绿**的闸，且没有任何提示。
                # ⚠⇒ 带门槛时必须把「它实测拦不住」一起说出来。
                print("     ⚠⚠ 但**实测拦截率 0%**（`--rel-*` 两个都别当成把关手段，"
                      "实测数字见 arxiv_pull.py --help）")
            else:
                print("  相关性门槛：**未开** ⇒ 检索式退化时会原样入库不相关论文")
                # ⚠⚠⚴ 2026-10-16 修：原来这里**建议** `--rel-relative 0.2`，
                #   而那个参数按 arxiv_pull.py 自己的实测是**拦不住的**
                #   ⇒ 这条建议是「照做没用」，按实测口径收回。
                # ⚗ 仍保留 `--embed-url` 那半句：那个**确实**有用
                #   （它决定夜里写不写向量，与门槛是两件不同的事）。
                print("     ⚠ 目前**没有可用的把关手段**：`--rel-threshold` 与 "
                      "`--rel-relative` 均实测拦截率 0%"
                      "（实测数字见 arxiv_pull.py --help）")
                print("     仍值得配的（与门槛无关）：重装时带上嵌入端点，例如")
                # ⚠⚠⚠ 同上一处：原来这里写死 `eu if eu else "http://127.0.0.1:11450"`，
                #   而 `eu` 为空时又落回那个**可能已经不在的**本地转发。
                #   ⚗ 用户照这条示例执行 ⇒ 把能用的远端覆盖成死地址。
                # ⇒ 两处建议必须**用同一个值**（`_current_embed_url()`），
                #   ⚠ 否则两处会各自漂移，而用户只需要照抄其中一处。
                print("       install_arxiv_pull.py install --embed-url %s \\"
                      % (eu or _current_embed_url() or "<你的嵌入端点>"))
                print("         --extra '--max-subs 14'")
            # ⚠ 夜里会不会写向量，取决于 plist 里有没有这个环境变量
            #   （`env` / `eu` 在上面门槛那段之前就取好了）。
            #   没有 ⇒ 每批都降级成「只入 chunks」，而整轮 rc=0。
            if eu:
                print("  embedding：%s（plist 已带）" % eu)
            else:
                print("  ⚠ embedding：**plist 里没有 PAPER_EMBED_URL**")
                print("     ⇒ 夜里拉的块只入 chunks、不写向量（检索退纯 FTS，仍可用）")
                # ⚠⚠⚠ 2026-10-14 修：原来这里**无条件写死** `--embed-url
                #   http://127.0.0.1:11450`。⚗ 而用户照着做，会把**现在能用
                #   的地址覆盖成死地址** ——
                #   实测（2026-10-14 00:24 真跑）：
                #       embedding 端点：http://10.130.138.46:11434（来自配置）
                #   `memory_store/config.json` 的 `llm.embed_url` **已经是那个远端**
                #   ⇒ 而 11450 本会话已无监听（lsof 查不到，非 kill -0 那种假象）。
                # ⚠ 建议里**不许出现与当前实际取值不同的地址** ——
                #   「照做就能修好」是最强的暗示，而它是错的。
                hint = eu or _current_embed_url() or "<你的嵌入端点>"
                print("     重新 install 即可带上：--embed-url %s" % hint)
                if not eu:
                    print("     ⚠ 上面的值取自**当前实际配置**（未改动过就别照抄）——"
                          "别用旧文档里的 11450，那条转发可能已经不在了")
            # 仓库被挪走的话，任务会静默失效 —— 这条要能看出来
            wd = p.get("WorkingDirectory", "")
            if wd and not Path(wd).is_dir():
                print("  ⚠ 仓库路径已不存在：%s —— 任务会一直失败，"
                      "请重新 install" % wd)
        except (OSError, ValueError) as e:
            print("  ✗ plist 读不出来：%s" % e)
    try:
        result = subprocess.run(["launchctl", "list", LABEL],
                                capture_output=True, text=True, check=False)
    except OSError as exc:
        loaded = None
        print("  launchd：无法运行 launchctl（%s）" % exc)
    else:
        loaded = result.returncode == 0
        if loaded:
            print("  launchd：已加载")
            print("  %s" % result.stdout.strip())
        else:
            print("  launchd：未加载")
    # ⚠⚠ 2026-10-16：**有没有东西会来跑它**必须与「该不该跑」分开判。
    #   实测本机两者都是「否」，而旧输出只答了后者 ⇒ 假倒计时。
    scheduled = PLIST_PATH.is_file() and loaded

    from core.paths import data_path
    state_file = data_path("arxiv_pull_state.json")
    if state_file.is_file():
        import json
        try:
            st = json.loads(state_file.read_text(encoding="utf-8"))
        except ValueError:
            st = {}
        print("  上次：%s（%s，新增 %s 篇）"
              % (st.get("last_ok_at", "—"), st.get("last_result", "—"),
                 st.get("last_new", "—")))
        for e in (st.get("last_errors") or [])[:3]:
            print("    ⚠ %s" % e)
        _print_fulltext_line(st)
        _print_due_verdict(st, _scheduled_min_hours(args), scheduled)
    else:
        print("  上次：**还没跑过**（%s 不存在）" % state_file)
        _print_due_verdict({}, _scheduled_min_hours(args), scheduled)
    return 0


def _print_fulltext_line(st: dict) -> None:
    """把全文腿的成败摊开 —— 这是判断「能不能抬 `max_results`」的**唯一**依据。

    ⚠⚠⚠ **`status` 原来根本不印它**，而这是用户装完 launchd 后**唯一会看**的命令：
    数落了盘却没人在这个命令里看见 ⇒ 等于没观测。
    「落盘」只是第一步，「看得见」才是目的。

    ⚠⚠⚴ **三种状态必须分得开，打印成同一句话就是谎话**：

    | 状态 | 含义 | 打印 |
    |---|---|---|
    | 键**不存在** | 状态文件是该功能之前写的 | 「还没有全文腿的观测（状态文件是旧的）」 |
    | 值是 **`null`** | 本轮**压根没测**这条腿 | 「本轮没跑全文腿」 |
    | 值是 **dict** | 测到了（**哪怕四个数全是 0**） | 四个计数 + 现算的成功率 |

    ⛔ 第三种里 `attempted=0` 是**观测结果**（跑了、被 429 打死），
    ⚗ 印成「没跑」就把「压测出问题了」变成「这轮没事」，问题直接消失。

    ⚠ **比率在这里现算，不从状态里读** —— 状态只存原始计数，
    存派生值就会出现「比率与分子分母不同步」的历史。
    ⚠⚠ **不设阈值不报警**：这条腿的失败率该由人看数字判断，
    ⛔ 我没有「多少算高」的依据，编一个阈值就是让 status 开始撒谎
    （与本项目「降级矩阵未测却报 normal」同一族）。
    """
    if "last_fulltext" not in st:
        print("    全文腿：还没有观测（状态文件是加该键之前写的）")
        return
    ft = st["last_fulltext"]
    if not isinstance(ft, dict):
        print("    全文腿：本轮没跑（`--no-fulltext` / 没抓到论文）")
        return
    # ⚠⚠ 兜底：老版本（2026-10-15 之前）会把空 dict 原样落盘，
    #   而 `last_fulltext` 是**跨版本留在磁盘上**的字段 ——
    #   那个构建跑过一次的文件会一直是 `{}`，直到下一次运行覆盖它。
    #   ⇒ 这里不能把 `{}` 打成「观测字段缺失」（那是上游的错，不是观测）。
    # ⚠ 上游已归一化（`scripts/papers/arxiv_pull.py::_state_update`），本分支只接
    #   「旧文件 / 手工改过的文件」，不是正常路径。
    if not ft:
        print("    全文腿：本轮没跑（状态文件里是旧版本留下的空汇总）")
        return
    # ⚠⚠⚴ **缺键不许折成 0**：`int(ft.get("failed") or 0)` 会把「没这个字段」
    # 印成「失败 0 篇」⇒ 与 `last_ok_at` 那次同一族病（把「不知道」写成「零」）。
    # ⚠⚠⚴ **2026-10-15 更正**：这条分支原来还写着一句假设
    # 「生产端恒是四个键全在，所以『缺键』本身就是异常」—— **那句话是错的**。
    #   生产端 `report` 初始化就带 `"fulltext": {}`（`db/arxiv_pull.py:421`），
    #   腿没跑时它保持空 dict。已在上游（`scripts/papers/arxiv_pull.py::_state_update`）
    #   把空 dict 归一成 `None` ⇒ 正常结局由上面那句「本轮没跑」接住。
    #   ⇒ 本分支**现在**真的只对「上游写出了畸形 dict」触发，报异常是对的。
    needed = ("attempted", "downloaded", "cached", "failed")
    missing = [k for k in needed if not isinstance(ft.get(k), (int, float))
               or isinstance(ft.get(k), bool)]
    if missing:
        print("    全文腿：⚠ 观测字段缺失或非数值（%s）⇒ 不折算，原始值 %r"
              % ("/".join(missing), ft))
        return
    tried = int(ft["attempted"])
    got = int(ft["downloaded"]) + int(ft["cached"])
    failed = int(ft["failed"])
    # ⚠ 试了 0 篇时**不印 0%** —— `0/0` 算出来是 0，
    # ⚗ 那是在把「一篇都没试到」说成「成功率 0%」。印「—」并说明原因。
    rate = ("%.0f%%" % (100.0 * got / tried)) if tried else "—（本轮试了 0 篇）"
    print("    全文腿：试 %d · 成 %d（新下 %d / 缓存 %d）· 失败 %d · 成功率 %s"
          % (tried, got, int(ft["downloaded"]), int(ft["cached"]), failed, rate))
    # ⚠ `tried>0` 而 `got=0` 多半是被 429 打死，不是「全文腿坏了」——
    # ⚗ 具体错误在 `last_errors` 里，这里**不替它下结论**。


def _scheduled_min_hours(args):
    """这次调度实际用的 `--min-hours`。

    ⚠ 优先读 **plist 里 ProgramArguments 真的那个值**：用户可能用
      `--extra '--min-hours 8'` 改过，而 status 报的是 20 就对不上了。
    plist 不存在（还没装）⇒ 退回 `arxiv_pull.DEFAULT_MIN_HOURS`。
    """
    override = getattr(args, "min_hours", None)
    if override not in (None, 0):
        return float(override)
    if PLIST_PATH.is_file():
        try:
            with open(PLIST_PATH, "rb") as f:
                argv = plistlib.load(f).get("ProgramArguments", [])
            if "--min-hours" in argv:
                return float(argv[argv.index("--min-hours") + 1])
        except (OSError, ValueError, IndexError):
            pass
    return float(_arxiv_pull().DEFAULT_MIN_HOURS)


def _arxiv_pull():
    """加载 `scripts/papers/arxiv_pull.py`。

    ⚠⚠ **必须加载生产那一份**（importlib 按磁盘路径读，不走 `sys.modules`
    的旧缓存）。status 若自己重算一份「过期了没」，它与 `--if-due` 就会
    静默漂移 —— 而 status 是装 launchd 前的唯一入口，那里说「一切正常」
    而自动触发早已该跑，就是本项目最贵的那类假绿灯。
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_arxiv_pull_for_status", str(_REPO / "scripts" / "papers" / "arxiv_pull.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _print_due_verdict(st, min_hours, scheduled: bool | None = True):
    """status 必须**回答「现在该不该跑」**。

    ⚠⚠ 2026-10-10 实测：原来这里只打「上次 ok，新增 51 篇」，
      而真库距上次成功已 **21.3 小时** > 20 小时阈值 ⇒ `--if-due` 会拉，
      status 却一个「该跑」都没说 ⇒ 用户据此判断「一切正常」。

    ## ⚠⚠⚴ 2026-10-16 修：`scheduled=False` 时这句「还早 X 小时」是**假倒计时**

    实测本机：`plist：不存在` + `launchd：未加载`，
    而这句照样打「**还早 1.6 小时**：距上次成功 18.4 小时」——
    ⚠⚠ **为一个永远不会发生的自动跑做倒计时**。
    用户读到的效果恰恰是 2026-10-10 那次要治的病：
    「看到一句正常结论 ⇒ 以为一切正常」，而实际**没有任何东西会去跑它**。

    ⚗ 所以 `scheduled=False` 时必须把这件事**说破**：
    上面那句仍然有用（它回答「**手动**跑该跑吗」），
    但不能让它被读成「夜里它自己会来」。
    """
    try:
        ap = _arxiv_pull()
        from core.paths import data_path
        db = str(data_path("papers.db"))
        due, age_h, _kind, reason = ap._due_verdict(st, db, min_hours)
    except Exception as e:                          # noqa: BLE001
        # ⚠ 判定不了就**明说判定不了**，不许静默略过这条 ——
        #   略过的后果就是「用户以为一切正常」。
        print("  现在该不该跑：**判定不了**（%s: %s）" % (type(e).__name__, e))
        return
    if due:
        print("  现在**该跑**：%s" % reason)
    else:
        print("  **还早 %.1f 小时**：%s" % (min_hours - age_h, reason))
    # ⚠⚠ 这句必须在**所有**判定之后无条件打，不能只挂在 not-due 那一支 ——
    #   「该不该跑」与「有没有东西会跑它」是**两个**问题。
    if scheduled is None:
        print("  自动任务状态无法确认。以上只说明现在是否适合手动运行。")
        return
    if not scheduled:
        print("  ⚠⚠⚠ 但**没有任何自动任务会来跑它**"
              "（plist 不存在 / launchd 未加载）")
        print("     ⇒ 上面那句只回答「**手动**跑该不该跑」，"
              "不代表夜里它会自己来")
        print("     ⇒ 可在有 launchctl 的 macOS 上运行 install_arxiv_pull.py install 安装自动任务")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("action", choices=["install", "uninstall", "status", "print"])
    ap.add_argument("--hour", type=int, default=2)
    ap.add_argument("--minute", type=int, default=30)
    ap.add_argument("--extra", default="",
                    help="追加给 arxiv_pull.py 的参数，如 --no-embed")
    ap.add_argument("--embed-url", default="",
                    help="写进 plist 的 embedding 端点（默认取当前环境的 "
                         "PAPER_EMBED_URL）。⚠ 不设 = 夜里拉的块只入 chunks、"
                         "不写向量")
    ap.add_argument("--allow-missing", action="store_true",
                    help="解释器缺 PyMuPDF 也照装（全文会被跳过）")
    args = ap.parse_args()
    if not (0 <= args.hour <= 23 and 0 <= args.minute <= 59):
        print("✗ 时间不合法", file=sys.stderr)
        return 2
    return {"install": cmd_install, "uninstall": cmd_uninstall,
            "status": cmd_status, "print": cmd_print}[args.action](args)


if __name__ == "__main__":
    raise SystemExit(main())
