# `.runtime` 空间盘点：出清单（本轮**一个字节未删**）

> ⚠ 本文件是**披露参考**，由 `docs/knowledge/INDEX.md` 指到。
> ✅ 生成器：`.runtime/gen_unref_manifest.py`（⛔ 在 `.runtime/`，未纳入 git）
> 📋 完整清单：`.runtime/unreferenced_manifest.tsv`（308,657 行 / 45 MiB）
> ⛔ **本轮没有删除任何东西** —— 用户拍板「先出清单过目」。

---

## 一、结论

| 项 | 值 |
|---|---:|
| `.runtime` 文件总数 | **308,681** |
| 总逻辑字节 | **257.6 GiB** |
| ⚠️ 路径 token 出现过（**含 docstring**，见第六节） | 24 个 / 1.0 GiB |
| ⛔ **实测运行依赖**（**受控对照，判决口径**） | **0 个 / 0 GiB** |
| 🔒 受保护目录（默认不删） | 38 个 / **3.9 GiB** |
| 🔒 **文档化还原路径**（不是依赖，但删了就回滚不了） | 3 个 `.db` / **1.0 GiB** |

> ⚠⚠⚠ **本节数字在 2026-10-17 被实测推翻过一次**，见第六节。
> ⚖ 上一版这里写「✅ 真正被代码引用 **24 个 / 1.0 GiB**」⇒ 🔴 **那是错的**。

⚠⚠⚠ **与上一轮 `6c45d5ff` 的口径差异必须说清**（否则两个数会被拿去比）：

| 量 | `6c45d5ff`（上一轮） | 本轮 |
|---|---|---:|
| 总字节 | 230.2 GiB（**`du`**） | 257.6 GiB（**`st_size` 逻辑字节**） |
| 条目数 | 3,446 | **308,681** |
| 被引用 | 105 个 / 48.6 GiB | **24 个 / 1.0 GiB** |

⚖⚠ **「3,446 条目」那个数覆盖的是「3,687 个跟踪文件」里的库文件子集**，
⚖ 而 `.runtime` 实际有 **30 万**个文件（15.9 万 `.py` + 3 万 `.so` + 6.9 千 `.pdf` …）
⇒ ⚖ **两个数各自都对，量的不是同一批东西。**
⚖ 对账锚点：**总逻辑字节 257.6 GiB 两轮一致** ✓

---

## 二、🔴 三次判据修正（每改一次结论就变一次 —— 这才是重点）

### 2.1 v1 超时 900 秒 ⇒ ⛔ 不是读文件慢

⚖ 读 3,687 个跟踪文件只有 **0.27 GiB**、13 个 >2 MB。
🔴 真凶是**算法**：把全部文本拼成 ~200 MB 大串，再对 30 万个条目各做 3 次
`needle in hay` ⇒ ⚠⚠ **约 2 TB 的字符扫描**。

✅ 修法：⚖ **反过来** —— 先用正则**一次**抽出所有类路径 token 建集合，再 O(1) 查找。
⚖ **19 秒**跑完（v1：900 秒超时）。

⚗⇒ **判别式**：「查 N 个串在不在一个大串里」的正确写法是**一次建索引 + 集合查**，
⛔ 别把它写成一个循环。

### 2.2 🔴 裸文件名当成了路径 ⇒ 「被引用」虚高 **10 倍**

⚖ v2 的正则还有一条 `(?<!/)\w+\.(?:db|json|…)`，
⚖ 于是 `.runtime/_bp_trial/backup.db` 只因全仓某处出现过字符串 `backup.db`
就被判「被引用」。

⚖⚠ 后果：被引用从 **132.8 GiB** 虚高到 **124.8 GiB**（其中 `.db` 120.5 GiB）
⇒ ⛔ **几乎所有库文件都被误判成在用** ⇒ 清单会告诉你「几乎删不掉」。

⚗⇒ **判别式**：一个判据若**随名字的常见程度**变化，它就不是在判「有没有引用」。
⚖ 修法：只认**带斜杠**的 token。

### 2.3 🔴🔴 文档提及被当成引用 ⇒ 永久保护一切被记录过的路径

