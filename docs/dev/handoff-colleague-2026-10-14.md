# 交接说明：我在 2026-10-13 ~ 10-15 的改动，以及与你未提交改动相关的发现

> 写给**正在这个仓库里并行改代码的同事**。
> 我没有碰你任何一处未提交改动；这份文档只说三件事：
> ① 与你正在改的文件直接相关的发现；② 我改了什么；③ 我没做什么。
>
> **目录**：§1 `library.py` 注释与实测不符 ｜ §2 References 块占向量腿名额（查询期排除已实测）
> ｜ §3 抓取第 12 条规则逐条放宽 ｜ §4 `last_fulltext` 新键 ｜ §5 我没做的事
> ｜ §6 仍然阻塞的两件事 ｜ §7 你的 `chat.py` 每条查询付 11 秒
> ｜ §8 `_matched_exactly` 每条查询 10 次（cProfile）
> ｜ **§9 它的修法 + 三臂确定性台账（本轮新增，含一个已证伪的方向）** ｜ §10 我在别的文件上做了什么

---

## 0. 先说边界：你的未提交改动我一个都没碰

截至 **2026-10-14 22:4x** 的快照，`git status` 里你的改动是：

* **48 个已跟踪文件被修改**（其中 **27 个是 `dist/` 构建产物**，
  真正的手写代码是 21 个）；
* **52 个未跟踪的新文件**（`AGENTS.md` / `core/papertext.py` / `digests/` /
  一批前端测试等）；
* 根目录还有 `p.db` / `p.db-wal` / `p.db-shm` / `papers.db` 四个未跟踪的库文件
  （时间戳 10-07 与 10-12，**不是我建的**，但看起来是遗留物，你可能想清一下）。

我全程遵守共享工作区的规矩：

* **不使用** `git add -A` / `git add <目录>`，只按显式路径逐文件暂存；
* 提交前后都回读 `git diff --cached --name-only` 与 `git show --name-only`；
* **凡是发现与你改动同文件的地方，一律绕开**（下面 §2 就是因此没做的）。

⚠ 一处需要你知道的**险情**（已排除，但请你知道）：
我在跑变异自证时会**原地覆写** `db/arxiv_pull.py` 几分钟后还原。
事后核对过：那个文件上**只有我这一轮的 1 个 hunk**，`skills/arxiv_search.py` **零删除**，
**没有覆盖你的任何编辑**。但这个操作本身是有风险的 —— 如果你当时也在改那四个文件，
我的还原会把你的编辑覆盖掉。**后续我若要再做这类操作，会先与你确认。**

---

## 1. ⭐ `app/backend/library.py:450-466` 的注释与实测不符

你那段注释写得很好（"判不出就说 unknown，不猜"这个原则我完全同意），
但**三个数字对不上**。先说清楚一个可能的误会：

### 1.1 `ratio` 的 `356` 不是笔误，是**你自己那次改动之前的数**

| 注释写的 | 实测（2026-10-14 22:4x，`memory_store/papers.db`） |
|---|---|
| `ratio` **356** 篇 | **354** 篇 |
| `ten` 430 篇 | 430 篇 ✓ |
| `unknown`（恰好 1.0）2 篇 | 2 篇 ✓（`2607.17560v1` / `2607.21120v1`） |

**注意这两行的关系：**

    实测 ratio 354  +  实测 unknown 2  =  356   ← 正是你注释里写的数
    实测 ratio 实测 source 分布 = biorxiv 2 + arxiv 352
    你注释 :464 写的是        = biorxiv 2 + arxiv 354

⇒ **`356` 是「开区间生效之前」的 `ratio` 篇数**（那 2 篇 `1.0` 当时被判成 `ratio`）。
你把边界改成开区间之后它们移到了 `unknown`，**`ratio` 就变成 354 了，而注释没跟着改。**

⇒ 所以这不是判断错，是**注释停在了改动的前一版**。

### 1.2 `ratio` 的实测区间也不是 `[0, 1.0]`

| 注释写的 | 实测 |
|---|---|
| `ratio` 实测 `[0, 1.0]` | **`[0.80, 0.95]`**（**没有一条 0 分**，上界是 0.95 不是 1.0） |
| `ten` 实测 `[6.0, 10.0]` | `[6.0, 10.0]` ✓ |
| 中间 `(1, 6)` 一个值都没有 | ✓（**注意是开区间**：落在 `(1,6)` 里确实没有，但 `(1, 6]` 里有 **79 个 6.0**，全在 `ten` 档） |

⚠⚠ **而这个差异对你有利，不是对你不利**：
`ratio` 的真实上界是 **0.95**，离 1.0 还差 0.05 ⇒
**`1.0` 根本不可能来自 `ratio` 那一档**，它只可能是 `ten` 档的最差分。
⇒ 你「1.0 在两档里含义相反 ⇒ 判 unknown」的结论，
**实测分布比注释里写的更支持它**，不是更弱。

### 1.3 ⚠ 唯一真的写错的是「存储类型」那一条

| 注释写的 | 实测 |
|---|---|
| `:459-460` 那 2 个 `1.0`「都存成字符串 `'1.0'`」 | **float** |
| `:463`「`356` 篇 ratio + `430` 篇 ten **全是 str**」 | **786 条全是 float，零个 str** |

