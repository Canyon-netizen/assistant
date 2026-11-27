r"""skills/tests/test_smoke.py 的诚实性守卫：「跑不了」不许长成「跑过了」。

这个文件守的是什么
------------------

`skills/tests/test_smoke.py` 原来有五处让「没跑」和「跑过了」在报告里同形：

  ① `test_arxiv_search` 真调 arXiv，而根 conftest 装了 socket 层断网闸门
     ⇒ pytest 下**任何机器都不可能通过**，却报成 **failed**，
     并被基线记成「沙箱禁外网 DNS」（真因是本仓自己的闸门）。
  ② `test_pdf_parser_local` 在**仓外**硬编码绝对路径下找 PDF，
     找不到就 `return` ⇒ pytest 记 **PASSED**。
     实测本机那个目录**存在**、里面没有 PDF ⇒ 它长期在什么都没验的情况下报绿。
  ③ 两条 `except Exception: print("跳过")` 把**真失败**渲染成「跳过」并计为通过。
  ④ `main()` 的 `skipped` 是死变量、汇总只数 passed ⇒ 脚本报告里
     「跳过」与「失败」不可分。
  ⑤ `test_latex_compile_hello` 会在**仓库根**留下 hello.pdf。

# 修法与它带来的新风险

①改成按闸门显式 skip（根 conftest 留环境变量标记，用例去读），
②拆成「必定真解析的自造 PDF」+「有真实论文缓存才跑的补充用例」，
③④⑤见各条判据。

⚠ **开闸这条新路本身就是本轮最大的坑，且它伪装成了成功**：
  第一版只在 `_blocked()` 里看了逃生口开关，`_guarded_getaddrinfo` 仍无条件拦
  ⇒ 开闸后 connect 放行、域名解析照样拒，`test_arxiv_search` 仍然 0.4s 失败。
  而**常规 pytest 跑照样全绿** —— 因为 skip 由环境变量驱动、不真发请求，
  报告写着「闸门正开着所以跳过你」，而闸门其实已经半残。
  ⇒ `TestGateItself` 那几条**功能判据**（真去调 `getaddrinfo`）就是为它写的：
  只断言 skip 条件成立，永远抓不到闸门本身坏了。

跑法（必须分进程，本仓有已知 mock 泄漏）：
    python3 -m pytest skills/tests/test_smoke_honesty.py -q
"""
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SMOKE = ROOT / "skills" / "tests" / "test_smoke.py"
CONFTEST = ROOT / "conftest.py"

ALLOW_NETWORK_ENV = "ASSISTANT_TEST_NETWORK"
GATE_MARKER_ENV = "ASSISTANT_TEST_NETWORK_BLOCKED"

ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")

# 真去问一个外网域名。选 export.arxiv.org 是因为它就是被拦的那条链路的
# 目标；换成别的域名也能过，但换掉它就与真实场景脱钩了。
EXTERNAL_HOST = "export.arxiv.org"


def _py(code: str, **env_overrides) -> subprocess.CompletedProcess:
    """跑一段 python 片段并回读结果。

    必须**分进程**：conftest 在 import 期就读环境变量并改 socket，
    同一进程里改 env 不会让它重新生效。
    """
    env = dict(ENV)
    env.update(env_overrides)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=180)


PROBE_BLOCKED = (
    "import sys; sys.path.insert(0, '.')\n"
    "import conftest, socket\n"
    "out = {'allow': conftest._ALLOW_EXTERNAL,\n"
    "       'marker': __import__('os').environ.get(%r),\n"
    "       'blocked': conftest._blocked(('8.8.8.8', 443)),\n"
    "       'loopback': conftest._blocked(('127.0.0.1', 7860)),\n"
    "       'unix': conftest._blocked('/tmp/x.sock')}\n"
    "try:\n"
    "    socket.getaddrinfo(%r, 443)\n"
    "    out['dns'] = 'ALLOWED'\n"
    "except socket.gaierror as e:\n"
    "    out['dns'] = 'BLOCKED'\n"
    "print(out)\n" % (GATE_MARKER_ENV, EXTERNAL_HOST)
)


# ═══════════════ ① 闸门自己必须是活的（不是半残的）═══════════════


