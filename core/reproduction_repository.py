"""复现仓库的本地来源、提交与已跟踪文件校验；不联网、不改工作树。"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

FULL_COMMIT = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
SCOPE = "origin_head_and_tracked_files_before_commands"


def normalize_ref(ref):
    if ref is None or ref == "":
        return ""
    if not isinstance(ref, str) or len(ref) > 256 or any(ord(c) < 32 for c in ref) or ref.strip().startswith("-"):
        raise ValueError("版本须为分支、标签或完整 commit SHA，不能是 Git 选项")
    return ref.strip()


def safe_source_url(value):
    """展示地址去除 URL 用户信息、查询和片段；原执行地址不变。"""
    if not isinstance(value, str):
        return "[无有效仓库地址]"
    try:
        url = urlsplit(value)
        if url.scheme and url.netloc:
            host = url.netloc.rsplit("@", 1)[-1]
            return urlunsplit((url.scheme, host, url.path, "", ""))
        return value.split("?", 1)[0].split("#", 1)[0]
    except ValueError:
        return "[仓库地址不可解析]"


def source_identity(value):
    if not isinstance(value, str) or not value.strip() or value.startswith("-") or any(ord(c) < 32 for c in value):
        raise ValueError("请提供有效仓库地址")
    value = value.strip()
    url = urlsplit(value)
    if url.scheme == "file":
        if url.netloc not in ("", "localhost"):
            raise ValueError("file 仓库地址须为本机路径")
        identity = "local:" + str(Path(unquote(url.path)).expanduser().resolve())
    elif url.scheme and url.netloc:
        # 路径和查询参与身份比较，用户信息不写入展示或指纹。
        host = (url.hostname or "").lower()
        port = url.port or {"https": 443, "http": 80, "ssh": 22}.get(url.scheme)
        path = url.path.rstrip("/")
        if path.endswith(".git"): path = path[:-4]
        user = (url.username or "") if url.scheme == "ssh" else ""
        identity = f"{url.scheme.lower()}:{host}:{port}:{user}:{path}?{url.query}"
    elif re.match(r"(?:[^/@:]+@)?[^/:]+:.+", value):
        user_host, path = value.split(":", 1)
        user, _, host = user_host.rpartition("@")
        if not host: host = user_host
        path = path.rstrip("/")
        if path.endswith(".git"): path = path[:-4]
        identity = f"ssh:{host.lower()}:22:{user}:{path}?"
    else:
        identity = "local:" + str(Path(value).expanduser().resolve())
    return hashlib.sha256(identity.encode()).hexdigest()


def _git(root, args, *, allow_difference=False):
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                                text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("仓库本地校验不可用：%s" % type(exc).__name__) from exc
    if result.returncode != 0 and not (allow_difference and result.returncode == 1):
        raise ValueError("仓库本地校验失败（%s）；请确认目录、origin 和请求版本" % args[0])
    return result


def inspect_repository(workdir, source_url, ref=None):
    root = Path(workdir).expanduser().resolve()
    requested = normalize_ref(ref)
    source_identity(source_url)  # 先拒绝选项及无效地址，再交给 Git。
    top = Path(_git(root, ["rev-parse", "--show-toplevel"]).stdout.strip()).resolve()
    if top != root:
        raise ValueError("目标目录不是该 Git 仓库本身，不能使用外层仓库的提交")
    origin = _git(root, ["remote", "get-url", "origin"]).stdout.strip()
    # --get-url 只展开 insteadOf，不连接远端。请求与 origin 使用同一配置解析。
    transport = _git(root, ["ls-remote", "--get-url", "--", str(source_url)]).stdout.strip()
    expected_source = source_identity(transport)
    if source_identity(origin) != expected_source:
        raise ValueError("目标目录的 origin 与请求仓库不一致；请使用新的工作目录或手动确认来源")
    commit = _git(root, ["rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()
    if not FULL_COMMIT.fullmatch(commit):
        raise ValueError("Git 未给出有效的完整提交")
    resolved = None
    if requested:
        # 完整 SHA 按对象 ID 比较，不能让同名分支遮蔽该对象。
        resolved = requested.lower() if FULL_COMMIT.fullmatch(requested) else _git(
            root, ["rev-parse", "--verify", "--end-of-options", requested + "^{commit}"]).stdout.strip()
        if resolved != commit:
            raise ValueError("当前 HEAD 与请求版本不一致；请用新目录准备该版本或手动切换后重试")
    flags = _git(root, ["ls-files", "-v", "-z"]).stdout.split("\0")
    if any(entry and (entry[0].islower() or entry[0] == "S") for entry in flags):
        raise ValueError("工作树使用 assume-unchanged/skip-worktree，不能核实已跟踪文件；请选择新的完整克隆目录")
    if _git(root, ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--quiet", "HEAD", "--"], allow_difference=True).returncode == 1:
        raise ValueError("已跟踪文件有改动，不能绑定为请求提交；请保留改动并使用新的工作目录")
    return {"schema_version": 1, "state": "bound", "repo_dir": str(root),
            "source_url": safe_source_url(source_url), "transport_url": safe_source_url(transport),
            "source_id": expected_source,
            "commit": commit, "requested_ref": requested, "ref_commit": resolved,
            "tracked_clean": True, "scope": SCOPE, "untracked_verified": False,
            "remote_freshness": "not_checked", "official_source": "user_provided"}


def verify_binding(workdir, binding):
    if (not isinstance(binding, dict) or type(binding.get("schema_version")) is not int
            or binding["schema_version"] != 1 or binding.get("state") != "bound"
            or binding.get("tracked_clean") is not True or not isinstance(binding.get("commit"), str)
            or not FULL_COMMIT.fullmatch(binding["commit"])):
        raise ValueError("缺少有效的仓库准备绑定，未执行；请先成功完成 prepare")
    root = Path(workdir).expanduser().resolve()
    if str(root) != binding.get("repo_dir"):
        raise ValueError("执行目录与准备时的仓库目录不一致，未执行")
    # origin 的原值只用于本地校验，不进入日志、报告或参数头。
    origin = _git(root, ["remote", "get-url", "origin"]).stdout.strip()
    actual = inspect_repository(root, origin, binding.get("requested_ref"))
    if actual["source_id"] != binding.get("source_id") or actual["commit"] != binding["commit"]:
        raise ValueError("仓库来源或 HEAD 在准备后发生变化，未执行后续命令")
    return actual


def artifact_parameters(params):
    """只处理当前约定的 repo_url 字段，不能当作通用秘密扫描器。"""
    if not isinstance(params, dict):
        return params
    return {key: safe_source_url(value) if key == "repo_url" else value for key, value in params.items()}
