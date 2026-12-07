"""方向数据、幂等迁移与旧扫描兼容性。"""
import copy
import json
import re

import pytest

from app.backend.daily_papers import load_subscriptions
from recommend import profiles
from skills.research.arxiv_daily import ConfigCorruptError


TAGS = ["RL", "MAS", "game ai", "self distillation", "intervention"]
CATEGORIES = [
    ["cs.LG", "cs.AI", "cs.RO"], ["cs.MA", "cs.AI", "cs.GT", "cs.LG"],
    ["cs.AI", "cs.LG", "cs.GT"], ["cs.LG", "cs.CV", "cs.CL"],
    ["cs.CL", "cs.LG", "cs.AI"],
]
SOURCE = "daily-paper-reader@a240db4:config.yaml#subscriptions.intent_profiles"


def _write_config(path, config) -> None:
    path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")


def test_d_profiles_contents():
    directions = profiles.load_d_profiles()
    assert [direction["tag"] for direction in directions] == TAGS
    assert [len(direction["lanes"]) for direction in directions] == [4, 8, 7, 4, 3]
    assert [direction["categories"] for direction in directions] == CATEGORIES
    lanes = [lane for direction in directions for lane in direction["lanes"]]
    assert len(lanes) == len({lane["lane_id"] for lane in lanes}) == 26
    translated = []
    for direction in directions:
        counters = {"keyword": 0, "intent": 0}
        intent_seen = False
        for lane in direction["lanes"]:
            kind = lane["kind"]
            counters[kind] += 1
            if kind == "intent":
                intent_seen = True
            else:
                assert not intent_seen
            prefix = "k" if kind == "keyword" else "i"
            assert lane["lane_id"] == f'{direction["tag"]}/{prefix}{counters[kind]}'
            assert lane["query_en"] and not re.search(r"[\u3400-\u9fff]", lane["query_en"])
            assert lane["requirement"] == lane["d"]["query"]
            if "query_en_source" in lane:
                assert lane["query_en_source"] == "translated"
                translated.append(lane["lane_id"])
            else:
                original = lane["d"].get("keyword", lane["d"]["query"])
                if re.search(r"[\u3400-\u9fff]", original):
                    original = lane["d"]["query"]
                assert lane["query_en"] == original
    assert translated == ["RL/i1"]
    assert directions[0]["lanes"][1]["query_en"] == "reinforcement learning recent advances"
    assert directions[-1]["lanes"][0]["requirement"] == "向量空间干预技术方法"


def test_migrate_new_config_and_repeat_without_writing(tmp_path):
    path = tmp_path / "arxiv_daily.json"
    result = profiles.migrate(path)
    assert result == {"config": str(path), "added": TAGS, "updated": [], "unchanged": []}
    config = json.loads(path.read_text(encoding="utf-8"))
    assert list(config["subscriptions"]) == TAGS
    assert config["seen"] == {}
    assert "recommend" not in config
    for direction in profiles.load_d_profiles():
        tag = direction["tag"]
        assert config["subscriptions"][tag] == {
            "name": tag, "keywords": [lane["query_en"] for lane in direction["lanes"]],
            "categories": direction["categories"], "max_results": 5, "enabled": True,
            "profile": {"source": SOURCE, "description": direction["description"],
                        "lanes": direction["lanes"]},
        }
    original = path.read_bytes()
    repeated = profiles.migrate(path)
    assert repeated == {"config": str(path), "added": [], "updated": [], "unchanged": TAGS}
    assert path.read_bytes() == original
    assert not path.with_suffix(".json.bak").exists()
    assert profiles.load_profiles(path) == profiles.load_d_profiles()
    assert profiles.is_enabled(path) is False


