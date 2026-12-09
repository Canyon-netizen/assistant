"""守卫：「桥接有没有收益」那个结论，**配方必须在仓里**。

## 这道守卫钉的是什么

⚠⚠ 判据 `tests/e1/test_zh_en_terms_gap.py` 的 `DELIBERATELY_ABSENT` 里，
**六条**结论引用了**端到端 P/u 的实测数**（「无桥接 vs +候选」逐档对比）：

| 词 | 判据里写的结论（2026-10-06 实测） |
|---|---|
| `世界模型` | 三个候选在 k=4 上与不桥接**逐位相同** ⇒ 端到端零收益 |
| `奖励模型` | k=4 净赚（0.75→1.00）· k=20 反而掉（u20→u17） |
| `正则化` / `泛化` | k=4 逐位相同 · k=20 全部更差 |
| `梯度` / `推理速度` | k=4 P0.50→0.25 · P0.00→0.25（端到端变差） |

⚠⚠ **那些数的量测脚本不在仓里** —— 判据原文点名的
`probe_world_model.py` / `probe_reward_model_recheck.py` **两个都不存在**
⇒ ⇒ 「桥接零收益」这个结论**当时只能用一次** ⇒ ⇒ 下一个会话无法复核
⇒ ⇒ 账本把它记成了债 **D37**
⇒ ⇒ 而账本 §2.0 那条规矩明写：「**探针不在 git 里 ⇒ 配方必须留在仓里**」
⇒ ⇒ **在 D37 这两个词上，那条规矩没被执行**。

⇒ ⇒ **一个结论如果不能被别人重算，它就不是结论，是传闻。**

## 这道守卫钉住四件事

| 判据 | 钉的是 |
|---|---|
| **S1** | 配方脚本**在仓里**（存在 **且** 被 git 跟踪）⇒ ⇒ 不是「本机有」、不是「在 `.runtime/` 里」 |
| **S2** | 配方**跑得通**（`--self-check` 退出码 0 ⇒ ⇒ 重建出来的探针不是残废的） |
| **S3** | **同一把尺子**：配方**直接用**评测 harness 的 `build_gold` / `retrieve_ids`（**函数身份**检查 ⇒ ⇒ 抄一份当场判红） |
| **S4** | 引用端到端数字的**判据文件本身**必须**点名**配方 ⇒ ⇒ 读者从数字能直接找到配方 |
| **S5** | 账本 §2.0 的**配方表**里必须有一行指向它 ⇒ ⇒ 「配方在仓里」这条规矩有地方可查 |

⚖ **S3 用身份而不是文本**：判「这个函数是不是那把尺子里的那个函数」
⇒ ⇒ 比「源码里有没有出现某个字符串」**硬得多**
⇒ ⇒ 抄一份金标构造、改个名字、换套正则，都躲不过。

⚖ **S1 用 `git ls-files` 而不是「文件存在」**：本仓的探针**历来住在 `.runtime/`**
（**不在 git**）⇒ ⇒ 「文件存在」这条检查**当年就会放行**
⇒ ⇒ 「在仓里」必须查**跟踪状态**。

## 跑法

    .venv/bin/python -m pytest tests/e1/test_bridge_probe_recipe.py -q
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import sys
from pathlib import Path
from typing import Optional, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: 配方脚本的位置（**必须在仓里** ⇒ 被 git 跟踪）。
PROBE_REL = "scripts/probes/probe_bridge_term.py"

#: 评测 harness 的位置 —— **同一把尺子不许分家**。
HARNESS_REL = "benchmarks/baselines/paper_retrieval_eval.py"

#: 引用端到端数字的那个判据（数字在**它**里面）。
NUMBERS_REL = "tests/e1/test_zh_en_terms_gap.py"

#: 账本里「配方表」那一节。
LEDGER_REL = "docs/knowledge/ledger.md"
RECIPE_SECTION = "### 2.0"


def _tracked(rel: str) -> bool:
    """这个文件**被 git 跟踪**吗？

    ⚖ **不是**「文件存在」—— 本仓的探针历来住在 `.runtime/`（不在 git）
    ⇒ ⇒ 存在性检查当年就会放行 ⇒ ⇒ 必须查跟踪状态。
    """
    out = subprocess.run(["git", "ls-files", "--error-unmatch", "--", rel],
                         cwd=str(ROOT), capture_output=True, text=True)
    return out.returncode == 0


def _load(path_rel: str, name: str):
    path = ROOT / path_rel
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _self_check(timeout: int = 120) -> Tuple[bool, str]:
    """跑探针的 `--self-check` ⇒ (成功?, 输出)。"""
    if not (ROOT / PROBE_REL).exists():
        return False, "配方脚本不在仓里：%s" % PROBE_REL
    out = subprocess.run(
        [sys.executable, PROBE_REL, "--self-check"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
    return out.returncode == 0, (out.stdout or "") + (out.stderr or "")


def _names_probe(text: str, rel: str) -> bool:
    """这段文字**点名**了配方脚本吗？"""
    return PROBE_REL in text or Path(PROBE_REL).name in text


def _ledger_recipe_section(text: str) -> str:
    """账本里 §2.0 那一节（从标题到下一个 `###`）。"""
    start = text.find(RECIPE_SECTION)
    if start < 0:
        return ""
    rest = text[start + len(RECIPE_SECTION):]
    nxt = rest.find("\n### ")
    return rest[:nxt] if nxt >= 0 else rest


# ── 判据 ────────────────────────────────────────────────────────────

def test_配方脚本必须在仓里且被_git_跟踪():
    存在 = (ROOT / PROBE_REL).exists()
    assert 存在, ("配方脚本**不在仓里**：%s\n"
                "⇒ ⇒ 「桥接有没有收益」这个结论就**只能用一次**"
                "⇒ ⇒ 下一个会话无法复核（债 D37）" % PROBE_REL)
    assert _tracked(PROBE_REL), (
        "%s **存在但没被 git 跟踪** ⇒ ⇒ 它跟住在 `.runtime/` 里的那些探针一样"
        "⇒ ⇒ 「只写『见探针』等于没写」（账本 §2.0）" % PROBE_REL)


def test_配方的自检必须跑得通():
    ok, out = _self_check()
    assert ok, (
        "配方脚本的 `--self-check` **没跑通** ⇒ ⇒ 重建出来的探针是**残废的**"
        "⇒ ⇒ 「配方在仓里」只是句空话（债 D37）：\n%s" % out[-2000:])
    assert "无桥接" in out and "+" in out, (
        "自检输出里**没有那两条臂** ⇒ ⇒ 它没真的量 ⇒ 输出不可信：\n%s" % out[-2000:])


def test_配方必须直接用评测_harness_的尺子():
    probe = _load(PROBE_REL, "_probe_bridge_term")
    harness = probe.HARNESS
    assert Path(harness.__file__).resolve() == (ROOT / HARNESS_REL).resolve(), (
        "harness 不是文档里那一份 ⇒ ⇒ 量的是别的东西")
    assert probe.build_gold is harness.build_gold, (
        "配方**没有直接用** harness 的 `build_gold` ⇒ ⇒ 它自己抄了一份金标构造\n"
        "⇒ ⇒ 抄的那份会跟当年出数的那个**慢慢漂** ⇒ ⇒ 那条数就永远不可复核")
    assert probe.retrieve_ids is harness.retrieve_ids, (
        "配方**没有直接用** harness 的 `retrieve_ids` ⇒ ⇒ 它量的不是产品路径")


def test_引用端到端数字的判据必须点名配方():
    文本 = (ROOT / NUMBERS_REL).read_text(encoding="utf-8")
    assert _names_probe(文本, NUMBERS_REL), (
        "%s 里引用了端到端 P/u 的实测数，却**没有点名配方**\n"
        "⇒ ⇒ 读者读到一个数，却找不到重算它的办法\n"
        "⇒ ⇒ 那个数就成了传闻（债 D37）" % NUMBERS_REL)


def test_账本的配方表必须有一行指向它():
    文本 = (ROOT / LEDGER_REL).read_text(encoding="utf-8")
    节 = _ledger_recipe_section(文本)
    assert 节, "账本里找不到 %s 那一节" % RECIPE_SECTION
    assert _names_probe(节, LEDGER_REL), (
        "账本 %s 那一节（配方表）里**没有**指向 %s 的那一行\n"
        "⇒ ⇒ 「配方必须留在仓里」这条规矩在账本上**查不到** ⇒ ⇒ 等于没有"
        % (RECIPE_SECTION, PROBE_REL))


# ── 变异自证：每条判据都要能被证伪 ──────────────────────────────────

def test_变异自证_未跟踪的文件必须被判定为不在仓里():
    """「存在但没被跟踪」的文件必须被判定为**不在仓里**。

    ⚠⚠ **2026-10-23 修正**：这一版原来依赖 `.runtime/` 目录存在
    ⇒ ⇒ 而 `.runtime/` 是 **gitignore** 的 ⇒ ⇒ **在全新 clone 里它不存在**
    ⇒ ⇒ ⇒ 这条判据在 clone 上会**当场判红** ⇒ ⇒ 「单笔 checkout 核对」把它揪出来了。
    ⇒ ⇒ 现在改成**当场造**一个未跟踪的文件 ⇒ ⇒ **任何 clone 上都成立**。
    """
    # 正向：确定被跟踪的必须被判定为跟踪
    # ⇒ ⇒ 否则这条检查是「永远 False」的摆设
    assert _tracked("tests/known_red.json"), (
        "确定被跟踪的 `tests/known_red.json` 居然没被判定为跟踪 ⇒ 检查坏了")

    # 反向：**存在但没被跟踪**的文件 ⇒ 必须判成「不在仓里」
    fd, 名字 = tempfile.mkstemp(dir=str(ROOT), prefix=".tmp_untracked_", suffix=".py")
    os.close(fd)
    try:
        相对 = os.path.relpath(名字, str(ROOT))
        assert not _tracked(相对), (
            "一个刚造出来、**没被 git 跟踪**的文件居然被判定为跟踪 ⇒ 检查坏了")
    finally:
        os.unlink(名字)


def test_变异自证_自检参数拼错时必须判失败():
    """`--self-chek`（拼错）⇒ 退出码必须非 0 ⇒ ⇒ 「跑得通」这条检查有牙齿。"""
    if not (ROOT / PROBE_REL).exists():
        pytest.skip("配方脚本还不在仓里（本轮判据正是红的）")
    out = subprocess.run([sys.executable, PROBE_REL, "--self-chek"],
                         cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert out.returncode != 0, (
        "⚠⚠ 拼错的参数居然也退出 0 ⇒ ⇒ 「自检跑得通」这条判据**没有牙齿**")


def test_变异自证_没点名配方就应当判红():
    """一段**没有**点名配方的文字 ⇒ 必须被判成「没点名」。"""
    assert not _names_probe("这里只字未提那个脚本。", NUMBERS_REL)
    assert _names_probe("配方见 scripts/probes/probe_bridge_term.py。", NUMBERS_REL)
    assert not _names_probe("这里提到了另一个脚本 scripts/probe_other.py。",
                            NUMBERS_REL)


def test_变异自证_配方表里没有那一行就应当判红():
    """§2.0 那一节里**没有**配方那一行 ⇒ 必须被判成「没有」。"""
    文本 = (ROOT / LEDGER_REL).read_text(encoding="utf-8")
    节 = _ledger_recipe_section(文本)
    assert 节, "账本里找不到 %s 那一节" % RECIPE_SECTION
    assert _names_probe(节, LEDGER_REL) == ("probe_bridge_term.py" in 节), (
        "「有没有点名」这条判定自相矛盾 ⇒ 它自己坏了")
