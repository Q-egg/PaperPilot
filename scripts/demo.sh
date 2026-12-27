#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ $# -gt 1 || ( $# -eq 1 && ${1:-} != --check ) ]]; then
  echo "用法  bash scripts/demo.sh [--check]" >&2
  exit 2
fi
if ! docker info >/dev/null 2>&1; then
  if [[ "$(uname -s)" != Darwin ]]; then
    echo "请先启动 Docker 或 Docker Desktop。" >&2
    exit 1
  fi
  echo "正在启动 Docker Desktop，请稍候…"
  docker desktop start --timeout 120 || {
    status=$?
    echo "Docker Desktop 尚未就绪，请查看启动提示后重试。" >&2
    exit "$status"
  }
fi
docker compose version >/dev/null

if [[ ! -x paper/bin/python ]]; then
  if [[ -e paper ]]; then
    echo "paper 目录已存在，缺少可执行的 paper/bin/python。请先检查虚拟环境。" >&2
    exit 1
  fi
  if [[ -n ${PYTHON:-} ]]; then
    interpreter="$PYTHON"
  elif command -v python3.11 >/dev/null; then
    interpreter=python3.11
  else
    interpreter=python3
  fi
  "$interpreter" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "请安装 Python 3.11 或更高版本。")'
  "$interpreter" -m venv paper
fi
if ! paper/bin/python -B -c 'import requests, dotenv' 2>/dev/null; then
  paper/bin/python -m pip install -r deploy/launcher.txt
fi

paper/bin/python -B scripts/create_service_env.py
paper/bin/python -B scripts/fetch_embeddings.py
docker compose --env-file .paper.env up -d --build --wait --wait-timeout 150

if [[ ${1:-} == --check ]]; then
  run_id="demo-$(date -u +%Y%m%d%H%M%S)-$$"
  report="local-results/$run_id/contracts.json"
  paper/bin/python -B scripts/bench_local.py contracts --project "$run_id" --output "$report"
  printf '检查报告保存在 %s\n' "$report"
else
  paper/bin/python -B scripts/launch.py
fi
