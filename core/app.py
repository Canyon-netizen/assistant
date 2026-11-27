"""core.app — AppContext：系统的统一组装点。

一个地方回答："系统由哪些组件组成、按什么顺序初始化、如何互相引用。"

初始化顺序（依赖自底向上）：
    config → llm（可选）→ registry → router → memory → retriever（可选）→ 保障组件

设计：
- 懒加载（第一次 ensure_initialized() 才构建重组件，避免启动慢）
- 组件可替换（测试时注入 fake llm / 空 registry）
- health() 输出统一健康快照（degradation + 组件计数）
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional

from core.config import Config
from core.contracts import LLMLike, MemoryLike, RegistryLike, RetrieverLike
from core.paths import data_path, ensure_data_root
import logging
logger = logging.getLogger(__name__)

# 项目根（core/ 的上一级）
_PROJECT_ROOT = Path(__file__).resolve().parents[1]


class AppContext:
    """系统上下文：持有全部组件引用。"""

    def __init__(self, root: Optional[Path] = None,
                 config: Optional[Config] = None,
                 overrides: Optional[Dict[str, Any]] = None):
        self.root = Path(root) if root else _PROJECT_ROOT
        self.config = config or Config(overrides)
        # ⚠⚠ 2026-10-09：配置里的 `llm.embed_url` → `PAPER_EMBED_URL`。
        #
        #   为什么必须在**建检索器之前**、且在**这一层**：用户改的是
        #   `app/backend/config.py` 的 AppConfig（落 memory_store/config.json），
        #   而 `resolve_embed_url()` 只认环境变量、且回退探测**只探 loopback**
        #   ⇒ 指向远程嵌入服务（本项目的 zju-46）在打包版里只剩这一个入口。
        #
        #   放在 `__init__` 而不是 `_init_papers()`：后者只在「库文件存在」
        #   时才走到，而降级探测、`/health`、面板的向量腿诊断都要在
        #   **建检索器之前**就知道端点 —— 否则那几个地方又变成
        #   「测着一个端点、用着另一个」。
        #
        #   `apply_embed_url_env` 用 `setdefault`：用户终端里显式导出的值
        #   仍然压过配置文件（那是 `resolve_embed_url` 写死的优先级）。
        try:
            from app.backend.config import apply_embed_url_env
            self.embed_url = apply_embed_url_env()
        except Exception:
            # ⚠ 降级而不是抛：配置读不出来不该拖垮整个 app 启动，
            #   而「不知道端点」的后果（向量腿静默退化成纯 FTS）
            #   本来就有体检在报。
            self.embed_url = os.environ.get("PAPER_EMBED_URL", "") or ""
        # 组件（懒加载）
        self.llm: Optional[LLMLike] = None
        self.registry: Optional[RegistryLike] = None
        self.router = None
        self.memory: Optional[MemoryLike] = None
        self.retriever: Optional[RetrieverLike] = None
        self._initialized = False
        # 保障组件（轻量，直接可用）
        self._load_guard()

    # ── 保障组件（贯穿层，无重依赖）──

    def _load_guard(self) -> None:
        try:
            from app.backend.degradation import STATE_DEG
            from app.backend.resources import SCHEDULER
            self.degradation = STATE_DEG
            self.scheduler = SCHEDULER
        except Exception:
            self.degradation = None
            self.scheduler = None
        try:
            from telemetry.collector import TEL
            self.telemetry = TEL
        except Exception:
            self.telemetry = None

    # ── 主初始化 ──

    def ensure_initialized(self) -> "AppContext":
        if self._initialized:
            return self

        cfg = self.config
        # 1. LLM（可选）
        if cfg.llm_enabled():
            from skills.router import LLMClient
            self.llm = LLMClient(
                base_url=cfg.get("llm_base_url"),
                api_key=cfg.get("llm_api_key", ""),
                model=cfg.get("llm_model", ""),
            )
        # 2. Skill 注册表
        from skills.registry import SkillRegistry
        self.registry = SkillRegistry.from_dir(str(self.root / "skills"))
        # 3. 路由器
        from skills.router import SkillRouter
        self.router = SkillRouter(
            registry=self.registry, llm_client=self.llm,
            use_llm=bool(self.llm is not None))
        # 4. 记忆
        from memory.manager import MemoryManager
        self.memory = MemoryManager(
            root_dir=str(ensure_data_root()),
            user_id=cfg.get("user_id", "default"))
        # 5. 检索器（论文库存在才启用）
        self._init_retriever()

        self._initialized = True
        return self

    def _init_retriever(self) -> None:
        # 2026-10-01 修：原来用 `self.root / config["papers_db"]`，
        # 而 self.root 是**只读资源根**。开发态 = 项目根，两者碰巧都落在
        # <项目根>/memory_store/papers.db，所以从未暴露。
        #
        # 打包后 resource_root() 指向 .app 包内 —— 那里**没有也不该有**
        # 论文库（用户在 .app 里放东西，重装就没了）。于是：
        #   /search 端点   → retriever 恒为 None，papers_available 恒 false
        #   聊天检索       → data_root()/papers.db（Application Support）
        # 两条路读**两个不同的库**，各自静默失效。
        #
        # 用户可写的数据一律走 data_path() —— 这就是 core/paths.py
        # 区分「只读资源 / 可写数据」的用意，config 里的相对路径
        # 只在开发态当默认值。
        db_path = data_path("papers.db")
        if not db_path.exists():
            self.retriever = None
            return
        try:
            from indexer.search import PaperRetriever
            self.retriever = PaperRetriever(
                db_path=str(db_path),
                embed_model=self.config.get("embed_model", "bge-m3"))
        except Exception:
            self.retriever = None

    # ── 健康快照 ──

    def health(self) -> Dict[str, Any]:
        snap: Dict[str, Any] = {
            "initialized": self._initialized,
            "root": str(self.root),
            "llm_enabled": self.llm is not None or self.config.llm_enabled(),
        }
        if self.degradation is not None:
            snap["degradation"] = self.degradation.snapshot()
        if self.registry is not None:
            try:
                snap["skills"] = len(self.registry.list())
            except Exception as _exc:
                logger.debug("Ignored error in core/app.py:157: %s", _exc)
        if self.retriever is not None:
            snap["retriever"] = "ready"
        if self.telemetry is not None:
            snap["telemetry_enabled"] = self.telemetry.enabled
        return snap

    def __repr__(self) -> str:
        return ("AppContext(root=%s, initialized=%s, llm=%s, skills=%s)"
                % (self.root.name, self._initialized,
                   bool(self.llm), self.registry is not None))


def build_context(root: Optional[Path] = None,
                  overrides: Optional[Dict[str, Any]] = None) -> AppContext:
    """标准入口：构建并初始化上下文。"""
    return AppContext(root=root, overrides=overrides).ensure_initialized()
