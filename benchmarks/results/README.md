# benchmarks/results/ — 评测结果落盘目录

这个目录里的 `*.jsonl` 是 `benchmarks/harness/runner.py` 的真实输出，
`benchmarks/gate.py` 直接读它判门禁。**所以这里的每一行都会变成一个结论。**

## 硬约束（由 `tests/benchmarks/test_results_files_honest.py` 守卫）

`runner.py:117-125` 声明了 score 的三态语义，缺一不可：

| 值 | 含义 |
|---|---|
| `1.0` / `0.5` / `0.0` | **评测了**：模型答得好 / 一般 / 差 |
| `null` + `error="judge_unavailable"` | 判分器挂了，**根本没测** |
| `null` + `error="dry_run"` | 管线自检，本来就不打分 |
| `null` + `error="<异常>"` | 生成答案时就炸了 |

> **「没测」绝不能写成 0.0。** 0.0 的含义是「测了、答错了」。
> 两者混在一起的后果实测过：门禁会报「判分成功率 100%」，
> 而实际上 40% 的题从未被判分。

跑 `python3 -m benchmarks.gate --results <file>` 之前，先确认这个文件满足上面的约束。

## 文件清单

### `bare-MiniMax-M3.current-corpus.jsonl` — **✅ 当前语料上的有效基线（2026-10-07）**

20 题分层子集（`code 8 / math 4 / paper 8`），`mode=bare`，模型 `MiniMax-M3`。
**20/20 全部有效评分**，无一条 `None`、无一条 `dry_run`。

| | |
|---|---|
| 语料 | `ids_sha256=af65c5e285d9` · 18142 篇 / 47867 块 / 可检索 799 |
| 门禁 | **通过**（退出码 0）：胜率 **80.0%**（阈值 60%）、均分 0.750 |
| 判分器 | 成功率 **100%**（0 条判不出）、一致率 **100%**、区分度 **1.00** |
| 生成延迟 | 合计 **275.7 秒（4.6 分钟）** · 中位 11.8s · 最慢 51.9s |
| 分数分布 | 14×1.0 ＋ 2×0.5 ＋ 4×0.0 |

配套基线快照：`benchmarks/baselines/bare-MiniMax-M3.current-corpus.json`
（**带语料指纹** ⇒ 之后在同一语料上重跑就能判进退）。

⚠⚠ **子集里必须有 `paper` 题，这不是偏好是硬约束**（实测）：

    判分方式      题数   reference   LLM 调用
    code / exec    20     ❌ 无       无（机械判分）
    math / exact   10     ❌ 无       无（机械判分）
    paper / rubric 20     ✅ 有       每题 1 次

`enrich_with_fallback()` 靠 `reference` 算退化打分，而 `reference`
**只有 paper 题有** ⇒ 全 code/math 的子集 `agreement=None`
⇒ `gate.py:104` 的 `if self.agreement is not None` 整段跳过
⇒ **门禁会「通过」，却从未有过任何独立第二意见。**
本份基线的一致率 100% 正是 paper 题撑起来的。

⚠ **也不要只选 paper**：历史 20 道 paper 全部 ≥0.5，
一旦某次全判 1.0 ⇒ `spread=0` + `saturated_high` ⇒ 直接 INCONCLUSIVE。

⚠ **判分器与被测模型同为 `MiniMax-M3`** ⇒ 这份是**自评分**，
不是客观分。`judge.py:216` 调 LLM 时**不传 temperature**，
所以「同答案重判一遍」测不出偏差；要量化只能换一个判分模型
（`judge_env` 档支持 `JUDGE_BASE_URL` / `JUDGE_MODEL`）。

复现（子集 driver 留本地，按本仓纪律探针不提交）：

```bash
cd /Users/zhourui/code/assistant
# 全 50 题的官方入口（没有子集开关，只能跑满）：
.venv/bin/python -B -m benchmarks.baselines.runner --mode bare
# 门禁 + 存快照：
.venv/bin/python -B -m benchmarks.gate \
  --results benchmarks/results/bare-MiniMax-M3.current-corpus.jsonl \
  --save-baseline benchmarks/baselines/bare-MiniMax-M3.current-corpus.json
```

### `rag-MiniMax-M3.STALE-judge-unavailable.jsonl` — **已退休，不要用**

50 题 RAG 基线，**生成于 2026-10-01 03:23**，比 runner 的「未评测写 null」修复
（`benchmarks/harness/runner.py`，07:07）**早约 4 小时**。

因此这份数据里：

| 构成 | 条数 |
|---|---|
| 真的答对（`score=1.0`） | 25 |
| 真的答错（`score=0.0`） | 5 |
| **judge 挂掉，被当成 0 分记入分母** | **20** |

直接拿它跑门禁会得到一个**误导性的 INCONCLUSIVE**：
报「胜率 50.0% · 均分 0.500 · 判分器成功率 100% · 一致率 12%」，
但真实原因是「40% 的题根本没被判分」，而不是「judge 在乱判」。

退役方式是**改名保留**，不是删除 —— 它是那次事故的证据，
也是 `tests/g1/test_unevaluated_is_not_zero.py` 存在的原因。
守卫会跳过 `*.STALE-*.jsonl`，但文件名本身就是警告。

**要一份可用的基线：判分链路已修好，重跑即可（2026-10-07 更正）。**

> ⚠ 这一句原来写的是「**只**有一条路：修好判分链路后重跑」。
> 那是 **2026-10-01** 的状态。**判分链路此后已修好并验证**：
> `judge.py:116-149` 的四档兜底当前命中 `tier=app_config`
> （`judge_identity()` 报 `MiniMax-M3@api.minimax.cn`），实打一次判分返回 0.5。
> ⇒ 这句话继续留着会让人以为「还堵着」，而实际唯一的门槛变成了下一节。

不要拿这份文件 `save_baseline()` —— 那会把污染的分数固化成"基线快照"，
而基线快照正是门禁用来判退步的那条腿。

## ⚠ 重跑基线的第二道门槛：语料必须与基线一致（2026-10-07 起）

判分链路通了，**还不够**。门禁现在会比对两批结果的检索语料指纹
（`benchmarks/gate.py`，比对依据是 `ids_sha256`）：

| 两批的关系 | 门禁怎么判 |
|---|---|
| 指纹一致 | 照常算 `delta` |
| 两边都读到、都 ok、**指纹不同** | 硬判 `INCONCLUSIVE`，`delta` 不给 |
| 任一边**读不到** | 跳过退步判定 + 在 `reasons` 里说清，**verdict 不变** |

⚠ 这不是形式主义。现存唯一那份 `bare-MiniMax-M3.jsonl` 跑在
**786 篇**的库上，而当前库是 **18142 篇**（`searchable_papers` 799 / 4.4%）。
**拿它卡今天的新结果，就是在跨两套语料比退步。**

⇒ 所以「重跑基线」现在的完整含义是：**在当前语料上重跑 bare**，
而不是拿现成那份去比。`save_baseline()` 也会把指纹一起写进快照，
所以快照本身就是那把尺子。