⚠ 这一条会影响**论证链**：你把「存储类型」列进「逐条查过、全都分不开」的判别证据里，
而实际上**存储类型根本不是证据**（它对 786 条一视同仁）。

⚠⚠ **但结论不受影响** —— 判断 1.0 的核心理由是
`:468-470`「1.0 在两档里含义**相反**：0-1 分制是满分，十分制是最差分」，
这条**独立于存储类型**，而且 §1.2 的区间实测反而给它加了证据。

⇒ **建议改的只是注释那两行的数字与类型，不是代码行为。**

### 1.4 复现命令

```bash
.venv/bin/python - <<'PY'
import sqlite3, json, collections, sys
sys.path.insert(0, '.')
import app.backend.library as L
rows = sqlite3.connect('file:memory_store/papers.db?mode=ro', uri=True) \
        .execute('SELECT meta_json FROM papers').fetchall()
scale = collections.Counter(); types = collections.Counter(); bucket = collections.defaultdict(list)
for (raw,) in rows:
    try: meta = json.loads(raw or '{}')
    except Exception: continue
    if not isinstance(meta, dict) or 'score' not in meta: continue
    k = L._score_scale_of(meta)
    scale[k] += 1
    types[type(meta.get('score')).__name__] += 1
    bucket[k].append(L._score_of(meta))
print('分布     ', dict(scale), '合计', sum(scale.values()))
print('存储类型 ', dict(types))
for k in ('ratio', 'ten'):
    xs = bucket[k]
    print('%-7s n=%-4d [%.4f, %.4f]' % (k, len(xs), min(xs), max(xs)))
PY
```

⚠ 实测输出：

    分布      {'ratio': 354, 'unknown': 2, 'ten': 430} 合计 786
    存储类型  {'float': 786}
    ratio    n=354 [0.8000, 0.9500]
    ten      n=430 [6.0000, 10.0000]

---

## 2. ⭐ `indexer/search.py`：References 块**一直占着向量腿的 30 个名额**

⚠ 这条**直接影响你正在写的 `tests/app/backend/test_vector_leg.py`**，
所以放第二位 —— 也是我**没动 `search.py`** 的原因（它在你的未提交改动里）。

### 2.1 机制

```
indexer/search.py:1907-1910   _vector_search 内部  argsort(-scores, stable)[:30]
                                ← 向量腿的截断在这里
indexer/search.py:3471-3480   从融合结果里剔 References
                                ← 过滤在这里，在融合之后
```

⇒ **References 块在向量腿的 top-30 里占着名额，然后被丢掉。**
且 `rrf_fuse:1382` 用 `enumerate(ranking, start=1)` —— **名次是位置性的**，
删掉中间一条会让后面所有块的分数从 `1/65` 变成 `1/64`。

### 2.2 实测（12 条查询 · 生产 `_vector_search` · 后端 `10.130.138.46:11434`）

| 深度 | 名额 | 被 References 占 | 占比 | 有命中的查询 |
|---|---:|---:|---:|---:|
| top-30 | 360 | **19** | 5.3% | **4/12** |
| top-100 | 1200 | 77 | 6.4% | 5/12 |
| top-300 | 3600 | 266 | 7.4% | 10/12 |

⚠⚠ **5.3% 这个均值是误导**：**8/12 条查询完全为 0**，
而最坏那条 `large language model reasoning chain of thought` 是 **13/30 = 43%**。

### 2.3 「占名额」最终会不会改变用户看到的 top-k？

用一份**真删掉了那 6.6 万条 References 向量**的副本库跑 `retrieve()`（同一条代码路径）：

| `top_k` | 腿 | 逐位相同 | 真臂 | 副本 | 只在副本有 |
|---:|---|---:|---:|---:|---:|
| 10 | 纯向量 / 混合 | **4/4** | — | — | 0 |
| 200 | 纯向量 | **0/4** | 17–27 | 23–30 | ≤13 |
| **200** | **混合（产品默认）** | **0/1** | **46** | **58** | **12** |

⚠ `TOP_K_MAX = 200`，用户与 agent **够得到**这一档。

⚠⚠ **另外两条对你写判据有用**：

1. **真臂返回里 References 残留 = 0 条** ⇒ `:3474` 的过滤**是有效的**。
   ⇒ 病**不是**「噪声漏进结果」，是**容量损失**。这两件事要分开说。
2. ⚠ **`retrieve()` 调 `_vector_search` 时不传 `limit`** ⇒
   向量腿**永远只贡献 30 条**，`top_k` 再大也不会多给。
   ⇒ 如果你在 `test_vector_leg.py` 里断言「向量腿返回 N 条」，
   **N 的上界是 30，与 `top_k` 无关** —— 这条容易被误当成 bug。

### 2.4 我为什么没做「查询期排除」

正解是在 `_vector_search` 里排掉 References（不改存量、不删数据），
但代价有三条，其中两条我量过：

1. ⚠ 要改 `indexer/search.py:1091-1093` 的 `_embedding_scope_clause`
   ⇒ **该文件在你手上**，按共享工作区规矩不碰；
2. ⛔ 不能用绑定参数：实测 SQLite 3.53.1 变量上限 **32766**
   （32767 起报 `too many SQL variables`），而 References 块有 **170,367** 个
   ⇒ 只能走子查询；
