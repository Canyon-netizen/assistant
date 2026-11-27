"""bridge 步的「验收」是投递本身，不是「没验过」。

## 缺陷（2026-10-04 实测）

bridge 步在 7 个模板里出现 4 次，**一次 `accept:` 块都没有** ——
这是**对的**，它的产出在外部平台（feishu / slack / telegram…），
本地没有文件可验、没有文本可判长度。

但它**确实有验收**，而且机制层早就封死了：
`_classify_bridge_delivery`（`workflows/engine.py`）按
「每个目标平台都投递成功（且至少真的投了一个）」判 `"ok"`。

而验收分支（`:1812`「只在 `status == "ok"` 时求值」）对 bridge 步
返回 `("not_declared", "")` —— 因为 `step_spec.get("accept")` 是 None。

⇒ 一个**真的投递成功**的通知被记成「模板没写验收」，
前端 `accNone`（`workflow-client.js:218`）把它画成黄色，
而状态图标仍是 ✅。实测同一行：

    ✅ [OK·未声明验收] notify_done        cls=warn

**图标说成功、颜色和文字说没验过。** 零故障即可触发
（跑任何一个带 `notify` 的模板，而它们全部配了 `on_error: skip`）。

## 为什么不「给 bridge 补 accept 块」

那会是假的验收：验什么？产物在哪？
⚠ 更不能接 `renderEditTool` 那类执行回执 —— 投递没发生却画成「已投递」，
那正是把意图说成事实。详见同笔 commit 里 `renderEditTool` 那一段。

⇒ 修法是把「这次不适用 accept 块」**单独说出来**：`by_delivery`。
"""
import pytest

from workflows.engine import (
    StepRun,
    WorkflowRun,
    _classify_bridge_delivery,
)


# ═════════════ ① 投递判定本身就是验收，且它早就按真值判 ═════════════


def test_投递全成判ok且没投一个判none():
    """钉住前提：机制层已经封死假绿灯了。

    没有这一条，「by_delivery」就可能是在给一个本来就不可信的判定盖章。
    """
    assert _classify_bridge_delivery({"feishu": True, "slack": True})[0] == "ok"
    # broadcast 返回 False = 一条都没投成
    assert _classify_bridge_delivery(False)[0] == "none"
    # 全 False 的 dict：一条都没成
    assert _classify_bridge_delivery({"feishu": False})[0] == "none"
    # 部分成：产出是真的但附了错误信号
    state, msg = _classify_bridge_delivery({"feishu": True, "slack": False})
    assert state == "partial" and "feishu" in msg


# ═════════════ ② by_delivery 绝不能落进「没验过」那个桶 ═════════════


def test_by_delivery不进skipped_or_failed():
    """⚠ 这一条是本次差点踩的坑。

    `acceptance_summary` 原本长这样：

        if s.accept in ("passed", "failed", "not_declared"): c[s.accept] += 1
        else: c["skipped_or_failed"] += 1

    只加枚举值而不同步改分桶的话，`by_delivery` 会落进
    `skipped_or_failed` —— 那个桶的含义是「**没验过**（跑挂了/被跳过）」。
    ⇒ **比落进 `not_declared` 更糟**：从「没验」变成「没验过」。
    """
    r = WorkflowRun(name="t", status="ok", params={})
    r.steps.append(StepRun(id="notify", status="ok", accept="by_delivery"))
    acc = r.acceptance_summary()
    assert acc["by_delivery"] == 1, acc
    assert acc["skipped_or_failed"] == 0, \
        "「真的投递成功」被算成「没验过」：%s" % acc
    assert acc["not_declared"] == 0, acc
    assert acc["passed"] == 0 and acc["failed"] == 0, \
        "并进 passed/failed 会让数字虚高 —— 它不是模板声明的 accept"


def test_未知的accept值仍然落进skipped_or_failed():
    """反向自证：别把分桶写成「不是 failed 就不是没验过」。

    后端将来若发了第四个不认识的枚举值，它应当落进 `skipped_or_failed`
    （保守），而不是悄悄消失。
    """
    r = WorkflowRun(name="t", status="ok", params={})
    r.steps.append(StepRun(id="x", status="ok", accept="某未来值"))
    acc = r.acceptance_summary()
    assert acc["skipped_or_failed"] == 1, acc
    assert acc.get("by_delivery") == 0, acc


def test_空accept与None都算skipped_or_failed():
    r = WorkflowRun(name="t", status="ok", params={})
    r.steps.append(StepRun(id="a", status="skipped", accept=None))
    r.steps.append(StepRun(id="b", status="skipped", accept=""))
    assert r.acceptance_summary()["skipped_or_failed"] == 2


# ═════════════ ③ summary 载荷里必须带这个桶 ═════════════


def test_summary载荷里有by_delivery():
    """不给这个键，API 消费方只能把它和「没验过」混在一起。"""
    r = WorkflowRun(name="t", status="ok", params={})
    r.steps.append(StepRun(id="notify", status="ok", accept="by_delivery"))
    acc = r.summary()["acceptance"]
    assert "by_delivery" in acc, \
        "summary()['acceptance'] 里没有 by_delivery 键 —— 调用方无从区分"
    assert acc["by_delivery"] == 1
    assert acc["skipped_or_failed"] == 0


