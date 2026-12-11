"""每日扫描的新推荐开关：关闭等价、开启接线与画像保留。"""
import copy
import importlib
import json
import subprocess
import sys
import textwrap
import threading
import time
from datetime import date, timedelta
from functools import partial
from pathlib import Path

import pytest

from app.backend import daily_papers as dp
from skills.research import arxiv_daily as ad


SCAN_ID = "a" * 32
PAPER = {"id": "arxiv:2608.00001v1", "title": "测试论文", "url": "https://arxiv.org/abs/2608.00001v1",
         "authors": ["Author"], "categories": ["cs.LG"], "summary": "论文摘要", "sub": "RL",
         "analysis": {"note": "研究结论", "relevance": "高度相关", "why": "符合方向"},
         "score": 9, "tier": "deep"}


def _scan_time():
    return time.mktime((2026, 8, 18, 12, 0, 0, 0, 0, -1))


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(tmp_path / "arxiv_daily.json"))
    monkeypatch.setattr(dp, "store_path", partial(Path, tmp_path / "daily_papers.json"))
    monkeypatch.setattr(dp.time, "time", _scan_time)


def _save_config(path, config):
    path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")


def _migrated_config(tmp_path):
    from recommend.profiles import migrate
    path = tmp_path / "arxiv_daily.json"
    migrate(path)
    return path, json.loads(path.read_text(encoding="utf-8"))


class _NoPipelineImport:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "recommend.pipeline":
            raise AssertionError("开关关闭时不应导入 recommend.pipeline")
        return None


def _block_pipeline_import(monkeypatch):
    # 其他测试可能已导入过；暂时移除模块和包属性，结束时由 monkeypatch 还原。
    package = importlib.import_module("recommend")
    monkeypatch.delitem(sys.modules, "recommend.pipeline", raising=False)
    monkeypatch.delattr(package, "pipeline", raising=False)
    monkeypatch.setattr(sys, "meta_path", [_NoPipelineImport(), *sys.meta_path])


class _LegacyDigest:
    def __init__(self):
        self.calls = []

    def digest(self, **kwargs):
        assert kwargs["action"] == "digest"
        self.calls.append(kwargs)
        return {"fetched_count": 1, "new_count": 1, "papers": [
            {"arxiv_id": "2608.00001v1", "title": PAPER["title"], "summary": PAPER["summary"],
             "arxiv_url": PAPER["url"], "authors": PAPER["authors"], "categories": PAPER["categories"]}]}


class _AnalysisClient:
    def chat(self, **kwargs):
        return json.dumps([{"title": PAPER["title"], **PAPER["analysis"]}], ensure_ascii=False)


def _stable_result(result):
    return {key: value for key, value in result.items() if key not in ("checked_at", "scan_id")}


@pytest.mark.parametrize("switch", [None, {"enabled": False}, {"enabled": "true"},
                                   {"enabled": 1}, {}, True, "true", []])
@pytest.mark.parametrize("with_model", [False, True])
def test_disabled_switch_with_profiles_matches_plain_legacy_result(tmp_path, monkeypatch, switch, with_model):
    path, profiled = _migrated_config(tmp_path)
    if switch is not None:
        profiled["recommend"] = switch
    _save_config(path, profiled)
    _block_pipeline_import(monkeypatch)
    legacy = _LegacyDigest()
    monkeypatch.setattr(ad, "run", legacy.digest)
    client = _AnalysisClient() if with_model else None
    with_profiles = dp.scan_once(force=True, config_path=str(path), llm_client=client, scan_id=SCAN_ID)
    with_profile_file = dp.load_result()
    first_calls = copy.deepcopy(legacy.calls)
    assert "recommend.pipeline" not in sys.modules
    plain = copy.deepcopy(profiled)
    plain.pop("recommend", None)
    for subscription in plain["subscriptions"].values():
        subscription.pop("profile")
    _save_config(path, plain)
    legacy.calls.clear()
    without_profiles = dp.scan_once(force=True, config_path=str(path), llm_client=client, scan_id="b" * 32)
    assert without_profiles["status"] == with_profiles["status"] == "ok"
    assert len(with_profiles["papers"]) == len(first_calls) == 5
    assert _stable_result(with_profiles) == _stable_result(without_profiles)
    assert _stable_result(with_profile_file) == _stable_result(dp.load_result())
    assert first_calls == legacy.calls
    assert "recommend.pipeline" not in sys.modules


