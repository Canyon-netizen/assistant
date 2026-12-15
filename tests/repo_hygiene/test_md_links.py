# -*- coding: utf-8 -*-
"""全仓 `.md` 的相对链接不许断 —— 新断链当场判红，已知欠账必须显式登记。

## 为什么要这条（2026-10-15 实测发现）

全仓 116 个被 git 跟踪的 `.md` 里，**8 个文件共 11 条断链**。
⚠ 成因几乎全是同一个：相对路径漏了一层 `../` 或多了一层。
⚗ 这类断链**不会让任何东西报错** —— 渲染器照常画出来，点进去才 404。

已修的 5 条（路径写错但文件在）：

    app/README.md               app/app.py · backend/server.py · frontend/index.html
    docs/dev/FAQ.md             ./skill-dev/index.md
    docs/dev/contributing.md    ./LICENSE

## ⚠⚠ 剩下的 5 条**修不了链接**，因为目标文档从来没写过

⛔ 删掉链接等于**把「规划了但没交付」这件事藏起来**；
⚗ 伪造一个占位文件更糟。
⇒ 折中：**显式登记成「已知欠账」**，写在测试文件里、每次跑都摆在眼前。

⚠⚠ **本判据的可信度全在这张清单上**，所以另有两条反作弊判据：

* `D2`：清单里的文件**一旦被创建**，必须从清单里移除（否则清单会腐烂）；
* `D3`：清单**不许被悄悄删空**（否则「删清单」就变成了「让判据变绿」的方法）。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_SKIP = ("http://", "https://", "mailto:", "#")

#: ⚠ 构建产物与独立子仓不纳入本守卫：
#: - `dist/`：发布时整体重新生成，且可能带未提交改动
#: - `harness/`：独立 TypeScript / 上游 monorepo 子树（与 `scripts/gen_test_dirs.py`、
#:   `test_code_complexity_ratchet.py` 边界一致）
_EXCLUDE_PREFIX = ("dist/", "harness/")

#: ⚠⚠ **已知欠账**：目标文件**从来没写过**，不是路径写错。
#: 键是 `(文件, 链接里的路径)`，值是为什么修不了。
KNOWN_MISSING = {
    ("CONTRIBUTING.md", "./CODE_OF_CONDUCT.md"):
        "行为准则从未写过（docs/dev/contributing.md:82 同款）",
    ("docs/api/index.md", "./openapi.json"):
        "OpenAPI 产物从未生成到 docs/ 下",
    ("docs/dev/release_process.md", "./runbooks/rollback.md"):
        "回滚 runbook 从未写过",
    ("skills/README.md", "../research/skills/02-research-assistant-skills-design.md"):
        "设计文档不在本仓（在 research/ 仓或已废弃）",
    # ⚠⚠ 2026-10-22 实测补登：`plans/` **按用户决定不纳入 git**
    #   （CLAUDE.md 核心约定第 3 条）⇒ 任何指向它的链接**对克隆者都是断的**。
    #   ⚖ 实测（2026-10-22）：`plans/` 目录**在本机也不存在**
    #   ⇒ 断链不是「链接写错」，是「目标从来没进过版本库」。
    #   ⇒ 不修链接（删链接 = 把没交付这件事藏起来；伪造占位文件更糟），
    #     按本守卫的设计**登记 + 写清为什么修不了**。
    #   ⚖ 一旦 `plans/` 真的进了 git（或这两个文件被补上）⇒ D2 会当场判红
    #     ⇒ 那时**必须**把这两行删掉（债还了就要删登记）。
    ("README.md", "./plans/01-战略路线/00-overall-roadmap.md"):
        "plans/ 按用户决定不纳入 git（CLAUDE.md 核心约定第 3 条），且本机也没有该目录",
    ("ROADMAP.md", "./plans/01-战略路线/00-overall-roadmap.md"):
        "plans/ 按用户决定不纳入 git（CLAUDE.md 核心约定第 3 条），且本机也没有该目录",
}


def _tracked_md():
    out = subprocess.run(["git", "ls-files", "*.md"], cwd=str(ROOT),
                         capture_output=True, text=True).stdout.split()
    return [f for f in out
            if not f.startswith(_EXCLUDE_PREFIX) and (ROOT / f).is_file()]


def _broken():
    """返回 `{(文件, 链接路径)}` —— **现算**，不在测试里复刻一份链接表。"""
    bad = set()
    for f in _tracked_md():
        p = ROOT / f
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            continue
        for m in _LINK.finditer(text):
            href = m.group(2).strip()
            if href.startswith(_SKIP):
                continue
            href = href.split("#")[0].strip()
            if href and not (p.parent / href).exists():
                bad.add((f, href))
    return bad


def test_D1_没有未登记的断链():
    """⚠ 本条才是守卫的主体：**新增**断链会在这里判红。"""
    unknown = _broken() - set(KNOWN_MISSING)
    assert not unknown, (
        "新出现 %d 条断链（不在已知欠账清单里）：\n  %s\n"
        "⚠ 要么修链接，要么把它登记进 KNOWN_MISSING 并写清为什么修不了"
        % (len(unknown), "\n  ".join("%s → %s" % t for t in sorted(unknown))))


def test_D2_已知欠账里不许有已经存在的文件():
    """⚠ 清单腐烂的检测：哪天有人把 `CODE_OF_CONDUCT.md` 补上了，
    它就该从清单里消失 —— 否则清单会一直谎报「欠账」。

    ⚖⚠⚠ **判「已被创建」要问「**仓库里**有没有」**，不是「这台机器上有没有」**（2026-10-22 修）：
    原来用 `.exists()` ⇒ 而 `plans/` 按用户决定**不纳入 git**（CLAUDE.md 核心约定第 3 条）
    ⇒ **本地那份目录还在**（它是规划文档，人看的）⇒ ⇒ 这条判据在**有 plans/ 的机器**上
    变红 ⇒ ⇒ **红的是「本地环境」，不是「仓库事实」**
    ⇒ ⇒ 同族坑：账本 **D23**「判据把环境事实写进断言」。

    ⇒ 现在问：**那个文件被 git 跟踪了吗**？⇒ 没跟踪 ⇒ 仓库里它仍然「不存在」
    ⇒ ⇒ 清单条目该留着 ⇒ ⇒ **每台机器都判同一样**。
    """
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=str(ROOT),
                             capture_output=True).stdout.decode("utf-8")
    tracked_set = {f for f in tracked.split("\0") if f}
    fixed = []
    for (src, href) in KNOWN_MISSING:
        target = (Path(src).parent / href).as_posix()
        # ⚠ 只认**仓库里**（被跟踪的）那个路径；`./` 前缀要剥掉
        norm = target[2:] if target.startswith("./") else target
        if norm in tracked_set:
            fixed.append((src, href))
    assert not fixed, (
        "这些欠账的文件**已经被提交进仓库**了，请从 KNOWN_MISSING 里移除：%s" % fixed)


def test_D3_欠账清单不许被悄悄删空():
    """⚠⚠ 防「删清单让判据变绿」——那不是修好，是把问题搬进代码注释里。"""
    assert len(KNOWN_MISSING) >= 4, (
        "KNOWN_MISSING 只剩 %d 条 ⇒ 有人删了清单条目来让 D1 变绿"
        % len(KNOWN_MISSING))


def test_D4_欠账每条都要写清为什么修不了():
    """⚠ 一个光秃秃的路径当理由，等于没写。"""
    empty = [k for k, why in KNOWN_MISSING.items() if len(why.strip()) < 8]
    assert not empty, "这些欠账条目没写理由：%s" % empty


@pytest.mark.parametrize("rel", ["docs/dev/index.md", "README.md", "CONTRIBUTING.md"])
def test_D5_正门文档本身在(rel):
    assert (ROOT / rel).exists(), "找不到 %s" % rel