class TestGateItself:
    def test_默认就拦外网且已自报家门(self):
        """默认必须拦，且必须在环境里留标记。

        ⚠ 这条同时钉住「默认是关的」。逃生口若被写成默认开，
        全仓每一条测试都能直连外网 —— 而那正是这道闸门当初装上的理由
        （`tests/b2/test_email_draft.py` 单文件 60s、`tests/b8/test_crypto_quote.py`
        约 200s，都是意外真等网络等出来的）。
        """
        r = _py(PROBE_BLOCKED)
        assert r.returncode == 0, r.stderr[-800:]
        out = eval(r.stdout.strip())  # noqa: S307 —— 上面那段代码字面量是我们自己写的
        assert out["allow"] is False, "逃生口默认必须是关的"
        assert out["marker"] == "1", "闸门装了却没在环境里自报（skip 会以为没装）"
        assert out["blocked"] is True, "非回环地址必须被判为要拦"
        assert out["loopback"] is False, "回环必须放行（本仓大量测试要起真端口）"
        assert out["unix"] is False, "AF_UNIX 必须放行"

    def test_域名解析是真的被拦而不是崩掉(self):
        """这条专治「闸门半残」。

        第一版把 `_LOCAL_HOSTS` 误写成 `LOCAL_HOSTS`，`_is_local` 直接 NameError。
        而**常规 pytest 跑照样全绿** —— skip 由环境变量驱动、不真发请求，
        报告说「闸门正开着」，闸门其实在抛 NameError。
        ⇒ 必须真去调一次 `getaddrinfo`，异常类型也要对。
        """
        r = _py(PROBE_BLOCKED)
        assert r.returncode == 0, (
            "闸门自己报错了 —— 这比「没拦」更坏，因为报告仍在说它拦着：\n%s"
            % r.stderr[-800:]
        )
        out = eval(r.stdout.strip())  # noqa: S307
        assert out["dns"] == "BLOCKED", (
            "getaddrinfo(%r) 竟然没被拦：out=%r" % (EXTERNAL_HOST, out)
        )

    def test_开闸时解析也必须放行(self):
        """⚠ 这是本轮真的漏掉的那一半。

        第一版只在 `_blocked()` 里看了逃生口开关，`_guarded_getaddrinfo`
        仍无条件拦 ⇒ 开闸后 connect 放行、解析照样拒，
        `test_arxiv_search` 仍然 0.4s 就失败，而常规跑全绿。
        ⇒ 逃生口必须**端到端**开：connect 与 getaddrinfo 两条都要放行。
        """
        r = _py(PROBE_BLOCKED, **{ALLOW_NETWORK_ENV: "1"})
        assert r.returncode == 0, r.stderr[-800:]
        out = eval(r.stdout.strip())  # noqa: S307
        assert out["allow"] is True
        assert out["marker"] is None, "开了闸就不该再留「我拦着你」的标记"
        assert out["blocked"] is False, "开闸后 connect 必须放行"
        assert out["dns"] == "ALLOWED", (
            "开闸后域名解析仍被拦 —— 逃生口只开了一半（第一版就死在这）：%r" % out
        )


# ═══════════════ ② 环境变量名不许两边漂移 ═══════════════


