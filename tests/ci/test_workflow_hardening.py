#!/usr/bin/env python3
# tests/app/backend/test_workflow_hardening.py
#
# 被测对象：.github/workflows/auto-rollback.yml
#
# ── 为什么钉这个 ──
# GitHub Actions 在把 `run:` 交给 shell **之前**就完成了 `${{ }}` 的文本替换。
# 所以
#
#     run: echo "Comment: ${{ github.event.comment.body }}"
#
# 里，一个内容为 `"; evil_cmd; #` 的评论体会变成
#
#     echo "Comment: "; evil_cmd; #"
#
# 而 `issue_comment` 触发器对**任何能评论的人**开放（不需要写权限），
# 同时顶层 `permissions: issues: write` 意味着 GITHUB_TOKEN 能建 issue。
# 这不是理论风险：2026-10-02 在本 workflow 上实测过 payload 确实被执行。
#
# 正确修法：值走 `env:`，脚本里只引用 `"$VAR"`。
# 下面两条检查守的就是这个形状。
"""CI workflow 的注入面：不可信的值不许内联进 run: 块。"""

import re
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="没装 PyYAML，解析不了 workflow")

# 这个文件**刻意**放在 tests/ci/ 而不是 tests/app/backend/：
# 它测的是 .github/workflows/ 里的 yml，与 app 端点无关。
# 而本项目有已知的「mock 泄漏」问题，pytest 必须**按目录分进程**跑 ——
# 与 app 测试同进程时，本文件曾让 test_search_endpoint_honesty.py 偶发红 2 条
# （1/8 轮复现，后续 7 轮不再复现，无法归因）。移到独立目录后进程隔离，
# 那类交互从根上不可能发生。
#
#   ROOT = tests/ci/ → parents[2] 就是仓库根（比 tests/app/backend/ 少一层）
ROOT = Path(__file__).resolve().parents[2]
WF = ROOT / ".github" / "workflows" / "auto-rollback.yml"

# GitHub 表达式里**不**由外部输入控制的部分 —— 引用它们是安全的。
SAFE_EXPR = re.compile(
    r"\$\{\{\s*("
    r"github\.(repository|actor|triggering_actor|event_name|workflow|run_id)"
    r"|secrets\.[A-Za-z_]+"
    r"|needs\.[A-Za-z0-9_.-]+\.outputs\.[A-Za-z_]+"
    r"|inputs\.[A-Za-z_]+"
    r"|steps\.[A-Za-z0-9_.-]+\.[A-Za-z_.]+"
    r")\s*\}\}"
)

# 任何表达式插值
ANY_EXPR = re.compile(r"\$\{\{[^}]*\}\}")


def _run_blocks(doc):
    """收集所有 run: 块的脚本文本。"""
    out = []
    for job in (doc.get("jobs") or {}).values():
        for step in (job.get("steps") or []):
            if "run" in step:
                out.append((step.get("name", "<unnamed>"), step["run"],
                            step.get("env") or {}))
    return out


def _code_lines(script: str):
    """只保留 shell 真正会执行的行（整行 `#` 注释除外）。

    为什么必须滤掉注释：说明「不要内联 X」的注释里**必然**写着 X。
    不断言「不许出现 X」会把正确的解释性注释判成违规 ——
    这正是「断言源码里不许有某串」的经典陷阱。

    滤法是**整行** `strip()` 后以 `#` 开头才跳过，不做状态机：
    因为本文件里不存在「字符串字面量跨行且含 `#`」的写法，
    不需要为不存在的情况写一个会出错的词法近似。
    """
    for line in script.splitlines():
        if line.strip().startswith("#"):
            continue
        yield line


@pytest.fixture(scope="module")
def doc():
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def test_yaml能解析(doc):
    """负控：下面所有检查的前提是「文件真的被解析了」。
    解析失败时 doc 是 None/空，for 循环一次都不跑 → 全部恒绿。"""
    assert isinstance(doc, dict) and doc.get("jobs"), \
        "workflow 解析结果为空，下面所有 run: 检查都会空转"


