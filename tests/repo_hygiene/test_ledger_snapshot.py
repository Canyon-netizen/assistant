# -*- coding: utf-8 -*-
"""账本（`docs/knowledge/ledger.md`）的**机器核对** —— 让「现在是什么状况」不会悄悄过期。

## 为什么要有这条（2026-10-20 实测）

⚖ 目标里明写：「好让任何一个新会话接手时看到的……是**一本能接着往下推的账**：
**现在是什么状况**」⇒ 账本里的「现在」必须真的是现在。

⚠⚠ 实测：本仓的账本体量数**漂过三次都没人知道**
（`10,023 → 10,858 → 11,694 → 12,143` 行，`docs/knowledge/INDEX.md` 自己记着前两次）
⇒ ⚖ **根因不是有人忘了改，是没有任何东西会因此变红。**

⇒ 现在的做法：

1. `CLAUDE.md` 里有一行机器可读的 `<!-- debts-snapshot: {...} -->`（**权威**），
   由 `scripts/release/update_debts_snapshot.py` 刷新、由
   `tests/app/backend/test_papers_debts_real_library.py` 拿真库实时数核对；
2. 账本里写**逐字相同**的一行（`<!-- ledger-snapshot: {...} -->`）⇒ 账本**不另立真相**；
3. **本文件**逐字比对这两行 ⇒ 账本一旦跟权威漂了，当场变红。

⚖⚠ **为什么是「逐字相同」而不是「账本自己再量一遍」**：
同一个量只能有**一个测量点** —— 两处各量一遍，迟早分叉。
⚖ 测量仍然只有 `update_debts_snapshot.measure()` 那一条路（与界面同源）。

⚖ 本守卫的三条纪律（照抄本仓既有的判据纪律）：

* **① 尺子住在产品之外**：本文件**不量**真库，只比两行**已经各自被核对过**的文本
  ⇒ 它不会引入第二个真相源。
* **② 判据的两端要来自不同来源**：左端 = 账本里的行，右端 = `CLAUDE.md` 里的行
  ⇒ 两边是**两个文件**，不会「自己跟自己比」。
* **③ 每条判据都要能被证伪**：文件末尾有一条变异自证（把账本里的数改坏 ⇒ 必须变红）。
"""
from __future__ import annotations

import io
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LEDGER_MD = os.path.join(ROOT, "docs", "knowledge", "ledger.md")
CLAUDE_MD = os.path.join(ROOT, "CLAUDE.md")

#: 机器可读快照的定位串（**必须带行锚**，否则会匹配到正文里的说明那一行）
#:
#: ⚠⚠ **这里是模板字符串，不是编译好的 Pattern** ——
#: `re.compile()` 返回的 `Pattern` 对象**不支持 `%` 格式化**
#: ⇒ 第一版写成 `re.compile(...)` 然后 `_SNAP % tag` ⇒ 一调用就 `TypeError`
#: ⇒ 改成「留模板 + 每次现编译」。
_SNAP_TMPL = r"^<!--\s*%s:\s*(\{.*\})\s*-->\s*$"

#: 账本必须有的四个格子（目标原话）
_REQUIRED_SECTIONS = (
    "现在是什么状况",
    "哪些结论有实测支撑",
    "哪些是欠着的债",
    "下一步能动什么",
)

#: 账本里引用的判据文件（`pytest <路径>` 形式）
_CITED = re.compile(r"pytest\s+([\w./-]+\.py)")