3. ⚠ 子查询只能用 SQL `LIKE` 粗筛：粗筛 172,197 vs 生产口径
   （`core.sections.is_reference_section` 精判）170,367
   ⇒ **误伤 1,830 块**（`Reference Accuracy` / `Python Reference Code` /
   `600 Curated Reference Charts` 都是真内容），占全库 0.17%。

⇒ **你把 `indexer/search.py` 提交之后，这条我就能接。**

### 2.5 ✅ 2026-10-15：查询期排除**已实测**（增益与代价都有了）

⚠ 之前 §2 的增益数字全部来自**「删掉那 64,767 条存量向量」**的副本库 A/B。
⚠⚠ 但**要落地的做法不是删数据**，是**查询期排除** ——
两者只共享「References 不进候选」，代价完全不同（删存量是一次付清，
查询期是**每条查询**都要多跑一次 172,197 行的子查询）。

⇒ 所以我**没有碰你的文件**，只在运行时猴补丁了
`indexer.search._embedding_scope_clause`（`indexer/search.py` 一个字节没动）。

**要加的就是这一条条件**（加在 `_embedding_scope_clause` 的 `conditions` 里）：

```python
conditions.append(
    "id NOT IN (SELECT id FROM chunks WHERE section IS NOT NULL "
    "AND section <> '' AND (section LIKE '%eference%' OR "
    "section LIKE '%ibliograph%' OR section LIKE '%参考文献%'))")
```

⚠ 那三个 pattern 是用 `ast` 从 `search.py` 抽的运行时值，**不手写**。

**实测（真库只读 · 4 条查询 · 后端 `10.130.138.46:11434`）**：

| 查询 | 向量腿 top-30 被 References 占的名额 | 混合腿 top-200 |
|---|---:|---|
| `large language model reasoning chain of thought` | **13 → 0** | **46 → 58**（+12） |
| `federated learning privacy attacks` | 3 → 0 | 49 → 52（+3） |
| `reinforcement learning from human feedback` | 2 → 0 | 60 → 62（+2） |
| `future directions and open problems`（对照 refs=0） | 0 → 0 | 82 → 82（不变）✅ |

| top_k | 变化条数 | **丢掉的结果** |
|---:|---|---:|
| 10 | **0 / 4** | **0** |
| 200 | 3 / 4 | **0**（只增不减） |

✅ **第一行 46 → 58 与 10-14 副本库 A/B 的数字逐位相同** ——
两条完全不同的路径（物理删行 vs 查询期子查询）给出同一个结果。

🔴🔴 **代价：≈ +0.6 s / 条（约 +27%）—— 上一稿写的「−0.01 s、低于噪声下限」是错的**

上一稿只跑 3 次 × 1 条，两臂**各自内部**的抖动就有 0.13 s / 0.50 s，
而差值 0.01 s 正好落在抖动里 ⇒ 我判成「测不出来」。
⚠⚠⚠ **加到 5 次 × 3 条之后，差值变成稳定的 +0.60 s** ——
⇒⚗ **是我把「抖动盖住了差值」读成了「没有差值」**。

    reinforcement learning from human feedback
      基线   [2.20, 2.21, 2.21, 2.21, 2.21]  最小 2.20s   抖动 0.01s
      排除后 [2.81, 2.79, 2.82, 2.82, 2.82]  最小 2.79s   抖动 0.03s
      ⇒ 差 +0.60s，而抖动只有 0.03s ⇒ **这次可判读**

⚠⚠ **并且排除了「测量顺序」这个伪因**（同族陷阱：先跑的那臂可能占缓存便宜）：

| 查询 | 基线先跑 | 排除后先跑 | 同号 |
|---|---:|---:|---|
| `large language model reasoning chain of thought` | +0.52 s | +0.59 s | ✅ |
| `reinforcement learning from human feedback` | +0.64 s | +0.61 s | ✅ |

⇒ 两臂**互换位置后最小值只差 −0.09 ~ +0.01 s**，远小于 +0.6 s
⇒ **顺序效应 ≤ 0.09 s，+0.6 s 是被测物的性质，不是测量伪因。**

⚠⚠⚴ **但代价与收益的分布不一样 —— 这是 ③ 最要紧的一句**：

| | 每条查询 | `top_k=200` 的收益 |
|---|---|---|
| 代价 | **每条都付 +0.6 s** | — |
| 收益 | — | **只在深检索档出现**（`top_k=10` 上 0/4 变化） |

⇒ **在 `top_k ≤ 10` 上，你付 +0.6 s、拿回 0 条。**
⚠ ⇒ 若要无条件加这条子查询，**建议只在深检索档生效**
（`retrieve()` 知道 `top_k`，而 `_embedding_scope_clause` 看不到它
⇒ 需要把条件从 `retrieve` 传下去）。这一条我没做，属实现决策。

#### 附：检索延迟随 `top_k` 怎么走（产品默认混合腿，每格 2 次取最小）

| top_k | `large language model reasoning…` | `reinforcement learning…` | `future directions…` |
|---:|---:|---:|---:|
| 5 | 7.11 s | 5.20 s | 4.37 s |
| 10 | 10.59 s | 7.23 s | 5.56 s |
| 50 | 13.69 s | 12.11 s | 9.51 s |
| 200 | **13.65 s** | **11.98 s** | **9.57 s** |

