# 拉取状态与「当前这个库」的绑定（2026-10-21 第十七轮）

> ⚠⚠ **这份文档回答一个问题**：界面上「今天新来了什么」那一格，
> **说的是不是我们正在用的这个库**。
> ⚖ 答案不是「是」，也不是「不是」—— **要看四档判决**。
> ⚗ 判据只有**一份**：`core/pull_state.py`；三个消费方都走它。

---

## 1. 结论

拉取状态文件 `memory_store/arxiv_pull_state.json` 是**共享**的：
夜间任务（`scripts/arxiv_pull.py`）、面板（`app/backend/arxiv_pull_api.py`）、
试跑都写它 ⇒ **一次对着别的库的运行会把生产面板的「上次拉取」覆盖掉。**

⚠⚠ 2026-10-21 实测踩到的不是「另一个库」，而是**更隐蔽的一档**：

| | 说的库 | 那个库现在 |
|---|---|---|
| 实测那一次 | `/Users/zr/assistant/memory_store/papers.db` | **不存在** |

⇒ 只比路径会**判绿**（`state.db` 与当前路径**逐字相同**）
⇒ ⇒ 判决必须多一维：**那个库现在还在不在**。

### 四档判决（`core/pull_state.binding`）

| 判决 | 含义 | 界面/体检该怎么说 |
|---|---|---|
| `ok` | 记的就是当前这个库，且它还在 | 正常，不多嘴 |
| `other_db` | 记的是**另一个库** | 「这条记录说的是另一个库」 |
| `missing_db` | 记的是当前这个库，但**那个路径现在不存在** | 「它说的那个库现在不在了」 |
| `unknown_db` | **没记**是哪个库 | 「这条记录没说是哪个库」 |

⚠⚠ **「不知道」⛔ 不许说成「另一个库」** ——
「另一个库」是一个**关于事实的断言**，报它就是**编造**。

⚖⚖ 而「路径对得上」**也不够**（§3.3）：体检自己会把那个空库建出来
⇒ 存在性被洗白 ⇒ 还要问一句**「状态说入库 N 篇，库里到底有几篇？」**。

---

## 2. 实测证据（可复核）

### 2.1 状态文件记着什么

```bash
.venv/bin/python -c "
import json; st=json.load(open('memory_store/arxiv_pull_state.json'))
print({k: st.get(k) for k in ('last_new','db','last_run','last_result','last_fulltext')})"
```

实测输出（2026-10-21 18:49）：

```
last_new    = 59
db          = /Users/zr/assistant/memory_store/papers.db
last_run    = 1792575037.79   → 2026-10-21 17:30:37
last_result = ok
last_fulltext = {attempted: 59, downloaded: 0, cached: 0, failed: 59}
```

⇒ 「上次拉取成功入库 59 篇」——**这是面板当时显示的内容**。

### 2.2 那 59 篇现在在哪儿

```bash
.venv/bin/python -c "
import sqlite3
c=sqlite3.connect('.cache/fake-db-bak/papers.db')
print(c.execute('select count(*) from papers').fetchone()[0])
print(c.execute('select min(added_at), max(added_at) from papers').fetchone())"
```

实测输出：**59 篇**，`added_at` 全部 = `2026-10-21 09:30:37`（UTC）
= **本地 17:30:37** ⇒ 与状态写入的 `last_run` **同一刻**。

⇒ 而**状态记的那个路径现在不存在**：

```bash
ls memory_store/     # 只有 arxiv_pull_state.json / papers/ / profiles/ …，没有 papers.db
```

### 2.3 时间线（三个独立时刻互相咬合）

| 时刻 | 事件 | 怎么测的 |
|---|---|---|
| 17:17:10 | 那个库被创建 | `stat -f %SB .cache/fake-db-bak/papers.db` |
| 17:18:11 | `memory_store/papers/` 诞生 ⇒ 那是那轮的**全文根**（`_fulltext_root` = `db_path.parent/"papers"`）⇒ **那轮的 `db_path` 就在 `memory_store/`** | `stat -f %SB memory_store/papers` |
| 17:30:37 | 59 行入库 + 状态写入 | `added_at` 与 `last_run` 同一刻 |

