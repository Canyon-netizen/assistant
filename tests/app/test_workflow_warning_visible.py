"""工作流警告算出来了但界面上一个字都不显示。

## 现场（2026-10-02，注入假 llm/hub 跑 citation_audit 模板）

    status = partial
      truth       skipped  S2 rate-limited (429)
      network     skipped  citation_network 没能取到任何论文节点：429
      rule_check  skipped  文本里含未解析的模板变量：steps.truth.result.abstract…
      report      ok            ← 界面上显示 [OK]
      notify      skipped  没有可用的通知平台

而 `report` 实际喂给 LLM 的 prompt 是这样的（三路证据全是占位符）：

    【S2 元数据】        «未解析:steps.truth.result»
    【本地规则检查】     «未解析:steps.rule_check.result»
    【引用网络】        «未解析:steps.network.result»

**三个证据源全挂了，它报的却是 `ok`。** 这正是 agency-orchestrator
那套 eval gate 要防的幻觉形态：一份建立在零证据上的报告。

## 两处失灵，缺一不可

1. **`StepRun.warning` 确实被填了** —— `engine.py:1016` 记下
   「模板变量未解析（上游步骤可能失败或被跳过）：…」，run 因此是 `partial`。
   引擎自己的注释写着「用例里不记的话，**界面**和模型都会以为这一步正常
   跑完了」—— 界面确实就是这么以为的。
2. **后端已经把 `warning` 序列化出去了**（`engine.py:98`
   `"warning": s.warning or None`），但 `app/frontend/js/workflow-client.js`
   里 `warning` 出现 **0 次** —— 只渲染 `s.error`。

所以这是「算出来了、写下去了、没人读」的一族：用户看到绿色的一步，
看不到它缺证据。同一族本会话已修过 `max_per_paper`（零调用方）、
`dropped_refs`（只活在没人消费的 JSON 里）。

## 对照：skill 侧是有守卫的

`skills/research/citation_check.py:93` 显式检测 `«未解析:` 并返回
`_not_checked(...)` —— 那一侧**会**拒绝跑。引擎的 prompt 步骤没有
同样的检查，所以 `rule_check` 拒绝、`report` 不拒绝。

## 这道题钉的是「看得见」，不是「判得对」

`report` 到底该不该在证据全缺时跑，是个**产品判断**（模板作者写了
「就算前两个都挂了，最后的核查报告仍会跑，只是证据变薄」）。
本轮**不做那个决定**——只保证：无论跑不跑，用户都必须看得见
「这一步的输入里有没解析出来的变量」。看不见才是缺陷。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ⚖⚠ 2026-10-21（第十八轮）：node 的位置**只有一个测量点** —— `tests/nodeenv.py`。
# ⚖⚠⚠ 本文件原来**硬写** `["node", "-e", …]` ⇒ ⇒ 在 node 不在默认 PATH 上的机器上
#     （本机就是这样：node 装在 `~/.local/node/bin/node`，不在 PATH）
#     ⇒ ⇒ 整组「界面上看不见警告」的前端判据**硬报错**：
#         FileNotFoundError: [Errno 2] No such file or directory: 'node'
#     ⇒ ⇒ 实测：node 上 PATH ⇒ **15 passed**；node 不在 PATH ⇒ **8 failed**
#     ⇒ ⇒ 这 8 条红**不是产品缺陷**，是「找 node 的规则散在各处」漏网。
from tests.nodeenv import find_node  # noqa: E402

JS = ROOT / "app/frontend/js/workflow-client.js"
PY = ROOT / "workflows/engine.py"
TPL = ROOT / "workflows/templates/citation_audit.yaml"


def _js():
    return JS.read_text(encoding="utf-8")


def _strip_js(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = []
    for line in text.splitlines():
        if "//" in line:
            in_s = in_d = False
            cut = None
            for i, ch in enumerate(line):
                if ch == "'" and not in_d:
                    in_s = not in_s
                elif ch == '"' and not in_s:
                    in_d = not in_d
                elif ch == "/" and not in_s and not in_d and line[i:i + 2] == "//":
                    cut = i
                    break
            if cut is not None:
                line = line[:cut]
        out.append(line)
    return "\n".join(out)


# ── 真执行收尾纯函数 ────────────────────────────────────────
#
# 2026-10-03：收尾逻辑被抽成导出的纯函数 `runSummaryText`
# （`workflow_status.test.mjs` 那侧已改用 node:vm 真执行）。
# 本文件原先用**源码正则**去匹配内联的那段三元链 ——
# 逻辑一搬家，正则就失配，四条用例一起红。
#
# ⇒ 这一层改为**真跑**（node 子进程 + 最小 shim），从「字面长这样」
# 升级成「行为是这样」。
#
# ⚠ 2026-10-03：步骤行渲染**也已抽出纯函数** `stepLineBlock` 并导出，
#   原来那两条源码正则全部改成真执行。正则守不住的具体形态：
#   把 `warned` 从 `cls` 三元里删掉、但把 `const warned = !!s.warning;`
#   留在原地 —— 邻近匹配照样绿，真执行判红。**邻近 ≠ 连线。**
#   （那个切片器自己还踩过两次坑：结束锚点从文件头找导致 `slice(start > end)`
#     返回空串；锚点太近把正要测的内容切掉了。）
_SHIM_BOILERPLATE = r"""
const vm = require('vm'), fs = require('fs');
const SRC = fs.readFileSync(process.argv[1], 'utf8');
const noop = () => {};
const el = () => ({
  style: {}, dataset: {},
  classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
  children: [], innerHTML: '', textContent: '', value: '', hidden: false,
  appendChild: noop, removeChild: noop, addEventListener: noop,
  removeEventListener: noop, setAttribute: noop, getAttribute: () => null,
  remove: noop, closest: () => null, querySelector: () => null,
  querySelectorAll: () => [], focus: noop, scrollIntoView: noop,
});
const document = { getElementById: el, querySelector: () => null,
  querySelectorAll: () => [], createElement: el, body: el(),
  addEventListener: noop, readyState: 'complete' };