#: ⚠⚠ **账本里「去复核」的路径大部分是裸路径**（`tests/…py` / `scripts/…py` / …）
#:    ⇒ 只抓 `pytest <路径>` 会漏掉一大片 ⇒ ⇒ 这里扫**所有**像路径的 token。
#:
#: ⚠ 四类必须放过（否则会误报）：
#:   ① **裸文件名**（没有目录）⇒ 它是**相对于它所在段落**的，不能按仓库根算
#:      （账本里 `chat.py` / `library.py` 这种写法到处都是）
#:   ② `.runtime/…` —— 探针**本来就不在 git 里**（账本明说「按描述重建」）
#:   ③ 含 `*` 的 —— 那是**模式**不是文件（`.runtime/mut_*.py`）
#:   ④ 含 `...` 的 —— 那是**占位写法**（`dist/.../SOURCE_MANIFEST.json`）
#:   ⑤ `文件:行号` ⇒ 剥掉 `:NNN` 再看
#:
#: ⚖ **只查「带目录」的 token** ⇒ 那一类才是**仓库根相对**的 ⇒ 才有意义。
_PATHISH = re.compile(
    r"(?<![\w/.])([\w][\w./-]*/[\w./-]*\.(?:py|md|sh|json|sql|html|js|mjs|css|txt))(?::\d+)?")

#: 账本里的相对链接
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_SKIP = ("http://", "https://", "mailto:", "#")

#: 允许不存在的路径前缀（**探针区**：不在 git 里 ⇒ 账本明写「按描述重建」）
#:
#: ⚠ 2026-10-21 补 `memory_store/` 与 `plans/` —— **运行期/本机目录**，与 `.runtime/` 同一类：
#:   · `memory_store/`：`.gitignore:5` 有，`git ls-files memory_store/` **零输出**
#:     ⇒ 运行期数据目录（真库、状态文件、记忆）
#:   · `plans/`：**用户决定不纳入 git**（CLAUDE.md 核心约定第 3 条）⇒ 规划文档**只在本机**
#:   ⇒ 那里面**本来就不该有任何被跟踪的文件**。
#: ⚖ 而账本**必须**能点名这两类东西（例：`memory_store/arxiv_pull_state.json`
#:   是夜间任务写的拉取状态文件；`plans/…` 是规划文档的位置）。
#: ⚠⚠ **为什么以前没报**：账本里点名的是 `memory_store/papers.db`，
#:   而 `.db` **不在**上面那条扩展名清单里 ⇒ 它是**碰巧**漏过去的，
#:   ⚠ **不是设计**。一旦有人点名一个 `.json` 形态的运行期文件
#:   （`arxiv_pull_state.json` 正是）⇒ 守卫立刻变红，
#:   而**红的原因与账本对不对毫无关系**（那台机器上有没有真库而已）
#:   ⇒ 那是**假红**：它会让下一个人去改一个没写错的账本。
#: ⇒ 把这两类放进豁免名单 = **承认它们是本机目录**。
#: ⚖ **豁免的是「这两类」，不是「任何路径」**：仓库里的路径（`tests/` /
#:   `scripts/` / `core/` / `app/` …）**照旧全查**（见下面的变异自证）。
_ALLOW_MISSING_PREFIX = (".runtime/", "memory_store/", "plans/")

#: 历史轮次收据边界（§6 起为只追加的历史自曝与收据；§1–§5 为活跃操作区）
_HIST_LOG_HEAD = re.compile(r"^## 6\.", re.M)


def _active_sections(text: str) -> str:
    """截出账本活跃操作区（§1–§5，到 `## 6.` 历史轮次收据之前）。

    ⚖ §6.x 与 §7 是只追加不篡改的历史收据，保留当年路径原貌；
    活跃区（现状 / 结论 / 债表 / 下一步 / 维护规则）的路径必须全部指向仓内现存文件。
    """
    m = _HIST_LOG_HEAD.search(text)
    assert m is not None, "账本里找不到 `## 6.` 历史收据边界 ⇒ 无法安全划分活跃区"
    return text[:m.start()]


def _missing_active_paths(text: str, root: str = ROOT) -> list:
    """返回账本活跃区（§1–§5）里不存在的路径列表（去重排序）。"""
    missing = []
    for m in _PATHISH.finditer(_active_sections(text)):
        raw = m.group(1)
        if "*" in raw or "..." in raw:
            continue
        if raw.startswith(_ALLOW_MISSING_PREFIX):
            continue
        if not os.path.exists(os.path.join(root, raw)):
            missing.append(raw)
    return sorted(set(missing))