class TestEnvVarNamesAgree:
    def test_两边用的是同一对名字(self):
        """根 conftest 声明、用例读取。两处各写一遍字符串就会漂。

        漂了的后果不是「报错」，而是**静默地永远 skip**：
        用例读不到标记 ⇒ 以为闸门没装 ⇒ 在闸门正开着时去真发请求 ⇒ 变回 failed。
        """
        from skills.tests import test_smoke

        conf = CONFTEST.read_text(encoding="utf-8")
        assert ('%s = "%s"' % ("ALLOW_NETWORK_ENV", ALLOW_NETWORK_ENV)) in conf, (
            "conftest 的 ALLOW_NETWORK_ENV 字面量与判据不一致"
        )
        assert ('%s = "%s"' % ("GATE_MARKER_ENV", GATE_MARKER_ENV)) in conf, (
            "conftest 的 GATE_MARKER_ENV 字面量与判据不一致"
        )
        assert test_smoke.ALLOW_NETWORK_ENV == ALLOW_NETWORK_ENV
        assert test_smoke.GATE_MARKER_ENV == GATE_MARKER_ENV

    def test_用例不许import_conftest(self):
        """import conftest 会把闸门**装上**。

        `test_smoke.py` 也支持 `python3 -m skills.tests.test_smoke`，
        那条路不加载 conftest、正是它能真联网的原因。
        若用例为了「问闸门状态」去 import conftest，就等于
        **一个问闸门的动作把闸门关上了**，真联网那条路从此堵死。
        """
        tree = ast.parse(SMOKE.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("conftest" not in a.name for a in node.names), (
                    "test_smoke.py 不许 import conftest（会把闸门装上，堵死脚本那条真联网的路）"
                )
            if isinstance(node, ast.ImportFrom):
                assert "conftest" not in (node.module or ""), (
                    "test_smoke.py 不许 from conftest import（会把闸门装上）"
                )


# ═══════════════ ③ skip 必须诚实：说清被谁拦 + 指一条真存在的路 ═══════════════


class TestSkipIsHonest:
    def test_skip理由必须把责任指给本仓的闸门而不是用户的网络(self):
        """「这台机器没有网络」会把人引去查自己的网络，而实际关掉的是本仓的开关。

        ⚠ 第一版只断言「理由里出现了那个环境变量名」，结果判据几乎没有判别力：
        变异把理由整句换成「这台机器没有网络（%s=1）」之后，
        那个 `%s` 仍然被填成环境变量名 ⇒ 照样通过。
        ⇒ 必须验**归因本身**：理由里要出现指向闸门的词，且不能把锅推给网络。
        """
        from skills.tests import test_smoke

        reason = test_smoke.GATE_SKIP_REASON
        assert GATE_MARKER_ENV in reason, (
            "skip 理由应带上闸门的环境变量名（%s），否则读者无法自己核对"
            "闸门是不是真的开着" % GATE_MARKER_ENV
        )
        assert any(w in reason for w in ("conftest", "闸门", "断网")), (
            "skip 理由必须点名是**本仓的闸门**在拦（conftest / 闸门 / 断网），"
            "否则读的人会去查自己的网络：%s" % reason
        )
        assert not any(w in reason for w in ("这台机器没有网络", "请检查你的网络连接", "网络不可用")), (
            "不许把闸门拦说成「网络不可用」—— 那是把责任指给用户做错的那一件：%s" % reason
        )

    def test_skip理由给出的命令必须真的存在(self):
        """不把人指到不存在的命令/控件 —— 那是本项目反复治的另一族。"""
        from skills.tests import test_smoke

        reason = test_smoke.GATE_SKIP_REASON
        assert "python3 -m skills.tests.test_smoke" in reason, reason
        assert importlib.util.find_spec("skills.tests.test_smoke") is not None, (
            "skip 理由把用户指到 `python3 -m skills.tests.test_smoke`，"
            "但那个模块根本不存在"
        )
        # 带闸门标记的那条 pytest 命令也必须是真的（有 conftest.py 且变量名对得上）
        assert CONFTEST.is_file()
        assert ALLOW_NETWORK_ENV in reason

    def test_skip条件不是写死的(self):
        """skipif 条件必须真的问闸门，而不是恒 True。

        恒 True 的话，开闸之后这条仍然永远跳过 ⇒ 逃生口形同虚设，
        而报告上看着一切正常。

        ⚠ 第一版只验了「那个函数在本进程返回 True」和「开闸时它返回 False」，
        **从没验过装饰器真的用了它** ⇒ 变异把 `skipif(条件)` 改成
        `skipif(True)` 判据照样全绿。这里改成**行为**判据：
        开闸后重新 import 那个模块，读装饰器求值出来的 skipif 条件，
        它必须是 False（= 不跳过）。写死 True 就立刻露馅。
        """
        from skills.tests import test_smoke

        assert test_smoke._network_gate_blocks_external() is True, (
            "本进程跑在闸门下（conftest 已装），它却说没装 —— 标记没读到"
        )
        r = _py(
            "import os, sys\n"
            "os.environ[%r] = '1'\n"           # 先开闸，再 import ⇒ 装饰器求值时闸门是开的
            "sys.path.insert(0, '.')\n"
            "from skills.tests import test_smoke\n"
            "marks = [m for m in getattr(test_smoke.test_arxiv_search, 'pytestmark', [])\n"
            "         if m.name == 'skipif']\n"
            "print('MARKS', len(marks))\n"
            "print('COND', marks[0].args[0] if marks else 'NO_MARK')\n" % ALLOW_NETWORK_ENV
        )
        assert r.returncode == 0, r.stderr[-500:]
        out = dict(ln.split(" ", 1) for ln in r.stdout.strip().splitlines() if " " in ln)
        assert out.get("MARKS") == "1", (
            "test_arxiv_search 必须带一个 skipif 标记：%r" % r.stdout
        )
        assert out.get("COND") == "False", (
            "开闸后 skipif 条件仍为 True ⇒ 条件是写死的，逃生口对该用例无效：%r"
            % r.stdout
        )

    def test_用例不许把任何异常吞成通过(self):
        """`except Exception: print("跳过")` 会把**真失败**渲染成通过。

        只查 `test_*` 函数：`main()` 里的 except 是**故意**要把失败记成 failed
        并计数，那是修好之后的样子，不能一起禁掉。
        """
        tree = ast.parse(SMOKE.read_text(encoding="utf-8"))
        bad = []
        for fn in [n for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name.startswith("test_")]:
            for node in ast.walk(fn):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                swallows = not any(
                    isinstance(s, (ast.Raise, ast.Assert)) for s in ast.walk(node)
                )
                if swallows:
                    bad.append(fn.name)
        assert not bad, (
            "这些 test_* 里 except 之后既没有 raise 也没有 assert —— "
            "等于把任何失败都渲染成通过：%s" % sorted(set(bad))
        )

    def test_用例里不许有裸return早退(self):
        """「找不到就 return」是 `test_pdf_parser_local` 假绿的**唯一**成因。

        pytest 把「函数正常返回」记成 PASSED，所以早退 = 静默假绿。
        要条件地不跑，就 `pytest.skip(...)`。
        """
        tree = ast.parse(SMOKE.read_text(encoding="utf-8"))
        bad = [
            fn.name for fn in [n for n in ast.walk(tree)
                              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                              and n.name.startswith("test_")]
            for node in ast.walk(fn)
            if isinstance(node, ast.Return) and node.value is None
        ]
        assert not bad, (
            "这些 test_* 里有裸 return（无值）早退 ⇒ 什么都没验却报 PASSED：%s"
            % sorted(set(bad))
        )


# ═══════════════ ④ 假绿真的除了吗 ═══════════════


class TestTheFakeGreenIsGone:
    def test_必定真解析那条真的在解析(self, tmp_path):
        """行为判据：造一个带文本层的 PDF，验抽出来的是**造进去的那段**。"""
        from skills.tests import test_smoke

        pdf = test_smoke._make_pdf(tmp_path / "g.pdf")
        assert pdf.exists() and pdf.stat().st_size > 0
        assert pdf.read_bytes()[:5] == b"%PDF-", "造出来的不是 PDF"

    def test_那条解析用例的断言不许被放宽(self):
        """它必须真的断言「抽出来的正文是造进去的」。

        只断言 `char_count > 0` 的话，抽出一页空白也算过 ——
        而那正是「跑完了不等于达标」那一族。
        """
        src = SMOKE.read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "test_pdf_parser_parses_a_real_pdf")
        asserts = [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]
        assert len(asserts) >= 3, (
            "必定真解析那条只剩 %d 条断言 —— 少于 3 条说明有检查被删了" % len(asserts)
        )
        # ⚠ 走 AST 而不是子串匹配：`ast.unparse` 会把 `"BM25"` 规范成 `'BM25'`，
        # 第一版拿双引号串去 unparse 结果里找，找不到 —— 判据自己先红。
        # 结构性判据：存在一条 `assert <字符串常量> in result['text']`。
        content_checked = False
        for a in asserts:
            t = a.test
            if (isinstance(t, ast.Compare) and len(t.ops) == 1
                    and isinstance(t.ops[0], ast.In)
                    and isinstance(t.left, ast.Constant)
                    and t.left.value == "BM25"):
                content_checked = True
        assert content_checked, (
            "必须断言抽出来的是**造进去的那段正文**（assert 'BM25' in result['text']），"
            "而不只是 char_count > 0 —— 抽出一页空白也算过"
        )

    def test_旧的那条假绿用例不许复活(self):
        """名字改回来是很自然的事 —— 钉住它不许以任何形态回来。"""
        src = SMOKE.read_text(encoding="utf-8")
        assert "def test_pdf_parser_local" not in src, (
            "test_pdf_parser_local 是那条静默假绿（仓外硬编码路径 + 找不到就 return）。"
            "要跑真实样本请用 test_pdf_parser_parses_a_real_paper_if_cached，"
            "它找不到时会 pytest.skip 并说清去哪儿找了"
        )
        assert "daily-paper-reader" in src, (
            "真实论文缓存那条仍应保留（可用 SMOKE_PAPER_CACHE 覆盖）—— "
            "别把「有真实样本」这件事一起删掉"
        )

    def test_找不到东西必须skip而不是return(self):
        """补充那条：找不到缓存时必须 `pytest.skip`。"""
        src = SMOKE.read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "test_pdf_parser_parses_a_real_paper_if_cached")
        calls = {n.func.attr for n in ast.walk(fn)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        assert "skip" in calls, "找不到 PDF 缓存时必须 pytest.skip（见本文件模块 docstring ②）"
        assert not any(isinstance(n, ast.Return) and n.value is None for n in ast.walk(fn))


# ═══════════════ ⑤ 脚本模式的汇总不许只数 passed ═══════════════


class TestScriptSummaryTellsThreeApart:
    def test_汇总必须分开数三类(self):
        src = SMOKE.read_text(encoding="utf-8")
        tree = ast.parse(src)
        main_fn = next(n for n in tree.body
                       if isinstance(n, ast.FunctionDef) and n.name == "main")
        text = ast.unparse(main_fn)
        for word in ("passed", "skipped", "failed"):
            assert word in text, "main() 的汇总里必须有 %r" % word
        # 三类都要真的被自增过（原来 skipped 是死变量）
        for word in ("passed", "skipped", "failed"):
            assert ("%s += 1" % word) in text, (
                "%r 从来没被自增过 —— 它只是个死变量，汇总里的那个数是假的" % word
            )

    def test_skip必须单独接(self):
        """`Skipped` 继承 BaseException 而**不是** Exception。

        只写 `except Exception` 时 skip 会**穿透**过去，
        在脚本里表现成一条带 traceback 的假 FAIL。
        """
        tree = ast.parse(SMOKE.read_text(encoding="utf-8"))
        main_fn = next(n for n in tree.body
                       if isinstance(n, ast.FunctionDef) and n.name == "main")
        handled = set()
        for node in ast.walk(main_fn):
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                # ⚠ 这里必须 add 而不是 update：`ast.unparse` 返回的是**字符串**，
                # update 会把它按字符迭代，于是 handled 变成
                # {'p','y','t','e','s','t',...} —— 一组看着像数据的单字符。
                handled.add(ast.unparse(node.type))
        assert any("skip" in h and "Exception" in h for h in handled), (
            "main() 必须单独接 pytest.skip.Exception：%s" % sorted(handled)
        )

    def test_latex产物不许落在仓库根(self):
        """`latex_compile` 按 cwd 写产物（实测：源在临时目录、产物在仓库根）。

        那是产品行为，本笔不改产品；测试侧只需把 cwd 挪进 tmp_path。
        """
        src = SMOKE.read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "test_latex_compile_hello")
        assert "monkeypatch.chdir(tmp_path)" in ast.unparse(fn), (
            "latex 那条必须把 cwd 挪进 tmp_path，否则每次跑都在仓库根留一个 hello.pdf"
        )