class _Pipeline:
    def __init__(self, failure=None, emit_persisting=False):
        self.calls = []
        self.failure = failure
        self.emit_persisting = emit_persisting
        self.result = {"status": "ok", "reason": "向量腿没跑，只用关键词检索", "how_to": "",
                       "date": "2026-08-17", "checked_at": 0, "scan_id": None,
                       "subs": [{"name": "RL", "new_count": 1}], "papers": [copy.deepcopy(PAPER)],
                       "analysis_status": "ok", "partial": False, "source": "arxiv",
                       "pipeline": "recommend", "recommend_run_id": "fake-run",
                       "vector_leg": {"state": "not_run", "reason": "no_vectors", "lanes_used": 0}}

    def run_day(self, day, **kwargs):
        self.calls.append((day, kwargs))
        if kwargs.get("progress") is not None:
            kwargs["progress"]("analyzing", "测试精排", 1, 1)
            if self.emit_persisting:
                kwargs["progress"]("persisting", "保存推荐运行记录", 1, 1)
        if self.failure is not None:
            raise self.failure
        return copy.deepcopy(self.result)


class _ForbiddenLegacy:
    def fail(self, *args, **kwargs):
        raise AssertionError("新推荐路径不应扫描旧订阅或推进旧 seen")


class _Progress:
    def __init__(self):
        self.events = []

    def tick(self, *args):
        self.events.append(args)


def _enabled_config(tmp_path, switch):
    path, config = _migrated_config(tmp_path)
    config["recommend"] = switch
    config["seen"] = {"RL": ["old-paper"]}
    _save_config(path, config)
    return path


def _fake_pipeline(monkeypatch, fake):
    pipeline = importlib.import_module("recommend.pipeline")
    monkeypatch.setattr(pipeline, "run_day", fake.run_day)
    monkeypatch.setattr(ad, "run", _ForbiddenLegacy().fail)
    monkeypatch.setattr(ad, "_merge_seen", _ForbiddenLegacy().fail)


@pytest.mark.parametrize("switch, budget", [({"enabled": True}, 400000),
                                          ({"enabled": True, "budget_tokens": 12345}, 12345),
                                          ({"enabled": True, "budget_tokens": 0}, 0),
                                          ({"enabled": True, "budget_tokens": 400000}, 400000)])
@pytest.mark.parametrize("emit_persisting", [False, True])
def test_enabled_switch_persists_archives_and_forwards_parameters(tmp_path, monkeypatch, switch, budget, emit_persisting):
    path = _enabled_config(tmp_path, switch)
    original_config = path.read_bytes()
    fake = _Pipeline(emit_persisting=emit_persisting)
    _fake_pipeline(monkeypatch, fake)
    client = object()
    event = threading.Event()
    progress_log = _Progress()
    progress = progress_log.tick
    result = dp.scan_once(force=True, config_path=str(path), llm_client=client, scan_id=SCAN_ID,
                          stop_event=event, progress=progress)
    day, kwargs = fake.calls[0]
    today = time.strftime("%Y-%m-%d", time.localtime(_scan_time()))
    assert day == date.fromisoformat(today) - timedelta(days=1)
    assert kwargs == {"data_dir": tmp_path, "client": client, "budget_tokens": budget,
                      "config_path": path, "notes": False, "stop_event": event, "progress": kwargs["progress"]}
    assert kwargs["client"] is client and kwargs["stop_event"] is event
    assert callable(kwargs["progress"])
    assert progress_log.events == [("analyzing", "测试精排", 1, 1), ("persisting", "", 0, 5)]
    expected = {**fake.result, "date": today, "checked_at": _scan_time(), "scan_id": SCAN_ID}
    assert result == expected
    assert dp.load_result() == expected
    archived = tmp_path / "paper_scan_results" / (SCAN_ID + ".json")
    assert json.loads(archived.read_text(encoding="utf-8")) == expected
    assert dp.alerts_payload()["alerts"] == fake.result["papers"]
    assert path.read_bytes() == original_config
    assert len(fake.calls) == 1


def test_enabled_switch_without_model_persists_error_without_importing_pipeline(tmp_path, monkeypatch):
    path = _enabled_config(tmp_path, {"enabled": True})
    original_config = path.read_bytes()
    _block_pipeline_import(monkeypatch)
    monkeypatch.setattr(ad, "run", _ForbiddenLegacy().fail)
    result = dp.scan_once(force=True, config_path=str(path), llm_client=None, scan_id=SCAN_ID)
    assert result["status"] == "error"
    assert result["reason"] == "新推荐流水线需要模型打分，但没有可用的模型客户端（未配置或探测不通过）"
    assert result["papers"] == []
    assert dp.load_result() == result
    assert "recommend.pipeline" not in sys.modules
    assert path.read_bytes() == original_config


