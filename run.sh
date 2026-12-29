#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

out="results/results.json"
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  if [[ "${args[$i]}" == "--out" && $((i + 1)) -lt ${#args[@]} ]]; then
    out="${args[$((i + 1))]}"
  elif [[ "${args[$i]}" == --out=* ]]; then
    out="${args[$i]#--out=}"
  fi
done

python3 scripts/run.py "$@"
python3 scripts/report.py "$out"
