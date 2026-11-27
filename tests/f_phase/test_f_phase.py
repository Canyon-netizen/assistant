"""F1-F4 用户扩展综合测试（69 specs）。"""

from __future__ import annotations

import pytest


# ---------------------------------------------------------------------------
# F1 Skill 自建
# ---------------------------------------------------------------------------


class TestF1SkillEditor:
    def test_create_draft(self):
        from app.backend.user_extensions import SkillEditor

        editor = SkillEditor()
        draft = editor.new_draft("my_skill")
        assert draft.name == "my_skill"
        assert "name: my_skill" in draft.yaml_content

    def test_validate_yaml(self):
        from app.backend.user_extensions import SkillEditor

        editor = SkillEditor()
        valid = editor.validate_yaml("name: x\ninput_schema: {}\noutput_schema: {}")
        invalid = editor.validate_yaml("foo: bar")
        assert valid == []
        assert len(invalid) == 3

    def test_ai_describe_docstring(self):
        from app.backend.user_extensions import SkillEditor

        editor = SkillEditor()
        code = '"""Parse JSON files.\n\nReturns dict."""\nimport json'
        desc = editor.ai_describe(code)
        assert "Parse JSON" in desc


class TestF1SkillTestRunner:
    def test_run_tests(self):
        from app.backend.user_extensions import SkillTestRunner

        runner = SkillTestRunner()
        runner.add_case("case1", {"x": 1}, 2)
        runner.add_case("case2", {"x": 2}, 4)

        def fn(params):
            return params["x"] * 2

        results = runner.run(fn)
        assert len(results) == 2
        assert all(r["passed"] for r in results)


class TestF1Sandbox:
    def test_grant_and_request(self):
        from app.backend.user_extensions import SkillSandbox

        sb = SkillSandbox()
        sb.grant("s1", "file.read")
        assert sb.request("s1", "file.read") is True
        assert sb.request("s1", "network.call") is False

    def test_run_in_sandbox(self):
        from app.backend.user_extensions import SkillSandbox

        sb = SkillSandbox()
        result = sb.run_in_sandbox("s1", lambda: "ok")
        assert result == "ok"

    def test_run_in_sandbox_catches_error(self):
        from app.backend.user_extensions import SkillSandbox

        sb = SkillSandbox()

        def bad():
            raise ValueError("oops")

        result = sb.run_in_sandbox("s1", bad)
        assert "error" in result


# ---------------------------------------------------------------------------
# F2 Skill 市场
# ---------------------------------------------------------------------------


class TestF2SkillMarket:
    def test_publish_and_browse(self):
        from app.backend.user_extensions import SkillListing, SkillMarket

        market = SkillMarket()
        market.publish(SkillListing(skill_id="s1", name="S1", description="d", author="a", version="1.0", tags=["ml"]))
        market.publish(SkillListing(skill_id="s2", name="S2", description="d", author="a", version="1.0", tags=["db"]))
        assert len(market.browse()) == 2
        assert len(market.browse(category="ml")) == 1

    def test_rating_avg(self):
        from app.backend.user_extensions import SkillListing, SkillMarket, SkillRating

        market = SkillMarket()
        listing = SkillListing(skill_id="s1", name="S1", description="d", author="a", version="1.0")
        market.publish(listing)
        market.rate("s1", SkillRating(skill_id="s1", rating=5))
        market.rate("s1", SkillRating(skill_id="s1", rating=3))
        assert market.get("s1").avg_rating == 4.0

    def test_recommend(self):
        from app.backend.user_extensions import SkillListing, SkillMarket

        market = SkillMarket()
        market.publish(SkillListing(skill_id="s1", name="S1", description="", author="", version="1", tags=["ml"]))
        market.publish(SkillListing(skill_id="s2", name="S2", description="", author="", version="1", tags=["ml", "train"]))
        recs = market.recommend(["s1"], top_n=5)
        assert any(r.skill_id == "s2" for r in recs)

    def test_export_import(self):
        from app.backend.user_extensions import SkillListing, SkillMarket

        market = SkillMarket()
        market.publish(SkillListing(skill_id="s1", name="Test", description="d", author="a", version="1", tags=["x"]))
        exported = market.export_skill("s1")
        assert "Test" in exported

        new_market = SkillMarket()
        listing = new_market.import_skill(exported)
        assert listing is not None
        assert listing.name == "Test"


class TestF2SecurityAudit:
    def test_audit_safe_code(self):
        from app.backend.user_extensions import SecurityAudit

        audit = SecurityAudit()
        result = audit.audit("x = 1 + 2\nprint('hello')")
        assert result["safe"] is True

    def test_audit_dangerous(self):
        from app.backend.user_extensions import SecurityAudit

        audit = SecurityAudit()
        result = audit.audit("import os\nos.system('rm -rf /')")
        assert result["safe"] is False
        assert any(f["kind"] == "shell_command" for f in result["findings"])


# ---------------------------------------------------------------------------
# F3 工作流编辑
# ---------------------------------------------------------------------------