def _read(path: str) -> str:
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def _snap_re(tag: str):
    """按标签名现编译定位串（⚠ `Pattern` 不支持 `%`，见 `_SNAP_TMPL` 的注释）。"""
    return re.compile(_SNAP_TMPL % re.escape(tag), re.M)


def _snapshot(text: str, tag: str) -> dict:
    hit = _snap_re(tag).search(text)
    assert hit, "找不到 `<!-- %s: {...} -->` 那一行" % tag
    data = json.loads(hit.group(1))
    assert isinstance(data, dict) and data, "快照是空的"
    return data


def _n(x) -> str:
    return "{:,}".format(int(x))


class TestLedgerSnapshot(unittest.TestCase):

    def setUp(self):
        self.ledger = _read(LEDGER_MD)
        self.claude = _read(CLAUDE_MD)

    # ---------------- D1 两行必须逐字相同 ----------------
    def test_D1_账本的行与权威的行逐字相同(self):
        """⚠ 账本**不另立真相**：它那一行必须与 `CLAUDE.md` 那一行**一模一样**。"""
        la = _snap_re("ledger-snapshot").search(self.ledger)
        lb = _snap_re("debts-snapshot").search(self.claude)
        self.assertIsNotNone(la, "账本里找不到 `<!-- ledger-snapshot: {...} -->` 那一行")
        self.assertIsNotNone(lb, "CLAUDE.md 里找不到 `<!-- debts-snapshot: {...} -->` 那一行")
        self.assertEqual(
            la.group(1), lb.group(1),
            "账本的快照与权威的快照不一致\n"
            "  账本     ：%s\n  权威     ：%s\n"
            "⇒ 刷新：.venv/bin/python scripts/release/update_ledger_snapshot.py"
            % (la.group(1)[:200], lb.group(1)[:200]))

    # ---------------- D1b 「库的结构」那一组：账本镜像 vs 权威行 ----------------
    def test_D1b_库结构的账本镜像与权威行逐字相同(self):
        """⚖ 同一套纪律，第二组数（第十六轮加）。

        ⚖ **「库的结构」那一组数**（fts 形状 / page_size / user_version / rowid 对齐率）
        曾经是本账本里**唯一没有守卫**的现状 ⇒ 它会悄悄漂
        ⇒ 而它恰好是「真库有没有被迁过」的**唯一证据**
        （实测：真库早就迁完了，账本还写着「还没迁」）。

        ⇒ 权威行在 `CLAUDE.md`，镜像行在账本 ⇒ 本条**逐字**比对。
        """
        la = _snap_re("structure-snapshot").search(self.ledger)
        lb = _snap_re("structure-snapshot").search(self.claude)
        self.assertIsNotNone(la, "账本里找不到 `<!-- structure-snapshot: {...} -->` 那一行")
        self.assertIsNotNone(lb, "CLAUDE.md 里找不到 `<!-- structure-snapshot: {...} -->` 那一行")
        self.assertEqual(
            la.group(1), lb.group(1),
            "「库的结构」那一组：账本与权威不一致\n"
            "  账本：%s\n  权威：%s\n"
            "⇒ 刷新：.venv/bin/python scripts/release/update_structure_snapshot.py"
            % (la.group(1)[:200], lb.group(1)[:200]))

    # ---------------- D2b 「库的结构」那四个数不许与机器行漂移 ----------------
    def test_D2b_账本表格里的结构数与机器行逐项对得上(self):
        """⚠ 正文里那四个数是机器行**展开**出来的 ⇒ 对不上就是漂了。

        ⚖⚠ **按库分桶**（第十六轮改）：同一个项目里有**两份不同的库**
        （真库 `regular`/未迁 · 服务器副本 `external`/已迁）⇒
        ⇒ 「库的结构」那一组**不能钉成全局真相** ⇒ 快照是一张**按库路径分桶的表**
        ⇒ ⇒ 账本里**每一桶**都要有一行，写着它那四个数。

        ⚖ 每个数的**写法**都定死：
        `fts 形状` 用反引号包起来、`page_size` / `user_version` 原样写、
        对齐率写成 **100.0%**（一位小数）。
        """
        snap = _snapshot(self.ledger, "structure-snapshot")
        libs = snap.get("libraries")
        self.assertTrue(isinstance(libs, dict) and libs,
                        "「库的结构」快照里没有 libraries 表 ⇒ 那一组又退回「全局真相」了")
        for key, entry in libs.items():
            for field in ("fts_shape", "page_size", "user_version", "rowid_align_pct"):
                self.assertIn(field, entry,
                              "库 %s 的记录里缺字段 %r" % (key, field))
            lines = [ln for ln in self.ledger.splitlines() if key in ln]
            self.assertTrue(lines, "账本里没有提到库 %s 的那一行" % key)
            block = "\n".join(lines)
            self.assertIn("`%s`" % entry["fts_shape"], block,
                          "账本里找不到 %s 的 fts 形状 `%s`" % (key, entry["fts_shape"]))
            self.assertIn("`%d`" % int(entry["page_size"]), block,
                          "账本里找不到 %s 的 page_size %d" % (key, int(entry["page_size"])))
            self.assertIn("`%d`" % int(entry["user_version"]), block,
                          "账本里找不到 %s 的 user_version %d"
                          % (key, int(entry["user_version"])))
            self.assertIn("**%.1f%%**" % float(entry["rowid_align_pct"]), block,
                          "账本里找不到 %s 的 rowid 对齐率 %.1f%%"
                          % (key, float(entry["rowid_align_pct"])))

    # ---------------- D2 表格不许与机器行漂移 ----------------
    def test_D2_账本表格里的数与机器行逐项对得上(self):
        """⚠ 正文里的数是机器行**展开**出来的 ⇒ 对不上就是漂了。"""
        snap = _snapshot(self.ledger, "ledger-snapshot")
        want = [
            ("论文", _n(snap["papers"])),
            ("块", _n(snap["blocks"])),
            ("有向量", _n(snap["vectors"])),
            ("引用未核实", _n(snap["citations_unverified"])),
            ("碎块", _n(snap["short_blocks"])),
            ("空块", _n(snap["empty_blocks"])),
            ("无小节名", _n(snap["no_section_blocks"])),
            ("向量缺口", _n(snap["miss_blocks"])),
            ("篇数", _n(snap["miss_papers"])),
        ]
        for label, value in want:
            self.assertIn(value, self.ledger,
                          "账本里找不到「%s」的当前值 %s ⇒ 表格与机器行漂移了"
                          % (label, value))
        cover = 100.0 * float(snap["vectors"]) / max(1.0, float(snap["blocks"]))
        self.assertIn("**%.1f%%**" % cover, self.ledger,
                      "账本里的块级向量覆盖率与机器行算出来的 %.1f%% 对不上" % cover)

    # ---------------- D3 四个格子不许缺 ----------------
    def test_D3_四个格子都在(self):
        """⚠ 账本被删成半本 = 接手的人看不到「下一步能动什么」。"""
        for sec in _REQUIRED_SECTIONS:
            self.assertIn(sec, self.ledger, "账本里缺这一格：%s" % sec)

    # ---------------- D4 引用的判据文件必须存在 ----------------
    def test_D4_引用的判据文件都存在(self):
        """⚠ 账本指向一个不存在的判据 = 「复核」这句话是空的。"""
        for path in sorted(set(_CITED.findall(self.ledger))):
            full = os.path.join(ROOT, path)
            self.assertTrue(os.path.exists(full),
                            "账本引用了不存在的判据文件：%s" % path)

    # ---------------- D4b 账本活跃区（§1–§5）里像路径的 token 都得存在 ----------------
    def test_D4b_账本里的路径都存在(self):
        """⚠⚠ D4 只抓 `pytest <路径>` ⇒ **裸路径全漏掉**。

        ⚖ 账本活跃区（§1–§5：现状 / 结论 / 债表 / 下一步 / 维护规则）里
        「怎么自己复核」那一列 mostly 是**裸路径**
        （`tests/…py` / `scripts/…py` / `core/…py`）⇒ ⇒ 只抓 pytest 形式
        等于**大部分复核入口没人守** ⇒ ⇒ 这里扫活跃区里**所有**像路径的 token；
        §6.x / §7 是只追加的历史轮次收据，不篡改历史路径原貌。

        ⚠ 三类放过（否则误报）：
          ① `.runtime/…` / `memory_store/…` / `plans/…`（运行期或仓外目录）
          ② 含 `*` 或 `...` 的（**模式/占位**不是文件）
          ③ `文件:行号` ⇒ 剥掉 `:NNN` 再看
        """
        missing = _missing_active_paths(self.ledger)
        self.assertEqual(
            missing, [],
            "账本活跃区（§1–§5）里这些路径不存在 ⇒ 「怎么自己复核」那一列指不到东西：%s"
            % missing)

    # ---------------- D5 相对链接必须能打开 ----------------
    def test_D5_相对链接都能打开(self):
        """⚠ 与 `test_md_links.py` 互补：那条只管**被跟踪**的 md，这条管账本自己。"""
        base = os.path.dirname(LEDGER_MD)
        for _text, target in _LINK.findall(self.ledger):
            if target.startswith(_SKIP):
                continue
            full = os.path.normpath(os.path.join(base, target))
            self.assertTrue(os.path.exists(full),
                            "账本里的链接打不开：%s（解析成 %s）" % (target, full))

    # ---------------- 变异自证 ----------------
    def test_变异_把账本里的数改坏会变红(self):
        """⚗ 「有一条守卫」与「它有牙齿」是两件事 ⇒ 下面证一次牙齿。"""
        good = _snap_re("ledger-snapshot")
        hit = good.search(self.ledger)
        self.assertIsNotNone(hit)
        broken = self.ledger.replace(hit.group(1), '{"papers": 1}', 1)
        self.assertNotEqual(broken, self.ledger, "变异没改成")
        a = good.search(broken)
        b = _snap_re("debts-snapshot").search(self.claude)
        self.assertNotEqual(
            a.group(1), b.group(1),
            "改坏之后 D1 竟然还成立 ⇒ 它没有牙齿")

    def test_变异_活跃区出现不存在路径必须让D4b变红(self):
        """⚗ 证明收束到活跃区（§1–§5）后的 D4b 依然有牙齿，且不会误伤 §6 历史收据。"""
        anchor = "## 1. 现在是什么状况\n"
        self.assertIn(anchor, self.ledger, "账本里找不到 §1 锚点 ⇒ 变异台前提不成立")
        ghost_active = "scripts/nonexistent_active_probe_for_d4b_mutation.py"
        broken_active = self.ledger.replace(
            anchor, anchor + "\n复核：`%s`\n" % ghost_active, 1)
        self.assertIn(
            ghost_active, _missing_active_paths(broken_active),
            "在活跃区 §1 注入不存在路径后，D4b 竟然没抓到 ⇒ 它没有牙齿")

        ghost_hist = "scripts/historical_only_probe_for_d4b_mutation.py"
        with_hist = self.ledger + "\n历史注记：`%s`\n" % ghost_hist
        self.assertNotIn(
            ghost_hist, _missing_active_paths(with_hist),
            "§6 之后的历史注记路径不应触发活跃区 D4b 误报")


if __name__ == "__main__":
    unittest.main()
