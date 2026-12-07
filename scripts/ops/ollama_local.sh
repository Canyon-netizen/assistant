#!/bin/bash
# 起本机 ollama（给「向量腿」用；聊天不依赖它，走的是云端 MiniMax-M3）
#
# ── 为什么不用 /Applications/Ollama.app ──────────────────────────
# 本会话实测：`/Applications` 不可写、没有 brew，
# 而 ollama 的 CLI 本体是**单个二进制**，不装进 /Applications 也能跑。
# 二进制与已拉好的模型都在 `.cache/ollama-*` 下。
#
# ⚠ 模型目录与 HOME 都必须指到可写位置：
#   ollama 启动时要在 `~/.ollama` 生成密钥（默认 HOME 在本会话里不可写），
#   模型默认落在 `~/.ollama/models`。两处都改到仓库的 .cache 下。
#
# 用法：
#   bash scripts/ops/ollama_local.sh start     # 起服务
#   bash scripts/ops/ollama_local.sh status    # 看状态
#   bash scripts/ops/ollama_local.sh stop      # 停
#   bash scripts/ops/ollama_local.sh embed "怎么复现这个结果"   # 试向量端点
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="${OLLAMA_BIN:-$ROOT/.cache/ollama-bin/ollama}"
export HOME="${OLLAMA_HOME:-$ROOT/.cache/ollama-home}"
export OLLAMA_MODELS="${OLLAMA_MODELS_DIR:-$ROOT/.cache/ollama-models}"
export OLLAMA_HOST="${OLLAMA_HOST:-127.0.0.1:11434}"
LOG="$ROOT/.cache/probe/ollama.log"
mkdir -p "$HOME" "$OLLAMA_MODELS" "$ROOT/.cache/probe"

if [ ! -x "$BIN" ]; then
  echo "✗ 找不到 ollama 二进制：$BIN"
  echo "  下载：https://github.com/ollama/ollama/releases/download/v0.35.1/ollama-darwin.tgz"
  exit 1
fi

case "${1:-status}" in
  start)
    if curl -s -m 3 "http://$OLLAMA_HOST/api/tags" >/dev/null 2>&1; then
      echo "✓ 已在跑：$OLLAMA_HOST"; exit 0
    fi
    nohup "$BIN" serve > "$LOG" 2>&1 &
    for i in $(seq 1 20); do
      sleep 1
      if curl -s -m 3 "http://$OLLAMA_HOST/api/tags" >/dev/null 2>&1; then
        echo "✓ 已启动：$OLLAMA_HOST   日志：$LOG"; exit 0
      fi
    done
    echo "✗ 20 秒内没起来，看日志：$LOG"; tail -5 "$LOG"; exit 1
    ;;
  stop)
    pkill -f "$BIN serve" 2>/dev/null && echo "✓ 已停" || echo "（没有在跑的实例）"
    ;;
  status)
    echo "binary : $BIN"
    echo "models : $OLLAMA_MODELS"
    curl -s -m 5 "http://$OLLAMA_HOST/api/tags" || echo "  （连不上 $OLLAMA_HOST）"
    echo
    ;;
  embed)
    Q="${2:-怎么复现这个结果}"
    curl -s -m 600 "http://$OLLAMA_HOST/api/embed" \
      -d "{\"model\":\"bge-m3\",\"input\":[\"$Q\"]}"
    echo
    ;;
  *)
    echo "用法：$0 {start|stop|status|embed \"查询\"}"; exit 2
    ;;
esac
