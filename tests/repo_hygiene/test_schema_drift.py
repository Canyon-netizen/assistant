"""守卫：Input dataclass 的字段与 yaml input_schema 必须**双向**一致。

**为什么需要它（病根，不是症状）**
--------------------------------
2026-10-02 一轮审计扫出两处方向相反的漂移，根子是同一个：
**yaml schema 和 dataclass 各改各的，没有任何东西在核对它们。**

- `email_draft.to` / `web_search.deadline_ms`：dataclass 有、run() 也读，
  但 yaml 没写 ⇒ **不是用不了，是 LLM 看不见**。YAML 是 router 唯一告诉
  模型的参数契约（`skills/router.py:59`），漏掉 = 这个能力没人会想到去用。
- `web_search.region`：yaml 写了、dataclass 也有、run() 从没读过
  ⇒ 声明了却没兑现，且丢的方向可能正好相反（想放宽，拿到更严）。

**双向都要查，且两侧的修法完全不同**（补声明 vs 改实现或删字段），
只查一个方向等于把另一半留给下一次。

**自带 liveness 锚点**（`TestLiveness锚点`）：故意造一份两侧不一致的
探针，扫不出来就当场抛错。理由是 2026-10-02 那版扫描器的教训 ——
它把「字符串字面量」当使用证据，对已知有缺陷的副本报「无缺陷」，
**坏掉时的表现和它真正该防的情况一模一样**。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from tests.skill_discovery import get_skill_file_path, get_skill_modules


def 输入类字段(py: Path):
    """该 skill 的 Input dataclass 字段名集合；不是 dataclass 型则 None。"""
    tree = ast.parse(py.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and n.name.endswith("Input"):
            return {m.target.id for m in n.body
                    if isinstance(m, ast.AnnAssign) and isinstance(m.target, ast.Name)}
    return None


def schema字段(y: Path):
    d = yaml.safe_load(y.read_text(encoding="utf-8")) or {}
    return set(((d.get("input_schema") or {}).get("properties") or {}))


def 输出类字段(py: Path):
    """该 skill 的 **Output** dataclass 字段名集合；不是 dataclass 型则 None。

    ⚠ 2026-10-06 新增。原判据只查输入侧 ⇒ 输出侧漂移无人拦：
      `web_search` 的 `to_dict()` 一直返回 8 个字段
      （results/provider_used/total_ms/**ok**/error/errors/
      ccf_filtered_out/ccf_note），output_schema 只声明了前 3 个。
      最要紧的是 `ok` —— 它是成败的**唯一权威标志**
      （失败时 results 会被塞一条错误条目，长度是 1 不是 0），
      声明里缺它 = 调用方只能靠嗅探 results 猜成败。
    """
    tree = ast.parse(py.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and n.name.endswith("Output"):
            return {m.target.id for m in n.body
                    if isinstance(m, ast.AnnAssign) and isinstance(m.target, ast.Name)}
    return None


def 输出schema字段(y: Path):
    d = yaml.safe_load(y.read_text(encoding="utf-8")) or {}
    return set(((d.get("output_schema") or {}).get("properties") or {}))


def 找漂移(dataclass, schema):
    """→ {"实现有声明无": set, "声明有实现无": set}；空 dict 之外一律给出两个键。"""
    return {
        "实现有声明无": set(dataclass) - set(schema),
        "声明有实现无": set(schema) - set(dataclass),
    }


def _两侧一致的():
    for name in get_skill_modules():
        py = get_skill_file_path(name)
        schema = get_skill_file_path(name, ".yaml")
        if py is None or schema is None:
            continue
        声明 = 输入类字段(py)
        if 声明 is None:
            continue   # 非 dataclass 型：YAML↔签名那条边界是另一件事
        yield name, 声明, schema字段(schema)


@pytest.fixture(scope="module")
def 全部():
    return list(_两侧一致的())


class TestLiveness锚点:
    """先证明检查器本身还活着，再看它的结论。

    少了这一节，本文件坏掉时的表现是「全部通过」——
    和它真正该防的那种情况完全一样，没有任何东西能暴露它。
    """

    def test_两个方向都能扫出来(self):
        漂移 = 找漂移(dataclass={"a", "只有实现有"},
                     schema={"a", "只有声明有"})
        assert 漂移["实现有声明无"] == {"只有实现有"}
        assert 漂移["声明有实现无"] == {"只有声明有"}

    def test_探针本身不会恒真(self):
        """负控：两侧完全一致时必须是空。否则上面那条可能是恒真的。"""
        漂移 = 找漂移(dataclass={"a", "b"}, schema={"a", "b"})
        assert 漂移["实现有声明无"] == set()
        assert 漂移["声明有实现无"] == set()

    def test_锚点里的探针名不出现在真实代码里(self):
        """防止「探针名恰好和真字段重名」让上面两条白测。"""
        全部字段 = set()
        for _, 声明, 规则 in _两侧一致的():
            全部字段 |= 声明 | 规则
        assert "只有实现有" not in 全部字段
        assert "只有声明有" not in 全部字段


class Test双向一致:
    def test_dataclass有的一定在schema里(self, 全部):
        坏 = []
        for 名, 声明, 规则 in 全部:
            漏 = 找漂移(声明, 规则)["实现有声明无"]
            if 漏:
                坏.append(f"{名}: {sorted(漏)}")
        assert not 坏, (
            "这些字段在 dataclass 里、run() 也读，但 input_schema 没写 —— "
            "LLM 规划参数时看不见它们（不是用不了，是没人会想到去用）:\n  "
            + "\n  ".join(坏)
        )

    def test_schema有的一定在dataclass里(self, 全部):
        坏 = []
        for 名, 声明, 规则 in 全部:
            漏 = 找漂移(声明, 规则)["声明有实现无"]
            if 漏:
                坏.append(f"{名}: {sorted(漏)}")
        assert not 坏, (
            "这些字段在 input_schema 里声明了，dataclass 却没有 —— "
            "路由层会把它们静默丢掉:\n  " + "\n  ".join(坏)
        )

    def test_扫到的skill数量不是零(self, 全部):
        """第三道闸：全 0 条 = 匹配逻辑坏了，不是「全仓都一致」。"""
        assert len(全部) >= 20, f"只扫到 {len(全部)} 个 dataclass 型 skill，匹配逻辑可疑"


# ── web_search 的 ok：一条窄守护（2026-10-06） ───────────────────
#
# ⚠⚠ 为什么只守这一个字段，而不是加一个「输出侧全仓双向一致」的判据：
#   我先写了那个全仓判据，它判红 20+ 个 skill。查下去发现是**我的探针错了** ——
#   例如 translate 的 Output dataclass 是 `{metadata, result}` 这层包装，
#   而 yaml 的 output_schema 描述的是 **result 内部**的结构
#   （`{text, source_lang, ...}`）。两层被当一层比，于是全仓假红。
#   ⇒ 输出侧要真正对齐，得先把「哪一层」这个约定定下来，那是项目级决策，
#     不在本轮范围。此处只守住 `ok` 这一个后果最严重的字段：
#     它是成败的唯一权威标志，而失败时 results 里塞的是一条错误条目
#     （长度 1 不是 0），光看 results 永远分不出「搜到 1 条」和「全军覆没」。

@pytest.fixture(scope="module")
def web_search_schema():
    schema = get_skill_file_path("web_search", ".yaml")
    assert schema is not None, "找不到 web_search 技能定义"
    return schema


def test_web_search的输出schema必须声明ok(web_search_schema):
    规则 = 输出schema字段(web_search_schema)
    assert 规则, "web_search.yaml 连 output_schema 都没写 —— 探针路径错了"
    assert "ok" in 规则, (
        "web_search 的 output_schema 里没有 ok —— "
        "失败时 results 里塞的是一条错误条目（长度 1 不是 0），"
        "光看 results 永远分不出「搜到 1 条」和「全军覆没」")


def test_web_search的输出schema必须声明被过滤条数(web_search_schema):
    """`ccf_only` 过滤掉的条数必须报出来，否则「10 条只剩 2 条」会被读成「只搜到 2 篇」。"""
    规则 = 输出schema字段(web_search_schema)
    assert "ccf_filtered_out" in 规则


def test_输出侧探针函数本身不是恒真(web_search_schema):
    """负控：`输出schema字段` 取错了键也会「安静地」返回空集。"""
    implementation = get_skill_file_path("web_search")
    assert implementation is not None, "找不到 web_search 实现"
    assert 输出schema字段(web_search_schema), "应能取到 output_schema 字段"
    assert 输出类字段(implementation), "应能取到 Output dataclass 字段"