✅ **`top_k=200` 并不比 `top_k=50` 慢** ⇒ ③ 的收益落在一个**不更慢**的档位上。
⚠ 依据：`retrieve()` 调 `_vector_search` 不传 limit ⇒ 向量腿恒定 30 条，
深度变大时增长的是融合与截断，不是向量召回。
⚠ 顺带一个既有观察（**不是这次引入的**）：`top_k=5` 也要 **4.4–7.1 s**。

⚠ **不变式已验**：子查询挡掉的集合**包含**真 References 集
（粗筛 ⊇ 精判，**漏掉 0 个**）；代价是 §2.4 第 3 条那 **1,830 块误伤**不变。

⚠⚠ **判读顺序**：`top_k=10` 上**什么都没变**（0/4）。
增益只在深检索档出现，而 `TOP_K_MAX = 200` 用户够得到。


### 2.6 §2 里这三个数是**生产口径**的（你可以自己复现）

上一轮 `ddfcef69` 我犯过一次「量的是手搓复制品」的错（给第 12 条规则找依据时
量了**不带 `categories` 的裸串**，生产发的是带分类的另一个串）。
⇒ 所以这一节先自证：170,367 / 64,767 / 1,830 **都不是复制品**。

| 数 | 口径 | 复现 |
|---|---:|---|
| **170,367** | 直接调生产函数 `PaperRetriever._reference_chunk_ids()` | 见下 |
| **64,767** | 上面那个集合 ∩ `embeddings.chunk_id` | 见下 |
| **1,830** | `172,197`（SQL `LIKE` 粗筛）− `170,367`（`is_reference_section` 精判） | ⚠ 见坑 |

```bash
cd /Users/zhourui/code/assistant
.venv/bin/python -c "
from indexer.search import PaperRetriever
import sqlite3
refs = PaperRetriever(db_path='memory_store/papers.db')._reference_chunk_ids()
c = sqlite3.connect('memory_store/papers.db')
emb = {r[0] for r in c.execute('SELECT chunk_id FROM embeddings')}
print('References 块 =', len(refs), ' 其中带向量 =', len(refs & emb))
print('全库向量 =', len(emb))"
# ⇒ References 块 170367  其中带向量 64767   全库向量 967274
```

⚠⚠ 实测过（2026-10-14 晚，`EXIT=0`）。⚠⚠ **但它耗时约 40 s**
（`_reference_chunk_ids()` 要扫全表）—— 别以为卡死了。

⚠ **零手抄**：上面这段**没有复写那条 `LIKE` 子句**，直接用生产函数自己的结果集。

⚠⚠ **若你要自己数粗筛（172,197），别从源码文本里手打那三行** ——
`search.py:2987-2989` 是**跨行隐式字符串拼接**
（`"...%eference%' "` + `"  OR ...%参考文献%'"`），
手打极易漏掉第三段（`参考文献`）或把尾部 `%` 吃进去变成 `LIKE '%%eference%%'`。
**直接复制那三行源码里的字符串**，或用 `ast` 取运行时值。

✅ **一条独立交叉验证**：非 References 向量 = `967,274 − 64,767 = 902,507`，
与 §2 副本库 A/B 删完那 64,767 条后的行数 **902,507 精确相等**
⇒ 两条完全不同的路径（一条按 section 字段算、一条按物理删行算）对上了。

---

## 3. `db/arxiv_pull.py` + `skills/arxiv_search.py`：第 12 条规则**逐条**放宽

只有 `value_alignment` 这一条改了：

```python
# 改前
"query": "value alignment language model",
# 改后
"query": "all:value AND all:alignment AND all:language AND all:model",
```

### 为什么只有这一条

`skills/arxiv_search.py:1962` 是 `if err or papers: break` ——
**短语侧返回 ≥1 条就停**，AND 那一档永远跑不到。
这条规则恰好卡在这个缺口上。

⚠⚠⚴ **下面两个数量自「生产真正发出去的那条串」（带 `categories`）** ——
`run()` 会把分类拼成 `(检索式) AND (cat:cs.LG OR cat:cs.CL)`，
⚗ **不带分类的裸串是另一个查询**（我第一版量的就是它，见下面的更正）。

| | 生产串 | `total` | 相关率 |
|---|---|---:|---|
| 改前（短语） | `(all:"value alignment language model") AND (cat:cs.LG OR cat:cs.CL)` | **1** | 那 1 篇 **0/1 相关** |
| 改后（AND） | `(all:value AND all:…) AND (cat:cs.LG OR cat:cs.CL)` | **1459** | top-20 里 **4 条相关** |

⇒ 现状每轮拿 **0 篇相关**，改后约 **4 篇**。

#### ⚠ 更正：我第一版写的是 **2026**，那是**裸串**的数

⚠⚠ 我最初的依据是「短语 total=1 / AND total=**2026** / 4 条相关」——
⚗ 而那 2026 量的是 `all:value AND all:alignment AND all:language AND all:model`（**不带分类**）
⇒ **与生产发的不是同一个查询**。
⚠ 更硬的证据：我当时点名的「相关」论文里，
*Rawlsian Alignment Scaffold for Governance* ⚗ **根本不在带分类的 20 条里**。

✅ 按生产串重测后：**候选池 1459**（不是 2026），
⚠ 那 4 条相关也换了（*Differential Privacy Protected Preference Alignment* /
*Predicting Alignment Generalization with Value Representations* /
*Beyond Refusal Patterns: … LLM Safety Alignment* /
*Which Preferences to Train On? … Multi-Objective Alignment*）。
⇒ **结论方向不变**（0/1 → 4/20），**数与名单都换了**。

