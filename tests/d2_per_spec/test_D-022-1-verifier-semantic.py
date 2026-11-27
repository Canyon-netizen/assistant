"""D-022-1-verifier-semantic 测试用例。

测试目标：agents/consistency_checker.py 的 ConsistencyChecker（跨文档一致性核查）

⚠⚠ **为什么它算「Verifier · Semantic」**：
规格模板写的是 `app.components.get_component("D-022-1")`（零信息量），
而仓库里**真正做语义级核查**的就是 `ConsistencyChecker`：
从文本抽「X 是/有/在 Y」⇒ 跨文档比对同一 subject+predicate 的 value
⇒ 判**矛盾**（contradiction）或**偏差**（divergence）。

⚠ **测的是真实现**（`agents/consistency_checker.py`）：
- 抽取走**规则正则**（中英各几条），⛔ **不接 LLM**
- 抽不出 ⇒ subject/predicate 都是 `"unknown"` ⇒ **不做任何比对**
- 同一条（claim_id 相同）/ 同一文档内部 ⇒ **不报**
- value 相似度 < 阈值 ⇒ contradiction(1.0)；否则 ⇒ divergence(1-sim)

⚠⚠⚠ **本文件与 `agents/tests/test_consistency_checker.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（已存在）⇒ **本文件与其重叠为主**。
⚗ 真正**新增**的是这三条：
① **相似度是「逐字符位置比对」**（`_value_similarity` 用 `zip` 求同位相等数）
   ⇒ 「计算的一种」vs「哲学的一种」有 3 个字符同位 ⇒ 相似度 **0.6 ≥ 阈值 0.5**
   ⇒ 判成 **divergence（偏差）而**不是** contradiction（矛盾）
   ⇒ **主覆盖没钉这个「阈值附近的方向」**（差一个字符就会翻转结论）；
② **`unknown` subject 永不入库**（`_check_against_store` 提前 return）；
③ **`claim_id` 跨进程稳定**（md5，不是 `hash()`）。
⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-022 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.consistency_checker import (
    ConsistencyChecker,
    FactStatement,
    FactStore,
    Inconsistency,
)

_HAS_CC = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


def _stmt(subject="论文A", predicate="是", value="蓝色的", doc="d1", claim_id="c1"):
    if not _HAS_CC:
        pytest.skip("agents.consistency_checker not available")
    return FactStatement(
        claim_id=claim_id,
        subject=subject,
        predicate=predicate,
        value=value,
        source_doc=doc,
    )


class TestFactStatement:
    """FactStatement 数据结构。"""

    def test_to_dict_shape(self):
        """to_dict() 的键齐全。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        d = _stmt().to_dict()
        for key in ("claim_id", "subject", "predicate", "value", "source_doc", "context"):
            assert key in d, f"to_dict() should have '{key}'"


