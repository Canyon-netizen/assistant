"""U+FFFD（``）守卫 —— 登记基线，**只对新增损坏判红**。

## 为什么要有这条

`test_no_raw_control_chars.py` 只管**裸控制字符**，**不管 U+FFFD**。
而 U+FFFD 是一种**隐形损坏**：

- 它是**解码失败后的替换字符** ⇒ **原字已经没了**，按上下文猜也未必猜得对；
- 它**不改变文件大小与行数** ⇒ 编译得过、diff 看得出「只改了一行」；
- ⚠⚠ **测试不会因此变红**（除非断言正好碰到那一句）
  ⇒ 它会静悄悄地留在仓库里，跟着提交传播。

⚠ 实测（`git ls-files` 全量，2026-10-15）：**3,680 个跟踪文件里 56 个带 U+FFFD，
合计 168 处**；其中 12 个在 `dist/`（构建产物，会重新生成），
⇒ **源文件 44 个 / 128 处**。

## 为什么是「登记基线」而不是「当场判红」

⚠ 原字已丢 ⇒ 一次性猜 128 个是不可靠的，而**当场判红会让整条守卫从第一天就红**，
⇒ 守卫等于不存在。
⚗ 这里照搬 `test_md_links.py` 的 `KNOWN_MISSING` 模式（项目里已有先例）：
**登记现存欠账 + 只对新增判红**。

## 覆盖范围

⚠ 只扫 `git ls-files` 里的**源文件**，**排除 `dist/`**：
构建产物会随源文件重新生成，把它们纳入只会制造「改了源却忘了改产物」的噪音。"""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