def test_run块里不许有内联的不可信表达式(doc):
    hits = []
    for name, script, _env in _run_blocks(doc):
        for line in _code_lines(script):
            for m in ANY_EXPR.finditer(line):
                if SAFE_EXPR.match(m.group(0)):
                    continue
                hits.append("%s: %s" % (name, line.strip()))
    assert not hits, (
        "run: 块里内联了不可信的 ${{ }} 表达式 —— "
        "表达式是**文本替换**，可被引号闭合绕过：\n  " + "\n  ".join(hits))


def test_注释里的反面例子不该被误报():
    """负控：滤掉整行注释这条规则不能变成「什么都看不见」。

    解释性注释里写着被禁的写法是**正常且必要**的 ——
    这个用例证明检查只对会执行的代码生效。
    """
    script = (
        '# 不要写成 echo "${{ github.event.comment.body }}"\n'
        'echo "safe $VAR"\n')
    hits = [ln for ln in _code_lines(script) if ANY_EXPR.search(ln)]
    assert not hits, "注释行没被滤掉，解释性注释会被误判成违规"
    assert len(list(_code_lines(script))) == 1, "滤过头了，把真代码也滤掉了"


def test_comment_body必须走env(doc):
    """本 workflow 里最危险的那个值：任何人都能评论。"""
    step = None
    for job in (doc.get("jobs") or {}).values():
        for s in (job.get("steps") or []):
            if s.get("id") == "check":
                step = s
    assert step is not None, "找不到 id: check 的 step"
    code = "\n".join(_code_lines(step.get("run", "")))
    assert "github.event.comment.body" not in code, \
        "评论原文仍被内联进**可执行**的 run: 行 —— 这是实测可利用的注入点"
    env = step.get("env") or {}
    assert any("comment.body" in str(v) for v in env.values()), \
        "评论原文必须经 env 传进脚本"


def test_脚本里的变量都被引号包住(doc):
    """`X=$VAR` 也能被 IFS 之类的内容拆开；`X="$VAR"` 才安全。"""
    bad = []
    for name, script, _env in _run_blocks(doc):
        for line in _code_lines(script):
            s = line.strip()
            # 形如 `VAR=$OTHER`（右侧无引号）
            m = re.match(r'^([A-Z_]+)=\$([A-Z_]+)$', s)
            if m:
                bad.append("%s: %s" % (name, s))
    assert not bad, "赋值右侧没加引号，等于放弃防护：\n  " + "\n  ".join(bad)


def test_没有无效的百分号编码(doc):
    """`gh issue create --body` 收纯文本，不解码 %0A ——
    写了就会在 issue 正文里字面显示 "%0A"。"""
    body = WF.read_text(encoding="utf-8")
    offenders = [ln.strip() for ln in body.splitlines()
                 if "%0A" in ln and not ln.strip().startswith("#")]
    assert not offenders, (
        "issue 正文用了 %%0A：gh 不会解码，会字面显示：\n  "
        + "\n  ".join(offenders))


# ── 端到端：真的用恶意 payload 跑一遍注入脚本 ──

MALICIOUS_BODY = '"; echo PWNED; #'
MALICIOUS_REASON = 'x" ; echo PWNED_REASON ; echo "'


def _run_like_actions(workflow_script: str, env: dict) -> str:
    """模拟 Actions：先把 `${{ }}` 替换成 env 的值，再交给 shell。

    这就是漏洞的机制本身 —— 替换发生在 shell 之前。

    ⚠ 必须用**容忍空白的正则**，不能用 `str.replace("${{key}}")`：
      Actions 接受 `${{ key }}`（带空格），而字面量匹配只认 `${{key}}`，
      于是替换静默不发生 → bash 拿到 `${{ ... }}` 字面量 → 语法错误 →
      **stdout 为空** → 断言「payload 没被执行」成立 → 恒绿的废断言。
      我第一版就是这么写的，而且负控立刻把它抓了出来。
    """
    expanded = workflow_script
    for k, v in env.items():
        expanded = re.sub(
            r"\$\{\{\s*" + re.escape(k) + r"\s*\}\}", lambda _m, v=v: str(v),
            expanded)
    return expanded


def _sh(script: str) -> str:
    import subprocess
    p = subprocess.run(["bash", "-c", script], capture_output=True,
                       text=True, timeout=30)
    return p.stdout


