#!/usr/bin/env bash
# M4 模型对比实测（G-003）。注意：下载大模型耗时，建议逐个跑。
# 用法：bash scripts/probes/bench_models.sh qwen3:8b qwen3:14b
set -e
cd "$(dirname "$0")/.."

if ! curl -s --max-time 3 http://localhost:11434/api/tags > /dev/null; then
  echo "❌ ollama 未启动"
  exit 1
fi

mkdir -p benchmarks/results

for MODEL in "$@"; do
  echo ""
  echo "══════ $MODEL ══════"
  if ! ollama list | grep -q "$(echo "$MODEL" | cut -d: -f1)"; then
    echo "拉取 $MODEL ..."
    ollama pull "$MODEL" || { echo "✗ 拉取失败，跳过"; continue; }
  fi

  python3 benchmarks/harness/runner.py --mode bare --model "$MODEL" || true

  # 内存峰值采样（后台跑，前台监测 ollama runner 进程 RSS）
  RSS_KB=$(ps -o rss= -p "$(pgrep -f 'ollama runner' | head -1)" 2>/dev/null || echo 0)
  echo "$MODEL 内存峰值: $((RSS_KB / 1024))MB" | tee -a benchmarks/results/memory.log

  ollama stop "$MODEL" 2>/dev/null || true
done

echo ""
echo "✅ 完成。逐模型结果在 benchmarks/results/"
echo "汇总：python3 scripts/probes/summarize_baseline.py --model <模型>"
