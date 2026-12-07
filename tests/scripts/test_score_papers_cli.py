"""打分器**必须能被人真正调用**，且退化时必须说破（2026-10-07）。

## 缺口

`scripts/papers/score_papers.py` 原来**只有 `score_db()`，没有 `main()`**。
实测 `python3 scripts/papers/score_papers.py` 输出 **0 字节**，
而 `tests/scripts/test_score_papers.py` 直接调函数 —— **全绿**。

判据证明的是「函数对」，**没有任何一条证明「人拿得到结果」**。
这与本项目记过无数次的那个形状完全一致：判据全绿，产物没有。

## 第二个缺口：退化被渲染成相关性排序

标签是**封闭词表**（真库实测 46 个 task + 16 个 method，全是
`llm_alignment` / `activation_steering` 这类 snake_case）。
用自然语言兴趣词打分时：

    total = 0.6 × tag_score + 0.4 × venue_weight
           ↑ 恒为 0（库里一个都没匹配上）

⇒ 榜单**由 venue 单独决定，却以一副相关性排序的样子打印出来**。
实测 `--tags steering controllability` 的榜首是
`tag=0.0 venue=official total=0.4` 的 ACL 论文 —— 与 steering 毫无关系。

与本项目反复治的那族同源：**缺失被渲染成默认值**。
区别只在于这里连个 `None` 都没有 —— 0.0 看着像「测过了，差一点」。

## 每条判据的「什么样的坏数据能让它变红」

| 判据 | 变异 |
|---|---|
| E1 跑起来**有输出** | 删掉 `main()` / `__main__` 块 ⇒ 红 |
| E2 `--list-tags` 能**单独**跑 | `--tags` 用 `required=True` ⇒ 红 |
| E3 词表里没有的标签 ⇒ **非 0 退出 + 明说不是相关性排序** | 去掉 `degenerate` 判定 ⇒ 红 |
| E4 能命中的标签 ⇒ 退出 0 且**不**报警 | 无条件报警 ⇒ 红 |
| E5 JSON 带 `degenerate` / `suggestions` 字段 | 字段缺失 ⇒ 红 |
| E6 库不存在 ⇒ 非 0 | 静默建空库 ⇒ 红 |

⚠ 全部用 **subprocess 真跑**，不 import 后调函数 ——
   E1 就是为了守住「能跑起来」这件事，import 方式验不到它。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "score_papers.py"


def _seed_db(tmp_path: Path) -> Path:
    """造一个小库：两个词真实存在，一个词谁都没有。"""
    from db import connect
    db = tmp_path / "p.db"
    conn = connect(str(db))
    rows = [
        ("p_hit", "Hit", {"categories": {"task": ["llm_alignment"],
                                        "method": ["activation_steering"]}},
         "accepted", "official"),
        ("p_hit2", "Hit2", {"categories": {"task": ["llm_alignment"]}},
         "accepted", "official"),
        ("p_miss", "Miss", {"categories": {"task": ["llm_foundation"]}},
         "accepted", "official"),
    ]
    for pid, title, cats, venue, level in rows:
        conn.execute("INSERT OR REPLACE INTO papers (id, title, source) "
                     "VALUES (?,?, 'arxiv')", (pid, title))
        import json as _j
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (_j.dumps({**cats,
                                "venue_status": {"status": venue,
                                                 "evidence": level}}),
                      pid))
    conn.commit()
    conn.close()
    return db


def _run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT, capture_output=True, text=True, timeout=180)


@pytest.fixture()
def db(tmp_path):
    return _seed_db(tmp_path)


# ── E1：可执行性（承重的一条）────────────────────────────────────
def test_E1_running_the_script_produces_output(db):
    p = _run("--db", str(db), "--tags", "llm_alignment")
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip(), (
        "跑起来一个字都不输出 —— 这正是原来那个缺口："
        "只有 score_db()，没有 main()，而判据直接调函数所以全绿")


def test_E1b_module_is_importable_without_side_effects():
    """import 不得触发打分/写库（它只是库 + CLI）。

    ⚠ 必须**先注册进 `sys.modules` 再 exec**：`@dataclass` 在求值时会回查
    `sys.modules[cls.__module__]`，没注册就 KeyError/AttributeError。
    我第一版没注册，报的是 `File "score_papers.py", line 79, in <module>
    @dataclass` —— 差点读成「脚本有导入期副作用」，其实是我的加载方式不对。
    """
    p = subprocess.run(
        [sys.executable, "-c",
         "import sys, importlib.util as u; "
         "sys.path.insert(0, %r); "
         "s=u.spec_from_file_location('sp', %r); m=u.module_from_spec(s); "
         "sys.modules['sp']=m; s.loader.exec_module(m); "
         "print('IMPORTED', hasattr(m, 'main'), hasattr(m, 'score_db'))"
         % (str(ROOT), str(SCRIPT))],
        cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert "IMPORTED True True" in p.stdout, p.stdout


# ── E2：--list-tags 能单独跑 ─────────────────────────────────────
def test_E2_list_tags_alone_works(db):
    p = _run("--db", str(db), "--list-tags")
    assert p.returncode == 0, p.stderr
    assert "llm_alignment" in p.stdout, p.stdout
    assert "activation_steering" in p.stdout, p.stdout


def test_E2b_no_tags_and_no_list_tags_is_an_error(db):
    p = _run("--db", str(db))
    assert p.returncode != 0, "既没 --tags 也没 --list-tags 竟返回 0"


# ── E3：退化必须说破并非 0 退出 ─────────────────────────────────
def test_E3_unknown_tag_is_flagged_and_exits_nonzero(db):
    """`steering` 不在词表里 ⇒ 榜单与相关性无关，必须拒绝假装它是。"""
    p = _run("--db", str(db), "--tags", "steering")
    assert p.returncode != 0, "没人匹配上却返回 0"
    assert "不是相关性排序" in p.stdout, p.stdout


def test_E3b_degenerate_suggests_real_terms(db):
    """不能只说「不行」，要**指路**：库里实际有什么。"""
    p = _run("--db", str(db), "--tags", "steering")
    assert "activation_steering" in p.stdout, \
        f"没给出可用的替代词：{p.stdout}"


def test_E3c_degenerate_reason_states_the_cause(db):
    p = _run("--db", str(db), "--tags", "steering")
    assert "0.4" in p.stdout or "venue" in p.stdout, \
        f"没说清榜单实际由什么决定：{p.stdout}"


# ── E4：能命中时不得误报 ─────────────────────────────────────────
def test_E4_hit_tags_exit_zero_and_stay_silent(db):
    p = _run("--db", str(db), "--tags", "llm_alignment")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "不是相关性排序" not in p.stdout, \
        f"明明命中了却报警：{p.stdout}"
    assert "p_hit" in p.stdout, p.stdout


def test_E4b_hit_ranks_above_miss(db):
    """命中的必须排在没命中的前面 —— 这是「相关性排序」的最低要求。"""
    p = _run("--db", str(db), "--tags", "llm_alignment", "--json")
    data = json.loads(p.stdout)
    ids = [r["paper_id"] for r in data["results"]]
    assert ids[0] == "p_hit", f"命中的没排第一：{ids}"
    assert data["degenerate"] is False, data


# ── E5：JSON 模式带机器可读标记 ─────────────────────────────────
def test_E5_json_carries_degenerate_flag(db):
    p = _run("--db", str(db), "--tags", "steering", "--json")
    data = json.loads(p.stdout)
    assert data["degenerate"] is True, data
    assert data["degenerate_reason"], "degenerate 为真却没给原因"
    assert "activation_steering" in data["suggestions"], data


# ── E6：库不存在不得静默 ─────────────────────────────────────────
def test_E6_missing_db_exits_nonzero(tmp_path):
    p = _run("--db", str(tmp_path / "nope.db"), "--tags", "x")
    assert p.returncode != 0, "库不存在竟返回 0"
    assert "nope.db" in (p.stdout + p.stderr), p.stdout + p.stderr