def test_existing_subscription_only_gains_profile_and_preserves_other_data(tmp_path):
    path = tmp_path / "daily.json"
    config = {
        "version": 7, "subscriptions": {
            "other": {"name": "other", "keywords": "biology", "enabled": False},
            "RL": {"name": "custom", "keywords": ["custom query"], "enabled": False,
                   "categories": ["stat.ML"], "max_results": 19, "extra": {"x": 2}},
            "MAS": {"profile": {"custom": "keep"}, "keywords": "old", "enabled": False},
        },
        "seen": {"RL": ["2401.00001"], "other": ["2401.00002"]},
        "recommend": {"enabled": True, "extra": "keep"}, "another_key": [1, 2],
    }
    original = copy.deepcopy(config)
    _write_config(path, config)
    result = profiles.migrate(path)
    assert result["updated"] == ["RL"]
    assert result["unchanged"] == ["MAS"]
    assert result["added"] == TAGS[2:]
    saved = json.loads(path.read_text(encoding="utf-8"))
    patched_rl = saved["subscriptions"]["RL"].copy()
    profile = patched_rl.pop("profile")
    assert patched_rl == original["subscriptions"]["RL"]
    assert profile["lanes"] == profiles.load_d_profiles()[0]["lanes"]
    for tag in ("other", "MAS"):
        assert saved["subscriptions"][tag] == original["subscriptions"][tag]
    for key in ("seen", "version", "recommend", "another_key"):
        assert saved[key] == original[key]
    assert profiles.is_enabled(path) is True
    assert [direction["tag"] for direction in profiles.load_profiles(path)] == TAGS[2:]


@pytest.mark.parametrize("raw", [b"{broken", b"[]", b'{"subscriptions": []}',
                                  b'{"seen": []}', b'{"subscriptions":{"RL":null}}'])
def test_corrupt_config_is_not_overwritten(tmp_path, raw):
    path = tmp_path / "broken.json"
    path.write_bytes(raw)
    with pytest.raises(ConfigCorruptError):
        profiles.migrate(path)
    assert path.read_bytes() == raw
    assert not path.with_suffix(".json.bak").exists()


@pytest.mark.parametrize("value, expected", [
    (None, False), (True, False), ("true", False), ({}, False),
    ({"enabled": True}, True), ({"enabled": "true"}, False),
    ({"enabled": 1}, False), ({"enabled": False}, False),
])
def test_recommend_switch_requires_literal_true(tmp_path, value, expected):
    path = tmp_path / "daily.json"
    assert profiles.is_enabled(path) is False
    _write_config(path, {"recommend": value})
    assert profiles.is_enabled(path) is expected


def test_load_profiles_preserves_subscription_order_and_filters(tmp_path):
    path = tmp_path / "daily.json"
    profiles.migrate(path)
    config = json.loads(path.read_text(encoding="utf-8"))
    subs = config["subscriptions"]
    config["subscriptions"] = {"intervention": subs["intervention"], "RL": subs["RL"],
                               "plain": {"enabled": True}, "MAS": subs["MAS"]}
    config["subscriptions"]["RL"]["enabled"] = False
    _write_config(path, config)
    assert [direction["tag"] for direction in profiles.load_profiles(path)] == ["intervention", "MAS"]


def test_migrated_config_is_readable_by_existing_daily_scan(tmp_path):
    path = tmp_path / "daily.json"
    profiles.migrate(path)
    subscriptions = load_subscriptions(str(path))
    assert [subscription["name"] for subscription in subscriptions] == TAGS
    for subscription, direction in zip(subscriptions, profiles.load_d_profiles()):
        assert subscription["keywords"] == [lane["query_en"] for lane in direction["lanes"]]
        assert subscription["categories"] == direction["categories"]
        assert subscription["max_results"] == 5
        assert subscription["enabled"] is True


def test_default_config_uses_existing_path_resolution(tmp_path, monkeypatch):
    path = tmp_path / "custom" / "daily.json"
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(path))
    assert profiles.migrate()["config"] == str(path)
    assert len(profiles.load_profiles()) == 5