const win = { document, fetch: noop, setTimeout: noop, clearTimeout: noop,
  console, location: { protocol: 'http:' } };
win.window = win;
vm.runInContext(SRC, vm.createContext(win), { filename: 'workflow-client.js' });
"""

# 只调收尾纯函数
_NODE_SHIM = _SHIM_BOILERPLATE + r"""
process.stdout.write(JSON.stringify(
  win.WorkflowClient.runSummaryText(
    JSON.parse(process.argv[2]), JSON.parse(process.argv[3]))));
"""

# 只调步骤行纯函数（2026-10-03 新增）
_NODE_SHIM_STEP = _SHIM_BOILERPLATE + r"""
process.stdout.write(JSON.stringify(
  win.WorkflowClient.stepLineBlock(JSON.parse(process.argv[2]))));
"""


def _node():
    """找到 node。**找不到就当场报错**（⛔ 不许静默 skip ⇒「没跑」长得像「跑过了」）。"""
    exe = find_node()
    if exe is None:
        pytest.fail(
            "找不到 node ⇒ 这一组前端判据**根本没跑** ⇒ 这一层**没有证据**。\n"
            "⚠ 本机 node 装在 ~/.local/node/bin/node（不在默认 PATH 上）；"
            "要么把它加进 PATH，要么装一个。\n"
            "⚖ 定位规则只有一份：tests/nodeenv.py::find_node")
    return exe


def _summary_text(steps, status="partial", elapsed=1234):
    """**真跑** workflow-client.js 的收尾纯函数，返回真实结果 dict。"""
    p = subprocess.run(
        [_node(), "-e", _NODE_SHIM, str(JS),
         json.dumps(steps), json.dumps({"status": status, "elapsed_ms": elapsed})],
        capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise AssertionError("node 执行 workflow-client.js 失败：\n%s" % p.stderr[-600:])
    return json.loads(p.stdout)


def _step_line(step):
    """**真跑** workflow-client.js 的步骤行纯函数，返回 `{text, cls, …}`。"""
    p = subprocess.run(
        [_node(), "-e", _NODE_SHIM_STEP, str(JS), json.dumps(step)],
        capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise AssertionError("node 执行 stepLineBlock 失败：\n%s" % p.stderr[-600:])
    return json.loads(p.stdout)


class TestEngineRecordsTheWarning:
    def test_序列化带上warning(self):
        """直接验证序列化行为；凭证打码可以包裹字段，不能只认旧源码字面量。"""
        from workflows.engine import WorkflowRun, StepRun
        run = WorkflowRun(name="warning", params={}, steps=[StepRun(id="report", warning="证据未解析")])
        assert run.summary()["steps"][0]["warning"] == "证据未解析"
        run.steps[0].warning = ""
        assert run.summary()["steps"][0]["warning"] is None

    def test_未解析变量会被记成warning(self):
        py = PY.read_text(encoding="utf-8")
        assert "模板变量未解析" in py, "未解析变量的警告文案不见了"

    def test_警告用追加而不是覆盖(self):
        """同时有「未解析」和「被截断」时两条都得看得见。"""
        py = PY.read_text(encoding="utf-8")
        assert "def _append_warning" in py
        assert 'sr.warning = ("%s；%s"' in py, "_append_warning 变成覆盖了"


class TestFrontendShowsTheWarning:
    def test_warnCount真的被算出来(self):
        """⚠ 少这一条，收尾那句「N 步有警告」会永远是 0。

        上一轮 M4（把 `if (warned) warnCount++;` 删掉）就是从这里漏过去的：
        我改写了另外两个测试，**顺带弄丢了抓住它的那条**。改测试时把覆盖
        面数一遍，是这一步最容易犯的错。

        ⚠ 2026-10-03：收尾逻辑被抽成纯函数后，「循环里累加」这个
        **实现细节**没有了（改成在纯函数里 filter 计数）。
        性质没变 ——「带 warning 的步骤必须被算进汇总」。
        断言因此从**源码正则**升级成**真执行**：喂一条带 warning 的步骤，
        看真实返回值。原断言会随重构失配，却什么都拦不住。
        """
        r = _summary_text([
            {"id": "a", "status": "ok", "accept": "passed"},
            {"id": "b", "status": "ok", "accept": "passed",
             "warning": "产出被 max_tokens 砍成残篇"},
        ], status="ok")
        assert r["warnCount"] == 1, r
        assert "1 步有警告" in r["summary"], r["summary"]

    def test_没有警告时warnCount必须是0(self):
        """上一条的阴性对照：恒为 1 的假实现也得被挡住。"""
        r = _summary_text([{"id": "a", "status": "ok", "accept": "passed"}], status="ok")
        assert r["warnCount"] == 0, r
        assert "有警告" not in r["summary"], r["summary"]

    def test_日志行必须渲染warning(self):
        """核心：界面上那一行只渲染 error，warning 一个字都不出。"""
        js = _strip_js(_js())
        assert "warning" in js, \
            "workflow-client.js 里没有 warning —— 算出来的警告没人看"

    def test_取的是_step_warning_字段(self):
        js = _strip_js(_js())
        assert re.search(r"\bs\.warning\b", js), \
            "没有读 s.warning —— 加个字符串不算渲染"

    def test_有警告时那一步不能只显示OK(self):
        """⚠ 这一条是本文件的核心不变量。

        用户看到 `[OK] report` 就会认为这一步正常跑完了。警告必须
        出现在**同一行**，否则还是看不见。

        ⚠ 2026-10-03：原来这条是源码正则（切 `setTimeout` 里那段再
        `assert "s.warning" in line`）。现在是**真跑**纯函数 ——
        判据问的是「渲染出来的那行里有没有警告」，
        不是「源码里有没有出现过 s.warning 这个标识符」。
        """
        r = _step_line({"id": "report", "status": "ok",
                        "warning": "模板变量未解析：steps.truth.result"})
        assert "模板变量未解析" in r["text"], \
            "警告不在用户看的那一行：%s" % r["text"]

    def test_有警告的步骤用warn样式而不是ok(self):
        """⚠ 这条历史上被正则漏过一次，注释留着别删。

        原来的判据是 `s.warning[\\s\\S]{0,220}?['\\"]warn['\\"]`，
        于是把 `warned ||` 从 `cls` 三元里删掉照样通过 ——
        `const warned = !!s.warning;` 还在附近，'warn' 也还在附近。
        变异 M2 就是这么逃掉的：**邻近 ≠ 连线**。
        第二版改成精确匹配 `const cls = ...`，仍被锚点问题咬过
        （文件里两处 `const cls =`，`re.search` 拿错那处 ⇒ 假红）。

        ⇒ 2026-10-03 彻底换成**真跑**：直接断言样式值。
        删掉 `warned ||` 之后 `cls` 会变成 `'ok'`，这里立刻红。
        """
        r = _step_line({"id": "report", "status": "ok",
                        "warning": "模板变量未解析：steps.truth.result"})
        assert r["cls"] == "warn", \
            "带警告的 ok 步骤被画成 %r（应是 warn）：%s" % (r["cls"], r["text"])

    def test_干净的ok步骤不许被误降级(self):
        """反向钉：不能为了修「谎报绿色」把真成功也染黄。"""
        r = _step_line({"id": "search", "status": "ok", "accept": "passed"})
        assert r["cls"] == "ok", \
            "干净的 ok 被降级成 %r：%s" % (r["cls"], r["text"])

    def test_验收未通过的步骤不许显示成绿灯(self):
        """引擎语义：验收没过时 `status` 仍是 `ok`（跑完了，只是没达标）。

        照抄 status 就会画出绿色 [OK] —— 正是本项目在治的
        「把跑完了说成成功了」。
        """
        r = _step_line({"id": "viz", "status": "ok", "accept": "failed",
                        "accept_detail": "output_min_chars：输出 120 字符 < 要求 400"})
        assert r["cls"] != "ok", "验收未通过仍显示为绿色：%s" % r["text"]
        assert "未通过验收" in r["text"], r["text"]
        assert "120 字符" in r["text"], "没打出差多少：%s" % r["text"]

    def test_步骤行那段必须真的调用纯函数(self):
        """防「两份现实」：抽出了纯函数却没在调用点用它。"""
        js = _js()
        assert "stepLineBlock(s)" in js, \
            "步骤行渲染没调导出的纯函数 —— 又内联回去一份了"

    def test_执行失败的步骤必须画成err而不是别的(self):
        """「跑完了没达标」和「没跑成」是两种失败，样式必须能分开。

        变异 M6 把 `status==='failed'` 的分支从 'err' 改成 'ok'
        时本文件原先全绿 —— node 侧抓到了、这边没有对应判据。
        补上（2026-10-03）。
        """
        r = _step_line({"id": "index", "status": "failed",
                        "error": "索引失败：3 个 PDF 全部没建出索引"})
        assert r["cls"] == "err", \
            "没跑成的步骤被画成 %r（应是 err）：%s" % (r["cls"], r["text"])
        assert "全部没建出索引" in r["text"], "失败原因没打出来：%s" % r["text"]

    def test_收尾汇总里也要提警告(self):
        """逐行看得见还不够：收尾那句「完成 · N 步」也要算上警告的步骤。

        最坏的方向是「三路都成功、只有警告」（例如产出被 max_tokens 砍成残篇）：
        那时 run 是 ok，汇总会写「✅ 完成 · N 步」—— 所以这一环不是锦上添花。
        ⚠ 2026-10-03：这段已搬进导出的纯函数 `runSummaryText`，
        「找 isOk 分支的源码块」这种正则再也找不到 ⇒ 改**真执行**。
        """
        r = _summary_text([
            {"id": "truth", "status": "skipped"},
            {"id": "report", "status": "ok", "accept": "passed",
             "warning": "模板变量未解析：steps.truth.result"},
        ], status="ok")
        assert "✅" in r["summary"], r["summary"]
        assert "1 步有警告" in r["summary"], \
            "带警告的 ok run 仍显示成不带警告的完成：%s" % r["summary"]
        assert "有警告" in r["logMsg"], r["logMsg"]


class TestNoFalseGreenEndToEnd:
    def test_三路证据全挂时报告那一步看得见警告(self, tmp_path, monkeypatch):
        """端到端：跑 citation_audit（注入替身，不联网），report 必须带警告。

        断言的是**数据里有 warning**且**状态不是干净的 ok**，
        不是「该不该跑」—— 那是产品判断，本轮不碰。
        """
        monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
        from pathlib import Path as P
        from skills.registry import SkillRegistry
        from workflows.engine import run_workflow

        reg = SkillRegistry()
        reg.load_from_dir(P(str(ROOT / "skills")))

        class FakeLLM:
            seen = {}

            def chat(self, system=None, user=None, **kw):
                FakeLLM.seen["user"] = user if user is not None else system
                return "FAKE REPORT"

        class FakeHub:
            transports = []

        run = run_workflow(str(TPL), registry=reg, llm=FakeLLM(),
                           hub=FakeHub())
        report = [s for s in run.steps if s.id == "report"]
        assert report, "模板里没有 report 步骤"
        r = report[0]
        assert r.warning, \
            "三路证据全被跳过，report 步骤却没有记任何警告：%r" % (r.result,)
        assert "未解析" in r.warning, r.warning
        # 提示词里确实是占位符 —— 证明警告对应的是真问题
        assert "«未解析:" in (FakeLLM.seen.get("user") or ""), \
            "提示词里没有占位符，那这条警告就没有依据"

        # 序列化的结果里也带着，前端才有东西可读
        # （方法名是 summary() 不是 to_dict() —— 第一版写错了，
        #   AttributeError 直接把这条用例变成"测试自己坏了"）
        d = run.summary()
        rep = [s for s in d["steps"] if s["id"] == "report"]
        assert rep and rep[0]["warning"], d["steps"]
