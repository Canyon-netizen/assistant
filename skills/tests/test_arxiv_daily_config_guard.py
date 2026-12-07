r"""arxiv_daily 配置安全性回归测试（A7：配置损坏不得被当成「没有订阅」）。

背景（2026-10-01 实测）：`_load` 原来把 JSON 解析失败也降级成空骨架，于是

    [1 list, 截断的配置] -> {"count": 0, "subscriptions": []}   引擎判 ok
    [2 add 一条新订阅]   -> {"count": 1}                        引擎判 ok
    >>> 磁盘上原有的 a、b 两条订阅和 seen 去重历史全部消失

两步都判 ok，用户看到的是「添加成功，count=1」。降级只能降级成
**如实说明**，不能降级成拿空骨架覆盖用户的真实订阅。

本文件每个用例都断言**可观测后果**（返回值形状 + 磁盘字节），
不是只测新加的内部函数 —— 只测 _load 抛不抛异常的用例，
在「_load 抛了但 run() 没接住」的回退下依然全绿。
"""
from __future__ import annotations

import json

import pytest

from skills.research import arxiv_daily
from skills.research.arxiv_daily import ConfigCorruptError, _load, run

# 真实内容被截断一半（模拟 _save 崩溃 / 断电残留）
_INTACT = json.dumps(
    {
        "version": 1,
        "subscriptions": {
            "a": {"name": "a", "keywords": "alpha", "categories": [], "max_results": 20},
            "b": {"name": "b", "keywords": "beta", "categories": [], "max_results": 20},
        },
        "seen": {"a": ["2401.00001"], "b": ["2401.00002"]},
    },
    ensure_ascii=False,
    indent=2,
)
_TRUNCATED = _INTACT[: len(_INTACT) // 2]
# 另一种崩溃残留：损坏发生在**文件尾部**，订阅与 seen 全文都还在文件里，
# 只是最后几个字节不是合法 JSON（这一份才能直接验证 seen 有没有被清空）
_TAIL_CORRUPT = _INTACT[: -3] + "@@@"


@pytest.fixture
def tmp_config(tmp_path, monkeypatch):
    """每个用例一份隔离的配置路径（与 test_arxiv_daily.py 同名但不共享）。"""
    config_path = tmp_path / "arxiv_daily.json"
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(config_path))
    return config_path


@pytest.fixture
def corrupt_config(tmp_config):
    """一个真实存在、但内容被截断的配置。"""
    tmp_config.write_text(_TRUNCATED, encoding="utf-8")
    return tmp_config


# ── 1. 损坏配置下的四个动作都必须报错且不动文件 ────────────────────────────────


class TestCorruptConfigRefusesWrites:
    def test_list_reports_error_not_empty(self, corrupt_config):
        """list 不能再报 count=0 —— 那正是「看起来你一个订阅都没有」的形状。"""
        result = run(action="list")
        assert "error" in result
        assert "count" not in result
        assert "subscriptions" not in result
        assert "损坏" in result["error"]

    def test_add_refuses_and_does_not_touch_file(self, corrupt_config):
        """add 必须拒绝写入。"""
        before = corrupt_config.read_bytes()
        result = run(action="add", name="c", keywords="gamma")
        assert "error" in result
        assert "损坏" in result["error"]
        assert corrupt_config.read_bytes() == before

    def test_remove_refuses_and_does_not_touch_file(self, corrupt_config):
        before = corrupt_config.read_bytes()
        result = run(action="remove", name="a")
        assert "error" in result
        assert corrupt_config.read_bytes() == before

    def test_digest_refuses_and_does_not_write_seen(self, corrupt_config):
        """digest 也不能在损坏配置上跑（它会回写 seen）。"""
        before = corrupt_config.read_bytes()
        result = run(action="digest", name="a")
        assert "error" in result
        assert "损坏" in result["error"]
        assert corrupt_config.read_bytes() == before

    def test_digest_direct_call_refuses(self, corrupt_config):
        """绕过 run() 直接调 run_digest 也必须拒绝（它是公开入口）。"""
        result = arxiv_daily.run_digest(name="a", config_path=corrupt_config)
        assert "error" in result
        assert "损坏" in result["error"]

    def test_no_stray_tmp_file_left_behind(self, corrupt_config):
        run(action="add", name="c", keywords="gamma")
        assert not corrupt_config.with_suffix(".json.tmp").exists()