KNOWN_FFFD = {
    # ⚖ 2026-10-23（第二十九轮）：`tests/e1/test_library_bibtex_export.py`
    #   原登记 **2 处** U+FFFD ⇒ 那一段（venue 筛选口径的旧注释）在本轮
    #   **整段被替换**（口径从 `categories.venue` 变成 `meta_json.venue_status`）
    #   ⇒ ⇒ 文件现在 **0 处** ⇒ ⇒ 按 D3「修好了要移出清单」**移出**。
    #   ⚖ 顺带：那条判据的**期望没变**（筛了 venue=Nature 必须导成 @article），
    #   变的只是**夹具与注释**⇒ ⇒ 不是「把判据删了让它变绿」。
    'skills/network/web_search.py': (9, "同事未提交改动里，本会话不碰"),
    'tests/scripts/test_score_papers_ranking.py': (7, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/e1/test_meta_leg_retrieval.py': (4, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/desktop_bridge.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/frontend/tests/citation_chain.test.mjs': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/frontend/tests/fulltext_reading_defects.test.mjs': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/frontend/tests/papers_import_and_mode.test.mjs': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/frontend/tests/skill_stat_not_a_fake.test.mjs': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/frontend/tests/workflow_output_path.test.mjs': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'db/venue_status.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'scripts/papers/backfill_proceedings.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'scripts/papers/relabel_appendix_chunks.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'skills/tests/test_code_reproduce_dryrun_visible.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'skills/tests/test_web_search.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'skills/tests/test_web_search_zh_gate.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/app/backend/test_notes_api.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/app/test_paper_fulltext_portability.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/db/test_arxiv_fulltext.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/e1/test_chat_citation_dedup.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/e1/test_desktop_bridge.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/e1/test_fulltext_reachability.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/scripts/test_backfill_proceedings.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/scripts/test_backfill_proceedings_local.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/workflows/test_http_wiring.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/workflows/test_route_paper_reading.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/workflows/test_status_as_failure_signal.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'workflows/auto_route.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'workflows/compose.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'workflows/tests/test_step_type_declared_vs_implemented.py': (3, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/backend/chat.py': (2, "同事未提交改动里，本会话不碰"),
    'app/frontend/tests/web_search_toggle_truth.test.mjs': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'app/frontend/tests/web_search_warning_attached.test.mjs': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'benchmarks/baselines/paper_retrieval_eval.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'packaging/macos/build_app.sh': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'skills/tests/test_arxiv_zh_mainline_terms.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'skills/tests/test_latex_error_keys.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/app/backend/test_llm_failure_consistency.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/app/backend/test_web_search_hint.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/db/test_scoring_preconditions.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/e1/test_zh_section_terms.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/indexer/test_source_localization.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
    'tests/repo_hygiene/test_frontend_slice_windows.py': (2, "同事未提交改动里，本会话不碰"),
    'tests/repo_hygiene/test_output_schema_runtime.py': (2, "U+FFFD 是解码失败后的替换字符，原字已丢；逐个猜属内容决策，待拍板"),
}


def _tracked_source_files():
    """`git ls-files` 里的源文件（排除 `dist/` 构建产物）。"""
    out = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                         capture_output=True, text=True).stdout.split()
    return [f for f in out
            if not f.startswith("dist/")
            and not f.startswith("build/")
            and (ROOT / f).is_file()]


def _count_fffd(path):
    """该文件里 U+FFFD 的出现次数；读不了（编码/二进制）就不算。

    ⚠⚠ 下面这个字面量**必须写成转义** ``\\uFFFD`` 而不是把字符本身贴进来：
    这个文件一旦被 `git add`，`git ls-files` 就会把它算进被扫对象，
    而它自己那 1 处字面量**不在 KNOWN_FFFD 里** ⇒ `test_D1` 会把自己判红。
    🔴 实测踩过：`git add` 的瞬间 D1 就炸了（自指）。
    ✅ 转义写法让本文件含 0 处 U+FFFD ⇒ 不必自我登记、也没有覆盖盲区。
    ⚗ 而**万一**后人真往这里贴了字面量，D1 会立刻抓到（它在扫描范围内）——
    那是正确的行为，不需要额外再加一条判据。
    """
    try:
        return (ROOT / path).read_text(encoding="utf-8").count("\uFFFD")
    except (OSError, UnicodeDecodeError):
        return 0


def _observed():
    out = {}
    for f in _tracked_source_files():
        n = _count_fffd(f)
        if n:
            out[f] = n
    return out


def test_D1_新出现的替换字符必须判红():
    """⚠ 这条是守卫的目的：新增的解码损坏不许悄悄进来。"""
    unknown = sorted(set(_observed()) - set(KNOWN_FFFD))
    assert not unknown, (
        "新出现 %d 个文件含 U+FFFD（不在已知欠账清单里）：\n  %s\n"
        "⚠ U+FFFD 是解码失败后的替换字符，**原字已经丢了** ⇒ "
        "别直接删掉它了事，那会把这段文字变成缺口；"
        "要么按上下文把原字写回去，要么登记进 KNOWN_FFFD 并写清为什么修不了"
        % (len(unknown), "\n  ".join(unknown)))


def test_D2_已知文件里替换字符变多要判红():
    """⚠ 登记的是**条数**不是「有没有」⇒ 同一个文件里多一处也会被抓到。"""
    obs = _observed()
    grew = [(f, KNOWN_FFFD[f][0], obs[f])
            for f, n in obs.items() if f in KNOWN_FFFD and obs[f] > KNOWN_FFFD[f][0]]
    assert not grew, (
        "这些文件的 U+FFFD 比登记时更多了：%s\n"
        "⚠ 登记的是条数 ⇒ 多出来的是**新增**损坏" % grew)


def test_D3_已知文件修好了要移出清单():
    """⚠ 清单腐烂的检测：哪天有人把某处的 U+FFFD 修好了，
    它就该从清单里消失 —— 否则清单会一直谎报「欠账」。"""
    fixed = sorted(f for f, (n, _why) in KNOWN_FFFD.items()
                   if _count_fffd(f) < n)
    assert not fixed, (
        "这些文件的 U+FFFD 已少于登记条数，请更新 KNOWN_FFFD：%s" % fixed)


def test_D4_欠账清单不许被悄悄删空():
    """⚠⚠ 防「删清单让判据变绿」——那不是修好，是把问题搬进代码注释里。"""
    assert len(KNOWN_FFFD) >= 40, (
        "KNOWN_FFFD 只剩 %d 条 ⇒ 有人删了清单条目来让 D1 变绿"
        "（当前实测源文件带 U+FFFD 的有 44 个）" % len(KNOWN_FFFD))


def test_D5_每条欠账都必须写清为什么():
    """⚠ 照 `test_md_links.py` 的 D4：条目不许是空理由。"""
    empty = sorted(f for f, (_n, why) in KNOWN_FFFD.items() if not (why or "").strip())
    assert not empty, f"这些条目没写为什么修不了：{empty}"
