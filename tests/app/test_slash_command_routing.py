#!/usr/bin/env python3
# tests/app/test_slash_command_routing.py
#
# 被测对象：app/backend/chat.py 的 _normalize_inputs / _build_slash_payload /
#          run_slash_command
#
# 两个缺陷，都是 2026-10-01 端到端跑斜杠命令时撞出来的：
#
# ① **schema 漂移**：注册表把 METADATA 规范化成 JSON Schema
#    （{type, properties, required}），而 _build_slash_payload 还在按旧的
#    **扁平**形状（{参数名: {required: bool}}）读。于是 `required` 列表被
#    isinstance 过滤掉，必填判定恒空，裸参数最后被硬塞给 `query`。
#    实测 116 个 skill 里 **60 个**中招。
#    最难看的后果：`/git_log /不存在的仓库` 把参数塞进 query → git_log 没
#    这一栏 → 静默丢掉 → 跑在 cwd 上 → **返回本项目的 21 条 commit**，
#    屏幕上是个干净的「成功」。
#
# ② **失败被当成成功**：skill 把失败**返回**成诊断（不抛）时，形状是
#    {"result": {"error": ...}}，顶层没有 error。run_slash_command 只查
#    顶层 → ok=True、error 为空，只有 markdown 里有一句「⚠️ 执行失败」。
#    同一个函数还把 dispatch 回传的 ignored_params 扔了 —— 注册表明明
#    说了「你这些参数没被接住」，这里原封不动丢进垃圾桶。
#
# 用假注册表而不是真注册表：① 不依赖网络 ② 能精确构造 ignored_params
# ③ 真注册表每个 skill 的 inputs 形状以后还会再变，用例不该跟着它漂。
"""斜杠命令：参数要投对，且被丢掉时要说出来。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.chat import (  # noqa: E402
    _build_slash_payload, _normalize_inputs, run_slash_command,
)


# ────────────────────────── ① 形状归一化 ──────────────────────────

def test_JSON_Schema_形状能被读出必填():
    """注册表实际产出的形状。"""
    got = _normalize_inputs({
        "type": "object",
        "properties": {
            "repo_path": {"type": "string", "description": "仓库路径"},
            "max_count": {"type": "integer", "default": 20},
        },
        "required": ["repo_path"],
    })
    assert got["repo_path"]["required"] is True
    assert "required" not in got["max_count"]


def test_JSON_Schema_形状不把_properties_当成参数名():
    """旧代码最致命的症状：keys 变成 type / properties / required。"""
    got = _normalize_inputs({
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    })
    assert set(got) == {"query"}


def test_扁平形状仍然支持():
    """自定义注册表可能还在发旧形状，不能为了修一个形状把另一个弄坏。"""
    got = _normalize_inputs({"query": {"type": "str", "required": True},
                             "top_k": {"type": "int", "default": 5}})
    assert got["query"]["required"] is True
    assert "required" not in got["top_k"]


def test_空与垃圾输入不崩():
    for bad in (None, {}, "", 123, [], {"type": "object"}):
        assert _normalize_inputs(bad) == {}


# ────────────────────────── 路由 ──────────────────────────

class _Reg:
    """只提供 _build_slash_payload 真正用的两个方法。"""

    def __init__(self, meta):
        self._meta = meta

    def get_metadata(self, name):
        return self._meta


def test_唯一必填_直接投过去():
    reg = _Reg({"inputs": {"type": "object", "properties": {"repo_path": {}},
                            "required": ["repo_path"]}})
    assert _build_slash_payload(reg, "x", "/some/repo") == {"repo_path": "/some/repo"}


def test_路径类参数用后缀兜住():
    """git_log.repo_path / out_dir / pdf_path 这些精确名字一个都命中不了。"""
    reg = _Reg({"inputs": {"type": "object", "properties": {
        "repo_path": {}, "max_count": {}}}})
    assert _build_slash_payload(reg, "x", "/some/repo") == {"repo_path": "/some/repo"}


def test_后缀命中多个时不下手():
    """out_dir 和 in_path 同时存在 → 猜错比不猜更糟。"""
    reg = _Reg({"inputs": {"type": "object", "properties": {
        "out_dir": {}, "in_path": {}}}})
    out = _build_slash_payload(reg, "x", "/some/repo")
    # 落到最后的兜底（query），而不是随便挑一个路径参数
    assert "out_dir" not in out and "in_path" not in out


def test_文字类参数走偏好表():
    reg = _Reg({"inputs": {"type": "object", "properties": {
        "text": {}, "max_len": {}}}})
    assert _build_slash_payload(reg, "x", "检索增强") == {"text": "检索增强"}


def test_key_value_形态不受影响():
    reg = _Reg({"inputs": {"type": "object", "properties": {
        "source": {}, "source_value": {}}}})
    assert _build_slash_payload(reg, "x", "source=url source_value=https://a/b.pdf") \
        == {"source": "url", "source_value": "https://a/b.pdf"}


# ────────────────────────── ② 失败必须说出来 ──────────────────────────

class _DispatchReg:
    """按预设回放 dispatch 的三种结局。"""

    def __init__(self, out, meta=None, known=("unit_convert", "paper_review",
                                             "git_log")):
        self._out = out
        self._known = list(known)
        self._meta = meta or {"inputs": {"type": "object",
                                         "properties": {"query": {}}}}

    def get_metadata(self, name):
        return self._meta

    def dispatch(self, name, payload):
        return self._out

    def get_skill(self, name):
        return lambda **kw: None

    def list_skills(self):
        # 包含被调用的名字，否则进不到 dispatch 就被「没有这个技能」拒了
        return list(self._known)


def test_skill抛异常_判失败():
    reg = _DispatchReg({"error": "ValueError: unknown unit: 'x'"})
    r = run_slash_command("unit_convert", "abc x to y", reg=reg)
    assert r["ok"] is False
    assert "unknown unit" in r["error"]


def test_skill把失败返回成诊断_也要判失败():
    """这条是缺陷②的核心：顶层没有 error，错误藏在 result 里。"""
    reg = _DispatchReg({"result": {"error": "schema 动作需要 review_json 参数"}})
    r = run_slash_command("paper_review", "", reg=reg)
    assert r["ok"] is False
    assert "review_json" in r["error"]
    assert r["markdown"] == "", "失败时不该再渲染一份看着像结果的 markdown"


def test_参数被丢弃_必须说出来():
    """dispatch 已经回传 ignored_params，这里不能原样丢进垃圾桶。"""
    reg = _DispatchReg({"result": {"commits": []},
                        "ignored_params": ["query"]})
    r = run_slash_command("git_log", "/别的仓库", reg=reg)
    assert r["ok"] is False
    assert "query" in r["error"]
    assert "key=value" in r["error"], "得告诉用户怎么改"


def test_正常结果_不受影响():
    reg = _DispatchReg({"result": {"commits": [{"hash": "abc"}]}})
    r = run_slash_command("git_log", "", reg=reg)
    assert r["ok"] is True
    assert r["error"] == ""


def test_error为None_不算失败():
    """`{"error": None}` 是「没有错误」，不是「有错误」。"""
    reg = _DispatchReg({"result": {"error": None, "commits": []}})
    r = run_slash_command("git_log", "", reg=reg)
    assert r["ok"] is True


def test_没有args时_不报参数被丢():
    """用户本来就没给东西，谈不上「被丢掉」。"""
    reg = _DispatchReg({"result": {"commits": []}, "ignored_params": ["query"]})
    r = run_slash_command("git_log", "", reg=reg)
    assert r["ok"] is True


def test_paper_indexer_的路径参数走偏好表():
    """paper_indexer 同时有 pdf_paths 和 db_path，两者都符合路径后缀。

    后缀规则命中 2 个时故意不下手（猜错比不猜更糟），靠偏好表兜住 ——
    pdf_paths 确实是这个 skill 的「主体」，db_path 是可选配置。
    """
    reg = _Reg({"inputs": {"pdf_paths": {}, "db_path": {}, "force": {}}})
    assert _build_slash_payload(reg, "paper_indexer", "/tmp/x.pdf") \
        == {"pdf_paths": "/tmp/x.pdf"}
