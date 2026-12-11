"""守卫：output_schema 声明的键，运行时到底回不回来。

**为什么这一条必须用运行时，不能用静态扫**
----------------------------------------
2026-10-02 先写了个静态版本（找模块里有没有同名字符串字面量），报出 5 个
skill 异常。逐个跑真调用核对后：

- `regex_test` —— **纯假阳性**。实际返回 7 个键，与 schema 逐字一致；
  键名由 `RegexResult.to_dict()` 经**属性访问**生成，源码里从来没有
  「"match_count"」这种字面量。
- `numeric_integrate.abserr` —— **我读错了**。它在 `mode: double`
  路径上真实返回（`numeric_integrate.py:181`），我第一遍只跑了
  expression 模式就判它 stale。
- `paper_review` / `translation_glossary` —— 未能构造出可跑通的调用，
  不下结论（**没验到 ≠ 没问题**）。

真正确认的只有两处：`numeric_integrate.segments`（全仓从未出现）、
`citation_network.rendered`（任何 format 都不返回，实际返回的是
`mermaid` / `dot`）。

⇒ 所以这里只对**能构造出确定调用的纯本地 skill** 建守卫，而且断言写的是
「**声明 ⊆ 实际**」（schema 不得承诺没给的东西），而不是反过来 ——
后者要求不同分支返回完全一样的键集，而同一 skill 不同模式形状本来就不同。

**护栏本身也要能红**：`Test探针` 用一份故意不一致的 schema 证明
比较函数不是恒真。
"""
from __future__ import annotations

import pytest
import yaml

from tests.skill_discovery import get_skill_file_path


def 声明的键(skill: str, 前缀: str = "") -> set:
    schema = get_skill_file_path(skill, ".yaml")
    assert schema is not None, f"找不到 {skill} 技能定义"
    d = yaml.safe_load(schema.read_text(encoding="utf-8")) or {}
    return _摊平(d.get("output_schema") or {}, 前缀)


def _摊平(node, 前缀=""):
    out = set()
    for k, v in ((node or {}).get("properties") or {}).items():
        out.add(前缀 + k)
        out |= _摊平(v, 前缀 + k + ".")
    return out


def 实际的键(obj, 前缀: str = "") -> set:
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(前缀 + str(k))
            out |= 实际的键(v, 前缀 + str(k) + ".")
    return out


def 未兑现(skill: str, 实际对象) -> set:
    """schema 声明了、但这次调用没返回的键。"""
    return 声明的键(skill) - 实际的键(实际对象)


@pytest.mark.skipif(
    __import__("importlib").util.find_spec("scipy") is None,
    reason="未装 scipy，numeric_integrate 走不了真实路径")
class TestNumericIntegrate各模式:
    """四种模式各调一次。

    **契约是「每个声明的键至少在某个模式下会被返回」，不是「每次调用都返回」。**
    这份 schema 描述的是各模式的**并集**，所以逐次断言 `声明 ⊆ 实际`
    必然失败（expression 模式本来就不该有 `abserr`）——
    2026-10-02 我第一遍就是这么写的，四条用例全红，测的却是一个假命题。

    另一个方向的教训同样重要：我第一遍只跑 expression 模式就判 `abserr`
    是死声明，实际它在 double 模式真实返回。**只测一条路就宣称全 schema
    有问题，和只测一条路就说没问题，是同一个错误。**
    """

    @staticmethod
    def _四种模式():
        import skills.math.numeric_integrate as ni
        return {
            "expression": ni.run(expression="x**2", lower="0", upper="1"),
            "samples": ni.run(mode="samples", x=[0, 1, 2, 3], y=[0, 1, 4, 9]),
            "double": ni.run(mode="double", expression="x*y",
                             outer_bounds=("0", "1"), inner_bounds=("0", "1")),
            "fixed_quad": ni.run(expression="x**2", method="fixed_quad"),
        }

    def test_每个声明的键至少在一个模式下出现(self):
        并集 = set()
        for r in self._四种模式().values():
            并集 |= 实际的键(r)
        缺 = 声明的键("numeric_integrate") - 并集
        assert not 缺, f"schema 声明了、四种模式却都没返回：{sorted(缺)}"

    def test_四种模式都真的跑出了结果(self):
        """护栏：上��条的前提是四种模式都跑通。全空的话并集是空集，
        上面的断言会因为「没缺任何键」而假绿。"""
        结果 = self._四种模式()
        assert set(结果) == {"expression", "samples", "double", "fixed_quad"}
        for 名, r in 结果.items():
            assert isinstance(r, dict) and r, f"{名} 模式没返回字典：{r!r}"

    @pytest.mark.parametrize("模式,键", [
        ("samples", "n_points"), ("samples", "step_uniform"),
        ("double", "abserr"), ("fixed_quad", "evaluations"),
        ("expression", "relative_error"),
    ])
    def test_模式专属键确实出现在对应模式里(self, 模式, 键):
        assert 键 in self._四种模式()[模式], \
            f"{模式} 模式应当返回 {键}，实际 {sorted(self._四种模式()[模式])}"

    def test_segments已从schema删除(self):
        """`segments` 全仓从未返回。留着这条是为了钉住「它不在了」——
        将来有人照着某份旧文档加回来，这条会红。"""
        assert "segments" not in 声明的键("numeric_integrate")



