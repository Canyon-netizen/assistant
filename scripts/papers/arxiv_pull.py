"""scripts/papers/arxiv_pull.py —— 每日 arXiv 拉取（夜间定时调用的就是它）

    python3 scripts/papers/arxiv_pull.py                 # 按库里语料自动定领域，拉取+入库+落全文
    python3 scripts/papers/arxiv_pull.py --dry-run       # 只打印将要用的检索式，不联网
    python3 scripts/papers/arxiv_pull.py --queries "rl" "mas"   # 临时指定检索式
    python3 scripts/papers/arxiv_pull.py --no-fulltext   # 只入库元数据+摘要
    python3 scripts/papers/arxiv_pull.py --max-fulltext 5        # 只下前 5 篇全文（省时间）

**退出码是给 launchd 看的**：
    0  成功（或本次没有新论文 —— 不是错）
    1  失败：检索全线失败 / 一篇都没入库 / 库打不开
限时流、磁盘满、库损坏都会落到 1，launchd 会把非 0 记进日志。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import List, Optional

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import connect                                    # noqa: E402
from db.arxiv_pull import queries_from_library, queries_from_directions, run_pull  # noqa: E402
from scripts.papers.tag_papers import apply_tags                  # noqa: E402
from core import pull_state                               # noqa: E402


def _log(msg: str) -> None:
    print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def _state_path(override: str = "") -> Path:
    if override:
        return Path(override).expanduser()
    from core.paths import data_path
    return data_path("arxiv_pull_state.json")


def _read_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


#: `--min-hours` 的默认值。⚠ 必须是**模块级常量**：
#:   `install_arxiv_pull.py status` 也要用同一个阈值算「现在该不该跑」，
#:   而它在 `main()` 之外。若两边各写一份 20.0，改了一边另一边不会红 ——
#:   与「端点自己拼字符串而不调 `resolve_embed_url()`」是同一族的漂移。
DEFAULT_MIN_HOURS = 20.0


def _due_verdict(st: dict, db_path: str, min_hours: float):
    """这次该不该拉？**纯函数** —— 不读文件、不打日志。

    ⚠⚠ 为什么要有它：`--if-due` 与 `install_arxiv_pull.py status` 必须给
      **同一个**答案，而 status 是**装 launchd 前的唯一入口**。
      2026-10-10 实测：真库 `last_ok_at=2026-10-09 11:34:59`，当时距成功
      **21.3 小时** > 20 小时阈值 ⇒ `--if-due` 会拉，
      而 status 只打印「上次：…（ok，新增 51 篇）」⇒ **一句「现在该不该跑」
      都没有**。那是本项目最贵的那类假绿灯。

    ⇒ 判定规则只此一份，`_due`（带日志）与 status（无日志）都走它。

    返回 `(due, age_h, kind, reason)`：
    · `due`    该不该跑
    · `age_h`  距上次成功多少小时；**测不出来时为 None**（不是 0 ——
               「没跑过」与「0 小时前跑过」是两件事，不能共用一个数）
    · `kind`   四种情形之一，`_due` 按它分派原有的日志措辞
    · `reason` 给 status 看的一句话
    """
    st_db = st.get("db")
    last_ok = float(st.get("last_ok") or 0)
    if not st_db:
        # ⚠ 没有身份信息的旧状态**一律当作该跑**（2026-10-07 踩死过）：
        #   它记的「上次成功」是哪个库的我们不知道，而「多拉一次」
        #   只是重复抓取，「静默跳过 20 小时」的代价是真库一整天没新论文。
        if last_ok > 0:
            age = (time.time() - last_ok) / 3600.0
            return True, age, "no_db_old", \
                "旧状态没有记 db（不知道那次成功是哪个库的）⇒ 该跑"
        return True, None, "no_record", "状态里没有上次成功的记录 ⇒ 该跑"
    # ⚖⚠ 2026-10-21：用**同一把尺子**（`core/pull_state.same_db`）——
    #   判「是不是同一个库」的规则全仓只有那一份 ⇒ 调度 / 面板 / 体检
    #   三处不会各自漂（raw 字符串比较会把软链接当成另一个库）。
    if not pull_state.same_db(st_db, db_path):
        return True, None, "other_db", \
            "状态记的是另一个库（%s）⇒ 该跑" % st_db
    # ⚠⚠⚠ **这里刻意没有「那个库现在不在了 ⇒ 该跑」那道闸**（2026-10-21 加过、又撤）：
    #   动机是实测那次（状态记的库已被搬走 ⇒ 那次成功名存实亡）。
    #   ⇒ 但它把**调度时钟**和**真相**混成了一件事：
    #     · 调度时钟 = 「上次成功够不够新鲜」（`last_ok` + `--min-hours`）
    #     · 真相     = 「那条记录说的东西还在不在」（面板 ③ / 体检才管这个）
    #   ⇒ 加那道闸的后果（**实测打破了既有判据**）：
    #     `tests/scripts/test_install_arxiv_pull.py::test_D3_才过5小时_status必须说还早`
    #     与 `test_arxiv_pull_identity.py::test_S5_ifdue认同一个库的成功时间`
    #     当场变红 —— 而那两条守的是 `install_arxiv_pull.py status` 的既有契约
    #     （「还早 15 小时」这句话**必须**说得出来）。
    #   ⇒ 「那个库不在了」这件事**照实说**的地方是面板 ③ 与体检（`core/pull_state.binding`），
    #     不是调度 ⇒ ⇒ 调度这边只留**身份**这一道闸。
    if last_ok <= 0:
        return True, None, "no_record", "状态里没有上次成功的记录 ⇒ 该跑"
    age_h = (time.time() - last_ok) / 3600.0
    due = age_h >= min_hours
    return due, age_h, "aged", \
        "距上次成功 %.1f 小时（阈值 %.0f 小时）" % (age_h, min_hours)


def _write_state(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    except OSError as e:
        _log("⚠ 状态文件写不进去（不影响本次拉取）：%s" % e)


def _resolve_db(args) -> str:
    """把 `--db` 解析成绝对路径，并在**文件不存在**时拒绝。

    ## ⚠ 2026-10-07 实测撞出来的静默危害

    `db.connect()` 会 `mkdir` + `sqlite3.connect()` ⇒ 传一个**打错的**路径
    不会报错，而是**新建一个空库照常拉**：

        --db .runtime/nonexistent/xx.db --queries test
        → 检索命中 20 篇 · 入库新增 20 · 全文：新下 20 · ✅ 完成 · rc=0

    而脚本头部写的退出码契约是「1 失败：……**库打不开**」。
    ⇒ plist 里路径打错一个字 = 每晚往一个垃圾库里灌论文，
      而且**rc=0**，launchd 看着像一切正常。

    → 显式给了 `--db` 却打不开 ⇒ 退出 1 并说清是哪个路径。
    """
    if not args.db:
        from core.paths import data_path
        return str(data_path("papers.db"))
    p = Path(args.db).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(
            "--db 指向的库不存在：%s\n"
            "  （`connect()` 会把不存在的路径**新建**成一个空库，"
            "于是打错路径不报错、照常拉论文、还 rc=0 —— "
            "所以这里直接拒绝。确实要建新库，先手动 touch 再跑。）" % p)
    return str(p)


def _fulltext_root(args, db_path: str) -> str:
    """全文落地目录：显式指定 > **目标库旁边** > 数据根。

    ⚠ 2026-10-07 实测踩过：`--fulltext-root` 不给时用数据根，于是
    `--db <副本>` 的试跑把 PDF 写进了**真**库的 papers 目录，
    留下一批没有 papers 行的孤儿 .txt（一次探针 21 个；
    而 `doctor` 只逐篇核对 papers 行，查不出孤儿）。

    ⇒ 跟目标库走。显式给了 `--fulltext-root` 的一律照办（有人就是要集中放）。
    """
    if args.fulltext_root:
        return args.fulltext_root
    return str(Path(db_path).parent / "papers")


def _state_update(state: dict, report: dict, db_path: str,
                  served: Optional[List[str]] = None) -> dict:
    """合成要写进状态文件的内容。

    ⚠ 状态必须记清是**哪个库**的成功，否则一次针对副本/一次性库的
      试跑会把真库标记成「刚成功过」⇒ `--if-due` 压掉真夜间任务。
      2026-10-07 实测踩死：探针跑了 20 秒，真库被压 20 小时，
      而状态文件里写的是 `last_result: ok`，看不出任何异常。

      单独抽成函数是为了能**不联网**判它（真跑一次要 20 秒 + 联网）。

    ## `served`（2026-10-12 加）：轮转游标

    记下**本轮真正拉了哪几条**，下一轮据此把它们排到后面
    （`queries_from_library(recently_served=…)`）。
    没有这个游标，轮转就退化成「按篇数降序」= 那个饿死缺陷本身。

    ⚠ **只在成功时推进游标**：失败（限流/网络）时那几条并没有拿到新论文，
      让它们留在队首下轮重试才是对的；若失败也推进，
      一次限流会让这批方向**白等一整个轮转周期**。

    ## ⚠⚠ `last_ok_at` 与游标是同一条纪律（2026-10-14 修）

    同理，**`last_ok_at` 也只在成功时更新**。原来它无条件写当前时间
    ⇒ 一次完全失败的运行会把「上次成功」说成「刚刚」，
    而 `doctor_papers._pull_state_health` 正是拿它算 `hours_since` / `stale`
    ⇒ **漏跑检测会被失败运行掩盖**（实测真库两个字段差 **18 小时**）。
    ## ⚠⚠⚠ `last_fulltext`：全文腿的成败**必须落盘**（2026-10-14 加）

    原来 `report["fulltext"]` 只在 `--json` 时打到 stdout，跑完就没了
    ⇒ **事后查不到「试了多少篇 / 成了多少篇 / 失败多少篇」**。

    ⚠⚠ 而这条正是「能不能把 `max_results` 从 20 抬到 50」的**唯一判据**：
    `db/arxiv_pull.py:330` 的 `fulltext_limit=None`（无上限）⇒ 每篇都下 PDF，
    429 时每篇 4 个请求 + 35 秒退避 ⇒ 召回 ×2.5 = PDF 下载 ×2.5。
    ⚗ **在这个数看不见的时候把上限抬上去 = 盲改**：
    成功了不知道为什么成功，失败了也查不出是限流还是解析。

    字段来自 `db/arxiv_source.py::fetch_fulltexts` 的汇总，**原样透传**
    （那里恒为 `attempted` / `downloaded` / `cached` / `failed` 四个键）：
      · `attempted`  = 试了几篇（缓存与失败都算「试过」）
      · `downloaded` + `cached` = 成了几篇
      · `failed`     = 失败几篇
    ⚠ **只存原始计数，不存算好的比率** ——
    存派生值就会出现「比率与分子分母不同步」的历史，而消费者自己算即可。

    ### ⚠⚠⚴ 「没测」和「测到 0」必须能分辨（这是本条的全部难点）

    `report["fulltext"]` **不存在**的三种原因：`--no-fulltext`、
    这轮没抓到论文、`download_fulltext=False`。
    ⇒ 此时写 `null`，**不写 `{attempted: 0, …}`**。

    ⚠⚠ 因为那两件事在字面上完全一样，读的人无法分辨：
      `{"attempted": 0}`  读作「测了，一篇都没成」
      `null`               读作「本轮压根没测这条腿」
    ⚗ 与「漏跑检测被失败运行掩盖」是同一族病：**把「不知道」写成「好/零」**。
    ⚠ 判据必须专门造这两份输入各跑一遍，不能只测「有 fulltext」那一种。
    """
    st = dict(state)
    ok = bool(report["ok"])
    st.update({
        "last_run": time.time(),
        # ⚠⚠⚠ 2026-10-14 修（**活的漏跑检测被失败运行掩盖**）：
        #   原来这一行**无条件**写当前时间，而 `last_ok` 是守门的
        #   ⇒ 一次**完全失败**的运行（限流 → 0 篇）会把 `last_ok_at`
        #   刷成「刚刚成功过」。
        #
        #   真库活证据（2026-10-14 实测）：
        #     last_ok    (epoch) = 2026-10-13 17:16:58  ← 最后一次真成功
        #     last_ok_at (字符串) = 2026-10-13 22:58:02 ← 那次 **failed** 覆写的
        #     差 **18 小时**
        #
        #   ⛔ 受害的是 `doctor_papers.py::_pull_state_health`：它读
        #   `last_ok_at` 算 `hours_since` 并判 `stale = hours > 20`
        #   ⇒ **失败运行把「漏跑」检测的时钟拨回零**，
        #   而漏跑检测正是那个函数被加进来要抓的东西（它自己 :360 就写了
        #   「实测这一项本该报警」）。`install_arxiv_pull.py:420` 的
        #   `status` 也印这个字段 ⇒ 同一条假话。
        #
        # ⚠ `_due_verdict` 读的是 `last_ok`（对的）⇒ **调度本身没被带坏**，
        # ⚠ 这是**展示/体检层**的 bug，不是调度 bug。
        #
        # ✅ 为什么守门是对的：首跑就失败时本字段保持缺失，
        #   `doctor_papers.py:392-394` 正好报「没有 `last_ok_at`
        #   ⇒ **从来没成功过**」—— 那正是事实。
        "last_ok_at": time.strftime("%Y-%m-%d %H:%M:%S") if ok else st.get("last_ok_at"),
        "last_ok": time.time() if ok else st.get("last_ok"),
        "last_result": "ok" if ok else "failed",
        "last_new": report["ingest"].get("papers", 0),
        "last_errors": report["errors"][:10],
        "db": db_path,
    })
    # ⚠⚠⚠ 全文腿的成败落盘。`None` = **本轮没测**，`dict` = **测到了**
    #   （哪怕四个数全是 0）。⛔ 绝不用 `report.get("fulltext") or {...}`
    #   —— 那会把「没测」静默变成「测到 0」。
    #
    # ⚠⚠⚠ 2026-10-15 **修**：空 dict 必须算「没跑」，不能原样落盘。
    #   起因是我自己把 docstring 里的假设写错了：生产端 `report` 初始化时
    #   就带 `"fulltext": {}`（`db/arxiv_pull.py:421`）⇒ **这个键永远存在**，
    #   「键不存在」那一态在生产里从不出现。而 `{}` 恰恰是「这条腿压根没跑」：
    #     * `--no-fulltext`（`download_fulltext=False`）
    #     * `download_fulltext and papers` 不成立 → 分支不执行
    #     * `一条新论文都没拉到` 早退（`db/arxiv_pull.py:435`）
    #   生产代码自己的注释就写着这个意思（`:475-477`「先给空值：
    #   download_fulltext=False 时下面那个分支不执行」）。
    #
    #   ⚠ 若把它原样落成 `{}`，`cmd_status` 会走「字段缺失」分支，打出
    #   ⚠「观测字段缺失或非数值」—— 而「压根没跑」是**完全正常的结局**，
    #   ⚗ 不是异常。当前状态文件正是 `last_result=failed / last_new=0`，
    #   ⚗ 也就是说**最可能拿到数据的下一轮恰好会踩这个坑**，
    #   ⚗ 而那一轮本该告诉我们的是「arXiv 限流 → 全文腿压根没轮到」。
    #
    # ⛔ 反向的坑同样要避开：`{attempted:0, downloaded:0, cached:0, failed:0}`
    #   是**观测**（跑了、被 429 打死），折成 `None` 就把「压测出问题了」
    #   说成「这轮没事」，问题直接消失。
    #   ⇒ 只有**一个键都没有的空 dict** 才算「没跑」。
    ft = report.get("fulltext")
    st["last_fulltext"] = dict(ft) if isinstance(ft, dict) and ft else None
    content = {}
    pull_state.record_ingest_content(content, report["ingest"])
    st["last_body_split"] = pull_state.summarize_ingest_content(content, st["last_new"])
    st["last_source"] = "cli"
    if served is not None and ok:
        prev = [str(x) for x in (st.get("served_labels") or []) if str(x or "")]
        # 最新的在前。历史上限 64 足够 8 槽位转 8 轮不被截断。
        st["served_labels"] = ([str(x) for x in served] + prev)[:64]
    return st


def _due(args, db_path: str) -> bool:
    """距上次成功够久了吗？只认**成功**过的记录。

    失败也写状态是对的（要能看出「试过但没成」），但它**不推进** last_ok ——
    否则一次限流就会让当天再也不用重试了。

    ## ⚠ 状态必须记清它是**哪个库**的成功

    2026-10-07 实测踩死：拿一个一次性副本库跑试跑（没带 `--state`），
    状态落到了**默认的** `arxiv_pull_state.json`，把真库标记成
    「20 分钟前成功过」⇒ `--if-due --min-hours 20` 会让**真夜间任务**
    整整 20 小时不拉任何东西，而状态文件里写的是 `last_result: ok`。

    ⇒ 记 `db`，且 `--if-due` 只认与本次目标库相符的那条。
    """
    path = _state_path(args.state)
    st = _read_state(path)
    due, age_h, kind, _reason = _due_verdict(st, db_path, args.min_hours)
    # ⚠ 日志按**原来的四种情形**分派，措辞一字不改 ——
    #   它们在 2026-10-07 那次排障里被当过线索，别为了「统一」合并掉。
    #   判定本身已交给 `_due_verdict`（status 走同一份），这里只管出声。
    if kind == "no_db_old":
        _log("⚠ 旧状态文件没有记 db（不知道那次成功是哪个库的）"
             "⇒ 不拿它当跳过依据，本次该跑")
    elif kind == "other_db":
        _log("⚠ 状态文件记的是另一个库（%s），不认它的成功时间 ⇒ 本次该跑"
             % st.get("db"))
    elif kind == "no_record":
        # ⚠ 与原行为一致：**无日志**。「没跑过」不是一条要提醒的事。
        pass
    else:
        _log("上次成功：%.1f 小时前（阈值 %.0f 小时）→ %s"
             % (age_h, args.min_hours, "该跑" if due else "跳过"))
    return due



def _propagate_embed_url(embed_url: str) -> None:
    """决定这一次拉取用哪个 embedding 端点，并贯通到环境变量。

    ⚠⚠ 2026-10-07 加（端到端实测抓到）：**「embedding 端点」曾有两个配置源**——
      · ``--embed-url``（CLI）只喂给 `build_relevance_gate`（算相关性阈值那步）；
      · 逐篇入库打分走 `indexer/pipeline.py` 的 `resolve_embed_url()`，
        它读的是 **环境变量 `PAPER_EMBED_URL`**，未设就回落 `localhost:11434`。

    ⇒ 实测：``--embed-url http://127.0.0.1:11450`` 时，门槛用 :11450 算出
      阈值，逐篇打分却连 :11434（未运行）⇒ 静默降级为纯全文索引，
      **门槛从未真正参与判定**（3 篇全入库）。

    ⇒ 现在 CLI 一旦给了端点，就把它写进环境变量，让**两个消费方共用同一来源**；
      与既有环境变量冲突时**警告 + 以 CLI 为准**（CLI 更具体、更接近当次意图）。

    ## ⚠⚠⚠ 2026-10-09 补：**没传 `--embed-url` 时不能就这么返回**

    原来 `if not embed_url: return` ⇒ 什么都不设。

    ⚠⚠ 而**没传**恰恰是**夜间/launchd 那次跑的常态**（`install_arxiv_pull.py`
    生成的 plist 只有在装了的时候显式给了 `--embed-url` 才带这个变量）。
    ⇒ 配上 `llm.embed_url` 之后，**app 那两条路**（`AppContext.__init__`
      与 `server.py` 的 `lifespan`）都读到了配置，而**脚本这条路读不到** ——
      结果是「用户在 app 里配好了，夜间任务却仍在打 11434」。

    ⚠ 这是本项目**连续第四次**栽在同一个根因上
      （「我验过的那条路有 ⇒ 我以为所有路都有」）：
      ① 配置桥只接了一条入口 → ② 补了 arXiv 没回头查 incremental
      → ③ 补了 incremental，没查**脚本**。

    ⇒ 所以这里回落**配置那一格**，而不是静默什么都不做。

    抽成命名函数（而不是内联在 main）是为了**可测**：main 要联网，
    而本仓库判据惯例是直接测辅助函数。
    """
    import os as _os
    if not embed_url:
        # 回落顺序：已有环境变量 > 配置里的 `llm.embed_url` > 什么都不做
        # （什么都不做 = 下游回落到 localhost:11434，那是个已知的坑）
        if _os.environ.get("PAPER_EMBED_URL"):
            _log("   embedding 端点：%s（来自环境变量）"
                 % _os.environ["PAPER_EMBED_URL"])
            return
        from app.backend.config import apply_embed_url_env
        try:
            _cfg_url = apply_embed_url_env()
        except Exception as e:      # 脚本不该因为读配置失败而起不来
            _log("   ⚠ 读配置里的 embedding 端点失败（%s: %s）；"
                 "沿用默认（localhost:11434，多半不通）"
                 % (type(e).__name__, e))
            return
        if _cfg_url:
            _log("   embedding 端点：%s（来自配置 llm.embed_url；"
                 "未传 --embed-url）" % _cfg_url)
        else:
            # ⚠ 刻意**说破**：默认 11434 在本机没人听 ⇒ 这一轮会静默降级为纯全文索引
            _log("   ⚠ 未传 --embed-url 且配置里也没有 llm.embed_url"
                 "⇒ 沿用默认 localhost:11434（多半不通）"
                 "，这一轮会静默降级为纯全文索引")
        return
    env_url = _os.environ.get("PAPER_EMBED_URL", "")
    if env_url and env_url.rstrip("/") != embed_url.rstrip("/"):
        _log("   ⚠ --embed-url(%s) 与环境变量 PAPER_EMBED_URL(%s) 不一致；"
             "以 --embed-url 为准并覆写环境变量（否则入库侧会用错端点）"
             % (embed_url, env_url))
    _os.environ["PAPER_EMBED_URL"] = embed_url


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="", help="目标库（默认 <data_root>/papers.db）")
    ap.add_argument("--queries", nargs="*", default=None,
                    help="指定检索式；不给就从库里的领域标签反推")
    ap.add_argument("--max-results", type=int, default=20,
                    help="**每条检索式**取几篇（默认 20）"
                         "——⚠⚠ **不是「整轮多少篇」**"
                         "（`skills/research/arxiv_daily.py:491` 在每条检索式的循环里"
                         "把它当单条上限用）。"
                         "⇒ 整轮上限 = `--max-results` × `--max-subs`："
                         "默认 20 × 8 = **最多 160 篇**（去重后可能更少）。"
                         "⚠ 代价是**乘在全文腿上**：每篇 3s 硬间隔，"
                         "160 篇 ⇒ 全文那一段最坏 **8 分钟**；"
                         "想压住就同时给 `--max-fulltext`（它是**整轮**上限）。"
                         "⚠⚠ 2026-10-15 实测：默认参数那一轮全文下到 45+ 篇"
                         "仍在涨（8 条检索式各 20 篇，去重后）。")
    ap.add_argument("--max-subs", type=int, default=8,
                    help="最多派生几条检索式（默认 8）。"
                         "⚠⚠ **排序键第一项是「最近服务过没有」，篇数只是并列时的 tie-break**"
                         "（`db/arxiv_pull.py::_prio`），"
                         "所以稳定运行下薄方向不会被饿死。"
                         "⚠ 调大有代价：方向越多，夜里拉的论文越多；"
                         "想让轮转一次覆盖全部方向就调到 14（= FIELD_RULES 的条数）。"
                         "⚠ **想知道各方向现在多少篇，跑 `--dry-run`**"
                         "（它会逐条打印「← 库中 <label> 类 N 篇」，"
                         "⚠ 而这里**不能**再硬编码那个数：2026-10-07 写死的"
                         "「activation_steering 151 篇」到 2026-10-15 已经变成 148")
    ap.add_argument("--max-fulltext", type=int, default=None,
                    help="最多下几篇全文（默认全下；3s/篇，设小点省时间）。"
                         "⚠ 这是**整轮**上限（`fetch_fulltexts` 拿的是去重后的合集），"
                         "与 `--max-results` 的「每条检索式」口径不同 ——"
                         "要压住夜里的墙钟时间，调这个比调 `--max-results` 直接")
    ap.add_argument("--no-fulltext", action="store_true")
    ap.add_argument("--fulltext-root", default="",
                    help="全文落地目录（默认 <data_root>/papers）。"
                         "试跑时指向临时目录 —— 否则会在用户库里留下"
                         "没有论文行的孤儿 .txt，而 doctor 只逐篇核对"
                         "papers 行，查不出孤儿")
    ap.add_argument("--no-embed", action="store_true",
                    help="不算向量（ollama 没起时本来也会自动降级）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印检索式与来源统计，不联网、不写库")
    ap.add_argument("--if-due", action="store_true",
                    help="距上次成功不足 --min-hours 就不跑，直接退出 0。"
                         "launchd 靠它补跑：StartCalendarInterval 在机器"
                         "关着的那个点**不会**补，RunAtLoad 又只在登录时触发一次")
    ap.add_argument("--min-hours", type=float, default=20.0,
                    help="--if-due 的间隔阈值（默认 20 小时，略短于一天，"
                         "容忍一次失败）")
    ap.add_argument("--state", default="", help="状态文件（默认 <data_root>/arxiv_pull_state.json）")
    ap.add_argument("--rel-threshold", type=float, default=None,
                    help="相关性门槛的**绝对余弦阈值**（默认不设=不把关）。"
                         "⚠ 2026-10-07 实测这个信号分辨力不足"
                         "（真库 0.356–0.552 vs 无关 0.389–0.411，两分布重叠），"
                         "调低它只是换一种误杀。"
                         "⚠⚠⚠ **也别改用 --rel-relative**：2026-10-14 实测"
                         "那条路同样是恒绿的闸（见下）")
    ap.add_argument("--rel-relative", type=float, default=None,
                    help="相对口径：拿库里的 arXiv 论文当正样本，"
                         "取它们相似度的该分位数当门槛。0.2 = 比正样本里"
                         "最低的 20%% 还差就拒。**换模型时门槛自动跟着变。**"
                         "⚠⚠⚠ 2026-10-14 实测**它同样不把关**：0.2 档算出的"
                         "门槛 0.4424 低于离题/同主题两个分布的最小值"
                         "（0.461/0.462），**实测拦截率 0%%**。"
                         "两个参数都别当成把关手段；夜里要真拦请换信号")
    ap.add_argument("--embed-url", default="",
                    help="embedding 端点（默认读 PAPER_EMBED_URL）")
    ap.add_argument("--json", action="store_true", help="输出机器可读的 JSON 报告")
    args = ap.parse_args()

    try:
        db_path = _resolve_db(args)
    except (FileNotFoundError, OSError) as e:
        _log("✗ %s" % e)
        return 1

    if args.if_due and not _due(args, db_path):
        _log("未到时间，本次不跑")
        return 0

    # ⚠ 全文默认落在**目标库旁边**，不是数据根（`_fulltext_root` 有实测记录）。
    args.fulltext_root = _fulltext_root(args, db_path)

    try:
        conn = connect(db_path)
    except Exception as e:                              # noqa: BLE001
        _log("✗ 打开论文库失败：%s: %s" % (type(e).__name__, e))
        return 1

    direction_versions = {}
    if args.queries:
        sub = {"name": "cli", "keywords": list(args.queries), "categories": [],
               "max_results": args.max_results}
        derived, skipped, note = [], [], ""
        # ⚠ 手工指定检索式时**不动轮转游标**：那不是「库派生」的一轮，
        #   混进去会让游标记上一批与派生无关的标签。
        served = []
    else:
        # ⚠ 状态要在**派生之前**读：轮转游标在里面（`served_labels`）。
        #   读晚了就等于没轮转 —— 那正是「键存在 ≠ 机制生效」的老坑：
        #   状态记了游标，但派生时没喂进去，照样饿死。
        state_path = _state_path(args.state)
        st0 = _read_state(state_path)
        from core.directions import active_profiles
        profiles = active_profiles()
        if profiles:
            info = queries_from_directions(profiles, max_subs=args.max_subs,
                                           recently_served=st0.get('served_labels'))
            direction_versions = {p['project_id']: p['version'] for p in profiles}
        else:
            info = queries_from_library(
                conn, max_subs=args.max_subs,
                recently_served=st0.get("served_labels"))
        sub = info["subscription"]
        sub["max_results"] = args.max_results
        derived, skipped, note = info["derived"], info["skipped"], info.get("note", "")
        served = [d["label"] for d in derived]
        # ⚠ 规则与词表对不上的那批要单独说 —— 那是**要改代码**的病因，
        #   与「篇数不够」（等数据涨上来就好）不是一回事。
        #   2026-10-07 那次 12 条规则全废，却因为 0 命中被 `if n:` 跳过，
        #   skipped 里一条记录都没有 ⇒ 表面上「只是没数据」。
        for m in info.get("missing") or []:
            _log("   ⚠️ 规则失效：%s（%s）—— 库里的词表没有这个标签"
                 % (m.get("label"), m.get("axis")))

    _log("订阅：%s（%d 条检索式）" % (sub["name"], len(sub["keywords"])))
    for q in sub["keywords"]:
        _log("   · %s" % q)
    for d in derived:
        _log("   ← 库中 %s 类 %d 篇" % (d["label"], d["count"]))
    for s in skipped:
        _log("   ⚠ 跳过 %s（%d 篇）：%s" % (s["label"], s["count"], s["reason"]))
    # ⚠ 轮转必须**出声**。修好之前那 5 个方向每轮都被静默跳过，
    #   唯一痕迹是 skipped 里一行「按篇数排在后面」——没人会读第二遍日志。
    rot = (info.get("rotation") if not args.queries else None) or {}
    if rot.get("history"):
        _log("   ↻ 轮转：上轮服务 %s · 本轮让位 %s · 本轮上位 %s"
             % ("/".join(rot["history"][:args.max_subs]),
                "/".join(rot.get("displaced_by_rotation") or []) or "无",
                "/".join(rot.get("promoted_by_rotation") or []) or "无"))
    if note:
        _log("   注：%s" % note)

    if args.dry_run:
        _log("dry-run：不联网、不写库")
        if args.json:
            print(json.dumps({"subscription": sub, "derived": derived,
                              "skipped": skipped, "note": note,
                              "rotation": rot or {}},
                             ensure_ascii=False, indent=2))
        return 0

    t0 = time.time()
    _log("开始拉取…")

    # ── 相关性门槛（可选，默认关）────────────────────────────────
    # ⚠ 默认**关**，因为 2026-10-07 实测「标题+摘要的余弦」分辨力不足
    #   （真库 arXiv 论文 0.356–0.552 vs 事故那批无关论文 0.389–0.411，
    #    两分布几乎重叠）⇒ 绝对阈值不可用。
    # ⚠⚠⚠ 2026-10-14 补测：**相对口径也不可用**（0.2 档门槛 0.4424，
    #   低于离题/同主题两个分布的最小值 0.461/0.462，实测拦截率 0%）
    #   ⇒ 两个参数都留着，但**都别当成把关手段**；它们保留是因为
    #   「用户明确要求开一道」时至少要真开、并把实测警告打出来。
    gate = None
    # ⚠⚠ 2026-10-07 修：**`--embed-url` 必须同时喂「门槛」和「逐篇打分」两处**。
    #   实测踩到：只把 `--embed-url` 喂给 `build_relevance_gate`（算阈值），
    #   而逐篇入库打分走 `indexer/pipeline.py` 的 `resolve_embed_url()`
    #   ——它读的是 **`PAPER_EMBED_URL` 环境变量**，没设就回落
    #   `http://localhost:11434`（本机没这个服务）⇒
    #   **门槛用 :11450 算阈值、逐篇打分却连 :11434 失败 → 静默降级
    #   为纯全文索引、0 篇被拒**（端到端实测：3 篇全入库）。
    #   ⇒ 同一个「embedding 端点」两个配置源 = 同一概念两处各说各话。
    #   现在 CLI 传入即贯通到环境变量，让 pipeline 与门槛共用同一端点。
    _propagate_embed_url(args.embed_url)
    if args.rel_threshold is not None or args.rel_relative is not None:
        from scripts.papers.relevance_gate import build_relevance_gate
        samples = []
        if args.rel_relative is not None:
            # 正样本 = 库里已有的 arXiv 论文的「标题+摘要」
            try:
                samples = [("\n".join(x for x in (t, a) if x)).strip()
                           for t, a in conn.execute(
                               "SELECT title, abstract FROM papers "
                               "WHERE source='arxiv' "
                               "AND LENGTH(COALESCE(abstract,''))>100 "
                               "ORDER BY id DESC LIMIT 40")]
            except Exception as e:                          # noqa: BLE001
                _log("   ⚠ 取正样本失败：%s: %s" % (type(e).__name__, e))
        gate, ginfo = build_relevance_gate(
            args.embed_url, list(sub["keywords"]),
            threshold=args.rel_threshold, relative=args.rel_relative,
            positive_samples=samples)
        if gate is None:
            _log("   ⚠ 相关性门槛**没开**：%s" % ginfo.get("why"))
            _log("   ⇒ 本次照常入库（检索式退化会原样入库）")
        else:
            _log("   相关性门槛：已开 · 阈值 %.3f · 端点 %s"
                 % (ginfo["threshold"], ginfo.get("endpoint")))
            if ginfo.get("why"):
                _log("   ⚠ %s" % ginfo["why"])

    report = run_pull(
        conn, sub,
        download_fulltext=not args.no_fulltext,
        fulltext_limit=args.max_fulltext,
        embed=not args.no_embed,
        dest_root=Path(args.fulltext_root) if args.fulltext_root else None,
        relevance=gate,
        # CLI 与 app 共用同一套后处理语义：入库后只对本轮 id 打标。
        post_ingest=lambda c, ids: apply_tags(c, ids, apply=True),
        progress=lambda i, ok, bad: _log("   全文 [%d] 成功 %d · 失败 %d" % (i, ok, bad)),
    )
    dt = time.time() - t0

    _log("检索命中 %d 篇 · 入库新增 %d · 更新 %d · chunk %d · 跳过 %d（%.1fs）"
         % (report["fetched"], report["ingest"].get("papers", 0),
            report["ingest"].get("updated", 0), report["ingest"].get("chunks", 0),
            report["ingest"].get("skipped", 0), dt))
    if report.get("fulltext"):
        f = report["fulltext"]
        _log("全文：新下 %d · 命中缓存 %d · 失败 %d"
             % (f.get("downloaded", 0), f.get("cached", 0), f.get("failed", 0)))
    post = report.get("post_ingest") or {}
    if post.get("state") == "ok":
        _log("打标：本批 %d 篇（%d 篇有标签）"
             % (post.get("papers", 0), post.get("tagged", 0)))
    elif post.get("state") in ("unavailable", "error"):
        _log("⚠ 自动打标未执行：%s" % (post.get("reason") or "原因未给出"))
    # ⚠ 被拒的必须**逐条打出来**：只报「入库 N 篇」会让人以为
    #   「抓到的就这些」，而实际是「抓到了但有一半被门槛挡了」。
    for r in (report.get("rejected") or [])[:20]:
        if r.get("kept"):
            _log("   ⚠ 放行（门槛异常）：%s —— %s"
                 % (r.get("arxiv_id"), r.get("reason")))
        else:
            _log("   🚫 未入库：%s —— %s"
                 % (r.get("arxiv_id"), r.get("reason")))
    n_rej = len(report.get("rejected") or [])
    if n_rej > 20:
        _log("   ⚠ 另有 %d 条未逐条打印（加 --json 看全部）" % (n_rej - 20))
    for n in (report.get("notes") or []):
        _log("   ⚠ %s" % n)
    for e in report["errors"][:20]:
        _log("⚠ %s" % e)
    if len(report["errors"]) > 20:
        _log("⚠ 另有 %d 条问题未逐条打印（加 --json 看全部）"
             % (len(report["errors"]) - 20))

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))

    state_path = _state_path(args.state)
    state = _state_update(_read_state(state_path), report, db_path, served=served)
    if direction_versions:
        state['direction_versions'] = direction_versions
    elif not args.queries:
        state.pop('direction_versions', None)
    _write_state(state_path, state)

    if not report["ok"]:
        _log("✗ 本次拉取未成功")
        return 1
    _log("✅ 完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