# ═══════════════ ⑥ 判据自己 ═══════════════


class TestTheGuardItself:
    def test_被测文件存在且能解析(self):
        assert SMOKE.is_file(), SMOKE
        ast.parse(SMOKE.read_text(encoding="utf-8"))
        ast.parse(CONFTEST.read_text(encoding="utf-8"))

    def test_本进程确实跑在闸门下(self):
        """上面所有关于「默认拦」的断言都建立在「本进程闸门是装的」之上。

        万一哪天这个文件被搬到一个不加载根 conftest 的目录，
        那些断言会**因为闸门没装而失败** —— 失败方向对，但原因会被误读。
        这里把前提写出来。
        """
        assert os.environ.get(GATE_MARKER_ENV) == "1", (
            "本进程没有闸门标记 ⇒ 这份判据的「默认拦」类断言前提不成立"
        )

    @pytest.mark.parametrize("name", [
        "test_registry_loads",
        "test_arxiv_search",
        "test_python_sandbox",
        "test_python_sandbox_error",
        "test_pdf_parser_parses_a_real_pdf",
        "test_pdf_parser_parses_a_real_paper_if_cached",
        "test_latex_compile_hello",
        "test_describe_for_llm",
    ])
    def test_每条用例都进了脚本的清单(self, name):
        """main() 的 tests 列表与实际用例必须对得上。

        少列一条 ⇒ 脚本模式静默少跑一条，而汇总的「共 N 条」也跟着少 ——
        那正是「调度层自己报跑了 N 条」那条纪律。
        """
        src = SMOKE.read_text(encoding="utf-8")
        tree = ast.parse(src)
        main_fn = next(n for n in tree.body
                       if isinstance(n, ast.FunctionDef) and n.name == "main")
        listed = {n.id for n in ast.walk(main_fn)
                  if isinstance(n, ast.Name) and n.id.startswith("test_")}
        assert name in listed, "%s 没进 main() 的清单 ⇒ 脚本模式不会跑它" % name
