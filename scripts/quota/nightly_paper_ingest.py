#!/usr/bin/env python3
"""按活跃课题拉取 arXiv 新论文，下载全文并登记当日交付（CLI 封装，模块级与 core.nightly_paper_ingest 同体）。"""
from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from core.nightly_paper_ingest import main

    raise SystemExit(main())

from core import nightly_paper_ingest as _impl  # noqa: E402

# 与 core.nightly_paper_ingest 共享同一模块对象，保证对 scripts.nightly_paper_ingest 的 monkeypatch 同步生效。
sys.modules[__name__] = _impl