def test_by_delivery不进declared且不影响declared口径():
    """`declared` 答的是「模板写了几条 accept 块」—— bridge 一条也没写。

    ⚠ 别顺手把 bridge 算进 declared：既有守卫
      `test_declared在有verdict时与旧口径一致` 钉着
      `declared == passed + failed`，改了它会红，而且那个口径本身是对的。
    """
    r = WorkflowRun(name="t", status="ok", params={})
    r.steps.append(StepRun(id="notify", status="ok", accept="by_delivery"))
    r.steps.append(StepRun(id="viz", status="ok", accept="passed",
                           accept_declared=True))
    acc = r.summary()["acceptance"]
    assert acc["declared"] == 1, acc
    assert acc["declared"] == acc["passed"] + acc["failed"], acc


# ═════════════ ④ 投递没发生时不得说「投递即验收」 ═════════════


def test_投递失败的那一步不得标by_delivery():
    """`by_delivery` 只在 `status == "ok"` 时发。

    引擎的验收分支本来就有这道闸（`:1812`）——
    skipped/failed 的步骤「根本没验」，`accept` 保持空。
    这里钉住它对 bridge 步同样成立。
    """
    # 这条走的是「验收分支只在 status=='ok' 时进」这条不变式，
    # 所以用手工构造的载荷钉住它，而不是靠 mock 跑整条链。
    r = WorkflowRun(name="t", status="partial", params={})
    r.steps.append(StepRun(id="notify", status="skipped", accept=None,
                           error="通知投递全部失败：feishu"))
    st = r.summary()["steps"][0]
    assert st["accept"] is None, \
        "投递失败的步被标成 %r —— 等于声称「投递即验收」而根本没投" % st["accept"]
    assert st["accept"] != "by_delivery"


def test_投递部分成功的步仍带警告():
    """`by_delivery` **不许**取代 warning。

    前端 `warnCount = list.filter(s => s.warning && s.accept !== 'failed')`
    —— `by_delivery` 不等于 `failed` ⇒ warning 照常计入。
    这条钉住它别被「by_delivery 就算过了」顺手抹掉。
    """
    r = WorkflowRun(name="t", status="partial", params={})
    r.steps.append(StepRun(id="notify", status="ok", accept="by_delivery",
                           warning="通知部分投递成功：成功 slack；失败 feishu"))
    st = r.summary()["steps"][0]
    assert st["warning"], "投递部分成功的步不该丢掉 warning"
    assert "部分" in st["warning"]
    assert r.summary()["acceptance"]["by_delivery"] == 1


# ═════════════ ⑤ 端到端：真跑一个带 notify 的模板，且**真的投成** ═════════════


class _OkTransport:
    """一个「投递必然成功」的假 transport。

    ⚠ 必须是**真的 MultiBridgeHub** 的 transport，不能只塞个假 hub：
      `engine.py` 在「模板写了 `target_platforms` 且 transports 非空」时
      会构造 `MultiBridgeHub(transports=…)` 顶掉传入的 hub（`filtered`
      分支）⇒ 走真的 broadcast ⇒ 调 `transport.send()`。
    ⚠ 第一版给假 transport 漏了 `async send`，报
      `AttributeError: '_T' object has no attribute 'send'`，
      而模板的 `on_error: skip` 把它吞成了 `skipped` ——
      **看起来像「投递没成功」，实际是「我的假 transport 形状不对」**。
    ⚠ `send` 是 **async**：写成同步方法会报 coroutine 不可 await，
      同样是 skipped，又一次长得像产品坏了。
    ⚠ 教训复用：「step.error 字段保留了完整原文」这件事就是查出来的关键 ——
      读那个字段，别急着改产品。
    """

    source = "feishu"
    sent = []

    async def send(self, msg):
        _OkTransport.sent.append(msg)
        return True


class _FailTransport:
    source = "feishu"

    async def send(self, msg):
        return False


def _hub_with(*transports):
    from agents.bridge.channels import MultiBridgeHub
    return MultiBridgeHub(transports=list(transports))


def _run_with_hub(tpl, results, hub, with_llm=False):
    import tempfile
    from pathlib import Path
    from workflows.engine import run_workflow
    tpl_dir = Path(__file__).resolve().parents[1] / "templates"
    from workflows.tests.test_step_acceptance import _StubLLM, _StubRegistry
    with tempfile.TemporaryDirectory() as td:
        return run_workflow(str(tpl_dir / (tpl + ".yaml")),
                            registry=_StubRegistry(results),
                            llm=_StubLLM() if with_llm else None,
                            hub=hub, outputs_dir=td)


PAPER = {"title": "T", "authors": ["A"], "abstract": "abs", "url": "u",
         "published": "2024-01-01", "summary": "s", "categories": ["cs.CL"],
         "pdf_url": "", "entry_id": "e"}