⇒ ⇒ **跑的时候库在 `memory_store/papers.db`，跑完之后它被搬走了**
（诞生时间 17:17:10 **早于**入库时刻 ⇒ 是同一批数据被搬，不是两批）。

⚠⚠ **推论（这一条是本轮最重要的）**：
**面板 ③ 当时说「入库 59 篇」，而那 59 篇现在不在它说的那个库里，
且它说的那个库现在压根不存在。**

### 2.4 现在判决是什么

```bash
.venv/bin/python -c "
import json; from core import pull_state
st=json.load(open('memory_store/arxiv_pull_state.json'))
print(pull_state.binding(st, pull_state.current_db_path()))"
```

实测输出：

```
verdict = missing_db
same    = True      ← 路径确实是同一个（所以只比路径抓不到）
exists  = False     ← 那个库已经不在了
reason  = 这条记录指向的库现在不存在（…/memory_store/papers.db）⇒ 那次入库的论文无法在当前库里核实
```

---

## 3. 判据只有一份

| 消费方 | 位置 | 用它做什么 |
|---|---|---|
| **调度**（该不该跑） | `scripts/arxiv_pull.py::_due_verdict` | 库对不上 ⇒ 该跑（**身份**这一道闸，不多不少，见 §3.2） |
| **面板 ③**（上次拉取） | `app/backend/arxiv_pull_api.py::_last_run_view` | 把四档判决原样交给前端 ⇒ 前端只负责**说出来**，⛔ 不自己猜 |
| **体检**（日更跑没跑） | `scripts/doctor_papers.py::_pull_state` | 判决作为**附加子句**说出来；`other_db`/`missing_db` 时 ⛔ **不判漏跑**（拿别的库的记录判当前库的漏跑 = 张冠李戴） |
| **哪个库是当前库** | `core/pull_state.current_db_path()` | `app/backend/library.py::db_path()` 已改为**委托**它 ⇒ 面板看的库与体检看的库**不再可能不是同一个** |
| **那次入库还在不在库里** | `core/pull_state.content_check` | 面板 ③ 与体检都拿它说「那次入库的论文不在这个库里」；⛔ 读不出篇数时**不给结论**（不许折成 0） |

### 3.2 ⚠⚠ 为什么调度层**没有**「那个库不在了 ⇒ 该跑」那道闸

⚠⚠ **这条是本轮加过又撤掉的**（2026-10-21），记在这里是为了**免得下一个会话又加回去**。

**当时的动机**：实测那次的状态说「5 小时前成功入库 59 篇」，
而那个库**已经被搬走** ⇒ 那次成功**名存实亡** ⇒ 拿它压住调度 = 让真库继续空着。

**撤掉的原因**（实测打破了既有判据）：

| 判据 | 红的原因 |
|---|---|
| `tests/scripts/test_install_arxiv_pull.py::test_D3_才过5小时_status必须说还早` | 目标库路径在夹具里**根本没被创建** ⇒ 新闸恒真 ⇒ 「5 小时前成功过」被判成「该跑」 |
| `tests/scripts/test_arxiv_pull_identity.py::test_S5_ifdue认同一个库的成功时间` | 同上 |

⇒ 病根是**把两件事混成了一件**：

| | 问的问题 | 归谁 |
|---|---|---|
| **调度时钟** | 「上次成功**够不够新鲜**」（`last_ok` + `--min-hours`） | 调度层 |
| **真相** | 「那条记录说的东西**还在不在**」 | 面板 ③ 与体检 |

⇒ 「那个库不见了」属于**后者** ⇒ 照实说的地方是面板 ③ 与体检，
**不是**调度 ⇒ ⇒ 调度这边只留**身份**这一道闸。

⚖ 顺带说明了为什么「那个库不见了」**不紧急**：
下一次拉取会 `connect()` 重建那个库（≤ `--min-hours` 之内自动补上），
而面板 ③ 与体检**当场就说清楚**了 ⇒ 用户看得见，不必靠调度抢跑。

⚠⚠ 判据把这条边界**钉住了**：
`tests/core/test_pull_state_binding.py::test_调度_那个库不在了也不改时钟_那是面板与体检的事`。

### 3.1 全文/摘要的拆分（面板第 ① 件要的那一档）

`body_split(st)` 有**两个来源**：

