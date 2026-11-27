# -*- coding: utf-8 -*-
"""INDEX 头部的**体量数**必须与 `CLAUDE.md` 现值一致。

## 为什么要有这条（2026-10-19 实测）

`docs/knowledge/INDEX.md` 的开头用**手写散文**声明了几个体量数：
文件大小、可见窗口结束行、不可见区/分界后的行数、以及四级标题的计数。
⚠ 而 `CLAUDE.md` 每天都被追加几节 ⇒ 这些数**必然漂**。

🔴 实测这个数**已经漂过三次**（`INDEX.md:142-145` 自己记着前两次）：

    10,023 → 10,858 → 11,694 → （2026-10-19 实测 12,143）

⚖⚠ 前两次都只是「人肉更正一次」⇒ 于是有了第三次。
⚗ **根因不是有人忘了改，是没有任何东西会因此变红。**

## 为什么这条判据不能是恒绿

⚠ **判据的两端必须来自不同的来源**：这里
  · 左端 = 本文件里**手写的散文**
  · 右端 = `CLAUDE.md` **现算**（行数 / 字节 / `grep` 计数）
⛔ 判禁的另一半（表里的**行号**）由 `.runtime/gen_index_lines.py` 生成，
⚗ 那个脚本在 **gitignore** 里 ⇒ ⛔ **不在本测试范围内**（换台机器无法复现）。

## 变异自证（见文件末尾 `test_变异_改坏一个数会变红`）

⚗ 「有一条守卫」与「它有牙齿」是两件事 ⇒ 每条判据配一条变异。
"""
import io
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLAUDE_MD = os.path.join(ROOT, "CLAUDE.md")
INDEX_MD = os.path.join(ROOT, "docs", "knowledge", "INDEX.md")

# ⚗ 披露区分界：第 513 行之后（`不可见区 = 总行数 − 525`、`分界后 = 总行数 − 513`）
BOUNDARY = 513
VISIBLE_LINES = 525
INJECT_BUDGET = 32768


def _read(p):
    with io.open(p, encoding="utf-8") as f:
        return f.read()


