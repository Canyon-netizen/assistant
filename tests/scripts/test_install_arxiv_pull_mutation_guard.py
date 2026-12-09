#!/usr/bin/env python3
# tests/scripts/test_install_arxiv_pull_mutation_guard.py
#
# 变异自测：证明 `test_install_arxiv_pull.py` 的 **D 组**判据真的会因为
# `cmd_status` / `_due_verdict` 被改坏而变红。全绿说明不了任何问题，
# 除非能证明它还会红。
#
# ## 为什么必须单独一份（而不是并进 tests/indexer 那份）
#
# 那一份守的是 `indexer/search.py` + `db/indexer/incremental.py` + `db/migrate.py`，
# 各自原地改自己的源码。这里守的是 `scripts/papers/arxiv_pull.py` +
# `scripts/papers/install_arxiv_pull.py`，同样是原地改。合成一份的话一次运行要同时动
# 5 个文件，还原顺序一错就是半个仓库停在变异态 —— 而 scripts/ 是**生产入口**
# （launchd 每天凌晨就跑 arxiv_pull.py），停在变异态的代价比 indexer 高。
#
# ⚠ 崩溃保护：本文件**原地改生产源码**。进程被 kill / 断电时 finally 不执行，
#   仓库就永久停在变异态。症状极阴（arxiv_pull 行为变了但没测试红）。
#   ⇒ 改动前先落 .bak，任何一次进入本文件都先自愈。
"""`install_arxiv_pull.py status` 判定腿的变异自测。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_AP = ROOT / "scripts" / "papers" / "install_arxiv_pull.py"
_PULL = ROOT / "scripts" / "papers" / "arxiv_pull.py"

TARGETS = {
    _AP: _AP.with_suffix(".py.mutationbak"),
    _PULL: _PULL.with_suffix(".py.mutationbak"),
}

_GUARDED = "tests/scripts/test_install_arxiv_pull.py"


def _heal_if_left_mutated():
    for src, bak in TARGETS.items():
        if bak.exists():
            src.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()


_heal_if_left_mutated()


# (变异名, 目标源文件, 锚点 new, 替换成 old)
# ⚠ 顺序：new 是**当前正确实现**的原文，old 是**只违反一条断言子句**的变异体。
#   凡是碰 `test_install_arxiv_pull.py` 判不到的臂，写在这里并让台架红，
#   那样「变异打不动」就不会被默默放过。
MUTATIONS = [
    # ── M1：status 永远说「还早」 ──
    # 违反的子句：`_assert_agrees` 的 `v is due`。
    # 只改这一个分支 —— `_due_verdict` 与阈值全对，**只有 status 的措辞**坏了。
    ("status永远说还早", _AP,
     '    if due:\n'
     '        print("  现在**该跑**：%s" % reason)',
     '    if False:\n'
     '        print("  现在**该跑**：%s" % reason)'),

    # ── M2：去掉「小时」量词 ──
    # 违反的子句：D9 的 `"小时" in clean`。
    # ⚠ 这一条**只有 D9 抓得住**：D3 判的是 `v is due`，而 `_verdict` 靠
    #   「还早」两个字取结论，量词删掉不影响它 ⇒ 其余 11 条照样绿。
    #   也就是说 D 组整体对「量词」是**单点覆盖**，台架是唯一能看见这件事的地方。
    ("还早分支去掉小时量词", _AP,
     '        print("  **还早 %.1f 小时**：%s" % (min_hours - age_h, reason))',
     '        print("  **还早 %.1f**：%s" % (min_hours - age_h, reason))'),

    # ── M3：阈值减一 ──
    # 违反的性质：**20 小时阈值本身算错**。
    # ⚠⚠ 预期打不死 D 组 —— 见下面「台架自己打不死自己」那节的说明。
    #   保留在这里是为了让「它打不死」这件事**被记下来并让台架红**，
    #   而不是在下一个会话里被重新发现一遍。
    ("阈值偷偷减一小时", _PULL,
     "    due = age_h >= min_hours",
     "    due = age_h >= min_hours - 1"),

    # ── M4：plist 里的 --min-hours 不被采纳 ──
    # 违反的性质：`_scheduled_min_hours` 必须优先读 plist。
    # ⚠ D10 走的是 `args.min_hours`（第一分支）⇒ 打不死 ⇒ 需要 D13 覆盖 plist 路径。
    ("plist的min-hours不被采纳", _AP,
     '            if "--min-hours" in argv:\n'
     '                return float(argv[argv.index("--min-hours") + 1])',
     '            if False:\n'
     '                return float(argv[argv.index("--min-hours") + 1])'),

    # ── M5：判定失败被静默吞掉 ──
    # 违反的子句：D11/D12 的 `"判定不了" not in clean`，
    #   以及 `_assert_agrees` 的「必须能分辨出结论」（`_verdict` 返回 None）。
    #   这正是 2026-10-10 真机那句 `判定不了（TypeError: … >= NoneType）`
    #   当初**被 except 降级掉**的写法 —— 降级本身合法，静默才是病。
    ("判定失败被静默吞掉", _AP,
     '        print("  现在该不该跑：**判定不了**（%s: %s）" % (type(e).__name__, e))\n'
     '        return',
     '        return'),

    # ── M6–M8：`scheduled` 的**接线**（K 组，2026-10-16 新增） ──
    #
    # ⚠⚠ `scheduled = PLIST_PATH.is_file() and loaded` 两个条件是**两个**，
    #   而「有人会来跑它」只有两样**都**在才成立。
    #   ⚗ 两种只查一半的错法在真机上都会发生（plist 由别的用户装、
    #     `launchctl load` 失败过、重启后没捞回来、sudo 与非 sudo 混装），
    #   而**两种都是假绿灯** ⇒ K 组必须四种组合全测，否则这两条照样全绿。
    ("只查launchd不查plist", _AP,
     '    scheduled = PLIST_PATH.is_file() and loaded',
     '    scheduled = loaded'),

    ("只查plist不查launchd", _AP,
     '    scheduled = PLIST_PATH.is_file() and loaded',
     '    scheduled = PLIST_PATH.is_file()'),

    ("scheduled被写死成真", _AP,
     '    scheduled = PLIST_PATH.is_file() and loaded',
     '    scheduled = True'),

    # ── M9–M10：告警本身的**条件**（K1/K2/K3 红 · K4 反向红） ──
    #
    # ⚠⚠ M9 与 M10 是**一对**，缺一不可：
    #   只测「必须出现」⇒ `if False:`（永远不喊）照样全绿；
    #   只测「不许出现」⇒ `if True:`（永远喊 = 恒定告警）照样全绿。
    # ⚗ **恒定告警**同样是病：用户真装好之后它还这么喊 ⇒ 用户学会无视它
    #   ⇒ 下次真的没装时又被无视。告警的可信度来自它的**分辨力**。
    ("没自动任务的告警永远不打", _AP,
     '    if not scheduled:',
     '    if False:'),

    ("没自动任务的告警恒定打", _AP,
     '    if not scheduled:',
     '    if True:'),

    # ── M11：`--rel-*` 门槛的**披露**（L1） ──
    #
    # 违反的性质：打了「✅ 已开」却不说它**实测拦不住**
    # ⇒ 一个**开着但恒绿**的闸，看起来像一把锁。
    ("门槛已开却不披露拦不住", _AP,
     '                print("     ⚠⚠ 但**实测拦截率 0%**（`--rel-*` 两个都别当成把关手段，"\n'
     '                      "实测数字见 arxiv_pull.py --help）")',
     '                print("     ⚠⚠ 拦截率未测（细节见 arxiv_pull.py --help）")'),

    # ── M12：把实测无效的参数**收回**（L2） ──
    #
    # ⚠⚠ 只改 `--extra` **那一行**里的示例值 ——
    #   ⚗ 不许删掉整条建议（那是 L3 守的另一件事，见 M13）。
    #   ⚗ 也不许把披露里点名它的那半句算进来（那是**正确**用法，
    #     「点名它是为了说它没用」）⇒ 判据 L2 已收窄到 `--extra` 建议行。
    ("又把拦不住的参数写回建议", _AP,
     '                print("         --extra \'--max-subs 14\'")',
     '                print("         --extra \'--max-subs 14 --rel-relative 0.2\'")'),

    # ── M13：矫枉过正 —— 收回门槛建议时**连坐删掉** `--embed-url`（L3） ──
    #
    # ⚠⚠ `--embed-url` 决定夜里拉到的块**写不写向量**（不写 ⇒ 检索退纯 FTS），
    #   它与门槛**不是一件事**，而且确实有用 ⇒ 收回无效建议不许连坐删掉有用的。
    ("连坐删掉了embed_url建议", _AP,
     '                print("       install_arxiv_pull.py install --embed-url %s \\\\"\n'
     '                      % (eu or _current_embed_url() or "<你的嵌入端点>"))\n'
     '                print("         --extra \'--max-subs 14\'")',
     '                print("       install_arxiv_pull.py install <你的嵌入端点>")\n'
     '                print("         --extra \'--max-subs 14\'")'),
]


def _run(target):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(target), "-q",
         "-p", "no:cacheprovider", "--no-header"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
    )
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize(
    "name,src,new,old", MUTATIONS, ids=[m[0] for m in MUTATIONS],
)
def test_变异自测_改坏判定腿_必须有用例变红(name, src, new, old):
    original = src.read_text(encoding="utf-8")

    # ⚠⚠ 锚点必须**恰好出现一次**。出现 0 次 = 源码结构变了、变异根本没打上去
    #   （旧写法是 `replace(..., 1)` 打头一处，于是「头一处没匹配上」和
    #   「匹配上了但判据没牙齿」两种完全不同的故障长得一模一样）；
    #   出现 2 次以上 = 只改了一处、另一处还在，变异是残缺的。
    n = original.count(new)
    assert n == 1, (
        "变异锚点出现 %d 次（必须恰好 1 次）：%s\n锚点=%r"
        % (n, name, new[:60]))

    bak = TARGETS[src]
    mutated = original.replace(new, old, 1)
    assert mutated != original, "变异体与原文相同：%s" % name
    try:
        bak.write_text(original, encoding="utf-8")
        src.write_text(mutated, encoding="utf-8")
        code, out = _run(ROOT / _GUARDED)
    finally:
        src.write_text(original, encoding="utf-8")
        if bak.exists():
            bak.unlink()
    # 还原后必须重新变绿，否则「刚才红过」可能只是文件被写坏了
    back, back_out = _run(ROOT / _GUARDED)
    assert back == 0, (
        "还原源码后仍然不是全绿 —— 判据本身有问题，下面那次红不算数：\n%s"
        % back_out[-2000:])
    assert code != 0, (
        "把「%s」改坏后 D 组**照样全绿** ⇒ 这些断言没在守这个行为。\n"
        "要么判据缺一条覆盖，要么这条性质压根不需要判（那就把它从 "
        "MUTATIONS 里删掉并写明理由，别留一条永远绿的臂）。" % name)


def _residue_failures(texts, baseline=None):
    """「源码没有停在变异态」的问题清单（空 = 干净）。

    ⚠⚠ 两种判定方式，缺一不可（这是抄 `tests/indexer/test_mutation_guard.py`
      时漏掉、实测撞回来的）：

      · `new in old`（old 是 new 的超串）⇒ **次数判不出来**。
        M3「阈值偷偷减一小时」就是这样：
            new = "    due = age_h >= min_hours"
            old = "    due = age_h >= min_hours - 1"
        变异体里 `new` 仍是 `old` 的子串 ⇒ 出现次数**没变** ⇒ 只按次数比，
        残骸自测对这条**永远零报告**，于是「停在 M3 变异态」这件事查不出来。
        ⇒ 这一支只能查 `old` 不在。
      · 否则按 `new` 的**出现次数**比（同一个字符串出现 N 次时，
        「还在」≠「没被动过」，只查在不在会判错）。
    """
    base = baseline if baseline is not None else texts
    bad = []
    for name, src, new, old in MUTATIONS:
        if new in old:
            if old in texts[src]:
                bad.append("「%s」：`old` 锚点还在 %s 里（old ⊇ new，"
                           "次数判不出来，只能查 old）—— 可能停在变异态"
                           % (name, src.name))
            continue
        n_before = base[src].count(new)
        n_now = texts[src].count(new)
        if n_now < n_before:
            bad.append("「%s」的锚点在 %s 里从 %d 处降到 %d 处"
                       % (name, src.name, n_before, n_now))
    for src, bak in TARGETS.items():
        if bak.exists():
            bad.append("遗留了 %s，说明上次自测没跑完" % bak)
    return bad


def test_自测本身不留残骸():
    texts = {p: p.read_text(encoding="utf-8") for p in TARGETS}
    bad = _residue_failures(texts)
    assert not bad, "源码可能停在变异态：\n" + "\n".join(bad)


def test_残骸自测能抓住变异态():
    """残骸自测自己的牙齿：任意一条变异 ⇒ 恰好报出它。"""
    texts = {p: p.read_text(encoding="utf-8") for p in TARGETS}
    assert not _residue_failures(texts), "干净源码就报问题，判据本身有问题"
    for name, src, new, old in MUTATIONS:
        mutated = dict(texts)
        mutated[src] = texts[src].replace(new, old, 1)
        assert mutated[src] != texts[src], "锚点已失效：%s" % name
        bad = _residue_failures(mutated, baseline=texts)
        assert any(name in b for b in bad), (
            "把「%s」改成变异态后残骸自测一条都没报：%s" % (name, bad))