- `last_body_split` —— 面板自己那轮写的 ⇒ **最准**
- `last_fulltext` —— 夜间任务写的（`attempted`/`downloaded`/`cached`/`failed`）⇒ 兜底

⚖ 兜底口径：`有全文 = downloaded + cached`；`只有摘要 = 入库篇数 − 有全文`。

⚠⚠ **「没跑过」⛔ 不许折成 0**（「跑了但全失败」是两件事）：
`last_fulltext` 缺失或为空 dict ⇒ **不给拆分**（界面说「后端未报告全文篇数」）。

⚖ **分母（入库篇数）未知 ⇒ 也不给拆分**（报「只有摘要 0 篇」是编数）。

⇒ 实测那份状态现在能算出：**有全文 0 篇 / 仅摘要 59 篇**
（`downloaded=0, cached=0, failed=59`）—— 这正是面板此前**说不出来**的那一档。

### 3.3 ⚠⚠⚠ 「那个库在不在」**不够** —— 体检会把自己的副作用洗白

⚠⚠ **这是本轮第二处实测撞出来的坑，比第一处更隐蔽。**

`sqlite3.connect(path)` 对**不存在的**路径会**新建一个空库** ⇒
体检（`_db_stats`）一跑，`memory_store/papers.db` 就**存在了**（0.1 MB / 0 篇）
⇒ ⇒ **「那个库不见了」这件事被体检自己的副作用洗白成「库在，只是空的」**
⇒ ⇒ 存在性检查**判不准**。

⚖ ⇒ 改成问一个**不会被副作用改掉**的问题：
**「状态说入库 N 篇，当前这个库里到底有几篇？」**（`core/pull_state.content_check`）

| 状态说的 | 库里实际 | 结论 |
|---|---|---|
| N > 0 | **0 篇** | ⚠ `contradiction`（**那次入库不在这个库里**） |
| N > 0 | ≥ N 篇 | `consistent` |
| N > 0 | 0 < 篇数 < N | ⛔ `None`（那个库可能重建过 ⇒ 说不「不一致」是**过度断言**） |
| N = 0 / 没说 | 任意 | ⛔ `None` |
| 读不出篇数 | — | ⛔ `None`（「不知道」⛔ 不许折成 0） |

⚠⚠ **API 侧必须 `mode=ro` 只读打开**（`app/backend/arxiv_pull_api.py::_library_paper_count`）：
普通 `sqlite3.connect` 会**新建**空库 ⇒ 状态接口跑一次就把「库不见了」洗白了
⇒ ⇒ 面板自己也不能造出那个空库。

### 3.4 体检层现在怎么说（实测）

```bash
.venv/bin/python scripts/doctor_papers.py
```

⚠⚠ **改之前**（假绿灯）：

```
  ✓ 日更正常：上次成功 2026-10-21 17:30:37（1.6 小时前，那次新增 59 篇）
```

⚠ **改之后**（同一个状态文件）：

```
  ⚠⚠ **日更状态不可信**：state 记的库**现在不存在**（…/memory_store/papers.db）⇒ 那次入库无法在当前库里核实
      上次成功 2026-10-21 17:30:37（1.7 小时前）—— 但**那条记录说的不是当前这个库的入库**
      ⇒ 这一项**查不到对不对**不是「没问题」。手动跑一次 `scripts/arxiv_pull.py --if-due` 就会重新生成它。
```

⇒ 而「库在、但是空的」那一档（内容核对生效）：

```
  ⚠⚠ **日更状态不可信**：state 说入库 59 篇，但当前这个库里**一篇都没有** ⇒ 那次入库的论文不在这个库里
      上次成功 2026-10-21 17:30:37（1.7 小时前）—— 记录说的**就是这个库**，但**那次入库的论文不在里面**
```

⚠⚠ **顺带治掉的一类病**：判决**算出来了却没人读** = 另一种假绿灯
⇒ 打印处原来只读 `hours_since` / `stale`，**从不读 `reason`**
⇒ ⇒ 现在判决不对时**不许**再印「✓ 日更正常」。

### 3.5 ⚖⚖ 与既有判据撞车时的**裁定**（两条，别再重犯）