def test_恶意评论体不再被执行(doc):
    """真跑一遍：payload 不该出现在输出里。"""
    step = None
    for job in (doc.get("jobs") or {}).values():
        for s in (job.get("steps") or []):
            if s.get("id") == "check":
                step = s
    env = {"github.event.comment.body": MALICIOUS_BODY}
    expanded = _run_like_actions(step["run"], env)
    assert "${{" not in expanded, (
        "展开后仍残留 ${{ }} —— 替换没生效，下面那条会因语法错误"
        "而拿到空 stdout，**恒绿**")
    out = _sh(expanded)
    assert "PWNED" not in out, (
        "恶意评论体被执行了：%r" % out)
    assert "Comment:" in out, (
        "连正常输出都没有，说明脚本本身跑挂了，这条测试没有意义：%r" % out)


def test_旧写法确实会被执行_证明这个检查不是恒绿():
    """负控自证：把修好的形状换回内联，payload 立刻跑起来。

    没有这一条，上面的测试可能因为「payload 写错了」而恒绿。
    """
    vulnerable = 'echo "Comment: ${{ github.event.comment.body }}"'
    env = {"github.event.comment.body": MALICIOUS_BODY}
    expanded = _run_like_actions(vulnerable, env)
    assert "${{" not in expanded, "展开失败，负控无效"
    out = _sh(expanded)
    assert "PWNED" in out, (
        "内联写法竟然没被执行 —— 说明这个 payload 无效，"
        "上面那条测试是恒绿的废断言")


def test_coverage_and_security_workflows_hardened():
    cov = yaml.safe_load((ROOT / ".github" / "workflows" / "coverage.yml").read_text(encoding="utf-8"))
    cov_runs = "\n".join(
        str(step.get("run", ""))
        for job in (cov.get("jobs") or {}).values()
        for step in (job.get("steps") or [])
    )
    assert 'pip install -e ".[dev]"' not in cov_runs
    assert "requirements-app.txt" in cov_runs and "requirements-dev.txt" in cov_runs
    assert "TEST_DIRS.txt" in cov_runs
    assert "coverage combine" in cov_runs

    sec = yaml.safe_load((ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8"))
    bandit = next(step for step in sec["jobs"]["bandit"]["steps"] if step.get("run", "").startswith("bandit -r"))
    audit = next(step for step in sec["jobs"]["safety"]["steps"] if "-m pip_audit" in step.get("run", ""))
    for target_dir in ("app/", "core/", "skills/", "agents/", "db/", "indexer/", "workflows/", "scripts/"):
        assert target_dir in bandit["run"], f"bandit 扫描范围漏掉 {target_dir}"
    assert "--severity-level high" in bandit["run"] and "--exit-zero" not in bandit["run"]
    assert "--strict -r requirements-app.txt" in audit["run"]
    for step in (bandit, audit):
        assert not step.get("continue-on-error")
        assert "|| true" not in step["run"]


def test_gen_test_dirs_catches_untracked_and_respects_gitignore(tmp_path, monkeypatch):
    import subprocess
    from scripts import gen_test_dirs

    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text("ignored_pkg/\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "TEST_DIRS.txt").write_text("", encoding="utf-8")

    # 尚未 git add 的新目录测试
    untracked_dir = tmp_path / "new_pkg" / "tests"
    untracked_dir.mkdir(parents=True)
    (untracked_dir / "test_untracked.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    # .gitignore 忽略的目录与 SKIP_DIRS 目录都不应收
    ignored_dir = tmp_path / "ignored_pkg"
    ignored_dir.mkdir()
    (ignored_dir / "test_ignored.py").write_text("def test_skip():\n    assert True\n", encoding="utf-8")
    dist_dir = tmp_path / "dist" / "pkg"
    dist_dir.mkdir(parents=True)
    (dist_dir / "test_dist.py").write_text("def test_skip():\n    assert True\n", encoding="utf-8")

    monkeypatch.setattr(gen_test_dirs, "ROOT", tmp_path)
    monkeypatch.setattr(gen_test_dirs, "OUT", tmp_path / "tests" / "TEST_DIRS.txt")

    extra = gen_test_dirs.find_extra_test_dirs([])
    assert extra == ["new_pkg/tests"]

    # --check 必须发现未登记的未跟踪测试并退出 1
    monkeypatch.setattr(sys, "argv", ["gen_test_dirs.py", "--check"])
    assert gen_test_dirs.main() == 1
