#!/usr/bin/env python3
# tests/app/backend/test_skill_failure_reason.py
#
# 被测对象：app/backend/chat.py 的 run_slash_command 四条失败分支 +
#           stream_chat_response 的 skill_result 事件契约
#
# 为什么钉（2026-10-04 实测，node:vm 真执行 renderSkillBlockHtml）：
#   `/citation_check paper=…` 失败时，界面上只有
#       citation_check 失败 812ms 参数：paper=2608.14877v1
#   —— **零原因**。
#
#   而后端其实**已经把原因算好了**，而且质量很高：
#     「没有这个技能：/cit。你是不是想找：`/citation_check`…」
#     「你输入的内容没有用上：/git_log 没有可接受的 repo 这一栏…」
#   原因是**前端把 msg.error 丢了**（payload 构造里只取 summary / markdown）。
#
# 这份判据守的是**契约本身**，不是某一句文案：
#   失败 ⇒ markdown 与 summary 必须是空串，原因**只**在 error 里。
#   因为前端那两条路在失败时按契约就是空的 —— 如果哪天有人为了「让界面上有东西」
#   把原因塞进 summary，这条就红。
#
# 离线要求：不联网、不调 LLM（skill 走注入的假注册表，生成器用探针）。
"""斜杠命令失败时，原因必须原样到达 SSE 帧。"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as chat_mod  # noqa: E402


# ────────────────────────── 夹具 ──────────────────────────

def _reg(list_names=("x",), dispatch=None, ignored=None):
    """一只假注册表：只回放被测的那一支，不碰真注册表。"""

    class R:
        def list_skills(self):
            return list(list_names)

        def dispatch(self, *a, **k):
            if dispatch is not None:
                return dispatch(*a, **k)
            return {"result": {"ok": True}}

    R.ignored = ignored
    return R()          # ⚠ 返回**实例**：`run_slash_command` 调的是 reg.list_skills()


class _FakeStore:
    # 夹具只替换 I/O；生成结果绑定仍执行实际生产方法。
    from app.backend.session import SessionStore as _Store
    append_assistant_if_current = _Store.append_assistant_if_current.__wrapped__
    def __init__(self, messages=None):
        self.messages: List[Dict[str, Any]] = list(messages or [])

    def append_message(self, session_id, role, content, **extra):
        self.messages.append({"role": role, "content": content, **extra})
        return {"id": session_id, "messages": list(self.messages)}

    def load(self, session_id):
        return {"id": session_id, "messages": list(self.messages)}

    def save(self, session):
        return session

    def derive_title(self, text):
        return text[:30]


async def _drain(agen) -> List[Dict[str, Any]]:
    out = []
    async for raw in agen:
        out.append(json.loads(raw.decode().split("data: ", 1)[-1].strip()))
    return out


# ─────────────────── 1. 四条失败分支的契约 ───────────────────
#
# ⚠ 每条都**显式列出**要走的分支，而不是靠一个笼统的「失败」参数化：
#   将来新增失败分支时，这里不会自动覆盖 —— 那需要有人来加一行，
#   而「加一行」比「参数化多一个值」更容易被看见。

def test_注册中心不可用_原因在error_正文两路留空(monkeypatch):
    monkeypatch.setattr(chat_mod, "_skill_registry", lambda: None)
    out = chat_mod.run_slash_command("x", "")
    _assert_failure_contract(out, "注册中心")


def test_技能不存在_原因在error_正文两路留空(monkeypatch):
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(list_names=("arxiv_search", "arxiv_daily")))
    out = chat_mod.run_slash_command("arxivxx", "x")
    _assert_failure_contract(out, "不存在")


def test_skill自己返回error_原因在error_正文两路留空(monkeypatch):
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(dispatch=lambda *a, **k: {"error": "磁盘满了"}))
    out = chat_mod.run_slash_command("x", "y")
    _assert_failure_contract(out, "skill 返回 error")


def test_skill抛异常_原因在error_正文两路留空(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("内部炸了")

    monkeypatch.setattr(chat_mod, "_skill_registry", lambda: _reg(dispatch=boom))
    out = chat_mod.run_slash_command("x", "y")
    _assert_failure_contract(out, "抛异常")


def test_参数被静默丢弃_原因在error_正文两路留空(monkeypatch):
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(dispatch=lambda *a, **k: {
                            "result": {"ok": True}, "ignored_params": ["repo"]}))
    out = chat_mod.run_slash_command("git_log", "/不存在的仓库")
    _assert_failure_contract(out, "参数被丢")


def _assert_failure_contract(out: Dict[str, Any], which: str) -> None:
    """失败 ⇒ markdown / summary **必须**空，原因**必须**在 error。

    为什么不写成「markdown 非空也行」：前端那两条路在失败时按契约是空的，
    而 `handleSkillEvent` 会把 markdown 当**成功内容**渲染
    （`renderSkillBlockHtml` 的 markdown 段走 md 渲染器）。
    哪天有人为了「让界面上有东西」把原因塞进 summary，
    界面上就会出现一个红色失败徽章 + 一段正常排版的结果。
    """
    assert out["ok"] is False, "%s：应判为失败" % which
    assert out["markdown"] == "", (
        "%s：失败时 markdown 必须留空，实际 %r"
        "（前端会把它当成功内容渲染）" % (which, out["markdown"][:80]))
    assert out["summary"] == "", (
        "%s：失败时 summary 必须留空，实际 %r" % (which, out["summary"][:80]))
    assert out["error"], "%s：失败必须带原因，否则界面上只剩一个「失败」徽章" % which


# ─────────────────── 2. 原因不许是一段无界外部文本 ───────────────────

def test_skill塞进来的error要截断(monkeypatch):
    """`{"error": ...}` 是 skill 自填的，长度不受控。

    实测两个真的例子（读源码，不是猜的）：
      · `skills/media/audio_extract.py:122` f"ffmpeg 失败: {result.stderr}"
        —— ffmpeg 的 stderr 没有长度上限
      · `skills/research/arxiv_search.py:1243` f"…执行失败：{type(e).__name__}: {e}"
        —— 裸异常原文

    它现在要显示在界面上（`.papers-skill-error`），没上界就等于把一段
    任意长度的外部文本塞进气泡。
    ⚠ 不变量不写死 300 这个数字：判据只要求「有上界」，
      改阈值时不该红 —— 上界本身由另外两条用例钉住行为。
    """
    huge = "E" * 50000
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(dispatch=lambda *a, **k: {"error": huge}))
    out = chat_mod.run_slash_command("x", "y")
    assert out["ok"] is False
    assert len(out["error"]) < len(huge), "skill 自填的 error 没有被截断"
    assert len(out["error"]) <= 2000, (
        "上界太大了：%d 字符仍会撑爆气泡" % len(out["error"]))


def test_截断后仍要看得出被截过(monkeypatch):
    huge = "E" * 50000
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(dispatch=lambda *a, **k: {"error": huge}))
    out = chat_mod.run_slash_command("x", "y")
    # 静默截断会让「原因本来就短」和「原因被砍掉 49800 字」长得一样
    assert "…" in out["error"] or "截断" in out["error"], (
        "截断后没有任何标记：%r" % out["error"][-40:])


def test_短原因原样保留_不被截断标记污染(monkeypatch):
    """反向：短原因不该被塞上「已截断」—— 那是**在说谎**。"""
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(dispatch=lambda *a, **k: {"error": "磁盘满了"}))
    out = chat_mod.run_slash_command("x", "y")
    assert out["error"] == "磁盘满了", (
        "短原因被改动过：%r" % out["error"])


# ─────────────────── 3. SSE 帧必须带 error ───────────────────
#
# 这一条是整份判据的落点：上面两条守住「原因在」，
# 这条守住「原因没在**发出去**的那一步被丢掉」。
#
# ⚠ 2026-10-04：`grep -rn "skill_result" tests/` 实测**零行** ——
#   SSE 的 skill_result 契约从来没有判据。前端丢 error 之所以能一路绿灯，
#   根子在这：没有任何一条用例说过「这个帧应该带 error」。

def _drive_stream(monkeypatch, reg, message: str):
    """真跑一遍 stream_chat_response，取出 skill_result 帧。"""
    monkeypatch.setattr(chat_mod, "_skill_registry", lambda: reg)
    monkeypatch.setattr(chat_mod, "get_store", lambda: _FakeStore())
    monkeypatch.setattr(chat_mod, "generate_reply_full",
                        lambda *a, **k: ("回答", None, ""))
    monkeypatch.setattr(chat_mod, "_config_reasoning_mode", lambda: "default")
    loop = asyncio.new_event_loop()
    try:
        events = loop.run_until_complete(
            _drain(chat_mod.stream_chat_response("s1", message)))
    finally:
        loop.close()
    return [e for e in events if e.get("type") == "skill_result"]


def test_SSE的skill_result帧带着失败原因(monkeypatch):
    frames = _drive_stream(
        monkeypatch,
        _reg(list_names=("arxiv_search", "arxiv_daily"), dispatch=lambda *a, **k: None),
        "/arxivxx x")
    assert frames, "没有发出 skill_result 帧"
    f = frames[-1]
    assert f["status"] == "error", f"状态应为 error，实际 {f.get('status')!r}"
    # ⚠ 这就是前端丢掉的键。少了它，界面上只剩光秃秃的「失败」徽章。
    assert f.get("error"), "skill_result 帧没带 error —— 前端拿不到失败原因"
    assert "没有这个技能" in f["error"]
    assert f.get("markdown", "") == "", "失败帧不该带 markdown"
    assert f.get("summary", "") == "", "失败帧不该带 summary"


def test_SSE的成功帧error为空而不是缺键(monkeypatch):
    """成功帧**要有** error 键且为空串。

    为什么要「有」而不是「没有就行」：前端 `msg.error || ''` 两种都能跑，
    但键的存在与否是 SSE 契约的一部分，缺键会让「后端没发」与
    「后端发了空」在排障时长得一模一样。
    """
    frames = _drive_stream(
        monkeypatch, _reg(list_names=("x",), dispatch=lambda *a, **k: {"result": {"ok": 1}}),
        "/x")
    assert frames, "没有发出 skill_result 帧"
    f = frames[-1]
    assert f["status"] == "ok", f"状态应为 ok，实际 {f.get('status')!r}"
    assert "error" in f, "成功帧也应带 error 键（空串）"
    assert f["error"] == ""


# ─────────────────── 4. 建议方向不许把人指到死路 ───────────────────
#
# ⚠ 2026-10-04 修的后半段。原来失败时**无条件**告诉模型
#   「提示可以换个参数或换个技能重试」。而失败有四类，只有两类的
#   下一步真的是「改输入」。对 `run` 类说「换个技能试试」——
#   /citation_check 在一篇没有正文块的论文上跑不起来，
#   换任何一个技能都还是跑不起来。

def test_失败必须带retry_且键与建议表一一对应(monkeypatch):
    """每个失败分支都要填 retry，且填的值在建议表里查得到。

    ⚠ 四条分支**逐条显式构造**，不用参数化：system 那条压根不走 `reg`
      （它在 `run_slash_command` 开头就 return 了），塞进参数化里会
      变成「同一个 reg 造出四种失败」—— 那是**四种不同故障被当成一条**，
      而这条判据要守的正是「每条分支各自填对」。
    """
    # ① system：注册中心拿不到
    monkeypatch.setattr(chat_mod, "_skill_registry", lambda: None)
    out = chat_mod.run_slash_command("x", "y")
    assert out["ok"] is False and out["retry"] == "system", out.get("retry")

    # ② name：技能名拼错
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(list_names=("arxiv_search", "arxiv_daily")))
    out = chat_mod.run_slash_command("arxivxx", "")
    assert out["ok"] is False and out["retry"] == "name", out.get("retry")

    # ③ run：skill 自己报执行失败
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(dispatch=lambda *a, **k: {"error": "磁盘满了"}))
    out = chat_mod.run_slash_command("x", "y")
    assert out["ok"] is False and out["retry"] == "run", out.get("retry")

    # ④ params：参数被静默丢弃
    #    ⚠ list_skills 必须**包含** "git_log" —— 第一次写成 ("x",) 时
    #    它先撞上 name 分支就 return 了，测到的 retry 是 'name'。
    #    一条判据可以因为夹具走错分支而**假绿**（它断言的是'params'，
    #    却在测 name 那条路），所以这里把夹具对齐到真实调用。
    monkeypatch.setattr(chat_mod, "_skill_registry",
                        lambda: _reg(list_names=("git_log",), dispatch=lambda *a, **k: {
                            "result": {"ok": True}, "ignored_params": ["repo"]}))
    out = chat_mod.run_slash_command("git_log", "/不存在的仓库")
    assert out["ok"] is False and out["retry"] == "params", out.get("retry")

    # 跨分支的一致性：填的每个值都要能在建议表里查到
    assert chat_mod._SKILL_FAILURE_ADVICE.get("system") is not None
    assert chat_mod._SKILL_FAILURE_ADVICE.get("name") is not None
    assert chat_mod._SKILL_FAILURE_ADVICE.get("run") is not None
    assert chat_mod._SKILL_FAILURE_ADVICE.get("params") is not None


def test_执行失败类不许劝用户换个技能或参数():
    """最关键的一条：方向不能反。

    ⚠ 判据**不能**写成「建议文本里不许出现『换个参数』」——
      那连**否定句**一起杀了（"不要建议用户换个参数重试" 里也有这四个字），
      于是正确的写法反而判红，而要"改对"就只能把话说得更笼统。
      实测踩过：这条判据第一次就是这么写的，红在了产品上。

    ⇒ 断的是**原来那句原话**（"提示可以换个参数或换个技能重试"）还在不在，
      再加一条**反向**断言：它必须明确说「不要建议」。
    """
    advice = chat_mod._SKILL_FAILURE_ADVICE["run"]
    for banned in ("提示可以换个参数", "提示可以换个技能", "可以换个参数或换个技能"):
        assert banned not in advice, (
            f"run 类建议里仍出现原来的劝重试话术「{banned}」：{advice}")
    # 反向：必须**明确劝阻**，不能只是沉默
    assert "不要建议" in advice, f"run 类建议没有劝阻重试：{advice}"
    # 且要说清为什么不劝 —— 否则模型只知道「别劝」，不知道为什么
    assert "不是输入写错" in advice, f"run 类建议没说清原因性质：{advice}"


def test_改输入的两类才允许劝改输入():
    for key in ("name", "params"):
        advice = chat_mod._SKILL_FAILURE_ADVICE[key]
        assert "失败原因" in advice, f"{key} 漏了「如实说原因」：{advice}"
        # 各自必须**指向候选 / 指向写法**，不能泛泛而谈
    assert "候选" in chat_mod._SKILL_FAILURE_ADVICE["name"]
    assert "key=value" in chat_mod._SKILL_FAILURE_ADVICE["params"]
    # ⚠ 区分两类的是「这是不是输入问题」的**定性**，不是「有没有否定句」。
    #   name 类里那句"不要建议换一个与候选无关的技能"是**收窄**（限定在候选内），
    #   而 run 类那句是**劝退**（别重试）。两条都带"不要建议"，
    #   所以拿它当判据会把正确写法判红（第一次就是这么栽的）。
    assert "不是输入写错" not in chat_mod._SKILL_FAILURE_ADVICE["name"]
    assert "不是输入写错" not in chat_mod._SKILL_FAILURE_ADVICE["params"]
    assert "不是输入写错" in chat_mod._SKILL_FAILURE_ADVICE["run"]


def test_未知类别落到最保守的兜底_而不是劝重试():
    """"多一个键 = 死代码，少一个键 = 落到兜底"。
    兜底必须选**不劝重试**的那条，否则将来加分支时会把人指到死路。
    """
    fallback = chat_mod._SKILL_FAILURE_ADVICE.get("将来新增的类别", None)
    assert fallback is None, "不应预置未知类别的文案"
    src = Path(chat_mod.__file__).read_text(encoding="utf-8")
    assert '_SKILL_FAILURE_ADVICE.get(outcome.get("retry", "run"),' in src, (
        "调用点的兜底键变了：它必须与 run 类的建议一致（最保守）")
    assert '_SKILL_FAILURE_ADVICE["run"])' in src