本轮加判决时，有**两处**与仓里既有的判据/纪律直接冲突。
⚖ 裁定的原则：**既有、已跟踪、且守着另一条真缺陷的判据优先**；
新判据要么让位，要么把**两件事**分开。

| # | 冲突 | 裁定 | 依据 |
|---|---|---|---|
| ① | 调度层要不要加「那个库不在了 ⇒ 该跑」 | ⛔ **不加** | 加了会打红 `test_install_arxiv_pull.py::test_D3` 与 `test_arxiv_pull_identity.py::test_S5`（守的是 `status` 那句「还早 15 小时」）⇒ 调度只留**身份**一道闸（§3.2） |
| ② | 体检层「记录说的是别的库」时要不要**取消**漏跑判断 | ⚠️ **不取消**：绑定问题只作**附加子句**，时钟照判 | 取消会打红 `test_arxiv_pull_rotation_state.py::test_T7`（**已跟踪**，守的是「失败运行不能把漏跑检测变绿」）⇒ 而且那个时钟是**调度健康度**；状态文件是**共享**的（对着别的库跑一次会覆盖状态 ⇒ 当前库的拉取被藏起来）⇒ **这时更该报警** |

⚠⚠ ② 意味着：**绑定不对时，体检照常报漏跑，并额外说清「这条记录说的不是当前这个库」**
⇒ 所以「另一个库」这一档**不再**让 `stale` 变成 `None`。

⚖✅ **2026-10-22 用户拍板**：② **维持「不取消」**（时钟照判 + 附加子句）
⇒ ⇒ 这是**已定的事**，不再是两个并发会话各持一种说法
⇒ ⇒ **零代码改动**（现在的实现就是这个）⇒ **判据不动**（`test_T7` 保持绿）
⇒ ⚠ **另一条路（`other_db ⇒ stale=None`）就此关闭** —— 除非有人先证明
T7 守的那条缺陷（失败运行把漏跑检测变绿）在 `other_db` 下不成立，
否则改它就是**把一条已跟踪的判据弄红**。
⇒ 📌 记进账本 `docs/knowledge/ledger.md` §3.3（T7 那一条）。

⚖ **两处的共同教训**：**别用一个判据去回答两个问题** ——
「那个库还在不在」（真相）与「上次成功够不够新鲜」（时钟）是两件事。

---

## 4. 判据在哪 / 怎么跑

| 文件 | 钉的是什么 | 跑法 |
|---|---|---|
| `tests/core/test_pull_state_binding.py` | 四档判决 + 内容核对 + 三个消费方（20 条） | `.venv/bin/python -m pytest tests/core/test_pull_state_binding.py -q` |
| `tests/core/test_pull_state_binding_mutants.py` | **变异台**：7 个变异体，逐个证明上面那份会红 | `.venv/bin/python -m pytest tests/core/test_pull_state_binding_mutants.py -q` |
| `tests/core/pull_state_mutant_plugin.py` | 变异体本身（子进程里替换模块属性） | 被上一份调用 |
| `app/frontend/tests/papers_pull_binding_truth.test.mjs` | 前端四档文案 + 内容核对（8 条） | `node --test app/frontend/tests/papers_pull_binding_truth.test.mjs` |
| `tests/core/test_pull_state.py` | 同族判据（三态 / `body_split` 两个来源 / 三个消费方同尺） | `.venv/bin/python -m pytest tests/core/test_pull_state.py -q` |

### 4.1 ⚠⚠ 变异台为什么用「子进程打补丁」而不是「原地改源码」

仓里既有的变异台（`tests/scripts/test_install_arxiv_pull_mutation_guard.py`）
是**原地改生产源码 + `.bak` 还原**的。
⚠⚠ 但这个工作区**有同事在并行改动** ⇒ 原地改源码有两个真实风险：

1. 同事在变异窗口内读了源码 ⇒ 看到一份**不存在的**产品行为
2. 同事在变异窗口内改了同一个文件 ⇒ 还原时**覆盖掉他的改动**（⚠ 最坏）

⇒ 这里改成：**在子进程里替换 `core/pull_state` 的模块属性**
⇒ **一个文件都不碰**，变异态只活在子进程里，父进程（同事的会话）完全不受影响。

⚖ 判别式：**变异台要证明的是「判据会红」，不是「源码被改过」**
⇒ 达成同一目的、且不伤人的办法，就用这一种。