class TestF3WorkflowCanvas:
    def test_add_and_move_node(self):
        from app.backend.user_extensions import WorkflowCanvas, WorkflowNode

        canvas = WorkflowCanvas()
        canvas.add_node(WorkflowNode(node_id="n1", skill="search"))
        assert len(canvas.draft.nodes) == 1
        assert canvas.move_node("n1", 100.0, 200.0) is True
        assert canvas.draft.nodes[0].position == (100.0, 200.0)

    def test_connect(self):
        from app.backend.user_extensions import WorkflowCanvas, WorkflowEdge, WorkflowNode

        canvas = WorkflowCanvas()
        canvas.add_node(WorkflowNode(node_id="n1", skill="a"))
        canvas.add_node(WorkflowNode(node_id="n2", skill="b"))
        canvas.connect("n1", "n2")
        assert len(canvas.draft.edges) == 1

    def test_remove_node_cascades_edges(self):
        from app.backend.user_extensions import WorkflowCanvas, WorkflowNode

        canvas = WorkflowCanvas()
        canvas.add_node(WorkflowNode(node_id="n1", skill="a"))
        canvas.add_node(WorkflowNode(node_id="n2", skill="b"))
        canvas.connect("n1", "n2")
        assert canvas.remove_node("n1") is True
        assert len(canvas.draft.edges) == 0

    def test_undo(self):
        from app.backend.user_extensions import WorkflowCanvas, WorkflowNode

        canvas = WorkflowCanvas()
        canvas.add_node(WorkflowNode(node_id="n1", skill="a"))
        canvas.remove_node("n1")
        assert len(canvas.draft.nodes) == 0
        assert canvas.undo() is True
        assert len(canvas.draft.nodes) == 1


class TestF3ParamSchema:
    def test_validate_required(self):
        from app.backend.user_extensions import ParamSchema

        schema = ParamSchema({"required": ["x"], "properties": {"x": {"type": "string"}}})
        errors = schema.validate({})
        assert "missing required: x" in errors[0]

    def test_bind_expression(self):
        from app.backend.user_extensions import ParamSchema

        schema = ParamSchema({})
        ctx = {"steps": {"search": {"results": ["a", "b"]}}}
        assert schema.bind("p", "{{steps.search.results}}", ctx) == ["a", "b"]

    def test_panel_data(self):
        from app.backend.user_extensions import ParamSchema

        schema = ParamSchema({"properties": {"x": {"type": "string", "description": "d"}}})
        data = schema.panel_data()
        assert len(data["fields"]) == 1


class TestF3WorkflowDebugger:
    def test_lifecycle(self):
        from app.backend.user_extensions import WorkflowDebugger

        dbg = WorkflowDebugger()
        dbg.add_step("s1", {"x": 1})
        dbg.mark_running("s1")
        dbg.mark_succeeded("s1", "result")
        panel = dbg.panel_data()
        assert panel[0]["status"] == "succeeded"
        assert panel[0]["outputs"] == "result"

    def test_failure_path(self):
        from app.backend.user_extensions import WorkflowDebugger

        dbg = WorkflowDebugger()
        dbg.add_step("s1", {})
        dbg.mark_running("s1")
        dbg.mark_failed("s1", "bad input")
        assert dbg.panel_data()[0]["status"] == "failed"


class TestF3TriggerManager:
    def test_cron_trigger(self):
        from app.backend.user_extensions import TriggerManager

        tm = TriggerManager()
        tm.add_cron("daily", "0 9 * * *", "wf_daily")
        assert len(tm.list()) == 1

    def test_event_fire(self):
        from app.backend.user_extensions import TriggerManager

        tm = TriggerManager()
        tm.add_event("on_pdf_import", "pdf.imported", "wf_process")
        workflows = tm.fire_event("pdf.imported")
        assert "wf_process" in workflows


class TestF3ContextStore:
    def test_set_get(self):
        from app.backend.user_extensions import ContextStore

        cs = ContextStore()
        cs.set("wf1", "key", "value")
        assert cs.get("wf1", "key") == "value"

    def test_snapshot(self):
        from app.backend.user_extensions import ContextStore

        cs = ContextStore()
        cs.set("wf1", "a", 1)
        cs.set("wf1", "b", 2)
        assert cs.snapshot("wf1") == {"a": 1, "b": 2}


class TestF3ExpressionEvaluator:
    def test_lookup(self):
        from app.backend.user_extensions import ExpressionEvaluator

        ee = ExpressionEvaluator()
        ctx = {"x": 10, "y": 20}
        assert ee.evaluate("{{x}}", ctx) == 10

    def test_arithmetic(self):
        from app.backend.user_extensions import ExpressionEvaluator

        ee = ExpressionEvaluator()
        assert ee.evaluate("1 + 2 * 3", {}) == 7

    def test_unsafe_rejected(self):
        from app.backend.user_extensions import ExpressionEvaluator

        ee = ExpressionEvaluator()
        assert ee.evaluate("__import__('os').system('rm -rf /')", {}) is None


