"""参数守卫只查了「是不是假值」，没查「类型对不对」和「是不是空路径」。

三个真缺陷，2026-10-03 `repro_bench` 真跑（MiniMax-M3）暴露，
本文件用**复现出来的同一批 traceback** 钉住根因：

    ① skills/research/benchmark_runner.py  load_config("")
       IsADirectoryError: [Errno 21] Is a directory: '.'
    ② skills/research/experiment_viz.py     load_rows("")
       IsADirectoryError: [Errno 21] Is a directory: '.'
    ③ skills/research/code_reproduce.py:353 run_reproduce(env="«未解析:...»")
       AttributeError: 'str' object has no attribute 'get'

为什么这三个是同一族
------------------
守卫写的是 `if not p.exists()` / `env or detect_env(...)`，
两者都只在**假值**上拦：空字符串被 `Path("")` 变成 `Path(".")`，
而当前目录**确实存在** ⇒ 守卫直接被绕过；
未解析标记是非空字符串，`or` 右边根本不执行 ⇒ 「没传」和
「传了个不是 dict 的东西」被混成同一件事。

产品上更糟的是这三处都出现在 `repro_bench` 模板的参数上，
而模板注释明明写着「为空则跳过 benchmark 步」「有文件才画得出图」——
**注释承诺了跳过，代码给的是费解的 IsADirectoryError**。
用户看到 `Is a directory: '.'` 完全无从判断是自己没填还是程序坏了。

判据形态
--------
① ② 打在**公开入口**抛出的异常类型与文案上：
  「没传路径」和「传了不存在的路径」是两件事，用户动作也不同
  （前者去填参数，后者去查文件）——文案必须能分开。
③ 打在 `run_reproduce()` 的**返回值**上：不能崩，且必须**如实说**
  传进来的 env 被丢弃了。静默重新探测 = 静默丢弃用户参数，
  那是本项目在治的另一个方向。
负控
----
最后两条是**不许把好代码判成坏的**方向：合法 dict 仍被采用、
正常存在的文件仍能读。判据过宽和恒红是镜像错误。
"""
import pytest

from skills.research.benchmark_runner import load_config, run as bench_run
from skills.research.code_reproduce import detect_env, run_reproduce
from skills.research.experiment_viz import load_rows

# 引擎的未解析标记，原样照抄（workflows/engine.py: UNRESOLVED_MARK）
UNRESOLVED_MARK = "«未解析:steps.prepare.result.env»"