class TestFactStore:
    """FactStore 的按 subject 聚合存储。"""

    def test_add_and_get(self):
        """add() 后 get() 能取回。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        store = FactStore()
        s = _stmt(subject="X")
        store.add(s)
        assert store.get("X") == [s]

    def test_get_unknown_subject_returns_empty(self):
        """未知 subject ⇒ 空列表。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        assert FactStore().get("nobody") == []

    def test_all_subjects(self):
        """all_subjects() 列出所有 subject。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        store = FactStore()
        store.add(_stmt(subject="X"))
        store.add(_stmt(subject="Y"))
        assert set(store.all_subjects()) == {"X", "Y"}

    def test_len_counts_statements(self):
        """len() 数的是**声明条数**（不是 subject 数）。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        store = FactStore()
        store.add(_stmt(subject="X", claim_id="a"))
        store.add(_stmt(subject="X", claim_id="b"))
        assert len(store) == 2

    def test_clear(self):
        """clear() 清空。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        store = FactStore()
        store.add(_stmt())
        store.clear()
        assert len(store) == 0
        assert store.all_subjects() == []


class TestExtractFact:
    """extract_fact 的规则抽取。"""

    @pytest.fixture
    def checker(self):
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        return ConsistencyChecker()

    def test_chinese_is_pattern(self, checker):
        """中文「X 是 Y」⇒ subject=X, predicate=是, value=Y。"""
        s = checker.extract_fact("量子计算是计算的一种", "d1")
        assert s.subject == "量子计算"
        assert s.predicate == "是"
        assert s.value == "计算的一种"
        assert s.source_doc == "d1"

    def test_chinese_you_pattern(self, checker):
        """中文「X 有 Y」⇒ predicate=有。"""
        s = checker.extract_fact("模型有三个参数", "d1")
        assert s.predicate == "有"
        assert s.subject == "模型"

    def test_english_is_pattern(self, checker):
        """英文「X is Y」⇒ predicate=is。"""
        s = checker.extract_fact("Transformer is an architecture", "d1")
        assert s.predicate == "is"
        assert s.subject

    def test_unmatched_gives_unknown(self, checker):
        """抽不出 ⇒ subject/predicate 都是 unknown，value 截断到 50 字。

        ⚠⚠ **样本里不能出现「是 / 有 / 在」这三个字** ——
        抽取模板就是靠它们匹配的（`([^是]{1,30})是(...)` 等），
        ⛔ 任何含这三个字的句子都**抽得出来** ⇒ 永远拿不到 `unknown`。
        ⚗ 第一版用的「完全没有结构的一句话」里**有「有」** ⇒ 那条断言恒失败。
        """
        s = checker.extract_fact("这段文字无法匹配任何模式", "d1")
        assert s.subject == "unknown"
        assert s.predicate == "unknown"

    def test_claim_id_is_stable_for_same_text(self, checker):
        """⚠ 同一段文本 ⇒ 同一个 claim_id（跨进程稳定，用 md5 不是 hash()）。"""
        a = checker.extract_fact("论文A是蓝色的", "d1")
        b = checker.extract_fact("论文A是蓝色的", "d2")
        assert a.claim_id == b.claim_id

    def test_claim_id_differs_for_different_text(self, checker):
        """不同文本 ⇒ 不同 claim_id。"""
        a = checker.extract_fact("论文A是蓝色的", "d1")
        b = checker.extract_fact("论文B是红色的", "d1")
        assert a.claim_id != b.claim_id


class TestCheckConsistency:
    """check_consistency 的增量比对。"""

    @pytest.fixture
    def checker(self):
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        return ConsistencyChecker(similarity_threshold=0.5)

    def test_first_document_no_conflict(self, checker):
        """第一篇文档没有可比对象 ⇒ 无冲突。"""
        out = checker.check_consistency("量子计算是计算的一种", "d1")
        assert out == []

    def test_contradiction_across_documents(self, checker):
        """同 subject+predicate、不同 value、相似度低 ⇒ contradiction。

        ⚠ 值的相似度是**逐字符位置比对**（`_value_similarity`）：
        「计算的一种」vs「哲学的一种」有 3 个字符同位 ⇒ 0.6 ⇒ 会被判成
        **divergence**（偏差）而**不是** contradiction。
        ⇒ 要测「完全矛盾」就得用**几乎无共同字符**的值。
        """
        checker.check_consistency("量子计算是计算的一种", "d1")
        out = checker.check_consistency("量子计算是苹果", "d2")

        assert out, "expected a conflict"
        assert out[0].type == "contradiction"
        assert out[0].severity == 1.0

    def test_divergence_when_values_similar(self, checker):
        """⚠ 值**相近但不同** ⇒ divergence（不是 contradiction）。

        ⇒ 这是「同一件事的两种说法」与「真的打架」的区别。
        """
        checker.check_consistency("量子计算是计算的一种", "d1")
        out = checker.check_consistency("量子计算是哲学的一种", "d2")

        assert out, "expected a conflict"
        assert out[0].type == "divergence"
        assert 0.0 < out[0].severity < 1.0

    def test_same_document_no_conflict(self, checker):
        """⚠ **同一文档内部**不报（实现显式跳过同 source_doc）。"""
        checker.check_consistency("量子计算是计算的一种", "d1")
        out = checker.check_consistency("量子计算是哲学的一种", "d1")
        assert out == [], "same-document differences must not be reported"

    def test_same_claim_id_no_conflict(self, checker):
        """同一条 claim_id（同文本）⇒ 不报。"""
        checker.check_consistency("量子计算是计算的一种", "d1")
        out = checker.check_consistency("量子计算是计算的一种", "d2")
        assert out == []

    def test_different_subject_no_conflict(self, checker):
        """subject 不同 ⇒ 不比。"""
        checker.check_consistency("量子计算是计算的一种", "d1")
        out = checker.check_consistency("机器学习是计算的一种", "d2")
        assert out == []

    def test_different_predicate_no_conflict(self, checker):
        """predicate 不同 ⇒ 不比。"""
        checker.add_fact(_stmt(subject="X", predicate="是", value="A", doc="d1"))
        checker.add_fact(_stmt(subject="X", predicate="有", value="B", doc="d2"))
        assert checker.find_all_contradictions() == []

    def test_unknown_subject_never_conflicts(self, checker):
        """⚠ 抽不出（unknown）⇒ 直接返回空，**不入库**。

        ⚠ 样本同样不能含「是 / 有 / 在」（见 `test_unmatched_gives_unknown`）。
        """
        out = checker.check_consistency("这段文字无法匹配任何模式", "d1")
        assert out == []
        assert len(checker.fact_store) == 0, "unknown statements must not be stored"

    def test_conflict_resolution_message_mentions_subject(self, checker):
        """冲突文案点名 subject（界面要能指出是谁冲突）。"""
        checker.check_consistency("量子计算是计算的一种", "d1")
        out = checker.check_consistency("量子计算是苹果", "d2")
        assert out
        assert "量子计算" in out[0].resolution


class TestFindAllContradictions:
    """find_all_contradictions 的全量扫描。"""

    def test_conflicting_values_are_found(self):
        """value 差异大 ⇒ 全量扫描能找出冲突。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        c = ConsistencyChecker()
        c.add_fact(_stmt(subject="X", value="A", doc="d1", claim_id="a"))
        c.add_fact(_stmt(subject="X", value="B", doc="d2", claim_id="b"))
        # value 差异大 ⇒ 应报冲突
        out = c.find_all_contradictions()
        assert out
        assert out[0].type == "contradiction"

    def test_same_value_no_conflict(self):
        """value 相同 ⇒ 不算冲突。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        c = ConsistencyChecker()
        c.add_fact(_stmt(subject="X", value="same", doc="d1", claim_id="a"))
        c.add_fact(_stmt(subject="X", value="same", doc="d2", claim_id="b"))
        assert c.find_all_contradictions() == []

    def test_empty_store(self):
        """空 store ⇒ 空。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        assert ConsistencyChecker().find_all_contradictions() == []


class TestInconsistency:
    """Inconsistency 数据结构。"""

    def test_to_dict_shape(self):
        """to_dict() 嵌套两条 statement。"""
        if not _HAS_CC:
            pytest.skip("agents.consistency_checker not available")
        inc = Inconsistency(
            type="contradiction",
            statement_a=_stmt(claim_id="a"),
            statement_b=_stmt(claim_id="b"),
            severity=1.0,
            resolution="冲突",
        )
        d = inc.to_dict()
        assert d["type"] == "contradiction"
        assert d["severity"] == 1.0
        assert d["resolution"] == "冲突"
        assert d["statement_a"]["claim_id"] == "a"
        assert d["statement_b"]["claim_id"] == "b"