⚠ **给下一位接手的人的两条**：
1. **量生产查询不许手拼串** —— `.runtime/probe_v12_replay.py` 用 `_fetch_with_retry`
   替身把 `run()` **真正会发的 URL 截下来**再原样重放，
   ⇒ 实测串由生产代码担保，改了 `categories` 不会悄悄过期；
2. **判读要打印标题，不只看统计** —— 只报「4/20 相关」时，
   ⚗ 你**无法发现**那 4 个名字与另一次查询不重合；打印了才看得见「那篇怎么不见了」。

### ⛔ 不要推广到别的规则

实测全局改会让 `LLM alignment` 55%→**0%**（全是 pixel/graph/temporal alignment 同音异义）、
`model interpretability` 20%→10%（天文学/光谱学/精神病学）、
`language model reasoning` 55%→35%
⇒ **为了修好 1 条而弄坏 8 条现在正确的**。

### 判据

* `skills/tests/test_arxiv_field_prefix.py::A12` ——
  **规则表里写死 AND 的规则集合必须恰好等于 `{value_alignment: 那条串}`**
  （用集合相等而不是"至少有一条"，否则别人加第二条时仍然绿）；
* 同文件 `A13` —— 那条串必须**原样**发出（不能被套成 `all:"…"`）。
  ⚠ 判的是**发出去的串**不是请求数，因为短语侧**也是**一次请求 ⇒ 用请求数当判据会恒绿；
* 同文件 `A15` —— **生产串（含 `categories`）必须与实测口径逐字节一致**。
  ⚠ 这条是**专门为上面那个更正加的**：生产串一变（改 `categories`、改拼接逻辑）
  判据立刻红，而不是让下一个读者继续引用一个已经过期的数。
  （变异自证：改掉生产串一个词 ⇒ A15 变红 ✅）；
* `tests/db/test_arxiv_pull.py::test_value_alignment派生出的是AND写法那条` ——
  **接线判据**：`queries_from_library` 真正派进 `subscription["keywords"]` 的
  必须是那条串。前三条都验不到这一段。

---

## 4. `scripts/arxiv_pull.py`：新增状态键 `last_fulltext`

纯观测，**不改任何行为**。把全文腿的
`{attempted, downloaded, cached, failed}` 落进 `memory_store/arxiv_pull_state.json`。

为什么需要：`db/arxiv_pull.py:330` 的 `fulltext_limit=None`（无上限）⇒ 每篇都下 PDF，
429 时每篇 4 请求 + 35 秒退避 ⇒ 召回 ×2.5 = PDF 下载 ×2.5。
**而「放大 2.5× 会不会压垮全文腿」这个问题，在这个数落盘之前无法回答。**

⚠ 唯一的小陷阱：键值是 **`null` 还是 dict** 有严格含义 ——
`null` = 本轮压根没测这条腿（`--no-fulltext` / 没抓到论文）；
**四个数全是 0** = 跑了但第 0 篇就被限流打死，是**真实观测**，必须留成 dict。
⚗ 这两件事在字面上完全一样，判据专门造了这两份输入各测一遍。

---

## 5. 我**没有**做的事（供你放心）

| 没做 | 原因 |
|---|---|
| 改 `max_results`（20→50） | 三件配对缺一不可：先落 `fulltext` → 跑 1~2 晚看成功率 → 才抬。缺一件就是盲改 |
| 改 `FIELD_RULES` 其余 12 条 | 实测只支持改 1 条；全局改会把 8 条现在正确的弄坏 |
| 删那 6.6 万条存量 References 向量 | 破坏性操作，等用户批准 |
| 改 `indexer/search.py` | 在你的未提交改动里 |
| 动你的任何未提交改动（48 个已跟踪 + 52 个未跟踪） | 共享工作区纪律 |

---

## 6. 两个仍然阻塞的事

1. **`indexer/search.py` 未提交** ⇒ §2.4 的「查询期排除 References」做不了。
   这是当前唯一有实测支撑、能提升深检索召回的改动。
2. **launchd 装不上**（沙箱里 `~/Library/LaunchAgents` 写不了 EPERM、
   `launchctl bootstrap` EIO、cron 连只读都 EPERM）
   ⇒ arXiv 夜间抓取只能手动跑，`install_arxiv_pull.py install` 需要用户本人执行。

## 7. ⚠ 你正在改的三个文件里，有一条**每条聊天查询都在付 11 秒**的开销

⚠ 这条**不在**你原来的委托范围里，是我 2026-10-15 上午顺手量出来的，
⚠ 但它落在 `app/backend/chat.py` / `indexer/search.py` 上 ⇒ 直接影响你。

### 现象

    冷 _reference_chunk_ids()  11.404 s  → 171,635 个参考文献块 id
    热（同一个实例第二次）     0.001 s

`indexer/search.py:3471`：

    ref_ids = [] if keep_references else self._reference_chunk_ids()

`keep_references = bool(scope_ids) and bool(...)` ⇒ **普通无作用域查询恒为 False**
⇒ **每条普通查询都跑这道过滤**，而它只有**实例内缓存 + `MAX(chunks.id)` 哨兵**。

### 为什么这个缓存救不了你