def test_真跑真投递成功时bridge步是by_delivery():
    """⚠ 这一条走**真模板 + 真引擎 + 真投递**（只把外部平台换成假 hub）。

    前四条都是手工构造载荷，验的是「我造出来的形状对不对」；
    这一条验的是「引擎在真链路上真的发 `by_delivery`」。
    """
    hub = _hub_with(_OkTransport())
    _OkTransport.sent = []
    r = _run_with_hub("daily_paper_digest", {"arxiv_search": [PAPER]}, hub,
                      with_llm=True)
    nd = {s["id"]: s for s in r.summary()["steps"]}["notify_done"]
    assert nd["error"] is None, \
        "bridge 步真的抛了异常：%s（先查假 transport 的形状，别改产品）" % nd["error"]
    assert nd["status"] == "ok", \
        "假 transport 报告投递成功，步骤却不是 ok：%s" % nd
    assert nd["accept"] == "by_delivery", \
        "真的投递成功了，accept 却是 %r —— 界面会画成「⚠️ 未声明验收」" % (
            nd["accept"],)
    assert r.summary()["acceptance"]["by_delivery"] == 1
    assert r.summary()["acceptance"]["not_declared"] == 0, \
        "投递成功不该被算进「未声明验收」"


def test_真跑投递失败时bridge步不是by_delivery():
    """反向自证：假 transport 说没投成，就不能标 by_delivery。"""
    hub = _hub_with(_FailTransport())
    r = _run_with_hub("daily_paper_digest", {"arxiv_search": [PAPER]}, hub,
                      with_llm=True)
    nd = {s["id"]: s for s in r.summary()["steps"]}["notify_done"]
    # ⚠ 这里**不能**断言 error 为空：投递失败时引擎会把它设成
    #   「通知投递全部失败：feishu（请检查该平台的凭证与网络）」——
    #   那是**投递失败的正当理由**，不是异常。
    #   第一版写成 `error is None` 判红，误以为自己造出了异常。
    #   真正要排除的是「Python 异常」—— 假 transport 形状错时报的是
    #   `AttributeError: …`，而 `on_error: skip` 会把它吞成 skipped，
    #   两者在 status 上**长得一模一样**。
    assert "AttributeError" not in (nd["error"] or "") and \
        "TypeError" not in (nd["error"] or ""), \
        "报的是 Python 异常而不是投递失败 —— 假 transport 形状错了：%s" % nd["error"]
    assert nd["error"] and "投递" in nd["error"], \
        "投递失败却没有说清失败原因：%s" % nd["error"]
    assert nd["status"] == "skipped", nd
    assert nd["accept"] is None, \
        "没投成的步被标成 by_delivery —— 等于声称「投递即验收」而根本没投"


def test_真跑投递部分成功时是by_delivery且仍带警告():
    """一半平台投成 ⇒ 产出是真的但附错误信号 ⇒ 步骤仍 ok 但带 warning。"""
    class _Half:
        source = "feishu"

        async def send(self, msg):
            return True

    class _Dead:
        source = "slack"

        async def send(self, msg):
            return False

    hub = _hub_with(_Half(), _Dead())
    r = _run_with_hub("daily_paper_digest", {"arxiv_search": [PAPER]}, hub,
                      with_llm=True)
    nd = {s["id"]: s for s in r.summary()["steps"]}["notify_done"]
    assert nd["error"] is None, nd
    assert nd["status"] == "ok", nd
    assert nd["accept"] == "by_delivery", nd
    assert nd["warning"], "投递部分成功却没有 warning：%s" % nd
    assert r.status == "partial", \
        "投递部分失败却报整条 run 成功：%s" % r.status


def test_零个transport时不得冒充by_delivery():
    """一个 transport 都没有 ⇒ 真的没投成 ⇒ 不得说「投递即验收」。

    ⚠ 不是「崩掉整条 run」—— 模板写的是 `on_error: skip`，
      那条步 `skipped`、`accept` 为空。这里钉的就是这条不变式。
    """
    hub = _hub_with()
    r = _run_with_hub("daily_paper_digest", {"arxiv_search": [PAPER]}, hub,
                      with_llm=True)
    nd = {s["id"]: s for s in r.summary()["steps"]}["notify_done"]
    assert nd["accept"] is None, \
        "零个 transport（没投成）却标成 %r" % nd["accept"]
    assert nd["accept"] != "by_delivery"



def test_模板里的bridge步本来就没有accept块():
    """反向钉：`by_delivery` 不得变成「往模板里补 accept 块」的借口。

    产出在外部平台，本地没有东西可验 —— 补一个 accept 块只会是假验收。
    """
    import yaml
    from pathlib import Path
    tpl_dir = Path(__file__).resolve().parents[1] / "templates"
    n_bridge = 0
    for f in sorted(tpl_dir.glob("*.yaml")):
        spec = yaml.safe_load(f.read_text(encoding="utf-8"))
        for s in spec.get("steps") or []:
            if s.get("type") == "bridge":
                n_bridge += 1
                assert "accept" not in s, \
                    "%s 的 bridge 步 %s 被补了 accept 块 —— 验什么？" % (
                        f.name, s.get("id"))
    assert n_bridge >= 4, \
        "只扫到 %d 个 bridge 步，与实测的 4 个不符 —— 扫描口径变了" % n_bridge

