"""保真度替换闸门的判据 —— 守「只允许保真度单调上升」。

## 它守的是一个真实事故（2026-10-06）

`scripts/papers/reextract_pdfs.py` 的替换闸原来**只比字符数**。于是把一篇论文的
LaTeX 源版本换成了 PDF 直抽版本：

| 候选 | 字符 | 公式 | 标题 | 表格行 |
|---|---|---|---|---|
| A：LaTeX 源转换 | 25,784 | 63 | 14 | 16 |
| B：PDF 直抽 | 24,985 | 0 | 0 | 0 |

字符只掉 **3.1%**，远低于 15% 的门槛 ⇒ 闸门放行 ⇒ **公式全丢**，
而界面上只表现为「文本变短了一点」。**闸门的声称强于它的判据。**

## 三条不能省的语义

1. **只在实质降级时拦**，噪声（掉 1 个标题）必须放行 ——
   否则闸门会挡住它该放行的真改善（实测「网页阅读器版 → PDF 直抽版」）。
2. **只因变差而拦，从不因变好而拦** —— LaTeX 路线覆盖 PDF 版永远放行。
3. **放行时也要说实话**：没到门槛的降级照样存在，不能笼统说「都没变差」。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.papertext import (  # noqa: E402
    clean,
    fidelity_deltas,
    fidelity_regressed,
    fidelity_signals,
    may_replace,
    next_backup_path,
)


# ─────────────────────────── 夹具（按实测形态构造）───────────────────────────
# ⚠ 熔行版**没有任何换行**，断词数恒为 0 —— 这是本轮踩过的坑：
#   把它当「质量更好」的信号会把真改善判成降级。所以它必须能放行到 PDF 版。
#
# ⚠⚠ 三版**长度必须接近**（真实值 25,784 / 24,985 / 25,581）——
#   闸门的第一道就是字符数闸。夹具若让 PDF 比 LaTeX 长 8 倍，
#   拦下来的会是「PDF→LaTeX 这个真改善」，那是闸门在做对事、夹具在骗人。
#   本轮第一版夹具就栽在这里（6 条红，根因是夹具不是判据）。

def _latex(n_formula: int = 60, n_heading: int = 12, n_table: int = 14,
           pad_to: int | None = None) -> str:
    """LaTeX 源转换产物：commonmark_x，`--wrap=none` ⇒ 一个段落一行。

    `pad_to` 用来**把长度钉住**：验保真度轴时必须隔离变量 ——
    少 20 个公式自然也少 20 行字，于是字符闸会先触发，
    测到的就不再是保真度轴而是字符轴（第一版夹具就栽在这儿）。
    """
    parts = ["# Introduction\n"]
    for i in range(n_heading):
        parts.append("# Section %d\n\nBody paragraph for section %d.\n" % (i, i))
    parts.append("\n$$\nr^i_t = \\alpha \\cdot \\bar{v}^i_t - \\beta\n$$\n")
    for i in range(max(n_formula - 1, 0)):          # 1 个展示 + (n-1) 个行内
        parts.append("\nInline weight $w_{%d}$ in a sentence.\n" % i)
    for i in range(n_table):
        parts.append("\n| Metric | MARL | MARL+GNN |\n|---|---|---|\n"
                     "| row %d | 16 | 20 |\n" % i)
    text = "".join(parts)
    if pad_to is not None:                          # 用**无结构**的散文补齐长度
        i = 0
        while len(text) < pad_to:
            text += ("\nFiller sentence number %d with no structure and no math "
                     "in it at all.\n" % i)
            i += 1
    return text


def _pdf(target: int) -> str:
    """PDF 直抽：硬换行、无 markdown 结构、无公式。"""
    lines = ["Traffic shockwaves are stop-and-go waves."]
    total = len(lines[0])
    while total < target:
        for seg in ("the proposed scheme improves dissipa-",
                    "tion of stop-and-go waves across the network"):
            lines.append(seg)
            total += len(seg) + 1
    return "\n".join(lines)


def _web(target: int) -> str:
    """网页阅读器（Jina 一类）：整篇压成超长行，**零换行**。"""
    head = ("Title: A Study\nURL Source: https://example.org\n"
            "Published Time: \n\nMarkdown Content:\n# Study\n")
    body = " ".join(["traffic shockwaves propagate upstream through streams"] * 900)
    return (head + body)[:target]


LATEX = _latex()
_LATEX_CHARS = len(clean(LATEX)["body"])
PDF = _pdf(int(_LATEX_CHARS * 0.97))          # 真实比例：24,985 / 25,784 ≈ 0.97
WEB = _web(int(_LATEX_CHARS * 0.99))          # 真实比例：25,581 / 25,784 ≈ 0.99


# ───────────────────────────── 保真度信号 ─────────────────────────────

class TestFidelitySignals:
    def test_latex_有公式标题表格(self):
        s = fidelity_signals(LATEX)
        assert s["math"] == 60, s
        assert s["headings"] == 13, s          # # Introduction + 12 × # Section
        assert s["tables"] == 42, s           # 14 张 × 3 行（表头/分隔/表体）

    def test_三版长度接近_否则字符闸会误判(self):
        """夹具保真度检查：真实三版相差不到 3%，这里也必须如此。"""
        lens = [len(clean(v)["body"]) for v in (LATEX, PDF, WEB)]
        assert max(lens) / min(lens) < 1.15, lens

    def test_pdf_版三轴皆零(self):
        assert fidelity_signals(PDF) == {"math": 0, "headings": 0, "tables": 0}

    def test_只收三条轴_不多不少(self):
        """⚠ 加「断词数」「最长行」这类轴会造出假信号（见模块 docstring）。"""
        assert set(fidelity_signals(LATEX)) == {"math", "headings", "tables"}

    def test_熔行版不被误判成质量高(self):
        """断词/最长行轴的教训：熔行版无换行，量出来是「0 断词」。"""
        s = fidelity_signals(WEB)
        assert s["math"] == 0 and s["tables"] == 0


# ───────────────────────────── 闸门方向性 ─────────────────────────────

class TestMayReplace:
    def test_拦下_本次真事故(self):
        """LaTeX 版 → PDF 版：字符只掉 3%，但公式 63→0 ⇒ 必须拦。"""
        ok, why = may_replace(LATEX, PDF)
        assert ok is False, why
        assert "保真度" in why and "math" in why, why

    def test_放行_真改善_pdf到latex(self):
        ok, why = may_replace(PDF, LATEX)
        assert ok is True, why

    def test_放行_真改善_熔行到pdf(self):
        """熔行版只有 1 个标题，PDF 版 0 个 —— 掉 1 个是噪声，不该拦。"""
        assert fidelity_signals(WEB)["headings"] <= 1
        ok, why = may_replace(WEB, PDF)
        assert ok is True, why

    def test_放行_换自己(self):
        ok, _ = may_replace(LATEX, LATEX)
        assert ok is True

    def test_拦下_抽取截断(self):
        ok, why = may_replace(LATEX, LATEX[:len(LATEX) // 2])
        assert ok is False
        assert "字符数" in why, why

    def test_拦下_理由要说清是哪一维(self):
        """只报「字符数掉多少」会把「你抽的是次品」说成「文件有点短」。"""
        _ok, why = may_replace(LATEX, PDF)
        for axis in ("math", "headings", "tables"):
            assert axis in why, "没说是哪一维坏：%s" % why

    def test_两条道闸都要说清自己过没过(self):
        ok, why = may_replace(PDF, LATEX)
        assert ok is True
        assert "字符数" in why or "保真度" in why or "没变差" in why, why


# ───────────────────────── 噪声 vs 信号 ─────────────────────────

class TestNoiseVersusSignal:
    def test_绝对下限把比例线拦不住的噪声放过(self):
        """3 → 1 个标题：比例线单独会拦（1 < 3×0.5），**只有绝对下限救得回来**。

        ⚠ 4→2 那组区分不出来（2 < 4×0.5 为假），拿它当下限的判据是假绿 ——
          变异台 M2（去掉下限）当时就是这么漏过去的。
        """
        old = "# A\n\n# B\n\n# C\n\nbody"
        new = "# A\n\nbody"
        assert fidelity_signals(old)["headings"] == 3
        assert fidelity_signals(new)["headings"] == 1
        assert fidelity_regressed(old, new) == [], "1 < 1.5 比例线会拦，靠下限放过"

    def test_掉到一半以上_拦下(self):
        old = "\n".join("# H%d" % i for i in range(10))
        new = "\n".join("# H%d" % i for i in range(3))
        assert fidelity_regressed(old, new), "7/10 的标题消失是实质降级"

    def test_表格轴也要守(self):
        old = "\n".join("| a | b |" for _ in range(12))
        new = "no tables here"
        assert any("tables" in b for b in fidelity_regressed(old, new))

    def test_公式轴也要守(self):
        old = "\n".join("$x_{%d}$" % i for i in range(20))
        new = "no math here"
        assert any("math" in b for b in fidelity_regressed(old, new))

    def test_小幅降级_放行但要被记录(self):
        """60 → 40 个公式（掉 1/3，未过比例线）⇒ 放行。"""
        shorter = _latex(n_formula=40, pad_to=len(LATEX) + 200)
        assert fidelity_regressed(LATEX, shorter) == []


# ─────────────────────── 放行时也要说实话 ───────────────────────

class TestHonestReporting:
    def test_未达门槛的降级必须出现在理由里(self):
        """⚠ 否则「可换」会被读成「等价替换」，把 60→40 说成「都没变差」。"""
        # 长度钉住 ⇒ 唯一变化的轴是公式数，测到的才是保真度闸
        shorter = _latex(n_formula=40, pad_to=len(LATEX) + 200)
        ok, why = may_replace(LATEX, shorter)
        assert ok is True, why
        assert "math" in why, "理由没提实际发生的降级：%s" % why
        assert "60→40" in why, why

    def test_真没降级时才说都没变差(self):
        ok, why = may_replace(PDF, LATEX)
        assert ok is True
        assert "都没变差" in why, why
        assert fidelity_deltas(PDF, LATEX) == []

    def test_deltas_只列变差方向(self):
        d = fidelity_deltas(LATEX, PDF)
        assert {a for a, _o, _n in d} == {"math", "headings", "tables"}
        assert fidelity_deltas(PDF, LATEX) == []


# ───────────────────── 备份不许静默跳过 ─────────────────────

class TestBackupNeverSilent:
    def test_首次覆盖用_bak(self, tmp_path):
        f = tmp_path / "p.txt"
        f.write_text("x")
        assert next_backup_path(f) == tmp_path / "p.txt.bak"

    def test_已有_bak_时顺延而不是跳过(self, tmp_path):
        """⚠⚠ 2026-10-06 那次覆盖无法回退的直接原因。"""
        f = tmp_path / "p.txt"
        f.write_text("x")
        (tmp_path / "p.txt.bak").write_bytes(b"old")
        assert next_backup_path(f) == tmp_path / "p.txt.bak.2"

    def test_连续三次各拿各的(self, tmp_path):
        f = tmp_path / "p.txt"
        got = []
        for _ in range(3):
            f.write_text("x")
            got.append(next_backup_path(f))
            got[-1].write_bytes(f.read_bytes())
        assert len(set(got)) == 3, got

    def test_后缀可换(self, tmp_path):
        f = tmp_path / "p.txt"
        f.write_text("x")
        assert next_backup_path(f, ".bak2") == tmp_path / "p.txt.bak2"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))