⚠ 台架还**点名**要求：期望红的那条用例必须出现在 `FAILED` 名单里
（只断言 `code != 0` 时，「因为别的原因红了」也会被算作通过）。

---

## 5. 仍然欠着的（本轮没做、也做不到的）

| 债 | 为什么这轮做不了 |
|---|---|
| **真库不在本机**（账本 D19）⇒ 这套判据只验到「状态与库的关系」，**没在真库上验过日更** | 真库在 `zju-53:/data/zju-130/zhourui/fts_r8/papers.db`（4.96 GB 副本已拉到 `.runtime/papers_copy.db`）⇒ 但**生产状态文件指向的是本机的 `memory_store/papers.db`** ⇒ 两边对不上 |
| **夜间 launchd 任务未安装**（`~/Library/LaunchAgents` 只有 `ai.hermes.gateway.plist`）⇒ 面板 ③ 在生产上**没有常驻执行者** | 需要用户手动 `install_arxiv_pull.py install`（沙箱里 `launchctl bootstrap` 是 EIO） |
| **全文腿仍缺依赖**（实测那次 `failed: 59/59`，全是「缺 PyMuPDF」）⇒ 本机已装 `pymupdf 1.28.2`，但**那次运行是在装之前** | 需要真的再跑一轮夜间任务才能看到新数字 ⇒ 依赖上面那条 launchd |
| `last_ok` / `last_result` **没动** | 它们是**调度时钟**；改它们会让「缺依赖 ⇒ 永远重跑」的方向错 ⇒ 本轮另立 `db_binding` / `body_split` 说实话，不动时钟 |

⚠⚠ **一句提醒**：本轮修的是「**面板不再说假话**」，
**不是**「面板从此有真话可说」—— 上表那三条不解决，③ 那一格仍然会长期显示
「上次拉取：……（指向的库现在不存在）」。

---

## 6. 交接时该先看哪三条

1. `core/pull_state.py` 的 **`binding()` 四档 + `content_check()`** —— 判据本体
2. `tests/core/test_pull_state_binding_mutants.py` 的 **`EXPECTED` 表** ——
   每条变异该打红哪条判据（人读台架输出时对照）
3. §2 的**三个时刻**（17:17:10 / 17:18:11 / 17:30:37）—— 那是本轮全部推论的证据

---

## 7. 附录：这一轮的红灯里，哪些**不是**本轮造成的

⚠⚠ 本机**没有真库**（账本 D19）⇒ 有些判据**必然红**。记在这儿，免得下一个会话去追：

| 红灯 | 为什么 |
|---|---|
| `tests/app/test_paper_fulltext_cleaning.py`（5 条） | 判据要读**真库那份抽取件**（`memory_store/papers/2608.06161v1.txt`）⇒ 本机没有 |
| `tests/app/test_latex_citations.py`（2 条） | 同族（要真库的 `.tex`） |
| `tests/scripts/test_probe_pmlr_readiness.py::test_x6` | 要真库 |
| `tests/scripts/test_probe_vector_leg.py::test_V4`、`test_rechunk_fulltext.py::test_dryrun不写库` | 要 `memory_store/papers.db` **存在** ⇒ 本机没有 |
| `tests/scripts/test_backfill_store_dtype.py::test_D4`、`tests/core/test_embed_codec.py`（2 条） | 要 `numpy`（本机没装） |
| `tests/repo_hygiene/test_tests_dont_write_real_library.py`（2 条） | 真库不在 ⇒ 前置不成立 |
| `tests/repo_hygiene/test_md_links.py` | `README.md` / `ROADMAP.md` → `plans/…`（`plans/` 不入 git）⇒ **既有**断链 |

⚠ **另有 10 条 `tests/app/test_workflow_warning_visible.py` 会因为**本机没有 `node`** 而红
⇒ 装了 node 就绿（`.runtime/node-v22.14.0-darwin-arm64/bin/node`，
⚠ node 是我下载到 `.runtime/` 的，**没进 git** ⇒ 换机要重下）。

⚖ **真库到位后必须重跑的**：`tests/app` / `tests/scripts` / `tests/repo_hygiene` 三组，
且**先看基线再谈「新增失败」**。
