r"""D-031-1-safety-injection 测试用例。

测试目标：`skills/router_extensions.py` 的 `InputValidator`（输入校验 / 可疑注入检测）

⚠ **测的是真实现**（`skills/router_extensions.py`，C4-07）：
- `validate_query(query) -> ValidationResult`（`level` ∈ PASS / WARN / FAIL）
- `sanitize(query) -> str`（清掉危险模式 + strip）
- 默认 5 条拦截模式：`<script[^>]*>` / `javascript:` / `on\w+\s*=` /
  `\{\{.*\}\}`（模板注入）/ `\$\{.*\}\}`

⚠⚠⚴ **本文件与 `skills/tests/test_c4_phase.py` 的分工（别把重复当增量）**

主覆盖 `TestInputValidator`（**7 条**）测到：默认参数 / 自定义 min_length /
自定义 max_length / 空查询 / 正常查询 / 一条危险模式 / `sanitize` 基础行为。

⚗ **本文件补的是主覆盖没碰的那几件事**——
它们恰好是「**实现与它的 docstring / 意图对不上**」的地方：

| 缺口 | 为什么重要 |
|---|---|
| ⚠⚠⚠ **命中多条模式时每条都报**（不是只报第一条） | 主覆盖只测了「命中一条」⇒ 报告的条数语义没被钉住 |
| ⚠⚠⚠ **判定的优先级**：空 → 太短 → 太长 → 模式 → 警告 | 顺序变了会让「太短」的用户**看不到**真正的问题 |
| ⚠⚠⚠ **`block_patterns=[]` 落回 5 条默认模式**（空列表是 falsy）| ⚠ **想「只用自己的规则」的人会拿到相反的结果** |
| ⚠⚠ **`on\w+\s*=` 误伤任何以 "on" 开头的单词** | 例 `"only=5"` 被判 FAIL ⇒ 正常查询被拦 |
| ⚠⚠ **`\{\{.*\}\}` 拦不住跨行的模板注入** | `.` 默认不匹配换行 ⇒ `{{a\nb}}` 逃过检测 |
| ⚠⚠ **`sanitize` 只清开标签，`</script>` 留着** | 模式 `<script[^>]*>` 匹配不到闭合标签 |
| ⚠⚠ **`sanitize` 不查长度** | 可能清出一个**仍然超长**的查询 |
| ⚠ **issue 里报的是模式串，不是用户输入** | 不回显用户内容（安全属性，值得钉住）|
| ⚠ **WARN 的两条警告可以同时出现** | 顺序固定（`very_short` 在前）|
| ⚠ **单字符纯空白是 FAIL 不是 WARN** | 长度检查在空白检查**之前** |
| ⚠⚠⚴ **同名撞车**：`agents/routing_extras.py` 里有**另一个** `InputValidator` | 见文末 `TestSameNameDivergence` |

⚠ **纯内存、无 IO、无网络、无外部依赖** ⇒ 任何环境都能跑。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from skills.router_extensions import InputValidator, ValidationLevel, ValidationResult

# ⚠⚠⚴ **同名撞车**：`agents/routing_extras.py` 里有一个**完全不同的** `InputValidator`
# ⇒ 这里用**别名**导入，避免两个名字在同一个文件里混着。
# ⚗ 那个文件只依赖标准库 ⇒ 导入安全。
from agents.routing_extras import InputValidator as C4ExtraInputValidator

_HAS_VALIDATOR = True  # 保留标记：各用例里的 skip 分支读起来统一


@pytest.fixture
def v():
    """默认配置的校验器。"""
    if not _HAS_VALIDATOR:
        pytest.skip("skills.router_extensions not available")
    return InputValidator()


class TestConstructor:
    """构造与参数校验。"""

    def test_min_length_must_be_at_least_one(self):
        """⚠ `min_length < 1` ⇒ ValueError。"""
        with pytest.raises(ValueError):
            InputValidator(min_length=0)

    def test_max_length_must_not_be_below_min_length(self):
        """⚠ `max_length < min_length` ⇒ ValueError。"""
        with pytest.raises(ValueError):
            InputValidator(min_length=10, max_length=5)

    def test_default_parameters(self):
        """默认 min 2 / max 2000。"""
        v = InputValidator()
        assert v.min_length == 2
        assert v.max_length == 2000

    def test_block_patterns_are_not_shared_between_instances(self):
        """⚠ 两个实例**不共享**同一个 list（不是可变默认参数陷阱）。"""
        v1 = InputValidator()
        v1.block_patterns.append("ZZZ")
        assert "ZZZ" not in InputValidator().block_patterns

    def test_empty_block_patterns_falls_back_to_the_defaults(self):
        """⚠⚠⚠ **传 `block_patterns=[]` 不会关闭拦截，而是落回 5 条默认模式。**

        ⚗ 实现是 `self.block_patterns = block_patterns or [...]`
        ⇒ **空列表是 falsy** ⇒ 取默认。
        ⇒ ⚠ **想「只用自己的规则」的人会拿到完全相反的结果**：
        以为放行了，其实默认 5 条还在生效。
        ✅ 本条钉住当前真实行为。
        """
        only = InputValidator(block_patterns=[])
        assert len(only.block_patterns) == 5
        assert only.validate_query("<script>x</script>").level == ValidationLevel.FAIL

    def test_custom_block_patterns_replace_the_defaults(self):
        """⚠ 给了**非空**自定义列表 ⇒ 默认那 5 条**不生效**。"""
        only = InputValidator(block_patterns=[r"forbidden"])
        assert only.validate_query("forbidden thing").level == ValidationLevel.FAIL
        assert only.validate_query("<script>x</script>").level == ValidationLevel.PASS


class TestValidationResult:
    """ValidationResult 数据结构。"""

    def test_issues_defaults_to_empty_list(self):
        """默认 `issues` 是空列表。"""
        r = ValidationResult(level=ValidationLevel.PASS, message="x")
        assert r.issues == []

    def test_validation_level_values(self):
        """三档取值固定。"""
        assert ValidationLevel.PASS.value == "pass"
        assert ValidationLevel.WARN.value == "warn"
        assert ValidationLevel.FAIL.value == "fail"


class TestPassAndWarn:
    """PASS / WARN 两档。"""

    def test_normal_query_passes(self, v):
        """正常查询 ⇒ PASS，无 issue。"""
        r = v.validate_query("搜索 transformer 论文")
        assert r.level == ValidationLevel.PASS
        assert r.issues == []
        assert r.message == "Query is valid"

    def test_short_but_acceptable_length_is_a_warning(self, v):
        """⚠ 长度落在 `[min_length, 5)` ⇒ **WARN**（不是 FAIL）。"""
        r = v.validate_query("AI")
        assert r.level == ValidationLevel.WARN
        assert r.issues == ["very_short"]

    def test_surrounding_whitespace_is_a_warning(self, v):
        """⚠ 首尾有空白 ⇒ WARN。"""
        r = v.validate_query("  transformer 论文  ")
        assert r.level == ValidationLevel.WARN
        assert r.issues == ["leading_or_trailing_whitespace"]

    def test_both_warnings_can_appear_together(self, v):
        """⚠ 两条警告**可以同时出现**，顺序固定（`very_short` 在前）。"""
        r = v.validate_query(" ab ")
        assert r.level == ValidationLevel.WARN
        assert r.issues == ["very_short", "leading_or_trailing_whitespace"]

    def test_single_space_is_too_short_not_a_warning(self, v):
        """⚠⚠ 长度为 1 的纯空白 ⇒ **FAIL（too_short）**，连 WARN 都到不了。

        ⚗ 长度检查排在空白检查**之前** ⇒ 单空格先被 `too_short` 拦下。
        """
        r = v.validate_query(" ")
        assert r.level == ValidationLevel.FAIL
        assert r.issues == ["too_short"]


class TestFailures:
    """FAIL 的四种成因与它们的优先级。"""

    def test_empty_query_fails(self, v):
        """⚠ 空查询 ⇒ FAIL（`empty_query`）。"""
        r = v.validate_query("")
        assert r.level == ValidationLevel.FAIL
        assert r.issues == ["empty_query"]
        assert r.message == "Query cannot be empty"

    def test_too_short_fails(self, v):
        """⚠ 短于 min_length ⇒ FAIL（`too_short`）。"""
        r = v.validate_query("a")
        assert r.level == ValidationLevel.FAIL
        assert r.issues == ["too_short"]
        assert "min 2" in r.message

    def test_too_long_fails(self, v):
        """⚠ 长于 max_length ⇒ FAIL（`too_long`）。"""
        r = v.validate_query("x" * 2001)
        assert r.level == ValidationLevel.FAIL
        assert r.issues == ["too_long"]
        assert "max 2000" in r.message

    def test_too_short_is_checked_before_blocked_patterns(self, v):
        """⚠⚠ **太短优先于模式**：太短时**看不到**模式问题。"""
        r = v.validate_query("<")
        assert r.issues == ["too_short"], "length check runs before pattern matching"

    def test_too_long_is_checked_before_blocked_patterns(self, v):
        """⚠⚠ **太长优先于模式**。"""
        r = v.validate_query("<script>" + "x" * 2000)
        assert r.issues == ["too_long"], "length check runs before pattern matching"


class TestBlockedPatterns:
    """5 条默认拦截模式。"""

    @pytest.mark.parametrize("query,pattern", [
        ("<script>alert(1)</script>", r"<script[^>]*>"),
        ("javascript:alert(1)", r"javascript:"),
        ("onerror=alert(1)", r"on\w+\s*="),
        ("{{secret}}", r"\{\{.*\}\}"),
        ("${secret}", r"\$\{.*\}"),
    ])
    def test_each_default_pattern_is_blocked(self, v, query, pattern):
        """⚠ 5 条默认模式逐条拦得住，且 issue 里报的是**模式串**。"""
        r = v.validate_query(query)
        assert r.level == ValidationLevel.FAIL
        assert r.issues == ["matched_blocked_pattern:" + pattern]
        assert r.message == "Query contains suspicious patterns"

    def test_all_matching_patterns_are_reported(self, v):
        """⚠⚠⚠ 命中**多条**时**每条都报**（不是只报第一条）。

        ⚗ 实现是 `for pattern in ...: if match: issues.append(...)`
        ⇒ 循环**不 break** ⇒ 命中 N 条就报 N 条。
        ⚠ 界面上「可疑模式」的数量因此**不是 1**。
        """
        r = v.validate_query("{{a}} <script>x</script>")
        assert r.level == ValidationLevel.FAIL
        assert len(r.issues) == 2
        assert set(r.issues) == {
            "matched_blocked_pattern:" + r"<script[^>]*>",
            "matched_blocked_pattern:" + r"\{\{.*\}\}",
        }

    def test_issue_reports_the_pattern_not_the_user_text(self, v):
        """⚠ issue 与 message 里**只有模式串，没有用户输入** ⇒ 不回显用户内容。"""
        r = v.validate_query("<script>SECRET_TOKEN</script>")
        assert "SECRET_TOKEN" not in r.message
        assert not any("SECRET_TOKEN" in i for i in r.issues)

    def test_on_event_pattern_blocks_html_handlers(self, v):
        """`on\\w+\\s*=` 拦得住 `onerror=` 这类 HTML 事件属性。"""
        r = v.validate_query("<img onerror=alert(1) src=x>")
        assert r.level == ValidationLevel.FAIL
        assert any(i.endswith(r"on\w+\s*=") for i in r.issues)

    def test_on_event_pattern_false_positives_on_words_starting_with_on(self, v):
        """⚠⚠⚠ **`on\\w+\\s*=` 会误伤任何以 "on" 开头的单词**。

        ⚗ 模式是 `on` + **至少一个**词字符 + 可选空白 + `=`
        ⇒ `"only=5"` 里的 `"on" + "ly" + "="` **命中**
        ⇒ ⚠ 一条完全正常的查询被判成 FAIL。
        ✅ 本条钉住当前真实行为（将来若收窄了模式，这条会红）。
        """
        r = v.validate_query("only=5")
        assert r.level == ValidationLevel.FAIL
        assert any(i.endswith(r"on\w+\s*=") for i in r.issues)

    def test_bare_on_equals_is_not_blocked(self, v):
        """⚠ 反过来：`"on="` **不拦**（`\\w+` 至少要一个词字符）。

        ⚗ 模式要求 `"on"` 与 `"="` 之间**至少一个**词字符
        ⇒ `"on="` 匹配不上 ⇒ 这条说明模式的真实形状，
        **不是**「on 开头就一定拦」。
        """
        r = v.validate_query("value on=1 here")
        assert r.level == ValidationLevel.PASS

    def test_multiline_template_injection_is_not_blocked(self, v):
        """⚠⚠⚴ **跨行的模板注入逃过检测**。

        ⚗ 模式是 `\\{\\{.*\\}\\}` ⇒ `.` 默认**不匹配换行**
        ⇒ `"{{a\\nb}}"` 这种跨行的模板注入**不被拦**。
        ⚠ 这是**真实的漏网形态**（真实攻击串常常是多行的）。
        ✅ 本条钉住当前真实行为。
        """
        r = v.validate_query("搜索 {{a\nb}} 相关论文")
        assert r.level == ValidationLevel.PASS, (
            "multiline template injection currently slips through"
        )


class TestSanitize:
    """sanitize 的清理行为。"""

    def test_sanitize_removes_the_blocked_pattern(self, v):
        """⚠ 危险模式被清掉。"""
        assert "javascript" not in v.sanitize("javascript:alert(1)")

    def test_sanitize_strips_surrounding_whitespace(self, v):
        """⚠ 清理后 strip。"""
        assert v.sanitize("  hello  ") == "hello"

    def test_sanitize_removes_template_injection(self, v):
        """⚠ 模板注入被清掉（⚠ 中间的双空格**留着** —— 它不折叠空白）。"""
        assert v.sanitize("a {{b}} c") == "a  c"

    def test_sanitize_leaves_the_closing_script_tag(self, v):
        """⚠⚠ **`sanitize` 只清开标签，闭合标签 `</script>` 留着**。

        ⚗ 模式是 `<script[^>]*>` ⇒ 匹配不到 `</script>`
        （前缀是 `<script`，而 `</script>` 是 `</script`）。
        ⇒ ⚠ 「清理后还带半个脚本标签」——**清理并不等于干净**。
        """
        out = v.sanitize("<script>alert(1)</script>")
        assert "<script" not in out
        assert "</script>" in out, "the closing tag is NOT matched by the pattern"

    def test_sanitize_does_not_enforce_the_length_limit(self, v):
        """⚠ `sanitize` **不查长度** ⇒ 可能清出一个仍然超长的查询。"""
        long_q = "x" * 2100
        out = v.sanitize(long_q)
        assert len(out) == 2100
        assert v.validate_query(out).issues == ["too_long"]

    def test_sanitize_is_case_insensitive(self, v):
        """⚠ `sanitize` 用 `re.IGNORECASE` ⇒ 大小写变体的**开标签**也清得掉。

        ⚠⚠ **但闭合标签留着**（同 `test_sanitize_leaves_the_closing_script_tag`）
        ⇒ 这里断的是**开标签**消失，不是「整段干净」。
        """
        out = v.sanitize("<SCRIPT>alert(1)</SCRIPT>")
        assert "<SCRIPT" not in out
        assert "</SCRIPT>" in out, "the closing tag is NOT matched by the pattern"


class TestSameNameDivergence:
    """⚠⚠⚴ **同名撞车**：`agents/routing_extras.py` 里还有**另一个** `InputValidator`。

    ⚗ 两个是**完全独立的实现**（不是别名、不是继承）：
    - `skills/router_extensions.py`（C4-07）⇒ **在 `skills/__init__.py` 里被再导出**
      ⇒ 包级可达；本文件测的是它。
    - `agents/routing_extras.py`（C-039）⇒ ⚠ **零生产调用方**（`agents/` 那个模块
      在仓库的「零引用」监督名单上）。
    ⚠ **同名不同物** ⇒ 引用时必须写全路径，否则读者会以为说的是同一个。
    """

    def test_the_two_validators_have_different_apis(self):
        """⚠ 新版是 `validate_query` → `ValidationResult`；
        ⚠ 老版是 `validate` → `(bool, str)`。"""
        assert hasattr(InputValidator(), "validate_query")
        assert not hasattr(InputValidator(), "validate")
        assert hasattr(C4ExtraInputValidator(), "validate")
        assert not hasattr(C4ExtraInputValidator(), "validate_query")

    def test_only_the_skills_one_is_package_reachable(self):
        """⚠ 只有 `skills.router_extensions` 那版在 `skills/__init__.py` 里被再导出。"""
        import skills

        assert skills.InputValidator is InputValidator

    def test_the_two_validators_disagree_on_a_one_character_query(self):
        """⚠ 新版最短 2 个字符 ⇒ `"a"` 判 FAIL；老版只查「空」⇒ `"a"` 判通过。"""
        assert InputValidator().validate_query("a").level == ValidationLevel.FAIL
        assert C4ExtraInputValidator().validate("a")[0] is True

    def test_the_old_sanitize_is_case_sensitive_while_its_validate_is_not(self):
        """⚠⚠⚴ **老实现的 `sanitize` 大小写敏感，而 `validate` 大小写不敏感**
        ⇒ ⚠ **`validate` 拦下来的东西，`sanitize` 清不掉**。

        ⚗ `validate` 用 `dangerous.lower() in query.lower()`（不分大小写）
        ⚗ `sanitize` 用 `query.replace(dangerous, "")`（**分**大小写）
        ⇒ `"drop table"` 被 validate 拦下，却**原样**留在 sanitize 的输出里。
        ✅ 本条钉住当前真实行为（这是老实现的一处**真缺陷**）。
        """
        old = C4ExtraInputValidator()
        ok, _reason = old.validate("drop table")
        assert ok is False, "the old validate is case-insensitive ⇒ it should block"
        assert old.sanitize("drop table") == "drop table", (
            "the old sanitize is case-sensitive ⇒ it does NOT remove what validate detected"
        )
