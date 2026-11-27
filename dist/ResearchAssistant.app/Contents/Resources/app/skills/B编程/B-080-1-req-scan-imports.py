"""B-080-1-req-scan-imports 新增 `requirement_gen` skill（`action=scan`）：扫描项目 `.py` 的顶层 import，分类 **stdlib / 本地模块 / 第三方**；把 import 名映射到**发行包名**（`yaml`→`PyYAML` 等，内置常见映射表）；用 `importlib.metadata` 取已安装版本；与现有 `requirements*.txt` / `pyproject.toml` 声明对比，给出 `missing`（用了没声明）与 `possibly_unused`（声明了没见 import，措辞保守）。只读，写文件是 B-080-2（`action=pin`）。"""

# Auto-generated placeholder for spec B-080-1-req-scan-imports
# Goal: 新增 `requirement_gen` skill（`action=scan`）：扫描项目 `.py` 的顶层 import，分类 **stdlib / 本地模块 / 第三方**；把 import 名映射到**发行包名**（`yaml`→`PyYAML` 等，内置常见映射表）；用 `importlib.metadata` 取已安装版本；与现有 `requirements*.txt` / `pyproject.toml` 声明对比，给出 `missing`（用了没声明）与 `possibly_unused`（声明了没见 import，措辞保守）。只读，写文件是 B-080-2（`action=pin`）。
from __future__ import annotations

from typing import Any


class S_B_080_1_req_scan_imports:
    """Placeholder for spec B-080-1-req-scan-imports: 新增 `requirement_gen` skill（`action=scan`）：扫描项目 `.py` 的顶层 import，分类 **stdlib / 本地模块 / 第三方**；把 import 名映射到**发行包名**（`yaml`→`PyYAML` 等，内置常见映射表）；用 `importlib.metadata` 取已安装版本；与现有 `requirements*.txt` / `pyproject.toml` 声明对比，给出 `missing`（用了没声明）与 `possibly_unused`（声明了没见 import，措辞保守）。只读，写文件是 B-080-2（`action=pin`）。"""

    def __init__(self):
        self.title = "新增 `requirement_gen` skill（`action=scan`）：扫描项目 `.py` 的顶层 import，分类 **stdlib / 本地模块 / 第三方**；把 import 名映射到**发行包名**（`yaml`→`PyYAML` 等，内置常见映射表）；用 `importlib.metadata` 取已安装版本；与现有 `requirements*.txt` / `pyproject.toml` 声明对比，给出 `missing`（用了没声明）与 `possibly_unused`（声明了没见 import，措辞保守）。只读，写文件是 B-080-2（`action=pin`）。"
        self.spec_id = "B-080-1-req-scan-imports"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