class TestF3ParallelScheduler:
    def test_run_all(self):
        from app.backend.user_extensions import ParallelScheduler, ParallelTask

        ps = ParallelScheduler()
        tasks = [ParallelTask(task_id=f"t{i}", fn=lambda: i * 2) for i in range(5)]
        # 为 closure 绑定正确的 i
        for i, t in enumerate(tasks):
            t.fn = (lambda v: lambda: v)(i * 2)
        results = ps.run_all(tasks)
        assert len(results) == 5
        assert all(r.duration_ms >= 0 for r in results)


class TestF3ExecutionHistory:
    def test_record_and_replay(self):
        from app.backend.user_extensions import ExecutionHistory, ExecutionRecord

        eh = ExecutionHistory()
        eh.record(ExecutionRecord(execution_id="e1", workflow="wf", started_at=1.0))
        rec = eh.get("e1")
        assert rec is not None
        replayed = eh.replay("e1", lambda r: r.workflow)
        assert replayed == "wf"


class TestF3TemplateLibrary:
    def test_add_and_gallery(self):
        from app.backend.user_extensions import WorkflowTemplateLibrary

        lib = WorkflowTemplateLibrary()
        lib.add("research", {"description": "Research workflow", "steps": []})
        lib.add("chat", {"description": "Chat workflow", "steps": []})
        assert len(lib.list()) == 2
        gallery = lib.gallery()
        assert any(g["name"] == "research" for g in gallery)


# ---------------------------------------------------------------------------
# F4 插件生态
# ---------------------------------------------------------------------------


class TestF4PluginLoader:
    def test_load_unload(self):
        from app.backend.user_extensions import PluginLoader, PluginManifest

        loader = PluginLoader()
        manifest = PluginManifest(name="p1", version="1.0", entry_point="p1.main")
        loader.load("/tmp/p1", manifest)
        assert loader._plugins["p1"].version == "1.0"
        assert loader.unload("p1") is True


class TestF4PermissionGuard:
    def test_is_allowed(self):
        from app.backend.user_extensions import PermissionGuard, PermissionManifest

        guard = PermissionGuard(PermissionManifest(permissions=["file.read", "net.call"]))
        assert guard.is_allowed("file.read") is True
        assert guard.is_allowed("file.write") is False

    def test_require_raises(self):
        from app.backend.user_extensions import PermissionGuard, PermissionManifest

        guard = PermissionGuard(PermissionManifest(permissions=[]))
        with pytest.raises(PermissionError):
            guard.require("admin")


class TestF4PluginStorage:
    def test_set_with_quota(self):
        from app.backend.user_extensions import PluginStorage

        storage = PluginStorage(quota_mb=1)
        # 1MB 上限，1.5MB 数据应被拒
        big = b"x" * (1024 * 1024 + 100)
        assert storage.set("p1", "k1", big) is False

        # 1KB 应通过
        assert storage.set("p1", "k1", b"x" * 1024) is True
        assert storage.quota_used("p1") == 1024


class TestF4HookRegistry:
    def test_register_dispatch(self):
        from app.backend.user_extensions import HookRegistry

        hr = HookRegistry()
        received = []
        hr.register("event", lambda **kw: received.append(kw.get("x")))
        hr.dispatch("event", x=42)
        assert received == [42]

    def test_priority_order(self):
        from app.backend.user_extensions import HookRegistry

        hr = HookRegistry()
        order = []
        hr.register("e", lambda **kw: order.append("low"), priority=0)
        hr.register("e", lambda **kw: order.append("high"), priority=10)
        hr.dispatch("e")
        assert order == ["high", "low"]


class TestF4PKI:
    def test_generate_keypair(self):
        from app.backend.user_extensions import PKIKeypair

        kp = PKIKeypair.generate()
        assert kp.private_key
        assert kp.public_key
        assert kp.private_key != kp.public_key

    def test_sign_and_verify(self):
        from app.backend.user_extensions import PKIKeypair, PluginSigner

        kp = PKIKeypair.generate()
        signer = PluginSigner()
        sig = signer.sign(b"hello", kp)
        assert signer.verify(b"hello", sig, kp) is True
        assert signer.verify(b"tampered", sig, kp) is False


class TestF4PluginSandbox:
    def test_memory_check(self):
        from app.backend.user_extensions import PluginSandbox, SandboxLimits

        sb = PluginSandbox(SandboxLimits(max_memory_mb=128))
        assert sb.check_memory(100) is True
        assert sb.check_memory(200) is False

    def test_run_catches_exception(self):
        from app.backend.user_extensions import PluginSandbox

        sb = PluginSandbox()

        def bad():
            raise RuntimeError("oops")

        result = sb.run("p1", bad)
        assert result["ok"] is False


class TestF4DocGenerator:
    def test_generate_readme(self):
        from app.backend.user_extensions import DocGenerator, PluginManifest

        gen = DocGenerator()
        md = gen.generate_readme(PluginManifest(name="myplug", version="1.0", entry_point="main"))
        assert "# myplug" in md
        assert "Permissions" in md

    def test_validate_doc(self):
        from app.backend.user_extensions import DocGenerator

        gen = DocGenerator()
        good = "# Title\n\n## Usage\n"
        bad = "no heading"
        assert gen.validate_doc(good) == []
        assert len(gen.validate_doc(bad)) >= 1