| 入口 | 写法 | 缓存 |
|---|---|---|
| `core/app.py:138` | `self.retriever = PaperRetriever(...)` | **长寿命，热** |
| `app/backend/chat.py:1501` | `r = PaperRetriever(db_path=str(db), …)` | ⛔ **每次调用新建，冷** |
| `app/backend/library.py:766` | `r = PaperRetriever(...)` | ⛔ 每次新建（走 `semantic_paper_scores`，**不过这道过滤**） |

⇒ **缓存建了，但 chat 那条路从不复用它。**

⚠⚠ 这与本项目反复治的那族病是同一件事：
**「自动迭代早就接好了」「门开着不等于门后有东西」**
⇒ 这次是 **「缓存开着，但没人从同一个门进来」**。

### ⛔⚠ 两条限制 —— 请别当定论用

1. ⚠ **绝对值被机器负载抬高**：量的时候 `loadavg = 6.31 / 14 核`，
   5 分钟 5.65 / 15 分钟 5.79，**持续约 16 小时**（动态壁纸 + VideoToolbox、
   WeChat、aTrust、Stats 等桌面后台，**不是构建**）。
   ⇒ 秒数偏高；⚗ 但**比值**（冷/热 ≈ 1.1 万倍）两臂同负载，受影响小。
2. 🔴 **热态仍对不上**：连打 5 条同一长寿命实例得
   `21.6 / 11.4 / 22.9 / **7.6** / 11.8` 秒，**不收敛**，
   而 CLAUDE.md 记的生产中位是 **4.26 s** ⇒ **差 2~5 倍，我解释不了**。
   ⇒ 「`retrieve` 里还有一段没被腿拆分覆盖的开销」这个疑点**挂着**。
   ⇒ **要定位，请在机器安静的时候重测**，别拿 4.26 s 或 7.6 s 当基线。

### 我没动这三个文件

⛔ `chat.py` / `library.py` / `search.py` 都有你的未提交改动 ⇒ **一个字没碰**。
⛔ 修法有两个方向（把 retriever 提成可复用实例 / 把 ref 集缓存提到进程级），
⚠ **都是产品决策且与你的改动冲突**，要一起商量，不该我单方面下手。

复现：`.runtime/probe_refids_cost.py`（只读）、`.runtime/probe_ret_warmup.py`。

## 8. ⚠ `_matched_exactly` 每条查询被调 **10 次**（`search.py:2769`）

§7 说「有 1.16~3.00 s 没人认领」。**认领出来了**，用 `cProfile`
（⛔ 没改 `search.py` 一个字）：

```
3 次 retrieve 合计 17.302 s
    3   10.168 s  _vector_search
   30    3.943 s  _matched_exactly (search.py:2769)   ← 30/3 = 每条 10 次
   99    5.033 s  sqlite3 execute
```

⚠⚠ `_matched_exactly` 是**逐条查询**调的，3 条查询 × 10 次 = 30 次，
⚗ 每次都打一遍 SQL（`execute` 99 次共 5.03 s）⇒ **每条查询白扫 10 遍**。

⛔ 这在**你正在改的文件**上 ⇒ 我只取证、没动手。
⚠ 但这可能是**今晚投入产出比最高的一条**：
和 §7 一样是「同一个东西重复做 N 遍」的形状。

⚠⚠⚠ **另外别把 cProfile 的绝对值当基线**：
同一脚本改代码前后，`retrieve` 累计是 17.302 s → **18.443 s**
（变慢了！）——⚗ 波动全在 `_matched_exactly` 那段 SQL（3.943 → 7.122 s）。
⚗ **这台机器上 `loadavg ≈ 6/14 核`（桌面后台应用），
端到端秒数测不稳**；可证的是「函数调用次数」与「某一层的 cumtime」。

✅ 顺带已经修掉的（同属热路径，在 `core/embed_codec.py`，不是你的文件）：
判精度原本每条向量要走 4 层辅助函数（`nbytes_for`→`itemsize`），
974,548 条 ⇒ `nbytes_for` 被调 **942 万次**、而真正的 `np.frombuffer`
只有 292 万次。改后**总函数调用 −51.7%**（`1225faf9`）。

复现：`.runtime/probe_retrieve_profile.py`。

## 9. ✅ `_matched_exactly` 的修法：**用确定性计数量的**（三臂台账）

§8 用 cProfile 认领了它，但那台机器秒数不稳。这节换一把**不受负载影响**的尺子：
monkeypatch `sqlite3.connect`，把每条 `retrieve()` 实际发出的 **SQL 条数 / 连接数 /
返回行数 / blob 字节数**全部记成整数。

⚠ 能这么拦是因为你那个文件里 `conn` 只用了 `execute` 和 `close` 两个方法
（grep 计数 25 + 17，无第三种），且游标的四种消费方式
（`fetchone` / `fetchall` / `fetchmany` / 直接迭代）都包了 ——
少包一种就是**静默漏计**，所以探针带了自检：批次语句条数必须等于 retrieve 次数。

### 9.1 先确认机制：`chunk_id` 是 **UNINDEXED**

```sql
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize = 'unicode61')
```

⇒ `WHERE chunks_fts MATCH ? AND chunk_id=?` 里 `chunk_id` **没有索引**，
每一次调用都要把该表达式的**全部命中扫一遍**再过滤
⇒ 标签循环问 N 次 = 把同一个表达式扫 N 遍。

### 9.2 三个臂（3 条查询 × 3 遍 = 9 次 retrieve 的累计量）