class TestCitationNetwork各格式:
    """**必须打桩，否则验不到目标代码。**

    2026-10-02 我第一遍直接 `cn.run(seeds=["10.1000/demo"])`，
    网络被测试闸门拦掉，函数在 `get_paper` 就失败返回了 ——
    **压根没走到 `citation_network.py:341/343` 那两行渲染代码**。
    于是我写下「rendered 在任何 format 都不返回」——
    准确的说法是「在那次运行里没返回」。用一次走不到目标代码的运行
    去证明「那行代码不产生该字段」，是不成立的。

    `get_paper` 是从 `skills.research.semantic_scholar` 局部 import 的，
    所以打桩要打在**那个模块**上，不是本模块。
    """

    @pytest.fixture
    def 打桩(self, monkeypatch):
        import skills.research.semantic_scholar as s2

        def _假get_paper(paper_id, *a, **k):
            return {"paperId": paper_id, "title": "Fake Paper %s" % paper_id,
                    "year": 2024, "citationCount": 3}

        def _假refs(paper_id, *a, **k):
            return [{"paperId": "ref-1", "title": "Ref One", "year": 2023}]

        def _假cites(paper_id, *a, **k):
            return []

        monkeypatch.setattr(s2, "get_paper", _假get_paper)
        monkeypatch.setattr(s2, "get_references", _假refs)
        monkeypatch.setattr(s2, "get_citations", _假cites)

    def _跑(self, fmt):
        import skills.research.citation_network as cn
        return cn.run(seeds=["10.0000/seed"], depth=1, format=fmt)

    def test_打桩后真的取到了节点(self, 打桩):
        """护栏：下面几条的前提是图真的建起来了。
        网络闸门一开就失败的话，断言会因为「没缺键」而假绿。"""
        r = self._跑("json")
        assert r.get("ok_count", 0) >= 1, f"打桩后仍没取到节点，验不到目标代码：{sorted(r)}"

    def test_每个声明的键至少在一个格式下出现(self, 打桩, monkeypatch):
        并集 = set()
        for fmt in ("json", "mermaid", "dot"):
            并集 |= 实际的键(self._跑(fmt))
        # `error` 只在**失败路径**出现（成功时只有 errors，没有 error ——
        # 注释里写明了这个区分）。不跑一次失败路径，schema 里 error 就是
        # 「没兑现」，而它其实兑现得好好的。
        import skills.research.semantic_scholar as s2

        def _炸(*a, **k):
            raise RuntimeError("打桩：故意失败")

        monkeypatch.setattr(s2, "get_paper", _炸)
        并集 |= 实际的键(self._跑("json"))
        assert "error" in 并集, "失败路径应当返回 error"

        缺 = 声明的键("citation_network") - 并集
        assert not 缺, f"schema 声明了、各格式却都没返回：{sorted(缺)}"

    @pytest.mark.parametrize("fmt,键", [("mermaid", "mermaid"), ("dot", "dot")])
    def test_渲染格式返回对应键(self, 打桩, fmt, 键):
        """2026-10-02 修的正是这一处：schema 声明 `rendered`（死），
        实际返回 `mermaid` / `dot`（未声明）。"""
        r = self._跑(fmt)
        assert 键 in r, f"format={fmt} 应当返回 {键}，实际键：{sorted(r)}"
        assert r[键], f"{键} 是空串"

    def test_rendered已从schema删除(self):
        assert "rendered" not in 声明的键("citation_network")



class Test探针:
    """证明比较函数不是恒真 —— 否则上面那些绿灯没有意义。"""

    def test_没兑现的键会被抓出来(self):
        实际 = {"value": 1.0}
        # numeric_integrate 声明里有 n_points，实际没有
        assert "n_points" in 未兑现("numeric_integrate", 实际)

    def test_全给齐时为空(self):
        """负控：把实际对象喂成 schema 声明的并集，必须得到空集。"""
        实际 = {k: None for k in 声明的键("numeric_integrate")}
        assert 未兑现("numeric_integrate", 实际) == set()