# ── 2. 数据没丢：原订阅仍在磁盘上（本次修复的核心断言） ────────────────────────


class TestCorruptConfigKeepsUserData:
    def test_add_does_not_erase_existing_subscriptions(self, corrupt_config):
        """**A7 的核心用例**：损坏配置下 add，原来的订阅必须还在。"""
        run(action="add", name="c", keywords="gamma")

        raw = corrupt_config.read_text(encoding="utf-8")
        # 文件仍是那份截断原文，一个字节都没动
        assert raw == _TRUNCATED
        # 用户原有的两条订阅仍然在文件里
        assert '"a"' in raw and '"b"' in raw

    def test_add_does_not_clear_seen_history(self, tmp_config):
        """seen 去重历史同样不能被清空（清空 = 下次把推过的论文全推一遍）。"""
        tmp_config.write_text(_TAIL_CORRUPT, encoding="utf-8")
        before = tmp_config.read_bytes()

        result = run(action="add", name="c", keywords="gamma")

        assert "error" in result
        raw = tmp_config.read_bytes()
        assert raw == before
        text = raw.decode("utf-8")
        assert "2401.00001" in text and "2401.00002" in text
        assert '"a"' in text and '"b"' in text

    def test_file_bytes_unchanged_after_every_action(self, corrupt_config):
        """list/add/remove/digest 全跑一遍，文件字节必须一字不差。"""
        before = corrupt_config.read_bytes()
        for action in ("list", "add", "remove", "digest"):
            run(action=action, name="c", keywords="gamma")
        assert corrupt_config.read_bytes() == before

    def test_recovers_normally_after_user_repairs_file(self, corrupt_config):
        """用户把文件修好后，一切恢复正常：旧订阅不丢、seen 不丢。"""
        corrupt_config.write_text(_INTACT, encoding="utf-8")
        result = run(action="add", name="c", keywords="gamma")

        assert "error" not in result
        assert result["count"] == 3
        saved = json.loads(corrupt_config.read_text(encoding="utf-8"))
        assert sorted(saved["subscriptions"]) == ["a", "b", "c"]
        assert saved["seen"] == {"a": ["2401.00001"], "b": ["2401.00002"]}


# ── 3. 「真空配置」与「配置损坏」在返回值里必须长得不一样 ──────────────────────


class TestEmptyIsNotCorrupt:
    def test_missing_file_is_still_a_legal_empty_config(self, tmp_config):
        """文件不存在是合法空配置：不能报错，否则首次使用就报错。"""
        result = run(action="list")
        assert "error" not in result
        assert result["count"] == 0
        assert result["subscriptions"] == []

    def test_missing_file_add_works(self, tmp_config):
        result = run(action="add", name="a", keywords="alpha")
        assert "error" not in result
        assert result["count"] == 1

    def test_empty_and_corrupt_shapes_differ(self, tmp_path, tmp_config, corrupt_config):
        """同一个 list 动作，配置缺失与配置损坏必须能被调用方区分。"""
        empty_path = tmp_path / "never_written.json"
        empty = run(action="list", config_path=str(empty_path))
        broken = run(action="list", config_path=str(corrupt_config))
        assert "error" in broken
        assert "error" not in empty
        assert empty["count"] == 0
        # 损坏返回值额外带一个显式标记，方便 UI 提示「请修复配置」
        assert broken.get("config_corrupt") is True


# ── 4. 各种「存在但读不出来」都要走同一条拒绝写入的路 ──────────────────────────


