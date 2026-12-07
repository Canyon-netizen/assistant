"""app.backend.profile — 多 Profile 管理 (A-026-1) + 配置隔离 (A-027-1)

用户可能有多个使用场景（写论文 / 做实验 / 读文献），每个场景需要一套不同的
配置（模型、主题、参数）。Profile 把一整套设置快照存成一个 JSON 文件，
切换时把快照写回当前 config，实现"场景一键切换"。

存储布局：
    memory_store/profiles/
        default.json          # 内置 Profile，不可删除
        mythesis.json
        .active_profile       # 纯文本，记录当前激活的 Profile 名
    memory_store/current_profile   # A-027：同一信息的纯文本副本（需求指定路径）

Profile 文件结构（A-027）：
    {
      "name": "mythesis",
      "schema_version": 1,
      "created_at": "2026-09-20T19:00:00",
      "updated_at": "2026-09-20T19:30:00",
      "general": {...},   # 与 config.config.general 同构
      "llm":     {...}    # 与 config.config.llm 同构（provider/model/base_url/api_key/...）
    }

A-027 的隔离保证：
    1. 每个 Profile 的 general / llm 各自完整存一份，切换时**先复位到模型默认值
       再套用**，所以上一个 Profile 的 api_key / base_url 不会残留到下一个。
    2. config 是模块级单例，切换只逐字段 setattr，绝不替换 config.llm 对象，
       其他模块持有的引用始终有效。

约定（与 A-013 profile.js 对齐）：
    GET  /profile/list    → 返回**裸数组** [{"name","active","created_at",...}]
                            （A-013 前端直接 .map() 使用，不能包一层对象）
    POST /profile/create  body {"name": "..."}
    POST /profile/save    body {"name": "...", "settings": {...}}（A-027，可选）
    POST /profile/switch  body {"name": "..."}
    POST /profile/delete  body {"name": "..."}
    POST /profile/rename  body {"name": "...", "new_name": "..."}
    GET  /profile/active  → {"active": "...", "is_default": bool}
    GET  /profile/current → 当前 Profile 名（A-027，在 server.py 注册）

    成功：{"status": "ok", "ok": true, ...}
    失败：HTTP 400 + {"status": "error", "ok": false, "error": "中文原因"}
          （前端既能靠 resp.ok 判断，也能靠 data.status 判断）

降级：文件系统异常 / 配置模块不可用时，本模块所有操作都不抛异常，
      只返回错误信息，绝不影响 app 启动（server.py 里还有一层 _try 兜底）。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import json
import os
import re
import tempfile
import threading
import time
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

# ────────────────────────── 常量 ──────────────────────────

from core.paths import data_root
import logging
logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parents[2]
PROFILES_DIR = data_root() / "profiles"
ACTIVE_MARKER = PROFILES_DIR / ".active_profile"

DEFAULT_PROFILE = "default"
MAX_NAME_LEN = 32

# 只允许字母 / 数字 / 下划线 / 连字符（防目录穿越、防特殊字符）
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_SCHEMA_VERSION = 1

# A-027：当前激活 Profile 的**纯文本**标记（需求指定路径 memory_store/current_profile）。
# 与 PROFILES_DIR/.active_profile 内容一致，两份都写，读取时前者优先。
CURRENT_MARKER = data_root() / "current_profile"

# A-027：切换前是否把"当前设置"回写旧 Profile。
# 打开后：改了设置 → 切走 → 再切回来，改动仍在（每个场景真正独立且可累积）。
SYNC_OUTGOING_ON_SWITCH = True

# 降级用：config 模块不可用时的字段归属表（正常路径由模型实例推导，见 _group_field_names）
_GENERAL_FIELDS = frozenset(
    {
        "theme",
        "font_size",
        "font_family",
        "accent_color",
        "language",
        "auto_start",
        "minimize_to_tray",
        "chat_send_during_stream",
    }
)
_LLM_FIELDS = frozenset(
    {
        "provider",
        "ollama_model",
        "llm_base_url",
        "llm_api_key",
        "llm_model",
        "temperature",
        "top_p",
        "max_tokens",
    }
)


# ────────────────────────── 小工具 ──────────────────────────


def deep_merge(base: Any, update: Any) -> Dict[str, Any]:
    """递归合并两个 dict（A-027）。

    update 覆盖 base；两边同为 dict 时递归（所以 Profile 里没提到的键会保留原值，
    提到的键（含 ""/None/0）会被覆盖）。非 dict 入参一律降级为空 dict，
    绝不抛异常。
    """
    if not isinstance(base, dict):
        base = {}
    if not isinstance(update, dict):
        return dict(base)
    result: Dict[str, Any] = dict(base)
    for key, value in update.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _group_field_names() -> Dict[str, frozenset]:
    """取 general / llm 两个配置组的字段名集合（用于把扁平设置归类）。

    优先从 config 的模型实例推导；config 不可用时回落到内置字段表。
    """
    try:
        from app.backend import config as cfg_mod

        out: Dict[str, frozenset] = {}
        for group, fallback in (("general", _GENERAL_FIELDS), ("llm", _LLM_FIELDS)):
            try:
                names = frozenset(_as_dict(type(getattr(cfg_mod.config, group))()).keys())
                out[group] = names or fallback
            except Exception:
                out[group] = fallback
        return out
    except Exception:
        return {"general": _GENERAL_FIELDS, "llm": _LLM_FIELDS}


def _normalize_groups(config: Any) -> Dict[str, Dict[str, Any]]:
    """把"任意形状"的设置输入整成 {"general": {...}, "llm": {...}}。

    支持两种写法（前端两种都可能传）：
      - 嵌套：{"general": {...}, "llm": {...}}
      - 扁平：{"theme": "dark", "llm_api_key": "sk-..."} → 按字段归属自动分组
    空组不出现在返回值里（避免 deep_merge 用空 dict 覆盖已有配置）。
    """
    groups: Dict[str, Dict[str, Any]] = {"general": {}, "llm": {}}
    if not isinstance(config, dict):
        return {}

    # 1) 嵌套形式
    for group in ("general", "llm"):
        value = config.get(group)
        if isinstance(value, dict):
            groups[group].update(value)

    # 2) 扁平形式：按字段归属分类
    fields = _group_field_names()
    meta_keys = {"general", "llm", "name", "schema_version", "created_at", "updated_at"}
    for key, value in config.items():
        if key in meta_keys:
            continue
        if key in fields.get("general", ()):
            groups["general"][key] = value
        elif key in fields.get("llm", ()):
            groups["llm"][key] = value

    return {group: data for group, data in groups.items() if data}


def validate_profile_name(name: Any) -> Tuple[bool, str]:
    """校验 Profile 名。返回 (是否合法, 中文错误信息)。"""
    if not isinstance(name, str):
        return False, "Profile 名称必须是字符串"
    name = name.strip()
    if not name:
        return False, "Profile 名称不能为空"
    if len(name) > MAX_NAME_LEN:
        return False, f"Profile 名称不能超过 {MAX_NAME_LEN} 个字符"
    if not NAME_RE.match(name):
        return False, "Profile 名称只能包含字母、数字、下划线、连字符（不含空格）"
    return True, ""


def _as_dict(model: Any) -> Dict[str, Any]:
    """兼容 pydantic / dataclass 两种配置模型。"""
    if model is None:
        return {}
    if hasattr(model, "model_dump"):
        return model.model_dump()
    if hasattr(model, "dict"):
        return model.dict()
    import dataclasses

    if dataclasses.is_dataclass(model):
        return dataclasses.asdict(model)
    try:
        return dict(model)
    except Exception:
        return {}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _snapshot_current_settings() -> Dict[str, Any]:
    """把当前 config 拍成快照（general + llm 两组）。失败则返回空组。"""
    try:
        from app.backend import config as cfg_mod

        cfg = cfg_mod.config
        return {
            "general": _as_dict(getattr(cfg, "general", None)),
            "llm": _as_dict(getattr(cfg, "llm", None)),
        }
    except Exception:
        return {"general": {}, "llm": {}}


def _mask_profile_secrets(profile: Dict[str, Any]) -> Dict[str, Any]:
    """只对 HTTP 返回的副本打码，磁盘快照和运行时继续使用原值。"""
    from app.backend import config as cfg_mod

    public = cfg_mod.mask_secrets(deepcopy(profile))
    if isinstance(public.get("llm"), dict):
        public["llm"] = cfg_mod.mask_secrets(public["llm"])
    return public


def _model_identity(llm: Any) -> Tuple[str, str]:
    """复用生成端的 provider/model 解析；不连接后端，不暴露密钥或地址。"""
    if not isinstance(llm, dict) or not llm:
        return "", ""
    from app.backend.llm_runtime import LLMTarget

    target = LLMTarget.from_settings(llm)
    return target.provider, target.model


def _reset_group(target: Any) -> int:
    """把配置组恢复成模型默认值（逐字段 setattr，不替换对象本身）。返回复位键数。

    A-027 隔离的关键一步：切换 Profile 时"先复位、再套用"，
    这样"上一个 Profile 有、本 Profile 没有"的字段（典型：llm_api_key /
    llm_base_url）会被清回默认值，而不是残留成上一个场景的值。
    """
    try:
        fresh = type(target)()
    except Exception:
        return 0
    reset = 0
    for key, value in _as_dict(fresh).items():
        if not hasattr(target, key):
            continue
        try:
            setattr(target, key, value)
            reset += 1
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/profile.py:259: %s", _exc)
    return reset


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件 + fsync + os.replace，避免半截激活标记文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _apply_to_current_config(profile: Dict[str, Any], reset: bool = True, *, strict: bool = False) -> int:
    """把 Profile 快照写回当前 config 并落盘，返回写入的键数。

    持 ``config._CONFIG_LOCK`` 并以原子引用替换发布 ``config.llm``，
    避免并发读取看到半更新的 provider/base_url/api_key 组合或跨源密钥串用。
    """
    try:
        from app.backend import config as cfg_mod

        with cfg_mod._CONFIG_LOCK:
            cfg = cfg_mod.config
            applied = 0
            old_llm = getattr(cfg, "llm", None)
            candidate_llm = None
            llm_changed = False

            if old_llm is not None:
                llm_data = profile.get("llm") or {}
                if not isinstance(llm_data, dict):
                    llm_data = {}
                if reset:
                    try:
                        candidate_llm = type(old_llm)()
                    except Exception as exc:
                        raise RuntimeError("无法复位 LLM 配置默认值") from exc
                    llm_changed = True
                else:
                    candidate_llm = deepcopy(old_llm)

                secret_fields = getattr(cfg_mod, "_SECRET_FIELDS", frozenset({"llm_api_key"}))
                key_val = llm_data.get("llm_api_key")
                key_explicitly_set = isinstance(key_val, str) and not cfg_mod.is_masked(key_val)
                for key, value in llm_data.items():
                    if not hasattr(candidate_llm, key):
                        continue
                    if key in secret_fields and cfg_mod.is_masked(value):
                        continue
                    try:
                        setattr(candidate_llm, key, value)
                        applied += 1
                        llm_changed = True
                    except Exception as _exc:
                        logger.debug("Ignored error in app/backend/profile.py:292: %s", _exc)
                if not reset:
                    cfg_mod._assert_llm_secret_origin_isolated(
                        old_llm, candidate_llm, key_explicitly_set=key_explicitly_set,
                    )

            old_general = getattr(cfg, "general", None)
            general_snapshot = _as_dict(old_general) if old_general is not None else {}
            if old_general is not None:
                gen_data = profile.get("general") or {}
                if not isinstance(gen_data, dict):
                    gen_data = {}
                if reset:
                    if _reset_group(old_general) == 0 and general_snapshot:
                        raise RuntimeError("无法复位通用配置默认值")
                for key, value in gen_data.items():
                    if hasattr(old_general, key):
                        try:
                            setattr(old_general, key, value)
                            applied += 1
                        except Exception as _exc:
                            logger.debug("Ignored error in app/backend/profile.py:292: %s", _exc)

            if candidate_llm is not None and llm_changed:
                cfg.llm = candidate_llm

            if applied or (reset and llm_changed):
                if cfg_mod.save_config() is False:
                    if old_llm is not None and llm_changed:
                        cfg.llm = old_llm
                    if old_general is not None:
                        for key, value in general_snapshot.items():
                            if hasattr(old_general, key):
                                setattr(old_general, key, value)
                    if strict:
                        raise OSError("配置落盘失败")
                    return 0
            return applied
    except ValueError:
        raise
    except Exception as e:
        if strict:
            raise
        logger.warning("[profile] 应用配置失败（忽略）: %s", type(e).__name__)
        return 0


# ────────────────────────── ProfileManager ──────────────────────────


class ProfileManager:
    """Profile 的增删改查 + 切换。

    所有方法都不抛异常：文件系统异常统一转成 (False, 错误信息)。
    """

    def __init__(self, root: Optional[Path] = None):
        self._lock = threading.RLock()
        self.dir: Path = Path(root) if root is not None else PROFILES_DIR
        self.marker: Path = self.dir / ".active_profile"
        self.active_name: str = DEFAULT_PROFILE
        self._ensure_dir()
        self.active_name = self._read_active() or DEFAULT_PROFILE
        self._ensure_default()

    # ── 目录 / 文件 ──

    def _ensure_dir(self) -> bool:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            return self.dir.exists()
        except Exception as e:
            print(f"[profile] 无法创建 Profile 目录 {self.dir}: {type(e).__name__}: {e}")
            return False

    def _path(self, name: str) -> Path:
        ok, msg = validate_profile_name(name)
        if not ok:
            raise ValueError(msg)
        root = str(self.dir.resolve())
        candidate = os.path.normpath(os.path.join(root, f"{name.strip()}.json"))
        if not candidate.startswith(root + os.sep):
            raise ValueError("Profile 路径越界")
        return Path(candidate)

    def exists(self, name: str) -> bool:
        try:
            return self._path(name).is_file()
        except Exception:
            return False

    def _read_json(self, path: Path) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _write_json(self, path: Path, data: Dict[str, Any]) -> bool:
        """先写临时文件再替换，避免半截文件。"""
        tmp = path.with_suffix(".json.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            tmp.replace(path)
            return True
        except Exception as e:
            print(f"[profile] 写入失败 {path}: {type(e).__name__}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    # ── 激活态标记 ──

    def _read_active(self) -> Optional[str]:
        """读当前激活 Profile 名：.active_profile 优先，其次 memory_store/current_profile。"""
        with self._lock:
            for path in (self.marker, CURRENT_MARKER):
                try:
                    if path.is_file():
                        name = path.read_text(encoding="utf-8").strip()
                        if name:
                            return name
                except Exception as _exc:
                    logger.debug("Skipped item after error in app/backend/profile.py:373: %s", _exc)
                    continue
            return None

    def _write_active(self, name: str) -> None:
        """原子记录当前激活 Profile（两份纯文本标记，任一失败都不影响切换）。"""
        with self._lock:
            self.active_name = name
            for path in (self.marker, CURRENT_MARKER):
                try:
                    _atomic_write_text(path, name)
                except Exception as e:
                    logger.warning("[profile] 记录激活 Profile 失败 %s（忽略）: %s", path, type(e).__name__)

    # ── 默认 Profile ──

    def _ensure_default(self) -> None:
        """保证 default Profile 始终存在（首次启动时用当前设置建一个）。"""
        if self.exists(DEFAULT_PROFILE):
            return
        snap = _snapshot_current_settings()
        self._write_json(
            self._path(DEFAULT_PROFILE),
            {
                "name": DEFAULT_PROFILE,
                "schema_version": _SCHEMA_VERSION,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
                "general": snap.get("general", {}),
                "llm": snap.get("llm", {}),
            },
        )
        if not self._read_active():
            self._write_active(DEFAULT_PROFILE)

    # ── 查询 ──

    def _iter_names(self) -> List[str]:
        """列出磁盘上所有合法 Profile 名（跳过隐藏文件与临时文件）。"""
        if not self.dir.exists():
            return []
        names: List[str] = []
        try:
            for p in self.dir.glob("*.json"):
                stem = p.stem
                if stem.startswith(".") or stem.endswith(".tmp"):
                    continue
                ok, _ = validate_profile_name(stem)
                if ok:
                    names.append(stem)
        except Exception as e:
            print(f"[profile] 列举失败: {type(e).__name__}: {e}")
        # default 永远排第一，其余按字母序
        names = sorted(set(names))
        if DEFAULT_PROFILE in names:
            names.remove(DEFAULT_PROFILE)
            names.insert(0, DEFAULT_PROFILE)
        return names

    def list_profiles(self) -> List[Dict[str, Any]]:
        """返回 Profile 元信息列表（A-013 前端期望裸数组）。"""
        out: List[Dict[str, Any]] = []
        for name in self._iter_names():
            meta: Dict[str, Any] = {"name": name}
            data = self._read_json(self._path(name))
            if data:
                meta["created_at"] = data.get("created_at", "")
                meta["updated_at"] = data.get("updated_at", "")
                llm = data.get("llm") or {}
                meta["provider"], meta["model"] = _model_identity(llm)
                meta["model_basis"] = "profile_snapshot"
            meta["is_default"] = name == DEFAULT_PROFILE
            meta["active"] = name == self.active_name
            out.append(meta)
        return out

    def get_profile(self, name: str) -> Optional[Dict[str, Any]]:
        if not self.exists(name):
            return None
        return self._read_json(self._path(name))

    def load_profile(self, name: str) -> Optional[Dict[str, Any]]:
        """load_profile 是 get_profile 的别名（A-027 规格用这个名字）。"""
        ok, _ = validate_profile_name(name)
        if not ok:
            return None
        return self.get_profile(str(name).strip())

    def current_profile(self) -> str:
        """当前激活的 Profile 名（以磁盘标记为准，兜底 default）。

        读盘而不是只信内存：外部（或手工）改了标记文件也能立刻反映出来。
        """
        disk = self._read_active()
        if disk:
            if self.exists(disk):
                self.active_name = disk
            elif disk == DEFAULT_PROFILE:
                self._ensure_default()
                self.active_name = DEFAULT_PROFILE
        if not self.exists(self.active_name):
            self._ensure_default()
            self.active_name = DEFAULT_PROFILE
        return self.active_name

    def current_profile_info(self) -> Dict[str, Any]:
        """读取当前配置模型与档案快照模型，分别展示；不保存或套用档案。"""
        name = self.current_profile()
        data = self.get_profile(name) or {}
        llm = data.get("llm") if isinstance(data.get("llm"), dict) else {}
        _, profile_model = _model_identity(llm)
        current = _snapshot_current_settings().get("llm")
        provider, model = _model_identity(current)
        return {
            "name": name,
            "active": name,
            "is_default": name == DEFAULT_PROFILE,
            "model": model,
            "provider": provider,
            "model_basis": "current_settings" if provider else "unavailable",
            "profile_model": profile_model,
            "updated_at": str(data.get("updated_at") or ""),
        }

    # ── 保存（A-027） ──

    def save_profile(self, name: Any, config: Any = None) -> Tuple[bool, str, Dict[str, Any]]:
        """把一套设置保存进 Profile（不存在则创建，存在则深度合并）。

        config 可以是：
          - None        → 保存"当前设置"快照
          - 扁平 dict   → {"theme": "dark", "llm_api_key": "sk-..."}
          - 嵌套 dict   → {"general": {...}, "llm": {...}}
        返回 (成功, 中文错误信息, Profile 内容)。
        """
        ok, msg = validate_profile_name(name)
        if not ok:
            return False, msg, {}
        name = name.strip()
        with self._lock:
            if not self._ensure_dir():
                return False, "Profile 目录不可写", {}

            current = self._read_json(self._path(name)) or {}
            groups = _snapshot_current_settings() if config is None else _normalize_groups(config)
            key_explicitly_set = False
            if config is not None:
                from app.backend import config as cfg_mod

                updates = groups.get("llm", {})
                key = updates.get("llm_api_key")
                if cfg_mod.is_masked(key):
                    updates.pop("llm_api_key")
                    if not updates:
                        groups.pop("llm")
                else:
                    key_explicitly_set = isinstance(key, str)

            merged = deep_merge(current, groups)
            if config is not None:
                try:
                    cfg_mod._assert_llm_secret_origin_isolated(
                        SimpleNamespace(**_as_dict(current.get("llm"))),
                        SimpleNamespace(**_as_dict(merged.get("llm"))),
                        key_explicitly_set=key_explicitly_set,
                    )
                except ValueError:
                    return False, "服务地址或来源已改变，请填写新服务的 API Key 或先清除原密钥", {}

            merged["name"] = name
            merged.setdefault("schema_version", _SCHEMA_VERSION)
            merged.setdefault("created_at", _now_iso())
            merged["updated_at"] = _now_iso()

            if not self._write_json(self._path(name), merged):
                return False, "写入失败，请检查磁盘权限", {}
            return True, "", merged

    # A-027：模块级 deep_merge 也挂到类上，两种调用方式都可用
    deep_merge = staticmethod(deep_merge)

    # ── 增 ──

    def create_profile(self, name: Any) -> Tuple[bool, str, Dict[str, Any]]:
        """新建 Profile，初始内容为当前设置的快照。"""
        ok, msg = validate_profile_name(name)
        if not ok:
            return False, msg, {}
        name = name.strip()
        with self._lock:
            if not self._ensure_dir():
                return False, "Profile 目录不可写", {}
            if self.exists(name):
                return False, f"Profile「{name}」已存在", {}

            profile = {
                "name": name,
                "schema_version": _SCHEMA_VERSION,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
                **_snapshot_current_settings(),
            }
            if not self._write_json(self._path(name), profile):
                return False, "写入失败，请检查磁盘权限", {}
            return True, "", profile

    # ── 改 ──

    def rename_profile(self, name: Any, new_name: Any) -> Tuple[bool, str, str]:
        """重命名 Profile。返回 (成功, 错误信息, 新名字)。"""
        ok, msg = validate_profile_name(name)
        if not ok:
            return False, msg, ""
        old = name.strip()

        ok, msg = validate_profile_name(new_name)
        if not ok:
            return False, msg, ""
        new = new_name.strip()

        if old == new:
            return True, "", old
        with self._lock:
            if not self.exists(old):
                return False, f"Profile「{old}」不存在", ""
            if self.exists(new):
                return False, f"Profile「{new}」已存在", ""

            data = self._read_json(self._path(old)) or {}
            data["name"] = new
            data["updated_at"] = _now_iso()
            # 先写新文件，成功后再删旧的（避免中间态丢数据）
            if not self._write_json(self._path(new), data):
                return False, "写入失败，请检查磁盘权限", ""
            try:
                old_path = self._path(old)
                root = str(self.dir.resolve())
                if os.path.normpath(str(old_path)).startswith(root + os.sep):
                    old_path.unlink(missing_ok=True)
            except Exception as e:
                logger.warning("[profile] 删除旧 Profile 文件失败: %s", type(e).__name__)
            if self.active_name == old:
                self._write_active(new)
            return True, "", new

    # ── 删 ──

    def delete_profile(self, name: Any) -> Tuple[bool, str]:
        ok, msg = validate_profile_name(name)
        if not ok:
            return False, msg
        name = name.strip()

        if name == DEFAULT_PROFILE:
            return False, "默认 Profile 不能删除"
        with self._lock:
            if not self.exists(name):
                return False, f"Profile「{name}」不存在"

            try:
                target_path = self._path(name)
                root = str(self.dir.resolve())
                if os.path.normpath(str(target_path)).startswith(root + os.sep):
                    target_path.unlink(missing_ok=True)
            except Exception as e:
                return False, _safe_client_error(e)

            # 删掉的正好是当前激活的 → 回落到 default 并让它生效
            if self.active_name == name:
                self._ensure_default()
                self._write_active(DEFAULT_PROFILE)
                default_data = self._read_json(self._path(DEFAULT_PROFILE))
                if default_data:
                    _apply_to_current_config(default_data)
            return True, ""

    # ── 切换 ──

    def _sync_outgoing(self, name: str) -> bool:
        """切换前把"当前设置"回写旧 Profile，保证每个场景的改动不丢。

        只在旧 Profile 文件真实存在时写；失败只打日志，绝不影响切换本身。
        """
        if not name or not self.exists(name):
            return False
        ok, msg, _ = self.save_profile(name, None)
        if not ok:
            print(f"[profile] 回写旧 Profile「{name}」失败（忽略）: {msg}")
        return ok

    def switch_profile(
        self, name: Any, sync_outgoing: Optional[bool] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """切换到指定 Profile，并把它的设置写回当前 config。

        返回 (成功, 中文错误信息, 详情)。详情含：
            active    切换后的 Profile 名
            previous  切换前的 Profile 名
            applied   写回 config 的字段数
            profile   该 Profile 的完整内容（前端可直接展示）

        隔离要点：写回前先复位到模型默认值（_apply_to_current_config(reset=True)），
        所以两个 Profile 的 LLM 配置互不残留。
        """
        ok, msg = validate_profile_name(name)
        if not ok:
            return False, msg, {}
        name = name.strip()

        with self._lock:
            if not self.exists(name):
                return False, f"Profile「{name}」不存在", {}

            data = self._read_json(self._path(name))
            if data is None:
                return False, f"Profile「{name}」文件损坏，无法读取", {}

            previous = self.active_name
            sync = SYNC_OUTGOING_ON_SWITCH if sync_outgoing is None else bool(sync_outgoing)
            if sync and previous and previous != name:
                self._sync_outgoing(previous)

            try:
                applied = _apply_to_current_config(data, reset=True, strict=True)
            except Exception as exc:
                logger.warning("[profile] 切换 Profile 应用配置失败: %s", type(exc).__name__)
                return False, "应用 Profile 配置失败，原配置未变更", {}
            self._write_active(name)
            return True, "", {
                "active": name,
                "previous": previous,
                "applied": applied,
                "profile": data,
            }


# ────────────────────────── 全局单例 ──────────────────────────

_manager: Optional[ProfileManager] = None


def get_manager() -> ProfileManager:
    """懒加载单例（导入本模块不产生副作用，损坏时由 server 的 _try 兜底）。"""
    global _manager
    if _manager is None:
        _manager = ProfileManager()
    return _manager


# ────────────────────────── FastAPI 路由 ──────────────────────────


def _ok(**extra: Any) -> Dict[str, Any]:
    payload = {"status": "ok", "ok": True}
    payload.update(extra)
    return payload


def _err(message: str, code: int = 400):
    """错误响应：带 status 字段（兼容 A-013），同时用 HTTP 状态码表达失败。"""
    payload = {"status": "error", "ok": False, "error": message}
    try:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=code, content=payload)
    except Exception:
        return payload


def _pick(body: Optional[Dict[str, Any]], key: str, fallback: Optional[str]) -> Any:
    """从 JSON body 取参数，取不到时回落到 query 参数（兼容两种调用方式）。"""
    if isinstance(body, dict) and body.get(key) is not None:
        return body.get(key)
    return fallback


def register_profile_routes(app):
    """注册 Profile 管理路由（由 server.py 的 _register_module_routes 调用）。"""
    from fastapi import Depends
    from app.backend.security import require_local_origin

    try:
        mgr = get_manager()
    except Exception as e:
        print(f"[profile] ProfileManager 初始化失败: {type(e).__name__}: {e}")
        return

    @app.get("/profile/list")
    async def profile_list():
        """列出全部 Profile（裸数组，A-013 前端直接 map 使用）。"""
        return mgr.list_profiles()

    @app.post("/profile/create", dependencies=[Depends(require_local_origin)])
    async def profile_create(
        body: Optional[Dict[str, Any]] = None, name: Optional[str] = None
    ):
        """新建 Profile（初始内容 = 当前设置快照）。"""
        target = _pick(body, "name", name)
        ok, msg, profile = mgr.create_profile(target)
        if not ok:
            return _err(msg)
        return _ok(name=profile.get("name"), profile=_mask_profile_secrets(profile))

    @app.post("/profile/save", dependencies=[Depends(require_local_origin)])
    async def profile_save(body: Optional[Dict[str, Any]] = None, name: Optional[str] = None):
        """把一套设置保存进指定 Profile（A-027）。

        body 可带 "settings"（扁平或嵌套），不带则保存"当前设置"快照。
        """
        target = _pick(body, "name", name)
        payload = None
        if isinstance(body, dict):
            payload = body.get("settings", body.get("config"))
        ok, msg, profile = mgr.save_profile(target, payload)
        if not ok:
            return _err(msg)
        return _ok(name=profile.get("name"), profile=_mask_profile_secrets(profile), active=mgr.current_profile())

    @app.post("/profile/switch", dependencies=[Depends(require_local_origin)])
    async def profile_switch(
        body: Optional[Dict[str, Any]] = None, name: Optional[str] = None
    ):
        """切换 Profile：写入激活标记 + 把该 Profile 的设置应用到当前 config。

        返回 active（切换后的名字）/ previous / applied / profile，
        前端据此先把"当前激活 Profile"渲染出来，再 reload 生效。
        """
        target = _pick(body, "name", name)
        ok, msg, info = mgr.switch_profile(target)
        if not ok:
            return _err(msg)
        return _ok(
            active=info.get("active", mgr.active_name),
            previous=info.get("previous", ""),
            applied=info.get("applied", 0),
            profile=_mask_profile_secrets(info.get("profile", {})),
        )

    @app.post("/profile/delete", dependencies=[Depends(require_local_origin)])
    async def profile_delete(
        body: Optional[Dict[str, Any]] = None, name: Optional[str] = None
    ):
        """删除 Profile（default 拒绝删除）。"""
        target = _pick(body, "name", name)
        ok, msg = mgr.delete_profile(target)
        if not ok:
            return _err(msg)
        return _ok(active=mgr.active_name)

    @app.post("/profile/rename", dependencies=[Depends(require_local_origin)])
    async def profile_rename(
        body: Optional[Dict[str, Any]] = None,
        name: Optional[str] = None,
        new_name: Optional[str] = None,
    ):
        """重命名 Profile。"""
        target = _pick(body, "name", name)
        new = _pick(body, "new_name", _pick(body, "newName", new_name))
        ok, msg, final = mgr.rename_profile(target, new)
        if not ok:
            return _err(msg)
        return _ok(name=final, active=mgr.active_name)

    @app.get("/profile/active")
    async def profile_active():
        """当前激活的 Profile（前端初始化时读取用）。"""
        info = mgr.current_profile_info()
        return {
            "active": info["name"],
            "name": info["name"],
            "is_default": info["is_default"],
            "model": info["model"],
            "provider": info["provider"],
            "model_basis": info["model_basis"],
            "profile_model": info["profile_model"],
        }
