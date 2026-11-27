# 工作流水线：五个 skill

> 这条流水线是**给本项目定流程**的，不是给别人看的仪式。
> 它的每一条都在本仓有**真实材料**（真的踩过的坑、真的存在的文件、真的跑过的命令）。

## 顺序

```
找一手依据  →  把决定写成规格  →  先写会红的判据  →  审改动  →  交接
   ①                ②                   ③              ④        ⑤
```

| # | skill | 回答什么 | 落点 |
|:-:|---|---|---|
| ① | [`find-first-hand-evidence`](find-first-hand-evidence/SKILL.md) | 这个数在量什么？口径钉死了吗？ | `docs/knowledge/ledger.md` §2 |
| ② | [`write-spec`](write-spec/SKILL.md) | 改成什么样算对？边界与「量不到」时说什么？ | 规格 → 模块 docstring / 判据 |
| ③ | [`write-failing-test`](write-failing-test/SKILL.md) | 判据现在是红的吗？它有牙齿吗？ | `tests/` |
| ④ | [`review-change`](review-change/SKILL.md) | 提交的那一版自己跑得起来吗？混进别人的了吗？ | 提交前 |
| ⑤ | [`handover`](handover/SKILL.md) | 下一个会话/下一个人从哪儿接着推？ | `docs/knowledge/ledger.md` |

## 流水线在真实材料上跑过

⚖ 这五个 skill 描述的做法**已经在本项目里跑过至少九轮**
（每一轮 = 一笔可运行的提交 + 一条先红后绿的判据 + 一次账本更新 + 一次如实交接）
⇒ 它们是**总结**出来的，⛔ **不是**凭空设计的。

⚖⚖ **而且写完的当天就被用过一次**（自审这一轮改动）⇒ 当场抓到**五处真错**：
一条判据路径写错了 · 新守卫自己有一个 `TypeError` bug ·
账本里一条债的**处方**写错了（把「**故意如此**的 8192」误当成「口径不一致」）·
一条断言**该收窄**（两个状态源被当成了一个）·
在 `CLAUDE.md` 常驻区加了一行 ⇒ **打破了注入字节预算**（32,851 > 32,768）⇒ 撤回。
⇒ **它们不是文档，是尺子** —— 拿来量自己这一轮。

⚖ 现成的材料：

| 想看 | 去哪儿 |
|---|---|
| 判据的牙齿怎么自证 | `.runtime/mut_*.py`（变异台账：12/12 · 15/15 · 9/9 …） |
| 假绿灯的四类形态 | `docs/dev/false-green-patterns.md` |
| 账本长什么样 | `docs/knowledge/ledger.md` |
| **现在能做什么（下一步）** | `docs/knowledge/ledger.md` §4 |
| 交接长什么样 | `docs/dev/handoff-colleague-2026-10-14.md` |
| 现在的状况 | `docs/knowledge/ledger.md` §1 |

## 用法

⚠ 这几个 skill **在 `.claude/skills/` 下也能用**（目录结构与 Claude Code 的技能一致）：

```bash
cp -R docs/agents/skills/* ~/.claude/skills/
```

⚠ 本仓**不**把它们装进 `skills/`（那是**应用自己的领域 skill**，
由 `skills/registry.json` + YAML 注册，⛔ 与 agent 工作流无关 —— 混在一起会让
`registry.py` 去 import 一个不是 skill 的东西）。

## 为什么要有这条流水线

⚖ 因为本仓最贵的失败模式**不是写不出代码，是「看起来对」**：

- 判据全绿，而它量的是**自洽**不是**正确**；
- 状态报 `ok`，而那批数据的向量覆盖是 **0.0%**；
- 账本里的数**漂过三次**，没有任何东西变红；
- 上一笔提交在 HEAD 上**根本跑不起来**，而工作区的判据是绿的。

⇒ 这五个 skill 就是针对这四件事的**流程化**：
**量 → 写清楚 → 先红 → 审 → 交班**。