| | A 原样 | B 一次查整批 | **C 一次扫 + `IN` 列表** |
|---|---:|---:|---:|
| SQL 语句 | 297 | 216 | **216（−27.3%）** |
| `sqlite3` 连接 | 162 | 81 | **81（−50.0%）** |
| 返回行 | 8,772,168 | 11,352,042（**+29.4%**） | **8,772,102（−0.0%）** |
| 墙钟 s / 组（3 条查询） | 16.227 | 10.725 | **10.520（−35.2%）** |
| ⇒ 每条查询 | 5.409 s | 3.575 s | **3.507 s（省 1.902 s）** |

臂 A 每条查询 33 条语句、18 个连接、3.548 GB blob。
语句明细里最刺眼的一条：

```
90 次 / 9 次 retrieve = 每条 10 次
    SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? AND chunk_id=?
```

⚠⚠ **这 10 是确定性整数**，臂 A 录到的候选 `chunk_id` 也正好是**每条查询 10 个**
（3 条查询全是 10）⇒ 与 §8 的 cProfile 独立吻合。

### 9.3 为什么推荐 C 而不是 B

⚗ B 为了在 Python 侧建集合，把该表达式的**全部命中 `chunk_id` 拉回来** ——
实测每条查询 **28.7 万个 int**（返回行 +29.4%）。
C 把候选 id 直接塞进 SQL（`MATCH ? AND chunk_id IN (那 10 个)`），
一次扫、只回 ≤10 行 ⇒ 返回行与原样**持平**。

⚠ 两臂墙钟差 0.2 s，**不足以定胜负**（同一次 run 内的比值，但仍受负载影响）；
选 C 的依据是**返回行这个确定性整数**，不是那 0.2 秒。

⚠ C 的候选 id 列表在探针里是**计时区外**由臂 A 录得。
这是公平的：被问到的 id 只由「查询 + 库」决定，与标签逻辑无关；
真实修法里那个列表就是循环里现成的 `top`。被挪出去的只是**拼 id 列表**这个簿记。

### 9.4 修法落在**调用点**，不是 `_matched_exactly` 本身

`:3577` 是 `self._matched_exactly(query, r["chunk_id"])` 在 `for r in top:` 里逐行调。
真修法是先把 `top` 里要问的 id 收齐，再发一条
`... WHERE chunks_fts MATCH ? AND chunk_id IN (?,?,…)`，
然后循环里查这个集合 —— **`_matched_exactly` 可以整个删掉**。

### 9.5 ⛔ 一条更省的路已**证伪**（省得你也去试）

「改成按 `rowid` 索引查找」——**不成立**：

```
chunks      id 区间     4225 … 1166209
chunks_fts rowid 区间  56129 … 1166845
抽样 5 条 chunks.id 用 rowid 查 chunks_fts → 5/5 查不到
头部 rowid − chunk_id = −51 ｜ 尾部 = +636 ⇒ 无固定偏移
```

### 9.6 语义等价：**20/20 逐位一致**（2 个实现 × 10 情形）

⚠⚠ 有两条边界，**第一版批实现漏了一条**，那不是优化是行为改变：

| 情形 | 原实现 | 批实现必须 |
|---|---|---|
| `_fts_query` 为空（`'!!!'` / `''`） | `return True` | **同样 True**（别当"不命中"） |
| 查询失败（库无 `chunks_fts`） | 设 `_fts_error` + `return False`（**降级**） | **必须带 `except`** |

⚠ 我第一版臂 B **没有 `except`** ⇒ 查询失败时往上抛，而原实现是降级。
`sqlite3.connect` 故意留在 try 外那行注释说的是「库打不开属基础设施故障，应往上抛」——
但**表不存在 / MATCH 语法错是在 try 里面的**，那才是要降级的那一类。

复现：

```bash
.venv/bin/python -u .runtime/probe_sql_ledger.py   # 三臂台账 + 自检
.venv/bin/python -u .runtime/probe_batch_equiv.py  # 20 组等价核对
```

⚠⚠ **我自己在这一节栽过一次，值得你知道**：臂 B 的第一版把批次查询**预热在计时区外**，
于是计时段里一条 MATCH 都没发，而臂 A 照发 10 次
⇒ 报出 **−40.1%**，那是个**把被替换的工作整段漏掉的上界**。
放回计时区后是 **−33.9%**。⇒ **任何"替换掉某段工作"的对比，被替换的那段必须在计时区内。**

### 9.7 地板在哪一层 —— 顺带钉死「10 次」的**机制**，并排掉两个更省的路

§9.2 那三个臂只给了差值，没说清**为什么**。`.runtime/probe_fts_floor.py`
把每种 SQL 形状单独量一遍（3 条查询 × min-of-3，单位秒）：

| 查询 | `RANK`(top-60) | `COUNT` | `ROWID`(10) | `INF` | `SCAN` | `X10` | 该表达式的命中块数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| large language model reasoning… | 0.3857 | 0.0228 | 0.0028 | 0.3666 | 0.4277 | 3.6069 | 558,336（**51.6%**） |
| future directions and open problems | 0.0877 | 0.0039 | 0.0017 | 0.1341 | 0.1479 | 1.2923 | 138,027（12.8%） |
| graph neural network message passing | 0.1093 | 0.0052 | 0.0020 | 0.1364 | 0.1497 | 1.3343 | 163,620（15.1%） |