class TestOtherUnreadableConfigs:
    def test_directory_instead_of_file_refuses(self, tmp_path):
        """配置路径指向一个目录：exists() 为真但读不出来。"""
        as_dir = tmp_path / "config.json"
        as_dir.mkdir()
        result = run(action="add", name="a", keywords="alpha", config_path=str(as_dir))
        assert "error" in result
        assert "损坏" in result["error"]
        assert as_dir.is_dir()          # 没被 replace 成文件

    def test_top_level_json_list_refuses(self, tmp_path):
        """合法 JSON 但顶层不是对象 —— 同样不能当空配置覆盖掉。"""
        cfg = tmp_path / "c.json"
        cfg.write_text('["a", "b"]', encoding="utf-8")
        before = cfg.read_bytes()
        result = run(action="add", name="c", keywords="gamma", config_path=str(cfg))
        assert "error" in result
        assert cfg.read_bytes() == before

    def test_empty_file_refuses(self, tmp_path):
        """零字节文件（另一种崩溃残留）也不能被当成「没有订阅」。"""
        cfg = tmp_path / "c.json"
        cfg.write_text("", encoding="utf-8")
        result = run(action="add", name="c", keywords="gamma", config_path=str(cfg))
        assert "error" in result
        assert cfg.read_text(encoding="utf-8") == ""

    def test_load_raises_on_corrupt(self, corrupt_config):
        """_load 本体：损坏即抛错，不再返回空骨架。"""
        with pytest.raises(ConfigCorruptError):
            _load(corrupt_config)

    def test_load_returns_skeleton_when_missing(self, tmp_config):
        """_load 本体：文件不存在仍然是合法空骨架（不抛）。"""
        data = _load(tmp_config)
        assert data == {"version": 1, "subscriptions": {}, "seen": {}}


# ── 5. 覆盖前留备份：任何路径下的最后一道防线 ────────────────────────────────


class TestBackupBeforeOverwrite:
    def test_second_write_creates_bak(self, tmp_config):
        run(action="add", name="a", keywords="alpha")
        run(action="add", name="b", keywords="beta")
        bak = tmp_config.with_name(tmp_config.name + ".bak")
        assert bak.exists()

    def test_bak_holds_previous_version(self, tmp_config):
        run(action="add", name="a", keywords="alpha")
        run(action="add", name="b", keywords="beta")
        bak = json.loads(
            tmp_config.with_name(tmp_config.name + ".bak").read_text(encoding="utf-8"))
        assert list(bak["subscriptions"]) == ["a"]      # 只有上一版
        live = json.loads(tmp_config.read_text(encoding="utf-8"))
        assert sorted(live["subscriptions"]) == ["a", "b"]

    def test_first_write_creates_no_bak(self, tmp_config):
        """没有旧文件可备份时不该凭空造一个空 .bak。"""
        run(action="add", name="a", keywords="alpha")
        assert not tmp_config.with_name(tmp_config.name + ".bak").exists()

    def test_digest_seen_write_also_backs_up(self, tmp_config, tmp_path):
        """digest 回写 seen 同样先备份。"""
        papers = [{"arxiv_id": "2401.00001", "title": "P1", "authors": [],
                   "categories": [], "published": "2024-05-01T00:00:00Z",
                   "arxiv_url": "", "abstract": ""}]

        def runner(*_a, **_kw):
            return papers

        run(action="add", name="rlhf", keywords="RLHF")
        run(action="digest", name="rlhf", out=str(tmp_path / "d.md"),
            today="2024-05-03", arxiv_runner=runner)
        bak = json.loads(
            tmp_config.with_name(tmp_config.name + ".bak").read_text(encoding="utf-8"))
        assert bak["seen"] == {}      # 备份里是回写 seen 之前的版本
        live = json.loads(tmp_config.read_text(encoding="utf-8"))
        assert live["seen"]["rlhf"] == ["2401.00001"]
