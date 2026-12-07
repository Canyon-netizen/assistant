"""迁移 D 的方向画像，沿用每日订阅配置的锁与原子保存。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from skills.research import arxiv_daily


def _d_data() -> dict:
    return json.loads(Path(__file__).with_name("d_profiles.json").read_text(encoding="utf-8"))


def load_d_profiles() -> list[dict]:
    return _d_data()["profiles"]


def migrate(config_path=None) -> dict:
    """只新增订阅或补缺失的 profile；无变化时不写文件。"""
    path = arxiv_daily._config_path(config_path)
    data = _d_data()
    result = {"config": str(path), "added": [], "updated": [], "unchanged": []}
    with arxiv_daily._CONFIG_LOCK:
        config = arxiv_daily._load(path)
        subscriptions = config["subscriptions"]
        for direction in data["profiles"]:
            tag = direction["tag"]
            profile = {"source": data["source"], "description": direction["description"],
                       "lanes": direction["lanes"]}
            if tag not in subscriptions:
                subscriptions[tag] = {
                    "name": tag, "keywords": [lane["query_en"] for lane in direction["lanes"]],
                    "categories": direction["categories"], "max_results": 5,
                    "enabled": True, "profile": profile,
                }
                result["added"].append(tag)
            else:
                subscription = subscriptions[tag]
                if not isinstance(subscription, dict):
                    raise arxiv_daily.ConfigCorruptError(f"订阅 {tag} 须为对象")
                if "profile" not in subscription:
                    subscription["profile"] = profile
                    result["updated"].append(tag)
                else:
                    result["unchanged"].append(tag)
        if result["added"] or result["updated"]:
            arxiv_daily._save(path, config)
    return result


def load_profiles(config_path=None) -> list[dict]:
    """按订阅顺序返回启用的方向；缺省 enabled 与旧扫描一样视为启用。"""
    if config_path is None and not os.environ.get('ARXIV_DAILY_CONFIG'):
        from core.directions import active_profiles
        profiles = active_profiles()
        if profiles:
            return [{key: profile[key] for key in ('tag','description','categories','lanes')}
                    for profile in profiles]
    with arxiv_daily._CONFIG_LOCK:
        config = arxiv_daily._load(arxiv_daily._config_path(config_path))
    profiles = []
    for tag, subscription in config["subscriptions"].items():
        if not isinstance(subscription, dict):
            raise arxiv_daily.ConfigCorruptError(f"订阅 {tag} 须为对象")
        if subscription.get("enabled", True) is not True or "profile" not in subscription:
            continue
        profile = subscription["profile"]
        if not isinstance(profile, dict):
            raise arxiv_daily.ConfigCorruptError(f"订阅 {tag} 的 profile 须为对象")
        profiles.append({"tag": tag, "description": profile["description"],
                         "categories": subscription.get("categories", []),
                         "lanes": profile["lanes"]})
    return profiles


def is_enabled(config_path=None) -> bool:
    with arxiv_daily._CONFIG_LOCK:
        config = arxiv_daily._load(arxiv_daily._config_path(config_path))
    recommend = config.get("recommend")
    return isinstance(recommend, dict) and recommend.get("enabled") is True


def cli() -> None:
    parser = argparse.ArgumentParser(description="迁移 D 的研究方向到每日订阅配置")
    commands = parser.add_subparsers(dest="command", required=True)
    migration = commands.add_parser("migrate")
    migration.add_argument("--config")
    args = parser.parse_args()
    print(json.dumps(migrate(args.config), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    cli()