@pytest.mark.parametrize("emit_persisting", [False, True])
def test_pipeline_exception_persists_real_error(tmp_path, monkeypatch, emit_persisting):
    path = _enabled_config(tmp_path, {"enabled": True})
    original_config = path.read_bytes()
    fake = _Pipeline(ValueError("测试精排失败"), emit_persisting=emit_persisting)
    _fake_pipeline(monkeypatch, fake)
    progress = _Progress()
    result = dp.scan_once(force=True, config_path=str(path), llm_client=object(), scan_id=SCAN_ID,
                          progress=progress.tick)
    assert result["status"] == "error"
    assert result["reason"] == "新推荐流水线失败：ValueError: 测试精排失败"
    assert dp.load_result() == result
    assert path.read_bytes() == original_config
    assert [event for event in progress.events if event[0] == "persisting"] == [("persisting", "", 0, 5)]


def test_add_preserves_profile_and_updates_existing_fields(tmp_path):
    path, config = _migrated_config(tmp_path)
    config["subscriptions"]["RL"]["enabled"] = False
    _save_config(path, config)
    profile = copy.deepcopy(config["subscriptions"]["RL"]["profile"])
    result = ad.run(action="add", name="RL", keywords="new keywords", categories=["stat.ML"],
                    max_results=11, config_path=str(path))
    expected = {"name": "RL", "keywords": "new keywords", "categories": ["stat.ML"],
                "max_results": 11, "enabled": False, "profile": profile}
    assert result["subscription"] == expected
    assert ad._load(path)["subscriptions"]["RL"] == expected


def test_add_without_profile_does_not_create_one(tmp_path):
    path = tmp_path / "arxiv_daily.json"
    ad.run(action="add", name="plain", keywords="old", config_path=str(path))
    result = ad.run(action="add", name="plain", keywords="new", categories=["cs.AI"],
                    max_results=7, config_path=str(path))
    assert result["subscription"] == {"name": "plain", "keywords": "new", "categories": ["cs.AI"],
                                       "max_results": 7, "enabled": True}
    assert "profile" not in ad._load(path)["subscriptions"]["plain"]


def _contract_config():
    return {"version": 1, "subscriptions": {
        "topic": {"name": "topic", "keywords": "training", "categories": ["cs.LG"],
                  "max_results": 1, "enabled": True,
                  "profile": {"source": "test", "description": "固定画像", "lanes": []}}}, "seen": {}}


def test_disabled_switch_matches_handwritten_legacy_contract(tmp_path, monkeypatch):
    path = tmp_path / "arxiv_daily.json"
    _save_config(path, _contract_config())
    _block_pipeline_import(monkeypatch)
    legacy = _LegacyDigest()
    progress = _Progress()
    monkeypatch.setattr(ad, "run", legacy.digest)
    result = dp.scan_once(force=True, config_path=str(path), llm_client=_AnalysisClient(),
                          scan_id=SCAN_ID, progress=progress.tick)
    expected = {"status": "ok", "reason": "", "how_to": "", "date": "2026-08-18",
                "checked_at": _scan_time(), "scan_id": SCAN_ID,
                "subs": [{"name": "topic", "keywords": "training", "categories": ["cs.LG"],
                          "new_count": 1, "status": "ok", "fetched": 1}],
                "papers": [{"id": "arxiv:2608.00001v1", "title": "测试论文",
                            "url": "https://arxiv.org/abs/2608.00001v1", "authors": ["Author"],
                            "categories": ["cs.LG"], "summary": "论文摘要", "sub": "topic",
                            "published": None, "version": 1, "reading_depth": "abstract_only",
                            "analysis": {"note": "研究结论", "relevance": "高度相关", "why": "符合方向"}}],
                "analysis_status": "ok", "partial": False, "source": "arxiv"}
    assert result == expected
    assert dp.load_result() == expected
    assert progress.events == [("scanning", "topic", 0, 1), ("analyzing", "topic", 0, 1),
                               ("scanning", "topic", 1, 1), ("persisting", "", 1, 1)]
    assert legacy.calls == [{"action": "digest", "name": "topic", "config_path": str(path),
                             "max_results": 1, "mark_seen": False}]


