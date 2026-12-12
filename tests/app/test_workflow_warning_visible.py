"""Keep the workflow warning contract covered at the engine boundary."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = ROOT / "workflows/engine.py"
TPL = ROOT / "workflows/templates/citation_audit.yaml"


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
        report_summary = next(step for step in run.summary()["steps"] if step["id"] == "report")
        assert report_summary["warning"] == r.warning

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.backend.workflows_api import register_workflow_routes

        app = FastAPI()
        register_workflow_routes(app)
        with TestClient(app) as client:
            response = client.get("/api/workflows/runs")
        assert response.status_code == 200
        saved = next(item for item in response.json()["runs"] if item["run_id"] == run.run_id)
        assert saved["name"] == "citation_audit"
        assert saved["status"] == "partial"
        report_step = next(step for step in saved["steps"] if step["id"] == "report")
        assert report_step["warning"] == report_summary["warning"]