#### ① 「10 次」不是约等于，是**精确等于 10 次单扫**

```
X10 / INF = 9.84 · 9.63 · 9.78      均值 9.75
```

⇒ 现状的成本**就是 10 次单扫**，不是「10 次里有些更便宜」。
⇒ 而 `INF ≈ SCAN` ⇒ **臂 C 已经到当前 schema 的地板**，
⚗ 不存在「扫得更聪明一点」的第三种 SQL 写法。

#### ② 贵的不是倒排索引，是**读内容行**

```
COUNT（只走倒排索引）比 SCAN（要把 chunk_id 取出来）便宜 18.7 ~ 37.5 倍
```

⚠ `chunks_fts` 是**独立 FTS 表**（`content=` 不是 `chunks`），
`chunk_id` 存在影子表 `chunks_fts_content(id, c0, c1, c2)` 的 **c2** 列
⇒ 取一个 `chunk_id` 要读**整行内容行（含 text）**。
⚗ 这也解释了为什么现有 FTS 腿（`ORDER BY rank LIMIT 60`，0.09~0.39 s）那么快：
bm25 能先从倒排索引取 top-N 的 docid，**再只读那 N 行内容**。

#### ③ 唯一能突破地板的路：能**按 rowid 查**

```
INF / ROWID = 130× · 78× · 69×      均值 92.3×
```

⚠⚠ **但缺的是映射，不是 SQL**：§9.5 已证伪 `rowid == chunks.id`。
⚠ 上表 `ROWID` 那 10 个 rowid 是从 **`RANK` 查询**里拿的（那条查询本来就发），
所以它量的是「**如果能按 rowid 查，SQL 形状有多便宜**」，
⛔ **不是现状能直接拿到的数** —— 真实标签循环问的是融合结果里的 10 个 `chunk_id`，
多来自向量腿，拿它们的 rowid 要先付一笔映射的代价。

⚠⚠⚴ **「那笔映射」能不能白捡？—— 量了：不能，0%**。
想法是「现有那条 `RANK` 查询本来就发，顺带返回 rowid，
如果候选 id 恰好在里面就不用扫了」。实测从全库随机抽 10 个 chunk_id 当候选：

```
落在 bm25 top-60 里的比例：0 / 30 = 0%
（top-60 是 138,027 ~ 558,336 个命中里的 60 个，候选几乎必然不在其中）
```

⇒ **92× 那条路没有任何免费版本** ⇒ 要吃到它，
**必须**让 `chunk_id` 当 `rowid`（重建 `chunks_fts`）
或加一张 `chunk_id → rowid` 的映射表 ⇒ **破坏性迁移，未擅自做**。


#### ④ 一个更便宜的路：**证伪掉了**（值一半）

`:3574` 已经算出 `discriminating = exact_hits <= exact_limit`。
⚠ 当它为**假**时，标签循环那个 `elif` 分支**永远落不到 `exact`**，
只能落 `relaxed` 或 `diffuse` ⇒
「为假就跳过逐块判定」听起来免费，`.runtime/probe_discriminating.py`
拿真库 40 篇论文标题的前 6 个词当查询量了比例：

```
discriminating 为假：21 / 40 = 52.5%
discriminating 为真：19 / 40 = 47.5%
```

⚗ **不是 90%** ⇒ 跳过只省掉约一半（≈0.94 s/查询，而臂 C 是 1.90 s/查询），
⚗⚠ 而且会把那 52.5% 查询里原本标 `relaxed` 的结果**一律改成 `diffuse`**
⇒ **这是产品/语义取舍，不是纯优化**。
⇒ **结论：臂 C 仍是不改语义的全额收益；这条路已量、已排除，别再试。**

⚠ 顺带一个检索质量的数：6 个词的 OR 表达式命中 **51.6%** 的块（558,336 / 1,081,620）
⇒ 「精确路」对宽查询几乎不筛。
⚗ 好消息是标签侧已经处理了：阈值 `_label_noise_limit = 77,876`，
命中 558,336 ⇒ `discriminating=False` ⇒ 标 `diffuse` 而不是 `exact`。
⚠⚗ **成本问题和精度问题同一个根因：OR 太宽** ——
⚗ 但改 `_fts_query`（比如收窄 OR）是**质量取舍**，已明确不做（§3 那条规矩）。

复现：

```bash
.venv/bin/python -u .runtime/probe_fts_floor.py        # 地板与各形状成本
.venv/bin/python -u .runtime/probe_discriminating.py   # discriminating 比例
```

---

## 10. 本轮我在**别的文件**上做了什么（不碰你的三处）

| 提交 | 改了什么 | 与你的关系 |
|---|---|---|
| `1225faf9` | `core/embed_codec.py` 热路径去掉 4 层辅助函数 ⇒ 总函数调用 **−51.7%** | §8 末尾提过 |
| `139d95a5` | 入库**写路径**补 `store_dtype` 开关（默认 fp32，行为不变） | 若你要跑 `scripts/migrate_embeddings_fp16.py`，见 CLAUDE.md，**必须带 `PAPER_EMBED_STORE_DTYPE=fp16`** |

---

*本文档里的每个数字都可以用上面给出的命令或对应的 `.runtime/probe_*.py` 复现；
探针与副本库都在被 gitignore 的 `.runtime/` 里，未入库。*
