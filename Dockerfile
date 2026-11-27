# ============================================================
# Research Assistant - Production Dockerfile
# ============================================================
#
# 多阶段构建设计：
# - build 阶段：安装编译依赖（build-essential 等）
# - runtime 阶段：只保留运行时依赖，减小镜像体积
#
# 基础镜像：python:3.11-slim（项目 requirements-app.txt 要求 Python >= 3.11）
#
# 健康检查：使用 /health 端点（FastAPI 后端提供，返回 {"status": "ok", ...}）
#
# 非 root 用户：appuser (UID 1000)
#
# 端口：7860（uvicorn 默认端口）
# ============================================================

# ──────────────────────────────────────────────────────────────
# Stage 1: Build - 安装编译依赖
# ──────────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

# 工作目录必须是 /app：runtime 阶段 `COPY --from=builder /app /app`
# 依赖这里的落点；缺失会导致源码铺到 / 而非 /app，容器内 `import core` 失败
WORKDIR /app

# 安装编译依赖（用于编译某些 Python 包如 pymupdf）
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 创建虚拟环境（隔离系统 Python）
ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# 升级 pip
RUN pip install --upgrade pip wheel

# 复制依赖文件并安装（先装依赖，再装源码，利用 Docker 层缓存）
COPY requirements-app.txt .
RUN pip install --no-cache-dir -r requirements-app.txt

# 复制源码
COPY . .

# ──────────────────────────────────────────────────────────────
# Stage 2: Runtime - 最小运行时镜像
# ──────────────────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

# 设置环境变量
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="$VIRTUAL_ENV/bin:$PATH" \
    APP_PORT=7860

# 安装运行时必需的系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 创建非 root 用户
RUN groupadd --gid 1000 appgroup && \
    useradd --uid 1000 --gid appgroup --shell /bin/bash --create-home appuser

# 从 builder 阶段复制已安装的虚拟环境
# --chown：COPY 默认属 root，runtime 以 appuser 运行，不加则 /app、/opt/venv 只读，
# core/paths.py 的 data_root() mkdir 失败被静默吞掉 → SQLite 写入全挂
COPY --from=builder --chown=appuser:appgroup /opt/venv /opt/venv

# 从 builder 阶段复制应用源码
COPY --from=builder --chown=appuser:appgroup /app /app

# 切换到非 root 用户
WORKDIR /app
USER appuser

# ──────────────────────────────────────────────────────────────
# 健康检查配置
# ──────────────────────────────────────────────────────────────
# 使用 /health 端点检查后端是否就绪
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:7860/health || exit 1

# ──────────────────────────────────────────────────────────────
# 端口暴露
# ──────────────────────────────────────────────────────────────
EXPOSE 7860

# ──────────────────────────────────────────────────────────────
# 启动命令
# ──────────────────────────────────────────────────────────────
# 必须在容器内监听 0.0.0.0 而非 127.0.0.1：
# 绑回环会让 EXPOSE 7860 / -p 7860:7860 全部失效，容器外访问不到。
# 注意：0.0.0.0 = 监听所有网卡，而本应用没有鉴权，端口一旦发布即等于对外暴露。
# 部署侧应自行限制（绑定 127.0.0.1 端口 / 不发布端口 / 前置带鉴权的反代）。
# 注意：不要与 app/app.py 的 _start_backend() 保持一致 —— 那是桌面场景，那里绑回环是对的
CMD ["python", "-m", "uvicorn", "app.backend.server:app", "--host", "0.0.0.0", "--port", "7860"]
