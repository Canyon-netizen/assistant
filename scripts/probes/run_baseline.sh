#!/usr/bin/env bash
# 基线实验一键脚本（G-002）：三组对比（bare / rag / tools）。
# 用法：bash scripts/probes/run_baseline.sh [模型]   默认 qwen3:8b
set -e
MODEL="${1:-qwen3:8b}"
cd "$(dirname "$0")/.."

echo "=== 基线实验：$MODEL ==="

# 前提检查：ollama
if ! curl -s --max-time 3 http://localhost:11434/api/tags > /dev/null; then
  echo "❌ ollama 未启动。先运行: ollama serve"
  exit 1
fi

# 确认模型已拉取
if ! curl -s http://localhost:11434/api/tags | grep -q "$(echo "$MODEL" | cut -d: -f1)"; then
  echo "⚠️  模型 $MODEL 可能未拉取，尝试拉取..."
  ollama pull "$MODEL"
fi

for MODE in bare rag tools; do
  echo ""
  echo "───── 运行模式: $MODE ─────"
  python3 benchmarks/harness/runner.py --mode "$MODE" --model "$MODEL" || {
    echo "⚠️  $MODE 模式失败，继续下一组"
  }
done

echo ""
echo "───── 生成汇总报告 ─────"
python3 scripts/probes/summarize_baseline.py --model "$MODEL"

echo ""
echo "✅ 完成。结果在 benchmarks/results/"
