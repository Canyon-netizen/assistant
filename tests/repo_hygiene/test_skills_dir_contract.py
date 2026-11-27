"""守卫：**`skills/` 目录的契约** —— 里面只放技能，且例外是**登记在案**的。

## 这条守卫防的是什么

第三十三轮还 D41 的时候查出来一件事：`skills/` 下**躺着三个不是技能**的模块
（`ccf_data` / `ccf_venues` / `report_materials`）。它们没有 yaml、没有 `run`，
却被「技能自动判据」按技能扫 ⇒ ⇒ 10 条既有红。

⚖ **正确的修法不是「让它们有 `run`」，也不是「给判据加白名单」** ——
是**把它们挪出 `skills/`**（第三十三轮已挪到 `core/`）。

⚠⚠ **但那只堵住了这一次**。下一次有人往 `skills/` 里丢一个库模块，
「给判据加白名单」永远是最省事的做法 ⇒ ⇒ 所以要有一道守卫，
让**「白名单」这件事本身变得可见**。

## 判据

| 判据 | 钉的是 |
|---|---|
| D2 | `skills/` 的非技能排除集与**冻结清单**逐条相同 ⇒ 排除集不许悄悄变长 |
| D3 | 排除集每一条都写清了**为什么它不是技能**（理由不能是「坏了」「有问题」） |
| D4 | 排除集里每个名字**对应的文件真的在 `skills/` 下** ⇒ 不许留过期条目 |
| D5 | 排除集里的模块**不许有同名 yaml** ⇒ ⚠ **反向臂**：真技能不许藏进排除集 |
| D6 | 四道判据（auto / metadata / cli / serialization）**共用同一份**发现逻辑 ⇒ 尺子不许分家 |
| D7 | **牙齿自证**：每条判据都要有一条对应的变异；漏证的那条可能只是个摆设 |

⚖⚠ **D5 为什么是最重要的一条**：D2 只说「排除集不许悄悄变长」，
但**在同一个文件里**改两处（尺子 + 冻结清单）就不响了 ⇒ ⇒ 那还是白名单。
⇒ ⇒ D5 从**另一头**堵：**只要那个模块有 yaml，它就是技能**，
⇒ ⇒ 不许进排除集 ⇒ ⇒ 「把一个真技能藏起来」这条路是**堵死的**。

⚖⚠ **本守卫没有堵住的那条缝**（**如实写下来，不假装没有**）：
排除集与冻结清单**在两个文件里**，同时改这两个文件 ⇒ D2 不响。
⇒ ⇒ 唯一的余缝是「**同时**改两个文件」 ⇒ ⇒ 而这两个文件都是
**专门为了说清这件事**而存在的（一个叫 `skill_discovery.py`、一个叫
`test_skills_dir_contract.py`）⇒ ⇒ 这样的 diff **一眼能看出在干什么**。
⚖ 另有一处第三方见证：账本 `docs/knowledge/ledger.md` §6.20 记着这份名单的**条数与逐条理由**。

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_skills_dir_contract.py -q
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.skill_discovery import (NON_SKILL_MODULES, SKILLS_DIR,
                                  is_skill_metadata)

ROOT = Path(__file__).resolve().parents[2]

#: ⚠⚠ **冻结清单** —— 排除集必须与它**逐条相同**。
#:
#: ⚖ 这不是「另一份抄本」，而是**冻结基线**：
#: 排除集变了 ⇒ 这里必须**同时**变 ⇒ ⇒ 而这份文件的存在意义就是
#: 「把例外摆到台面上」⇒ ⇒ 改它的那笔 diff **一眼能看出在干什么**。
#:
#: ⚖ 第三十三轮实测的 9 条（路由层零件 + 包自身 + 内部模块）。
FROZEN_NON_SKILL = frozenset({
    "__init__",
    "cli",
    "registry",
    "router",
    "router_registry",
    "executor",
    "router_extensions",
    "_sandbox_runtime",
})

#: ⚠ 四道判据必须**共用同一份**发现逻辑。
#:
#: ⚖ 这四道判据曾经**各抄一份**（第三十三轮实测：四份逐字相同的排除集）
#: ⇒ ⇒ 抄本之间必然漂 ⇒ ⇒ 而**没有一道判据会发现这件事**
#: （它们各自都自洽）⇒ ⇒ 「四道判据都绿」反而是最危险的信号。
CONSUMERS = (
    "tests/test_skill_auto.py",
    "tests/test_skill_metadata.py",
    "tests/test_skill_cli.py",
    "tests/test_skill_serialization.py",
)

#: 理由至少这么长 —— 「坏了」「有问题」这种不算理由
MIN_REASON_LEN = 10


# ── 判据实现（写成纯函数，好让下面的变异自证能直接喂它们）──────


def _violations_frozen(non_skill: dict, frozen: frozenset) -> list[str]:
    """D2：排除集与冻结清单必须逐条相同。"""
    added = sorted(set(non_skill) - set(frozen))
    dropped = sorted(set(frozen) - set(non_skill))
    return (["新增（没登记在案的例外）：%s" % n for n in added]
            + ["删掉了（skills/ 下可能已没有它）：%s" % n for n in dropped])


def _violations_reason(non_skill: dict) -> list[str]:
    """D3：每条都要写清「为什么它不是技能」。"""
    bad = []
    for name, why in sorted(non_skill.items()):
        if not isinstance(why, str) or len(why.strip()) < MIN_REASON_LEN:
            bad.append("%s：理由太短或不是字符串（%r）" % (name, why))
    return bad


def _violations_missing_file(non_skill: dict, skills_dir: Path) -> list[str]:
    """D4：排除集里每个名字对应的文件都要真的在 skills/ 下。"""
    return ["%s：skills/ 下已经没有 %s.py 了 ⇒ 排除集过期"
            % (n, n) for n in sorted(non_skill)
            if not (skills_dir / ("%s.py" % n)).exists()]


def _violations_has_yaml(non_skill: dict, skills_dir: Path) -> list[str]:
    """D5：排除集里的模块不许有**技能元数据**的同名 yaml。

    ⚖⚠ 判的是**内容**不是文件名：`skills/registry.yaml` 也叫一个 yaml，
    但它是**清单**（缺 `name`）⇒ ⇒ 「有同名 yaml ⇒ 是技能」是错的。
    ⇒ ⇒ 判据用 `is_skill_metadata`（与 `tests/test_skill_metadata.py` 同一把尺子）。
    """
    return ["%s：在排除集里，却有一份**技能元数据** %s.yaml ⇒ 它**本来就是技能**，"
            "不许藏进排除集" % (n, n) for n in sorted(non_skill)
            if (skills_dir / ("%s.yaml" % n)).exists()
            and is_skill_metadata(skills_dir / ("%s.yaml" % n))]


def _violations_one_consumer(src: str, rel: str) -> list[str]:
    """D6：单个消费方不许自带发现逻辑。"""
    bad = []
    if "def get_skill_modules" in src:
        bad.append("%s：又自己抄了一份 get_skill_modules ⇒ 尺子分家了" % rel)
    if "from tests.skill_discovery import" not in src:
        bad.append("%s：没有从 tests.skill_discovery 取发现逻辑" % rel)
    for name in NON_SKILL_MODULES:
        if re.search(r'["\']%s["\']' % re.escape(name), src):
            bad.append("%s：又抄了一份排除集成员名 %r" % (rel, name))
    return bad


def _violations_copy_consumer(root: Path, consumers) -> list[str]:
    """D6：四道判据必须共用同一份发现逻辑。"""
    bad = []
    for rel in consumers:
        src = (root / rel).read_text(encoding="utf-8")
        bad.extend(_violations_one_consumer(src, rel))
    return bad


# ── D2 ──────────────────────────────────────────────────────────────

def test_D2_排除集与冻结清单逐条相同():
    bad = _violations_frozen(NON_SKILL_MODULES, FROZEN_NON_SKILL)
    assert not bad, (
        "skills/ 的非技能排除集变了：\n  · %s\n"
        "⇒ ⇒ 三选一：\n"
        "  ① 它**其实是技能** ⇒ 把它从排除集里拿掉，并给它补 yaml + run\n"
        "  ② 它**不是技能** ⇒ 把它**挪出 skills/**（本轮 ccf_data / ccf_venues /\n"
        "     report_materials 就是这么处理的）\n"
        "  ③ 它**确实该留在 skills/** ⇒ 在 tests/skill_discovery.py 与本文件里\n"
        "     **同时**登记，并写清「为什么它不是技能」\n"
        "⛔ 第四种「加白名单糊过去」正是这道守卫要防的。"
        % "\n  · ".join(bad))


# ── D3 ──────────────────────────────────────────────────────────────

def test_D3_每条都写清了为什么它不是技能():
    bad = _violations_reason(NON_SKILL_MODULES)
    assert not bad, (
        "这些条目没写清楚「为什么它不是技能」：\n  · %s\n"
        "⇒ ⇒ 一句话说明它属于哪一类（路由层 / 包入口 / 内部模块）即可。"
        % "\n  · ".join(bad))


# ── D4 ──────────────────────────────────────────────────────────────

def test_D4_排除集里的文件都真实存在():
    bad = _violations_missing_file(NON_SKILL_MODULES, SKILLS_DIR)
    assert not bad, (
        "排除集里这些模块已经不在 skills/ 下了：\n  · %s\n"
        "⇒ ⇒ 把它们从排除集里删掉（并同步删掉本文件里的冻结清单）。"
        % "\n  · ".join(bad))


# ── D5 ──────────────────────────────────────────────────────────────

def test_D5_排除集里的模块不许有同名yaml():
    bad = _violations_has_yaml(NON_SKILL_MODULES, SKILLS_DIR)
    assert not bad, (
        "这些模块在排除集里，却有同名 yaml：\n  · %s\n"
        "⇒ ⇒ 有 yaml 就说明它**本来就是技能** ⇒ 把它从排除集里拿掉，\n"
        "     让「每个技能都要有 run」的判据去管它。"
        % "\n  · ".join(bad))


# ── D6 ──────────────────────────────────────────────────────────────

def test_D6_四道判据共用同一份发现逻辑():
    bad = _violations_copy_consumer(ROOT, CONSUMERS)
    assert not bad, (
        "这些判据没有共用同一份发现逻辑：\n  · %s\n"
        "⇒ ⇒ 发现逻辑住在 tests/skill_discovery.py 一处 ⇒ 改那一处，"
        "四道判据一起变 ⇒ ⇒ 抄本之间才不会漂。"
        % "\n  · ".join(bad))


# ── D7：牙齿自证 ───────────────────────────────────────────────────

def test_D7_每条判据都有一条对应的变异能打倒它():
    """⚠⚠ 「有一条守卫」与「它有牙齿」是两件事。

    ⚖ 判别式：**每条判据都要有一条对应的变异**；漏证的那条可能只是个摆设。
    ⇒ ⇒ 这里逐条喂一个变异给 D2~D6 的判据实现，要求它**必须响**。
    """
    import tempfile

    # ── M1 → D2：往排除集里塞一个没登记的名字 ──
    fake = dict(NON_SKILL_MODULES)
    fake["某某某"] = "假装它是登记在案的例外"
    assert _violations_frozen(fake, FROZEN_NON_SKILL), \
        "D2 没牙齿：往排除集里加个名字它不响"

    # ── M2 → D3：把某条的理由清空 ──
    fake = dict(NON_SKILL_MODULES)
    fake["cli"] = ""
    assert _violations_reason(fake), "D3 没牙齿：理由清空它不响"

    # ── M3 → D4：排除集里指向一个 skills/ 下不存在的文件 ──
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / "cli.yaml").write_text("name: cli\n", encoding="utf-8")
        assert _violations_missing_file({"cli": "理由要够长够具体"}, tmp), \
            "D4 没牙齿：文件不在 skills/ 下它不响"

    # ── M4 → D5：排除集里的模块**有**同名 yaml ──
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / "cli.py").write_text("", encoding="utf-8")
        (tmp / "cli.yaml").write_text(
            "name: cli\ndescription: 假装是个技能\nversion: '1.0'\n",
            encoding="utf-8")
        assert _violations_has_yaml({"cli": "理由要够长够具体"}, tmp), \
            "D5 没牙齿：真技能藏进排除集它不响"
        # ⚠⚠ **反向自证**：只是「有个同名 yaml」**不够** ——
        #   `skills/registry.yaml` 就是同名 yaml 却**不是**技能元数据（它是清单）
        #   ⇒ ⇒ D5 判的是**内容** ⇒ ⇒ 清单形状的 yaml 必须**不响**。
        (tmp / "cli.yaml").write_text(
            "version: '1'\ndescription: 清单\nskills: []\n", encoding="utf-8")
        assert not _violations_has_yaml({"cli": "理由要够长够具体"}, tmp), \
            "D5 判错了：清单形状的 yaml 被当成了技能元数据"

    # ── M5 → D6：某个消费方自带一份抄本 ──
    assert _violations_one_consumer(
        'def get_skill_modules():\n    excluded = {"cli"}\n', "假消费方.py"), \
        "D6 没牙齿：消费方自带抄本它不响"
    assert _violations_one_consumer("import os\n", "假消费方.py"), \
        "D6 没牙齿：消费方不从唯一那份取逻辑它不响"