⚖ 修完 2.2 后仍有错：`.runtime/paper_reading_desktop_20261015/data/papers.db`
（**3.78 GiB**）被判「被引用」，而全仓唯一的「引用」是

    CLAUDE.md:7768  `…（3,880 MiB，Oct 15 23:55）`     ← **一句文档描述**

⚗ **凡是写进文档的路径都会被永久保护**，⛔ 而文档里绝大多数路径是「已记录的实验」。

✅ 修法：引用语料**排除** `*.md/*.markdown/*.rst/*.txt` ⇒
被引用从 122 个 / 10.0 GiB 降到 **24 个 / 1.0 GiB**，
⚖ 且受保护目录正确回到 **3.9 GiB**（那 3.78 GiB 的 `papers.db` 归位）。

⚗⇒ **判别式**：引用判据若**因为被记录过**就判「在用」，
⚖ 那它保护的是**知识**而不是**文件** ⇒ 删不掉任何东西。

---

## 三、🔴 那 24 个「在用」的里有一大半是**测试夹具**

⛔ **删 `.runtime` 会红测试。** 被跟踪文件引用的 24 项中：

| 被谁引用 | 文件 |
|---|---|
| `tests/core/test_appendix_section_letters.py` | `.runtime/probe_random_scale.py` · `probe_patch_effect3.py` · `probe_db_impact.py` |
| `tests/scripts/test_migrate_embeddings_fp16.py` | `.runtime/mut_migrate_fp16.py` |
| `tests/app/backend/test_papers_interest_sort.py` | `.runtime/mut_interest_sort.py` |
| `tests/workflows/test_run_progress_channel.py` | `.runtime/probe_progress.py` |
| `tests/skills/test_paper_evidence_audit.py` | `.runtime/mut_paper_evidence_audit.py` |
| `db/arxiv_pull.py` · `skills/arxiv_search.py` | `.runtime/probe_v12_replay.py` |
| `core/embed_codec.py` | `.runtime/probe_fp16_embeddings.py` |
| `workflows/engine.py` · `app/frontend/js/workflow-client.js` | `.runtime/probe_async.py` |
| `app/frontend/js/papers.js` | `.runtime/check_papers_js.mjs` |
| `scripts/backfill_proceedings.py` | `.runtime/fetch_pmlr_v306.sh` · `_mutbak/papers.db.bak-acl`（0.55 GiB） |
| `scripts/rebuild_meta_fts.py` | `.runtime/_mutbak/papers.db.bak-before-ccf`（0.22 GiB） |
| `tests/e1/test_chat_citation_loop_e2e.py` | `_mutbak/papers.db.bak-before-abstract-backfill-…`（0.24 GiB） |

⚠⚠ **且它们全在 gitignore 里** ⇒ ⚖ 「未纳入版本控制」这个事实
⚖ **让这些测试依赖上了本机临时件** ⇒ ⛔ 换台机器这些测试直接报错。

⚗ **这是一个独立于「删多少」的发现**：⚠ 判据的**可移植性**问题，
⚖ 与空间无关，但同样归本仓的债。

---

## 四、⛔ 删之前必须先解决的三件事

1. 🔴 **那 24 项不能删**（含 1.0 GiB 与全部测试夹具）
2. ⚠ **24 个测试夹具不在版本控制里** ⇒ ⚠ 换机器即红
   ⇒ ✅ 正确修法是**把它们纳入跟踪**（或让测试改用 `tmp_path`），
   ⚖ **不是**「反正不删就没事」
3. 🔒 `paper_reading_desktop_20261015/data/papers.db`（3.78 GiB）
   ⚠ **不是主库备份，是另一个应用的数据目录** ⇒ 已在清单里标 `protected=1`

---

## 五、⚠ 一条会被误用的数

⚖ 单看「未引用 256.7 GiB」，很容易直接推出「删掉能回收 256.7 GiB」。
⚠⚠ **不能**：

- ⚖ 其中 `.pdf` 30.2 GiB（6,859 个）是**论文原文**，⛔ 不在实验产出目录里，
  ⚖ 删掉 = **丢全文**，而全文回填正是子问题① 刚做完的工作