class Test空路径不再变成当前目录:
    """Path('') = Path('.')，而 '.' exists() 为真 ⇒ 绕过存在性守卫。"""

    def test_load_config空路径报未提供而非不存在(self):
        with pytest.raises(ValueError) as ei:
            load_config("")
        msg = str(ei.value)
        assert "未提供" in msg, "空路径要说「未提供」，不该说「不存在」：%r" % msg
        # 「没传」和「传了但文件不存在」是两种用户动作
        assert "不存在" not in msg, msg

    def test_load_rows空路径报未提供而非不存在(self):
        with pytest.raises(ValueError) as ei:
            load_rows("")
        msg = str(ei.value)
        assert "未提供" in msg, msg
        assert "不存在" not in msg, msg

    def test_load_config路径不存在仍报FileNotFoundError(self, tmp_path):
        """负控：真实缺失路径**不许**被当成空路径，两者语义不同。"""
        with pytest.raises(FileNotFoundError):
            load_config(str(tmp_path / "nope.yaml"))

    def test_load_rows路径不存在仍报FileNotFoundError(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_rows(str(tmp_path / "nope.csv"))

    def test_正常文件仍能读(self, tmp_path):
        """负控：守卫不许把好路径也拒了。"""
        cfg = tmp_path / "cfg.yaml"
        cfg.write_text("name: ok\n", encoding="utf-8")
        assert load_config(str(cfg))["name"] == "ok"

        csv = tmp_path / "d.csv"
        csv.write_text("a,b\n1,2\n", encoding="utf-8")
        assert load_rows(str(csv)) == [{"a": "1", "b": "2"}]


class Test未解析标记流进env不再崩:
    """`env or detect_env(...)` 把标记字符串当成了「传了 env」。"""

    def test_不抛AttributeError(self, tmp_path):
        # workdir 给一个真实存在但不是项目的目录 ⇒ 探测得到 unknown
        # （诚实分支），而不是抛错
        r = run_reproduce(workdir=str(tmp_path), env=UNRESOLVED_MARK)
        assert isinstance(r, dict), r

    def test_env字段是探测结果不是标记字符串(self, tmp_path):
        r = run_reproduce(workdir=str(tmp_path), env=UNRESOLVED_MARK)
        assert isinstance(r.get("env"), dict), \
            "env 必须是被丢弃后重新探测的 dict，实际是 %r" % (r.get("env"),)

    def test_如实说明传进来的env被丢弃(self, tmp_path):
        """静默丢弃用户参数 = 另一种不诚实；必须让人知道。"""
        r = run_reproduce(workdir=str(tmp_path), env=UNRESOLVED_MARK)
        # 引擎的 _ERROR_KEYS 把 warning 当错误信号 ⇒ 这条 warning
        # 会让步骤判 partial（跑成了但有降级），而不再是 AttributeError 的 failed
        warns = [r.get(k) for k in ("warning", "warnings")
                 if str(r.get(k) or "").strip()]
        assert warns, "丢了 env 却没有一句说明，返回值=%r" % (r,)
        assert "env" in " ".join(str(w) for w in warns), warns

    def test_合法dict仍被采用不被丢弃(self, tmp_path):
        """负控：类型守卫不许把正常路径也拒了。"""
        (tmp_path / "requirements.txt").write_text("numpy\n", encoding="utf-8")
        real = detect_env(tmp_path)
        assert real.get("kind") != "unknown"

        r = run_reproduce(workdir=str(tmp_path), env=real, dry_run=True)
        assert r.get("env") == real, "合法 env 必须原样采用"
        warns = [r.get(k) for k in ("warning", "warnings")
                 if str(r.get(k) or "").strip()]
        # ⚠ 2026-10-04 收窄：原来写的是 `assert not warns`（任何警告都不许有）。
        #   那是**比本守卫意图宽**的断言 —— 它的意图是「**env 相关的**警告
        #   不该出现」，而 `dry_run=True` 时 `run_steps` 会另加一条
        #   「本次为干跑：只生成了 N 条命令清单，未执行任何命令」
        #   （`skills/research/code_reproduce.py`，与 benchmark_runner 那笔同构）。
        #   那条与 env 无关，却把它判红了。
        #
        # ⇒ 收窄成「没有一条警告提到 env」，**与同类的正向判据
        #   `test_如实说明传进来的env被丢弃`（`assert "env" in ...`）对称**。
        #   这不是把守卫改弱：原意（合法 env 不该被说成「被丢弃」）一字未动。
        assert "env" not in " ".join(str(w) for w in warns), \
            "合法 env 却产生了提到 env 的警告：%r" % (warns,)

    def test_可探测目录丢弃env仍给warning(self, tmp_path):
        """⚠ 覆盖缺口（变异 M4 抓出来的）：上面所有用例的 workdir 都是
        空临时目录 ⇒ `detect_env` 返 `kind="unknown"` ⇒ 走的是**早退分支**。

        而 `run_reproduce` 有**两条** return：unknown 早退的那条，
        和探测成功后真正跑步骤的那条。两条的 warning 是两份独立代码，
        早退那条被守住不代表成功那条被守住。
        而成功那条恰恰是「真的在干活」的那条 —— 用户更容易在那里误以为
        env 被采用了。
        """
        (tmp_path / "requirements.txt").write_text("numpy\n", encoding="utf-8")
        assert detect_env(tmp_path).get("kind") != "unknown", "前置条件：探测得出来"

        r = run_reproduce(workdir=str(tmp_path), env=UNRESOLVED_MARK, dry_run=True)
        # 走到了成功分支（有步骤清单），不是早退
        assert r.get("steps"), "本用例必须覆盖成功分支，实际返回=%r" % (
            sorted(r.keys()),)
        warns = [r.get(k) for k in ("warning", "warnings")
                 if str(r.get(k) or "").strip()]
        assert warns, "成功分支丢了 env 却没有一句说明，返回值=%r" % (r,)

    def test_未传env走原路径不产生warning(self, tmp_path):
        """负控：`env or detect_env()` 原本的行为不许被改。"""
        (tmp_path / "requirements.txt").write_text("numpy\n", encoding="utf-8")
        r = run_reproduce(workdir=str(tmp_path))
        warns = [r.get(k) for k in ("warning", "warnings")
                 if str(r.get(k) or "").strip()]
        # ⚠ 2026-10-04 同上收窄：`assert not warns`（任何警告都不许有）
        #   比意图宽 —— 没传 env 时 `dry_run` 默认 True，
        #   `run_steps` 会报「本次为干跑」，那条与 env 无关。
        #   意图是「**env 相关的**警告不许出现」。
        assert "env" not in " ".join(str(w) for w in warns), warns



class Test引擎不再把这种失败判成ok:
    """判据要打在引擎判定上 —— 私有函数改名/被绕过时仍抓得住回退。"""

    def test_丢弃env的步骤判partial而不是ok(self, tmp_path):
        from workflows.engine import _classify_result
        r = run_reproduce(workdir=str(tmp_path), env=UNRESOLVED_MARK)
        state, _msg = _classify_result(r)
        assert state != "ok", "丢了 env 却判 ok：%r" % (r,)


class Testbench_run空配置不再IsADirectoryError:
    """`repro_bench` 的 bench 步默认 bench_config='' ⇒ 必踩这条。

    ⚠ 这一条曾经是**恒绿**的：它只断言 `r["errors"]` 非空，
    而 `run()` 的 except 是宽泛的 `except Exception`
    （benchmark_runner.py:307-309，注释写明「读不出来也要返回
    可读错误，不能抛穿」）⇒ 哪怕 load_config 抛的是
    `IsADirectoryError`，也照样被兜成一条 errors，断言照样通过。
    判据名承诺了「不抛 IsADirectoryError」而实际没断这件事 ——
    判据名撒谎比没有判据更坏，因为它让人以为守住了。
    ⇒ 现在直接断 errors 文案里**不出现**那个错。
    """

    def test_run空配置路径返回错误而不是抛IsADirectoryError(self, tmp_path):
        r = bench_run(config="", validate_only=True, execute=False,
                      results_dir=str(tmp_path))
        assert isinstance(r, dict), r
        assert r.get("errors"), "空配置路径必须变成一条可读的错误：%r" % (r,)
        blob = " ".join(str(e) for e in r["errors"])
        assert "IsADirectoryError" not in blob, \
            "errors 里仍是费解的 IsADirectoryError，判据名在撒谎：%r" % (r["errors"],)
        assert "未提供" in blob, "错误文案要说清「未提供」：%r" % (r["errors"],)