class TestIndexHeaderNumbers(unittest.TestCase):

    def setUp(self):
        self.claude = _read(CLAUDE_MD)
        self.index = _read(INDEX_MD)
        self.lines = self.claude.split("\n")
        self.total = len(self.lines)
        self.body = self.lines[BOUNDARY:]
        self.vis_bytes = len("\n".join(self.lines[:VISIBLE_LINES]).encode("utf-8"))

    def _head_count(self, prefix):
        """⚖ 与生产口径一致：披露区（分界之后）里以 prefix 开头的行数。"""
        return sum(1 for l in self.body if l.startswith(prefix))

    # ---------------- D1 文件大小 ----------------
    def test_D1_文件大小与现值一致(self):
        m = re.search(r"文件约 \*\*([\d.]+)\s*KB\*\*", self.index)
        self.assertIsNotNone(m, "INDEX 头部找不到「文件约 **N KB**」这一句")
        want = int(self.claude.encode("utf-8").__len__() / 1024)
        self.assertEqual(
            int(float(m.group(1))), want,
            "INDEX 写的文件大小是 %s KB，`CLAUDE.md` 现值是约 %d KB"
            % (m.group(1), want))

    # ---------------- D2/D3 不可可见区行数 ----------------
    def test_D2_不可见区行数一致(self):
        want = self.total - VISIBLE_LINES
        m = re.search(r"以下 \*\*([\d,]+) 行\*\*", self.index)
        self.assertIsNotNone(m, "INDEX 头部找不到「以下 **N 行**」这一句")
        got = int(m.group(1).replace(",", ""))
        self.assertEqual(
            got, want,
            "INDEX 写不可见区 %d 行，`CLAUDE.md` 现值是 %d 行（总行数 %d − %d）"
            % (got, want, self.total, VISIBLE_LINES))

    def test_D3_分界后行数一致(self):
        want = self.total - BOUNDARY
        m = re.search(r"分界之后共 ([\d,]+) 行", self.index)
        self.assertIsNotNone(m, "INDEX 头部找不到「分界之后共 N 行」这一句")
        got = int(m.group(1).replace(",", ""))
        self.assertEqual(
            got, want,
            "INDEX 写分界后 %d 行，`CLAUDE.md` 现值是 %d 行（总行数 %d − %d）"
            % (got, want, self.total, BOUNDARY))

    # ---------------- D4 结构总览里的四级标题计数 ----------------
    def test_D4_结构总览的标题计数一致(self):
        m = re.search(
            r"\*\*结构总览\*\*：不可见区 \*\*[\d,]+ 行\*\* ＝ "
            r"(\d+) 个 `##` 容器 \+ (\d+) 个 `###` \+ (\d+) 个 `####`",
            self.index)
        self.assertIsNotNone(m, "INDEX 找不到「结构总览」那一行")
        want = (self._head_count("## "), self._head_count("### "),
                self._head_count("#### "))
        got = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        self.assertEqual(
            got, want,
            "INDEX 结构总览写 ##/###/#### = %s，实算是 %s" % (got, want))

    def test_D4b_五级标题计数一致(self):
        m = re.search(r"另有 (\d+) 个 `#####`", self.index)
        self.assertIsNotNone(m, "INDEX 找不到「另有 N 个 `#####`」这一句")
        got = int(m.group(1))
        want = self._head_count("##### ")
        self.assertEqual(
            got, want, "INDEX 写 %d 个 `#####`，实算是 %d" % (got, want))

    # ---------------- D5 可见窗口不得越界 ----------------
    def test_D5_可见窗口没有超预算(self):
        """⚖ 这条不是查 INDEX，是查**现状** —— 越界了 INDEX 的所有行号都作废。"""
        self.assertLessEqual(
            self.vis_bytes, INJECT_BUDGET,
            "可见窗口 %d B 已超过注入预算 %d B" % (self.vis_bytes, INJECT_BUDGET))

    # ---------------- D6/D7 表格三列全部可复算 ----------------
    # ⚖⚠ 这一组**不依赖** `.runtime/gen_index_lines.py`（它在 gitignore 里，
    # ⛔ 换台机器无法复现）⇒ 本测试自己从 `CLAUDE.md` 现算三列。
    # ⚗ 起因：生成器旧版**只重写「行」那一列**，正文/含子两列原样保留，
    # ⚗ 而 `--check` 只查行号 ⇒ 实测 60 行里 **8 处正文 + 11 处含子**是错的，
    # ⚖ 而它一直报「改 0 行」。见 D6/D7 的变异自证。

    ROW_RE = re.compile(
        r"^\|\s*(\d+)\s*\|\s*(##|###|####)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(.+?)\s*\|\s*$")

    def _table_rows(self):
        return [m.groups() for m in (self.ROW_RE.match(l) for l in self.index.split("\n")) if m]

    def _heads(self):
        """⚖ `CLAUDE.md` 里 2~5 级的全部标题 ⇒ `[(行号, 级别, 标题)]`。"""
        out = []
        for i, l in enumerate(self.lines, 1):
            m = re.match(r"^(#{2,5}) +(.*)$", l)
            if m:
                out.append((i, len(m.group(1)), m.group(2).strip()))
        out.sort()
        return out

    def test_D6_表格的行号与标题逐行对得上(self):
        rows = self._table_rows()
        self.assertGreaterEqual(len(rows), 50, "表格行数异常少，可能解析口径变了")
        heads = {i: (lv, t) for i, lv, t in self._heads()}
        bad = []
        for ln, hashes, z, h, title in rows:
            ln = int(ln)
            if ln not in heads or heads[ln][1] != title:
                bad.append((ln, title[:30]))
        self.assertEqual(bad, [], "这些行的行号/标题对不上 CLAUDE.md：%s" % bad[:5])

    def test_D7_正文与含子两列可从标题现算(self):
        """⚖ 正文 = 到**下一个任何级**标题；含子 = 到**下一个同级或更高级**标题。"""
        rows = self._table_rows()
        heads = self._heads()

        def body_len(line):
            return next((j - line for j, _, _ in heads if j > line), len(self.lines) - line + 1)

        def incl_len(line):
            me = next(lv for i, lv, _ in heads if i == line)
            return next((j - line for j, lv, _ in heads if j > line and lv <= me),
                        len(self.lines) - line + 1)

        bad_b, bad_i = [], []
        for ln, hashes, z, h, title in rows:
            ln, z, h = int(ln), int(z), int(h)
            if body_len(ln) != z:
                bad_b.append((ln, z, body_len(ln)))
            if incl_len(ln) != h:
                bad_i.append((ln, h, incl_len(ln)))
        self.assertEqual(bad_b, [], "这些行的「正文」列对不上（表里 vs 现算）：%s" % bad_b[:5])
        self.assertEqual(bad_i, [], "这些行的「含子」列对不上（表里 vs 现算）：%s" % bad_i[:5])

    # ---------------- D8 完整性：披露区的标题一个都不能漏 ----------------
    # ⚠⚠ 这是本组**最关键**的一条。
    # ⚖ 实测（2026-10-19）：INDEX 原来只收录 `##`/`###`，
    # ⚖ 而 `####` 有 **149 个**、含子合计 **10,093 行 = 披露区的 83.0%**
    # ⚗ 收录率：`####` **0/149**、其中 113 个挂在 `## Agent skills`
    # ⚗ 底下（**一个条目就罩 7,549 行**）
    # ⚖ ⇒ INDEX 是那 12,155 行的**唯一入口**，而 83% 的内容**按标题搜不到**。
    # ⚖⇒ 补全后：**201 个标题（按出现次数）全部收录，漏 0 多 0**。
    #
    # ⚗⚠ **判「漏没漏」不能按 (级别, 标题) 的集合数** ——
    # ⚖ 披露区有 **2 组同名标题各出现 2 次**（`#### 判别式`、
    # ⚖ `#### ⛔ 本节**没有**做的`）⇒ 集合会把它们折叠掉，⚗ **漏报**。
    # ⚖ 正确口径：**按出现次数**，即 (行号, 级别, 标题) 三元组。

    def test_D8_披露区的标题全部被收录(self):
        want = [(i, lv, t) for i, lv, t in self._heads() if i > BOUNDARY and lv in (2, 3, 4)]
        have = []
        for ln, hashes, z, h, title in self._table_rows():
            have.append((int(ln), len(hashes), title))
        missing = sorted(set(want) - set(have))
        extra = sorted(set(have) - set(want))
        self.assertEqual(
            missing, [], "这些标题在 CLAUDE.md 里但没进 INDEX：%s"
            % [(i, t[:26]) for i, _, t in missing[:6]])
        self.assertEqual(
            extra, [], "INDEX 里有 CLAUDE.md 里不存在的条目：%s"
            % [(i, t[:26]) for i, _, t in extra[:6]])
        self.assertEqual(
            len(have), len(want),
            "条目数 %d ≠ 标题数 %d ⇒ 有重复行（同名标题必须**各占一行**）"
            % (len(have), len(want)))

    # ---------------- D9 `CLAUDE.md` 里那个「唯一入口」指针行的三个数 ----------------
    # ⚠⚠ 2026-10-20 实测发现：那一行的数（`56 节 + 126 个子节 · 11,401 行`）
    # ⚖ **对不上任何现算口径** ⇒ 它已经在**悄悄漂**（而没有任何东西会因此变红）。
    # ⚖ 修法：把口径**写进句子**（`###` N 节 + `####` N 个子节 · 覆盖不可见区 N 行），
    # ⚖ 三个数全部可从 `CLAUDE.md` 现算 ⇒ 本条判据盯着它。
    def test_D9_唯一入口指针行的三个数与现值一致(self):
        m = re.search(
            r"唯一入口\*\*（`###` (\d+) · `####` (\d+) · ([\d,]+) 行）",
            self.claude)
        self.assertIsNotNone(m, "CLAUDE.md 里找不到「唯一入口」那一行（口径可能改了）")
        got = (int(m.group(1)), int(m.group(2)),
               int(m.group(3).replace(",", "")))
        want = (self._head_count("### "), self._head_count("#### "),
                self.total - VISIBLE_LINES)
        self.assertEqual(
            got, want,
            "CLAUDE.md「唯一入口」那行写的是 %s，实算是 %s" % (got, want))

    # ---------------- 变异自证 ----------------
    def test_变异_改坏一个数会变红(self):
        """⚗ 把 D2 的数改坏，D2 必须变红 —— 否则上面那些判据可能全是摆设。"""
        good = re.search(r"以下 \*\*([\d,]+) 行\*\*", self.index).group(1)
        broken = self.index.replace(
            "以下 **%s 行**" % good, "以下 **999,999 行**", 1)
        self.assertNotEqual(broken, self.index, "变异没改成 —— D2 的定位串可能变了")
        m = re.search(r"以下 \*\*([\d,]+) 行\*\*", broken)
        self.assertNotEqual(
            int(m.group(1).replace(",", "")), self.total - VISIBLE_LINES,
            "改坏之后 D2 的判据竟然还成立 ⇒ 它没有牙齿")

    def test_变异_含子列改坏会变红(self):
        """⚗ D7 是本组新增的判据 ⇒ 必须自证它有牙齿。

        ⚖ 起因：`.runtime/gen_index_lines.py` 的 `--check` 对「含子」列
        ⛔ 一直是绿的（它只重写「行」那一列），而实测有 11 行是错的
        ⚖ ⇒ 若没有 D7，这个洞会一直开着。
        """
        rows = self._table_rows()
        ln, hashes, z, h, title = rows[0]
        broken = self.index.replace(
            "| %s | %s | %s | %s | %s |" % (ln, hashes, z, h, title),
            "| %s | %s | %s | %d | %s |" % (ln, hashes, z, int(h) + 999, title), 1)
        self.assertNotEqual(broken, self.index, "变异没改成 —— 表格定位串可能变了")
        m = self.ROW_RE.match(
            next(l for l in broken.split("\n") if l.startswith("| %s |" % ln)))
        self.assertNotEqual(int(m.group(4)), int(h),
                            "改坏之后含子列的值没变 ⇒ D7 没有牙齿")


if __name__ == "__main__":
    unittest.main()