- ⚖ `.dylib` 19.1 GiB + `.so` 16.0 GiB 是 **dist/venv 依赖**，
  ⚖ 删了要重装
- ⚖ **真正安全的那部分是「实验产出目录里的整份 `papers.db` 副本」**

⇒ ⚖ **建议口径：只处理清单里 `experiment_dir` 非 `(顶层)` 且 `gib ≥ 1` 的条目**，
⚖ 顶层备份单独过目。

---

## 六、🔴🔴 订正：「24 个 / 1.0 GiB 在用」是**错的**，实测依赖为 **0**

⚠ 上一版按「路径 token 出现在**非文档语料**里」判定「被代码引用」，
⚖ 得 24 个 / 1.0 GiB，并据此写下「**删 `.runtime` 会红测试**」。

### 🔴 两条反证

**① 单跑就绿** —— `tests/core/test_appendix_section_letters.py` 打出来 **28 passed**，
⚖ 而那三处 `.runtime/probe_*.py` 在 **docstring 第 56~58 行**，
⚖ 是「这些探针做过什么」的**说明文字**。

**② 三个大 `.db` 的「引用」全在注释里**：

| 文件 | 引用位置 | 性质 |
|---|---|---|
| `.runtime/_mutbak/papers.db.bak-acl`（0.55 GiB） | `scripts/backfill_proceedings.py:6` | ⚠ 模块 docstring 里的 **CLI 用法示例** |
| `.runtime/_mutbak/papers.db.bak-before-ccf`（0.22 GiB） | `scripts/rebuild_meta_fts.py:34` | ⚠ docstring |
| `.runtime/_mutbak/papers.db.bak-before-abstract-backfill-…`（0.24 GiB） | `tests/e1/…e2e.py:106` | ⚠ 那段变更历史里记的**还原路径** |

### ✅ 判决：受控对照（`.runtime/depcheck_controlled.py`）

⚖ **同状态下**（同一份代码、同一份库）只改 24 个文件的名字，重跑同样 8 个目录，
⚖ **逐条 diff 失败清单**：

| | 失败 | 通过 | 跳过 |
|---|---:|---:|---:|
| 基线（不改名） | **31** | 5117 | 5 |
| 改名后 | **31** | 5116 | 6 |

⚖ **双向差集都为空**：

    只在改名后出现（真依赖的证据）：（空）
    只在基线出现（被掩盖的修复）：  （空）

⇒ ✅ **那 24 个文件没有任何一个是测试的运行依赖。**
⚖ 还原检查：**24/24 原位 · 仍带后缀 0 个** ✅

⚠⚠ **第一版探针（31 vs 36）那个差是假的** —— ⚖ 它跑在截断修复**之前**、
⚖ 基线跑在**之后**，⚗ **两次跑之间动过代码，比较作废**。
⚗⇒ **判别式**：**两次测量之间只要动过任何东西，差值就是噪音。**

### ⚠⚠ 「不是运行依赖」⛔ **不等于「可以删」**

⚖ 那 3 个 `.db`（1.0 GiB）不是依赖，但它们是
`test_chat_citation_loop_e2e.py` 那段变更历史里**记着的还原路径**
⇒ 🔴 **删了就再也回滚不了那几次操作**。

⚖⇒ **正确的分类是三档，不是两档**：

| 档 | 判据 | 本次量到 |
|---|---|---:|
| ✅ **运行依赖** | 被真正打开 | **0 个** |
| 🔒 **还原材料** | 被文档记为备份路径 | 3 个 / 1.0 GiB |
| 🔒 **受保护目录** | 不是主库备份的应用数据目录 | 38 个 / 3.9 GiB |
| ⛔ **可考虑删** | 上面三档都不是 | 约 **252 GiB** |

⚗⇒ **判别式**：「没被引用」只排除了**第一种**用途。
⚖ **备份的价值不在于被读，而在于能被还原** ——
⛔ 用「有没有人读它」去决定「能不能删备份」，会把唯一的退路删掉。
