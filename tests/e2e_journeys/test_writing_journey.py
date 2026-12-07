"""E2E 旅程测试 - 写作场景。

测试场景：
- 启动应用
- 用户输入"帮我起草一封感谢邮件"
- 验证：email_template skill 被调用
- 用户调整语气"正式一些"
- 验证：tone_adjust skill 被调用
- 输出 diff

说明：这两个 skill 走 `register(router)` 风格，真实入口是
`run(EmailTemplateInput) -> EmailTemplateOutput`，路由挂载时已 `to_dict`。
本文件不再 patch 任何函数（历史上 patch 的 `email_template.generate` /
`tone_adjust.adjust` 从不存在），而是走真实 dispatch。

email_template 的模板只有 meeting-confirm / followup / intro / apology，
没有 thank_you；`followup`（致谢 + 追问进展）语义上最接近感谢信，作为替代。

运行方式：
    pytest tests/e2e_journeys/test_writing_journey.py -v
"""

from __future__ import annotations

import pytest
from dataclasses import asdict


@pytest.fixture
def temp_root(tmp_path):
    """创建临时目录用于测试"""
    return tmp_path


@pytest.fixture
def email_request():
    """「帮我起草一封感谢邮件」对应的真实 EmailTemplateInput。"""
    from skills.office.email_template import EmailTemplateInput

    return EmailTemplateInput(
        template="followup",
        to="zhang@example.edu",
        variables={"recipient": "张老师", "topic": "本项目的实验指导"},
    )


@pytest.fixture
def casual_email_text():
    """待改写为正式语气的口语化正文"""
    return "Hi Bob,\n\nThanks a lot for your help on the parser. Can't wait to ship it.\n\nCheers"


class TestWritingJourney:
    """写作场景测试"""

    @pytest.mark.e2e_journey
    def test_email_template_skill_invoked(self, temp_root, email_request):
        """验证 email_template skill 经路由被真实调用"""
        from skills.router_registry import SkillRouterRegistry

        registry = SkillRouterRegistry()
        registry.scan()

        # 验证 email_template 已注册
        assert "email_template" in registry.list_skills()

        # 真实调用：dispatch → register() 挂的 lambda → run(EmailTemplateInput) → to_dict
        # 必须用**打平**的 kwargs，而不是 {"inp": <dataclass>}：
        # 两个生产调用方传的都是打平形态 —— `/api/skills/run/{name}` 直接把
        # JSON body 交给 dispatch（server.py:304），斜杠命令走
        # `_build_slash_payload`，它构造的也是打平的 key=value（chat.py:375-407，
        # docstring 明说 dispatch 用 `**input_data` 展开）。
        # 实测：`{"inp": ...}` 报「缺少必填参数: template」，打平则正常返回邮件。
        # `asdict` 也正是本仓 dataclass→dict 的惯例（git_diff / git_log /
        # regex_test），产出的嵌套结构与 JSON body 一致。
        result = registry.dispatch("email_template", asdict(email_request))

        assert "error" not in result, result.get("error")
        email = result["result"]
        assert email is not None
        assert email["template"] == "followup"
        assert email["missing"] == [], "required 变量齐了，不该有 missing"
        assert "张老师" in email["subject"] + email["body"]
        assert "{recipient}" not in email["body"], "占位符应被替换"
        assert email["body_char_count"] == len(email["body"])
        assert email["headers"] == {"To": "zhang@example.edu", "Subject": email["subject"]}

    @pytest.mark.e2e_journey
    def test_tone_adjust_skill_invoked(self, temp_root, casual_email_text):
        """验证 tone_adjust skill 被真实调用（casual → formal）"""
        from skills.router_registry import SkillRouterRegistry
        from skills.media.tone_adjust import ToneAdjustInput

        registry = SkillRouterRegistry()
        registry.scan()

        # 验证 tone_adjust 已注册
        assert "tone_adjust" in registry.list_skills()

        # 同上：打平 kwargs（生产调用方的形态），不是 {"inp": dataclass}
        result = registry.dispatch("tone_adjust", asdict(
            ToneAdjustInput(text=casual_email_text, tone="formal")))

        assert "error" not in result, result.get("error")
        adjusted = result["result"]
        assert adjusted is not None
        assert adjusted["tone"] == "formal"
        assert adjusted["ops"], "formal 预设至少应命中一条改写规则"
        assert adjusted["polished"] != casual_email_text
        assert "Dear Bob" in adjusted["polished"]
        assert "Thanks a lot" not in adjusted["polished"]
        assert "cannot wait" in adjusted["polished"]
        assert adjusted["diff"], "应产出 unified diff"
        assert adjusted["changed_char_count"] != 0

    @pytest.mark.e2e_journey
    def test_writing_journey_full_flow(self, temp_root, email_request):
        """完整写作旅程：从起草到调整语气"""
        from skills.office.email_template import run, to_dict
        from skills.router_registry import SkillRouterRegistry
        from skills.media.tone_adjust import ToneAdjustInput
        from memory.short_term import ShortTermMemory

        session_id = "test_writing_session"
        registry = SkillRouterRegistry()
        registry.scan()

        memory = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 1) 用户请求起草感谢邮件
        # 同上：打平 kwargs
        draft_result = registry.dispatch("email_template", asdict(email_request))

        assert "error" not in draft_result, draft_result.get("error")
        draft_email = draft_result["result"]

        # 1b) to_dict 序列化：dispatch 内部走的就是这条路径
        assert to_dict(run(email_request)) == draft_email

        # 2) 存储草稿
        memory.set("current_draft", draft_email)

        # 3) 用户调整语气"正式一些" —— 同上，打平 kwargs
        adjust_result = registry.dispatch("tone_adjust", asdict(
            ToneAdjustInput(text=draft_email["body"], tone="formal")))

        assert "error" not in adjust_result, adjust_result.get("error")
        adjusted = adjust_result["result"]

        # 4) 存储正式版本
        memory.set("formal_draft", {"body": adjusted["polished"], "diff": adjusted["diff"]})

        # 5) 验证结果
        formal = memory.get("formal_draft")
        assert formal is not None
        assert "body" in formal
        assert len(formal["body"]) > 0
        assert formal["body"] == adjusted["polished"]
        assert "--- before" in formal["diff"] and "+++ after:formal" in formal["diff"]

        # 草稿仍在，且和正式版不同
        assert memory.get("current_draft")["body"] == draft_email["body"]
        assert memory.get("current_draft")["body"] != formal["body"]

    @pytest.mark.e2e_journey
    def test_email_template_category(self, temp_root):
        """验证邮件模板分类正确"""
        from skills.router_registry import SkillRouterRegistry

        registry = SkillRouterRegistry()
        registry.scan()

        # 验证 email_template 属于 office 分类
        category = registry.category_for("email_template")
        assert category == "office"

    @pytest.mark.e2e_journey
    def test_tone_adjust_category(self, temp_root):
        """验证语气调整分类正确"""
        from skills.router_registry import SkillRouterRegistry

        registry = SkillRouterRegistry()
        registry.scan()

        # 验证 tone_adjust 属于 media 分类
        category = registry.category_for("tone_adjust")
        assert category == "media"
