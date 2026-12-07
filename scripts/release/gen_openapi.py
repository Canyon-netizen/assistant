#!/usr/bin/env python3
"""生成 docs/api/openapi.json —— 把运行时那份 OpenAPI 规范**落成静态副本**。

用法::

    python3 -m scripts.release.gen_openapi            # 写入 docs/api/openapi.json
    python3 -m scripts.release.gen_openapi --check    # 只比对，不写（守卫用；漂移则退出码 1）

为什么需要这个脚本
------------------
1. **真相源是运行时那份。** `app/backend/server.py` 用的是 FastAPI 默认的
   ``docs_url`` / ``openapi_url``（没关），⇒ 服务跑起来时
   ``http://127.0.0.1:7860/openapi.json`` 一直有一份**与代码同步**的规范。
   本仓的 API 面有 200+ 个路由、散在 30 个模块里 ⇒ **手写清单必然漂移**，
   所以不复刻一份手写表，而是把运行时那份**落盘**。
2. **落盘的理由是三件具体的事**：
   - 可**离线**阅读（不启服务也能查）；
   - 可被**链接** —— 销掉 `tests/repo_hygiene/test_md_links.py` 的
     ``KNOWN_MISSING`` 里那条「OpenAPI 产物从未生成到 docs/ 下」；
   - 可被**CI 校验** —— 守卫
     ``tests/repo_hygiene/test_openapi_spec_is_current.py`` 重新生成一遍并比对，
     ⇒ 端点变了而副本没更新，当场判红。
3. **不引入第二份真相。** 本脚本不描述端点，只**搬运**运行时那份。

副作用与规避
------------
``import app.backend.server`` 会在模块层跑 ``create_app()``（server.py:1379），
而 ``create_app()`` 末尾会调 ``log_startup_stage(...)`` ⇒ **往用户的
``startup.jsonl`` 写一行**。本仓把「探针 import 写启动日志」记成过一种
假绿灯（见 CLAUDE.md 披露区），所以这里先把 ``startup_logger.log``
换成空实现再 import —— **生成规范不该污染用户的启动日志**。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "docs" / "api" / "openapi.json"


def _silence_startup_log() -> None:
    """把启动日志写入器换成空实现（只在本进程内生效）。"""
    from app.backend import logging as backend_logging

    backend_logging.startup_logger.log = lambda *args, **kwargs: None  # type: ignore[method-assign]


def build_spec() -> Dict[str, Any]:
    """取运行时的 OpenAPI 规范（纯函数式：只 import + 只读）。"""
    _silence_startup_log()
    from app.backend.server import app

    spec = app.openapi()
    # FastAPI 的 openapi() 会带上 info.version；本仓没设 version ⇒ 取默认值，
    # 稳定。若将来设成随构建变化的值，这里要显式抹掉（否则每次构建都漂移）。
    return spec


def render(spec: Dict[str, Any]) -> str:
    """序列化成**确定性**文本（守卫要逐字节比 ⇒ 排序 + 固定缩进）。"""
    return json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 / 校验 docs/api/openapi.json")
    ap.add_argument(
        "--check",
        action="store_true",
        help="只比对，不写；不一致时退出码 1（漂移守卫用）",
    )
    args = ap.parse_args(argv)

    text = render(build_spec())

    if args.check:
        if not SPEC_PATH.exists():
            print(f"✗ {SPEC_PATH.relative_to(REPO_ROOT)} 不存在（先跑一次生成）")
            return 1
        current = SPEC_PATH.read_text(encoding="utf-8")
        if current == text:
            print(f"✓ docs/api/openapi.json 与运行时一致")
            return 0
        print(f"✗ docs/api/openapi.json 与运行时**不一致** ⇒ 端点变了，副本没更新")
        print("  修法：python3 -m scripts.release.gen_openapi")
        return 1

    SPEC_PATH.parent.mkdir(parents=True, exist_ok=True)
    SPEC_PATH.write_text(text, encoding="utf-8")
    spec = json.loads(text)
    print(
        f"✓ 已写入 {SPEC_PATH.relative_to(REPO_ROOT)}"
        f"（{len(spec.get('paths', {}))} 条路径）"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