class _FailSecondLoad:
    def __init__(self, original):
        self.original = original
        self.calls = 0

    def load(self, path):
        self.calls += 1
        if self.calls == 2:
            raise OSError("第二次读取时文件被截断")
        return self.original(path)


class _LegacyReadFailure:
    def digest(self, **kwargs):
        raise OSError("旧路径读取失败")


def _disabled_switch(config_path):
    return None


def test_second_config_read_error_preserves_legacy_error_result(tmp_path, monkeypatch):
    path = tmp_path / "arxiv_daily.json"
    _save_config(path, _contract_config())
    _block_pipeline_import(monkeypatch)
    monkeypatch.setattr(ad, "run", _LegacyReadFailure().digest)
    with monkeypatch.context() as baseline:
        baseline.setattr(dp, "_recommend_switch", _disabled_switch)
        expected = dp.scan_once(force=True, config_path=str(path), scan_id=SCAN_ID)
    modules_before = set(sys.modules)
    reader = _FailSecondLoad(ad._load)
    monkeypatch.setattr(ad, "_load", reader.load)
    result = dp.scan_once(force=True, config_path=str(path), scan_id=SCAN_ID)
    assert reader.calls == 2
    assert result == expected == dp.load_result()
    assert result["status"] == "error"
    assert result["reason"] == "订阅「topic」扫描失败（OSError: 旧路径读取失败）"
    assert "recommend.pipeline" not in sys.modules
    assert not any(name.startswith("recommend") for name in set(sys.modules) - modules_before)


@pytest.mark.parametrize("budget", [-1, "abc", None, True, 1.5])
def test_invalid_budget_persists_error_without_calling_pipeline(tmp_path, monkeypatch, budget):
    path = _enabled_config(tmp_path, {"enabled": True, "budget_tokens": budget})
    fake = _Pipeline()
    _fake_pipeline(monkeypatch, fake)
    result = dp.scan_once(force=True, config_path=str(path), llm_client=object(), scan_id=SCAN_ID)
    assert result["status"] == "error"
    assert result["reason"] == f"推荐配置的 budget_tokens 无效：{budget!r}，须为非负整数"
    assert fake.calls == []
    assert dp.load_result() == result


@pytest.mark.parametrize("source", ["explicit", "environment"])
def test_external_config_path_is_forwarded_to_pipeline(tmp_path, monkeypatch, source):
    original = _enabled_config(tmp_path, {"enabled": True})
    external = tmp_path / "external" / "custom.json"
    external.parent.mkdir()
    external.write_bytes(original.read_bytes())
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data_dir))
    if source == "environment":
        monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(external))
    fake = _Pipeline()
    _fake_pipeline(monkeypatch, fake)
    result = dp.scan_once(force=True, config_path=str(external) if source == "explicit" else None,
                          llm_client=object())
    assert result["status"] == "ok"
    assert fake.calls[0][1]["config_path"] == external
    assert fake.calls[0][1]["data_dir"] == data_dir
    assert not (data_dir / "arxiv_daily.json").exists()


def test_disabled_switch_does_not_import_recommend_in_clean_subprocess(tmp_path):
    path = tmp_path / "arxiv_daily.json"
    _save_config(path, _contract_config())  # 不用 migrate，子进程也不导入任何测试辅助模块。
    script = textwrap.dedent('''\
        import sys
        sys.dont_write_bytecode = True
        sys.path.insert(0, sys.argv[1])
        import os
        os.environ["ASSISTANT_DATA_DIR"] = sys.argv[2]
        os.environ["ARXIV_DAILY_CONFIG"] = sys.argv[3]
        from app.backend import daily_papers
        from skills.research import arxiv_daily

        calls = []
        def fake_digest(**kwargs):
            calls.append(kwargs)
            return {"papers": [], "new_count": 0, "fetched_count": 0}

        arxiv_daily.run = fake_digest
        result = daily_papers.scan_once(force=True, config_path=sys.argv[3])
        assert result["status"] == "no_new", result
        assert len(calls) == 1 and len(result["subs"]) == 1
        assert not any(name.startswith("recommend") for name in sys.modules)
        ''')
    result = subprocess.run([sys.executable, "-I", "-c", script,
                             str(Path(__file__).resolve().parents[2]), str(tmp_path), str(path)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
