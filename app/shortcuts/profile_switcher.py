"""app.shortcuts.profile_switcher — 快捷切换 Profile。

用户可以在不同 Profile（人格/配置）之间快速切换。
"""
from __future__ import annotations
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROFILE_FILE = Path(__file__).resolve().parents[2] / "data" / "profiles.json"


@dataclass
class Profile:
    """Profile 定义。"""
    id: str
    name: str
    description: str = ""
    config: Dict[str, Any] = field(default_factory=dict)
    is_active: bool = False


class ProfileSwitcher:
    """Profile 切换器。"""

    # 默认 Profile
    DEFAULT_PROFILES = [
        Profile(
            id="default",
            name="默认",
            description="标准科研助手",
            config={"temperature": 0.7, "max_tokens": 4096},
            is_active=True,
        ),
        Profile(
            id="creative",
            name="创意",
            description="更自由的对话风格",
            config={"temperature": 0.9, "max_tokens": 8192},
        ),
        Profile(
            id="precise",
            name="精确",
            description="更严谨的引用核查",
            config={"temperature": 0.3, "max_tokens": 2048},
        ),
    ]

    def __init__(self, profile_file: Optional[Path] = None) -> None:
        self._file = profile_file or PROFILE_FILE
        self._profiles: Dict[str, Profile] = {}
        self._active_profile_id: Optional[str] = None
        self._change_callbacks: List[Callable] = []
        self._ensure_data_dir()
        self._load()

    def _ensure_data_dir(self) -> None:
        """确保数据目录存在。"""
        self._file.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> None:
        """加载 Profile 配置。"""
        # 先加载默认 Profile
        for p in self.DEFAULT_PROFILES:
            self._profiles[p.id] = p

        # 加载用户自定义
        try:
            if self._file.exists():
                data = json.loads(self._file.read_text(encoding="utf-8"))
                for pid, item in data.items():
                    if pid in self._profiles:
                        # 更新已有 Profile
                        self._profiles[pid].name = item.get("name", self._profiles[pid].name)
                        self._profiles[pid].description = item.get("description", self._profiles[pid].description)
                        self._profiles[pid].config = item.get("config", self._profiles[pid].config)
                        self._profiles[pid].is_active = item.get("is_active", False)
                    else:
                        # 新增 Profile
                        self._profiles[pid] = Profile(
                            id=pid,
                            name=item.get("name", pid),
                            description=item.get("description", ""),
                            config=item.get("config", {}),
                            is_active=item.get("is_active", False),
                        )
                    if self._profiles[pid].is_active:
                        self._active_profile_id = pid
        except Exception as e:
            print(f"[profile_switcher] load failed: {e}")

        # 如果没有激活的 Profile，默认激活第一个
        if self._active_profile_id is None and self._profiles:
            self._active_profile_id = "default"
            self._profiles["default"].is_active = True

    def save(self) -> bool:
        """保存 Profile 配置。"""
        data = {}
        for pid, profile in self._profiles.items():
            data[pid] = {
                "name": profile.name,
                "description": profile.description,
                "config": profile.config,
                "is_active": profile.is_active,
            }
        try:
            self._file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except Exception as e:
            print(f"[profile_switcher] save failed: {e}")
            return False

    def get(self, profile_id: str) -> Optional[Profile]:
        """获取 Profile。"""
        return self._profiles.get(profile_id)

    def get_all(self) -> List[Profile]:
        """获取所有 Profile。"""
        return list(self._profiles.values())

    def get_active(self) -> Optional[Profile]:
        """获取当前激活的 Profile。"""
        if self._active_profile_id:
            return self._profiles.get(self._active_profile_id)
        return None

    def switch_to(self, profile_id: str) -> bool:
        """切换到指定 Profile。"""
        if profile_id not in self._profiles:
            return False

        # 取消所有激活状态
        for p in self._profiles.values():
            p.is_active = False

        # 激活目标 Profile
        self._profiles[profile_id].is_active = True
        self._active_profile_id = profile_id
        self.save()
        self._notify_change()
        return True

    def add(self, profile: Profile) -> bool:
        """添加 Profile。"""
        if profile.id in self._profiles:
            return False
        self._profiles[profile.id] = profile
        return self.save()

    def update(self, profile_id: str, name: str = "", description: str = "", config: Optional[Dict[str, Any]] = None) -> bool:
        """更新 Profile。"""
        if profile_id not in self._profiles:
            return False
        if name:
            self._profiles[profile_id].name = name
        if description:
            self._profiles[profile_id].description = description
        if config is not None:
            self._profiles[profile_id].config = config
        return self.save()

    def delete(self, profile_id: str) -> bool:
        """删除 Profile（不能删除默认 Profile）。"""
        if profile_id == "default":
            return False
        if profile_id in self._profiles:
            # 如果删除的是当前激活的，切换到默认
            if self._active_profile_id == profile_id:
                self.switch_to("default")
            del self._profiles[profile_id]
            return self.save()
        return True

    def add_change_callback(self, callback: Callable) -> None:
        """添加变更回调。"""
        self._change_callbacks.append(callback)

    def _notify_change(self) -> None:
        """通知变更。"""
        for callback in self._change_callbacks:
            try:
                callback(self._active_profile_id)
            except Exception as e:
                print(f"[profile_switcher] callback error: {e}")

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（供前端使用）。"""
        return {
            "active": self._active_profile_id,
            "profiles": {
                pid: {
                    "name": p.name,
                    "description": p.description,
                    "config": p.config,
                    "is_active": p.is_active,
                }
                for pid, p in self._profiles.items()
            },
        }

    def cycle_next(self) -> Optional[str]:
        """切换到下一个 Profile。"""
        if not self._profiles:
            return None
        profile_ids = list(self._profiles.keys())
        if not self._active_profile_id or self._active_profile_id not in profile_ids:
            return profile_ids[0] if profile_ids else None
        current_idx = profile_ids.index(self._active_profile_id)
        next_idx = (current_idx + 1) % len(profile_ids)
        next_id = profile_ids[next_idx]
        self.switch_to(next_id)
        return next_id


# 全局实例
_switcher: Optional[ProfileSwitcher] = None


def get_profile_switcher() -> ProfileSwitcher:
    """获取全局 Profile 切换器。"""
    global _switcher
    if _switcher is None:
        _switcher = ProfileSwitcher()
    return _switcher
