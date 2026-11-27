"""app.installer.modelscope — ModelScope 模型拉取 + 转 ollama。

功能：
- list_models: 列出 ModelScope 上匹配的模型
- download_model: 从 ModelScope 拉模型到本地
- convert_to_ollama: 把 ModelScope 模型转成 ollama 可用格式（写 Modelfile）
- resolve_ollama_tag: ModelScope 名 → ollama tag 映射

依赖检测顺序：
1. modelscope SDK（pip install modelscope）
2. HTTP API（公开模型 metadata）
3. 都没有 → 给清晰错误 + 安装命令

⚠️ 实际可用性限制：
- 不是所有 ModelScope 模型都能直接转 ollama
- ModelScope 上的模型通常是 safetensors 格式，需要：
  1. 用 llama.cpp 转成 GGUF（需自行安装 llama.cpp）
  2. 或用 ollama create + Modelfile 直接引用（如果模型本身兼容）
- 推荐路径：
  - 优先用 `ollama pull` 拉官方 tag（如 qwen3:8b）
  - 只有 ModelScope 独有的模型（如特定量化版、微调版）才走这条路

用法示例：
```python
from app.installer.modelscope import list_models, download_model, convert_to_ollama

# 列出 qwen3 相关模型
models = list_models("qwen3")
for m in models:
    print(m["model_id"], m.get("size", "N/A"))

# 下载模型
ok = download_model("qwen/Qwen3-8B", "./models/qwen3-8b")

# 转成 ollama（需要模型已下载到本地）
convert_to_ollama("./models/qwen3-8b", "my-qwen3:8b")
```
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


# ModelScope 公开搜索接口。
# ⚠️ 是 PUT 而不是 GET —— 早期版本按 GET /api/v1/models 探测，那个端点早已 404，
#    而 urlopen 对 404 抛 HTTPError 被 except 吞掉，结果是「网络通着却报连不上」。
_SEARCH_API = "https://modelscope.cn/api/v1/dolphin/models"


# ────────────────────────── 类型 ──────────────────────────


@dataclass
class ModelScopeModel:
    """ModelScope 模型信息。"""
    model_id: str           # 如 "qwen/Qwen3-8B"
    name: str               # 如 "Qwen3-8B"
    size: Optional[int] = None   # 字节
    likes: int = 0
    downloads: int = 0
    task: str = ""          # 如 "text-generation"
    description: str = ""


# ────────────────────────── 依赖检测 ──────────────────────────


def _check_dependency() -> str:
    """检测可用的 ModelScope 访问方式。

    Returns:
        "sdk" / "http" / None
    """
    # 1. 优先 try SDK
    try:
        import modelscope
        return "sdk"
    except ImportError:
        pass

    # 2. fallback HTTP（ModelScope 公开搜索接口）
    #    注意：搜索接口是 **PUT /api/v1/dolphin/models**（不是 GET），
    #    早期版本这里探测的是 GET /api/v1/models?qwen，那个端点早已 404，
    #    而 urlopen 对 404 抛 HTTPError → 被下面的 except 吞掉 →
    #    网络明明通着却报"连不上 modelscope.cn"。
    try:
        payload = json.dumps({
            "Name": "qwen", "Criterion": [], "SortBy": "Default",
            "PageNumber": 1, "PageSize": 1,
        }).encode("utf-8")
        req = urllib.request.Request(
            _SEARCH_API,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0",
            },
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read(1)
        return "http"
    except Exception as _exc:
        logger.debug("Ignored error in app/installer/modelscope.py:112: %s", _exc)

    return None


def _require_dependency() -> str:
    """确保有 ModelScope 访问方式可用，否则退出。"""
    mode = _check_dependency()
    if mode:
        return mode

    print("错误: 需要 ModelScope SDK 或网络访问能力。", file=sys.stderr)
    print("", file=sys.stderr)
    print("安装方式:", file=sys.stderr)
    print("  pip install modelscope", file=sys.stderr)
    print("", file=sys.stderr)
    print("或者确保能访问 https://modelscope.cn", file=sys.stderr)
    sys.exit(1)


# ────────────────────────── list_models ──────────────────────────


def list_models(query: str = "qwen3", limit: int = 20) -> List[Dict[str, Any]]:
    """列出 ModelScope 上匹配的模型。

    Args:
        query: 搜索关键词（如 "qwen3"、"llama"）
        limit: 返回数量上限

    Returns:
        List[Dict] - 每个元素包含 model_id, name, size, downloads 等字段
    """
    mode = _check_dependency()

    if mode == "sdk":
        return _list_models_sdk(query, limit)
    elif mode == "http":
        return _list_models_http(query, limit)
    else:
        _require_dependency()
        return []  # unreachable


def _list_models_sdk(query: str, limit: int) -> List[Dict[str, Any]]:
    """用 modelscope SDK 搜索。"""
    try:
        from modelscope.hub.api import HubApi
        api = HubApi()
        # search_models 返回迭代器
        results = api.search_models(query=query, page=1, page_size=limit)
        models = []
        for r in results:
            models.append({
                "model_id": r.get("name") or r.get("model_name", ""),
                "name": r.get("model_name", ""),
                "size": r.get("file_list", [{}])[0].get("size") if r.get("file_list") else None,
                "likes": r.get("likes", 0),
                "downloads": r.get("downloads", 0),
                "task": r.get("task", ""),
                "description": r.get("description", ""),
            })
        return models
    except Exception as e:
        # SDK 可能改版，fallback HTTP
        print(f"[warn] modelscope SDK 调用失败: {e}，尝试 HTTP...", file=sys.stderr)
        return _list_models_http(query, limit)


def _list_models_http(query: str, limit: int) -> List[Dict[str, Any]]:
    """用 ModelScope 公开搜索接口列模型。

    接口是 **PUT /api/v1/dolphin/models**，body:
        {"Name": 关键词, "Criterion": [], "SortBy": "Default",
         "PageNumber": 1, "PageSize": N}
    返回:
        {"Code":.., "Data": {"Model": {"Models": [...]}}, "Success": true}

    字段映射（实测，2026-09）：
        Path+Name      → model_id（如 Qwen/Qwen3-0.6B）
        ChineseName    → 友好中文名
        StorageSize    → 仓库字节数（**这是按体积过滤小模型的唯一依据**）
        Downloads/Likes
        Tasks[].Name   → 如 text-generation / image-text-to-text
    """
    payload = json.dumps({
        "Name": query,
        "Criterion": [],
        "SortBy": "Default",
        "PageNumber": 1,
        "PageSize": max(1, min(int(limit), 50)),
    }).encode("utf-8")
    req = urllib.request.Request(
        _SEARCH_API,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    raw_list = ((data or {}).get("Data") or {}).get("Model", {}) or {}
    raw_models = raw_list.get("Models") or []

    models: List[Dict[str, Any]] = []
    for m in raw_models:
        name = m.get("Name") or ""
        owner = m.get("Path") or ""
        if not name:
            continue
        tasks = [t.get("Name") for t in (m.get("Tasks") or []) if t.get("Name")]
        models.append({
            "model_id": f"{owner}/{name}" if owner else name,
            "name": m.get("ChineseName") or name,
            "raw_name": name,
            "owner": owner,
            # 体积：仓库总字节数。0/缺失时上层会当成"未知"而不做过滤。
            "size": m.get("StorageSize") or 0,
            "likes": m.get("Likes") or 0,
            "downloads": m.get("Downloads") or 0,
            "task": tasks[0] if tasks else "",
            "tasks": tasks,
            # GGUF 变体可以直接喂 ollama；safetensors 需要先转，转换常常失败。
            # 这个标记让上层能把"能装"和"装不了"区分开。
            "is_gguf": "gguf" in name.lower(),
            "description": (m.get("Description") or m.get("ChineseName") or "")[:160],
        })
    return models[:limit]


# ────────────────────────── download_model ──────────────────────────


def download_model(
    model_id: str,
    local_dir: str,
    on_progress: Optional[Callable[[str, int, int], None]] = None,
) -> bool:
    """从 ModelScope 下载模型到本地目录。

    Args:
        model_id: ModelScope 模型 ID（如 "qwen/Qwen3-8B"）
        local_dir: 本地目标目录
        on_progress: 进度回调 fn(status, downloaded, total)

    Returns:
        True 成功 / False 失败

    注意：
    - 如果是 .safetensors 格式，会下载到 local_dir 下
    - 如果要转 ollama，需要后续用 convert_to_ollama 处理
    """
    mode = _check_dependency()

    local_path = Path(local_dir)
    local_path.mkdir(parents=True, exist_ok=True)

    if mode == "sdk":
        return _download_model_sdk(model_id, local_path, on_progress)
    elif mode == "http":
        return _download_model_http(model_id, local_path, on_progress)
    else:
        _require_dependency()
        return False


def _download_model_sdk(
    model_id: str,
    local_path: Path,
    on_progress: Optional[Callable[[str, int, int], None]],
) -> bool:
    """用 modelscope SDK 下载。"""
    try:
        from modelscope.hub.api import HubApi
        from modelscope.hub.snapshot_download import snapshot_download

        api = HubApi()
        # cache_dir 会添加仓库/快照层级；导入器从安装目录顶层找模型。
        # 用 SDK 的 local_dir 直接投递到该目录，不再丢弃真实下载路径。
        download_dir = snapshot_download(model_id, local_dir=str(local_path))
        print(f"[info] 已下载到安装目录: {download_dir}")
        return True
    except Exception as e:
        print(f"[error] SDK 下载失败: {e}", file=sys.stderr)
        return False


def _download_model_http(
    model_id: str,
    local_path: Path,
    on_progress: Optional[Callable[[str, int, int], None]],
) -> bool:
    """HTTP 模式下，尝试调用 modelscope CLI（如果装了）。

    ModelScope 有个 ms-cli 可以用：
    ms download qwen/Qwen3-8B --local_dir ./models/xxx
    """
    ms_exe = shutil.which("ms") or shutil.which("modelscope")
    if not ms_exe:
        print("[error] HTTP 模式下需要安装 modelscope CLI (ms)", file=sys.stderr)
        print("运行: pip install modelscope", file=sys.stderr)
        return False

    try:
        cmd = [ms_exe, "download", model_id, "--local_dir", str(local_path)]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode == 0:
            return True
        else:
            print(f"[error] ms download 失败: {result.stderr}", file=sys.stderr)
            return False
    except subprocess.TimeoutExpired:
        print("[error] 下载超时", file=sys.stderr)
        return False
    except Exception as e:
        print(f"[error] 下载异常: {e}", file=sys.stderr)
        return False


# ────────────────────────── ModelScope → ollama tag 映射 ──────────────────────────

# 已知映射表（2026-09 验证）。
# 注意：命名约定 "Qwen3.X-YZB" 表示第 X 代 Qwen3，Y B 参数；MoE 用 -AZB 后缀（A=激活）
#   例：Qwen3.8-27B = Qwen3 第 8 代，27B dense
#       Qwen3.6-35B-A3B = Qwen3 第 6 代，35B 总参 / 3B 激活 MoE
#
# ollama 官方 tag：仅 Qwen3 / Qwen2.5 旧代系列。
# 新代（Qwen3.6+）没有官方 ollama tag，必须走 ModelScope + GGUF 转换。
#
# 模型实际验证过的本地跑场景：
# - Qwen3.8-27B dense → 必须量化（Q4 ~18GB / IQ1 ~7GB）才能在 M4 Pro 48GB 跑
# - Qwen3.6-35B-A3B MoE → M4 Pro 32GB 都能跑（只激活 3B）
# - Qwen3.6-27B dense → 量化后 48GB 可跑
MODELSCOPE_TO_OLLAMA: Dict[str, str] = {
    # 用户问过的三个（2026-08 / 2026-04 发布）
    # ⚠️ 这三个 ollama 没有官方 tag，必须从 ModelScope 下载后转 GGUF
    "Qwen/Qwen3.8-27B":    "modelscope:qwen3.8-27b",   # 占位标记：需要走 GGUF 转换路径
    "Qwen/Qwen3.6-27B":    "modelscope:qwen3.6-27b",
    "Qwen/Qwen3.6-35B-A3B": "modelscope:qwen3.6-35b-a3b",
    # 官方 ollama tag 可用的（Qwen3 第 5 代及之前）
    "Qwen/Qwen3-8B":       "qwen3:8b",
    "Qwen/Qwen3-14B":      "qwen3:14b",
    "Qwen/Qwen3-32B":      "qwen3:32b",
    "Qwen/Qwen3-72B":      "qwen3:72b",
    # Qwen2.5
    "Qwen/Qwen2.5-7B":     "qwen2.5:7b",
    "Qwen/Qwen2.5-14B":    "qwen2.5:14b",
    "Qwen/Qwen2.5-32B":    "qwen2.5:32b",
    "Qwen/Qwen2.5-72B":    "qwen2.5:72b",
}


def resolve_ollama_tag(modelscope_name: str) -> str:
    """把 ModelScope 模型名映射到 ollama tag。

    Args:
        modelscope_name: ModelScope 模型 ID 或名字（如 "qwen/Qwen3-8B" 或 "qwen3.8-27b"）

    Returns:
        对应的 ollama tag，如果没找到则返回原名（用户需手动确认）
    """
    # 精确匹配
    if modelscope_name in MODELSCOPE_TO_OLLAMA:
        return MODELSCOPE_TO_OLLAMA[modelscope_name]

    # 模糊匹配（去掉前缀）
    for ms_key, ollama_tag in MODELSCOPE_TO_OLLAMA.items():
        # 如 "qwen/Qwen3-8B" 包含 "Qwen3-8B"
        if ms_key in modelscope_name or modelscope_name in ms_key:
            return ollama_tag

    # 没找到，返回原名，提醒用户
    print(f"[warn] 未找到映射: {modelscope_name} → 请手动确认 ollama tag", file=sys.stderr)
    return modelscope_name


# ────────────────────────── convert_to_ollama ──────────────────────────


def convert_to_ollama(
    model_path: str,
    tag: str,
    parameters: Optional[Dict[str, Any]] = None,
) -> bool:
    """把 ModelScope 下载的模型转成 ollama 可用格式。

    ⚠️ 重要限制：
    - 这个函数只做"简单的 Modelfile 包装"
    - 实际转换需要：
      1. 模型文件是 GGUF 格式 → 直接可用
      2. 是 safetensors/ckpt 格式 → 需要 llama.cpp 转为 GGUF
    - 如果模型不兼容，ollama create 会失败

    Args:
        model_path: 模型本地路径（包含 .safetensors 或 .gguf 文件）
        tag: ollama 模型名（如 "my-qwen3:8b"）
        parameters: 可选的额外参数（如 temperature、top_p）

    Returns:
        True 成功 / False 失败
    """
    path = Path(model_path)
    if not path.exists():
        print(f"[error] 模型路径不存在: {model_path}", file=sys.stderr)
        return False

    # 1. 找模型文件
    model_file = _find_model_file(path)
    if not model_file:
        print(f"[error] 在 {model_path} 下找不到模型文件 (.safetensors, .gguf, .bin)", file=sys.stderr)
        return False

    # 2. 写 Modelfile
    modelfile_path = path / "Modelfile"
    ok = _write_modelfile(modelfile_path, model_file, parameters)
    if not ok:
        return False

    # 3. ollama create
    return _ollama_create(modelfile_path, tag)


def _find_model_file(model_dir: Path) -> Optional[Path]:
    """在目录中找模型文件。"""
    patterns = ["*.safetensors", "*.gguf", "*.bin", "*.pth", "*.pt"]
    for pat in patterns:
        files = list(model_dir.glob(pat))
        if files:
            # 返回最大的那个（通常是主模型）
            return max(files, key=lambda p: p.stat().st_size)
    return None


def _write_modelfile(
    modelfile_path: Path,
    model_file: Path,
    parameters: Optional[Dict[str, Any]],
) -> bool:
    """写 Modelfile。"""
    # FROM 指向模型文件
    # 注意：如果模型是 safetensors，这里写的是"理想情况"，
    # 实际 ollama create 需要 GGUF 格式
    lines = [
        f"FROM {model_file.absolute()}",
        "",
        "# ModelScope 模型（可能是 safetensors 格式）",
        "# 如需转 GGUF，请用 llama.cpp:",
        "#   llama-quantize model.gguf model-q4.gguf q4_0",
        "",
    ]

    if parameters:
        for k, v in parameters.items():
            if isinstance(v, bool):
                lines.append(f"PARAMETER {k} {str(v).lower()}")
            elif isinstance(v, str):
                lines.append(f'PARAMETER {k} "{v}"')
            else:
                lines.append(f"PARAMETER {k} {v}")

    # 默认参数（保守）
    lines.extend([
        "PARAMETER temperature 0.7",
        "PARAMETER top_p 0.9",
        "PARAMETER top_k 20",
    ])

    try:
        modelfile_path.write_text("\n".join(lines), encoding="utf-8")
        print(f"[info] 已写 Modelfile: {modelfile_path}")
        return True
    except Exception as e:
        print(f"[error] 写 Modelfile 失败: {e}", file=sys.stderr)
        return False


def _ollama_create(modelfile_path: Path, tag: str) -> bool:
    """运行 ollama create。"""
    ollama_exe = shutil.which("ollama") or "ollama"

    # 检查 ollama 是否装好
    if not shutil.which("ollama"):
        print("[error] ollama 未安装", file=sys.stderr)
        return False

    try:
        cmd = [ollama_exe, "create", tag, "-f", str(modelfile_path)]
        print(f"[info] 执行: {' '.join(cmd)}")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode == 0:
            print(f"[info] 成功创建 ollama 模型: {tag}")
            return True
        else:
            print(f"[error] ollama create 失败:", file=sys.stderr)
            print(result.stderr, file=sys.stderr)
            # 给用户提示
            if "not a supported model format" in result.stderr.lower():
                print("", file=sys.stderr)
                print("提示: 模型文件可能不是 GGUF 格式。", file=sys.stderr)
                print("需要用 llama.cpp 转换:", file=sys.stderr)
                print("  pip install llama-cpp-python", file=sys.stderr)
                print("  # 然后用 python 脚本转模型", file=sys.stderr)
            return False
    except subprocess.TimeoutExpired:
        print("[error] ollama create 超时", file=sys.stderr)
        return False
    except Exception as e:
        print(f"[error] ollama create 异常: {e}", file=sys.stderr)
        return False


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(
        description="ModelScope 模型拉取 + 转 ollama",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python -m app.installer.modelscope list --query qwen3
  python -m app.installer.modelscope download --model qwen/Qwen3-8B --out ./models/qwen3-8b
  python -m app.installer.modelscope convert --path ./models/qwen3-8b --tag my-qwen3:8b

⚠️ 限制说明:
  - convert 命令只是简单的 Modelfile 包装
  - 如果模型是 safetensors 格式，需要先转 GGUF 才能被 ollama 使用
  - 推荐优先用 ollama pull 拉官方模型
        """,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    # list
    p_list = sub.add_parser("list", help="列出 ModelScope 上的模型")
    p_list.add_argument("--query", default="qwen3", help="搜索关键词")
    p_list.add_argument("--limit", type=int, default=20, help="返回数量")

    # download
    p_dl = sub.add_parser("download", help="下载模型到本地")
    p_dl.add_argument("--model", required=True, help="ModelScope 模型 ID")
    p_dl.add_argument("--out", required=True, help="本地目标目录")

    # convert
    p_conv = sub.add_parser("convert", help="把模型转成 ollama 格式")
    p_conv.add_argument("--path", required=True, help="模型本地路径")
    p_conv.add_argument("--tag", required=True, help="ollama 模型 tag")
    p_conv.add_argument("--temp", type=float, help="temperature 参数")
    p_conv.add_argument("--top-p", type=float, dest="top_p", help="top_p 参数")

    args = ap.parse_args()

    if args.cmd == "list":
        models = list_models(args.query, args.limit)
        if not models:
            print("未找到匹配的模型")
            return

        print(f"找到 {len(models)} 个模型:")
        for m in models:
            size_str = f"{m['size'] / 1024**3:.1f}GB" if m.get("size") else "N/A"
            print(f"  {m['model_id']:40} | {size_str:>10} | ★{m.get('likes', 0):>5}")

    elif args.cmd == "download":
        ok = download_model(args.model, args.out)
        sys.exit(0 if ok else 1)

    elif args.cmd == "convert":
        params = {}
        if args.temp is not None:
            params["temperature"] = args.temp
        if args.top_p is not None:
            params["top_p"] = args.top_p

        ok = convert_to_ollama(args.path, args.tag, params if params else None)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
