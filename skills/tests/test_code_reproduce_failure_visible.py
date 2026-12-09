"""code_reproduce 的失败可见性 + commit 归属（2026-10-01 两处修复的回归锁）。

A5 —— 「复现命令没跑到，界面显示成功」：
    run_steps 把失败记在**嵌套**的 failed 键里，而 workflows/engine.py 的
    _ERROR_KEYS 只查返回值**顶层**的 error/errors/write_error/warning/warnings。
    实测：第一步 exit 3 → executed=0、第二步根本没执行，引擎判 ('ok', '')。
    复现报告写着「ok」，用户以为复现跑通了。

A5b —— 「commit 属于别人家的仓库」：
    _rev_parse 只问 git 要 HEAD 短 hash，而 `git rev-parse` 会沿目录**向上**
    找 .git，在工作区里它永远找得到东西。实测工作区里一个连 .git 都没有的
    普通目录（.runtime/.../repro3）返回的是**本项目自己的 HEAD**；再经
    clone_repo 的「目录非空，跳过 clone」幂等分支原样上报 —— 复现报告里
    写着一个看着精确可信、实际与被复现代码毫无关系的 hash。

两条都是打**公开入口的返回值 + 引擎判定**，不打私有实现细节：
私有函数改名或被绕过，用例仍应抓得住回退。

—— 哪些用例真能抓住回退（2026-10-01 实测：把实现改回旧写法后跑本文件）——
  · A5 顶层 error      → 6 条变红（含 run_reproduce / run(action=run) 两层接线）
  · A5b _rev_parse 守卫 → 5 条变红
  · CLI 吞日志路径      → 1 条变红
  合计 12/21 抓住回退。另外 9 条抓不住，但各有各的职责，不是凑数：
  · 4 条「不许误报」：全成功 / dry_run / 日志写失败两条既有路径 ——
    守卫的另一半，改坏了它们不会变红（正因如此它们才必要）。
  · 2 条「事实锁」：executed=0、失败后那步没执行、嵌套 failed 仍在 ——
    钉的是本来就没变过的行为。
  · 2 条 happy path：真仓库 / file:// 真克隆仍能拿到 commit ——
    防止守卫写成「永远返回 None」。
  · 1 条 `test_不是git仓库时返回None`：**对 A5b 回退是空转的** ——
    tmp_path 本身不在任何 git 仓库里，旧实现同样返回 None。
    真正咬住 A5b 的是「外层仓库里的非 git 目录」那几条。
    留在这儿只是把契约写全，不是回归锁。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from skills.research.code_reproduce import _rev_parse, clone_repo, run, run_reproduce, run_steps
from workflows.engine import _classify_result

git_required = pytest.mark.skipif(
    shutil.which("git") is None, reason="需要 git"
)


# ─────────────────────────── fixtures / helpers ───────────────────────────


def _init_repo(path: Path) -> str:
    """建一个带一次提交的真 git 仓库，返回它的短 HEAD。"""
    path.mkdir(parents=True, exist_ok=True)
    (path / "a.txt").write_text("a", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(path)],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "add", "-A"],
                   check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.email=t@example.com",
         "-c", "user.name=t", "-c", "commit.gpgsign=false",
         "commit", "-qm", "init"],
        check=True, capture_output=True)
    return _head(path)


def _head(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        check=True, capture_output=True, text=True).stdout.strip()


def _nonempty_dir(path: Path) -> Path:
    """建一个非空但**不是** git 仓库的目录。"""
    path.mkdir(parents=True, exist_ok=True)
    (path / "file.txt").write_text("x", encoding="utf-8")
    return path


# 第一步就非零退出的复现命令（无害），第二步是「不该跑到」的 marker
FAIL_STEPS = [
    {"cmd": 'python3 -c "raise SystemExit(3)"', "why": "用户指定的复现命令"},
    {"cmd": "echo should-not-run", "why": "marker"},
]


# ─────────────────────────── A5 失败可见性 ───────────────────────────


class TestStepFailureVisible:
    """run_steps 失败时必须在**顶层**给引擎一个看得到的信号。"""

    def test_失败时顶层有error(self, tmp_path):
        r = run_steps(FAIL_STEPS, workdir=str(tmp_path), dry_run=False)
        assert "error" in r, \
            "失败只写在嵌套的 failed 里，engine._ERROR_KEYS 只查顶层 → 判 ok"
        assert "第 1 步" in r["error"]

    def test_引擎不再判ok(self, tmp_path):
        """本轮修复的核心断言：只留嵌套 failed 时它必红。"""
        r = run_steps(FAIL_STEPS, workdir=str(tmp_path), dry_run=False)
        state, msg = _classify_result(r)
        assert state != "ok", \
            "第一步 exit 3、后续步骤没跑，却判 ok（message=%r）—— 假绿灯" % (msg,)

    def test_错误文本含命令与退出码(self, tmp_path):
        """报错要能让人直接去查：哪条命令、什么退出码。"""
        r = run_steps(FAIL_STEPS, workdir=str(tmp_path), dry_run=False)
        assert "raise SystemExit(3)" in r["error"]
        assert "exit 3" in r["error"]

    def test_顺带钉住被掩盖的事实(self, tmp_path):
        """executed=0 + 后续步骤没执行，是这次假绿灯的根因。"""
        r = run_steps(FAIL_STEPS, workdir=str(tmp_path), dry_run=False)
        assert r["executed"] == 0
        log = Path(r["log_path"]).read_text(encoding="utf-8")
        assert "should-not-run" not in log

    def test_嵌套failed仍然保留(self, tmp_path):
        """补 error 不能顶掉 failed：老调用方（含 CLI main）读的是它。"""
        r = run_steps(FAIL_STEPS, workdir=str(tmp_path), dry_run=False)
        assert r["failed"]["index"] == 1
        assert r["failed"]["returncode"] == 3

    def test_超时也走顶层error(self, tmp_path):
        """TimeoutExpired 分支是另一条 return，不能只改一半。"""
        r = run_steps([{"cmd": "sleep 5", "why": ""}], workdir=str(tmp_path),
                      dry_run=False, step_timeout=1)
        assert "error" in r, "超时失败只有嵌套 failed，引擎看不见"
        assert "超时" in r["error"]

    def test_run_reproduce透传顶层error(self, tmp_path):
        """run_reproduce 是 run_steps 的上一层，信号不能在这儿丢掉。"""
        r = run_reproduce(
            workdir=str(tmp_path),
            env={"kind": "pip", "file": "requirements.txt",
                 "install_cmd": 'python3 -c "raise SystemExit(3)"'},
            dry_run=False, venv=False,
        )
        assert "error" in r
        assert _classify_result(r)[0] != "ok"

    def test_run_action端到端也报出来(self, tmp_path):
        """公开入口 run(action=run)：LLM / 工作流真正调用的那一层。"""
        r = run(action="run", workdir=str(tmp_path),
                env={"kind": "pip", "file": "pyproject.toml",
                     "install_cmd": 'python3 -c "raise SystemExit(3)"'},
                dry_run=False, venv=False, run_command="echo user-cmd")
        assert "error" in r, "run(action=run) 把失败信号吞了"
        assert _classify_result(r)[0] != "ok"
        assert r["executed"] == 0


class TestNoFalseAlarm:
    """反方向也得钉住：没失败时不能因为这次改动一路报 error。"""

    def test_全成功时无error且判ok(self, tmp_path):
        r = run_steps([{"cmd": "echo a", "why": ""}, {"cmd": "true", "why": ""}],
                      workdir=str(tmp_path), dry_run=False)
        assert "error" not in r
        assert r["failed"] is None
        assert _classify_result(r)[0] == "ok"

    def test_dry_run不报error(self, tmp_path):
        """dry_run 一条命令都不跑，`false` 也不该被当成失败。

        ⚠ 2026-10-04 改写：原来第二句是 `assert _classify_result(r)[0] == "ok"`。
        那一句比本用例的**角色**宽，也和角色相反：

            本文件模块 docstring 写死了这一类的职责 ——
            「4 条『不许误报』：全成功 / dry_run / 日志写失败两条既有路径」

        「不许误报」= **不许把正常的干跑说成失败**。而 `== "ok"`
        变成了「**必须报成功**」—— 那正是本项目治了好几轮的假绿灯形态
        （「跑完了」≠「跑成了」）。同文件 `:144` / `:153` 早就用
        `!= "ok"` 表达「不许漏报」那一侧，口径本该统一。

        ⇒ 改成 `!= "failed"`：**意图（不被当成失败）一字未动**，
          而且第一句 `assert "error" not in r` —— 那是本用例真正要守的
          「不报 error」—— 原样保留（本次改动加的是 `warnings`，不是 `error`）。

        ⇒ 干跑**具体**该判什么，由 `skills/tests/test_code_reproduce_dryrun_visible.py`
          钉成 `partial`（有清单+日志的产出、没执行任何命令）。
          分工是干净的：本文件管「不许过头」，那个文件管「必须到位」。
        """
        r = run_steps([{"cmd": "false", "why": ""}],
                      workdir=str(tmp_path), dry_run=True)
        assert "error" not in r
        state, msg = _classify_result(r)
        assert state != "failed", \
            "干跑被判成 failed —— 那是把用户的安全选择说成故障：%s" % msg


    def test_日志写失败仍是顶层error(self, tmp_path):
        """既有路径不能被顶掉：log_path 指向不存在的目录。"""
        r = run_steps([{"cmd": "true", "why": ""}], workdir=str(tmp_path),
                      dry_run=True, log_path="nope/deep/repro.log")
        assert "日志写入失败" in r.get("error", "")
        assert "log_path" not in r, "日志没写成就别再报一个不存在的路径"

    def test_日志写失败时failed不丢(self, tmp_path):
        r = run_steps([{"cmd": "exit 5", "why": ""}], workdir=str(tmp_path),
                      dry_run=False, log_path="nope/deep/repro.log")
        assert "日志写入失败" in r["error"]
        assert r["failed"]["returncode"] == 5

    def test_命令行失败时仍打印日志位置(self, monkeypatch, capsys):
        """main() 见到顶层 error 会提前 return —— 日志路径不能被它一起吞掉。
        否则 CLI 修复前那套「步骤失败但什么都不说」会换个地方复活。"""
        import skills.research.code_reproduce as cr
        monkeypatch.setattr(cr, "run", lambda **kw: {
            "error": "第 1 步失败：exit 3",
            "log_path": "/somewhere/repro.log",
        })
        monkeypatch.setattr("sys.argv", ["code_reproduce", "--action", "run"])

        cr.main()

        out = capsys.readouterr().out
        assert "exit 3" in out
        assert "/somewhere/repro.log" in out, \
            "CLI 报失败却不给日志位置，用户没法排障"


# ─────────────────────────── A5b commit 归属 ───────────────────────────


@git_required
class TestCommitBelongsToThisRepo:
    """commit 必须属于被复现的那个目录自己的仓库。"""

    def test_外层仓库里的非git目录不冒充(self, tmp_path):
        """A5b 核心：git 向上找 .git → 子目录会被算成外层仓库的根。"""
        _init_repo(tmp_path / "outer")
        inner = _nonempty_dir(tmp_path / "outer" / "scratch" / "repro3")
        assert _rev_parse(inner) is None, \
            "报出了**外层**仓库的 commit —— 与被复现代码无关"

    def test_仓库子目录不冒充仓库根(self, tmp_path):
        _init_repo(tmp_path / "repo")
        sub = tmp_path / "repo" / "sub"
        sub.mkdir()
        assert _rev_parse(sub) is None

    def test_真仓库仍报自己的commit(self, tmp_path):
        """守卫不能变成永远不报。"""
        head = _init_repo(tmp_path / "repo")
        assert _rev_parse(tmp_path / "repo") == head

    def test_不是git仓库时返回None(self, tmp_path):
        assert _rev_parse(_nonempty_dir(tmp_path / "plain")) is None

    def test_prepare不报外层commit(self, tmp_path):
        """走公开入口 clone_repo 的「目录非空，跳过 clone」幂等分支。"""
        _init_repo(tmp_path / "outer")
        target = _nonempty_dir(tmp_path / "outer" / "scratch")

        r = clone_repo("https://example.com/x.git", str(target))

        assert r["cloned"] is False
        assert r["commit"] is None, \
            "prepare 报出了外层仓库的 commit（%r）" % (r["commit"],)

    def test_prepare端到端不报外层commit(self, tmp_path):
        """LLM 真正调用的 run(action=prepare)。"""
        _init_repo(tmp_path / "outer")
        target = _nonempty_dir(tmp_path / "outer" / "scratch")

        r = run(action="prepare", repo_url="https://example.com/x.git",
                workdir=str(target))

        assert r["commit"] is None
        # 目录不属于所请求仓库，不能继续执行它。
        assert "error" in r and "repository" not in r

    def test_真clone仍报commit(self, tmp_path):
        """happy path 不能被守卫打死：file:// 本地克隆，不依赖网络。"""
        head = _init_repo(tmp_path / "src")
        r = clone_repo("file://" + str(tmp_path / "src"),
                       str(tmp_path / "tgt"))
        assert r["cloned"] is True
        assert r["commit"] == head

    def test_本项目工作区里的普通目录不报外层commit(self):
        """开发态实测就是这个形状：skills/ 不是仓库，但它在工作区里，
        旧实现会返回**本项目**的 HEAD。"""
        skills_dir = Path(__file__).resolve().parents[1]
        repo_root = skills_dir.parent
        if not (repo_root / ".git").exists():
            pytest.skip("不在 git 工作区里，这条只对开发态有意义")
        assert _rev_parse(skills_dir) is None, \
            "skills/ 不是仓库，却报出了外层仓库的 commit（%r）" % (
                _rev_parse(skills_dir),)
