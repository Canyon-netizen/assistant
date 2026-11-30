"""科研提示词目录与本机 MiniMax Code 技能同步接口。"""
from __future__ import annotations

import logging
import os
import re
import shutil
import stat
from ipaddress import ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import Depends, FastAPI, HTTPException, Request

from core.academic_prompts import list_academic_profiles
from core.paths import resource_path

_API = "/api/academic/prompts"
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MANIFEST = "SKILL.md"
logger = logging.getLogger(__name__)


def _local_browser(request: Request) -> None:
    """沿用本机写入接口的回环地址和浏览器同源检查。"""
    host = request.url.hostname
    peer = request.client.host if request.client else ""
    origin = request.headers.get("origin")
    # Starlette TestClient 的进程内地址不会来自真实套接字。
    in_process = peer == "testclient" and host == "testserver"
    try:
        loopback = ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    if (not (in_process or (loopback and host in {"localhost", "127.0.0.1", "::1"}))
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or "forwarded" in request.headers or "x-forwarded-for" in request.headers):
        raise HTTPException(403, "技能同步仅供本机同源页面使用")


def _mcode_skills_dir() -> Path:
    override = os.environ.get("RA_MINIMAX_SKILLS_DIR")
    return Path(override).expanduser().absolute() if override else Path.home() / ".minimax" / "skills"


def _mode(path: Path) -> int:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return 0


def _bundled_skills(root: Path) -> list[Path]:
    if not stat.S_ISDIR(_mode(root)):
        return []
    return sorted(
        entry for entry in root.iterdir()
        if len(entry.name) <= 64 and _SKILL_NAME.fullmatch(entry.name)
        and stat.S_ISDIR(_mode(entry)) and stat.S_ISREG(_mode(entry / _MANIFEST))
    )


def _ensure_directory(path: Path, *, parents: bool = False) -> None:
    path_mode = _mode(path)
    if path_mode and not stat.S_ISDIR(path_mode):
        raise FileExistsError(f"技能安装目录与现有路径冲突：{path.name}")
    path.mkdir(parents=parents, exist_ok=True)
    if not stat.S_ISDIR(_mode(path)):
        raise FileExistsError(f"技能安装目录与现有路径冲突：{path.name}")


def _copy_regular_file(source: Path, destination: Path) -> None:
    dest_mode = _mode(destination)
    if dest_mode and not stat.S_ISREG(dest_mode):
        raise FileExistsError(f"技能文件与现有路径冲突：{destination.name}")

    # O_NOFOLLOW 拒绝在检查后替换进来的文件链接；O_NONBLOCK 避免误开管道时阻塞。
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, flags), "rb") as incoming:
        if not stat.S_ISREG(os.fstat(incoming.fileno()).st_mode):
            raise OSError("技能源文件必须是普通文件")
        with NamedTemporaryFile(dir=destination.parent, delete=False) as pending:
            temporary = Path(pending.name)
            try:
                shutil.copyfileobj(incoming, pending)
                pending.close()
                # 原子替换完整文件，也避免经由目标硬链接修改原 inode。
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)


def _copy_skill(source: Path, destination: Path) -> None:
    _ensure_directory(destination)
    # 先复制配套文件，使 SKILL.md 在首次安装齐备后才可见。
    for entry in sorted(source.iterdir(), key=lambda path: (path.name == _MANIFEST, path.name)):
        entry_mode = _mode(entry)
        if stat.S_ISDIR(entry_mode):
            _copy_skill(entry, destination / entry.name)
        elif stat.S_ISREG(entry_mode):
            _copy_regular_file(entry, destination / entry.name)


def register_academic_prompt_routes(app: FastAPI) -> None:
    """注册档位查询与本机技能安装路由。"""
    @app.get(_API)
    def academic_prompts() -> dict:
        home = Path.home()
        workspace = Path.cwd()
        skill_dirs = {
            "mcode": (_mcode_skills_dir(), workspace / ".agents" / "skills"),
            "claude": (home / ".claude" / "skills", workspace / ".claude" / "skills"),
            "codex": (home / ".codex" / "skills", workspace / ".agents" / "skills"),
        }
        skills = []
        for source in _bundled_skills(resource_path("agent_skills")):
            installed = {
                f"installed_in_{agent}": any((root / source.name / _MANIFEST).is_file() for root in roots)
                for agent, roots in skill_dirs.items()
            }
            skills.append({"name": source.name, **installed})
        return {"status": "ok", "profiles": list_academic_profiles(), "agent_skills": skills}

    @app.post(_API + "/install-mcode-skills", dependencies=[Depends(_local_browser)])
    def install_mcode_skills() -> dict:
        source_root = resource_path("agent_skills")
        target = _mcode_skills_dir()
        skills = []
        try:
            if stat.S_ISLNK(_mode(target)):
                raise FileExistsError("技能安装目录不能是符号链接")
            target = target.resolve()
            source_path = source_root.resolve()
            if target.is_relative_to(source_path) or source_path.is_relative_to(target):
                raise FileExistsError("技能安装目录不能与应用技能源目录重叠")
            skills = _bundled_skills(source_root)
            if skills:
                _ensure_directory(target, parents=True)
            for source in skills:
                _copy_skill(source, target / source.name)
        except FileExistsError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            logger.warning("无法同步 MiniMax Code 技能", exc_info=True)
            raise HTTPException(500, "同步 MiniMax Code 技能失败") from exc
        return {"status": "ok", "target_dir": str(target),
                "installed": [source.name for source in skills], "count": len(skills)}
